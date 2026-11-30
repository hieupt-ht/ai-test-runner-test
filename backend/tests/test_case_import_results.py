"""Bộ đọc file Excel: 3 cột kết quả tuỳ chọn (Kết quả sau test, Trạng thái, Bước lỗi)."""

from io import BytesIO
from typing import Any

import pytest
from openpyxl import load_workbook

from app.core.models.test_case import PendingResult
from app.core.services.case_import import (
    COLUMNS,
    RESULT_COLUMNS,
    build_template,
    parse_workbook,
)
from tests.test_case_import_parse import SCREENS, _row, _with
from tests.xlsx_helpers import HEADERS, make_xlsx

ACTUAL, STATUS, STEP, _LINK = (c.header for c in RESULT_COLUMNS)


def with_results(row: list[Any], actual: Any = "", status: Any = "", step: Any = "") -> list[Any]:
    return [*row, actual, status, step, ""]


def parse(rows: list[list[Any]], extra: int = 4) -> Any:
    header = [*HEADERS, *[c.header for c in RESULT_COLUMNS[:extra]]]
    return parse_workbook(make_xlsx(rows, header=header), SCREENS)


def test_result_columns_names_and_order() -> None:
    assert [c.header for c in RESULT_COLUMNS] == [
        "Kết quả sau test",
        "Trạng thái",
        "Bước lỗi",
        "Link bằng chứng",
    ]
    assert len(COLUMNS) == 16


@pytest.mark.parametrize("extra", [0, 1, 2, 3, 4])
def test_files_with_16_to_20_columns_are_valid(extra: int) -> None:
    rows = [_row() + [""] * extra]

    result = parse(rows, extra=extra)

    assert result.errors == []
    assert len(result.cases) == 1
    assert result.cases[0].pending is None


def test_wrong_extra_column_name_is_rejected() -> None:
    header = [*HEADERS, "Kết quả", "Trạng thái", "Bước lỗi", ""]

    result = parse_workbook(make_xlsx([_row() + ["", "", "", ""]], header=header), SCREENS)

    assert result.cases == []
    assert "File không đúng mẫu" in result.errors[0].message


def test_extra_columns_in_wrong_order_are_rejected() -> None:
    header = [*HEADERS, "Trạng thái", "Kết quả sau test"]

    result = parse_workbook(make_xlsx([_row() + ["", ""]], header=header), SCREENS)

    assert "File không đúng mẫu" in result.errors[0].message


def test_pass_result_is_read() -> None:
    result = parse([with_results(_row(), status="Pass")])

    assert result.errors == []
    assert result.cases[0].pending == PendingResult(status="PASS", actual_result="")


def test_fail_result_with_step_is_read() -> None:
    row = with_results(_with(_row(), "Bước làm", "Mở trang"), "Hiện lỗi 500", "Fail", 1)

    result = parse([row])

    assert result.cases[0].pending == PendingResult(
        status="FAIL", actual_result="Hiện lỗi 500", failed_step=1
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("pass", "PASS"),
        ("PASS", "PASS"),
        ("Đạt", "PASS"),
        ("fail", "FAIL"),
        ("Không đạt", "FAIL"),
        ("blocked", "BLOCKED"),
        ("Bị chặn", "BLOCKED"),
    ],
)
def test_status_spellings(text: str, expected: str) -> None:
    result = parse([with_results(_row(), "Lý do", text)])

    assert result.errors == []
    assert result.cases[0].pending is not None
    assert result.cases[0].pending.status == expected


def test_unknown_status_is_error() -> None:
    result = parse([with_results(_row(), "x", "Hên xui")])

    assert [e.message for e in result.errors] == ["Trạng thái phải là Pass, Fail hoặc Blocked"]
    assert result.errors[0].column == STATUS
    assert result.errors[0].row == 2


@pytest.mark.parametrize("status", ["Fail", "Blocked"])
def test_fail_or_blocked_needs_actual_result(status: str) -> None:
    result = parse([with_results(_row(), "", status)])

    assert [e.message for e in result.errors] == ["Fail/Blocked cần ghi Kết quả sau test"]
    assert result.errors[0].column == ACTUAL


@pytest.mark.parametrize("step", ["abc", 0, 2, "1.5"])
def test_failed_step_must_be_within_steps(step: Any) -> None:
    # Case chỉ có 1 bước
    result = parse([with_results(_row(), "Lỗi", "Fail", step)])

    assert [e.column for e in result.errors] == [STEP]


def test_failed_step_is_optional_for_fail() -> None:
    result = parse([with_results(_row(), "Lỗi", "Fail")])

    assert result.errors == []
    assert result.cases[0].pending is not None
    assert result.cases[0].pending.failed_step is None


def test_failed_step_on_pass_is_ignored_with_warning() -> None:
    result = parse([with_results(_row(), "", "Pass", 1)])

    assert result.errors == []
    assert result.cases[0].pending == PendingResult(status="PASS")
    assert [w.column for w in result.warnings] == [STEP]


def test_result_text_without_status_is_ignored_with_warning() -> None:
    result = parse([with_results(_row(), "Có lỗi gì đó", "", 1)])

    assert result.errors == []
    assert result.cases[0].pending is None
    assert [w.message for w in result.warnings] == ["Không có Trạng thái nên bỏ qua kết quả"]


def test_actual_result_longer_than_2000_is_error() -> None:
    result = parse([with_results(_row(), "x" * 2001, "Fail")])

    assert [e.column for e in result.errors] == [ACTUAL]


def test_result_cells_are_case_level_and_must_match_later_rows() -> None:
    first = with_results(_row(), "Lỗi", "Fail")
    second = with_results(_with(_row(), "Bước làm", "Bước hai"), "", "", "")
    third = with_results(_with(_row(), "Bước làm", "Bước ba"), "Khác", "", "")

    ok = parse([first, second])
    bad = parse([first, second, third])

    assert ok.errors == []
    assert [e.column for e in bad.errors] == [ACTUAL]
    assert bad.errors[0].row == 4


def test_template_has_status_dropdown() -> None:
    wb = load_workbook(BytesIO(build_template()))
    ws = wb["Test case"]

    formulas = [dv.formula1 for dv in ws.data_validations.dataValidation]
    assert '"Pass,Fail,Blocked"' in formulas


def test_template_parses_back_clean() -> None:
    result = parse_workbook(build_template(), SCREENS)

    assert result.errors == []


# ---- Cột 20 "Link bằng chứng" (tuỳ chọn, link https, ví dụ Google Drive) ----

LINK = "https://drive.google.com/drive/folders/abc123"


def parse_with_link(rows: list[list[Any]]) -> Any:
    header = [*HEADERS, *[c.header for c in RESULT_COLUMNS]]
    return parse_workbook(make_xlsx(rows, header=header), SCREENS)


def test_link_column_is_the_fourth_result_column() -> None:
    assert [c.header for c in RESULT_COLUMNS][3:] == ["Link bằng chứng"]


def test_pass_with_evidence_link_is_read() -> None:
    result = parse_with_link([[*_row(), "", "Pass", "", LINK]])

    assert result.errors == []
    assert result.cases[0].pending == PendingResult(status="PASS", evidence_url=LINK)


def test_link_is_trimmed() -> None:
    result = parse_with_link([[*_row(), "", "Pass", "", f"  {LINK}  "]])

    assert result.cases[0].pending.evidence_url == LINK


@pytest.mark.parametrize(
    "link", ["drive.google.com/x", "http://drive.google.com/x", "javascript:1"]
)
def test_link_must_be_https(link: str) -> None:
    result = parse_with_link([[*_row(), "", "Pass", "", link]])

    assert [e.column for e in result.errors] == ["Link bằng chứng"]


def test_link_longer_than_500_is_error() -> None:
    result = parse_with_link([[*_row(), "", "Pass", "", "https://x.com/" + "a" * 500]])

    assert [e.column for e in result.errors] == ["Link bằng chứng"]


def test_link_without_status_is_ignored_with_warning() -> None:
    result = parse_with_link([[*_row(), "", "", "", LINK]])

    assert result.errors == []
    assert result.cases[0].pending is None
    assert [w.column for w in result.warnings] == ["Trạng thái"]


def test_template_has_twenty_columns_and_parses_back() -> None:
    ws = load_workbook(BytesIO(build_template()))["Test case"]

    assert [cell.value for cell in ws[1]][16:] == [ACTUAL, STATUS, STEP, "Link bằng chứng"]
    assert parse_workbook(build_template(), SCREENS).errors == []
