import io
import socket
from datetime import date

import pytest
from openpyxl import load_workbook
from sqlalchemy import literal, select

from floraplan import outbound
from floraplan.services.xlsx import build
from floraplan.sql_patterns import literal_contains


@pytest.mark.parametrize("url", [
    "http://supplier.example/orders", "https://supplier.example.evil/orders",
    "https://supplier.example@evil.example/orders", "https://127.0.0.1/orders",
    "https://supplier.example:8443/orders", "https://supplier.example/orders#fragment",
    "https://supplier.example/\torders", "https://supplier.example\\orders",
])
def test_supplier_origin_rejected(monkeypatch, url):
    monkeypatch.setattr(outbound.get_settings(), "supplier_api_allowed_origins", "https://supplier.example")
    with pytest.raises(outbound.DestinationError):
        outbound.validate_supplier_url(url)


def test_supplier_policy_fail_closed_and_dns(monkeypatch):
    cfg = outbound.get_settings()
    monkeypatch.setattr(cfg, "supplier_api_allowed_origins", "")
    with pytest.raises(outbound.DestinationError):
        outbound.validate_supplier_url("https://supplier.example/orders")
    monkeypatch.setattr(cfg, "supplier_api_allowed_origins", "https://supplier.example")
    def dns(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
    monkeypatch.setattr(outbound.socket, "getaddrinfo", dns)
    with pytest.raises(outbound.DestinationError):
        outbound.validate_supplier_url("https://supplier.example/orders", resolve=True)
    monkeypatch.setattr(outbound.socket, "getaddrinfo", lambda *a, **k: dns()[0:1])
    outbound.validate_supplier_url("https://supplier.example/orders", resolve=True)


def test_xlsx_user_strings_are_text_in_every_section():
    markers = ["=1+1", "+1", "-2", "@SUM(1)", "#N/A"]
    day = date(2026, 1, 1)
    data = build(markers[0], markers, [markers + [2.345, day]],
                 meta=[(m, m) for m in markers], footer=markers)
    sheet = load_workbook(io.BytesIO(data), data_only=False).active
    found = {m: 0 for m in markers}
    for row in sheet.iter_rows():
        for cell in row:
            assert cell.data_type not in ("f", "e")
            if cell.value in markers:
                assert cell.data_type == "s"
                found[cell.value] += 1
    assert min(found.values()) >= 5
    assert any(c.value == 2.35 and c.data_type == "n" for row in sheet.iter_rows() for c in row)
    assert any(c.data_type == "d" for row in sheet.iter_rows() for c in row)


@pytest.mark.parametrize("needle,match,no_match", [
    ("%", "A%B", "AXB"), ("_", "A_B", "AXB"), ("\\", "A\\B", "AXB"),
    ("' OR '1'='1", "x' OR '1'='1y", "other"),
])
def test_sql_literal_search_is_parameterized(session, needle, match, no_match):
    expr = literal_contains(needle)
    assert session.execute(select(literal(match).ilike(expr, escape="\\"))).scalar()
    assert not session.execute(select(literal(no_match).ilike(expr, escape="\\"))).scalar()
