"""Hàng tiêu đề được nhớ ngắn hạn để mỗi lần ghi bớt một lượt gọi Google."""

import pytest

from app.core.sheets import table as table_module
from app.core.sheets.table import MissingColumnsError, SheetTable
from tests.fakes import FakeSheetsGateway

COLUMNS = ["email", "name"]


def make() -> tuple[SheetTable, FakeSheetsGateway]:
    gateway = FakeSheetsGateway({"sys": {"Users": [COLUMNS, ["a@x.com", "An"]]}})
    return SheetTable(gateway, "sys", "Users", COLUMNS), gateway


def header_reads(gateway: FakeSheetsGateway) -> int:
    return gateway.calls.count("Users!1:1")


def test_second_append_does_not_reread_header() -> None:
    table, gateway = make()

    table.append({"email": "b@x.com", "name": "Bình"})
    table.append({"email": "c@x.com", "name": "Chi"})

    assert header_reads(gateway) == 1


def test_header_cache_is_per_tab_and_per_gateway() -> None:
    table, gateway = make()
    other_table, other_gateway = make()

    table.append({"email": "b@x.com", "name": "Bình"})
    other_table.append({"email": "b@x.com", "name": "Bình"})

    assert header_reads(gateway) == 1
    assert header_reads(other_gateway) == 1


def test_header_is_reread_after_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    table, gateway = make()
    now = [1000.0]
    monkeypatch.setattr(table_module, "_now", lambda: now[0])

    table.append({"email": "b@x.com", "name": "Bình"})
    now[0] += table_module.HEADER_TTL_SECONDS + 1
    table.append({"email": "c@x.com", "name": "Chi"})

    assert header_reads(gateway) == 2


def test_reordered_columns_are_noticed_after_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    table, gateway = make()
    now = [1000.0]
    monkeypatch.setattr(table_module, "_now", lambda: now[0])
    table.append({"email": "b@x.com", "name": "Bình"})

    gateway.data["sys"]["Users"][0] = ["name", "email"]  # ai đó đổi thứ tự cột
    now[0] += table_module.HEADER_TTL_SECONDS + 1
    table.append({"email": "c@x.com", "name": "Chi"})

    assert gateway.data["sys"]["Users"][-1] == ["Chi", "c@x.com"]


def test_ensure_columns_forgets_cached_header() -> None:
    table, gateway = make()
    table.append({"email": "b@x.com", "name": "Bình"})
    wider = SheetTable(gateway, "sys", "Users", [*COLUMNS, "role"])

    wider.ensure_columns()
    wider.append({"email": "c@x.com", "name": "Chi", "role": "QA"})

    assert gateway.data["sys"]["Users"][-1] == ["c@x.com", "Chi", "QA"]


def test_missing_column_error_is_not_cached() -> None:
    gateway = FakeSheetsGateway({"sys": {"Users": [["email"]]}})
    table = SheetTable(gateway, "sys", "Users", COLUMNS)
    with pytest.raises(MissingColumnsError):
        table.append({"email": "b@x.com", "name": "Bình"})

    gateway.data["sys"]["Users"][0] = COLUMNS
    table.append({"email": "b@x.com", "name": "Bình"})

    assert gateway.data["sys"]["Users"][-1] == ["b@x.com", "Bình"]
