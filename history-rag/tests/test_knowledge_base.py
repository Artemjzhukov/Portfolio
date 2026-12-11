"""Тесты Assessment Knowledge Base: схемы, резолв по годам, исключение unverified.

Проверяем главное обещание дизайна: неверифицированные записи НЕ попадают в
выдачу, а резолв subject/year/task_number -> type_id идёт строго по маппингу
года, без тихого fallback на «последний известный» вариант.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.kb_schemas import (
    ExamYear,
    ExamYearRegistry,
    FormatChange,
    FormatChangeRegistry,
    TaskType,
    TaskTypeRegistry,
)
from app.services.knowledge_base import AssessmentKnowledgeBase, KnowledgeBaseError

KB_DIR = Path("data/kb")


# ---------------------------------------------------------------------------
# Схемы
# ---------------------------------------------------------------------------


class TestSchemas:
    def test_verified_record_requires_citation(self):
        with pytest.raises(ValidationError, match="citation"):
            ExamYear(year=2025, status="internal", structure={})

    def test_unverified_record_may_omit_citation(self):
        rec = ExamYear(year=2024, status="unverified", structure={})
        assert rec.is_retrieval_ready is False

    def test_official_with_citation_ready(self):
        rec = ExamYear(year=2025, status="official", citation="https://fipi.ru/x", structure={})
        assert rec.is_retrieval_ready is True

    def test_structure_value_must_be_slug(self):
        with pytest.raises(ValidationError, match="slug"):
            ExamYear(year=2025, status="unverified", structure={18: "Not A Slug!"})

    def test_duplicate_years_rejected(self):
        with pytest.raises(ValidationError, match="дубликаты года"):
            ExamYearRegistry(
                subject_id="history",
                years=[
                    ExamYear(year=2025, status="unverified"),
                    ExamYear(year=2025, status="unverified"),
                ],
            )

    def test_format_change_years_ordered(self):
        with pytest.raises(ValidationError, match="year_from"):
            FormatChange(
                year_from=2025, year_to=2024, aspect="нумерация", description_ru="перенос",
                status="unverified",
            )

    def test_structure_keys_coerced_to_int(self):
        reg = ExamYearRegistry.model_validate_json(json.dumps({
            "subject_id": "history",
            "years": [{"year": 2025, "status": "unverified", "structure": {"18": "cause_effect"}}],
        }))
        assert reg.get(2025).structure == {18: "cause_effect"}

    def test_task_type_has_exactly_three_fields(self):
        """Тип задания — только type_id / name_ru / description_ru, лишние поля запрещены.

        Решение D2 (вариант (г)) опирается на это: смена контекста плана живёт
        в описании типа, а не в новом поле вроде ``variant``.
        """
        assert set(TaskType.model_fields) == {"type_id", "name_ru", "description_ru"}
        assert TaskType.model_config["extra"] == "forbid"

    def test_task_type_rejects_variant_field(self):
        with pytest.raises(ValidationError, match="variant"):
            TaskType(type_id="response_plan", name_ru="Сложный план", variant="report_plan")


# ---------------------------------------------------------------------------
# Production-данные из data/kb
# ---------------------------------------------------------------------------


class TestProductionRegistries:
    @pytest.mark.parametrize("subject", ["history", "social_studies"])
    def test_files_parse(self, subject):
        TaskTypeRegistry.model_validate_json(
            (KB_DIR / f"{subject}_task_types.json").read_text(encoding="utf-8"))
        ExamYearRegistry.model_validate_json(
            (KB_DIR / f"{subject}_exam_years.json").read_text(encoding="utf-8"))
        FormatChangeRegistry.model_validate_json(
            (KB_DIR / f"{subject}_format_changes.json").read_text(encoding="utf-8"))

    @pytest.mark.parametrize("subject", ["history", "social_studies"])
    def test_task_types_have_only_schema_fields(self, subject):
        """В данных нет полей сверх схемы (D2: у типа нет ``variant``)."""
        raw = json.loads((KB_DIR / f"{subject}_task_types.json").read_text(encoding="utf-8"))
        for entry in raw["task_types"]:
            assert set(entry) == {"type_id", "name_ru", "description_ru"}, entry.get("type_id")

    def test_resolve_history_2025(self):
        kb = AssessmentKnowledgeBase(KB_DIR)
        assert kb.resolve_task_type("history", 2025, 18) == "cause_effect"
        assert kb.resolve_task_type("history", 2025, 19) == "concept_and_fact"
        assert kb.resolve_task_type("history", 2025, 20) == "comparison"
        assert kb.resolve_task_type("history", 2025, 21) == "argumentation"
        assert kb.is_year_verified("history", 2025) is True

    def test_year_outside_kb_returns_none(self):
        """Год вне KB -> None (без тихого fallback на другой год).

        Номер вне части 2 проверяется отдельно: с 2015 г. запись в KB есть, но
        задание 20 — часть 1, а задания 41 в КИМ 2015 не существует (total_tasks=40).
        """
        kb = AssessmentKnowledgeBase(KB_DIR)
        assert kb.resolve_task_type("history", 2014, 20) is None
        assert kb.is_year_verified("history", 2014) is False
        assert kb.resolve_task_type("history", 2015, 41) is None

    def test_social_unverified_excluded(self):
        """Год 2024 помечен unverified -> в выдачу не идёт (официальной рубрики нет)."""
        kb = AssessmentKnowledgeBase(KB_DIR)
        assert kb.resolve_task_type("social_studies", 2024, 24) is None
        assert kb.is_year_verified("social_studies", 2024) is False

    def test_social_2024_task_24_is_response_plan(self):
        """D4: истина — спецификация (2024, стр. 4), задание 24 — план, а не эссе.

        Тип фиксируется даже при статусе unverified: иначе после подтверждения
        рубрики KB начала бы отдавать essay_mini для задания-плана.
        """
        years = ExamYearRegistry.model_validate_json(
            (KB_DIR / "social_studies_exam_years.json").read_text(encoding="utf-8"))
        y2024 = years.get(2024)
        assert y2024 is not None
        assert y2024.structure[24] == "response_plan"
        assert y2024.status == "unverified"
        assert y2024.citation.strip()

    def test_social_response_plan_registered(self):
        """type_id из structure обязан существовать в реестре типов."""
        kb = AssessmentKnowledgeBase(KB_DIR)
        tt = kb.task_type("social_studies", "response_plan")
        assert tt is not None and tt.name_ru

    def test_social_2024_task_25_is_report_questions(self):
        """D3: задание 25 (2022–2025) — вопросы к докладу, а не эссе.

        Номер 25 переиспользован: в 2016–2021 это было раскрытие смысла
        понятия. Если бы 25 остался ``essay_mini`` (или его вариантом), KB
        после подтверждения рубрики отдавала бы для 25 критерии К1–К4.
        """
        years = ExamYearRegistry.model_validate_json(
            (KB_DIR / "social_studies_exam_years.json").read_text(encoding="utf-8"))
        y2024 = years.get(2024)
        assert y2024 is not None
        assert y2024.structure == {24: "response_plan", 25: "report_questions"}
        assert y2024.status == "unverified"
        # Источник обязан нести номер задания и страницы: тип 25 — спецификация
        # стр. 7, критерии 25.1-25.3 — ДЕМО стр. 17.
        assert "25" in y2024.citation
        assert "стр. 7" in y2024.citation and "стр. 17" in y2024.citation

    def test_social_report_questions_registered(self):
        """Тип 25 заведён и привязан — проверка по реестрам, а не по тексту описания.

        Структурный инвариант вместо поиска подстрок в ``description_ru``:
        множество типов, реально использованных в ``structure``, равно
        ``{response_plan, report_questions}``, а ``essay_mini`` зарегистрирован,
        но не привязан ни к одному номеру (закрыт с 2022 г.). Если тип 25
        потеряют из реестра или подменят на эссе, упадёт именно это сравнение.
        """
        kb = AssessmentKnowledgeBase(KB_DIR)
        types = TaskTypeRegistry.model_validate_json(
            (KB_DIR / "social_studies_task_types.json").read_text(encoding="utf-8"))
        years = ExamYearRegistry.model_validate_json(
            (KB_DIR / "social_studies_exam_years.json").read_text(encoding="utf-8"))
        assert kb.task_type("social_studies", "report_questions") is not None
        assert kb.task_type("social_studies", "essay_mini") is not None

        used = {type_id for y in years.years for type_id in y.structure.values()}
        assert used == {"response_plan", "report_questions"}
        assert types.type_ids() == used | {"essay_mini"}

    def test_social_essay_does_not_own_number_25(self):
        """Номер 25 во всех годах реестра отдан только ``report_questions``.

        Номер 25 переиспользован (2015 — задание части 1, 2016–2021 — раскрытие
        смысла понятия, 2022–2025 — вопросы к докладу), поэтому проверяется сам
        маппинг, а не формулировка в описании типа. Проверка не пустая: номер 25
        обязан быть типизирован хотя бы в одном году, иначе она бы молча
        проходила на пустом словаре.
        """
        years = ExamYearRegistry.model_validate_json(
            (KB_DIR / "social_studies_exam_years.json").read_text(encoding="utf-8"))
        by_year = {y.year: y.structure[25] for y in years.years if 25 in y.structure}
        assert by_year, "номер 25 не типизирован ни в одном году — проверка была бы пустой"
        assert set(by_year.values()) == {"report_questions"}

    @pytest.mark.parametrize("subject", ["history", "social_studies"])
    def test_structure_type_ids_registered_for_every_year(self, subject):
        """Все type_id в structure существуют в реестре — включая unverified годы.

        ``_validate_structure_refs`` пропускает черновики, поэтому «висячий»
        type_id в unverified-годе прошёл бы молча и выстрелил при смене статуса.
        """
        types = TaskTypeRegistry.model_validate_json(
            (KB_DIR / f"{subject}_task_types.json").read_text(encoding="utf-8"))
        years = ExamYearRegistry.model_validate_json(
            (KB_DIR / f"{subject}_exam_years.json").read_text(encoding="utf-8"))
        known = types.type_ids()
        dangling = {
            f"{y.year}:{number}": type_id
            for y in years.years
            for number, type_id in y.structure.items()
            if type_id not in known
        }
        assert dangling == {}

    def test_task_type_lookup(self):
        kb = AssessmentKnowledgeBase(KB_DIR)
        tt = kb.task_type("history", "comparison")
        assert tt is not None and tt.name_ru

    def test_missing_kb_dir_graceful(self, tmp_path):
        kb = AssessmentKnowledgeBase(tmp_path / "missing")
        assert kb.resolve_task_type("history", 2025, 20) is None
        assert kb.exam_years("history") == []
        assert kb.format_changes_between("history", 2015, 2025) == []


# ---------------------------------------------------------------------------
# Изменения формата КИМ: реестр заполнен спецификациями ФИПИ
# ---------------------------------------------------------------------------

# Закрытый словарь `aspect` для истории (см. docs/kb_history_format_changes.md §4).
HISTORY_FORMAT_ASPECTS = {
    "task_count",
    "numbering",
    "task_types",
    "max_score",
    "time",
    "criteria",
    "answer_format",
    "no_changes_declared",
}


class TestFormatChanges:
    """37 записей 2014→2015 … 2024→2025, каждая — с цитатой и страницей.

    Статус всех записей — ``official``: постраничная сверка с официальными PDF ФИПИ
    выполнена и оформлена актом ``docs/kb_history_format_changes_official_review.md``
    (37 ``approved``, акт принят 2026-12-09). Переход ``internal → official`` —
    отдельный шаг: сначала правки §5.1/§5.2 акта, затем смена статуса. Поэтому
    проверка «нет записей без citation» здесь важнее, чем проверка количества.
    """

    def test_registry_is_populated_and_cited(self):
        kb = AssessmentKnowledgeBase(KB_DIR)
        changes = kb.format_changes_between("history", 2015, 2025)
        assert len(changes) == 37
        for ch in changes:
            assert ch.status == "official", ch
            assert "стр." in ch.citation, ch.citation
            # «ёлочки» доказывают, что это цитата спецификации, а не пересказ.
            assert "«" in ch.description_ru, ch.description_ru
            assert ch.impact_on_scoring.strip(), ch
            assert ch.aspect in HISTORY_FORMAT_ASPECTS, ch.aspect

    def test_every_record_has_citation(self):
        """У каждой записи есть источник, и это документ с конкретной страницей.

        Статус ``official`` означает «есть официальный источник», поэтому пустой
        ``citation`` для него — противоречие. Схема
        (``app/kb_schemas.py::FormatChange``) уже запрещает пустой ``citation`` при
        ``status in RETRIEVAL_STATUSES``, но проверка дублируется здесь: она ловит
        и строку из пробелов, и запись, потерявшую страницу при ручной правке
        JSON-блока документа.
        """
        kb = AssessmentKnowledgeBase(KB_DIR)
        changes = kb.format_changes_between("history", 2015, 2025)
        assert len(changes) == 37
        for ch in changes:
            citation = ch.citation.strip()
            assert citation, f"#{ch.year_from}→{ch.year_to}: пустой citation"
            # «стр.» отделяет «документ со страницей» от «документ целиком».
            assert "стр." in citation, citation

    def test_every_transition_covered(self):
        kb = AssessmentKnowledgeBase(KB_DIR)
        for year in range(2015, 2026):
            assert kb.format_changes_between("history", year, year + 1), f"нет записей {year}→{year + 1}"

    def test_interval_includes_boundary_transition(self):
        """``2015..2025`` отдаёт и переход 2014→2015: фильтр — пересечение интервалов.

        Это осознанное поведение ``format_changes_between`` (``year_to >= lo and
        year_from <= hi``), но потребителю важно знать оба числа: 37 затрагивают
        период, 33 лежат строго внутри него.
        """
        kb = AssessmentKnowledgeBase(KB_DIR)
        changes = kb.format_changes_between("history", 2015, 2025)
        assert len(changes) == 37
        assert len([c for c in changes if c.year_from == 2014]) == 4
        assert len([c for c in changes if c.year_from >= 2015]) == 33

    def test_single_year_query(self):
        kb = AssessmentKnowledgeBase(KB_DIR)
        latest = kb.format_changes_between("history", 2025, 2025)
        assert len(latest) == 1
        assert (latest[0].year_from, latest[0].year_to) == (2024, 2025)
        assert latest[0].aspect == "no_changes_declared"

    def test_task_count_claims_are_pinned(self):
        """Сокращение/рост числа заданий спецификация называет только трижды."""
        kb = AssessmentKnowledgeBase(KB_DIR)
        counted = [c for c in kb.format_changes_between("history", 2015, 2025)
                   if c.aspect == "task_count"]
        assert len(counted) == 3
        assert {(c.year_from, c.year_to) for c in counted} == {
            (2015, 2016), (2021, 2022), (2022, 2023),
        }
        for ch in counted:
            assert any(ch.description_ru.count(str(n)) for n in (20, 21, 25, 30, 32, 34, 35)), ch.description_ru


class TestFormatChangesDocSync:
    """Документ — источник правды; файл реестра обязан совпадать с его JSON-блоком.

    Иначе правка цитаты в `docs/kb_history_format_changes.md` молча разойдётся
    с тем, что реально читает `AssessmentKnowledgeBase`.
    """

    REPO_ROOT = Path(__file__).resolve().parents[1]
    DOC = REPO_ROOT / "docs" / "kb_history_format_changes.md"

    def test_doc_block_is_schema_valid(self):
        from scripts.apply_kb_format_changes import load_doc_block

        registry = FormatChangeRegistry.model_validate(load_doc_block(self.DOC))
        assert len(registry.changes) == 37
        assert {c.status for c in registry.changes} == {"official"}
        # Статус `official` требует источника: документ и страница у каждой записи.
        assert all(c.citation.strip() for c in registry.changes)

    def test_registry_matches_document(self, capsys):
        from scripts.apply_kb_format_changes import main

        assert main(["--doc", str(self.DOC), "--check"]) == 0
        assert "совпадает" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Валидация согласованности structure <-> реестр типов
# ---------------------------------------------------------------------------


class TestStructureReferences:
    def _write(self, tmp_path, subject, types, years):
        (tmp_path / f"{subject}_task_types.json").write_text(json.dumps(types), encoding="utf-8")
        (tmp_path / f"{subject}_exam_years.json").write_text(json.dumps(years), encoding="utf-8")

    def test_unknown_type_id_loud_error(self, tmp_path):
        self._write(
            tmp_path, "history",
            {"subject_id": "history", "task_types": [{"type_id": "comparison", "name_ru": "Сравнение"}]},
            {"subject_id": "history", "years": [{
                "year": 2025, "status": "internal", "citation": "x",
                "structure": {"20": "ghost_type"},
            }]},
        )
        kb = AssessmentKnowledgeBase(tmp_path)
        with pytest.raises(KnowledgeBaseError, match="ghost_type"):
            kb.resolve_task_type("history", 2025, 20)

    def test_unverified_skips_reference_check(self, tmp_path):
        """Черновик (unverified) не обязан ссылаться на существующий тип — загрузка не падает."""
        self._write(
            tmp_path, "history",
            {"subject_id": "history", "task_types": []},
            {"subject_id": "history", "years": [{
                "year": 2024, "status": "unverified", "structure": {"20": "ghost"},
            }]},
        )
        kb = AssessmentKnowledgeBase(tmp_path)
        assert kb.resolve_task_type("history", 2024, 20) is None


# ---------------------------------------------------------------------------
# Интеграция с пайплайном: неверифицированный год -> громкое предупреждение
# ---------------------------------------------------------------------------


class TestPipelineIntegration:
    def test_unverified_year_adds_warning(self, settings):
        import base64

        from app.schemas import ExtractedSubmission, OCRSegment, SubmissionInput
        from app.services.checker_ege import EGEEvaluator
        from app.services.pipeline import AssessmentPipeline

        from tests.conftest import FakeLLM

        verdict = {
            "criteria_evaluations": [
                {"criterion_id": "K1", "earned_points": 1, "quote_from_answer": "", "deduction_reason_ru": ""},
                {"criterion_id": "K2", "earned_points": 1, "quote_from_answer": "", "deduction_reason_ru": ""},
            ],
            "uncovered_answer_fragments": [],
            "review_reasons_ru": [],
        }

        class NoopRetriever:
            unavailable_reason = ""

            def recommend(self, *a, **k):
                return None

            def search(self, *a, **k):
                return []

        extracted = ExtractedSubmission(
            source_type="plain_text",
            segments=[OCRSegment(task_number=19, text="развёрнутый ответ")],
        )

        class FixedExtraction:
            def extract(self, *, file_bytes, file_name):
                return extracted

        pipeline = AssessmentPipeline(
            extraction=FixedExtraction(),
            ege_evaluator=EGEEvaluator(llm=FakeLLM([verdict]), settings=settings),
            retriever=NoopRetriever(),
            knowledge_base=AssessmentKnowledgeBase(settings.knowledge_base_dir),
        )
        payload = SubmissionInput(
            file_bytes=base64.b64encode(b"x").decode(),
            file_name="work.txt",
            submission_type="ege_exam",
            subject_id="history",
            student_id="chat-kb",
            year_variant="2014",
        )
        result = pipeline.run(payload, b"x", "work.txt")
        assert any("базе знаний" in w for w in result.warnings)



# ---------------------------------------------------------------------------
# Миграция таксономии 2015-2023 (решения D1=a, D2=b, D3=b, D4=b)
# ---------------------------------------------------------------------------

# Нумерация части 2, общая для 2016-2021 (проверяется на всех шести годах).
BASE_2016_2021 = {
    20: "source_attribution",
    21: "source_information_retrieval",
    22: "source_analysis",
    23: "cause_effect",  # D3=b: критерии ФИПИ из демоверсии, merge по тождеству критериев
    24: "argumentation",
    25: "free_form_writing",
}

MATRIX_2015 = {
    35: "source_attribution",
    36: "source_information_retrieval",
    37: "source_analysis",
    38: "cause_effect",  # D3=b: критерии найдены в демоверсии 2015, стр. 12-13
    39: "argumentation",
    40: "free_form_writing",  # D4: исторический портрет
}

MATRIX_2022 = {
    12: "source_attribution",
    13: "source_information_retrieval",
    14: "image_analysis",
    15: "image_analysis",
    16: "source_analysis",  # D2: два источника по ВОВ слиты, отдельного типа нет
    17: "cause_effect",
    18: "concept_and_fact",
    19: "argumentation",
}

MATRIX_2023 = {
    13: "source_attribution",
    14: "source_information_retrieval",
    15: "image_analysis",
    16: "image_analysis",
    17: "source_analysis",  # D2
    18: "cause_effect",
    19: "concept_and_fact",
    20: "comparison",
    21: "argumentation",
}

# Ожидаемые размеры structure (только часть 2): 59 номеров за 2015-2023,
# из них 0 без типа. Плюс 4 ключа у частично покрытого 2025 -> 63 ключа в файле.
STRUCTURE_SIZES = {
    2015: 6,
    2016: 6,
    2017: 6,
    2018: 6,
    2019: 6,
    2020: 6,
    2021: 6,
    2022: 8,
    2023: 9,
}

PART2_2015_2023 = 59
FILE_KEYS_TOTAL = 63  # 59 (2015-2023) + 4 (2025, частичное покрытие)

# Номеров части 2 без type_id нет: D3=b закрыт критериями ФИПИ из демоверсий.
UNTYPED_EXPLAINED: list[tuple[int, int]] = []


def _years_registry() -> ExamYearRegistry:
    return ExamYearRegistry.model_validate_json(
        (KB_DIR / "history_exam_years.json").read_text(encoding="utf-8")
    )


class TestHistoryTaxonomyMigration:
    """Итог миграции: 9 типов, 59 типизированных номеров части 2 (2015-2023), 0 без типа."""

    @pytest.mark.parametrize("number,expected", sorted(MATRIX_2015.items()))
    def test_mapping_2015(self, number: int, expected: str | None) -> None:
        kb = AssessmentKnowledgeBase(KB_DIR)
        assert kb.resolve_task_type("history", 2015, number) == expected

    @pytest.mark.parametrize("number,expected", sorted(BASE_2016_2021.items()))
    def test_mapping_2016(self, number: int, expected: str) -> None:
        kb = AssessmentKnowledgeBase(KB_DIR)
        assert kb.resolve_task_type("history", 2016, number) == expected

    @pytest.mark.parametrize("year", [2017, 2018, 2019, 2020, 2021])
    def test_2017_2021_keep_2016_numbering(self, year: int) -> None:
        kb = AssessmentKnowledgeBase(KB_DIR)
        for number, expected in BASE_2016_2021.items():
            assert kb.resolve_task_type("history", year, number) == expected

    @pytest.mark.parametrize("number,expected", sorted(MATRIX_2022.items()))
    def test_mapping_2022(self, number: int, expected: str) -> None:
        kb = AssessmentKnowledgeBase(KB_DIR)
        assert kb.resolve_task_type("history", 2022, number) == expected

    @pytest.mark.parametrize("number,expected", sorted(MATRIX_2023.items()))
    def test_mapping_2023(self, number: int, expected: str) -> None:
        kb = AssessmentKnowledgeBase(KB_DIR)
        assert kb.resolve_task_type("history", 2023, number) == expected

    def test_registry_has_nine_activity_types(self) -> None:
        """9 типов, без тематических (ВОВ) и без типов-дублей заданий 23/38/40/25."""
        registry = TaskTypeRegistry.model_validate_json(
            (KB_DIR / "history_task_types.json").read_text(encoding="utf-8")
        )
        assert registry.schema_version == 2
        type_ids = [t.type_id for t in registry.task_types]
        assert len(type_ids) == 9
        assert len(set(type_ids)) == 9
        for forbidden in (
            "wwii_source_analysis",
            "historical_problem_task",
            "historical_portrait",
            "historical_essay",
        ):
            assert forbidden not in type_ids
        assert not any("wwii" in type_id for type_id in type_ids)
        assert not any("ВОВ" in t.name_ru for t in registry.task_types)

    def test_structure_size_per_year(self) -> None:
        registry = _years_registry()
        sizes = {y.year: len(y.structure) for y in registry.years if 2015 <= y.year <= 2023}
        assert sizes == STRUCTURE_SIZES
        assert sum(sizes.values()) == PART2_2015_2023
        assert sum(len(y.structure) for y in registry.years) == FILE_KEYS_TOTAL

    def test_no_untyped_numbers_in_part2(self) -> None:
        """D3=b закрыт: номеров части 2 без типа нет.

        Регресс-страховка: если номер снова окажется без типа, его надо добавить
        в UNTYPED_EXPLAINED, и тогда тест упадёт до того, как `None` станет тихим пробелом.
        """
        assert UNTYPED_EXPLAINED == []
        registry = _years_registry()
        part2 = {2015: range(35, 41), **{y: range(20, 26) for y in range(2016, 2022)},
                 2022: range(12, 20), 2023: range(13, 22)}
        for year, numbers in part2.items():
            record = registry.get(year)
            assert record is not None, year
            missing = sorted(set(numbers) - set(record.structure))
            assert missing == [], f"{year}: без типа {missing}"

    @pytest.mark.parametrize("year,number", [(2015, 38)] + [(y, 23) for y in range(2016, 2022)])
    def test_task_38_23_is_typed_without_false_claim(self, year: int, number: int) -> None:
        """D3=b: номер типизирован как cause_effect, а note не врёт про отсутствие критериев."""
        record = _years_registry().get(year)
        assert record is not None
        assert record.structure[number] == "cause_effect"
        assert record.note is not None
        note = record.note
        assert "демоверс" in note, year
        assert "D3=b" in note, year
        # Ложное утверждение прошлой итерации: критериев ФИПИ за 2015-2021 не существует.
        assert "критериев ФИПИ к нему за 2015-2021 в проекте нет" not in note, year
        # Merge обоснован тождеством критериев, а не кодом умения 2.5.
        assert "по тождеству текста критериев" in note, year
        assert record.citation.strip()

    def test_cause_effect_description_covers_all_formulations(self) -> None:
        """description_ru обязан покрывать формулировки 2015-2023 (условие утверждения D3=b)."""
        registry = TaskTypeRegistry.model_validate_json(
            (KB_DIR / "history_task_types.json").read_text(encoding="utf-8")
        )
        description = next(t.description_ru for t in registry.task_types
                           if t.type_id == "cause_effect")
        for fragment in ("причины", "последствия", "объяснить обусловленность", "объяснения"):
            assert fragment in description, fragment

    def test_years_are_internal_and_cited(self) -> None:
        registry = _years_registry()
        for year in range(2015, 2024):
            record = registry.get(year)
            assert record is not None, year
            # official не выставляем: критерии ФИПИ по этим годам не сверены
            assert record.status == "internal"
            assert record.citation.strip()
            assert record.total_tasks is not None

    @pytest.mark.parametrize("year,number", [(2014, 20), (2015, 41), (2022, 11)])
    def test_no_silent_fallback(self, year: int, number: int) -> None:
        kb = AssessmentKnowledgeBase(KB_DIR)
        assert kb.resolve_task_type("history", year, number) is None

    def test_2025_partial_coverage_preserved(self) -> None:
        kb = AssessmentKnowledgeBase(KB_DIR)
        assert kb.resolve_task_type("history", 2025, 18) == "cause_effect"
        assert kb.resolve_task_type("history", 2025, 21) == "argumentation"

