"""Kết quả chờ trên case: lưu ở tab TestCases, không đổi version, giữ khi sửa nội dung."""

# ruff: noqa: F811  (fixture `env` import từ test_test_case_service)

import pytest

from app.core.models.test_case import (
    ExecutionMode,
    PendingResult,
    TestCase,
    TestCaseContent,
    TestStep,
)
from app.core.repositories.test_cases import TestCaseNotFoundError
from app.core.services.test_cases import TestCasePermissionError
from tests.test_test_case_service import (  # noqa: F401  (env là fixture)
    LEAD,
    TESTER_A,
    TESTER_B,
    Env,
    content,
    env,
)

FAIL_AT_3 = PendingResult(status="FAIL", actual_result="Hiện lỗi 500", failed_step=3)


def manual_content(steps: int = 3) -> TestCaseContent:
    base = content()
    return base.model_copy(
        update={
            "execution_mode": ExecutionMode.MANUAL,
            "steps": [TestStep(action=f"Bước {n}", expected="") for n in range(1, steps + 1)],
        }
    )


def make_case(env: Env, steps: int = 3) -> TestCase:
    return env.service.create(TESTER_A, screen_id="SC-0001", content=manual_content(steps))


def test_case_without_pending_reads_none(env: Env) -> None:
    case = make_case(env)

    assert env.test_cases.get(case.id).pending is None  # type: ignore[union-attr]


def test_pending_roundtrips_through_sheet(env: Env) -> None:
    case = make_case(env)

    env.test_cases.set_pending(case.id, FAIL_AT_3)

    assert env.test_cases.get(case.id).pending == FAIL_AT_3  # type: ignore[union-attr]


def test_pending_without_failed_step_roundtrips(env: Env) -> None:
    case = make_case(env)
    pending = PendingResult(status="BLOCKED", actual_result="Chưa có môi trường")

    env.test_cases.set_pending(case.id, pending)

    assert env.test_cases.get(case.id).pending == pending  # type: ignore[union-attr]


def test_clear_pending(env: Env) -> None:
    case = make_case(env)
    env.test_cases.set_pending(case.id, FAIL_AT_3)

    env.test_cases.set_pending(case.id, None)

    assert env.test_cases.get(case.id).pending is None  # type: ignore[union-attr]


def test_set_pending_keeps_version_and_updated_fields(env: Env) -> None:
    case = make_case(env)

    saved = env.test_cases.set_pending(case.id, FAIL_AT_3)

    assert (saved.version, saved.updated_at, saved.updated_by) == (
        case.version,
        case.updated_at,
        case.updated_by,
    )


def test_set_pending_many_writes_all(env: Env) -> None:
    first, second = make_case(env), make_case(env)

    env.test_cases.set_pending_many([(first.id, FAIL_AT_3), (second.id, None)])

    assert env.test_cases.get(first.id).pending == FAIL_AT_3  # type: ignore[union-attr]
    assert env.test_cases.get(second.id).pending is None  # type: ignore[union-attr]


def test_set_pending_unknown_case(env: Env) -> None:
    with pytest.raises(TestCaseNotFoundError):
        env.test_cases.set_pending("TC-999999", FAIL_AT_3)


def test_update_content_keeps_pending(env: Env) -> None:
    case = make_case(env)
    env.test_cases.set_pending(case.id, FAIL_AT_3)

    saved = env.service.update_content(
        TESTER_A,
        case.id,
        version=case.version,
        content=manual_content().model_copy(update={"title": "Tiêu đề mới"}),
    )

    assert saved.pending == FAIL_AT_3
    assert env.test_cases.get(case.id).pending == FAIL_AT_3  # type: ignore[union-attr]


def test_update_content_drops_failed_step_when_steps_shrink(env: Env) -> None:
    case = make_case(env, steps=3)
    env.test_cases.set_pending(case.id, FAIL_AT_3)

    saved = env.service.update_content(
        TESTER_A, case.id, version=case.version, content=manual_content(steps=2)
    )

    assert saved.pending == PendingResult(status="FAIL", actual_result="Hiện lỗi 500")
    assert env.test_cases.get(case.id).pending == saved.pending  # type: ignore[union-attr]


def test_update_content_keeps_failed_step_when_still_in_range(env: Env) -> None:
    case = make_case(env, steps=3)
    env.test_cases.set_pending(
        case.id, PendingResult(status="FAIL", actual_result="x", failed_step=2)
    )

    saved = env.service.update_content(
        TESTER_A, case.id, version=case.version, content=manual_content(steps=2)
    )

    assert saved.pending is not None and saved.pending.failed_step == 2


def test_service_set_pending_writes_audit(env: Env) -> None:
    case = make_case(env)

    (saved,) = env.service.set_pending(TESTER_A, [(case.id, FAIL_AT_3)])

    assert saved.pending == FAIL_AT_3
    assert saved.version == case.version
    assert env.service.history(case.id)[0].action == "PENDING_RESULT"


def test_service_set_pending_requires_can_run(env: Env) -> None:
    case = make_case(env)

    with pytest.raises(TestCasePermissionError):
        env.service.set_pending(TESTER_B, [(case.id, FAIL_AT_3)])


def test_service_set_pending_by_lead(env: Env) -> None:
    case = make_case(env)

    (saved,) = env.service.set_pending(LEAD, [(case.id, FAIL_AT_3)])

    assert saved.pending == FAIL_AT_3


def test_pending_evidence_url_is_stored_and_cleared(env: Env) -> None:
    case = make_case(env)
    link = "https://drive.google.com/drive/folders/abc123"

    env.service.set_pending(LEAD, [(case.id, PendingResult(status="PASS", evidence_url=link))])

    assert env.service.get_case(case.id).pending == PendingResult(status="PASS", evidence_url=link)
    env.service.set_pending(LEAD, [(case.id, None)])
    assert env.service.get_case(case.id).pending is None


def test_pending_evidence_url_must_be_https() -> None:
    with pytest.raises(ValueError):
        PendingResult(status="PASS", evidence_url="http://x.com/a")
