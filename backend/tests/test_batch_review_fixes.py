"""Sửa các phát hiện Important sau review cả nhánh chạy hàng loạt (mỗi test đỏ trước khi sửa)."""

# ruff: noqa: F811  (fixture import từ các file test khác)

from typing import Any

import fakeredis
import pytest
from fastapi.testclient import TestClient

from app.core.assignment_status import AssignmentStatusUpdater
from app.core.locks.redis_lock import LockTimeout, redis_lock
from app.core.models.project import Project
from app.core.models.test_case import PendingResult
from app.core.repositories.test_cases import TestCaseRepository
from app.core.services.case_import import RESULT_COLUMNS
from tests.fakes import FakeSheetsGateway
from tests.test_batch_results_api import an, batch, batch_url, item, lead, project  # noqa: F401
from tests.test_case_import_pending import book, existing_case, rrow
from tests.test_case_import_service import LEAD
from tests.test_case_import_service import Env as ImportEnv
from tests.test_case_import_service import env as import_env  # noqa: F401
from tests.test_manual_results_api import new_case, rows
from tests.test_pending_result import FAIL_AT_3, make_case
from tests.test_test_case_service import Env, env  # noqa: F401


# --- I1: sau khi Results đã ghi, lỗi dọn dẹp không được làm request trả 500 ---
def test_cleanup_failure_after_results_written_still_returns_201(
    an: TestClient, project: Project, gateway: FakeSheetsGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = new_case(an, project)
    failed = {"on": False}
    original_get = TestCaseRepository.get

    def boom_finish(self: TestCaseRepository, *args: Any, **kwargs: Any) -> Any:
        failed["on"] = True
        raise RuntimeError("Sheet lỗi")

    def get_after(self: TestCaseRepository, case_id: str) -> Any:
        if failed["on"]:
            raise RuntimeError("Sheet vẫn lỗi")
        return original_get(self, case_id)

    monkeypatch.setattr(TestCaseRepository, "finish_many", boom_finish)
    monkeypatch.setattr(TestCaseRepository, "get", get_after)

    response = an.post(batch_url(project), json=batch([item(case)]))

    assert response.status_code == 201
    assert [s["case_id"] for s in response.json()["saved"]] == [case["id"]]
    assert len(rows(gateway, project, "Results")) == 1


# --- I2: không lấy khoá assignments khi còn giữ khoá test-cases ---
def test_status_refresh_happens_after_test_cases_lock_released(
    an: TestClient,
    project: Project,
    redis: fakeredis.FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = new_case(an, project)
    held: list[bool] = []

    def spy(self: AssignmentStatusUpdater, screen_id: str) -> None:
        held.append(bool(redis.exists(f"lock:{project.id}:test-cases")))

    monkeypatch.setattr(AssignmentStatusUpdater, "refresh_screen", spy)

    assert an.post(batch_url(project), json=batch([item(case)])).status_code == 201
    assert held and not any(held)


# --- I3: ghi kết quả chờ phải loại trừ với save() theo từng bản ghi ---
def test_set_pending_waits_for_record_lock(env: Env, redis: fakeredis.FakeRedis) -> None:
    case = make_case(env)

    with redis_lock(redis, f"lock:{env.project.id}:test-case:{case.id}", wait_seconds=1):
        with pytest.raises(LockTimeout):
            env.test_cases.set_pending(case.id, FAIL_AT_3)


def test_finish_many_waits_for_record_lock(env: Env, redis: fakeredis.FakeRedis) -> None:
    case = make_case(env)

    with redis_lock(redis, f"lock:{env.project.id}:test-case:{case.id}", wait_seconds=1):
        with pytest.raises(LockTimeout):
            env.test_cases.finish_many([(case.id, case.version, True)], actor="a@x.com")


def test_save_with_stale_case_keeps_newer_pending(env: Env) -> None:
    stale = make_case(env)  # đọc trước, chưa có kết quả chờ
    env.test_cases.set_pending(stale.id, FAIL_AT_3)

    saved = env.test_cases.save(
        stale.model_copy(update={"title": "Tiêu đề mới"}),
        expected_version=stale.version,
        actor="a@x.com",
    )

    assert saved.pending == FAIL_AT_3
    assert env.test_cases.get(stale.id).pending == FAIL_AT_3  # type: ignore[union-attr]


# --- I6: Bước lỗi trong file phải hợp lệ với case ĐÃ CÓ (số bước trên Sheet) ---
def test_reimport_failed_step_beyond_existing_case_steps_is_row_error(
    import_env: ImportEnv,
) -> None:
    existing_case(import_env)  # case có 1 bước
    first = rrow("A1", "SC-0001", actual="Lỗi", status="Fail", step=2)
    second = rrow("A1", "SC-0001", actual="", status="", step="")
    second[7] = "Bước hai"  # cột "Bước làm": file mới có 2 bước

    preview = import_env.service.preview_import(LEAD, book(first, second))

    assert [(e.row, e.column) for e in preview.errors] == [(2, "Bước lỗi")]
    assert "1" in preview.errors[0].message


_ = (RESULT_COLUMNS, PendingResult)
