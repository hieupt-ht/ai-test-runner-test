"""Giữ số lượt gọi Google của các thao tác ghi chính ở mức thấp (mỗi lượt ~0,3-0,6 giây)."""

# ruff: noqa: F811  (fixture import từ test_manual_results_api)

from fastapi.testclient import TestClient

from app.core.models.project import Project
from tests.fakes import FakeSheetsGateway
from tests.test_batch_results_api import batch, batch_url, item
from tests.test_manual_results_api import (  # noqa: F401
    an,
    cases_url,
    lead,
    new_case,
    project,
    result_body,
    submit,
)

# Trước khi tối ưu: lưu 1 kết quả = 22 lượt, chạy 10 case = 25 lượt (test đo trên Sheet mới tạo).
SAVE_ONE_RESULT_BUDGET = 17
BATCH_TEN_BUDGET = 17


def test_saving_one_result_stays_within_budget(
    an: TestClient, project: Project, gateway: FakeSheetsGateway
) -> None:
    case = new_case(an, project)
    gateway.calls.clear()

    response = submit(an, project, case["id"], result_body(version=case["version"]))

    assert response.status_code == 201
    assert len(gateway.calls) <= SAVE_ONE_RESULT_BUDGET, gateway.calls


def test_batch_of_ten_stays_within_budget(
    an: TestClient, project: Project, gateway: FakeSheetsGateway
) -> None:
    cases = [new_case(an, project, title=f"Case {n}") for n in range(10)]
    gateway.calls.clear()

    response = an.post(batch_url(project), json=batch([item(c) for c in cases]))

    assert response.status_code == 201
    assert len(gateway.calls) <= BATCH_TEN_BUDGET, gateway.calls
