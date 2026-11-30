"""Chạy hàng loạt: một request ghi kết quả nhiều case trong MỘT Run."""

# ruff: noqa: F811  (fixture import từ test_manual_results_api)

import json
from typing import Any

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.locks.redis_lock import redis_lock
from app.core.models.project import Project
from app.core.models.run import StepResult
from app.core.models.test_case import PendingResult
from app.core.models.user import Role
from app.core.repositories.test_cases import TestCaseRepository
from app.core.repositories.users import UserRepository
from app.core.services.batch_results import build_step_results
from tests.conftest import client_for
from tests.fakes import FakeGitHub, FakeSheetsGateway
from tests.test_manual_results_api import (  # noqa: F401
    an,
    cases_url,
    lead,
    media,
    new_case,
    project,
    rows,
)

THREE_STEPS = [{"action": f"Bước {n}", "expected": ""} for n in (1, 2, 3)]


def batch_url(project: Project) -> str:
    return cases_url(project, "/batch-results")


def item(case: dict[str, Any], status: str = "PASS", **changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "case_id": case["id"],
        "version": case["version"],
        "status": status,
        "actual_result": "" if status == "PASS" else "Hiện lỗi 500",
    }
    body.update(changes)
    return body


def batch(items: list[dict[str, Any]], **changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "environment": "Pixel 7 / Android 14",
        "build_version": "1.4.2",
        "items": items,
    }
    body.update(changes)
    return body


def case_of(an: TestClient, project: Project, case_id: str) -> dict[str, Any]:
    data: dict[str, Any] = an.get(cases_url(project, f"/{case_id}")).json()
    return data


def statuses(step_results: list[StepResult]) -> list[str]:
    return [step.status for step in step_results]


def test_build_step_results_pass() -> None:
    assert statuses(build_step_results("PASS", 3, None)) == ["PASS"] * 3


def test_build_step_results_fail_at_step() -> None:
    steps = build_step_results("FAIL", 4, 2)

    assert [s.step_no for s in steps] == [1, 2, 3, 4]
    assert statuses(steps) == ["PASS", "FAIL", "SKIPPED", "SKIPPED"]


def test_build_step_results_fail_without_step_and_blocked_are_all_skipped() -> None:
    assert statuses(build_step_results("FAIL", 2, None)) == ["SKIPPED"] * 2
    assert statuses(build_step_results("BLOCKED", 2, None)) == ["SKIPPED"] * 2


def test_three_cases_make_one_run(
    an: TestClient, project: Project, gateway: FakeSheetsGateway
) -> None:
    cases = [new_case(an, project, title=f"Case {n}") for n in range(3)]
    items = [item(cases[0]), item(cases[1], "FAIL", failed_step=2), item(cases[2])]

    response = an.post(batch_url(project), json=batch(items))

    assert response.status_code == 201
    body = response.json()
    assert [s["case_id"] for s in body["saved"]] == [c["id"] for c in cases]
    assert body["errors"] == []
    (run,) = rows(gateway, project, "Runs")
    assert (run["total"], run["passed"], run["failed"]) == ("3", "2", "1")
    assert run["status"] == "COMPLETED"
    assert run["build_version"] == "1.4.2"
    results = rows(gateway, project, "Results")
    assert [r["status"] for r in results] == ["PASS", "FAIL", "PASS"]
    assert {r["environment"] for r in results} == {"Pixel 7 / Android 14"}
    assert results[1]["reason"] == "Hiện lỗi 500"
    assert results[1]["actual_result"] == "Hiện lỗi 500"
    assert results[1]["failed_step"] == "2"
    assert all(case_of(an, project, c["id"])["status"] == "TESTED" for c in cases)


def test_step_results_are_built_by_server(
    an: TestClient, project: Project, gateway: FakeSheetsGateway
) -> None:
    case = new_case(an, project, steps=THREE_STEPS)

    an.post(batch_url(project), json=batch([item(case, "FAIL", failed_step=2)]))

    (result,) = rows(gateway, project, "Results")
    steps = json.loads(result["step_results_json"])
    assert [s["status"] for s in steps] == ["PASS", "FAIL", "SKIPPED"]


def test_batch_clears_pending(
    an: TestClient,
    project: Project,
    gateway: FakeSheetsGateway,
    redis: fakeredis.FakeRedis,
) -> None:
    case = new_case(an, project)
    repo = TestCaseRepository(
        gateway, project.spreadsheet_id, redis, project.id, cache_ttl_seconds=300
    )
    repo.set_pending(case["id"], PendingResult(status="FAIL", actual_result="Lỗi"))

    assert case_of(an, project, case["id"])["pending"]["status"] == "FAIL"

    response = an.post(batch_url(project), json=batch([item(case)]))

    assert response.status_code == 201
    assert response.json()["saved"][0]["case"]["pending"] is None
    assert case_of(an, project, case["id"])["pending"] is None


def test_blocked_keeps_draft_and_has_no_issue(
    an: TestClient, project: Project, github: FakeGitHub
) -> None:
    case = new_case(an, project)

    response = an.post(batch_url(project), json=batch([item(case, "BLOCKED")]))

    assert response.status_code == 201
    assert case_of(an, project, case["id"])["status"] == "DRAFT"
    assert github.issues.get(project.repo_full_name, []) == []


def test_one_stale_version_others_saved_total_counts_saved_only(
    an: TestClient, project: Project, gateway: FakeSheetsGateway
) -> None:
    cases = [new_case(an, project, title=f"Case {n}") for n in range(3)]
    stale = item(cases[0], version=9)

    response = an.post(batch_url(project), json=batch([stale, item(cases[1]), item(cases[2])]))

    assert response.status_code == 201
    body = response.json()
    assert [s["case_id"] for s in body["saved"]] == [cases[1]["id"], cases[2]["id"]]
    assert body["errors"] == [
        {"case_id": cases[0]["id"], "message": "Case vừa được sửa, hãy tải lại"}
    ]
    (run,) = rows(gateway, project, "Runs")
    assert run["total"] == "2"
    assert case_of(an, project, cases[0]["id"])["status"] == "DRAFT"


def test_all_failed_is_422_without_run(
    an: TestClient, project: Project, gateway: FakeSheetsGateway
) -> None:
    case = new_case(an, project)

    response = an.post(batch_url(project), json=batch([item(case, version=9)]))

    assert response.status_code == 422
    assert response.json()["errors"][0]["case_id"] == case["id"]
    assert rows(gateway, project, "Runs") == []
    assert rows(gateway, project, "Results") == []


def test_automation_and_unknown_cases_get_own_errors(an: TestClient, project: Project) -> None:
    ok = new_case(an, project, title="Tốt")
    auto = new_case(an, project, title="Tự động", execution_mode="AUTOMATION")
    unknown = {**item(ok), "case_id": "TC-999999"}

    response = an.post(batch_url(project), json=batch([item(ok), item(auto), unknown]))

    body = response.json()
    assert [s["case_id"] for s in body["saved"]] == [ok["id"]]
    messages = {e["case_id"]: e["message"] for e in body["errors"]}
    assert "tự động" in messages[auto["id"]]
    assert messages["TC-999999"] == "Không tìm thấy test case"


def test_duplicate_case_in_request_is_error_for_second(an: TestClient, project: Project) -> None:
    case = new_case(an, project)

    body = an.post(batch_url(project), json=batch([item(case), item(case)])).json()

    assert len(body["saved"]) == 1
    assert body["errors"][0]["case_id"] == case["id"]


def test_fail_and_blocked_need_actual_result(an: TestClient, project: Project) -> None:
    a, b, c = (new_case(an, project, title=f"Case {n}") for n in range(3))
    items = [
        item(a, "FAIL", actual_result=" "),
        item(b, "BLOCKED", actual_result=""),
        item(c),
    ]

    body = an.post(batch_url(project), json=batch(items)).json()

    assert [s["case_id"] for s in body["saved"]] == [c["id"]]
    assert {e["case_id"] for e in body["errors"]} == {a["id"], b["id"]}


def test_failed_step_beyond_step_count_is_row_error(an: TestClient, project: Project) -> None:
    case = new_case(an, project)  # 2 bước

    response = an.post(batch_url(project), json=batch([item(case, "FAIL", failed_step=3)]))

    assert response.status_code == 422


def test_fail_without_failed_step_or_evidence_is_saved_and_creates_issue(
    an: TestClient, project: Project, github: FakeGitHub
) -> None:
    case = new_case(an, project)

    response = an.post(batch_url(project), json=batch([item(case, "FAIL")]))

    assert response.status_code == 201
    ((issue, _),) = github.issues[project.repo_full_name]
    assert "test: fail" in issue.labels


def test_foreign_evidence_folder_is_row_error(an: TestClient, project: Project) -> None:
    case = new_case(an, project)
    bad = media("x", project=project, folder="guide")

    response = an.post(
        batch_url(project), json=batch([item(case, "FAIL", evidence={"screenshots": [bad]})])
    )

    assert response.status_code == 422


def test_own_evidence_is_saved(
    an: TestClient, project: Project, gateway: FakeSheetsGateway
) -> None:
    case = new_case(an, project)
    shot = media("proof", project=project)

    an.post(batch_url(project), json=batch([item(case, "FAIL", evidence={"screenshots": [shot]})]))

    assert shot["public_id"] in json.dumps(rows(gateway, project, "Results")[0])


@pytest.mark.parametrize("count", [0, 51])
def test_item_count_must_be_1_to_50(an: TestClient, project: Project, count: int) -> None:
    items = [{"case_id": f"TC-{n:06d}", "version": 1, "status": "PASS"} for n in range(count)]

    assert an.post(batch_url(project), json=batch(items)).status_code == 422


def test_environment_is_required(an: TestClient, project: Project) -> None:
    case = new_case(an, project)

    response = an.post(batch_url(project), json=batch([item(case)], environment=""))

    assert response.status_code == 422


def test_lock_busy_is_409(an: TestClient, project: Project, redis: fakeredis.FakeRedis) -> None:
    case = new_case(an, project)

    with redis_lock(redis, f"lock:{project.id}:test-cases", wait_seconds=1):
        response = an.post(batch_url(project), json=batch([item(case)]))

    assert response.status_code == 409
    assert response.json()["detail"] == "Đang có người ghi kết quả, hãy thử lại"


def test_sheet_error_is_503_and_run_failed(
    an: TestClient,
    project: Project,
    gateway: FakeSheetsGateway,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = new_case(an, project)
    original = gateway.append_rows

    def fail_results(sheet: str, tab: str, new_rows: list[list[str]]) -> None:
        if tab == "Results":
            raise RuntimeError("Sheet tạm lỗi")
        original(sheet, tab, new_rows)

    monkeypatch.setattr(gateway, "append_rows", fail_results)

    response = an.post(batch_url(project), json=batch([item(case)]))

    assert response.status_code == 503
    assert rows(gateway, project, "Runs")[0]["status"] == "FAILED"
    assert case_of(an, project, case["id"])["status"] == "DRAFT"


def test_rerun_with_old_version_is_rejected(an: TestClient, project: Project) -> None:
    case = new_case(an, project)
    an.post(batch_url(project), json=batch([item(case)]))

    response = an.post(batch_url(project), json=batch([item(case)]))  # version cũ

    assert response.status_code == 422


def test_non_member_gets_404(
    app: FastAPI, users: UserRepository, project: Project, an: TestClient
) -> None:
    case = new_case(an, project)
    stranger = client_for(app, users, "la@x.com", Role.TESTER)

    assert stranger.post(batch_url(project), json=batch([item(case)])).status_code == 404


def test_evidence_url_is_saved_as_result_link(
    an: TestClient, project: Project, gateway: FakeSheetsGateway
) -> None:
    case = new_case(an, project)
    link = "https://drive.google.com/drive/folders/abc123"

    response = an.post(batch_url(project), json=batch([item(case, evidence_url=link)]))

    assert response.status_code == 201
    (result,) = rows(gateway, project, "Results")
    assert json.loads(result["evidence_json"])["legacy_url"] == link


def test_evidence_url_must_be_https(an: TestClient, project: Project) -> None:
    case = new_case(an, project)

    response = an.post(
        batch_url(project), json=batch([item(case, evidence_url="http://drive.google.com/x")])
    )

    assert response.status_code == 422
