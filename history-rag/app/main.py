"""FastAPI-приложение микросервиса оценки работ (EGE & standard tests)."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from functools import lru_cache

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request
from fastapi.staticfiles import StaticFiles

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

logger = logging.getLogger(__name__)

from app.config import Settings, get_settings
from app.dashboard_routes import register_dashboard_routes
from app.jobs import JobStore, compute_job_id
from app.schemas import (
    AssessmentResult,
    JobAccepted,
    JobStatus,
    SubmissionInput,
)
from app.services.answer_keys import AnswerKeyStore, resolve_answer_key
from app.services.checker_ege import EGEEvaluator
from app.services.knowledge_base import AssessmentKnowledgeBase
from app.services.llm import OpenAIJSONClient
from app.services.ocr import ExtractionService
from app.services.pipeline import AssessmentPipeline
from app.services.rag import FactChecker, TheoryRetriever

app = FastAPI(
    title="Exam Assessment Service",
    description="Оценка работ учеников (ЕГЭ и стандартные тесты) для n8n -> Notion/Telegram.",
    version="0.1.0",
)

# Раздача иллюстраций корпуса (фото людей, карты) по HTTP: /media/<topic>/<file>
_media_settings = get_settings()
_media_settings.media_dir.mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=str(_media_settings.media_dir)), name="media")


@lru_cache
def _build_pipeline() -> AssessmentPipeline:
    settings = get_settings()
    # Модель оценки: LLM_MODEL, иначе OPENAI_EVAL_MODEL (Settings.llm_model_name).
    llm = OpenAIJSONClient(settings)
    retriever = TheoryRetriever(settings)
    return AssessmentPipeline(
        extraction=ExtractionService(llm=OpenAIJSONClient(settings, model=settings.openai_ocr_model), settings=settings),
        ege_evaluator=EGEEvaluator(llm=llm, settings=settings, factcheck=FactChecker(retriever)),
        retriever=retriever,
        key_store=AnswerKeyStore(settings),
        knowledge_base=AssessmentKnowledgeBase(settings.knowledge_base_dir),
    )


@lru_cache
def _get_key_store(dir_path: str) -> AnswerKeyStore:
    return AnswerKeyStore(Settings(answer_keys_dir=dir_path))


def _authorize(x_api_key: str | None, settings: Settings) -> None:
    if settings.api_key and x_api_key != settings.api_key:
        raise HTTPException(status_code=401, detail="Неверный X-API-Key")


def _fetch_file(payload: SubmissionInput, settings: Settings) -> tuple[bytes, str | None]:
    if payload.file_bytes:
        try:
            return base64.b64decode(payload.file_bytes, validate=True), payload.file_name
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"Некорректный file_bytes: {exc}")
    try:
        resp = httpx.get(payload.file_url or "", timeout=30.0, follow_redirects=True)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=400, detail=f"Не удалось скачать файл по file_url: {exc}")
    if len(resp.content) > settings.max_file_mb * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Файл больше лимита max_file_mb")
    return resp.content, payload.file_name


@app.get("/health")
def health() -> dict:
    settings = get_settings()
    retriever = TheoryRetriever(settings)
    return {
        "status": "ok",
        "llm_provider": settings.llm_provider,
        "qdrant_ready": retriever._ensure_ready(),
    }


@app.post("/process-submission", response_model=AssessmentResult)
def process_submission(
    payload: SubmissionInput,
    request: Request,
    x_api_key: str | None = Header(default=None),
) -> AssessmentResult:
    settings = get_settings()
    _authorize(x_api_key, settings)
    file_bytes, file_name = _fetch_file(payload, settings)

    pipeline = _build_pipeline()
    try:
        return pipeline.run(payload, file_bytes, file_name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


# ---------------------------------------------------------------------------
# Асинхронный путь: n8n не держит соединение на долгую оценку
# ---------------------------------------------------------------------------


@lru_cache
def _get_job_store(db_path: str) -> JobStore:
    return JobStore(db_path)


def _run_job(
    store: JobStore,
    pipeline: AssessmentPipeline,
    job_id: str,
    payload_dict: dict,
    file_bytes: bytes,
    file_name: str | None,
    settings: Settings | None = None,
) -> None:
    """Фоновая джоба: результат ИЛИ ошибка всегда попадают в store (никаких тихих пропаж).

    После set_done сохраняем EvaluationRecord в results из того же объекта
    AssessmentResult — новых вызовов LLM/Qdrant здесь нет — и планируем
    неблокирующий синк Notion/Telegram (только если настроены вебхуки).
    """
    from app.schemas import EvaluationRecord

    store.set_running(job_id)
    try:
        payload = SubmissionInput(**payload_dict)
        result = pipeline.run(payload, file_bytes, file_name, job_id=job_id)
        store.set_done(job_id, result.model_dump())
        record = EvaluationRecord.from_assessment(job_id, result, test_name=payload.test_name)
        store.save_result(record)
        _schedule_result_sync(store, record, payload, settings or get_settings())
    except Exception as exc:  # noqa: BLE001 — ошибка джобы это данные для n8n, не краш
        logger.exception("job=%s pipeline failure", job_id)
        store.set_error(job_id, f"{type(exc).__name__}: {exc}")


def _schedule_result_sync(
    store: JobStore,
    record,  # EvaluationRecord
    payload: SubmissionInput,
    settings: Settings,
) -> None:
    """Планирует фоновый синк после успешной оценки. Без вебхуков — тихий пропуск.

    Токены дашборда одноразовые: выпускаем два независимых токена — один для
    пуша ученику (Telegram), второй для строки учителя (Notion). Иначе первый
    клик гасит ссылку для второго получателя. Revoke старых — один раз до выпуска.
    """
    notion_url = (settings.notion_webhook_url or "").strip()
    telegram_url = (settings.telegram_webhook_url or "").strip()
    if not notion_url and not telegram_url:
        return
    from app.dashboard_routes import build_dashboard_url
    from app.services.notify import schedule_result_sync

    chat_id = payload.telegram_chat_id or payload.student_id
    store.revoke_tokens(payload.student_id, chat_id)
    student_url = teacher_url = None
    if telegram_url:
        student_url = build_dashboard_url(
            settings, payload.student_id, store.issue_token(payload.student_id, chat_id))
    if notion_url:
        teacher_url = build_dashboard_url(
            settings, payload.student_id, store.issue_token(payload.student_id, chat_id))
    logger.info("job=%s sync scheduled: chat=%s", record.job_id, chat_id)
    schedule_result_sync(
        record,
        notion_url=notion_url or None,
        telegram_url=telegram_url or None,
        notion_dashboard_url=teacher_url,
        telegram_dashboard_url=student_url,
        student_name=payload.student_name or payload.student_id,
        chat_id=chat_id,
        notify=lambda text: logger.warning("job=%s %s", record.job_id, text),
    )


@app.post("/process-submission/async")
def process_submission_async(
    payload: SubmissionInput,
    background_tasks: BackgroundTasks,
    x_api_key: str | None = Header(default=None),
):
    settings = get_settings()
    _authorize(x_api_key, settings)
    file_bytes, file_name = _fetch_file(payload, settings)

    effective_key = resolve_answer_key(payload, _get_key_store(str(settings.answer_keys_dir)))
    job_id = compute_job_id(payload, file_bytes, settings, answer_key=effective_key)
    store = _get_job_store(settings.jobs_db_path)
    reused, existing_result = store.create(
        job_id,
        student_id=payload.student_id,
        subject_id=payload.subject_id,
        submission_type=payload.submission_type,
        file_hash=hashlib.sha256(file_bytes).hexdigest(),
    )

    if existing_result is not None:  # уже посчитано — мгновенный ответ, без повторной оплаты LLM
        accepted = JobAccepted(
            job_id=job_id, status="done", reused=True,
            result=AssessmentResult.model_validate(existing_result),
        )
        return json_response(accepted, 200)

    if not reused:
        pipeline = _build_pipeline()
        background_tasks.add_task(
            _run_job, store, pipeline, job_id, payload.model_dump(), file_bytes, file_name
        )
    return json_response(JobAccepted(job_id=job_id, status="queued", reused=reused), 202)


def json_response(model, status_code: int):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=status_code, content=model.model_dump(mode="json"))


@app.get("/results/{job_id}", response_model=JobStatus)
def get_result(job_id: str, x_api_key: str | None = Header(default=None)) -> JobStatus:
    settings = get_settings()
    _authorize(x_api_key, settings)
    row = _get_job_store(settings.jobs_db_path).get(job_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Задача не найдена")
    result = None
    if row["result_json"]:
        result = AssessmentResult.model_validate(json.loads(row["result_json"]))
    return JobStatus(
        job_id=row["job_id"],
        status=row["status"],
        result=result,
        error=row["error"],
        created_at=row["created_at"],
        finished_at=row["finished_at"],
    )

# ---------------------------------------------------------------------------
# Дашборд ученика: регистрация роутов — в самом конце,
# чтобы _get_job_store уже существовал.
# ---------------------------------------------------------------------------

register_dashboard_routes(app)

