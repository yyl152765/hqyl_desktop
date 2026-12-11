from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from backend.services.shopee_id_income_report import (
    _raw_income_state, month_date_bounds, validate_income_xlsx,
)
from backend.services.shopee_id_invoice_gateway import ShopeeIdInvoiceGateway, validate_pdf, _vn_invoice_period_matches
from backend.services.shopee_id_login import is_shopee_login_url
from backend.services.shopee_invoice_site import get_site, use_site
from tests.shopee_id_fixtures import income_file


@pytest.mark.parametrize("url", [
    "http://seller.shopee.co.id/portal/finance/income",
    "https://seller.shopee.co.id:444/portal/finance/income",
    "https://seller.shopee.co.id.evil.example/portal/finance/income",
    "https://banhang.shopee.vn/portal/finance/income",
    "https://user:secret@seller.shopee.co.id/portal/finance/income",
])
def test_income_state_rejects_untrusted_or_cross_country_url(url):
    browser = Mock()
    browser.evaluate.return_value = {"url": url, "history_grid": {}}
    with pytest.raises(ValueError, match="卖家中心"):
        _raw_income_state(browser, "synthetic")


def test_id_explicit_country_preserves_original_validation():
    with tempfile.TemporaryDirectory() as temp:
        path = income_file(Path(temp))["path"]
        result = validate_income_xlsx(path, "2026-10", country="ID")
        assert result["country"] == "ID"
        assert result["currency"] == "Rp"
        assert result["period_start"] == "2026-10-01"
        assert result["period_end"] == "2026-10-31"
    assert month_date_bounds("2024-02", country="ID")["end_iso"] == "2024-02-29"


def test_site_scope_restores_after_failed_export_and_rejects_unknown_country():
    with pytest.raises(RuntimeError):
        with use_site("ID"):
            assert get_site().country == "ID"
            raise RuntimeError("synthetic download failure")
    assert get_site().country == "ID"
    with pytest.raises(ValueError, match="ID / VN"):
        with use_site("PH"):
            raise AssertionError("must fail before entering")


def test_mixed_sites_are_scoped_and_cannot_reuse_cross_country_context():
    assert get_site().country == "ID"
    with use_site("VN"):
        assert get_site().host == "banhang.shopee.vn"
        assert not is_shopee_login_url("https://accounts.shopee.co.id/seller/login")
        assert is_shopee_login_url("https://accounts.shopee.vn/seller/login")
        assert month_date_bounds("2026-10")["income_url"].startswith("https://banhang.shopee.vn/")
        with use_site("ID"):
            assert get_site().host == "seller.shopee.co.id"
        assert get_site().country == "VN"
    assert get_site().country == "ID"


def test_vn_pdf_accepts_only_bounded_inert_padding_and_valid_xref(tmp_path):
    header = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n"
    xref = b"xref\n0 2\n0000000000 65535 f \n0000000009 00000 n \ntrailer\n<< /Root 1 0 R /Size 2 >>\n"
    body = header + xref + b"startxref\n" + str(len(header)).encode() + b"\n%%EOF\n"
    path = tmp_path / "master.pdf"
    path.write_bytes(body + b"\x00" * 7000)
    assert validate_pdf(path, country="VN")["size"] == len(body) + 7000
    with pytest.raises(ValueError, match="EOF"):
        validate_pdf(path)
    path.write_bytes(body + b"\x00" * 7000 + b"<html>error</html>")
    with pytest.raises(ValueError, match="未知内容"):
        validate_pdf(path, country="VN")
    path.write_bytes(body + b"\x00" * (128 * 1024))
    with pytest.raises(ValueError, match="EOF"):
        validate_pdf(path, country="VN")
    path.write_bytes(body.replace(str(len(header)).encode() + b"\n%%EOF", b"2\n%%EOF"))
    with pytest.raises(ValueError, match="交叉引用"):
        validate_pdf(path, country="VN")


def test_vn_invoice_period_is_whole_target_month():
    assert _vn_invoice_period_matches("1 Oct - 31 Oct 2026", "2026-10")
    assert _vn_invoice_period_matches("1 Feb - 29 Feb 2024", "2024-02")
    assert not _vn_invoice_period_matches("2 Oct - 31 Oct 2026", "2026-10")
    assert not _vn_invoice_period_matches("1 Oct - 30 Oct 2026", "2026-10")
    assert not _vn_invoice_period_matches("1 Sept - 31 Oct 2026", "2026-10")
