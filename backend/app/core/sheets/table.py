"""Đọc/ghi một tab của Google Sheet theo TÊN CỘT (hàng 1), không theo vị trí cột.

Nhờ vậy, người khác đổi thứ tự cột hay thêm cột lạ vào Sheet thì code vẫn đúng.
Hàng tiêu đề chỉ được nhớ NGẮN HẠN (HEADER_TTL_SECONDS giây) để mỗi lần ghi khỏi tốn thêm một
lượt gọi Google. Hết hạn là đọc lại, nên nếu ai đó đổi thứ tự cột thì code tự theo kịp sau
tối đa chừng đó giây. Khi đã đọc cả tab thì lấy luôn hàng đầu làm tiêu đề (và làm mới bộ nhớ).
"""

import time
import weakref
from dataclasses import dataclass

from app.core.sheets.gateway import SheetsGateway

Record = dict[str, str]

HEADER_TTL_SECONDS = 30.0

# Tiêu đề đã đọc, theo từng gateway rồi theo (spreadsheet, tab): (giờ đọc, tiêu đề).
# Gắn theo gateway để mỗi gateway giả trong test có bộ nhớ riêng.
_HEADERS: "weakref.WeakKeyDictionary[object, dict[tuple[str, str], tuple[float, list[str]]]]" = (
    weakref.WeakKeyDictionary()
)


def _now() -> float:
    return time.monotonic()


class MissingColumnsError(Exception):
    """Tab trong Sheet thiếu cột mà code cần."""


def column_letter(index: int) -> str:
    """Đổi chỉ số cột (bắt đầu từ 0) sang chữ cái của Sheet: 0→A, 25→Z, 26→AA."""
    letters = ""
    number = index + 1
    while number > 0:
        number, remainder = divmod(number - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return letters


def _fit(row: list[str], length: int) -> list[str]:
    """Đưa dòng về đúng số cột của tiêu đề.

    - Google bỏ các ô trống ở cuối dòng, nên phải đệm thêm "".
    - Ô bị gõ lạc ra ngoài cột cuối cùng thì bỏ qua.
    """
    return (row + [""] * length)[:length]


@dataclass(frozen=True)
class FoundRecord:
    """Một dòng vừa tìm được, kèm tiêu đề và ô thô để ghi lại mà không phải đọc lần nữa."""

    row_number: int
    record: Record
    header: list[str]
    cells: list[str]


@dataclass(frozen=True)
class TabSnapshot:
    """Cả tab vừa đọc (hàng đầu là tiêu đề), để ghi lại mà không phải đọc thêm lần nữa."""

    header: list[str]
    rows: list[list[str]]


class SheetTable:
    def __init__(
        self, gateway: SheetsGateway, spreadsheet_id: str, tab: str, columns: list[str]
    ) -> None:
        self._gateway = gateway
        self._spreadsheet_id = spreadsheet_id
        self._tab = tab
        self._columns = columns

    def _check_header(self, header: list[str]) -> list[str]:
        """Kiểm tra hàng tiêu đề có đủ các cột cần dùng."""
        missing = [column for column in self._columns if column not in header]
        if missing:
            raise MissingColumnsError(f"Tab '{self._tab}' thiếu cột: {', '.join(missing)}")
        return header

    def _header_store(self) -> dict[tuple[str, str], tuple[float, list[str]]]:
        return _HEADERS.setdefault(self._gateway, {})

    def _remember_header(self, header: list[str]) -> None:
        self._header_store()[(self._spreadsheet_id, self._tab)] = (_now(), header)

    def _forget_header(self) -> None:
        self._header_store().pop((self._spreadsheet_id, self._tab), None)

    def _read_header(self) -> list[str]:
        """Tiêu đề của tab: dùng bản nhớ nếu còn mới, không thì đọc một lượt nhỏ."""
        cached = self._header_store().get((self._spreadsheet_id, self._tab))
        if cached is not None and _now() - cached[0] < HEADER_TTL_SECONDS:
            return list(cached[1])
        rows = self._gateway.get_values(self._spreadsheet_id, f"{self._tab}!1:1")
        header = self._check_header(rows[0] if rows else [])  # thiếu cột thì báo lỗi, không nhớ
        self._remember_header(header)
        return list(header)

    def check_columns(self) -> None:
        """Báo MissingColumnsError nếu tab thiếu cột cần dùng."""
        self._read_header()

    def ensure_columns(self) -> list[str]:
        """Thêm các cột còn thiếu vào CUỐI hàng tiêu đề; trả tên các cột vừa thêm.

        Cột lạ do người dùng tự thêm được giữ nguyên. Tốn 1 lượt đọc và tối đa 1 lượt ghi.
        """
        self._forget_header()
        rows = self._gateway.get_values(self._spreadsheet_id, f"{self._tab}!1:1")
        header = rows[0] if rows else []
        added = [column for column in self._columns if column not in header]
        if added:
            self._gateway.update_row(self._spreadsheet_id, self._tab, 1, header + added)
        return added

    def _read_raw_row(self, row_number: int, header: list[str]) -> list[str]:
        rows = self._gateway.get_values(
            self._spreadsheet_id, f"{self._tab}!{row_number}:{row_number}"
        )
        return _fit(rows[0] if rows else [], len(header))

    def _to_record(self, row: list[str], header: list[str]) -> Record:
        cells = dict(zip(header, _fit(row, len(header)), strict=True))
        return {column: cells[column] for column in self._columns}

    def _read_tab(self) -> tuple[list[str], list[list[str]]]:
        """Đọc cả tab một lần: hàng đầu là tiêu đề, phần còn lại là dữ liệu."""
        rows = self._gateway.get_values(self._spreadsheet_id, self._tab)
        header = self._check_header(rows[0] if rows else [])
        self._remember_header(header)
        return header, rows[1:]

    def snapshot(self) -> TabSnapshot:
        """Đọc cả tab một lượt. Chỉ ghi lại bằng `update_many(snapshot=...)` khi còn giữ khoá."""
        rows = self._gateway.get_values(self._spreadsheet_id, self._tab)
        header = self._check_header(rows[0] if rows else [])
        self._remember_header(header)
        return TabSnapshot(header, rows)

    def numbered(self, snapshot: TabSnapshot) -> list[tuple[int, Record]]:
        """Như read_rows_numbered nhưng từ một snapshot đã đọc."""
        return [
            (row_number, self._to_record(row, snapshot.header))
            for row_number, row in enumerate(snapshot.rows[1:], start=2)
            if any(cell != "" for cell in row)
        ]

    def read_all(self) -> list[Record]:
        header, data_rows = self._read_tab()
        return [
            self._to_record(row, header) for row in data_rows if any(cell != "" for cell in row)
        ]

    def read_rows_numbered(self) -> list[tuple[int, Record]]:
        """Như read_all, nhưng kèm số dòng thật trên Sheet (dòng 1 là tiêu đề)."""
        header, data_rows = self._read_tab()
        return [
            (row_number, self._to_record(row, header))
            for row_number, row in enumerate(data_rows, start=2)
            if any(cell != "" for cell in row)
        ]

    def find_row_number(self, column: str, value: str) -> int | None:
        """Tìm số dòng (bắt đầu từ 1, như trên Sheet) có `column` bằng `value`.

        Chỉ đọc đúng một cột để tiết kiệm lượt gọi Google.
        """
        return self._find_row_number(column, value, self._read_header())

    def _find_row_number(self, column: str, value: str, header: list[str]) -> int | None:
        letter = column_letter(header.index(column))
        cells = self._gateway.get_values(self._spreadsheet_id, f"{self._tab}!{letter}:{letter}")
        for row_number, cell in enumerate(cells, start=1):
            is_header = row_number == 1
            if not is_header and cell and cell[0] == value:
                return row_number
        return None

    def find_in_tab(self, column: str, value: str) -> FoundRecord | None:
        """Như find_record nhưng đọc CẢ TAB một lượt (hợp với tab nhỏ như Meta).

        Tốn đúng 1 lượt đọc (find_record tốn 2), rồi đưa kết quả cho `update_found`.
        """
        header, data_rows = self._read_tab()
        for row_number, row in enumerate(data_rows, start=2):
            cells = _fit(row, len(header))
            if cells[header.index(column)] == value:
                return FoundRecord(row_number, self._to_record(cells, header), header, cells)
        return None

    def find_record(self, column: str, value: str) -> FoundRecord | None:
        """Như find_row_number rồi read_row, nhưng chỉ đọc tiêu đề MỘT lần.

        Kết quả đưa thẳng cho `update_found` để ghi lại mà khỏi đọc thêm.
        """
        header = self._read_header()
        row_number = self._find_row_number(column, value, header)
        if row_number is None:
            return None
        cells = self._read_raw_row(row_number, header)
        return FoundRecord(row_number, self._to_record(cells, header), header, cells)

    def read_row(self, row_number: int) -> Record:
        header = self._read_header()
        return self._to_record(self._read_raw_row(row_number, header), header)

    def append(self, record: Record) -> None:
        header = self._read_header()
        row = [record.get(column, "") for column in header]
        self._gateway.append_rows(self._spreadsheet_id, self._tab, [row])

    def append_many(self, records: list[Record]) -> None:
        """Thêm nhiều dòng bằng đúng một lời gọi Google (danh sách rỗng thì không gọi)."""
        if not records:
            return
        header = self._read_header()
        rows = [[record.get(column, "") for column in header] for record in records]
        self._gateway.append_rows(self._spreadsheet_id, self._tab, rows)

    def update(self, row_number: int, record: Record) -> None:
        """Ghi đè các cột mình quản lý; các cột lạ trong Sheet được giữ nguyên."""
        header = self._read_header()
        current = self._read_raw_row(row_number, header)
        self._write_row(row_number, header, current, record)

    def update_found(self, found: FoundRecord, record: Record) -> None:
        """Như update nhưng dùng lại dòng vừa tìm (find_record): chỉ tốn đúng một lượt ghi.

        Chỉ dùng khi đang giữ khoá, để chắc dòng không bị ai đổi từ lúc tìm tới lúc ghi.
        """
        self._write_row(found.row_number, found.header, found.cells, record)

    def update_many(
        self, items: list[tuple[int, Record]], *, snapshot: TabSnapshot | None = None
    ) -> None:
        """Ghi nhiều dòng: một lượt đọc cả tab và một lượt ghi (danh sách rỗng thì không làm gì).

        Số dòng phải lấy từ `read_rows_numbered` ngay trước đó, trong cùng một khoá của tab.
        Đã có `snapshot` (đọc trong cùng khoá) thì dùng luôn, khỏi đọc lại: chỉ tốn một lượt ghi.
        """
        if not items:
            return
        if snapshot is None:
            snapshot = self.snapshot()
        rows, header = snapshot.rows, snapshot.header
        new_rows: dict[int, list[str]] = {}
        for row_number, record in items:
            current = _fit(rows[row_number - 1] if row_number <= len(rows) else [], len(header))
            new_rows[row_number] = self._merge_row(header, current, record)
        self._gateway.update_rows(self._spreadsheet_id, self._tab, new_rows)

    def _merge_row(self, header: list[str], current: list[str], record: Record) -> list[str]:
        return [
            record.get(column, old_value) if column in self._columns else old_value
            for column, old_value in zip(header, current, strict=True)
        ]

    def _write_row(
        self, row_number: int, header: list[str], current: list[str], record: Record
    ) -> None:
        new_row = self._merge_row(header, current, record)
        self._gateway.update_row(self._spreadsheet_id, self._tab, row_number, new_row)

    def delete_rows(self, row_numbers: list[int]) -> None:
        """Xoá nhiều dòng bằng một lượt gọi Google. Chỉ gọi khi đang giữ khoá của tab."""
        if any(row_number < 2 for row_number in row_numbers):
            raise ValueError("Không được xoá hàng tiêu đề")
        self._gateway.delete_rows(self._spreadsheet_id, self._tab, row_numbers)

    def delete_row(self, row_number: int) -> None:
        """Xoá hẳn một dòng; các dòng bên dưới dịch lên. Chỉ gọi khi đang giữ khoá của tab."""
        if row_number < 2:
            raise ValueError("Không được xoá hàng tiêu đề")
        self._gateway.delete_row(self._spreadsheet_id, self._tab, row_number)
