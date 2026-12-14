"""Rubric-based AI-оценщик ЕГЭ (часть 2) + загрузка рубрик из JSON.

Защита от галлюцинаций при снижении баллов:
- Structured Outputs со строгой JSON-схемой;
- дискретные ступени (deduction_ladder) вместо «придуманных» баллов;
- обязательная дословная цитата ученика для любого снижения;
- санити-чеки и валидация в Pydantic, retry, флаг needs_human_review;
- межкритериальные правила ФИПИ детерминированно (app/rules.py, решение D6);
- фактчек сниженных критериев через RAG-хранилище.
"""

from __future__ import annotations

import logging
import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path

from app.config import Settings
from app.rules import apply_cross_criterion_rules
from app.schemas import (
    CriterionEvaluation,
    EGEEvaluation,
    RubricCriterion,
    TaskRubric,
    validate_evaluation,
)
from app.services.llm import LLMClient, LLMVerdictError

logger = logging.getLogger(__name__)

EVAL_SYSTEM_PROMPT = (
    "Ты — строгий и беспристрастный эксперт ЕГЭ. Оценивай ответ ученика ИСКЛЮЧИТЕЛЬНО "
    "по перечисленным критериям и их ступеням начисления баллов.\n"
    "Жёсткие правила:\n"
    "1. earned_points может быть ТОЛЬКО значением одной из ступеней критерия.\n"
    "2. Если снижаешь балл — ОБЯЗАТЕЛЬНО приведи дословную цитату из ответа ученика "
    "(quote_from_answer) и причину по-русски (deduction_reason_ru).\n"
    "3. Если не можешь процитировать место в ответе, где нарушен критерий, — НЕ СНИЖАЙ балл.\n"
    "4. Не выдумывай факты и не приписывай ученику ошибок, которых нет в его тексте. "
    "При сомнении в факте или оценке — поставь earned_points по лучшей ступени, "
    "requires_human_review=true и укажи сомнение в review_reasons_ru. "
    "Если уверенно применил правило/исключение и просто поясняешь, почему балл не снижен, — "
    "requires_human_review=false и review_reasons_ru=[].\n"
    "5. Ответ верни строго в JSON по схеме."
)

# Строгая JSON-схема для Structured Outputs (OpenAI strict mode):
# все поля required, additionalProperties=false.
EVALUATION_JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "criteria_evaluations", "uncovered_answer_fragments",
        "review_reasons_ru", "requires_human_review",
    ],
    "properties": {
        "criteria_evaluations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "criterion_id", "earned_points", "quote_from_answer", "deduction_reason_ru",
                ],
                "properties": {
                    "criterion_id": {"type": "string", "pattern": "^K\\d+$"},
                    "earned_points": {"type": "integer", "minimum": 0},
                    "quote_from_answer": {"type": "string"},
                    "deduction_reason_ru": {"type": "string"},
                },
            },
        },
        "uncovered_answer_fragments": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Части ответа ученика, не покрытые ни одним критерием.",
        },
        "review_reasons_ru": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Только содержательные причины сомнения/ручной проверки. "
            "Не пояснения, почему балл не снижен.",
        },
        "requires_human_review": {
            "type": "boolean",
            "description": "true только если модель сама сомневается в оценке или просит "
            "проверку преподавателя; false, если оценка уверенная (включая неприменённые снижения).",
        },
    },
}


class RubricNotFound(LookupError):
    """Рубрика для предмета/задания отсутствует в data/criteria."""


@dataclass
class _EvaluationAttempt:
    """Результат одного вызова LLM: критерии + сигналы модели для ревью."""

    verdicts: list[CriterionEvaluation]
    review_reasons: list[str] = field(default_factory=list)
    uncovered_answer_fragments: list[str] = field(default_factory=list)
    requires_human_review: bool = False


def _clean_text_list(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    cleaned: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            cleaned.append(item.strip())
    return cleaned


class EGEEvaluator:
    def __init__(self, llm: LLMClient, settings: Settings, factcheck=None) -> None:
        """
        Args:
            factcheck: объект с методом check(quote: str, topics: list[str]) -> str | None
                       (None = факт не подтверждён хранилищем -> ручная проверка).
        """
        self.llm = llm
        self.s = settings
        self.factcheck = factcheck

    # ------------------------------------------------------------------
    # Загрузка рубрик
    # ------------------------------------------------------------------

    def load_rubrics(self, subject_id: str, year_variant: str | None = None) -> dict[int, TaskRubric]:
        """Рубрики предмета строго по запрошенному году варианта (D7b).

        Правило выбора для задания N:

        * ``task_{N}_{год}.json`` — запрошенный год есть, берём именно его;
        * ``task_{N}.json`` — файл без года = «универсальная» рубрика, годится
          под любой запрос (явный путь, а не подстановка);
        * файла запрошенного года нет и файла без года нет — задания нет в
          результате: оценка невозможна, вызывающий код обязан поднять
          ``needs_human_review``. Рубрика другого года НЕ подставляется:
          максимум и ступени между годами меняются (25: 6 баллов в 2024 против
          4 в 2022), и подстановка давала тихо завышенный балл.

        ``year_variant = None`` означает «год не запрошен»: тогда берётся файл
        без года, а при его отсутствии — единственный имеющийся вариант (он
        однозначен). Несколько вариантов без указания года — не угадываем.

        Несовпадение года внутри файла с именем (когда год в имени есть) —
        громкая ошибка, а не тихая неверная оценка.
        """
        rubric_dir = Path(self.s.criteria_dir) / subject_id
        if not rubric_dir.is_dir():
            return {}
        by_number: dict[int, dict[str, Path]] = {}
        for path in sorted(rubric_dir.glob("task_*.json")):
            match = re.fullmatch(r"task_(\d+)(?:_(.+))?\.json", path.name)
            if not match:
                continue
            number = int(match.group(1))
            year = match.group(2)  # None = файл без года
            by_number.setdefault(number, {})[year or ""] = path
        rubrics: dict[int, TaskRubric] = {}
        for number, variants in by_number.items():
            chosen: Path | None
            if year_variant:
                chosen = variants.get(year_variant)
                if chosen is None and "" in variants:
                    chosen = variants[""]
                    logger.info(
                        "rubric %s task %d: рубрики года %s нет, взят файл без года %s",
                        subject_id, number, year_variant, chosen.name,
                    )
                if chosen is None:
                    logger.warning(
                        "rubric %s task %d: рубрики года %s нет и файла без года нет — "
                        "задание без рубрики, нужна ручная проверка",
                        subject_id, number, year_variant,
                    )
                    continue
            elif "" in variants:
                chosen = variants[""]
            elif len(variants) == 1:
                chosen = next(iter(variants.values()))
                logger.info(
                    "rubric %s task %d: год не запрошен, взят единственный вариант %s",
                    subject_id, number, chosen.name,
                )
            else:
                logger.warning(
                    "rubric %s task %d: год не запрошен, вариантов несколько (%s) — "
                    "задание без рубрики, нужна ручная проверка",
                    subject_id, number, ", ".join(sorted(variants)),
                )
                continue
            rubric = TaskRubric.model_validate_json(chosen.read_text(encoding="utf-8"))
            if rubric.subject_id != subject_id:
                raise ValueError(
                    f"{chosen}: subject_id в файле ('{rubric.subject_id}') != папке ('{subject_id}')"
                )
            file_year = re.fullmatch(r"task_\d+_(.+)\.json", chosen.name)
            if file_year and rubric.year_variant != file_year.group(1):
                raise ValueError(
                    f"{chosen}: year_variant внутри ('{rubric.year_variant}') != году в имени ('{file_year.group(1)}')"
                )
            if rubric.task_number != number:
                raise ValueError(
                    f"{chosen}: task_number внутри ({rubric.task_number}) != номеру в имени ({number})"
                )
            rubrics[rubric.task_number] = rubric
        return rubrics

    # ------------------------------------------------------------------
    # Промпт
    # ------------------------------------------------------------------

    def _build_user_prompt(self, rubric: TaskRubric, student_answer: str) -> str:
        lines = [
            f"Предмет: {rubric.subject_id}. Задание {rubric.task_number} "
            f"(часть {rubric.part}), максимум {rubric.max_points} балл(а).\n",
            "КРИТЕРИИ И СТУПЕНИ БАЛЛОВ:",
        ]
        for crit in rubric.criteria:
            lines.append(f"\n{crit.criterion_id} — {crit.title_ru} (максимум {crit.max_points}):")
            lines.append(f"  Описание: {crit.description_ru}")
            lines.append(crit.ladder_text())
        lines.append("\nОТВЕТ УЧЕНИКА (транскрипция, дословно):\n" + student_answer)
        lines.append("\nОцени каждый критерий (K1, K2, ...) строго по ступеням. Верни JSON по схеме.")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Оценка одного задания
    # ------------------------------------------------------------------

    def evaluate_task(self, rubric: TaskRubric, student_answer: str) -> EGEEvaluation:
        if not student_answer.strip():
            reason = "Ответ на задание отсутствует (пустой)."
            return EGEEvaluation(
                task_number=rubric.task_number,
                criteria_evaluations=[
                    CriterionEvaluation(
                        criterion_id=c.criterion_id, earned_points=0,
                        deduction_reason_ru=reason,
                    )
                    for c in rubric.criteria
                ],
                needs_human_review=True,
                review_reasons_ru=[reason],
            )

        attempt = self._evaluate_once(rubric, student_answer)
        verdicts = attempt.verdicts
        problems = self._collect_problems(rubric, verdicts)

        if problems:  # одна повторная попытка с явным перечнем проблем
            attempt = self._evaluate_once(rubric, student_answer, problems=problems)
            verdicts = attempt.verdicts
            problems = self._collect_problems(rubric, verdicts)

        # Полностью невалидный вердикт после исчерпания попыток — техническая
        # ошибка (LLM_INVALID_VERDICT), а не 0 баллов ученику. Ноль остаётся
        # только результатом состоявшейся оценки.
        if not verdicts:
            raise LLMVerdictError(
                f"LLM_INVALID_VERDICT: task={rubric.task_number} "
                f"вердикт невалиден после 2 попыток: {'; '.join(problems) or 'пусто'}"
            )

        review_reasons: list[str] = list(problems)
        for reason in attempt.review_reasons:
            if reason not in review_reasons:
                review_reasons.append(reason)

        # Самосогласованность: спорные критерии (0 < earned < max) при votes > 1.
        if self.s.consistency_votes > 1:
            verdicts = self._reconcile_borderline(rubric, student_answer, verdicts)

        # Межкритериальные правила ФИПИ (D6): детерминированное обнуление
        # зависимого критерия. Место строгое: после сверки голосов (считаем по
        # итоговому баллу) и до фактчека (он считает deducted от earned_points).
        review_reasons.extend(apply_cross_criterion_rules(rubric, verdicts))

        # Фактчек сниженных критериев через RAG: только ДОБАВЛЯЕТ review-флаги,
        # баллы не меняет. Статусы: retrieval_hit / unconfirmed / unavailable / not_required.
        for ce in verdicts:
            crit = rubric.criterion(ce.criterion_id)
            deducted = crit.max_points - ce.earned_points
            if not (deducted > 0 and crit.factcheck_topics and ce.quote_from_answer.strip()):
                ce.factcheck_status = "not_required"
                continue
            if self.factcheck is None:
                ce.factcheck_status = "unavailable"
                review_reasons.append(
                    f"Фактчек по критерию {crit.criterion_id} не выполнен "
                    f"(factcheck_unavailable: зависимость factcheck не передана) "
                    f"— требуется проверка преподавателя."
                )
                continue
            outcome = self.factcheck.check_detailed(ce.quote_from_answer, crit.factcheck_topics)
            ce.factcheck_status = outcome.status
            if outcome.status == "unavailable":
                review_reasons.append(
                    f"Фактчек по критерию {crit.criterion_id} не выполнен "
                    f"({outcome.reason}) — требуется проверка преподавателя."
                )
            elif outcome.status == "unconfirmed":
                review_reasons.append(
                    f"По критерию {crit.criterion_id} релевантные материалы "
                    f"в хранилище не найдены (отсутствие материалов — это не опровержение) "
                    f"— требуется проверка преподавателя."
                )

        total_earned = sum(ce.earned_points for ce in verdicts)
        if total_earned == 0:
            zero_reason = (
                "Непустой ответ получил 0 баллов по всем критериям — "
                "требуется проверка преподавателя."
            )
            if zero_reason not in review_reasons:
                review_reasons.append(zero_reason)
            if attempt.uncovered_answer_fragments:
                fragments = "; ".join(attempt.uncovered_answer_fragments)
                review_reasons.append(
                    "Модель обнаружила в ответе фрагменты, не покрытые критериями "
                    f"(итог 0): {fragments}"
                )

        if review_reasons:
            # В лог не попадает текст ответа/фрагментов ученика — только количества.
            logger.warning(
                "task=%s needs human review: reasons=%d, uncovered_fragments=%d",
                rubric.task_number,
                len(review_reasons),
                len(attempt.uncovered_answer_fragments),
            )
        logger.info(
            "task=%s evaluated: earned=%d/%d",
            rubric.task_number, total_earned, rubric.max_points,
        )
        return EGEEvaluation(
            task_number=rubric.task_number,
            criteria_evaluations=verdicts,
            needs_human_review=bool(review_reasons),
            review_reasons_ru=review_reasons,
        )

    # ------------------------------------------------------------------

    def _evaluate_once(
        self, rubric: TaskRubric, student_answer: str, *, problems: list[str] | None = None
    ) -> _EvaluationAttempt:
        user_prompt = self._build_user_prompt(rubric, student_answer)
        if problems:
            user_prompt += "\n\nИСПРАВЬ ошибки предыдущей попытки:\n- " + "\n- ".join(problems)
        data = self.llm.chat(
            system=EVAL_SYSTEM_PROMPT,
            user=user_prompt,
            schema=EVALUATION_JSON_SCHEMA,
            schema_name="egee_evaluation",
        )
        by_id = {c.criterion_id: c for c in rubric.criteria}
        verdicts: list[CriterionEvaluation] = []
        for item in data.get("criteria_evaluations", []):
            try:
                ce = CriterionEvaluation.model_validate(item)
                crit = by_id.get(ce.criterion_id)
                if crit is None:
                    continue  # неизвестный критерий отбрасываем, попадёт в problems
                validate_evaluation(ce, crit)
                verdicts.append(ce)
            except (ValueError, KeyError):
                continue
        raw_review = data.get("requires_human_review")
        if "requires_human_review" not in data:
            logger.warning(
                "task=%s: модель не вернула requires_human_review — "
                "поле считается False, сигнал ручной проверки не получен",
                rubric.task_number,
            )
        elif not isinstance(raw_review, bool):
            logger.warning(
                "task=%s: requires_human_review не булев (%s) — поле считается False",
                rubric.task_number, type(raw_review).__name__,
            )
        requires_review = raw_review is True
        review_reasons = _clean_text_list(data.get("review_reasons_ru")) if requires_review else []
        if requires_review and not review_reasons:
            review_reasons = [
                "Модель сама отметила сомнение в оценке (requires_human_review=true)."
            ]
        return _EvaluationAttempt(
            verdicts=verdicts,
            review_reasons=review_reasons,
            uncovered_answer_fragments=_clean_text_list(data.get("uncovered_answer_fragments")),
            requires_human_review=requires_review,
        )

    def _collect_problems(
        self, rubric: TaskRubric, verdicts: list[CriterionEvaluation]
    ) -> list[str]:
        valid_ids = {c.criterion_id for c in rubric.criteria}
        seen = {ce.criterion_id for ce in verdicts}
        return [f"критерий {cid} не оценён или оценён невалидно" for cid in sorted(valid_ids - seen)]

    def _reconcile_borderline(
        self, rubric: TaskRubric, student_answer: str, verdicts: list[CriterionEvaluation]
    ) -> list[CriterionEvaluation]:
        borderline = [
            ce for ce in verdicts
            if 0 < ce.earned_points < rubric.criterion(ce.criterion_id).max_points
        ]
        if not borderline:
            return verdicts
        extra_votes = [
            self._evaluate_once(rubric, student_answer).verdicts
            for _ in range(self.s.consistency_votes - 1)
        ]
        reconciled: list[CriterionEvaluation] = []
        for ce in verdicts:
            if ce in borderline:
                same_crit = [v for vote in extra_votes for v in vote if v.criterion_id == ce.criterion_id]
                points = [ce.earned_points] + [v.earned_points for v in same_crit]
                median = int(statistics.median(points))
                winner = next((v for v in [ce, *same_crit] if v.earned_points == median), ce)
                reconciled.append(winner)
            else:
                reconciled.append(ce)
        return reconciled
