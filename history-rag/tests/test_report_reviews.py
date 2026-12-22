"""Тесты структурных критериев, миграции results и report_reviews."""

from __future__ import annotations

import json
import sqlite3

import pytest
from pydantic import ValidationError

from app.jobs import JobStore
from app.schemas import (
    EvaluationRecord,
    ReportReview,
    TaskBreakdown,
    TaskCriterionResult,
)


def make_criterion(task_number=19, criterion_id="K1", earned=1, maximum=2, reason="нет детали"):
    return TaskCriterionResult(
        task_number=task_number,
        criterion_id=criterion_id,
        earned_points=earned,
        max_points=maximum,
        deduction_reason_ru=reason,
    )


def make_record(*, job="j1", criteria=None):
    return EvaluationRecord(
        job_id=job,
        student_id="s1",
        subject_id="history",
        submission_type="ege_exam",
        test_title="Вариант 3",
        total_score=3,
        max_possible_score=4,
        percentage=0,
        task_breakdown=[
            TaskBreakdown(task_number=19, max_points=2, earned_points=1,
                          status="Partially Correct", deduction_reason="нет детали"),
        ],
        criteria_evaluations=criteria if criteria is not None else [make_criterion()],
        evaluated_at=100.0,
    )


class TestTaskCriterionResult:
    def test_valid_criterion(self):
        item = make_criterion()
        assert item.earned_points == 1 and item.max_points == 2

    def test_earned_above_max_rejected(self):
        with pytest.raises(ValidationError, match="превышать max_points"):
            make_criterion(earned=3, maximum=2)

    def test_bad_criterion_id_rejected(self):
        with pytest.raises(ValidationError):
            make_criterion(criterion_id="A1")


class TestReportReviewSchema:
    def test_from_evaluation_record_creates_draft_snapshot(self):
        record = make_record()
        review = ReportReview.from_evaluation_record(record)
        assert review.status == "draft"
        assert review.version == 1
        assert review.approved_at is None
        assert review.model_percentage == 75.0
        assert review.final_percentage == 75.0
        assert review.model_criteria_evaluations == record.criteria_evaluations
        assert review.final_criteria_evaluations == record.criteria_evaluations
        assert review.model_task_breakdown == record.task_breakdown
        assert review.final_task_breakdown == record.task_breakdown

    def test_final_percentage_recomputed(self):
        review = ReportReview(
            job_id="j1",
            model_total_score=3, model_max_possible_score=4,
            final_total_score=2, final_max_possible_score=4,
            model_percentage=0, final_percentage=0,
        )
        assert review.model_percentage == 75.0
        assert review.final_percentage == 50.0


class TestCriterionDiscrepancies:
    def test_returns_only_changed_criteria_with_delta_and_reasons(self):
        review = ReportReview(
            job_id="j1",
            model_total_score=3, model_max_possible_score=4,
            final_total_score=2, final_max_possible_score=4,
            model_criteria_evaluations=[
                make_criterion(19, "K1", 1, 2, "модель: нет детали"),
                make_criterion(19, "K2", 2, 2, ""),
            ],
            final_criteria_evaluations=[
                make_criterion(19, "K1", 0, 2, "репетитор: неверная дата"),
                make_criterion(19, "K2", 2, 2, ""),
            ],
        )
        diffs = review.criterion_discrepancies()
        assert len(diffs) == 1
        diff = diffs[0]
        assert (diff.task_number, diff.criterion_id) == (19, "K1")
        assert diff.model_earned_points == 1
        assert diff.tutor_earned_points == 0
        assert diff.delta == -1
        assert diff.model_reason_ru == "модель: нет детали"
        assert diff.tutor_reason_ru == "репетитор: неверная дата"

    def test_missing_criterion_is_reported(self):
        review = ReportReview(
            job_id="j1",
            model_total_score=1, model_max_possible_score=2,
            final_total_score=1, final_max_possible_score=2,
            model_criteria_evaluations=[make_criterion(19, "K1", 1, 1, "")],
            final_criteria_evaluations=[],
        )
        diffs = review.criterion_discrepancies()
        assert len(diffs) == 1
        assert diffs[0].model_earned_points == 1
        assert diffs[0].tutor_earned_points is None
        assert diffs[0].delta == -1

    def test_equal_criteria_have_no_discrepancies(self):
        record = make_record()
        assert ReportReview.from_evaluation_record(record).criterion_discrepancies() == []


class TestCriteriaPersistence:
    def test_result_roundtrip_keeps_criteria(self, tmp_path):
        store = JobStore(str(tmp_path / "jobs.db"))
        store.save_result(make_record())
        row = store.get_result_record("j1")
        assert row["criteria_evaluations"] == [
            {
                "task_number": 19,
                "criterion_id": "K1",
                "earned_points": 1,
                "max_points": 2,
                "deduction_reason_ru": "нет детали",
                "factcheck_status": "not_required",
            }
        ]

    def test_from_assessment_accepts_criteria(self):
        from app.schemas import AssessmentResult

        result = AssessmentResult(
            student_id="s1", subject_id="history", submission_type="ege_exam",
            total_score=1, max_possible_score=2, percentage=50,
            summary_feedback="", task_breakdown=[],
        )
        criteria = [make_criterion(19, "K1", 1, 2, "частично")]
        record = EvaluationRecord.from_assessment(
            "j1", result, evaluated_at=1.0, criteria_evaluations=criteria
        )
        assert record.criteria_evaluations == criteria


class TestReportReviewPersistence:
    def test_draft_roundtrip_and_approval_fields(self, tmp_path):
        store = JobStore(str(tmp_path / "jobs.db"))
        record = make_record()
        store.save_result(record)
        review = ReportReview.from_evaluation_record(record)
        store.save_report_review(review)

        row = store.get_report_review("j1")
        assert row["status"] == "draft"
        assert row["version"] == 1
        assert row["approved_at"] is None
        assert row["model_criteria_evaluations"] == row["final_criteria_evaluations"]

        updated = review.model_copy(update={
            "status": "approved",
            "final_comment_ru": "Молодец, доработай даты",
            "version": 2,
            "edited_at": 200.0,
            "approved_at": 300.0,
        })
        store.save_report_review(updated)
        row = store.get_report_review("j1")
        assert row["status"] == "approved"
        assert row["version"] == 2
        assert row["edited_at"] == 200.0
        assert row["approved_at"] == 300.0
        assert row["final_comment_ru"] == "Молодец, доработай даты"
        assert row["model_criteria_evaluations"][0]["earned_points"] == 1

    def test_unknown_job_has_no_review(self, tmp_path):
        store = JobStore(str(tmp_path / "jobs.db"))
        assert store.get_report_review("missing") is None
        assert store.get_or_create_report_review("missing") is None


OLD_RESULTS_SCHEMA = """
CREATE TABLE results (
    job_id TEXT PRIMARY KEY,
    student_id TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    submission_type TEXT NOT NULL,
    test_name TEXT,
    test_title TEXT NOT NULL,
    total_score REAL NOT NULL,
    max_possible_score REAL NOT NULL,
    percentage REAL NOT NULL,
    task_breakdown_json TEXT NOT NULL DEFAULT '[]',
    needs_human_review INTEGER NOT NULL DEFAULT 0,
    evaluated_at REAL NOT NULL
)
"""


def _make_old_db(path):
    conn = sqlite3.connect(str(path))
    conn.execute(OLD_RESULTS_SCHEMA)
    legacy_task = [{
        "task_number": 19,
        "max_points": 2,
        "earned_points": 1,
        "status": "Partially Correct",
        "student_answer": "ответ ученика",
        "correct_answer_or_criteria": "K1 (1/2): нет детали; K2 (1/1): зачёт",
        "deduction_reason": "нет детали",
        "recommended_topics": "Реформы",
        "needs_human_review": False,
    }]
    conn.execute(
        "INSERT INTO results (job_id, student_id, subject_id, submission_type,"
        " test_name, test_title, total_score, max_possible_score, percentage,"
        " task_breakdown_json, needs_human_review, evaluated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("old-job", "s1", "history", "ege_exam", None, "Старый вариант",
         1.0, 2.0, 50.0, json.dumps(legacy_task, ensure_ascii=False), 0, 50.0),
    )
    conn.commit()
    conn.close()


class TestMigration:
    def test_old_db_gets_column_empty_criteria_and_draft_without_backfill(self, tmp_path):
        db_path = tmp_path / "jobs.db"
        _make_old_db(db_path)

        store = JobStore(str(db_path))
        columns = {
            row[1] for row in store._conn.execute("PRAGMA table_info(results)").fetchall()
        }
        assert "criteria_evaluations_json" in columns

        row = store.get_result_record("old-job")
        assert row["criteria_evaluations"] == []
        assert row["task_breakdown"][0]["correct_answer_or_criteria"].startswith("K1 (1/2)")
        assert row["task_breakdown"][0]["student_answer"] == "ответ ученика"

        # Миграция не делает backfill строк report_reviews.
        assert store.get_report_review("old-job") is None
        count = store._conn.execute("SELECT COUNT(*) FROM report_reviews").fetchone()[0]
        assert count == 0

        # Старая запись при первом открытии становится черновиком с пустыми criteria.
        draft = store.get_or_create_report_review("old-job")
        assert draft["status"] == "draft"
        assert draft["version"] == 1
        assert draft["model_criteria_evaluations"] == []
        assert draft["final_criteria_evaluations"] == []
        assert draft["model_total_score"] == 1.0
        assert draft["final_percentage"] == 50.0
        assert draft["approved_at"] is None

        again = store.get_or_create_report_review("old-job")
        assert again["version"] == 1

    def test_reopen_is_idempotent(self, tmp_path):
        db_path = tmp_path / "jobs.db"
        _make_old_db(db_path)
        store = JobStore(str(db_path))
        store.get_or_create_report_review("old-job")
        store._conn.close()

        reopened = JobStore(str(db_path))
        row = reopened.get_result_record("old-job")
        assert row["criteria_evaluations"] == []
        review = reopened.get_report_review("old-job")
        assert review["status"] == "draft"
        assert review["job_id"] == "old-job"

    def test_old_row_save_after_migration(self, tmp_path):
        db_path = tmp_path / "jobs.db"
        _make_old_db(db_path)
        store = JobStore(str(db_path))
        record = EvaluationRecord(**store.get_result_record("old-job"))
        record.criteria_evaluations = [make_criterion(19, "K1", 1, 2, "нет детали")]
        store.save_result(record)
        row = store.get_result_record("old-job")
        assert row["criteria_evaluations"][0]["criterion_id"] == "K1"
