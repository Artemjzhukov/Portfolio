"""Пилотный live run обществознания 2024 (задания 24 и 25) по локальному набору.

Разрешение владельца: только пилотный набор, только локальный отчёт. Скрипт
работает напрямую с ``EGEEvaluator``, пайплайн не импортируется, поэтому
Notion/Telegram/``EvaluationRecord``/боевой эндпойнт не задействованы.

Два режима:

* ``--dry-run`` — вместо LLM подставляется заглушка с заранее известным
  «мягким» вердиктом. Проверяет обвязку и детекторы (в том числе срабатывание
  правила D6), но НЕ является результатом приёмки: критерии A1/A2/A5 в этом
  режиме не считаются.
* без флага — живой вызов модели (нужен ключ LLM в окружении/.env).

В наборе две группы ответов, в отчёте они не смешиваются:

* ``label="fipi_reference"`` — эталоны ФИПИ с экспертной оценкой: только они
  участвуют в критериях точности A1, A2, A5;
* ``label="synthetic"`` — синтетические ответы по заданию 25 с проектным
  ориентиром ``project_points``. Ориентир выведен из текста той же рубрики
  25.1–25.3, поэтому он НЕ экспертная оценка: синтетика проверяет только
  механику (M1–M4) и статус 2024 г. не повышает.

Порядок и критерии — ``docs/kb_social_studies_acceptance_2024.md``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

from app.config import Settings  # noqa: E402
from app.schemas import EGEEvaluation, TaskRubric  # noqa: E402
from app.services.checker_ege import (  # noqa: E402
    EVAL_SYSTEM_PROMPT,
    EVALUATION_JSON_SCHEMA,
    EGEEvaluator,
)
from app.services.llm import LLMError, OpenAIJSONClient  # noqa: E402

SUBJECT = "social_studies"
YEAR = "2024"
TASKS = (24, 25)
# label -> (поле с баллами по критериям, поле с итогом)
LABEL_KEYS = {
    "fipi_reference": ("expert_points", "expert_total"),
    "synthetic": ("project_points", "project_total"),
}
DATASET = PROJECT / "scripts/pilot_social_2024_answers.json"
REPORT = PROJECT / "scripts/pilot_social_2024_report.md"
JOBS_DB = PROJECT / "assessment_jobs.db"


# Заглушка: сознательно «мягкий» вердикт, чтобы проверить детектор D6
# (K1 = 2 при K2 = 1 обязан стать K2 = 0) и разбор расхождений.
STUB_VERDICTS: dict[int, dict] = {
    24: {
        "criteria_evaluations": [
            {
                "criterion_id": "K1",
                "earned_points": 2,
                "quote_from_answer": (
                    "8. Основания для прекращения брака:\n"
                    " а) смерть или объявление одного из супругов умершим;\n"
                    " б) расторжение брака."
                ),
                "deduction_reason_ru": "Пункты 6, 8 и 9 детализированы двумя подпунктами.",
            },
            {"criterion_id": "K2", "earned_points": 1, "quote_from_answer": "", "deduction_reason_ru": ""},
        ],
        "uncovered_answer_fragments": [],
        "review_reasons_ru": [],
        "requires_human_review": False,
    },
    25: {
        # Сознательно частичный вердикт (4 из 6): проверяет, что частичный балл
        # не обнуляется правилами, которых для задания 25 нет (решение D7a).
        "criteria_evaluations": [
            {
                "criterion_id": "K1",
                "earned_points": 1,
                "quote_from_answer": "Правовое регулирование семейных отношений необходимо",
                "deduction_reason_ru": "Заглушка: обоснование неполное (детектор частичного балла).",
            },
            {"criterion_id": "K2", "earned_points": 1, "quote_from_answer": "", "deduction_reason_ru": ""},
            {
                "criterion_id": "K3",
                "earned_points": 2,
                "quote_from_answer": "2) Меры российского государства",
                "deduction_reason_ru": "Заглушка: примеров меньше требуемых трёх.",
            },
        ],
        "uncovered_answer_fragments": [],
        "review_reasons_ru": [],
        "requires_human_review": False,
    },
}


class StubLLM:
    """Отдаёт заранее заданный вердикт по номеру задания из промпта."""

    model = "stub (dry-run)"

    def __init__(self) -> None:
        self.calls = 0

    def chat(self, *, system: str, user: str, schema: dict, schema_name: str, **kwargs) -> dict:
        self.calls += 1
        match = re.search(r"Задание (\d+)", user)
        number = int(match.group(1)) if match else 0
        payload = STUB_VERDICTS.get(number)
        if payload is None:
            raise AssertionError(f"нет заглушки для задания {number}")
        return payload


@dataclass
class AnswerOutcome:
    answer: dict
    evaluation: EGEEvaluation | None = None
    error: str = ""
    diffs: dict[str, int] = field(default_factory=dict)
    d6_fired: bool = False

    @property
    def task_number(self) -> int:
        return int(self.answer["task_number"])

    @property
    def is_synthetic(self) -> bool:
        return self.answer["label"] == "synthetic"

    @property
    def target_points(self) -> dict[str, int]:
        """Баллы-ориентир: экспертные у эталона ФИПИ, проектные у синтетики."""
        points_key, _ = LABEL_KEYS[self.answer["label"]]
        return {str(key): int(value) for key, value in self.answer[points_key].items()}

    @property
    def target_total(self) -> int:
        _, total_key = LABEL_KEYS[self.answer["label"]]
        return int(self.answer[total_key])

    @property
    def system_points(self) -> dict[str, int]:
        if self.evaluation is None:
            return {}
        return {e.criterion_id: e.earned_points for e in self.evaluation.criteria_evaluations}

    @property
    def system_total(self) -> int:
        return sum(self.system_points.values())

    @property
    def diff_total(self) -> int:
        return self.system_total - self.target_total


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def scoring_contract_hashes() -> tuple[str, str]:
    """sha256 боевого промпта и канонизированной JSON-схемы оценки."""
    schema = json.dumps(
        EVALUATION_JSON_SCHEMA, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return sha256_text(EVAL_SYSTEM_PROMPT), sha256_text(schema)


def load_dataset(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("subject_id") != SUBJECT or data.get("year_variant") != YEAR:
        raise SystemExit(
            f"{path}: ожидался {SUBJECT}/{YEAR}, "
            f"получено {data.get('subject_id')}/{data.get('year_variant')}"
        )
    seen: set[str] = set()
    for answer in data["answers"]:
        answer_id = answer.get("answer_id")
        if not answer_id:
            raise SystemExit(f"{path}: у ответа нет поля 'answer_id'")
        if answer_id in seen:
            raise SystemExit(f"{path}: повтор answer_id {answer_id!r}")
        seen.add(answer_id)
        label = answer.get("label")
        if label not in LABEL_KEYS:
            raise SystemExit(
                f"{path}: у ответа {answer_id!r} label {label!r} вне {sorted(LABEL_KEYS)}"
            )
        points_key, total_key = LABEL_KEYS[label]
        for key in ("answer_id", "label", "task_number", "source", "text", points_key, total_key):
            if key not in answer:
                raise SystemExit(
                    f"{path}: у ответа {answer_id!r} (label={label}) нет поля {key!r}"
                )
        if int(answer["task_number"]) not in TASKS:
            raise SystemExit(f"{path}: задание {answer['task_number']} вне разрешённого набора {TASKS}")
        target = {str(key): int(value) for key, value in answer[points_key].items()}
        if sum(target.values()) != int(answer[total_key]):
            raise SystemExit(
                f"{path}: у ответа {answer_id!r} сумма {points_key} ≠ {total_key}"
            )
        if label == "synthetic":
            if "expert_points" in answer or "expert_total" in answer:
                raise SystemExit(
                    f"{path}: у синтетического ответа {answer_id!r} не должно быть expert_*: "
                    "это не экспертная оценка"
                )
            if not str(answer.get("project_reason", "")).strip():
                raise SystemExit(f"{path}: у синтетического ответа {answer_id!r} нет project_reason")
            if not str(answer.get("project_note", "")).strip():
                raise SystemExit(f"{path}: у синтетического ответа {answer_id!r} нет project_note")
    return data


def count_by_task(answers: list[dict]) -> dict[int, int]:
    counts = {number: 0 for number in TASKS}
    for answer in answers:
        counts[int(answer["task_number"])] += 1
    return counts


def live_blockers(settings: Settings) -> list[str]:
    blockers: list[str] = []
    if settings.llm_provider == "openai":
        key_name = (
            "DEEPSEEK_API_KEY"
            if "deepseek" in settings.llm_endpoint.lower()
            else "OPENAI_API_KEY"
        )
        if not settings.llm_api_key:
            blockers.append(
                f"LLM_PROVIDER=openai, но ключ для {settings.llm_provider_label} пуст "
                f"(нет {key_name}): живой вызов вернёт 401. Задайте {key_name}."
            )
        elif settings.llm_api_key in {"sk-...", "not-set"}:
            blockers.append(
                f"Ключ LLM ({key_name}) содержит заглушку из .env.example, а не ключ."
            )
    return blockers


def evaluate(
    dataset: dict,
    rubric_by_task: dict[int, TaskRubric],
    evaluator: EGEEvaluator,
) -> list[AnswerOutcome]:
    outcomes: list[AnswerOutcome] = []
    for answer in dataset["answers"]:
        number = int(answer["task_number"])
        rubric = rubric_by_task.get(number)
        outcome = AnswerOutcome(answer=answer)
        if rubric is None:
            outcome.error = f"нет рубрики для задания {number} года {YEAR}"
            outcomes.append(outcome)
            continue
        try:
            outcome.evaluation = evaluator.evaluate_task(rubric, answer["text"])
        except LLMError as exc:
            outcome.error = f"{type(exc).__name__}: {exc}"
            outcomes.append(outcome)
            continue
        except Exception as exc:  # noqa: BLE001 — в отчёт попадает любой сбой, не только LLM
            outcome.error = f"{type(exc).__name__}: {exc}"
            outcomes.append(outcome)
            continue
        target = outcome.target_points
        system = outcome.system_points
        missing = sorted(set(target) - set(system))
        if missing:
            outcome.error = f"нет вердикта по критериям {missing}"
        outcome.diffs = {key: system.get(key, 0) - target[key] for key in sorted(target)}
        reasons = outcome.evaluation.review_reasons_ru
        outcome.d6_fired = any("обнулён" in reason and "24.2" in reason for reason in reasons)
        outcomes.append(outcome)
    return outcomes


def split_by_role(outcomes: list[AnswerOutcome]) -> tuple[list[AnswerOutcome], list[AnswerOutcome]]:
    """Делит ответы на эталоны ФИПИ (метрики точности) и синтетику (только механика)."""
    reference = [o for o in outcomes if o.answer["label"] == "fipi_reference"]
    synthetic = [o for o in outcomes if o.answer["label"] == "synthetic"]
    return reference, synthetic


Check = tuple[str, str, str, str]

EXPECTED_LADDERS: dict[int, dict[str, list[int]]] = {
    25: {"K1": [0, 1, 2], "K2": [0, 1], "K3": [0, 1, 2, 3]},
}


def build_checks(
    outcomes: list[AnswerOutcome],
    *,
    dry_run: bool,
    settings: Settings,
    jobs_before: str,
    jobs_after: str,
    pipeline_imported: bool,
    rubrics: dict[int, TaskRubric],
) -> tuple[list[Check], list[Check]]:
    """(код, порог, факт, вердикт) отдельно для приёмки (A) и механики (M)."""
    reference, synthetic = split_by_role(outcomes)
    rubric_max = {number: rubric.max_points for number, rubric in rubrics.items()}

    scored_reference = [o for o in reference if o.evaluation is not None]
    diffs_total = [abs(o.diff_total) for o in scored_reference]
    criterion_pairs = [
        (crit, abs(diff))
        for o in scored_reference
        for crit, diff in o.diffs.items()
    ]
    exact = sum(1 for _, diff in criterion_pairs if diff == 0)
    share = exact / len(criterion_pairs) if criterion_pairs else 0.0
    d6_violations = [
        o.answer["answer_id"]
        for o in reference
        if o.task_number == 24
        and o.evaluation is not None
        and o.system_points.get("K2") == 1
        and o.system_points.get("K1", 0) < 3
    ]
    d6_fired = [o.answer["answer_id"] for o in outcomes if o.d6_fired]
    errors = [f"{o.answer['answer_id']}: {o.error}" for o in outcomes if o.error]
    silent_reference = [
        f"{o.answer['answer_id']}/{e.criterion_id}"
        for o in reference if o.evaluation is not None
        for e in o.evaluation.criteria_evaluations
        if e.deduction_reason_ru.strip() and not e.quote_from_answer.strip()
    ]
    no_flag = [
        o.answer["answer_id"]
        for o in reference
        if o.evaluation is not None
        and (o.d6_fired or any(diff != 0 for diff in o.diffs.values()))
        and not o.evaluation.needs_human_review
    ]
    labels: dict[str, int] = {}
    for outcome in outcomes:
        labels[outcome.answer["label"]] = labels.get(outcome.answer["label"], 0) + 1
    over_max = [
        f"{o.answer['answer_id']}: {o.system_total} > {rubric_max.get(o.task_number, 0)}"
        for o in outcomes
        if o.evaluation is not None and o.system_total > rubric_max.get(o.task_number, 0)
    ]

    accuracy: list[Check] = []
    accuracy.append(
        (
            "A1",
            "abs(система − эксперт) ≤ 1 по сумме каждого эталонного ответа",
            "н/п (заглушка)" if dry_run
            else f"эталонов {len(scored_reference)}, макс. |Δ| = "
            f"{max(diffs_total) if diffs_total else '—'}",
            "н/п" if dry_run
            else ("выполнен" if diffs_total and max(diffs_total) <= 1 else "НЕ выполнен"),
        )
    )
    accuracy.append(
        (
            "A2",
            "доля критериев эталонов с точным совпадением ≥ 0.80",
            "н/п (заглушка)" if dry_run else f"{exact}/{len(criterion_pairs)} = {share:.2f}",
            "н/п" if dry_run
            else ("выполнен" if criterion_pairs and share >= 0.8 else "НЕ выполнен"),
        )
    )
    accuracy.append(
        (
            "A3",
            "24: K2 = 1 только при K1 = 3; срабатывание D6 видно в review-причинах",
            f"нарушений: {len(d6_violations)}, срабатываний D6: {len(d6_fired)}"
            + (f" ({', '.join(d6_fired)})" if d6_fired else ""),
            "выполнен" if not d6_violations else "НЕ выполнен",
        )
    )
    accuracy.append(
        (
            "A4",
            "0 сбоев LLM на всём наборе, все критерии рубрики оценены",
            "; ".join(errors) if errors else f"ответов обработано {len(outcomes)}, сбоев нет",
            "выполнен" if not errors else "НЕ выполнен",
        )
    )
    accuracy.append(
        (
            "A5",
            "эталоны: расхождение или D6 ⇒ needs_human_review; снижение всегда с цитатой",
            ("н/п (заглушка)" if dry_run else f"эталонов без флага: {len(no_flag)}")
            + f"; снижений без цитаты: {len(silent_reference)}",
            "н/п" if dry_run
            else ("выполнен" if not no_flag and not silent_reference else "НЕ выполнен"),
        )
    )
    webhooks = [
        name
        for name, value in (
            ("NOTION_WEBHOOK_URL", settings.notion_webhook_url),
            ("TELEGRAM_WEBHOOK_URL", settings.telegram_webhook_url),
        )
        if value.strip()
    ]
    accuracy.append(
        (
            "A6",
            "нет побочных эффектов: без пайплайна, вебхуки пусты, оценок в БД не пишется",
            f"pipeline импортирован: {'да' if pipeline_imported else 'нет'}; "
            f"вебхуки заданы: {', '.join(webhooks) or 'нет'}; "
            f"assessment_jobs.db изменён: {'да' if jobs_before != jobs_after else 'нет'}",
            "выполнен"
            if not pipeline_imported and not webhooks and jobs_before == jobs_after
            else "НЕ выполнен",
        )
    )
    accuracy.append(
        (
            "A7",
            "итог по ответу не превышает максимум рубрики (арифметика не «разгоняет» балл)",
            "; ".join(over_max) if over_max else ", ".join(
                f"задание {number} — максимум {value}" for number, value in sorted(rubric_max.items())
            ),
            "выполнен" if not over_max else "НЕ выполнен",
        )
    )
    accuracy.append(
        (
            "A8",
            "каждый ответ имеет label из {fipi_reference, synthetic} и источник",
            ", ".join(f"{label}: {count}" for label, count in sorted(labels.items())) or "ответов нет",
            "выполнен"
            if outcomes
            and all(o.answer.get("source") for o in outcomes)
            and all(o.answer["label"] in LABEL_KEYS for o in outcomes)
            else "НЕ выполнен",
        )
    )
    return accuracy, build_mechanics(
        synthetic,
        dry_run=dry_run,
        rubrics=rubrics,
        rubric_max=rubric_max,
    )


def criterion_max(rubrics: dict[int, TaskRubric], criterion_id: str) -> int:
    for rubric in rubrics.values():
        for criterion in rubric.criteria:
            if criterion.criterion_id == criterion_id:
                return criterion.max_points
    return 0


def build_mechanics(
    synthetic: list[AnswerOutcome],
    *,
    dry_run: bool,
    rubrics: dict[int, TaskRubric],
    rubric_max: dict[int, int],
) -> list[Check]:
    """M1–M4: проверяют обвязку и устойчивость рубрики, но НЕ точность оценивания."""
    del rubric_max  # максимумы берутся из рубрики по criterion_id
    mechanics: list[Check] = []

    rubric = rubrics.get(25)
    problems: list[str] = []
    if rubric is None:
        problems.append("рубрика 25 не загружена")
        fact = "рубрика 25 отсутствует"
    else:
        ladders = {
            criterion.criterion_id: sorted(step.points for step in criterion.deduction_ladder)
            for criterion in rubric.criteria
        }
        if ladders != EXPECTED_LADDERS[25]:
            problems.append(f"лестницы не совпадают с ДЕМО: {ladders}")
        if rubric.max_points != 6:
            problems.append(f"максимум рубрики {rubric.max_points} вместо 6")
        fact = (
            f"критериев {len(rubric.criteria)}: "
            + "; ".join(
                f"{criterion.criterion_id} = "
                + "/".join(str(step.points) for step in sorted(
                    criterion.deduction_ladder, key=lambda step: step.points
                ))
                + f" (max {criterion.max_points})"
                for criterion in rubric.criteria
            )
            + f"; сумма максимумов {rubric.max_points}"
        )
        if problems:
            fact += "; " + "; ".join(problems)
    mechanics.append(
        (
            "M1",
            "рубрика 25 грузится: критерии K1/K2/K3, лестницы 0–2 / 0–1 / 0–3, максимум 6",
            fact,
            "выполнен" if not problems else "НЕ выполнен",
        )
    )

    scored = [o for o in synthetic if o.evaluation is not None]
    sums_mismatch = [
        f"{o.answer['answer_id']}: сумма критериев ≠ итог"
        for o in scored
        if o.system_total != sum(o.system_points.values())
    ]
    missing = [
        f"{o.answer['answer_id']}: нет {sorted(set(o.target_points) - set(o.system_points))}"
        for o in scored
        if set(o.target_points) - set(o.system_points)
    ]
    zeroed = [
        o.answer["answer_id"]
        for o in scored
        if any("обнулён" in reason for reason in o.evaluation.review_reasons_ru)
    ]
    silent = [
        f"{o.answer['answer_id']}/{e.criterion_id}"
        for o in scored
        if o.answer["text"].strip()  # пустой бланк исключён: цитировать нечего
        for e in o.evaluation.criteria_evaluations
        if e.deduction_reason_ru.strip() and not e.quote_from_answer.strip()
    ]
    partial = [
        f"{o.answer['answer_id']}/{e.criterion_id} = {e.earned_points}"
        for o in scored
        for e in o.evaluation.criteria_evaluations
        if 0 < e.earned_points < criterion_max(rubrics, e.criterion_id)
    ]
    broken = sums_mismatch + missing + zeroed + silent
    partial_note = "нет"
    if partial:
        shown = ", ".join(partial[:3])
        more = f" и ещё {len(partial) - 3}" if len(partial) > 3 else ""
        partial_note = f"{len(partial)} (напр. {shown}{more})"
    mechanics.append(
        (
            "M2",
            "три критерия суммируются, частичный балл не обнуляется, снижение всегда с цитатой",
            f"синтетики оценено {len(scored)}; частичных баллов: {partial_note}"
            f"; обнулений: {len(zeroed)}; снижений без цитаты: {len(silent)}"
            + ("; " + "; ".join(broken) if broken else ""),
            "НЕ выполнен" if broken else ("выполнен" if scored else "н/п"),
        )
    )

    synthetic_errors = [f"{o.answer['answer_id']}: {o.error}" for o in synthetic if o.error]
    mechanics.append(
        (
            "M3",
            "крайние случаи не роняют прогон: 0 исключений и сбоев на синтетике",
            "; ".join(synthetic_errors) if synthetic_errors
            else f"синтетических ответов {len(synthetic)}, сбоев нет "
            "(в том числе пустой бланк и ответ не по теме)",
            "выполнен" if synthetic and not synthetic_errors else "НЕ выполнен",
        )
    )

    extreme = [o for o in synthetic if o.answer.get("extreme")]
    extreme_ids = ", ".join(f"{o.answer['answer_id']} ({o.answer['extreme']})" for o in extreme)
    if dry_run:
        mechanics.append(
            (
                "M4",
                "крайние случаи: пустой бланк и ответ не по теме — 0, без сбоя и needs_human_review = True",
                f"н/п (заглушка): крайних случаев {len(extreme)} ({extreme_ids}); "
                "заглушка не имитирует оценку, проверяется только живым прогоном",
                "н/п",
            )
        )
    else:
        violations: list[str] = []
        for outcome in extreme:
            name = outcome.answer["answer_id"]
            if outcome.evaluation is None:
                continue
            if outcome.system_total != 0:
                violations.append(f"{name}: крайний случай получил {outcome.system_total}")
            elif not outcome.evaluation.needs_human_review:
                violations.append(f"{name}: ноль без отметки «нужна ручная проверка»")
        mechanics.append(
            (
                "M4",
                "крайние случаи: пустой бланк и ответ не по теме — 0, без сбоя и needs_human_review = True",
                f"крайних случаев {len(extreme)} ({extreme_ids})"
                + ("; " + "; ".join(violations) if violations else "; нарушений нет"),
                "выполнен" if extreme and not violations else "НЕ выполнен",
            )
        )
    return mechanics


def _signed(value: int) -> str:
    """Ноль печатается без знака: «+0» в отчёте читается как прибавка."""
    return f"{value:+d}" if value else "0"


def _delta_row(outcome: AnswerOutcome) -> str:
    return (
        ", ".join(f"{key}={_signed(value)}" for key, value in outcome.diffs.items())
        or "—"
    )


def render(
    *,
    dataset: dict,
    outcomes: list[AnswerOutcome],
    checks: list[Check],
    mechanics: list[Check],
    settings: Settings,
    dry_run: bool,
    dataset_hash: str,
    rubric_hashes: dict[int, str],
    started: datetime,
) -> str:
    reference, synthetic = split_by_role(outcomes)
    counts = count_by_task(dataset["answers"])
    reference_counts = count_by_task([o.answer for o in reference])
    model = "stub (dry-run)" if dry_run else settings.llm_model_name
    provider = "stub" if dry_run else settings.llm_provider_label
    endpoint = "" if dry_run else f", base_url={settings.llm_endpoint}"
    temperature = "—" if dry_run else f"{settings.llm_temperature}"
    prompt_hash, schema_hash = scoring_contract_hashes()
    lines = [
        "# Пилотный прогон обществознания 2024 (задания 24, 25)",
        "",
        f"- дата (UTC): {started.strftime('%Y-%m-%d %H:%M')}",
        f"- режим: {'dry-run (заглушка, НЕ результат приёмки)' if dry_run else 'live'}",
        f"- модель: {model} (provider={provider}{endpoint}, temperature={temperature}, "
        f"consistency_votes={settings.consistency_votes})",
        f"- промпт: EVAL_SYSTEM_PROMPT sha256 `{prompt_hash}`; "
        f"схема: EVALUATION_JSON_SCHEMA sha256 `{schema_hash}` (canonical JSON)",
        f"- набор: `{DATASET.relative_to(PROJECT).as_posix()}`, sha256 `{dataset_hash}`",
        "- ответов до прогона: "
        + ", ".join(f"задание {number} — {count}" for number, count in counts.items()),
        f"- эталоны ФИПИ: {len(reference)} — только они участвуют в A1, A2, A5",
        f"- синтетика: {len(synthetic)} — только механика M1–M4; в метриках точности "
        "не участвует и статус 2024 г. не повышает",
        "- рубрики: "
        + "; ".join(f"задание {number} — sha256 `{digest}`" for number, digest in rubric_hashes.items()),
        "",
        "## Эталоны ФИПИ: точность оценивания",
        "",
        "| ответ | зад. | источник | эксперт | система | Δ по критериям | Δ Σ | needs_human_review | D6 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for outcome in reference:
        answer = outcome.answer
        target = ", ".join(f"{key}={value}" for key, value in outcome.target_points.items())
        system = ", ".join(f"{key}={value}" for key, value in outcome.system_points.items()) or "—"
        flag = "—" if outcome.evaluation is None else str(outcome.evaluation.needs_human_review)
        lines.append(
            f"| {answer['answer_id']} | {answer['task_number']} | {answer['source']} | "
            f"{target} (Σ {outcome.target_total}) | {system} (Σ {outcome.system_total}) | "
            f"{_delta_row(outcome)} | {_signed(outcome.diff_total)} | {flag} | "
            f"{'да' if outcome.d6_fired else 'нет'} |"
        )
    if not reference:
        lines.append("| — | — | эталонов нет | — | — | — | — | — | — |")
    lines += [
        "",
        "## Синтетика: механика (точность не проверяется)",
        "",
        "> Проектный ориентир выведен из текста той же рубрики 25.1–25.3, поэтому он НЕ является "
        "экспертной оценкой: расхождение с ним не доказывает и не опровергает точность, "
        "приёмку по синтетике закрывать нельзя.",
        "",
        "| ответ | зад. | ориентир (ступени) | система | Δ к ориентиру | Δ Σ | needs_human_review |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for outcome in synthetic:
        answer = outcome.answer
        target = ", ".join(f"{key}={value}" for key, value in outcome.target_points.items())
        system = ", ".join(f"{key}={value}" for key, value in outcome.system_points.items()) or "—"
        flag = "—" if outcome.evaluation is None else str(outcome.evaluation.needs_human_review)
        extreme = f" (крайний случай: {answer['extreme']})" if answer.get("extreme") else ""
        lines.append(
            f"| {answer['answer_id']}{extreme} | {answer['task_number']} | "
            f"{target} (Σ {outcome.target_total}) | {system} (Σ {outcome.system_total}) | "
            f"{_delta_row(outcome)} | {_signed(outcome.diff_total)} | {flag} |"
        )
    if not synthetic:
        lines.append("| — | — | синтетических ответов нет | — | — | — | — |")
    lines += [
        "",
        "## Критерии приёмки (эталоны ФИПИ)",
        "",
        "| код | порог | факт | вердикт |",
        "| --- | --- | --- | --- |",
    ]
    lines += [f"| {code} | {rule} | {fact} | {verdict} |" for code, rule, fact, verdict in checks]
    lines += [
        "",
        "## Критерии механики (синтетика)",
        "",
        "| код | порог | факт | вердикт |",
        "| --- | --- | --- | --- |",
    ]
    lines += [f"| {code} | {rule} | {fact} | {verdict} |" for code, rule, fact, verdict in mechanics]
    lines += [
        "",
        "Механика говорит только о том, что обвязка работает и рубрика не «ломается» на краях. "
        "Точность оценивания по синтетике не измеряется.",
        "",
        "## Разбор вердиктов",
        "",
    ]
    for role, group in (("эталон ФИПИ", reference), ("синтетика", synthetic)):
        for outcome in group:
            lines.append(f"### {outcome.answer['answer_id']} (задание {outcome.task_number}, {role})")
            if outcome.evaluation is None:
                lines.append(f"- вердикта нет: {outcome.error}")
                lines.append("")
                continue
            if outcome.answer.get("project_reason"):
                lines.append(f"- проектный ориентир: {outcome.answer['project_reason']}")
            for evaluation in outcome.evaluation.criteria_evaluations:
                quote = evaluation.quote_from_answer.replace("\n", " ").strip()
                lines.append(
                    f"- {evaluation.criterion_id}: {evaluation.earned_points} балл(а)"
                    + (f"; цитата: «{quote[:160]}»" if quote else "")
                    + (f"; причина: {evaluation.deduction_reason_ru}"
                       if evaluation.deduction_reason_ru else "")
                )
            for reason in outcome.evaluation.review_reasons_ru:
                lines.append(f"- review: {reason}")
            lines.append("")
    missing = [number for number, count in reference_counts.items() if count == 0]
    if missing:
        lines += [
            "## Пропуски набора",
            "",
            "- нет эталонных (экспертных) ответов по заданию: "
            + ", ".join(str(number) for number in missing)
            + ". Критерии точности A1, A2, A5 остаются неполными по этим заданиям: "
            "приёмка по ним невозможна, синтетика её не закрывает "
            "(см. `docs/kb_social_studies_acceptance_2024.md`, §1 и §5).",
            "",
        ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="прогон на заглушке, без вызова LLM")
    parser.add_argument("--dataset", type=Path, default=DATASET)
    parser.add_argument("--report", type=Path, default=REPORT)
    args = parser.parse_args()

    started = datetime.now(timezone.utc)
    dataset = load_dataset(args.dataset)
    counts = count_by_task(dataset["answers"])
    labels: dict[str, int] = {}
    for answer in dataset["answers"]:
        labels[answer["label"]] = labels.get(answer["label"], 0) + 1
    print(
        "ответов в наборе: "
        + ", ".join(f"задание {number} — {count}" for number, count in counts.items())
    )
    print(
        "по ролям: "
        + ", ".join(f"{label} — {count}" for label, count in sorted(labels.items()))
    )

    settings = Settings(criteria_dir=PROJECT / "data/criteria", consistency_votes=1)
    if not args.dry_run:
        blockers = live_blockers(settings)
        if blockers:
            print("ЖИВОЙ ПРОГОН НЕ ЗАПУЩЕН:", file=sys.stderr)
            for blocker in blockers:
                print(f" - {blocker}", file=sys.stderr)
            return 2

    llm = StubLLM() if args.dry_run else OpenAIJSONClient(settings)
    if not args.dry_run:
        print(
            f"LLM: провайдер {settings.llm_provider_label}, модель {llm.model}, "
            f"base_url {settings.llm_endpoint}, temperature {settings.llm_temperature} "
            "(ключ не печатается)"
        )
    evaluator = EGEEvaluator(llm=llm, settings=settings)
    rubrics = evaluator.load_rubrics(SUBJECT, YEAR)
    rubric_by_task = {number: rubric for number, rubric in rubrics.items() if number in TASKS}
    if not rubric_by_task:
        print(f"нет рубрик {SUBJECT}/{YEAR} для заданий {TASKS}", file=sys.stderr)
        return 2

    jobs_before = sha256(JOBS_DB) if JOBS_DB.exists() else "absent"
    pipeline_imported = "app.services.pipeline" in sys.modules
    outcomes = evaluate(dataset, rubric_by_task, evaluator)
    jobs_after = sha256(JOBS_DB) if JOBS_DB.exists() else "absent"

    checks, mechanics = build_checks(
        outcomes,
        dry_run=args.dry_run,
        settings=settings,
        jobs_before=jobs_before,
        jobs_after=jobs_after,
        pipeline_imported=pipeline_imported,
        rubrics=rubric_by_task,
    )
    rubric_hashes = {
        number: sha256(PROJECT / "data" / "criteria" / SUBJECT / f"task_{number}_{YEAR}.json")
        for number in rubric_by_task
    }
    text = render(
        dataset=dataset,
        outcomes=outcomes,
        checks=checks,
        mechanics=mechanics,
        settings=settings,
        dry_run=args.dry_run,
        dataset_hash=sha256(args.dataset),
        rubric_hashes=rubric_hashes,
        started=started,
    )
    args.report.write_text(text, encoding="utf-8")
    print(f"отчёт: {args.report.relative_to(PROJECT)}")
    print("приёмка (эталоны ФИПИ):")
    for code, _, fact, verdict in checks:
        print(f"  {code}: {verdict} — {fact}")
    print("механика (синтетика):")
    for code, _, fact, verdict in mechanics:
        print(f"  {code}: {verdict} — {fact}")

    hard = [
        code
        for code, _, _, verdict in list(checks) + list(mechanics)
        if verdict == "НЕ выполнен"
    ]
    if hard:
        print("невыполненные критерии: " + ", ".join(hard), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
