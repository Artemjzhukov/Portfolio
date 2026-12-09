"""Pydantic v2 схемы Assessment Knowledge Base: эволюция КИМ по годам.

Разделение ответственности (важно, чтобы не было фабрикации):

- Скоринг 0/1/2/3 остаётся в ``app.schemas.TaskRubric`` (``deduction_ladder``)
  и ``RubricCriterion`` — это проверенное ядро оценки.
- Здесь — только «знание о формате экзамена»: какие задания были в каком году,
  к какому типу они относились и что менялось между годами.

Каждая запись несёт ``status`` (достоверность) и ``citation`` (источник).
Записи со статусом ``unverified`` НЕ участвуют в выдаче (retrieval): это
черновик/пример, и он не должен подменять официальные критерии ФИПИ.
"""

from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Статус достоверности записи базы знаний:
# official   — скачано с ФИПИ, есть официальный источник (URL/документ);
# internal   — из внутренних рубрик проекта (сверено внутри, но не с ФИПИ);
# unverified — черновик/пример; в выдачу (retrieval) НЕ попадает.
SourceStatus = Literal["official", "internal", "unverified"]

# Какие статусы допускаются в выдачу (resolve / retrieval).
RETRIEVAL_STATUSES: frozenset[str] = frozenset({"official", "internal"})

_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class KnowledgeRecord(BaseModel):
    """Общая база записи KB: статус достоверности + обязательный источник."""

    model_config = ConfigDict(extra="forbid")

    status: SourceStatus = Field(
        default="unverified",
        description="official/internal — попадает в выдачу; unverified — черновик, в выдачу не идёт.",
    )
    citation: str = Field(
        default="",
        description="Источник записи (URL/документ ФИПИ или путь в проекте).",
    )

    @model_validator(mode="after")
    def _citation_required_when_verified(self) -> "KnowledgeRecord":
        if self.status in RETRIEVAL_STATUSES and not self.citation.strip():
            raise ValueError(
                f"запись со статусом {self.status!r} требует непустой citation "
                f"(источник обязателен для верифицированных данных)"
            )
        return self

    @property
    def is_retrieval_ready(self) -> bool:
        """True, если запись можно отдавать в оценку/рекомендации."""
        return self.status in RETRIEVAL_STATUSES


# ---------------------------------------------------------------------------
# Типы заданий
# ---------------------------------------------------------------------------


class TaskType(BaseModel):
    """Тип задания (не номер!): нумерация в КИМ нестабильна между годами."""

    model_config = ConfigDict(extra="forbid")

    type_id: str = Field(..., pattern=r"^[a-z][a-z0-9_]*$", description="Стабильный slug, напр. 'comparison'.")
    name_ru: str = Field(..., min_length=1, description="Название типа по-русски.")
    description_ru: str = Field(default="", description="Что требуется от ученика.")


class TaskTypeRegistry(BaseModel):
    """Файл data/kb/{subject}_task_types.json."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=1, ge=1)
    subject_id: str = Field(..., min_length=2, pattern=r"^[a-z][a-z_]*$")
    task_types: list[TaskType] = Field(default_factory=list)
    note: Optional[str] = None

    @model_validator(mode="after")
    def _unique_type_ids(self) -> "TaskTypeRegistry":
        ids = [t.type_id for t in self.task_types]
        if len(ids) != len(set(ids)):
            raise ValueError("дубликаты type_id в реестре типов заданий")
        return self

    def type_ids(self) -> set[str]:
        return {t.type_id for t in self.task_types}


# ---------------------------------------------------------------------------
# Годы экзамена: структура «номер задания -> тип»
# ---------------------------------------------------------------------------


class ExamYear(KnowledgeRecord):
    """Один экзаменационный год: какие задания были и к какому типу относились."""

    year: int = Field(..., ge=2000, le=2100)
    total_tasks: Optional[int] = Field(
        default=None, ge=1,
        description="Всего заданий в КИМ. None — если неизвестно или покрытие частичное.",
    )
    structure: dict[int, str] = Field(
        default_factory=dict,
        description="Номер задания -> type_id (по реестру типов этого предмета).",
    )
    note: Optional[str] = None

    @field_validator("structure")
    @classmethod
    def _validate_structure(cls, v: dict[int, str]) -> dict[int, str]:
        for number, type_id in v.items():
            if number < 1:
                raise ValueError(f"номер задания должен быть >= 1, получено {number}")
            if not _SLUG_RE.match(str(type_id)):
                raise ValueError(f"structure[{number}]: ожидался type_id-slug, получено {type_id!r}")
        return v


class ExamYearRegistry(BaseModel):
    """Файл data/kb/{subject}_exam_years.json."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=1, ge=1)
    subject_id: str = Field(..., min_length=2, pattern=r"^[a-z][a-z_]*$")
    years: list[ExamYear] = Field(default_factory=list)
    note: Optional[str] = None

    @model_validator(mode="after")
    def _unique_years(self) -> "ExamYearRegistry":
        years = [y.year for y in self.years]
        if len(years) != len(set(years)):
            raise ValueError("дубликаты года в реестре лет")
        return self

    def get(self, year: int) -> Optional[ExamYear]:
        for y in self.years:
            if y.year == year:
                return y
        return None


# ---------------------------------------------------------------------------
# Изменения формата между годами
# ---------------------------------------------------------------------------


class FormatChange(KnowledgeRecord):
    """Одно изменение формата КИМ между двумя годами."""

    year_from: int = Field(..., ge=2000, le=2100)
    year_to: int = Field(..., ge=2000, le=2100)
    aspect: str = Field(..., min_length=1, description="Что изменилось: нумерация, число заданий, критерии…")
    description_ru: str = Field(..., min_length=1)
    impact_on_scoring: str = Field(default="", description="Как изменение влияет на оценку/рубрику.")
    note: Optional[str] = None

    @model_validator(mode="after")
    def _years_ordered(self) -> "FormatChange":
        if self.year_to < self.year_from:
            raise ValueError("year_to должен быть >= year_from")
        return self


class FormatChangeRegistry(BaseModel):
    """Файл data/kb/{subject}_format_changes.json."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=1, ge=1)
    subject_id: str = Field(..., min_length=2, pattern=r"^[a-z][a-z_]*$")
    changes: list[FormatChange] = Field(default_factory=list)
    note: Optional[str] = None
