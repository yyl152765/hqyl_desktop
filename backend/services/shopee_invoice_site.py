"""Strict, task-local site contracts for Shopee monthly finance downloads.

The context is scoped to one store session, never a process-wide host switch.
Unverified site capabilities fail closed instead of reusing another country's
currency, workbook or document-completeness rules.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class InvoiceSite:
    country: str
    name: str
    host: str
    login_host: str
    currency: str
    released_labels: frozenset[str]
    workbook_languages: frozenset[str]
    history_headers: tuple[tuple[str, ...], ...]
    summary_from_row: int = 7
    summary_to_row: int = 8
    summary_currency_row: int = 10
    fee_sheet: str = "Seller Fee"
    max_workbook_uncompressed: int = 256 * 1024 * 1024

    @property
    def income_url(self) -> str:
        return f"https://{self.host}/portal/finance/income"

    @property
    def invoice_url(self) -> str:
        return self.income_url + "/invoice"

    @property
    def reports_url(self) -> str:
        return f"https://{self.host}/portal/settings/shop/reports/income"

    def owns_url(self, url: str) -> bool:
        try:
            parsed = urlsplit(str(url or ""))
            return (parsed.scheme == "https" and parsed.hostname == self.host
                    and not parsed.username and not parsed.password
                    and parsed.port in (None, 443))
        except ValueError:
            return False


ID_SITE = InvoiceSite(
    country="ID", name="印尼", host="seller.shopee.co.id",
    login_host="accounts.shopee.co.id", currency="Rp",
    released_labels=frozenset({"released", "sudah dilepas"}),
    workbook_languages=frozenset({"income report", "laporan penghasilan"}),
    history_headers=(
        ("report type", "request time", "request account", "report name", "action"),
        ("jenis laporan", "waktu laporan dibuat", "akun", "nama laporan", "aksi"),
    ),
)

# Contract verified from the English VN seller centre and its October 2026
# original income archive / Master PDF. Unknown translated workbook structures
# still fail validation rather than inheriting Indonesian field positions.
VN_SITE = InvoiceSite(
    country="VN", name="越南", host="banhang.shopee.vn",
    login_host="accounts.shopee.vn", currency="₫",
    released_labels=frozenset({"released", "đã phát hành"}),
    workbook_languages=frozenset({"income report"}),
    history_headers=(("report type", "request time", "request account", "report name", "action"),),
    summary_from_row=10, summary_to_row=11, summary_currency_row=13,
    fee_sheet="Service Fee Details",
    max_workbook_uncompressed=512 * 1024 * 1024,
)

_ACTIVE_SITE: ContextVar[InvoiceSite] = ContextVar("shopee_monthly_invoice_site", default=ID_SITE)


def get_site(country: str | None = None) -> InvoiceSite:
    if country is None:
        return _ACTIVE_SITE.get()
    code = str(country).strip().upper()
    if code == "ID":
        return ID_SITE
    if code == "VN":
        return VN_SITE
    raise ValueError("Shopee 月度账单国家仅支持 ID / VN")


@contextmanager
def use_site(country: str):
    site = get_site(country)
    token = _ACTIVE_SITE.set(site)
    try:
        yield site
    finally:
        _ACTIVE_SITE.reset(token)
