"""M4: сигналы модели и пустой бланк обязаны доходить до needs_human_review.

Проверяется только проводка флагов в ``EGEEvaluator.evaluate_task``: баллы и
детерминированные правила не меняются.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.config import Settings
from app.schemas import TaskRubric
from app.services.checker_ege import EGEEvaluator, EVALUATION_JSON_SCHEMA
from tests.conftest import FakeLLM

PROJECT = Path(__file__).resolve().parents[1]


@pytest.fixture
def checker_settings() -> Settings:
    return Settings(
        llm_provider="openai",
        llm_base_url="",
        llm_model="",
        llm_strict_json=True,
        openai_api_key="test-key",
        deepseek_api_key="",
        criteria_dir=PROJECT / "data/criteria",
        consistency_votes=1,
    )


@pytest.fixture
def rubrics(checker_settings) -> dict[int, TaskRubric]:
    evaluator = EGEEvaluator(llm=FakeLLM(), settings=checker_settings)
    loaded = evaluator.load_rubrics("social_studies", "2024")
    return {number: loaded[number] for number in (24, 25)}


def _full_verdict(task_number: int, **signals) -> dict:
    criteria = (
        [
            {"criterion_id": "K1", "earned_points": 3, "quote_from_answer": "",
             "deduction_reason_ru": ""},
            {"criterion_id": "K2", "earned_points": 1, "quote_from_answer": "",
             "deduction_reason_ru": ""},
        ]
        if task_number == 24
        else [
            {"criterion_id": "K1", "earned_points": 2, "quote_from_answer": "",
             "deduction_reason_ru": ""},
            {"criterion_id": "K2", "earned_points": 1, "quote_from_answer": "",
             "deduction_reason_ru": ""},
            {"criterion_id": "K3", "earned_points": 3, "quote_from_answer": "",
             "deduction_reason_ru": ""},
        ]
    )
    return {
        "criteria_evaluations": criteria,
        "uncovered_answer_fragments": signals.get("uncovered_answer_fragments", []),
        "review_reasons_ru": signals.get("review_reasons_ru", []),
        "requires_human_review": signals.get("requires_human_review", False),
    }


def _zero_verdict_25(fragments: list[str]) -> dict:
    return {
        "criteria_evaluations": [
            {"criterion_id": "K1", "earned_points": 0,
             "quote_from_answer": "цитата K1", "deduction_reason_ru": "Нет обоснования."},
            {"criterion_id": "K2", "earned_points": 0,
             "quote_from_answer": "цитата K2", "deduction_reason_ru": "Нет ответа на вопрос."},
            {"criterion_id": "K3", "earned_points": 0,
             "quote_from_answer": "цитата K3", "deduction_reason_ru": "Нет примеров."},
        ],
        "uncovered_answer_fragments": fragments,
        "review_reasons_ru": [],
        "requires_human_review": False,
    }


class TestM4ReviewSignals:
    def test_model_review_reasons_raise_flag_without_changing_scores(
        self, checker_settings, rubrics
    ) -> None:
        reason = "Модель сомневается в примере про семью."
        llm = FakeLLM([_full_verdict(
            25, review_reasons_ru=[reason], requires_human_review=True
        )])
        evaluator = EGEEvaluator(llm=llm, settings=checker_settings)

        result = evaluator.evaluate_task(rubrics[25], "Ответ ученика по заданию 25.")

        assert result.earned(rubrics[25]) == 6
        assert result.needs_human_review is True
        assert reason in result.review_reasons_ru
        assert len(llm.calls) == 1

    def test_formal_reasons_without_model_doubt_do_not_raise_flag(
        self, checker_settings, rubrics
    ) -> None:
        formal = (
            "Пункт 6 детализирован двумя подпунктами, поэтому это не снижает балл "
            "по K1 (исключение для двух подпунктов)."
        )
        llm = FakeLLM([_full_verdict(
            24, review_reasons_ru=[formal], requires_human_review=False
        )])
        evaluator = EGEEvaluator(llm=llm, settings=checker_settings)

        result = evaluator.evaluate_task(rubrics[24], "Ответ ученика по заданию 24.")

        assert result.earned(rubrics[24]) == 4
        assert result.needs_human_review is False
        assert result.review_reasons_ru == []

    def test_model_flag_without_reason_still_raises_flag_with_fallback(
        self, checker_settings, rubrics
    ) -> None:
        llm = FakeLLM([_full_verdict(25, requires_human_review=True)])
        evaluator = EGEEvaluator(llm=llm, settings=checker_settings)

        result = evaluator.evaluate_task(rubrics[25], "Ответ ученика по заданию 25.")

        assert result.earned(rubrics[25]) == 6
        assert result.needs_human_review is True
        assert any("requires_human_review=true" in r for r in result.review_reasons_ru)

    def test_empty_answer_sets_flag_and_reason_without_calling_llm(
        self, checker_settings, rubrics
    ) -> None:
        llm = FakeLLM()
        evaluator = EGEEvaluator(llm=llm, settings=checker_settings)

        result = evaluator.evaluate_task(rubrics[25], " \n\t ")

        assert result.earned(rubrics[25]) == 0
        assert result.needs_human_review is True
        assert any("пустой" in reason for reason in result.review_reasons_ru)
        assert llm.calls == []

    def test_uncovered_fragments_with_zero_total_raise_flag(
        self, checker_settings, rubrics
    ) -> None:
        fragment = "Ученик пишет о другом явлении."
        llm = FakeLLM([_zero_verdict_25([fragment])])
        evaluator = EGEEvaluator(llm=llm, settings=checker_settings)

        result = evaluator.evaluate_task(rubrics[25], "Ответ не по теме.")

        assert result.earned(rubrics[25]) == 0
        assert result.needs_human_review is True
        assert any(fragment in reason for reason in result.review_reasons_ru)

    def test_zero_total_without_fragments_raises_flag_deterministically(
        self, checker_settings, rubrics
    ) -> None:
        llm = FakeLLM([_zero_verdict_25([])])
        evaluator = EGEEvaluator(llm=llm, settings=checker_settings)

        result = evaluator.evaluate_task(rubrics[25], "Ответ не по теме.")

        assert result.earned(rubrics[25]) == 0
        assert result.needs_human_review is True
        assert any(
            "0 баллов" in reason and "проверка преподавателя" in reason
            for reason in result.review_reasons_ru
        )

    def test_uncovered_fragment_text_is_not_logged(
        self, checker_settings, rubrics, caplog
    ) -> None:
        fragment = "Ученик пишет о другом явлении."
        llm = FakeLLM([_zero_verdict_25([fragment])])
        evaluator = EGEEvaluator(llm=llm, settings=checker_settings)

        with caplog.at_level(logging.WARNING):
            result = evaluator.evaluate_task(rubrics[25], "Ответ не по теме.")

        assert result.needs_human_review is True
        assert fragment not in caplog.text
        assert "uncovered_fragments=1" in caplog.text

    def test_missing_requires_human_review_logs_warning_and_defaults_false(
        self, checker_settings, rubrics, caplog
    ) -> None:
        payload = _full_verdict(25)
        payload.pop("requires_human_review")
        llm = FakeLLM([payload])
        evaluator = EGEEvaluator(llm=llm, settings=checker_settings)

        with caplog.at_level(logging.WARNING):
            result = evaluator.evaluate_task(rubrics[25], "Ответ ученика по заданию 25.")

        assert result.earned(rubrics[25]) == 6
        assert result.needs_human_review is False
        assert any(
            "requires_human_review" in record.getMessage() for record in caplog.records
        )

    @pytest.mark.parametrize("task_number", [24, 25])
    def test_full_score_with_empty_model_signals_has_no_side_flags(
        self, checker_settings, rubrics, task_number
    ) -> None:
        llm = FakeLLM([_full_verdict(task_number)])
        evaluator = EGEEvaluator(llm=llm, settings=checker_settings)

        result = evaluator.evaluate_task(rubrics[task_number], "Полный ответ ученика.")

        assert result.earned(rubrics[task_number]) == rubrics[task_number].max_points
        assert result.needs_human_review is False
        assert result.review_reasons_ru == []


class TestOpenAIStrictSchema:
    """Локальная проверка strict-схемы OpenAI без сетевого вызова API.

    Нет ключа OPENAI_API_KEY — приёмочный вызов API не выполнялся; тест
    проверяет обязательные требования strict mode к объектам и допустимые
    ключевые слова поддерживаемого подмножества JSON Schema.
    """

    SUPPORTED_KEYWORDS = {
        "type", "properties", "required", "additionalProperties", "items",
        "description", "pattern", "minimum", "enum", "anyOf",
    }

    def _check(self, node: dict) -> None:
        assert "type" in node
        assert set(node) <= self.SUPPORTED_KEYWORDS, set(node) - self.SUPPORTED_KEYWORDS
        if node["type"] == "object":
            assert node.get("additionalProperties") is False
            properties = node.get("properties", {})
            assert set(node.get("required", [])) == set(properties)
            for child in properties.values():
                self._check(child)
        elif node["type"] == "array":
            self._check(node["items"])

    def test_evaluation_schema_is_valid_for_openai_strict_mode(self) -> None:
        self._check(EVALUATION_JSON_SCHEMA)
        properties = EVALUATION_JSON_SCHEMA["properties"]
        assert "requires_human_review" in EVALUATION_JSON_SCHEMA["required"]
        assert properties["requires_human_review"]["type"] == "boolean"
        assert properties["review_reasons_ru"]["type"] == "array"
        assert properties["review_reasons_ru"]["items"] == {"type": "string"}
