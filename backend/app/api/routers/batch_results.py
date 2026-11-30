"""Tester chạy hàng loạt: một request ghi kết quả nhiều case trong MỘT Run."""

import logging
from dataclasses import dataclass
from typing import Literal

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.deps import CurrentUser, ServicesDep
from app.api.project_access import load_project
from app.api.project_scope import ProjectScope, scope_for
from app.api.result_recording import notify_results_recorded
from app.api.routers.agent import AgentEvidence
from app.api.routers.manual_results import (
    _ASSIGNEE_PATTERN,
    _fail_run,
    _sync_issue,
    check_media,
)
from app.api.routers.test_cases import service_for
from app.api.services import Services
from app.core.locks.redis_lock import LockTimeout
from app.core.models.media import Media
from app.core.models.project import Project
from app.core.models.run import Evidence, Result, ResultStatus, Run, RunScope, RunStatus
from app.core.models.test_case import ExecutionMode, TestCase, TestCaseStatus
from app.core.models.user import User
from app.core.permissions import Action
from app.core.repositories.runs import RunInProgressError
from app.core.services.batch_results import build_step_results
from app.core.services.evidence_retention import prune_evidence
from app.core.services.test_cases import TestCaseService
from app.core.time import utc_now

router = APIRouter(prefix="/api/projects/{project_id}/test-cases", tags=["batch-results"])
logger = logging.getLogger(__name__)

MAX_ITEMS = 50
BUSY = "Đang có người ghi kết quả, hãy thử lại"


class BatchItem(BaseModel):
    case_id: str = Field(min_length=1, max_length=50)
    version: int = Field(ge=1)  # phiên bản case người chạy đang xem
    status: Literal["PASS", "FAIL", "BLOCKED"]
    actual_result: str = Field(default="", max_length=2000)  # "Kết quả sau test"
    failed_step: int | None = Field(default=None, ge=1)
    evidence: AgentEvidence = Field(default_factory=AgentEvidence)
    # Link bằng chứng ngoài app (vd. Google Drive), lưu như link của kết quả
    evidence_url: str | None = Field(default=None, max_length=500, pattern=r"^https://")
    assignee: str = Field(default="", max_length=39, pattern=_ASSIGNEE_PATTERN)  # dev sửa lỗi


class BatchRequest(BaseModel):
    environment: str = Field(min_length=1, max_length=200)
    build_version: str = Field(default="", max_length=50)
    items: list[BatchItem] = Field(min_length=1, max_length=MAX_ITEMS)


class BatchSaved(BaseModel):
    case_id: str
    case: TestCase


class BatchError(BaseModel):
    case_id: str
    message: str


class BatchResponse(BaseModel):
    run_id: str
    saved: list[BatchSaved]
    errors: list[BatchError]


class BatchRejected(BaseModel):
    """422: không case nào ghi được."""

    detail: str
    errors: list[BatchError]


def _problem(
    service: TestCaseService, user: User, case: TestCase | None, item: BatchItem
) -> str | None:
    """Lý do một case không ghi được (None = ghi được); mỗi case xét riêng."""
    if case is None:
        return "Không tìm thấy test case"
    if not service.can_run(user, case):
        return "Bạn không có quyền chạy test case này"
    if case.execution_mode != ExecutionMode.MANUAL:
        return "Case này chạy tự động, không gửi kết quả tay được"
    if case.status not in (TestCaseStatus.DRAFT, TestCaseStatus.TESTED):
        return "Chỉ gửi kết quả khi case đang Nháp hoặc Đã kiểm thử"
    if item.version != case.version:
        return "Case vừa được sửa, hãy tải lại"
    if item.status != "PASS" and not item.actual_result.strip():
        return "Fail/Blocked cần ghi Kết quả sau test"
    if item.failed_step is not None and item.failed_step > len(case.steps):
        return f"Bước lỗi phải từ 1 đến {len(case.steps)}"
    return None


def _media_problem(services: Services, project: Project, item: BatchItem) -> str | None:
    found: list[Media] = [] if item.evidence.video is None else [item.evidence.video]
    found.extend(item.evidence.screenshots)
    try:
        check_media(services, project, found)
    except HTTPException as error:
        return str(error.detail)
    return None


def _rejected(errors: list[BatchError]) -> JSONResponse:
    body = BatchRejected(detail="Không ghi được kết quả nào", errors=errors)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, content=body.model_dump(mode="json")
    )


@router.post(
    "/batch-results",
    response_model=BatchResponse,
    status_code=status.HTTP_201_CREATED,
    responses={422: {"model": BatchRejected}},
)
def submit_batch_results(
    project_id: str, body: BatchRequest, user: CurrentUser, services: ServicesDep
) -> BatchResponse | JSONResponse:
    project = load_project(services, user, project_id, Action.RUN_TEST_CASE, allow_archived=True)
    if project.archived:
        raise HTTPException(status.HTTP_409_CONFLICT, "Dự án đã lưu trữ")
    service = service_for(services, project)
    scope = scope_for(services, project)
    try:
        # Giữ khoá test-cases từ lúc kiểm version tới lúc xoá kết quả chờ (spec mục 5). Mọi việc
        # còn lại (tính lại trạng thái việc, issue, thông báo) làm SAU khi nhả khoá: khoá
        # assignments phải lấy trước test-cases, và để khoá không bị giữ lâu.
        with service.lock():
            recorded = _record(services, project, user, service, scope, body)
    except (RunInProgressError, LockTimeout):
        raise HTTPException(status.HTTP_409_CONFLICT, BUSY) from None
    if isinstance(recorded, JSONResponse):
        return recorded
    return _after(services, project, user, service, scope, recorded)


@dataclass
class _Recorded:
    """Những gì đã ghi xong dưới khoá, để làm nốt các việc phụ ngoài khoá."""

    run: Run
    results: list[Result]
    accepted: list[tuple[BatchItem, TestCase]]
    errors: list[BatchError]
    finished: list[TestCase]
    changed: list[TestCase]


def _record(
    services: Services,
    project: Project,
    user: User,
    service: TestCaseService,
    scope: ProjectScope,
    body: BatchRequest,
) -> "_Recorded | JSONResponse":
    cases = {case.id: case for case in service.list_cases()}
    accepted: list[tuple[BatchItem, TestCase]] = []
    errors: list[BatchError] = []
    seen: set[str] = set()
    for item in body.items:
        problem = (
            "Case xuất hiện hai lần trong một lần gửi"
            if item.case_id in seen
            else _problem(service, user, cases.get(item.case_id), item)
            or _media_problem(services, project, item)
        )
        seen.add(item.case_id)
        if problem is not None:
            errors.append(BatchError(case_id=item.case_id, message=problem))
        else:
            accepted.append((item, cases[item.case_id]))
    if not accepted:
        return _rejected(errors)

    run = scope.runs.create(
        triggered_by=user.email,
        scope=RunScope(case_ids=[case.id for _, case in accepted]),
        branch=project.branch,
        total=len(accepted),
        build_version=body.build_version,
    )
    screens = {screen.id: screen for screen in scope.screens.list_all()}
    results: list[Result] = []
    for item, case in accepted:
        failed_step = item.failed_step if item.status == "FAIL" else None
        screen = screens.get(case.screen_id)
        results.append(
            Result(
                id=f"{run.id}-{case.id}",
                run_id=run.id,
                test_case_id=case.id,
                status=ResultStatus(item.status),
                reason="" if item.status == "PASS" else item.actual_result,
                failed_step=failed_step,
                evidence=Evidence(
                    video=item.evidence.video,
                    screenshots=item.evidence.screenshots,
                    legacy_url=item.evidence_url,
                ),
                step_results=build_step_results(item.status, len(case.steps), failed_step),
                actual_result=item.actual_result,
                environment=body.environment,
                executed_by=user.email,
                case_version=item.version,
                dev_owner=item.assignee or (screen.dev_owner if screen else ""),
                created_at=utc_now(),
            )
        )
    try:
        scope.results.append_batch(results)
    except Exception:
        logger.error("Không ghi được kết quả hàng loạt vào run %s", run.id, exc_info=True)
        _fail_run(scope, run)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Không ghi được kết quả, hãy kiểm tra Sheet trước khi thử lại",
        ) from None
    run.status = RunStatus.COMPLETED
    run.finished_at = utc_now()
    run.passed = sum(1 for r in results if r.status == ResultStatus.PASS)
    run.failed = sum(1 for r in results if r.status == ResultStatus.FAIL)
    scope.runs.save(run)

    finished, changed = service.finish_batch(
        user,
        [(case.id, item.version, item.status != "BLOCKED") for item, case in accepted],
        {case.id: case for _, case in accepted},
    )
    return _Recorded(run, results, accepted, errors, finished, changed)


def _after(
    services: Services,
    project: Project,
    user: User,
    service: TestCaseService,
    scope: ProjectScope,
    done: _Recorded,
) -> BatchResponse:
    """Việc phụ sau khi kết quả đã ghi (ngoài khoá): lỗi chỉ ghi log, không làm hỏng request."""
    by_id = {case.id: case for case in done.finished}
    service.after_batch(done.changed)
    failed_creators = [case.created_by for (item, case) in done.accepted if item.status == "FAIL"]
    notify_results_recorded(services, project, done.run, failed_case_creators=failed_creators)
    for result in done.results:
        if result.status != ResultStatus.BLOCKED and result.test_case_id in by_id:
            _sync_issue(services, project, done.run, result, by_id[result.test_case_id], user)
    prune_evidence(scope.results, services.media_janitor, {c.id for _, c in done.accepted})
    return BatchResponse(
        run_id=done.run.id,
        saved=[
            BatchSaved(case_id=case.id, case=by_id.get(case.id, case)) for _, case in done.accepted
        ],
        errors=done.errors,
    )
