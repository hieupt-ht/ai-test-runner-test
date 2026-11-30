"""Đọc file Excel (.xlsx) theo mẫu thành danh sách test case.

Đây là hàm thuần: nhận bytes của file và danh sách màn hình, trả kết quả đọc. Không đụng
Google Sheets. `parse_workbook` không xét quyền và trùng tiêu đề, việc đó do `check_import`.
"""

import re
import unicodedata
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from io import BytesIO
from typing import Any, Literal

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from pydantic import BaseModel, ValidationError

from app.core.models.module import name_key
from app.core.models.screen import Screen
from app.core.models.test_case import (
    ExecutionMode,
    PendingResult,
    Platform,
    Priority,
    Severity,
    TestCase,
    TestCaseContent,
    TestCaseStatus,
    TestType,
)

SHEET_NAME = "Test case"
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_DATA_ROWS = 2000
MAX_CASES = 300

_WRONG_TEMPLATE = "File không đúng mẫu, hãy tải file mẫu mới"
_REQUIRED = "Không được để trống"
_NOT_ASSIGNED = "Bạn chưa được giao màn hình này"
_CANNOT_RUN = "Bạn không được chạy case này"
_SCREEN_NOT_FOUND = "Không tìm thấy màn hình này trong dự án"
_SCREEN_ID = re.compile(r"^sc-\d+$", re.IGNORECASE)

# Giá trị ô Regression: chữ (đã hạ chữ thường) nào là Có, chữ nào là Không
_YES = {"có", "co", "x", "yes", "true"}
_NO = {"", "không", "khong", "no", "false"}


@dataclass(frozen=True)
class ImportColumn:
    header: str  # chữ đúng ở dòng 1, ví dụ "Mã nhóm"
    field: str | None  # tên trường TestCaseContent; None cho "Mã nhóm"/"Màn hình"/bước
    level: Literal["group", "case", "step"]
    required: bool
    choices: tuple[str, ...] = ()  # cho data validation của file mẫu


# Danh sách cột khai báo MỘT chỗ: file mẫu, bộ đọc và test đều dùng chung
COLUMNS: tuple[ImportColumn, ...] = (
    ImportColumn("Mã nhóm", None, "group", True),
    ImportColumn("Màn hình", None, "case", True),
    ImportColumn("Mã yêu cầu", "requirement_ref", "case", False),
    ImportColumn("Tiêu đề", "title", "case", True),
    ImportColumn("Điều kiện trước", "precondition", "case", False),
    ImportColumn("Dữ liệu test", "test_data", "case", False),
    ImportColumn("Điểm bắt đầu", "start_point", "case", False),
    ImportColumn("Bước làm", None, "step", True),
    ImportColumn("Mong đợi của bước", None, "step", False),
    ImportColumn("Kết quả mong đợi", "expected_result", "case", True),
    ImportColumn("Điều kiện sau", "postcondition", "case", False),
    ImportColumn("Mức độ", "severity", "case", True, tuple(s.value for s in Severity)),
    ImportColumn("Ưu tiên", "priority", "case", True, tuple(p.value for p in Priority)),
    ImportColumn("Nền tảng", "platform", "case", False, tuple(p.value for p in Platform)),
    ImportColumn("Loại test", "test_type", "case", False, tuple(t.value for t in TestType)),
    ImportColumn("Regression", "regression", "case", False, ("Có", "Không")),
)

# 4 cột kết quả TUỲ CHỌN nối sau 16 cột trên (file có 16 đến 20 cột đều hợp lệ)
RESULT_COLUMNS: tuple[ImportColumn, ...] = (
    ImportColumn("Kết quả sau test", None, "case", False),
    ImportColumn("Trạng thái", None, "case", False, ("Pass", "Fail", "Blocked")),
    ImportColumn("Bước lỗi", None, "case", False),
    ImportColumn("Link bằng chứng", None, "case", False),
)
_ALL_COLUMNS = (*COLUMNS, *RESULT_COLUMNS)

_HEADER_OF_FIELD = {c.field: c.header for c in COLUMNS if c.field}
_COL = {c.header: i for i, c in enumerate(_ALL_COLUMNS)}
_ACTUAL, _STATUS, _STEP, _LINK = (c.header for c in RESULT_COLUMNS)

_STATUS_WORDS = {
    "pass": "PASS",
    "đạt": "PASS",
    "fail": "FAIL",
    "không đạt": "FAIL",
    "blocked": "BLOCKED",
    "bị chặn": "BLOCKED",
}
MAX_ACTUAL = 2000
MAX_LINK = 500


class ImportIssue(BaseModel):
    row: int | None
    column: str | None = None
    message: str


class ParsedCase(BaseModel):
    group: str
    row: int  # dòng đầu của nhóm
    screen_id: str
    screen_name: str
    title: str
    step_count: int
    content: TestCaseContent  # execution_mode luôn MANUAL, không media
    pending: PendingResult | None = None  # kết quả trong file (chưa chạy chính thức)
    existing_id: str | None = None  # case đã có (cùng màn hình + tiêu đề): chỉ ghi kết quả chờ


class ImportSummary(BaseModel):
    """Đếm theo cách xử lý từng case trong file (do `check_import` tính)."""

    created: int = 0  # case mới sẽ được tạo
    updated_pending: int = 0  # case đã có, chỉ cập nhật kết quả chờ
    skipped: int = 0  # case đã có, dòng không có Trạng thái nên bỏ qua


class ParseResult(BaseModel):
    cases: list[ParsedCase] = []
    errors: list[ImportIssue] = []
    warnings: list[ImportIssue] = []
    # Tên màn hình sẽ được tạo mới (chỉ khi nhập theo module), theo thứ tự trong file
    new_screens: list[str] = []
    summary: ImportSummary = ImportSummary()


def _file_error(message: str) -> ParseResult:
    return ParseResult(errors=[ImportIssue(row=None, message=message)])


def _cell_text(value: Any) -> str:
    """Đổi một ô về chuỗi đã cắt khoảng trắng."""
    if value is None:
        return ""
    if isinstance(value, bool):  # phải xét trước int vì bool cũng là int
        return "Có" if value else "Không"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime | date):
        return value.isoformat()
    # NFC: chữ có dấu gõ kiểu tổ hợp (NFD) vẫn so khớp được với chữ dựng sẵn
    return unicodedata.normalize("NFC", str(value)).strip()


class _TooManyRows(Exception):
    """Sheet có quá nhiều dòng: dừng đọc sớm để không tốn bộ nhớ."""


# Tổng số dòng được quét tối đa (kể cả dòng trống), chặn sheet phình bằng hàng triệu dòng trống
_MAX_SCANNED_ROWS = MAX_DATA_ROWS * 5 + 1


# Tổng dung lượng các phần trong file .xlsx sau khi giải nén (chặn file nén bom)
_MAX_UNPACKED_BYTES = 50 * 1024 * 1024
_UNREADABLE = "Không đọc được file .xlsx"


def _unpacked_size(data: bytes) -> int | None:
    """Tổng dung lượng sau giải nén theo khai báo trong file zip; None nếu không phải zip."""
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            return sum(item.file_size for item in archive.infolist())
    except zipfile.BadZipFile:
        return None


def _read_rows(data: bytes) -> list[list[str]] | None:
    """Đọc sheet dữ liệu thành các dòng 16 ô (dòng 1 là tiêu đề). None nếu không mở được.

    Dòng trống hoàn toàn không được giữ lại nhưng vẫn được đếm vào số dòng quét.
    Raise _TooManyRows nếu vượt giới hạn dòng.
    """
    try:
        wb = load_workbook(BytesIO(data), read_only=True, data_only=True)
        try:
            return _scan_sheet(wb)
        finally:
            wb.close()
    except _TooManyRows:
        raise
    except Exception:
        return None


def _scan_sheet(wb: Any) -> list[list[str]]:
    """Đọc các dòng của sheet dữ liệu trong workbook đã mở."""
    ws = wb[SHEET_NAME] if SHEET_NAME in wb.sheetnames else wb.worksheets[0]
    ws.reset_dimensions()  # file xuất từ công cụ khác đôi khi khai báo kích thước sai
    rows: list[list[str]] = []
    for scanned, raw in enumerate(ws.iter_rows(values_only=True), start=1):
        cells = [_cell_text(v) for v in raw[: len(_ALL_COLUMNS)]]
        cells += [""] * (len(_ALL_COLUMNS) - len(cells))
        # Giữ dòng 1 (tiêu đề), còn lại chỉ giữ dòng có dữ liệu, kèm số dòng thật
        if scanned == 1 or any(cells):
            rows.append([str(scanned), *cells])
        if scanned > _MAX_SCANNED_ROWS or len(rows) > MAX_DATA_ROWS + 1:
            raise _TooManyRows
    return rows


def _check_header(header: list[str]) -> ImportIssue | None:
    """Dòng 1 phải đúng 16 cột, rồi 0-4 cột kết quả đúng thứ tự (không phân biệt hoa thường).

    Cột kết quả thiếu thì phải thiếu từ cuối (16 đến 20 cột); sau đó không còn chữ nào.
    """
    header = header + [""] * (len(_ALL_COLUMNS) - len(header))
    for cell, column in zip(header, _ALL_COLUMNS, strict=True):
        if cell == "" and column in RESULT_COLUMNS:
            if any(header[_COL[column.header] :]):
                return ImportIssue(
                    row=1,
                    column=column.header,
                    message=f'{_WRONG_TEMPLATE}. Cột này phải là "{column.header}"',
                )
            return None
        if cell.casefold() != column.header.casefold():
            return ImportIssue(
                row=1,
                column=cell or "(trống)",
                message=f'{_WRONG_TEMPLATE}. Cột này phải là "{column.header}"',
            )
    return None


def _find_screen(text: str, screens: list[Screen]) -> tuple[Screen | None, str]:
    """Tìm màn hình theo mã hoặc tên. Trả (màn hình, lỗi); lỗi rỗng nếu ổn."""
    key = unicodedata.normalize("NFC", text).casefold()
    for screen in screens:
        if screen.id.casefold() == key:
            return screen, ""
    named = [s for s in screens if unicodedata.normalize("NFC", s.name).strip().casefold() == key]
    if len(named) > 1:
        return None, "Có nhiều màn hình tên này, hãy ghi mã màn hình"
    if not named:
        return None, _SCREEN_NOT_FOUND
    return named[0], ""


def _choice(column: ImportColumn, text: str) -> tuple[str | None, str]:
    """Chuẩn hoá giá trị chọn. Trả (giá trị, lỗi); giá trị None nghĩa là dùng mặc định/đang lỗi."""
    if column.header == "Regression":
        lowered = text.casefold()
        if lowered in _YES:
            return "true", ""
        if lowered in _NO:
            return "false", ""
        return None, "Giá trị không hợp lệ, hãy ghi Có hoặc Không"
    if not text:
        return None, _REQUIRED if column.required else ""
    for choice in column.choices:
        if choice.casefold() == text.casefold():
            return choice, ""
    return None, "Giá trị không hợp lệ, hãy chọn một trong: " + ", ".join(column.choices)


def _translate(error: Any) -> str:
    """Dịch lỗi Pydantic sang tiếng Việt."""
    kind = error["type"]
    if kind in ("missing", "string_too_short"):
        return _REQUIRED
    if kind == "string_too_long":
        return f"Quá {error['ctx']['max_length']} ký tự"
    if kind == "too_long":
        return f"Quá {error['ctx']['max_length']} bước"
    return "Giá trị không hợp lệ"


def _group_rows(
    rows: list[tuple[int, list[str]]], errors: list[ImportIssue]
) -> dict[str, list[tuple[int, list[str]]]]:
    """Gom các dòng theo Mã nhóm (nhóm phải liền nhau), ghi lỗi gom dòng vào `errors`."""
    groups: dict[str, list[tuple[int, list[str]]]] = {}
    current = ""
    for number, cells in rows:
        group = cells[_COL["Mã nhóm"]]
        if not group:
            errors.append(ImportIssue(row=number, column="Mã nhóm", message=_REQUIRED))
            continue
        if group != current and group in groups:
            errors.append(
                ImportIssue(
                    row=number,
                    column="Mã nhóm",
                    message="Các dòng của một nhóm phải nằm liền nhau",
                )
            )
            continue
        current = group
        groups.setdefault(group, []).append((number, cells))
    return groups


def _build_case(
    group: str,
    lines: list[tuple[int, list[str]]],
    screens: list[Screen],
    errors: list[ImportIssue],
    create_missing: bool,
    other_screen_ids: frozenset[str],
    warnings: list[ImportIssue],
) -> ParsedCase | None:
    """Dựng một case từ các dòng của nhóm; lỗi ghi vào `errors`, có lỗi thì trả None.

    `create_missing`: tên màn hình chưa có thì không lỗi, case mang `screen_id` rỗng và tên
    đó (để service tạo màn hình mới); riêng mã `SC-xxxx` không có trong `screens` vẫn là lỗi.
    """
    first_row, first = lines[0]
    before = len(errors)
    bad_columns: set[str] = set()  # cột đã báo lỗi, tránh báo trùng với lỗi Pydantic

    def fail(row: int, column: str, message: str) -> None:
        errors.append(ImportIssue(row=row, column=column, message=message))
        bad_columns.add(column)

    # Ô mức case ở các dòng sau phải trống hoặc giống hệt dòng đầu
    for number, cells in lines[1:]:
        for column in _ALL_COLUMNS:
            if column.level != "case":
                continue
            value = cells[_COL[column.header]]
            if value and value != first[_COL[column.header]]:
                fail(number, column.header, "Khác với dòng đầu của nhóm")

    screen_text = first[_COL["Màn hình"]]
    screen, screen_error = _find_screen(screen_text, screens)
    new_screen_name = ""
    if screen_text == "":
        fail(first_row, "Màn hình", _REQUIRED)
    elif screen is None:
        if create_missing and screen_error == _SCREEN_NOT_FOUND:
            if screen_text.upper() in other_screen_ids:
                fail(first_row, "Màn hình", f"Màn hình {screen_text.upper()} thuộc module khác")
            elif _SCREEN_ID.match(screen_text):
                fail(
                    first_row, "Màn hình", screen_error
                )  # mã không tồn tại, không tạo màn "SC-xxxx"
            else:
                new_screen_name = screen_text
        else:
            fail(first_row, "Màn hình", screen_error)

    data: dict[str, Any] = {}
    for col in COLUMNS:
        if col.field is None or col.level != "case":
            continue
        text = first[_COL[col.header]]
        if col.choices:
            chosen, choice_error = _choice(col, text)
            if choice_error:
                fail(first_row, col.header, choice_error)
            elif chosen is not None:
                data[col.field] = chosen == "true" if col.header == "Regression" else chosen
        else:
            data[col.field] = text
    data["steps"] = [
        {"action": cells[_COL["Bước làm"]], "expected": cells[_COL["Mong đợi của bước"]]}
        for _, cells in lines
    ]

    content: TestCaseContent | None = None
    try:
        content = TestCaseContent.model_validate(data)
    except ValidationError as exc:
        for error in exc.errors():
            loc = error["loc"]
            if loc[0] == "steps":
                # Lỗi của cả danh sách báo ở dòng đầu, lỗi của một bước báo đúng dòng đó
                row = lines[loc[1]][0] if len(loc) > 1 and isinstance(loc[1], int) else first_row
                header_name = "Mong đợi của bước" if loc[-1] == "expected" else "Bước làm"
            else:
                row, header_name = first_row, _HEADER_OF_FIELD[str(loc[0])]
            if header_name not in bad_columns:
                errors.append(ImportIssue(row=row, column=header_name, message=_translate(error)))

    pending = _read_pending(first_row, first, len(lines), fail, warnings)

    if len(errors) > before or content is None or (screen is None and not new_screen_name):
        return None
    return ParsedCase(
        group=group,
        row=first_row,
        screen_id=screen.id if screen else "",
        screen_name=screen.name if screen else new_screen_name,
        title=content.title,
        step_count=len(content.steps),
        content=content,
        pending=pending,
    )


def _read_pending(
    row: int,
    cells: list[str],
    step_count: int,
    fail: Callable[[int, str, str], None],
    warnings: list[ImportIssue],
) -> PendingResult | None:
    """Đọc 3 cột kết quả của dòng đầu nhóm. Lỗi gọi `fail`, cảnh báo ghi vào `warnings`."""
    actual, status_text, step_text, link = (
        cells[_COL[h]] for h in (_ACTUAL, _STATUS, _STEP, _LINK)
    )

    def warn(column: str, message: str) -> None:
        warnings.append(ImportIssue(row=row, column=column, message=message))

    if not status_text:
        if actual or step_text or link:
            warn(_STATUS, "Không có Trạng thái nên bỏ qua kết quả")
        return None
    status = _STATUS_WORDS.get(unicodedata.normalize("NFC", status_text).casefold())
    if status is None:
        fail(row, _STATUS, "Trạng thái phải là Pass, Fail hoặc Blocked")
        return None
    if len(actual) > MAX_ACTUAL:
        fail(row, _ACTUAL, f"Quá {MAX_ACTUAL} ký tự")
        return None
    if status != "PASS" and not actual:
        fail(row, _ACTUAL, "Fail/Blocked cần ghi Kết quả sau test")
        return None
    if link and (not link.startswith("https://") or len(link) > MAX_LINK):
        fail(row, _LINK, f"Link phải bắt đầu bằng https:// và tối đa {MAX_LINK} ký tự")
        return None
    failed_step: int | None = None
    if step_text and status != "FAIL":
        warn(_STEP, "Bước lỗi chỉ dùng khi Fail nên bỏ qua")
    elif step_text:
        if not step_text.isdigit() or not 1 <= int(step_text) <= step_count:
            fail(row, _STEP, f"Bước lỗi phải là số từ 1 đến {step_count}")
            return None
        failed_step = int(step_text)
    return PendingResult(
        status=status,
        actual_result=actual,
        failed_step=failed_step,
        evidence_url=link or None,
    )


def parse_workbook(
    data: bytes,
    screens: list[Screen],
    *,
    create_missing: bool = False,
    other_screen_ids: set[str] | None = None,
) -> ParseResult:
    """Đọc file .xlsx theo mẫu. Lỗi xếp theo số dòng (lỗi chung của file đứng đầu).

    `create_missing=True` (nhập theo module): tên màn hình chưa có không phải lỗi mà được gom
    vào `ParseResult.new_screens` để tạo mới. `other_screen_ids` là mã các màn hình có thật
    nhưng thuộc module khác: ghi mã đó trong file thì báo "thuộc module khác".
    """
    if len(data) > MAX_FILE_BYTES:
        return _file_error("File quá lớn, tối đa 2 MB")
    unpacked = _unpacked_size(data)
    if unpacked is None:
        return _file_error(_UNREADABLE)
    if unpacked > _MAX_UNPACKED_BYTES:
        return _file_error("File quá lớn sau khi giải nén")
    try:
        all_rows = _read_rows(data)
    except _TooManyRows:
        return _file_error(f"File có quá {MAX_DATA_ROWS} dòng dữ liệu")
    if all_rows is None:
        return _file_error(_UNREADABLE)

    header = all_rows[0][1:] if all_rows else [""] * len(COLUMNS)
    header_error = _check_header(header)
    if header_error:
        return ParseResult(errors=[header_error])

    # Mỗi dòng đã kèm số dòng thật trong file ở ô đầu; dòng trống đã được bỏ
    rows = [(int(line[0]), line[1:]) for line in all_rows[1:]]

    errors: list[ImportIssue] = []
    warnings: list[ImportIssue] = []
    groups = _group_rows(rows, errors)
    if len(groups) > MAX_CASES:
        return _file_error(f"File có quá {MAX_CASES} test case, hãy chia nhỏ file")

    other_ids = frozenset(item.upper() for item in other_screen_ids or ())
    cases: list[ParsedCase] = []
    for group, lines in groups.items():
        case = _build_case(group, lines, screens, errors, create_missing, other_ids, warnings)
        if case:
            cases.append(case)
    errors.sort(key=lambda e: e.row or 0)
    new_screens = _unify_new_screens(cases)
    warnings.sort(key=lambda e: e.row or 0)
    return ParseResult(cases=cases, errors=errors, warnings=warnings, new_screens=new_screens)


def _unify_new_screens(cases: list[ParsedCase]) -> list[str]:
    """Gom tên màn hình mới theo khoá so tên; mọi case dùng cách viết của lần xuất hiện đầu."""
    spelling: dict[str, str] = {}
    for case in cases:
        if not case.screen_id:
            spelling.setdefault(name_key(case.screen_name), case.screen_name)
    for case in cases:
        if not case.screen_id:
            case.screen_name = spelling[name_key(case.screen_name)]
    return list(spelling.values())


# Case ở hai trạng thái này coi như không còn dùng: khi trùng tiêu đề, ưu tiên case đang dùng
_INACTIVE = {TestCaseStatus.ARCHIVED, TestCaseStatus.DEPRECATED}

# Tên trạng thái ghi trong lỗi "Case đang <trạng thái>, chưa ghi kết quả được"
_STATE_LABELS = {
    TestCaseStatus.IN_REVIEW: "Chờ duyệt",
    TestCaseStatus.APPROVED: "Đã duyệt",
    TestCaseStatus.ARCHIVED: "Lưu trữ",
    TestCaseStatus.DEPRECATED: "Ngừng dùng",
}


def _title_key(title: str) -> str:
    """Khoá so tiêu đề: bỏ khoảng trắng hai đầu, không phân biệt hoa thường."""
    return title.strip().casefold()


def _find_existing(existing: list[TestCase]) -> dict[tuple[str, str], TestCase]:
    """Case đã có theo (màn hình, tiêu đề chuẩn hoá); trùng nhau thì ưu tiên case đang dùng."""
    found: dict[tuple[str, str], TestCase] = {}
    for case in sorted(existing, key=lambda c: (c.status in _INACTIVE, c.id)):
        found.setdefault((case.screen_id, _title_key(case.title)), case)
    return found


def _result_problem(case: TestCase) -> str | None:
    """Lý do case đã có chưa nhận kết quả chờ được (None = nhận được)."""
    if case.execution_mode == ExecutionMode.AUTOMATION:
        return "Case chạy tự động, chưa ghi kết quả được"
    if case.status not in (TestCaseStatus.DRAFT, TestCaseStatus.TESTED):
        return f"Case đang {_STATE_LABELS[case.status]}, chưa ghi kết quả được"
    return None


def check_import(
    result: ParseResult,
    *,
    existing: list[TestCase],
    allowed_screen_ids: set[str] | None,
    can_run: Callable[[TestCase], bool] | None = None,
) -> ParseResult:
    """Kiểm tra thêm sau khi đọc file: quyền, trùng tiêu đề, case đã có (hàm thuần).

    `allowed_screen_ids` là các màn hình người nhập được tạo case mới; None nghĩa là mọi màn hình
    (QA Lead/Admin). `can_run` cho biết người nhập có chạy được một case đã có không (None = có).
    Case đã có (cùng màn hình, cùng tiêu đề): không tạo mới; có Trạng thái thì ghi đè kết quả
    chờ (nếu case nhận được), không có thì bỏ qua. Hai dòng cùng tiêu đề trong file là lỗi.
    """
    errors = list(result.errors)
    by_key = _find_existing(existing)
    seen: dict[tuple[str, str], int] = {}
    cases: list[ParsedCase] = []
    summary = ImportSummary()
    for case in result.cases:
        # Màn hình mới (chưa có mã) so theo tên chuẩn hoá
        screen_key = case.screen_id or "new:" + name_key(case.screen_name)
        key = (screen_key, _title_key(case.title))
        if key in seen:
            errors.append(
                ImportIssue(
                    row=case.row,
                    column="Tiêu đề",
                    message=f"Trùng tiêu đề với dòng {seen[key]} trong file",
                )
            )
            continue
        seen[key] = case.row
        match = by_key.get((case.screen_id, key[1])) if case.screen_id else None
        if match is None:
            if allowed_screen_ids is not None and case.screen_id not in allowed_screen_ids:
                errors.append(ImportIssue(row=case.row, column="Màn hình", message=_NOT_ASSIGNED))
                continue
            summary.created += 1
            cases.append(case)
            continue
        cases.append(case.model_copy(update={"existing_id": match.id}))
        if case.pending is None:
            summary.skipped += 1
            continue
        problem = _result_problem(match)
        column = "Trạng thái"
        if problem is None and can_run is not None and not can_run(match):
            problem = _CANNOT_RUN
        step = case.pending.failed_step
        if problem is None and step is not None and step > len(match.steps):
            # Số bước đã kiểm theo FILE; case đã có trên Sheet có thể có số bước khác
            problem = f"Bước lỗi phải từ 1 đến {len(match.steps)} (case đã có)"
            column = "Bước lỗi"
        if problem is not None:
            errors.append(ImportIssue(row=case.row, column=column, message=problem))
        else:
            summary.updated_pending += 1
    errors.sort(key=lambda e: e.row or 0)
    return ParseResult(
        cases=cases,
        errors=errors,
        warnings=result.warnings,
        new_screens=result.new_screens,
        summary=summary,
    )


# Màn hình dùng trong case ví dụ của file mẫu
_EXAMPLE_SCREEN = "Đăng nhập"

# Nội dung sheet "Hướng dẫn": mỗi chuỗi là một dòng
_GUIDE_LINES = (
    "HƯỚNG DẪN NHẬP TEST CASE TỪ FILE EXCEL",
    "LƯU Ý: Xoá case ví dụ (dòng 2-4 ở sheet 'Test case') trước khi nhập, nếu không nó"
    " sẽ được nhập như case thật.",
    "",
    "Cách làm: điền sheet 'Test case', lưu file .xlsx, rồi chọn file ở nút Nhập từ Excel.",
    "Giữ nguyên dòng 1 (tiêu đề cột): không đổi chữ, không đổi thứ tự, không xoá cột.",
    "Dữ liệu bắt đầu từ dòng 2. Dòng trống hoàn toàn sẽ được bỏ qua.",
    "",
    "Gom dòng thành một case",
    "- Các dòng cùng 'Mã nhóm' là một test case; mỗi dòng là một bước theo thứ tự từ trên xuống.",
    "- Các ô của case (màn hình, tiêu đề...) ghi ở dòng đầu của nhóm. Ở dòng sau để trống,"
    " hoặc ghi giống hệt dòng đầu.",
    "- Các dòng của một nhóm phải nằm liền nhau. Mỗi dòng có dữ liệu đều phải có 'Mã nhóm'.",
    "",
    "Cột Màn hình",
    "- Ghi tên màn hình trong dự án (không phân biệt hoa thường).",
    "- Nếu hai màn hình trùng tên thì ghi mã màn hình, ví dụ SC-0001.",
    "- Tester chỉ nhập được vào màn hình mình đã được giao.",
    "",
    "Cột bắt buộc",
    "- Mã nhóm, Màn hình, Tiêu đề, Bước làm (mỗi dòng), Kết quả mong đợi, Mức độ, Ưu tiên.",
    "",
    "Cột chọn giá trị (đã có danh sách chọn sẵn)",
    "- Mức độ: LOW / MEDIUM / HIGH. Ưu tiên: P1 / P2 / P3.",
    "- Nền tảng: WEB / ANDROID / IOS (để trống là WEB).",
    "- Loại test: FUNCTIONAL / UI (để trống là FUNCTIONAL).",
    "- Regression: Có / Không (để trống là Không).",
    "",
    "Giới hạn",
    f"- File tối đa {MAX_FILE_BYTES // (1024 * 1024)} MB, {MAX_DATA_ROWS} dòng dữ liệu,"
    f" {MAX_CASES} test case mỗi lần. Chỉ nhận file .xlsx.",
    "- Tối đa 50 bước mỗi case.",
    "",
    "Bốn cột cuối (không bắt buộc): 'Kết quả sau test', 'Trạng thái' (Pass/Fail/Blocked),"
    " 'Bước lỗi' (số bước, chỉ khi Fail) và 'Link bằng chứng' (dán link Google Drive, bắt đầu"
    " bằng https://; nhớ chia sẻ cho người cần xem).",
    "- Có Trạng thái thì kết quả được giữ làm 'kết quả chờ'; nhập file KHÔNG chạy case."
    " Fail/Blocked bắt buộc ghi 'Kết quả sau test'.",
    "- Nhập lại file có case đã có (cùng màn hình, cùng tiêu đề): chỉ cập nhật kết quả chờ,"
    " không sửa nội dung case.",
    "",
    "Khi nhập xong, case ở trạng thái Nháp và là case test tay. Ảnh/video gắn thêm trong app.",
    "Nếu file còn lỗi, app báo lỗi theo từng dòng và không nhập case nào.",
)


def build_template() -> bytes:
    """Dựng file mẫu .xlsx: tiêu đề, danh sách chọn, một case ví dụ 3 bước và sheet hướng dẫn."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = SHEET_NAME
    ws.append([c.header for c in _ALL_COLUMNS])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    ws.freeze_panes = "A2"

    # Danh sách chọn sẵn cho các cột có giá trị cố định, áp cho các dòng dữ liệu cho phép
    last_row = MAX_DATA_ROWS + 1
    for index, column in enumerate(_ALL_COLUMNS, start=1):
        letter = get_column_letter(index)
        ws.column_dimensions[letter].width = max(14, len(column.header) + 4)
        if not column.choices:
            continue
        validation = DataValidation(
            type="list", formula1='"' + ",".join(column.choices) + '"', allow_blank=True
        )
        validation.add(f"{letter}2:{letter}{last_row}")
        ws.add_data_validation(validation)

    # Case ví dụ: 3 dòng cùng mã nhóm; ô mức case chỉ ghi ở dòng đầu
    case_cells = {
        "Mã nhóm": "A1",
        "Màn hình": _EXAMPLE_SCREEN,
        "Tiêu đề": "Đăng nhập thành công bằng email hợp lệ",
        "Điều kiện trước": "Đã có tài khoản",
        "Kết quả mong đợi": "Người dùng vào được trang chủ",
        "Mức độ": "HIGH",
        "Ưu tiên": "P1",
        "Nền tảng": "WEB",
        "Loại test": "FUNCTIONAL",
        "Regression": "Có",
    }
    steps = (
        ("Mở trang đăng nhập", "Thấy form đăng nhập"),
        ("Nhập email và mật khẩu đúng", ""),
        ("Bấm nút Đăng nhập", "Chuyển sang trang chủ"),
    )
    for number, (action, expected) in enumerate(steps):
        row = case_cells if number == 0 else {"Mã nhóm": "A1"}
        row = {**row, "Bước làm": action, "Mong đợi của bước": expected}
        ws.append([row.get(c.header, "") for c in _ALL_COLUMNS])

    guide = wb.create_sheet("Hướng dẫn")
    for line in _GUIDE_LINES:
        guide.append([line])
    guide["A1"].font = Font(bold=True, size=14)
    guide.column_dimensions["A"].width = 100

    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
