"""Детерминированные межкритериальные правила ЕГЭ (решение D6, вариант б1).

ФИПИ задаёт часть ограничений не ступенью балла, а отдельной фразой в
«Указаниях по оцениванию»: например, «1 балл по критерию 24.2 может быть
выставлен только в случае, если по критерию 24.1 выставлено 3 балла»
(ДЕМО 2024, обществознание, с. 16, п. 2). Такое правило нельзя выразить
ступенью одного критерия — оно связывает два.

Схема рубрики (`app/schemas.py`) остаётся неизменной с D1, поэтому правило
живёт здесь, в таблице, а его текст — в `description_ru` затронутого критерия
(единственное поле рубрики, которое доходит до промпта). Согласованность двух
мест проверяет `test_every_rule_text_is_in_rubric`.

Порядок применения (см. `EGEEvaluator.evaluate_task`): после сверки голосов и
до фактчека — фактчек считает `deducted` от `earned_points`, поэтому обнуление
обязано произойти раньше.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.schemas import (
    CriterionEvaluation,
    TaskRubric,
    validate_evaluation,
)


@dataclass(frozen=True)
class CriterionDependency:
    """Ограничение «балл по criterion_id возможен только при requires >= min_points»."""

    criterion_id: str
    requires: str
    min_points: int
    # Фрагмент, обязанный присутствовать в description_ru затронутого критерия.
    rule_text_ru: str
    # Короткая формулировка правила для человека (в review-причинах и обосновании).
    official_note_ru: str


CROSS_CRITERION_RULES: dict[tuple[str, str], tuple[CriterionDependency, ...]] = {
    ("social_studies", "24"): (
        CriterionDependency(
            criterion_id="K2",
            requires="K1",
            min_points=3,
            rule_text_ru=(
                "может быть выставлен только в случае, если по критерию 24.1 "
                "выставлено 3 балла"
            ),
            official_note_ru=(
                "1 балл по 24.2 возможен только при 24.1 = 3 "
                "(ФИПИ, ДЕМО 2024, с. 16, п. 2)"
            ),
        ),
    ),
}


def rules_for(rubric: TaskRubric) -> tuple[CriterionDependency, ...]:
    """Правила, применимые к этой рубрике (пусто — обычная арифметическая сумма)."""
    return CROSS_CRITERION_RULES.get((rubric.subject_id, str(rubric.task_number)), ())


def apply_cross_criterion_rules(
    rubric: TaskRubric, verdicts: list[CriterionEvaluation]
) -> list[str]:
    """Обнуляет зависимые критерии на месте. Возвращает review-причины.

    Обнуление всегда сопровождается обоснованием, наследованной цитатой
    критерия-условия и записью в review-причинах: тихое изменение балла
    запрещено, как и снижение без цитаты.
    """
    reasons: list[str] = []
    for rule in rules_for(rubric):
        by_id = {v.criterion_id: v for v in verdicts}
        target = by_id.get(rule.criterion_id)
        condition = by_id.get(rule.requires)
        if target is None or condition is None:
            continue  # неполный набор критериев уже отражён в problems
        if target.earned_points == 0 or condition.earned_points >= rule.min_points:
            continue

        crit = rubric.criterion(rule.criterion_id)
        previous = (target.earned_points, target.quote_from_answer, target.deduction_reason_ru)
        target.earned_points = 0
        target.quote_from_answer = condition.quote_from_answer
        target.deduction_reason_ru = (
            f"0 выставлен по правилу ФИПИ: {rule.official_note_ru}; "
            f"по {rule.requires} выставлено {condition.earned_points}."
        )
        try:
            validate_evaluation(target, crit)
        except ValueError as exc:
            # Обнулить без валидного обоснования значит нарушить инвариант схемы
            # («снижение требует цитату»). Такой вердикт не выпускаем молча:
            # балл остаётся, а сомнение уходит в review.
            target.earned_points, target.quote_from_answer, target.deduction_reason_ru = previous
            reasons.append(
                f"Правило «{rule.official_note_ru}» не применено автоматически "
                f"к {rule.criterion_id}: {exc} — требуется проверка преподавателя."
            )
            continue

        reasons.append(
            f"Балл по {rule.criterion_id} обнулён: {rule.official_note_ru}; "
            f"по {rule.requires} выставлено {condition.earned_points} "
            "— требуется проверка преподавателя."
        )
    return reasons
