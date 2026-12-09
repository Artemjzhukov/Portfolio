"""Загрузка Assessment Knowledge Base и детерминированный резолв по годам.

Здесь — «знание о формате экзамена» (см. :mod:`app.kb_schemas`). Скоринг
0/1/2/3 по-прежнему живёт в :class:`app.schemas.TaskRubric` (``deduction_ladder``).

Ключевой инвариант: резолв ``subject/year/task_number -> type_id`` идёт по
явному маппингу ``exam_year.structure``, а записи со статусом ``unverified``
в выдачу НЕ попадают. Неизвестный/неверифицированный год возвращает ``None``
(громко на стороне вызывающего), а не тихий fallback на «последний известный».
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from app.kb_schemas import (
    ExamYearRegistry,
    FormatChange,
    FormatChangeRegistry,
    TaskType,
    TaskTypeRegistry,
)

logger = logging.getLogger(__name__)


class KnowledgeBaseError(ValueError):
    """Нарушен инвариант базы знаний (напр. structure ссылается на несуществующий type_id)."""


class AssessmentKnowledgeBase:
    """Ленивый загрузчик трёх реестров на предмет и детерминированный резолв."""

    def __init__(self, kb_dir: Path | str) -> None:
        self.kb_dir = Path(kb_dir)
        self._types: dict[str, TaskTypeRegistry] = {}
        self._years: dict[str, ExamYearRegistry] = {}
        self._changes: dict[str, FormatChangeRegistry] = {}
        self._loaded: set[str] = set()

    # ------------------------------------------------------------------
    # Загрузка
    # ------------------------------------------------------------------

    def _load_subject(self, subject_id: str) -> None:
        if subject_id in self._loaded:
            return
        self._loaded.add(subject_id)

        types_path = self.kb_dir / f"{subject_id}_task_types.json"
        years_path = self.kb_dir / f"{subject_id}_exam_years.json"
        changes_path = self.kb_dir / f"{subject_id}_format_changes.json"

        if types_path.is_file():
            self._types[subject_id] = TaskTypeRegistry.model_validate_json(
                types_path.read_text(encoding="utf-8")
            )
        if years_path.is_file():
            self._years[subject_id] = ExamYearRegistry.model_validate_json(
                years_path.read_text(encoding="utf-8")
            )
            self._validate_structure_refs(subject_id)
        if changes_path.is_file():
            self._changes[subject_id] = FormatChangeRegistry.model_validate_json(
                changes_path.read_text(encoding="utf-8")
            )

    def _validate_structure_refs(self, subject_id: str) -> None:
        """Верифицированные годы не должны ссылаться на неизвестный type_id."""
        types = self._types.get(subject_id)
        years = self._years.get(subject_id)
        if types is None or years is None:
            return
        known = types.type_ids()
        for y in years.years:
            if not y.is_retrieval_ready:
                continue  # черновики не обязаны быть согласованы
            for number, type_id in y.structure.items():
                if type_id not in known:
                    raise KnowledgeBaseError(
                        f"{subject_id}: год {y.year}, задание {number}: "
                        f"type_id {type_id!r} отсутствует в реестре типов заданий"
                    )

    # ------------------------------------------------------------------
    # Резолв (retrieval)
    # ------------------------------------------------------------------

    def resolve_task_type(self, subject_id: str, year: int, task_number: int) -> Optional[str]:
        """Верифицированный ``type_id`` задания или ``None``.

        ``None`` означает: год/задание не покрыто ИЛИ запись неверифицирована.
        Вызывающий код обязан сделать громкое предупреждение, а не подставлять
        данные другого года.
        """
        self._load_subject(subject_id)
        reg = self._years.get(subject_id)
        if reg is None:
            return None
        exam = reg.get(year)
        if exam is None or not exam.is_retrieval_ready:
            return None
        return exam.structure.get(task_number)

    def is_year_verified(self, subject_id: str, year: int) -> bool:
        self._load_subject(subject_id)
        reg = self._years.get(subject_id)
        exam = reg.get(year) if reg else None
        return bool(exam and exam.is_retrieval_ready)

    def exam_years(self, subject_id: str) -> list[int]:
        """Все годы, о которых есть запись (в т.ч. неверифицированные)."""
        self._load_subject(subject_id)
        reg = self._years.get(subject_id)
        return [y.year for y in reg.years] if reg else []

    def task_type(self, subject_id: str, type_id: str) -> Optional[TaskType]:
        self._load_subject(subject_id)
        reg = self._types.get(subject_id)
        if reg is None:
            return None
        for t in reg.task_types:
            if t.type_id == type_id:
                return t
        return None

    def format_changes_between(
        self, subject_id: str, year_from: int, year_to: int
    ) -> list[FormatChange]:
        """Верифицированные изменения формата, затрагивающие интервал [lo, hi]."""
        self._load_subject(subject_id)
        reg = self._changes.get(subject_id)
        if reg is None:
            return []
        lo, hi = sorted((year_from, year_to))
        return [
            c for c in reg.changes
            if c.is_retrieval_ready and c.year_to >= lo and c.year_from <= hi
        ]
