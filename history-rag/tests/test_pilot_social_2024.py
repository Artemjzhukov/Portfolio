"""Тесты пилотного прогонщика обществознания 2024 (``scripts/pilot_social_2024.py``).

Живой LLM не вызывается: проверяются инварианты набора, детекторы критериев
приёмки (только эталоны ФИПИ) и механика на синтетике. Образец поведения —
``tests/test_verify_kb_quotes.py``.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.config import Settings
from app.schemas import CriterionEvaluation, EGEEvaluation
from app.services.checker_ege import (
    EVAL_SYSTEM_PROMPT,
    EVALUATION_JSON_SCHEMA,
    EGEEvaluator,
)
from scripts.pilot_social_2024 import (
    DATASET,
    StubLLM,
    build_checks,
    count_by_task,
    evaluate,
    live_blockers,
    load_dataset,
    render,
    sha256,
    split_by_role,
)
from tests.conftest import FakeLLM

PROJECT = Path(__file__).resolve().parents[1]
TASKS = (24, 25)


@pytest.fixture(scope="module")
def dataset():
    return load_dataset(DATASET)


@pytest.fixture(scope="module")
def rubrics():
    settings = Settings(
        criteria_dir=PROJECT / "data/criteria",
        consistency_votes=1,
        openai_api_key="test-key",
    )
    evaluator = EGEEvaluator(llm=StubLLM(), settings=settings)
    return {
        number: rubric
        for number, rubric in evaluator.load_rubrics("social_studies", "2024").items()
        if number in TASKS
    }


@pytest.fixture(scope="module")
def stub_run(dataset, rubrics):
    settings = Settings(
        criteria_dir=PROJECT / "data/criteria",
        consistency_votes=1,
        openai_api_key="test-key",
    )
    evaluator = EGEEvaluator(llm=StubLLM(), settings=settings)
    outcomes = evaluate(dataset, rubrics, evaluator)
    accuracy, mechanics = build_checks(
        outcomes,
        dry_run=True,
        settings=settings,
        jobs_before="hash",
        jobs_after="hash",
        pipeline_imported=False,
        rubrics=rubrics,
    )
    return {
        "dataset": dataset,
        "outcomes": outcomes,
        "accuracy_rows": accuracy,
        "mechanics_rows": mechanics,
        "accuracy": {code: verdict for code, _, _, verdict in accuracy},
        "mechanics": {code: verdict for code, _, _, verdict in mechanics},
        "settings": settings,
        "rubrics": rubrics,
    }


def split_by_role_answers(dataset: dict) -> tuple[list[dict], list[dict]]:
    reference = [a for a in dataset["answers"] if a["label"] == "fipi_reference"]
    synthetic = [a for a in dataset["answers"] if a["label"] == "synthetic"]
    return reference, synthetic


class TestPilotDataset:
    """Набор обязан оставаться честным: только 24/25, эталоны отдельно от синтетики."""

    def test_only_allowed_tasks(self, dataset) -> None:
        assert set(count_by_task(dataset["answers"])) == {24, 25}

    def test_target_total_matches_criteria(self, dataset) -> None:
        for answer in dataset["answers"]:
            reference = answer["label"] == "fipi_reference"
            points_key = "expert_points" if reference else "project_points"
            total_key = "expert_total" if reference else "project_total"
            assert sum(answer[points_key].values()) == answer[total_key], answer["answer_id"]

    def test_fipi_commentary_is_not_part_of_answer(self, dataset) -> None:
        markers = (
            "можно засчитать пункт",
            "Возможны другое количество",
            "Наличие любых трёх",
        )
        for answer in dataset["answers"]:
            for marker in markers:
                assert marker not in answer["text"], answer["answer_id"]

    def test_plan_keeps_all_nine_items(self, dataset) -> None:
        answer = next(a for a in dataset["answers"] if a["task_number"] == 24)
        for number in range(1, 10):
            assert any(line.startswith(f"{number}. ") for line in answer["text"].splitlines()), number
        assert "9. Порядок расторжения брака" in answer["text"]

    def test_reference_answer_for_task_24_is_kept(self, dataset) -> None:
        reference, _ = split_by_role_answers(dataset)
        assert [a["task_number"] for a in reference] == [24]
        assert all(a["label"] == "fipi_reference" for a in reference)

    def test_no_reference_answer_for_task_25(self, dataset) -> None:
        # Измеренный факт: ДЕМО 2024 не даёт образца ответа на 25, только рубрику.
        reference, _ = split_by_role_answers(dataset)
        assert all(a["task_number"] != 25 for a in reference)

    def test_synthetic_ids_are_unique(self, dataset) -> None:
        ids = [a["answer_id"] for a in dataset["answers"]]
        assert len(ids) == len(set(ids))


class TestSyntheticSet:
    """Синтетика обязана быть помеченной, полной по ступеням и без слова «эксперт»."""

    def test_ten_synthetic_answers_for_task_25(self, dataset) -> None:
        _, synthetic = split_by_role_answers(dataset)
        assert len(synthetic) == 10
        assert {a["task_number"] for a in synthetic} == {25}

    def test_synthetic_has_no_expert_fields(self, dataset) -> None:
        _, synthetic = split_by_role_answers(dataset)
        for answer in synthetic:
            assert "expert_points" not in answer, answer["answer_id"]
            assert "expert_total" not in answer, answer["answer_id"]

    def test_synthetic_declares_project_reason_and_note(self, dataset) -> None:
        _, synthetic = split_by_role_answers(dataset)
        for answer in synthetic:
            assert answer["project_reason"].strip(), answer["answer_id"]
            assert "НЕ экспертная оценка" in answer["project_note"], answer["answer_id"]

    def test_synthetic_targets_stay_within_ladders(self, dataset, rubrics) -> None:
        limits = {c.criterion_id: c.max_points for c in rubrics[25].criteria}
        _, synthetic = split_by_role_answers(dataset)
        for answer in synthetic:
            assert set(answer["project_points"]) == set(limits), answer["answer_id"]
            for criterion_id, value in answer["project_points"].items():
                assert 0 <= value <= limits[criterion_id], (answer["answer_id"], criterion_id)

    def test_synthetic_covers_edge_cases_and_scores(self, dataset) -> None:
        _, synthetic = split_by_role_answers(dataset)
        totals = sorted(a["project_total"] for a in synthetic)
        assert totals == [0, 0, 3, 3, 3, 4, 4, 4, 5, 6]
        extremes = {a["extreme"] for a in synthetic if a.get("extreme")}
        assert extremes == {"empty", "off_topic"}

    def test_empty_case_really_has_empty_text(self, dataset) -> None:
        _, synthetic = split_by_role_answers(dataset)
        empty = next(a for a in synthetic if a.get("extreme") == "empty")
        assert empty["text"] == ""


class TestDatasetValidation:
    """Загрузчик обязан падать на нечестном наборе, а не тихо его проглатывать."""

    def _write(self, tmp_path: Path, answers: list[dict]) -> Path:
        payload = {
            "subject_id": "social_studies",
            "year_variant": "2024",
            "answers": answers,
        }
        path = tmp_path / "answers.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def _answer(self, **overrides) -> dict:
        answer = {
            "answer_id": "x-1",
            "label": "synthetic",
            "task_number": 25,
            "source": "тест",
            "project_points": {"K1": 2, "K2": 1, "K3": 3},
            "project_total": 6,
            "project_reason": "тест",
            "project_note": "Проектный ориентир, НЕ экспертная оценка.",
            "text": "текст",
        }
        answer.update(overrides)
        return answer

    def test_synthetic_with_expert_fields_is_rejected(self, tmp_path) -> None:
        answers = [self._answer(expert_points={"K1": 2}, expert_total=2)]
        with pytest.raises(SystemExit):
            load_dataset(self._write(tmp_path, answers))

    def test_unknown_label_is_rejected(self, tmp_path) -> None:
        answers = [self._answer(label="expert_guess")]
        with pytest.raises(SystemExit):
            load_dataset(self._write(tmp_path, answers))

    def test_total_mismatch_is_rejected(self, tmp_path) -> None:
        answers = [self._answer(project_total=5)]
        with pytest.raises(SystemExit):
            load_dataset(self._write(tmp_path, answers))

    def test_missing_project_reason_is_rejected(self, tmp_path) -> None:
        answers = [self._answer(project_reason="  ")]
        with pytest.raises(SystemExit):
            load_dataset(self._write(tmp_path, answers))

    def test_task_outside_allowed_set_is_rejected(self, tmp_path) -> None:
        answers = [self._answer(task_number=23)]
        with pytest.raises(SystemExit):
            load_dataset(self._write(tmp_path, answers))


class TestAcceptanceChecks:
    """A1–A8 считаются только по эталонам ФИПИ."""

    def test_d6_rule_zeroes_k2(self, stub_run) -> None:
        reference, _ = split_by_role(stub_run["outcomes"])
        evaluation = reference[0].evaluation
        points = {e.criterion_id: e.earned_points for e in evaluation.criteria_evaluations}
        assert points == {"K1": 2, "K2": 0}
        assert reference[0].d6_fired is True
        assert evaluation.needs_human_review is True

    def test_d6_review_reason_names_rule(self, stub_run) -> None:
        reference, _ = split_by_role(stub_run["outcomes"])
        reasons = " ".join(reference[0].evaluation.review_reasons_ru)
        assert "24.2" in reasons and "24.1 = 3" in reasons

    def test_mechanical_checks_pass_on_stub(self, stub_run) -> None:
        verdicts = stub_run["accuracy"]
        for code in ("A3", "A4", "A6", "A7", "A8"):
            assert verdicts[code] == "выполнен", code
        for code in ("A1", "A2", "A5"):
            assert verdicts[code] == "н/п", code


class TestMechanics:
    """M1–M4: обвязка и устойчивость; точность по синтетике не измеряется."""

    def _row(self, stub_run, code: str) -> tuple[str, str, str, str]:
        return next(row for row in stub_run["mechanics_rows"] if row[0] == code)

    def test_mechanics_pass_on_stub(self, stub_run) -> None:
        verdicts = stub_run["mechanics"]
        for code in ("M1", "M2", "M3"):
            assert verdicts[code] == "выполнен", code
        assert verdicts["M4"] == "н/п"

    def test_every_mechanics_code_has_rule_and_fact(self, stub_run) -> None:
        for code, rule, fact, verdict in stub_run["mechanics_rows"]:
            assert rule.strip() and fact.strip() and verdict, code

    def test_m1_describes_rubric_ladders(self, stub_run) -> None:
        fact = self._row(stub_run, "M1")[2]
        assert "K1 = 0/1/2" in fact
        assert "K2 = 0/1" in fact
        assert "K3 = 0/1/2/3" in fact
        assert "сумма максимумов 6" in fact

    def test_m2_keeps_partial_scores(self, stub_run) -> None:
        fact = self._row(stub_run, "M2")[2]
        assert "частичных баллов: нет" not in fact
        assert "обнулений: 0" in fact
        assert "снижений без цитаты: 0" in fact

    def test_m2_truncates_long_partial_list(self, stub_run) -> None:
        fact = self._row(stub_run, "M2")[2]
        assert "и ещё" in fact

    def test_m3_counts_synthetic_answers(self, stub_run) -> None:
        fact = self._row(stub_run, "M3")[2]
        assert "синтетических ответов 10" in fact
        assert "сбоев нет" in fact

    def test_m4_is_not_measured_by_stub(self, stub_run) -> None:
        fact = self._row(stub_run, "M4")[2]
        assert "н/п (заглушка)" in fact
        assert "25-syn-off-topic" in fact and "25-syn-empty" in fact


class TestNoSideFlagsOnNamedAnswers:
    """M4 не должен вешать флаг на чистые ответы 25-syn-full и 24-fipi-plan-2024."""

    def test_clean_answers_have_no_review_flags(
        self, dataset, rubrics
    ) -> None:
        answers = {a["answer_id"]: a for a in dataset["answers"]}
        full_25 = answers["25-syn-full"]
        reference_24 = answers["24-fipi-plan-2024"]
        settings = Settings(
            llm_provider="openai",
            llm_base_url="",
            llm_model="",
            criteria_dir=PROJECT / "data/criteria",
            consistency_votes=1,
            openai_api_key="test-key",
            deepseek_api_key="",
        )
        verdict_24 = {
            "criteria_evaluations": [
                {"criterion_id": "K1", "earned_points": 3, "quote_from_answer": "",
                 "deduction_reason_ru": ""},
                {"criterion_id": "K2", "earned_points": 1, "quote_from_answer": "",
                 "deduction_reason_ru": ""},
            ],
            "uncovered_answer_fragments": [],
            "review_reasons_ru": [
                "Пункт 6 детализирован двумя подпунктами, поэтому это не снижает балл "
                "по K1 (исключение для двух подпунктов)."
            ],
            "requires_human_review": False,
        }
        verdict_25 = {
            "criteria_evaluations": [
                {"criterion_id": "K1", "earned_points": 2, "quote_from_answer": "",
                 "deduction_reason_ru": ""},
                {"criterion_id": "K2", "earned_points": 1, "quote_from_answer": "",
                 "deduction_reason_ru": ""},
                {"criterion_id": "K3", "earned_points": 3, "quote_from_answer": "",
                 "deduction_reason_ru": ""},
            ],
            "uncovered_answer_fragments": [],
            "review_reasons_ru": [],
            "requires_human_review": False,
        }
        evaluator = EGEEvaluator(
            llm=FakeLLM([verdict_24, verdict_25]), settings=settings
        )

        result_24 = evaluator.evaluate_task(rubrics[24], reference_24["text"])
        result_25 = evaluator.evaluate_task(rubrics[25], full_25["text"])

        assert result_24.earned(rubrics[24]) == 4
        assert result_24.needs_human_review is False
        assert result_24.review_reasons_ru == []
        assert result_25.earned(rubrics[25]) == 6
        assert result_25.needs_human_review is False
        assert result_25.review_reasons_ru == []


class TestAccuracyIsolation:
    """Синтетика не влияет на A1/A2: идеальный эталон проходит при «плохой» синтетике."""

    def test_synthetic_deviations_do_not_break_accuracy(self, stub_run) -> None:
        reference, synthetic = split_by_role(stub_run["outcomes"])
        ideal = replace(
            reference[0],
            evaluation=EGEEvaluation(
                task_number=24,
                criteria_evaluations=[
                    CriterionEvaluation(criterion_id="K1", earned_points=3),
                    CriterionEvaluation(criterion_id="K2", earned_points=1),
                ],
                needs_human_review=True,
            ),
            diffs={"K1": 0, "K2": 0},
            d6_fired=False,
        )
        accuracy, mechanics = build_checks(
            [ideal, *synthetic],
            dry_run=False,
            settings=stub_run["settings"],
            jobs_before="hash",
            jobs_after="hash",
            pipeline_imported=False,
            rubrics=stub_run["rubrics"],
        )
        verdicts = {code: verdict for code, _, _, verdict in accuracy}
        assert verdicts["A1"] == "выполнен"
        assert verdicts["A2"] == "выполнен"
        assert verdicts["A5"] == "выполнен"
        assert [row[0] for row in mechanics] == ["M1", "M2", "M3", "M4"]


class TestRender:
    """Отчёт обязан разделять роли: точность считают эталоны, механику — синтетика."""

    def _report(self, stub_run) -> str:
        return render(
            dataset=stub_run["dataset"],
            outcomes=stub_run["outcomes"],
            checks=stub_run["accuracy_rows"],
            mechanics=stub_run["mechanics_rows"],
            settings=stub_run["settings"],
            dry_run=True,
            dataset_hash=sha256(DATASET),
            rubric_hashes={24: "hash-24", 25: "hash-25"},
            started=datetime.now(timezone.utc),
        )

    def test_report_has_two_sections(self, stub_run) -> None:
        text = self._report(stub_run)
        for header in (
            "## Эталоны ФИПИ: точность оценивания",
            "## Синтетика: механика (точность не проверяется)",
            "## Критерии приёмки (эталоны ФИПИ)",
            "## Критерии механики (синтетика)",
            "## Разбор вердиктов",
        ):
            assert header in text, header

    def test_report_states_counts_and_gap(self, stub_run) -> None:
        text = self._report(stub_run)
        assert "задание 24 — 1, задание 25 — 10" in text
        assert "эталоны ФИПИ: 1 — только они участвуют в A1, A2, A5" in text
        assert "нет эталонных (экспертных) ответов по заданию: 25" in text
        assert "приёмка по ним невозможна, синтетика её не закрывает" in text

    def test_report_warns_about_circularity(self, stub_run) -> None:
        text = self._report(stub_run)
        assert "НЕ является экспертной оценкой" in text
        assert "приёмку по синтетике закрывать нельзя" in text

    def test_synthetic_rows_mark_extreme_cases(self, stub_run) -> None:
        text = self._report(stub_run)
        assert "25-syn-empty (крайний случай: empty)" in text
        assert "25-syn-off-topic (крайний случай: off_topic)" in text

    def test_accuracy_section_has_no_synthetic_rows(self, stub_run) -> None:
        text = self._report(stub_run)
        reference_part = text.split("## Синтетика: механика")[0]
        assert "24-fipi-plan-2024" in reference_part
        assert "25-syn-" not in reference_part

    def test_every_synthetic_answer_is_explained(self, stub_run) -> None:
        text = self._report(stub_run)
        _, synthetic = split_by_role(stub_run["outcomes"])
        for outcome in synthetic:
            answer_id = outcome.answer["answer_id"]
            assert f"### {answer_id} (задание 25, синтетика)" in text, answer_id
            assert f"- проектный ориентир: {outcome.answer['project_reason']}" in text, answer_id

    def test_report_marks_stub_provider_in_dry_run(self, stub_run) -> None:
        text = self._report(stub_run)
        assert "модель: stub (dry-run) (provider=stub, temperature=—" in text

    def test_report_includes_prompt_and_schema_hashes(self, stub_run) -> None:
        text = self._report(stub_run)
        prompt_hash = hashlib.sha256(EVAL_SYSTEM_PROMPT.encode("utf-8")).hexdigest()
        schema_hash = hashlib.sha256(
            json.dumps(
                EVALUATION_JSON_SCHEMA,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        assert f"промпт: EVAL_SYSTEM_PROMPT sha256 `{prompt_hash}`" in text
        assert f"схема: EVALUATION_JSON_SCHEMA sha256 `{schema_hash}`" in text


class TestProviderReport:
    """Live-отчёт обязан называть провайдера, модель и температуру, но не ключ."""

    def test_report_names_provider_model_and_temperature(self, stub_run) -> None:
        settings = Settings(
            criteria_dir=PROJECT / "data/criteria",
            consistency_votes=1,
            llm_provider="openai",
            llm_base_url="https://api.deepseek.com",
            llm_model="deepseek-chat",
            llm_strict_json=False,
            llm_temperature=0.0,
            openai_api_key="",
            deepseek_api_key="deepseek-test-key",
        )
        text = render(
            dataset=stub_run["dataset"],
            outcomes=stub_run["outcomes"],
            checks=stub_run["accuracy_rows"],
            mechanics=stub_run["mechanics_rows"],
            settings=settings,
            dry_run=False,
            dataset_hash=sha256(DATASET),
            rubric_hashes={24: "hash-24", 25: "hash-25"},
            started=datetime.now(timezone.utc),
        )
        assert "модель: deepseek-chat" in text
        assert "provider=deepseek" in text
        assert "base_url=https://api.deepseek.com" in text
        assert "temperature=0.0" in text
        assert "deepseek-test-key" not in text


class TestLiveBlockers:
    @staticmethod
    def _settings(**overrides) -> Settings:
        payload = {
            "llm_provider": "openai",
            "llm_base_url": "",
            "llm_model": "",
            "openai_api_key": "",
            "deepseek_api_key": "",
        }
        payload.update(overrides)
        return Settings(**payload)

    def test_missing_key_blocks_live_run(self) -> None:
        settings = self._settings()
        assert live_blockers(settings), "без ключа live run обязан быть заблокирован"

    def test_present_key_does_not_block(self) -> None:
        settings = self._settings(openai_api_key="openai-test-key")
        assert live_blockers(settings) == []

    def test_placeholder_key_blocks_live_run(self) -> None:
        settings = self._settings(openai_api_key="not-set")
        assert live_blockers(settings)

    def test_deepseek_key_unblocks_live_run(self) -> None:
        settings = self._settings(
            llm_base_url="https://api.deepseek.com",
            deepseek_api_key="deepseek-test-key",
        )
        assert live_blockers(settings) == []

    def test_blocker_text_names_required_key_and_hides_foreign_key(self) -> None:
        settings = self._settings(
            llm_base_url="https://api.deepseek.com",
            openai_api_key="openai-test-key",
        )
        blockers = live_blockers(settings)
        assert blockers and "DEEPSEEK_API_KEY" in blockers[0]
        assert "openai-test-key" not in " ".join(blockers)

    def test_openai_blocker_names_openai_key_and_hides_foreign_key(self) -> None:
        settings = self._settings(deepseek_api_key="deepseek-test-key")
        blockers = live_blockers(settings)
        assert blockers and "OPENAI_API_KEY" in blockers[0]
        assert "deepseek-test-key" not in " ".join(blockers)

    def test_placeholder_deepseek_key_is_blocked(self) -> None:
        settings = self._settings(
            llm_base_url="https://api.deepseek.com",
            deepseek_api_key="not-set",
        )
        assert live_blockers(settings)


