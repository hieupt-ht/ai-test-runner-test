"""Nhập lại file có case đã có: chỉ cập nhật kết quả chờ, không đổi nội dung hay version."""

# ruff: noqa: F811  (fixture `env` import từ test_case_import_service)

from typing import Any

import pytest

from app.core.models.test_case import (
    ExecutionMode,
    PendingResult,
    TestCase,
    TestCaseContent,
    TestCaseStatus,
    TestStep,
)
from app.core.services.case_import import RESULT_COLUMNS
from tests.test_case_import_service import AN, LEAD, Env, env, row  # noqa: F401
from tests.xlsx_helpers import HEADERS, make_xlsx

HEADER = [*HEADERS, *[c.header for c in RESULT_COLUMNS]]
FAIL = PendingResult(status="FAIL", actual_result="Hiện lỗi 500")


def rrow(
    group: str,
    screen: str,
    title: str = "Đăng nhập đúng",
    actual: str = "",
    status: str = "",
    step: Any = "",
) -> list[Any]:
    return [*row(group, screen, title=title), actual, status, step]


def book(*rows: list[Any]) -> bytes:
    return make_xlsx(list(rows), header=HEADER)


def existing_case(env: Env, user: Any = LEAD, screen: str = "SC-0001") -> TestCase:
    content = TestCaseContent(
        title="Đăng nhập đúng",
        steps=[TestStep(action="Bấm", expected="")],
        expected_result="Vào được",
        severity="HIGH",
        priority="P1",
    )
    return env.service.create(user, screen_id=screen, content=content)


def test_existing_case_with_status_only_updates_pending(env: Env) -> None:
    case = existing_case(env)

    outcome = env.service.import_cases(
        LEAD,
        book(rrow("A1", "SC-0001", title=" ĐĂNG NHẬP đúng ", actual="Hiện lỗi 500", status="Fail")),
    )

    assert outcome.errors == []
    assert outcome.created == []
    assert [c.id for c in outcome.updated] == [case.id]
    saved = env.test_cases.get(case.id)
    assert saved is not None
    assert saved.pending == FAIL
    assert (saved.version, saved.title, saved.updated_at) == (
        case.version,
        case.title,
        case.updated_at,
    )
    assert len(env.test_cases.list_all()) == 1


def test_existing_case_without_status_is_skipped(env: Env) -> None:
    case = existing_case(env)

    outcome = env.service.import_cases(LEAD, book(rrow("A1", "SC-0001")))

    assert outcome.errors == []
    assert outcome.created == [] and outcome.updated == []
    assert env.test_cases.get(case.id).pending is None  # type: ignore[union-attr]


def test_new_case_with_status_is_created_with_pending(env: Env) -> None:
    outcome = env.service.import_cases(
        LEAD, book(rrow("A1", "SC-0001", actual="Hiện lỗi 500", status="Fail"))
    )

    (created,) = outcome.created
    assert env.test_cases.get(created.id).pending == FAIL  # type: ignore[union-attr]
    assert created.pending == FAIL


@pytest.mark.parametrize(
    ("status", "label"),
    [
        (TestCaseStatus.IN_REVIEW, "Chờ duyệt"),
        (TestCaseStatus.APPROVED, "Đã duyệt"),
        (TestCaseStatus.ARCHIVED, "Lưu trữ"),
        (TestCaseStatus.DEPRECATED, "Ngừng dùng"),
    ],
)
def test_existing_case_in_wrong_state_with_status_is_row_error(
    env: Env, status: TestCaseStatus, label: str
) -> None:
    case = existing_case(env)
    env.test_cases.save(
        case.model_copy(update={"status": status}), expected_version=1, actor="lead@x.com"
    )
    other = rrow("B1", "SC-0001", title="Case khác")

    outcome = env.service.import_cases(
        LEAD, book(rrow("A1", "SC-0001", actual="x", status="Fail"), other)
    )

    assert [(e.row, e.message) for e in outcome.errors] == [
        (2, f"Case đang {label}, chưa ghi kết quả được")
    ]
    assert len(env.test_cases.list_all()) == 1  # cả file không nhập


@pytest.mark.parametrize("status", [TestCaseStatus.IN_REVIEW, TestCaseStatus.ARCHIVED])
def test_existing_case_in_wrong_state_without_status_is_skipped(
    env: Env, status: TestCaseStatus
) -> None:
    case = existing_case(env)
    env.test_cases.save(
        case.model_copy(update={"status": status}), expected_version=1, actor="lead@x.com"
    )

    outcome = env.service.import_cases(LEAD, book(rrow("A1", "SC-0001")))

    assert outcome.errors == []
    assert outcome.created == []


def test_existing_automation_case_with_status_is_row_error(env: Env) -> None:
    case = existing_case(env)
    env.test_cases.save(
        case.model_copy(update={"execution_mode": ExecutionMode.AUTOMATION}),
        expected_version=1,
        actor="lead@x.com",
    )

    outcome = env.service.import_cases(LEAD, book(rrow("A1", "SC-0001", status="Pass")))

    assert [e.message for e in outcome.errors] == ["Case chạy tự động, chưa ghi kết quả được"]


def test_tester_cannot_write_pending_on_case_they_cannot_run(env: Env) -> None:
    env.assign("SC-0002", "other@x.com")
    existing_case(env, screen="SC-0002")  # An không được giao SC-0002

    preview = env.service.preview_import(AN, book(rrow("A1", "SC-0002", status="Pass")))

    assert [e.message for e in preview.errors] == ["Bạn không được chạy case này"]


def test_assigned_tester_can_write_pending_on_leads_case(env: Env) -> None:
    case = existing_case(env, user=LEAD)  # An được giao SC-0001 nên chạy được

    outcome = env.service.import_cases(AN, book(rrow("A1", "SC-0001", status="Pass")))

    assert [c.id for c in outcome.updated] == [case.id]
    assert env.test_cases.get(case.id).pending == PendingResult(status="PASS")  # type: ignore[union-attr]


def test_two_rows_with_same_title_in_file_is_error(env: Env) -> None:
    outcome = env.service.import_cases(
        LEAD, book(rrow("A1", "SC-0001"), rrow("A2", "SC-0001", title=" đăng nhập ĐÚNG "))
    )

    assert [(e.row, e.column) for e in outcome.errors] == [(3, "Tiêu đề")]
    assert env.test_cases.list_all() == []


def test_preview_summary_counts(env: Env) -> None:
    existing_case(env)
    env.service.create(
        LEAD,
        screen_id="SC-0001",
        content=TestCaseContent(
            title="Quên mật khẩu",
            steps=[TestStep(action="Bấm", expected="")],
            expected_result="Có mail",
            severity="HIGH",
            priority="P1",
        ),
    )

    preview = env.service.preview_import(
        LEAD,
        book(
            rrow("A1", "SC-0001", status="Pass"),  # đã có, cập nhật kết quả chờ
            rrow("A2", "SC-0001", title="Quên mật khẩu"),  # đã có, bỏ qua
            rrow("A3", "SC-0001", title="Case mới"),  # mới
        ),
    )

    assert preview.errors == []
    assert (preview.summary.created, preview.summary.updated_pending, preview.summary.skipped) == (
        1,
        1,
        1,
    )


def test_mixed_import_writes_audit_for_both(env: Env) -> None:
    existing_case(env)

    outcome = env.service.import_cases(
        LEAD,
        book(
            rrow("A1", "SC-0001", status="Pass"),
            rrow("A2", "SC-0001", title="Case mới", actual="Lỗi", status="Fail"),
        ),
    )

    assert len(outcome.created) == 1 and len(outcome.updated) == 1
    actions = env.audit_actions()
    assert "IMPORT" in actions
    assert actions.count("PENDING_RESULT") == 2  # case cũ + case mới có kết quả
