"""Nghiệp vụ test case: quyền theo từng case, chuyển trạng thái, AuditLog.

Sau mỗi lần ghi, service ghi AuditLog rồi tính lại trạng thái việc của màn hình.
Việc tính lại lấy khoá `assignments`, nên luôn chạy SAU KHI đã nhả khoá `test-cases`
(thứ tự khoá: assignments trước, test-cases sau, không bao giờ ngược lại).
"""

import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from googleapiclient.errors import HttpError
from pydantic import BaseModel, Field

from app.core.assignment_status import AssignmentStatusUpdater
from app.core.media.cloudinary import MediaJanitor
from app.core.models.assignment import Assignment
from app.core.models.media import ForeignMediaError, ensure_own_media
from app.core.models.module import name_key
from app.core.models.project import Project
from app.core.models.screen import Screen
from app.core.models.test_case import (
    CHANGED_FIELD_LABELS,
    RERUN_FIELDS,
    ExecutionMode,
    PendingResult,
    TestCase,
    TestCaseContent,
    TestCaseStatus,
    media_of,
)
from app.core.models.user import Role, User, normalize_email
from app.core.permissions import Action, can
from app.core.repositories.assignments import AssignmentRepository
from app.core.repositories.audit_log import AuditEntry, AuditLogRepository, AuditRecord
from app.core.repositories.members import ProjectMemberRepository
from app.core.repositories.modules import ModuleAssignmentRepository, ModuleRepository
from app.core.repositories.screens import ScreenRepository
from app.core.repositories.test_cases import (
    TestCaseNotFoundError,
    TestCaseRepository,
    VersionConflictError,
)
from app.core.repositories.users import UserRepository
from app.core.services.case_import import (
    ImportIssue,
    ParsedCase,
    ParseResult,
    check_import,
    parse_workbook,
)
from app.core.services.issue_sync import IssueSink, IssueSyncer
from app.core.services.module_work import ModuleWorkService
from app.core.services.notify import Notifier
from app.core.sheets.gateway import SheetAccessDeniedError
from app.core.sheets.table import MissingColumnsError

logger = logging.getLogger(__name__)

AUDIT_ENTITY = "test_case"
MAX_COMMENT_LENGTH = 1000
MAX_SYNC_BATCH_SIZE = 200
REVIEW_OFF = "Dự án đang tắt bước duyệt"
MANUAL_NO_REVIEW = "Case test tay không cần gửi duyệt"
CLAIM_MODULE_FIRST = "Hãy nhận module trước khi nhập"


class CaseAction(StrEnum):
    SUBMIT = "SUBMIT"
    APPROVE = "APPROVE"
    RETURN = "RETURN"
    DEPRECATE = "DEPRECATE"
    RESTORE = "RESTORE"
    ARCHIVE = "ARCHIVE"
    UNARCHIVE = "UNARCHIVE"


class InvalidTestCaseError(Exception):
    """Dữ liệu không hợp lệ (trả 422). `str(error)` là câu báo tiếng Việt."""


class TestCasePermissionError(Exception):
    """Không đủ quyền với case này (trả 403)."""

    __test__ = False  # pytest đừng tưởng đây là lớp test


class InvalidTransitionError(Exception):
    """Thao tác không hợp lệ ở trạng thái hiện tại (trả 409). `str(error)` là câu tiếng Việt."""


class ImportWriteError(Exception):
    """Google Sheets lỗi khi đang cấp mã/ghi case nhập từ file (router trả 503).

    Lỗi xảy ra trước khi có dòng nào được ghi, nên chưa có case nào được tạo.
    """


class ImportModuleNotFoundError(Exception):
    """Nhập vào module không tồn tại (router trả 422)."""


# Thao tác -> (trạng thái được phép đi từ đó, trạng thái đích). DEPRECATE xử lý riêng.
_TRANSITIONS: dict[CaseAction, tuple[set[TestCaseStatus], TestCaseStatus]] = {
    CaseAction.SUBMIT: ({TestCaseStatus.DRAFT}, TestCaseStatus.IN_REVIEW),
    CaseAction.APPROVE: ({TestCaseStatus.IN_REVIEW}, TestCaseStatus.APPROVED),
    CaseAction.RETURN: ({TestCaseStatus.IN_REVIEW}, TestCaseStatus.DRAFT),
    CaseAction.DEPRECATE: (
        {TestCaseStatus.DRAFT, TestCaseStatus.IN_REVIEW, TestCaseStatus.APPROVED},
        TestCaseStatus.DEPRECATED,
    ),
    CaseAction.RESTORE: ({TestCaseStatus.DEPRECATED}, TestCaseStatus.DRAFT),
    CaseAction.ARCHIVE: (
        {TestCaseStatus.APPROVED, TestCaseStatus.TESTED},
        TestCaseStatus.ARCHIVED,
    ),
    CaseAction.UNARCHIVE: ({TestCaseStatus.ARCHIVED}, TestCaseStatus.TESTED),
}
# Người duyệt (QA Lead/Admin) mới được làm; còn lại cần quyền sửa case.
_REVIEW_ACTIONS = {CaseAction.APPROVE, CaseAction.RETURN, CaseAction.RESTORE}

_CONTENT_FIELDS = list(TestCaseContent.model_fields)


def _content_of(case: TestCase) -> dict[str, Any]:
    """Phần nội dung của case, dạng dict thuần JSON để so sánh và ghi diff."""
    return case.model_dump(mode="json", include=set(_CONTENT_FIELDS))


@dataclass(frozen=True)
class SkippedCase:
    """Một case bị bỏ qua khi duyệt hàng loạt, kèm lý do để hiện cho người duyệt."""

    case_id: str
    reason: str


@dataclass
class BatchApproveResult:
    approved: list[TestCase] = field(default_factory=list)
    skipped: list[SkippedCase] = field(default_factory=list)


@dataclass
class ImportOutcome:
    """Kết quả nhập file: còn lỗi thì `created` rỗng và không có gì được ghi."""

    created: list[TestCase] = field(default_factory=list)
    updated: list[TestCase] = field(default_factory=list)  # case đã có, vừa ghi kết quả chờ
    skipped: int = 0  # case đã có mà dòng không có Trạng thái nên bỏ qua
    errors: list[ImportIssue] = field(default_factory=list)


class SyncIssuesResult(BaseModel):
    created: int = 0
    updated: int = 0
    closed: int = 0
    reopened: int = 0
    skipped: int = 0
    failed: list[SkippedCase] = Field(default_factory=list)


def _strip_media(value: Any) -> Any:
    """Lịch sử chỉ giữ chữ: mỗi ảnh/video chỉ còn loại và ghi chú, không giữ link."""
    if isinstance(value, dict):
        if "public_id" in value and "url" in value:
            return {"kind": value.get("kind"), "note": value.get("note", "")}
        return {key: _strip_media(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_strip_media(item) for item in value]
    return value


class TestCaseService:
    __test__ = False  # pytest đừng tưởng đây là lớp test

    def __init__(
        self,
        *,
        project_id: str,
        test_cases: TestCaseRepository,
        screens: ScreenRepository,
        assignments: AssignmentRepository,
        members: ProjectMemberRepository,
        status_updater: AssignmentStatusUpdater,
        audit_log: AuditLogRepository,
        issue_sync: IssueSink | None = None,
        project: Project | None = None,
        issue_syncer: IssueSyncer | None = None,
        notifier: Notifier | None = None,
        users: UserRepository | None = None,
        has_results: Callable[[str], bool] | None = None,
        cloud_name: str = "",
        drive_enabled: bool = False,
        janitor: MediaJanitor | None = None,
        modules: ModuleRepository | None = None,
        module_assignments: ModuleAssignmentRepository | None = None,
        module_work: ModuleWorkService | None = None,
    ) -> None:
        self._project_id = project_id
        self._test_cases = test_cases
        self._screens = screens
        self._assignments = assignments
        self._members = members
        self._status_updater = status_updater
        self._audit_log = audit_log
        self._issue_sync = issue_sync
        self._project = project
        self._issue_syncer = issue_syncer
        self._notifier = notifier
        self._users = users
        self._has_results = has_results
        self._cloud_name = cloud_name
        self._drive_enabled = drive_enabled
        self._janitor = janitor
        self._modules = modules
        self._module_assignments = module_assignments
        self._module_work = module_work
        self._screens_by_id: dict[str, Screen] | None = None

    @property
    def review_enabled(self) -> bool:
        """Dự án có bắt buộc QA duyệt không. Không biết dự án thì giữ hành vi cũ (có duyệt)."""
        return self._project is None or self._project.require_review

    # --- Đọc ---

    def list_cases(self) -> list[TestCase]:
        return self._test_cases.list_all()

    def get_case(self, case_id: str) -> TestCase:
        case = self._test_cases.get(case_id)
        if case is None:
            raise TestCaseNotFoundError(case_id)
        return case

    def history(self, case_id: str) -> list[AuditEntry]:
        return self._audit_log.list_for(AUDIT_ENTITY, case_id)

    # --- Quyền ---

    def _is_member(self, user: User) -> bool:
        return self._members.is_member(self._project_id, user.email)

    def _is_assigned(self, user: User, screen_id: str) -> bool:
        email = normalize_email(user.email)
        return any(
            a.screen_id == screen_id and a.assignee_email == email
            for a in self._assignments.list_all()
        )

    def can_edit(self, user: User, case: TestCase) -> bool:
        # Khoá theo người tạo (spec mục 4): được giao màn hình thì chỉ chạy, không sửa.
        return can(
            user,
            Action.EDIT_TEST_CASE,
            is_member=self._is_member(user),
            owns_or_assigned=case.created_by == normalize_email(user.email),
        )

    def can_run(self, user: User, case: TestCase) -> bool:
        owns_or_assigned = case.created_by == normalize_email(user.email) or self._is_assigned(
            user, case.screen_id
        )
        return can(
            user,
            Action.RUN_TEST_CASE,
            is_member=self._is_member(user),
            owns_or_assigned=owns_or_assigned,
        )

    def can_review(self, user: User) -> bool:
        return can(user, Action.REVIEW_TEST_CASE, is_member=self._is_member(user))

    def can_archive(self, user: User, case: TestCase) -> bool:
        return self.can_review(user) or (
            user.role == Role.TESTER
            and case.created_by == normalize_email(user.email)
            and self.can_edit(user, case)
        )

    # --- Ghi ---

    def create(self, user: User, *, screen_id: str, content: TestCaseContent) -> TestCase:
        allowed = can(
            user,
            Action.EDIT_TEST_CASE,
            is_member=self._is_member(user),
            owns_or_assigned=self._is_assigned(user, screen_id),
        )
        if not allowed:
            raise TestCasePermissionError("Bạn không có quyền tạo test case cho màn hình này")

        self._require_own_media(content)

        # Kiểm tra màn hình rồi tạo case trong CÙNG một khoá: màn hình không bị xoá chen vào giữa.
        with self._test_cases.lock():
            if self._screens.get(screen_id) is None:
                raise InvalidTestCaseError("Không tìm thấy màn hình")
            case = self._test_cases.create(
                screen_id=screen_id, content=content, actor=normalize_email(user.email)
            )

        self._audit(user, "CREATE", case.id, case.model_dump(mode="json"))
        self._sync_issue(case)
        self._refresh_status(case.screen_id)
        return case

    def update_content(
        self, user: User, case_id: str, *, version: int, content: TestCaseContent
    ) -> TestCase:
        case = self.get_case(case_id)
        self._require_edit(user, case)
        self._require_version(case, version)
        self._require_own_media(content)
        if case.status in (TestCaseStatus.DEPRECATED, TestCaseStatus.ARCHIVED):
            raise InvalidTransitionError(
                "Case đã lưu trữ hoặc ngừng dùng, hãy khôi phục trước khi sửa"
            )

        old_content = _content_of(case)
        new_content = content.model_dump(mode="json")
        if old_content == new_content:
            return case  # không đổi gì thì không ghi, không tăng version

        diff: dict[str, Any] = {
            field: [old_content[field], new_content[field]]
            for field in _CONTENT_FIELDS
            if old_content[field] != new_content[field]
        }
        # lấy từng trường (không dùng model_dump) để `steps` vẫn là TestStep chứ không thành dict
        changes: dict[str, Any] = {field: getattr(content, field) for field in _CONTENT_FIELDS}
        # Chỉ case Automation mới được giữ trạng thái "đã duyệt" khi dự án tắt bước duyệt
        keep_status = (
            not self.review_enabled
            and case.status == TestCaseStatus.APPROVED
            and case.execution_mode == ExecutionMode.AUTOMATION
            and content.execution_mode == ExecutionMode.AUTOMATION
        )
        mode_changed = content.execution_mode != case.execution_mode
        manual_tested = (
            case.execution_mode == ExecutionMode.MANUAL and case.status == TestCaseStatus.TESTED
        )
        review_states = (TestCaseStatus.IN_REVIEW, TestCaseStatus.APPROVED)
        needs_draft = case.status in review_states or manual_tested
        if mode_changed and case.status == TestCaseStatus.TESTED:
            needs_draft = True  # đổi cách chạy thì kết quả cũ không còn đúng
        if needs_draft and not keep_status:
            # Nội dung đã đổi thì phải duyệt/chạy lại từ đầu.
            diff["status"] = [case.status.value, TestCaseStatus.DRAFT.value]
            changes["status"] = TestCaseStatus.DRAFT
        saved = self._save(user, case, changes, version, "UPDATE", diff)
        self._clean_removed_media(case, content)
        if keep_status:
            self._note_edited(saved, [field for field in _CONTENT_FIELDS if field in diff])
        return saved

    def set_pending(
        self, user: User, items: list[tuple[str, PendingResult | None]]
    ) -> list[TestCase]:
        """Ghi/xoá kết quả chờ cho nhiều case (cần quyền chạy từng case). Không đổi version.

        Kiểm quyền hết trước, ghi một lượt, rồi ghi AuditLog `PENDING_RESULT` một lượt.
        """
        for case_id, _ in items:
            if not self.can_run(user, self.get_case(case_id)):
                raise TestCasePermissionError("Bạn không có quyền chạy test case này")
        saved = self._test_cases.set_pending_many(items)
        try:
            self._audit_log.record_many(
                [
                    AuditRecord(
                        actor=user.email,
                        action="PENDING_RESULT",
                        entity=AUDIT_ENTITY,
                        entity_id=case.id,
                        diff={
                            "pending": None
                            if case.pending is None
                            else case.pending.model_dump(mode="json")
                        },
                    )
                    for case in saved
                ]
            )
        except Exception:
            logger.warning("Không ghi được lịch sử kết quả chờ", exc_info=True)
        return saved

    def lock(self) -> AbstractContextManager[None]:
        """Khoá cả tab TestCases (chạy hàng loạt giữ khoá lúc kiểm version và ghi kết quả)."""
        return self._test_cases.lock()

    def clear_pending(self, case: TestCase) -> TestCase:
        """Xoá kết quả chờ sau khi case đã chạy. Lỗi chỉ ghi log (kết quả đã nằm trong Sheet)."""
        if case.pending is None:
            return case
        try:
            return self._test_cases.set_pending(case.id, None)
        except Exception:
            logger.warning("Không xoá được kết quả chờ của case %s", case.id, exc_info=True)
            return case

    def finish_batch(
        self, user: User, items: list[tuple[str, int, bool]], known: dict[str, TestCase]
    ) -> tuple[list[TestCase], list[TestCase]]:
        """Sau khi ghi kết quả hàng loạt: xoá kết quả chờ, case Nháp -> Đã kiểm thử.

        Trả (các case sau khi xử lý, các case vừa đổi trạng thái). Một lượt ghi Sheet và một
        lượt ghi AuditLog cho cả lô. KHÔNG ném lỗi: kết quả đã nằm trong Sheet nên lỗi ở đây
        chỉ ghi log (ném lỗi sẽ khiến người dùng bấm lại và sinh kết quả trùng). `known` là các
        case đã đọc trước đó, dùng khi không đọc lại được. Việc tính lại trạng thái việc và đồng
        bộ issue làm sau bằng `after_batch`, ngoài khoá test-cases (đúng thứ tự khoá).
        """
        try:
            before = {case_id: case.status for case_id, case in known.items()}
            finished = self._test_cases.finish_many(items, actor=normalize_email(user.email))
        except Exception:
            logger.warning("Không cập nhật được case sau khi chạy hàng loạt", exc_info=True)
            return [known[case_id] for case_id, _, _ in items if case_id in known], []
        changed = [c for c in finished if before.get(c.id) not in (None, c.status)]
        try:
            self._audit_log.record_many(
                [
                    AuditRecord(
                        actor=user.email,
                        action="MANUAL_TEST",
                        entity=AUDIT_ENTITY,
                        entity_id=case.id,
                        diff={"status": [before[case.id].value, case.status.value]},
                    )
                    for case in changed
                ]
            )
        except Exception:
            logger.warning("Không ghi được lịch sử chạy hàng loạt", exc_info=True)
        return finished, changed

    def after_batch(self, changed: list[TestCase]) -> None:
        """Đồng bộ issue và tính lại trạng thái việc cho các case vừa đổi (gọi sau khi nhả khoá)."""
        for case in changed:
            self._sync_issue(case)
        for screen_id in dict.fromkeys(case.screen_id for case in changed):
            self._refresh_status(screen_id)

    def transition(
        self, user: User, case_id: str, action: CaseAction, *, version: int, comment: str = ""
    ) -> TestCase:
        case = self.get_case(case_id)
        return self._transition_case(user, case, action, version, comment, refresh=True)

    def mark_tested(self, user: User, case_id: str, *, version: int) -> TestCase:
        """Case test tay đã có kết quả: DRAFT -> TESTED (đang TESTED thì giữ nguyên, không ghi)."""
        case = self.get_case(case_id)
        if not self.can_run(user, case):
            raise TestCasePermissionError("Bạn không có quyền chạy test case này")
        if case.execution_mode != ExecutionMode.MANUAL:
            raise InvalidTransitionError("Chỉ case test tay mới ghi nhận kết quả như vậy")
        if case.status == TestCaseStatus.TESTED:
            return case
        if case.status != TestCaseStatus.DRAFT:
            raise InvalidTransitionError(
                f"Không thể ghi kết quả khi case đang ở trạng thái {case.status.value}"
            )
        self._require_version(case, version)
        diff = {"status": [case.status.value, TestCaseStatus.TESTED.value]}
        return self._save(
            user, case, {"status": TestCaseStatus.TESTED}, version, "MANUAL_TEST", diff
        )

    def approve_many(self, user: User, items: list[tuple[str, int]]) -> BatchApproveResult:
        """Duyệt nhiều case một lượt; `items` là danh sách (case_id, version người duyệt đang xem).

        Lấy khoá tab TestCases một lần cho cả lượt và đọc Sheet một lần. Mỗi case vẫn kiểm tra
        version và trạng thái riêng: case lỗi thì bỏ qua (kèm lý do), các case còn lại vẫn được
        duyệt. Trạng thái việc chỉ tính lại một lần cho mỗi màn hình, sau khi đã nhả khoá.
        """
        if not self.can_review(user):
            raise TestCasePermissionError("Bạn không có quyền duyệt test case")
        if not self.review_enabled:
            raise InvalidTransitionError(REVIEW_OFF)

        result = BatchApproveResult()
        with self._test_cases.lock():
            by_id = {case.id: case for case in self._test_cases.list_all()}
            for case_id, version in items:
                case = by_id.get(case_id)
                try:
                    if case is None:
                        raise TestCaseNotFoundError(case_id)
                    result.approved.append(
                        self._transition_case(user, case, CaseAction.APPROVE, version, "")
                    )
                except TestCaseNotFoundError:
                    result.skipped.append(SkippedCase(case_id, "Không tìm thấy test case"))
                except VersionConflictError:
                    result.skipped.append(SkippedCase(case_id, "Case vừa được người khác cập nhật"))
                except InvalidTransitionError as error:
                    result.skipped.append(SkippedCase(case_id, str(error)))

        for screen_id in dict.fromkeys(case.screen_id for case in result.approved):
            self._refresh_status(screen_id)
        return result

    def approve_all_in_review(self, user: User) -> list[TestCase]:
        """Dự án vừa tắt bước duyệt: duyệt luôn mọi case đang chờ, một lượt ghi Sheet.

        Mỗi case ghi một dòng AuditLog `AUTO_APPROVE` rồi đẩy đồng bộ issue (nền, một luồng).
        """
        approved = self._test_cases.approve_all_in_review(normalize_email(user.email))
        for case in approved:
            self._audit(
                user,
                "AUTO_APPROVE",
                case.id,
                {"status": [TestCaseStatus.IN_REVIEW.value, TestCaseStatus.APPROVED.value]},
            )
            self._sync_issue(case)
        for screen_id in dict.fromkeys(case.screen_id for case in approved):
            self._refresh_status(screen_id)
        return approved

    def sync_issues(self, user: User) -> SyncIssuesResult:
        if not self.can_review(user):
            raise TestCasePermissionError("Bạn không có quyền đồng bộ issue")
        if self._issue_syncer is None or self._project is None:
            raise RuntimeError("GitHub chưa được cấu hình")

        result = SyncIssuesResult()
        screens = {screen.id: screen for screen in self._screens.list_all()}
        for case in self._test_cases.list_all()[:MAX_SYNC_BATCH_SIZE]:
            try:
                screen = screens.get(case.screen_id)
                outcome = self._issue_syncer.sync_case(
                    self._project,
                    case,
                    screen_name=screen.name if screen else "",
                    screen=screen,
                )
                setattr(result, outcome, getattr(result, outcome) + 1)
            except Exception as error:
                result.failed.append(SkippedCase(case.id, str(error)))
                if "giới hạn" in str(error):
                    break
        return result

    # --- Nhập từ file Excel ---

    def preview_import(
        self, user: User, data: bytes, *, module_id: str | None = None
    ) -> ParseResult:
        """Đọc và kiểm tra file, không ghi gì (bước xem trước)."""
        self._require_import(user)
        return self._check_file(user, data, self._assignments.list_all(), module_id)

    def import_cases(
        self, user: User, data: bytes, *, module_id: str | None = None
    ) -> ImportOutcome:
        """Nhập cả file một lượt: hoặc tạo hết các case, hoặc không tạo case nào.

        Số lượt gọi Google không tăng theo số case: một lần ghi case, một lần ghi AuditLog,
        mỗi màn hình tính lại trạng thái việc một lần. File được đọc và kiểm tra lại từ đầu
        BÊN TRONG khoá (assignments trước, test-cases sau), nên màn hình bị xoá hay việc bị
        bỏ giao sau bước xem trước đều bị phát hiện. `LockTimeout` để router trả 409.

        Có `module_id`: màn hình chưa có trong module được tạo luôn và giao cho những người
        đang làm module (thứ tự khoá: screens, assignments, module-assignments, test-cases).
        Màn hình tạo xong mà ghi case lỗi thì vẫn còn đó; nhập lại sẽ khớp tên, không tạo trùng.
        """
        self._require_import(user)
        with self._import_locks(module_id):
            assignments = self._assignments.list_all()
            result = self._check_file(user, data, assignments, module_id)
            if result.errors:
                return ImportOutcome(errors=result.errors)
            # Case đã có chỉ nhận kết quả chờ; chỉ case mới được tạo
            new_result = result.model_copy(
                update={"cases": [c for c in result.cases if c.existing_id is None]}
            )
            cases = new_result.cases
            if module_id is not None:
                cases = self._create_module_screens(user, new_result, module_id)
            items = [(case.screen_id, case.content) for case in cases]
            try:
                created = self._test_cases.create_many(items, actor=normalize_email(user.email))
            except (SheetAccessDeniedError, MissingColumnsError, HttpError) as error:
                raise ImportWriteError("Google Sheets đang bận, chưa nhập case nào") from error
            if module_id is not None:
                assignments = self._assignments.list_all()  # đã có việc giao mới
            pending_items = [
                (case.id, parsed.pending)
                for case, parsed in zip(created, cases, strict=True)
                if parsed.pending is not None
            ] + [(c.existing_id, c.pending) for c in result.cases if c.existing_id and c.pending]
            try:
                written = self._test_cases.set_pending_many(pending_items)
            except (SheetAccessDeniedError, MissingColumnsError, HttpError) as error:
                raise ImportWriteError(
                    "Đã tạo case nhưng chưa ghi được kết quả, hãy nhập lại file"
                ) from error
            by_id = {case.id: case for case in written}
            created = [by_id.get(case.id, case) for case in created]
            updated = [by_id[c.existing_id] for c in result.cases if c.existing_id in by_id]

        # Case đã nằm trên Sheet: các bước sau lỗi thì chỉ ghi log, không báo lỗi request,
        # để người dùng không bấm nhập lại và sinh case trùng.
        self._audit_import(user, created)
        self._audit_pending(user, written)
        screen_names = {case.screen_id: case.screen_name for case in cases}
        touched = list(dict.fromkeys(case.screen_id for case in created))
        for screen_id in touched:
            self._refresh_status(screen_id)
        try:
            self._notify_imported(user, created, assignments, screen_names)
        except Exception:
            logger.warning("Không gửi được thông báo nhập %d case", len(created), exc_info=True)
        return ImportOutcome(created=created, updated=updated, skipped=result.summary.skipped)

    @contextmanager
    def _import_locks(self, module_id: str | None) -> Iterator[None]:
        with ExitStack() as stack:
            if module_id is not None:
                stack.enter_context(self._screens.lock())
            stack.enter_context(self._assignments.lock())
            if module_id is not None and self._module_assignments is not None:
                stack.enter_context(self._module_assignments.lock())
            stack.enter_context(self._test_cases.lock())
            yield

    def _require_import(self, user: User) -> None:
        # Quyền chung: QA Lead/Admin, hoặc tester là thành viên. Tester được nhập vào màn hình
        # nào thì `check_import` xét theo từng nhóm dòng.
        allowed = can(
            user, Action.EDIT_TEST_CASE, is_member=self._is_member(user), owns_or_assigned=True
        )
        if not allowed:
            raise TestCasePermissionError("Bạn không có quyền tạo test case")

    def _check_file(
        self, user: User, data: bytes, assignments: list[Assignment], module_id: str | None = None
    ) -> ParseResult:
        """Đọc file theo màn hình hiện có, rồi xét quyền theo màn hình và trùng tiêu đề."""
        if module_id is not None:
            return self._check_module_file(user, data, module_id)
        result = parse_workbook(data, self._screens.list_all())
        allowed: set[str] | None = None  # QA Lead/Admin nhập được mọi màn hình
        if user.role == Role.TESTER:
            email = normalize_email(user.email)
            allowed = {a.screen_id for a in assignments if a.assignee_email == email}
        # Đọc case sau cùng, sát lúc ghi (đang giữ khoá thì đọc thẳng Sheet)
        return check_import(
            result,
            existing=self._test_cases.list_all(),
            allowed_screen_ids=allowed,
            can_run=lambda case: self.can_run(user, case),
        )

    def _check_module_file(self, user: User, data: bytes, module_id: str) -> ParseResult:
        """Như `_check_file` nhưng theo module: màn hình lạ sẽ được tạo, không xét việc giao."""
        assert self._modules is not None and self._module_assignments is not None
        if self._modules.get(module_id) is None:
            raise ImportModuleNotFoundError(module_id)
        if user.role == Role.TESTER:
            email = normalize_email(user.email)
            claimed = any(
                w.module_id == module_id and w.assignee_email == email
                for w in self._module_assignments.list_all()
            )
            if not claimed:
                return ParseResult(errors=[ImportIssue(row=None, message=CLAIM_MODULE_FIRST)])
        every_screen = self._screens.list_all()
        screens = [s for s in every_screen if s.module_id == module_id]
        others = {s.id for s in every_screen if s.module_id != module_id}
        result = parse_workbook(data, screens, create_missing=True, other_screen_ids=others)
        return check_import(
            result,
            existing=self._test_cases.list_all(),
            allowed_screen_ids=None,
            can_run=lambda case: self.can_run(user, case),
        )

    def _create_module_screens(
        self, user: User, result: ParseResult, module_id: str
    ) -> list[ParsedCase]:
        """Tạo màn hình mới, giao việc, trả các case đã có `screen_id` thật.

        Đang giữ các khoá của lần nhập. Lỗi Google ở bước này báo `ImportWriteError` trước khi
        ghi case nào (màn hình đã tạo thì nhập lại sẽ khớp tên).
        """
        assert self._module_work is not None
        try:
            new_screens = self._screens.create_many(result.new_screens, module_id=module_id)
            new_ids = {name_key(screen.name): screen.id for screen in new_screens}
            cases = [
                case.model_copy(update={"screen_id": new_ids[name_key(case.screen_name)]})
                if not case.screen_id
                else case
                for case in result.cases
            ]
            screen_ids = list(dict.fromkeys(case.screen_id for case in cases))
            also = user.email if user.role == Role.TESTER else None
            self._module_work.assign_new_screens(screen_ids, module_id, also=also)
        except (SheetAccessDeniedError, MissingColumnsError, HttpError) as error:
            raise ImportWriteError("Google Sheets đang bận, chưa nhập case nào") from error
        self._audit_new_screens(user, new_screens)
        return cases

    def _audit_new_screens(self, user: User, screens: list[Screen]) -> None:
        if not screens:
            return
        try:
            self._audit_log.record_many(
                [
                    AuditRecord(
                        actor=user.email,
                        action="CREATE",
                        entity="screen",
                        entity_id=screen.id,
                        diff=screen.model_dump(mode="json"),
                    )
                    for screen in screens
                ]
            )
        except Exception:
            logger.warning(
                "Không ghi được lịch sử cho %d màn hình vừa tạo", len(screens), exc_info=True
            )

    def _audit_pending(self, user: User, written: list[TestCase]) -> None:
        """Mỗi case vừa nhận kết quả chờ một dòng `PENDING_RESULT`, ghi một lượt."""
        if not written:
            return
        try:
            self._audit_log.record_many(
                [
                    AuditRecord(
                        actor=user.email,
                        action="PENDING_RESULT",
                        entity=AUDIT_ENTITY,
                        entity_id=case.id,
                        diff={"pending": case.pending.model_dump(mode="json")},
                    )
                    for case in written
                    if case.pending is not None
                ]
            )
        except Exception:
            logger.warning("Không ghi được lịch sử kết quả chờ", exc_info=True)

    def _audit_import(self, user: User, created: list[TestCase]) -> None:
        """Mỗi case một dòng `IMPORT` (diff như `CREATE`), ghi bằng một lời gọi Google."""
        entries = [
            AuditRecord(
                actor=user.email,
                action="IMPORT",
                entity=AUDIT_ENTITY,
                entity_id=case.id,
                diff=_strip_media(case.model_dump(mode="json")),
            )
            for case in created
        ]
        if not entries:
            return
        try:
            self._audit_log.record_many(entries)
        except Exception:
            logger.warning(
                "Không ghi được lịch sử cho %d case vừa nhập", len(entries), exc_info=True
            )

    def _notify_imported(
        self,
        user: User,
        created: list[TestCase],
        assignments: list[Assignment],
        screen_names: dict[str, str],
    ) -> None:
        """QA Lead/Admin nhập xong thì mỗi tester được giao nhận MỘT thông báo gộp."""
        if self._notifier is None or user.role not in (Role.ADMIN, Role.QA_LEAD):
            return
        count_by_screen: dict[str, int] = {}
        for case in created:
            count_by_screen[case.screen_id] = count_by_screen.get(case.screen_id, 0) + 1
        actor_email = normalize_email(user.email)
        # Gom theo tester: các màn hình (giữ thứ tự xuất hiện trong file) tester đó được giao
        screens_by_tester: dict[str, list[str]] = {}
        for screen_id in count_by_screen:
            for assignment in assignments:
                email = assignment.assignee_email
                if assignment.screen_id != screen_id or email == actor_email:
                    continue
                tester_screens = screens_by_tester.setdefault(email, [])
                if screen_id not in tester_screens:
                    tester_screens.append(screen_id)
        for email, screen_ids in screens_by_tester.items():
            self._notifier.cases_imported(
                email=email,
                project_id=self._project_id,
                count=sum(count_by_screen[screen_id] for screen_id in screen_ids),
                screen_names=[screen_names[screen_id] for screen_id in screen_ids],
            )

    # --- Nội bộ ---

    def _transition_case(
        self,
        user: User,
        case: TestCase,
        action: CaseAction,
        version: int,
        comment: str,
        *,
        refresh: bool = False,
    ) -> TestCase:
        if action in {CaseAction.ARCHIVE, CaseAction.UNARCHIVE}:
            if not self.can_archive(user, case):
                raise TestCasePermissionError("Bạn không có quyền lưu trữ test case này")
        elif action in _REVIEW_ACTIONS:
            if not self.can_review(user):
                raise TestCasePermissionError("Bạn không có quyền duyệt test case")
            if action in {CaseAction.APPROVE, CaseAction.RETURN} and not self.review_enabled:
                raise InvalidTransitionError(REVIEW_OFF)
        else:
            self._require_edit(user, case)
        self._require_version(case, version)

        allowed_from, target = _TRANSITIONS[action]
        manual = case.execution_mode == ExecutionMode.MANUAL
        if action == CaseAction.SUBMIT and manual:
            raise InvalidTransitionError(MANUAL_NO_REVIEW)
        if action == CaseAction.DEPRECATE and manual:
            allowed_from = {*allowed_from, TestCaseStatus.TESTED}
        if action == CaseAction.SUBMIT and not self.review_enabled:
            target = TestCaseStatus.APPROVED  # tắt bước duyệt: gửi là duyệt luôn
        if case.status not in allowed_from:
            raise InvalidTransitionError(
                f"Không thể thực hiện thao tác này khi case đang ở trạng thái {case.status.value}"
            )

        diff: dict[str, Any] = {"status": [case.status.value, target.value]}
        if action == CaseAction.RETURN:
            comment = comment.strip()
            if not 1 <= len(comment) <= MAX_COMMENT_LENGTH:
                raise InvalidTestCaseError("Trả lại phải kèm nhận xét")
            diff["comment"] = comment
        saved = self._save(
            user, case, {"status": target}, version, action.value, diff, refresh=refresh
        )
        if action == CaseAction.SUBMIT and target == TestCaseStatus.IN_REVIEW:
            self._notify_submitted(user, saved)
        if self._notifier is not None and case.created_by != normalize_email(user.email):
            if action == CaseAction.RETURN:
                self._notifier.case_returned(
                    email=case.created_by,
                    project_id=self._project_id,
                    case_id=case.id,
                    comment=comment,
                )
            elif action == CaseAction.APPROVE:
                self._notifier.case_approved(
                    email=case.created_by, project_id=self._project_id, case_id=case.id
                )
        return saved

    def _notify_submitted(self, actor: User, case: TestCase) -> None:
        """Báo cho người có quyền duyệt; lỗi đọc người nhận không làm hỏng việc gửi duyệt."""
        if self._notifier is None or self._users is None:
            return
        try:
            member_emails = {
                member.email for member in self._members.list_for_project(self._project_id)
            }
            actor_email = normalize_email(actor.email)
            recipients = [
                user.email
                for user in self._users.list_all()
                if user.active
                and user.email != actor_email
                and (
                    user.role == Role.ADMIN
                    or (user.role == Role.QA_LEAD and user.email in member_emails)
                )
            ]
            self._notifier.case_submitted(
                emails=recipients, project_id=self._project_id, case_id=case.id
            )
        except Exception:
            logger.warning(
                "Không xác định được người nhận khi case %s được gửi duyệt",
                case.id,
                exc_info=True,
            )

    def _require_edit(self, user: User, case: TestCase) -> None:
        if not self.can_edit(user, case):
            raise TestCasePermissionError("Bạn không có quyền sửa test case này")

    @staticmethod
    def _require_version(case: TestCase, version: int) -> None:
        """Báo xung đột ngay nếu người dùng đang xem bản cũ (trước cả kiểm tra trạng thái)."""
        if case.version != version:
            raise VersionConflictError(case)

    def _save(
        self,
        user: User,
        case: TestCase,
        changes: dict[str, Any],
        version: int,
        audit_action: str,
        diff: dict[str, Any],
        *,
        refresh: bool = True,
    ) -> TestCase:
        # `case` vừa đọc từ Sheet: chỉ đổi đúng các trường trong `changes`, còn lại giữ nguyên.
        saved = self._test_cases.save(
            case.model_copy(update=changes),
            expected_version=version,
            actor=normalize_email(user.email),
        )
        self._audit(user, audit_action, saved.id, diff)
        self._sync_issue(saved)
        # Trạng thái việc chỉ phụ thuộc trạng thái của các case. Case không đổi trạng thái
        # (ví dụ sửa chữ trong case Nháp) thì khỏi tính lại, đỡ vài lượt gọi Google.
        if refresh and "status" in changes:
            self._refresh_status(saved.screen_id)
        return saved

    def _require_own_media(self, content: TestCaseContent) -> None:
        """Mọi ảnh/video phải nằm trong kho của app (Cloudinary/Drive), không thì không ghi gì."""
        try:
            ensure_own_media(media_of(content), self._cloud_name, self._drive_enabled)
        except ForeignMediaError as error:
            raise InvalidTestCaseError(str(error)) from None

    def _clean_removed_media(self, old: TestCaseContent, new: TestCaseContent) -> None:
        """Xoá khỏi Cloudinary các file bản cũ có mà bản mới không còn (so theo public_id)."""
        if self._janitor is None:
            return
        kept = {item.public_id for item in media_of(new)}
        removed = [item for item in media_of(old) if item.public_id not in kept]
        if removed:
            self._janitor.delete(removed)

    def _note_edited(self, case: TestCase, changed_fields: list[str]) -> None:
        """Báo lên issue là case đã sửa tại chỗ; cần chạy lại nếu đổi phần ảnh hưởng kết quả cũ."""
        if self._issue_sync is None or self._project is None:
            return
        try:
            affects_results = any(name in RERUN_FIELDS for name in changed_fields)
            needs_rerun = (
                affects_results and self._has_results is not None and self._has_results(case.id)
            )
            self._issue_sync.note_case_edited(
                self._project,
                case,
                changed=[CHANGED_FIELD_LABELS[name] for name in changed_fields],
                needs_rerun=needs_rerun,
            )
        except Exception:
            logger.warning("Không báo được case %s đã sửa lên issue", case.id, exc_info=True)

    def _sync_issue(self, case: TestCase) -> None:
        if self._issue_sync is None or self._project is None:
            return
        try:
            if self._screens_by_id is None:
                self._screens_by_id = {screen.id: screen for screen in self._screens.list_all()}
            screen = self._screens_by_id.get(case.screen_id)
            self._issue_sync.sync_case(
                self._project,
                case,
                screen_name=screen.name if screen else "",
                screen=screen,
            )
        except Exception:
            # Case đã được ghi vào Sheet; lỗi GitHub không được khiến người dùng tạo lại.
            logger.warning("Không gửi được đồng bộ issue cho case %s", case.id, exc_info=True)

    def _refresh_status(self, screen_id: str) -> None:
        """Tính lại trạng thái việc, cố gắng hết sức: case đã ghi rồi thì không được báo lỗi.

        Nếu báo lỗi ở đây, người dùng tưởng chưa lưu và bấm lại, thế là sinh ra case trùng.
        Google bận (HttpError 429/5xx) cũng chỉ ghi log. Lần ghi sau của màn hình sẽ tính lại.
        """
        try:
            self._status_updater.refresh_screen(screen_id)
        except Exception:  # lỗi mạng/SSL/Redis cũng không được làm hỏng việc đã ghi xong
            logger.warning("Không tính lại được trạng thái việc của %s", screen_id, exc_info=True)

    def _audit(self, user: User, action: str, case_id: str, diff: dict[str, Any]) -> None:
        self._audit_log.record(
            actor=user.email,
            action=action,
            entity=AUDIT_ENTITY,
            entity_id=case_id,
            diff=_strip_media(diff),
        )
