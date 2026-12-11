"""Build the finance delivery tree from a validated Shopee monthly invoice batch.

This module is pure post-processing for an already validated batch record. It
reads the validated file records, re-checks every original file (SHA-256, size,
safe root) and copies the exact original bytes into::

    <batch>/财务交付/<YYYY-MM>/<越南|印尼>/
        月度账单/国家XXX.xlsx
        费用账单/国家XXX-（实际费用名称）.pdf
        税务发票/国家XXX-（费用名称）-Tax Invoice.pdf

It also writes ``<batch>/财务交付/下载清单.csv`` (UTF-8 BOM).

The function never opens a browser, never writes the manifest and never edits
the source XLSX/PDF bytes. The caller owns the batch lock and is responsible for
persisting the returned value. See :func:`build_finance_delivery` for the
previous-delivery mapping used to detect conflicts and repair damaged copies.
"""
from __future__ import annotations

import calendar
import csv
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import unicodedata
from datetime import date
from typing import Any, Iterable, Mapping
from uuid import uuid4

from backend.services.shopee_monthly_paths import io_path


INCOME_TYPE = "income_report"
MASTER_TYPE = "master_invoice"
TAX_TYPE = "tax_invoice"
SUPPORTED_TYPES = (INCOME_TYPE, MASTER_TYPE, TAX_TYPE)

ACCEPTED_SCHEMAS = {
    "shopee_monthly_invoice_v6",
    "shopee_id_monthly_invoice_v5",
    "shopee_id_monthly_invoice_v4",
    "shopee_id_monthly_invoice_v3",
    "shopee_id_monthly_invoice_v2",
}
LEGACY_TAX_ONLY_SCHEMA = "shopee_id_monthly_invoice_v1"

COUNTRY_CODES = ("ID", "VN")
COUNTRY_FOLDER = {"ID": "印尼", "VN": "越南"}
COUNTRY_LABEL = {"ID": "印尼", "VN": "越南"}

CATEGORY_DIR = {
    INCOME_TYPE: "月度账单",
    MASTER_TYPE: "费用账单",
    TAX_TYPE: "税务发票",
}

DELIVERY_DIR_NAME = "财务交付"
CSV_NAME = "下载清单.csv"
CSV_HEADERS = ("国家简称", "月", "文件类别", "费用名称", "相对路径", "状态", "原因")

STATUS_SUCCESS = "成功"
STATUS_EMPTY = "空"
STATUS_FAILED = "失败"
STATUS_PENDING = "待补"

DELIVERY_COMPLETE = "complete"
DELIVERY_PARTIAL = "partial"
DELIVERY_FAILED = "failed"

_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_INCOME_FILENAME_RE = re.compile(
    r"^Income\.(?P<type>[^.]+)\.(?P<country>[^.]+)\."
    r"(?P<start>\d{8})_(?P<end>\d{8})\.xlsx$",
    re.IGNORECASE,
)
_ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$", re.IGNORECASE)

# Shop-number extraction. A country marker plus a complete digit token is
# required, so 046 never matches 0460 and brand-only names are rejected.
_ID_PRIMARY_RE = re.compile(
    r"(?:印尼|印度尼西亚)(?:本土|跨境|仓发|企业|自营|官方|商城|mall|店|号|[\s\-_])*"
    r"(?<!\d)(?P<number>\d+)(?!\d)",
    re.IGNORECASE,
)
_ID_FALLBACK_RE = re.compile(
    r"(?:^|[\s\-_])(?:sp|shopee|虾皮)?[\s\-_]*id"
    r"(?:本土|跨境|仓发|企业|mall|店|号|[\s\-_])*(?<!\d)(?P<number>\d+)(?!\d)",
    re.IGNORECASE,
)
_VN_PRIMARY_RE = re.compile(
    r"(?:越南)(?:本土|跨境|仓发|企业|自营|官方|商城|mall|店|号|[\s\-_])*"
    r"(?<!\d)(?P<number>\d+)(?!\d)",
    re.IGNORECASE,
)
_VN_FALLBACK_RE = re.compile(
    r"(?:^|[\s\-_])(?:sp|shopee|虾皮)?[\s\-_]*vn"
    r"(?:本土|跨境|仓发|企业|mall|店|号|[\s\-_])*(?<!\d)(?P<number>\d+)(?!\d)",
    re.IGNORECASE,
)
_VN_WORD_RE = re.compile(
    r"(?:vietnam)(?:本土|跨境|仓发|企业|自营|官方|商城|mall|店|号|[\s\-_])*"
    r"(?<!\d)(?P<number>\d+)(?!\d)",
    re.IGNORECASE,
)
_COUNTRY_NUMBER_PATTERNS = {
    "ID": (_ID_PRIMARY_RE, _ID_FALLBACK_RE),
    "VN": (_VN_PRIMARY_RE, _VN_FALLBACK_RE, _VN_WORD_RE),
}

_MONTH_NAME_TO_NUMBER = {
    "january": 1, "jan": 1, "januari": 1,
    "february": 2, "feb": 2, "februari": 2,
    "march": 3, "mar": 3, "maret": 3,
    "april": 4, "apr": 4,
    "may": 5, "mei": 5,
    "june": 6, "jun": 6, "juni": 6,
    "july": 7, "jul": 7, "juli": 7,
    "august": 8, "aug": 8, "agustus": 8, "agu": 8, "agt": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "oktober": 10, "okt": 10,
    "november": 11, "nov": 11, "nopember": 11, "nop": 11,
    "december": 12, "dec": 12, "desember": 12, "des": 12,
}
_MONTH_WORDS = "|".join(sorted((re.escape(w) for w in _MONTH_NAME_TO_NUMBER), key=len, reverse=True))
_MONTH_YEAR_RE = re.compile(
    rf"(?<![A-Za-z])(?P<month>{_MONTH_WORDS})\.?"
    rf"(?:[\s,./-]+\d{{1,2}})?[\s,./-]+(?P<year>20\d{{2}})(?!\d)",
    re.IGNORECASE,
)
_ISO_YM_RE = re.compile(r"(?<!\d)(?P<year>20\d{2})[-/](?P<month>0[1-9]|1[0-2])(?!\d)")


class _StoreIssue(Exception):
    """A store-month cannot be delivered; other stores must continue."""


class _FileIssue(Exception):
    """A single original file cannot be delivered."""

    def __init__(self, message: str, *, invoice_type: str = "", row_index: int = 0) -> None:
        super().__init__(message)
        self.invoice_type = invoice_type
        self.row_index = row_index


def _normalize(value: Any) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).split()).strip()


def _sanitize_component(value: Any, *, default: str = "item", limit: int = 120, preserve_dots: bool = False) -> str:
    """NFKC + Windows-safe file component without changing the source bytes."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = text.replace("\r", " ").replace("\n", " ")
    text = _ILLEGAL_CHARS.sub("_", text)
    edge = " " if preserve_dots else " ."
    text = re.sub(r"\s+", " ", text).strip(edge)
    if len(text) > limit:
        text = text[:limit].rstrip(edge)
    if not text:
        text = default
    if _RESERVED_NAMES.fullmatch(text):
        text = f"_{text}"
    return text


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with io_path(path).open("rb") as stream:
        while chunk := stream.read(1 << 20):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def _replace_with_retry(source: Path, target: Path) -> None:
    for delay in (0.05, 0.1, 0.2, 0.4, 0.8, None):
        try:
            os.replace(io_path(source), io_path(target))
            return
        except PermissionError:
            if delay is None:
                raise
            import time

            time.sleep(delay)


def _extract_shop_number(text: str, country: str) -> int | None:
    for pattern in _COUNTRY_NUMBER_PATTERNS[country]:
        numbers = {int(match.group("number")) for match in pattern.finditer(text)}
        if len(numbers) > 1:
            raise _StoreIssue(f"店铺名称包含多个{COUNTRY_LABEL[country]}店号（{'、'.join(str(n) for n in sorted(numbers))}），无法唯一确认简称")
        if numbers:
            return next(iter(numbers))
    return None


def _resolve_finance_name(store: Mapping[str, Any], country: str) -> str:
    label = COUNTRY_LABEL[country]
    provided = _normalize(store.get("finance_store_name"))
    if provided:
        number = _extract_shop_number(provided, country)
        if number is None and provided.isdigit():
            number = int(provided)
        if number is None:
            other = "VN" if country == "ID" else "ID"
            if _extract_shop_number(provided, other) is not None:
                raise _StoreIssue(f"已验证简称 {provided} 与国家 {country} 不一致")
            raise _StoreIssue(f"已验证简称无效，无法确认店号：{provided}")
        for key in ("store_name", "requested_name"):
            actual = _extract_shop_number(_normalize(store.get(key)), country)
            if actual is not None and actual != number:
                raise _StoreIssue("已验证简称与店铺真实主店号不一致，已拒绝交付")
        return f"{label}{number:03d}"

    number = None
    for key in ("requested_name", "store_name"):
        text = _normalize(store.get(key))
        if not text:
            continue
        candidate = _extract_shop_number(text, country)
        if candidate is None:
            continue
        if number is not None and candidate != number:
            raise _StoreIssue("店铺名称与申请名称中的店号不一致，无法唯一确认简称")
        number = candidate
    if number is None:
        raise _StoreIssue(f"无法从店铺名称唯一提取{label}国家+店号，请提供已验证简称")
    return f"{label}{number:03d}"


def _store_country(store: Mapping[str, Any]) -> str:
    raw = ""
    for key in ("country", "country_code"):
        value = _normalize(store.get(key))
        if value:
            raw = value
            break
    if not raw:
        site = _normalize(store.get("site"))
        if site.upper() in {"ID", "VN", "INDONESIA", "VIETNAM", "印尼", "越南", "印度尼西亚"}:
            raw = site
    if not raw:
        # Historical Shopee ID batches have no country field.
        return "ID"
    upper = raw.upper()
    if upper in {"ID", "INDONESIA", "印尼", "印度尼西亚"}:
        return "ID"
    if upper in {"VN", "VIETNAM", "越南"}:
        return "VN"
    raise _StoreIssue(f"不支持的国家/站点：{raw}，仅支持 ID 或 VN")


def _months_in_text(text: str) -> set[str]:
    found: set[str] = set()
    for match in _MONTH_YEAR_RE.finditer(text or ""):
        month = _MONTH_NAME_TO_NUMBER.get(match.group("month").casefold())
        if month:
            found.add(f"{int(match.group('year')):04d}-{month:02d}")
    for match in _ISO_YM_RE.finditer(text or ""):
        found.add(f"{int(match.group('year')):04d}-{int(match.group('month')):02d}")
    return found


def _full_month_from_dates(start: Any, end: Any) -> str | None:
    try:
        start_date = date.fromisoformat(str(start))
        end_date = date.fromisoformat(str(end))
    except (TypeError, ValueError):
        return None
    if start_date.day != 1:
        return None
    last_day = calendar.monthrange(start_date.year, start_date.month)[1]
    if (end_date.year, end_date.month) != (start_date.year, start_date.month) or end_date.day != last_day:
        return None
    return f"{start_date.year:04d}-{start_date.month:02d}"


def _income_month(entry: Mapping[str, Any]) -> str | None:
    period = _full_month_from_dates(entry.get("period_start"), entry.get("period_end"))
    if period:
        return period
    match = _INCOME_FILENAME_RE.fullmatch(str(entry.get("filename") or "").strip())
    if not match:
        return None
    period = _full_month_from_dates(
        _compact_date(match.group("start")), _compact_date(match.group("end"))
    )
    return period


def _compact_date(value: str) -> str:
    return f"{value[0:4]}-{value[4:6]}-{value[6:8]}"


def _invoice_no(entry: Mapping[str, Any]) -> str:
    for key in (
        "invoice_no", "invoice_number", "tax_invoice_no", "tax_invoice_number",
        "document_no", "document_number", "number",
    ):
        value = _normalize(entry.get(key))
        if value:
            return value
    return ""


def _invoice_identity(entry: Mapping[str, Any]) -> str:
    # A row number is a page position, not an invoice identity. It may change
    # on a retry. Without a document number, equal metadata remains ambiguous
    # and is rejected by _assign_suffixes instead of guessing from row order.
    number = _invoice_no(entry)
    parts = [str(entry.get("invoice_type") or "")]
    if number:
        parts.extend(("number", number))
    else:
        parts.extend(("metadata", _normalize(entry.get("fee_name") or entry.get("description")),
                      _normalize(entry.get("amount")), _normalize(entry.get("date")),
                      _normalize(entry.get("invoice_label"))))
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def _row_index(entry: Mapping[str, Any]) -> int:
    value = entry.get("row_index")
    if type(value) is int:
        return max(value, 0)
    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return 0


def _validate_manifest_path(manifest_path: Any) -> Path:
    if not str(manifest_path or "").strip():
        raise ValueError("缺少批次清单路径")
    path = Path(str(manifest_path)).expanduser()
    if not io_path(path).is_file():
        raise ValueError(f"批次清单不存在：{path}")
    if path.name != "manifest.json":
        raise ValueError("请选择该批次的 manifest.json")
    return path.resolve()


def _validate_record(record: Any) -> Mapping[str, Any]:
    if not isinstance(record, Mapping):
        raise ValueError("批次记录必须是对象")
    schema = _normalize(record.get("schema"))
    if schema == LEGACY_TAX_ONLY_SCHEMA:
        raise ValueError("旧版仅税票批次缺少收入报表，无法生成完整财务交付")
    if schema and schema not in ACCEPTED_SCHEMAS:
        raise ValueError(f"不支持的批次清单版本：{schema}，无法生成财务交付")
    stores = record.get("stores")
    if not isinstance(stores, list) or not stores:
        raise ValueError("批次没有可交付的店铺记录")
    return record


def _prior_entries(record: Mapping[str, Any]) -> Iterable[Mapping[str, Any]]:
    # Successful ownership survives a failed rebuild independently from the
    # current delivery_files list. A failure/conflict is never ownership proof.
    sources: list[Any] = [record.get("delivery_ownership_files")]
    if "delivery_ownership_files" not in record:
        delivery = record.get("finance_delivery")
        if isinstance(delivery, Mapping):
            sources.append(delivery.get("delivery_files"))
            stores = delivery.get("stores")
            if isinstance(stores, list):
                for store in stores:
                    if isinstance(store, Mapping):
                        sources.append(store.get("delivery_files"))
        sources.append(record.get("finance_delivery_files"))
    sources.append(record.get("delivery_files"))
    for store in record.get("stores", []):
        if isinstance(store, Mapping):
            sources.append(store.get("delivery_files"))
    for source in sources:
        if not isinstance(source, list):
            continue
        for entry in source:
            if (not isinstance(entry, Mapping) or not entry.get("relative_path")
                    or entry.get("conflict")
                    or entry.get("status") not in {"delivered", "generated", "reused", "repaired"}):
                continue
            yield entry


def _resolve_reports(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    reports: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    fallback_month = _normalize(record.get("month"))
    for store in record["stores"]:
        if not isinstance(store, Mapping):
            raise ValueError("批次店铺记录无效")
        store_id = _normalize(store.get("store_id"))
        if not store_id:
            raise ValueError("批次店铺记录缺少稳定 ID")
        month = _normalize(store.get("month") or fallback_month)
        if not _MONTH_RE.fullmatch(month):
            raise ValueError(f"店铺 {store_id} 的账单月份格式无效")
        key = (store_id, month)
        if key in seen:
            raise ValueError("批次包含重复的店铺月份记录")
        seen.add(key)
        report = {
            "store": store,
            "store_id": store_id,
            "month": month,
            "country": "ID",
            "finance_store_name": "",
            "requested_name": _normalize(store.get("requested_name") or store.get("store_name")) or "-",
            "error": "",
        }
        try:
            report["country"] = _store_country(store)
            report["finance_store_name"] = _resolve_finance_name(store, report["country"])
        except _StoreIssue as exc:
            report["error"] = str(exc)
        reports.append(report)

    groups: dict[tuple[str, str], set[str]] = {}
    for report in reports:
        if not report["error"]:
            groups.setdefault(
                (report["country"], report["finance_store_name"]), set()
            ).add(report["store_id"])
    for report in reports:
        if report["error"]:
            continue
        ids = groups[(report["country"], report["finance_store_name"])]
        if len(ids) > 1:
            joined = "、".join(sorted(ids))
            report["error"] = (
                f"店铺简称冲突：{report['finance_store_name']} 对应多个店铺 ID（{joined}），已拒绝交付"
            )
    return reports


def _filename(name: str, invoice_type: str, fee: str = "", suffix: str = "") -> str:
    safe_name = _sanitize_component(name)
    if invoice_type == INCOME_TYPE:
        return f"{safe_name}.xlsx"
    parts = [safe_name, f"（{_sanitize_component(fee, preserve_dots=True)}）"]
    if suffix:
        parts.append(_sanitize_component(suffix))
    if invoice_type == TAX_TYPE:
        parts.append("Tax Invoice")
    return "-".join(parts) + ".pdf"


def _prepare_plan(
    entry: Mapping[str, Any],
    *,
    store_id: str,
    month: str,
    country: str,
    name: str,
    batch_root: Path,
    invoices_root: Path,
    rows_by_index: Mapping[int, Mapping[str, Any]],
) -> dict[str, Any]:
    invoice_type = _normalize(entry.get("invoice_type"))
    if invoice_type not in SUPPORTED_TYPES:
        raise _FileIssue(f"未知文件类型：{invoice_type or '空'}", invoice_type=invoice_type, row_index=_row_index(entry))
    row_index = _row_index(entry)

    raw_path = str(entry.get("path") or "").strip()
    if not raw_path:
        raise _FileIssue("原件记录缺少路径", invoice_type=invoice_type, row_index=row_index)
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = batch_root / candidate
    source = candidate.resolve()
    if not _is_within(source, invoices_root):
        raise _FileIssue("原件路径超出批次 invoices 目录", invoice_type=invoice_type, row_index=row_index)
    if not io_path(source).is_file():
        raise _FileIssue("原件不存在或不可读取", invoice_type=invoice_type, row_index=row_index)

    expected_sha = _normalize(entry.get("sha256")).lower()
    expected_size = entry.get("size")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise _FileIssue("原件记录缺少有效 SHA-256", invoice_type=invoice_type, row_index=row_index)
    actual_sha, actual_size = _sha256_file(source)
    if actual_sha != expected_sha:
        raise _FileIssue("原件 SHA-256 校验不一致，已拒绝交付", invoice_type=invoice_type, row_index=row_index)
    if type(expected_size) is not int or expected_size != actual_size:
        raise _FileIssue("原件大小校验不一致，已拒绝交付", invoice_type=invoice_type, row_index=row_index)

    if invoice_type == INCOME_TYPE:
        period = _income_month(entry)
        if period is None:
            raise _FileIssue("无法确认收入报表账期", invoice_type=invoice_type, row_index=row_index)
        if period != month:
            raise _FileIssue(
                f"收入报表账期 {period} 与期望月份 {month} 不一致",
                invoice_type=invoice_type,
                row_index=row_index,
            )
        fee = ""
    else:
        row = rows_by_index.get(row_index) or {}
        fee = _normalize(entry.get("fee_name") or entry.get("description"))
        if not fee:
            fee = _normalize(row.get("description"))
        if not fee:
            raise _FileIssue("缺少费用名称，无法生成文件名", invoice_type=invoice_type, row_index=row_index)
        metadata_months = _months_in_text(
            " ".join(
                part for part in (
                    _normalize(entry.get("description")),
                    _normalize(entry.get("date")),
                    _normalize(row.get("description")),
                    _normalize(row.get("date")),
                ) if part
            )
        )
        if metadata_months and metadata_months != {month}:
            found = "、".join(sorted(metadata_months))
            raise _FileIssue(
                f"文件账期 {found} 与期望月份 {month} 不一致",
                invoice_type=invoice_type,
                row_index=row_index,
            )

    base_filename = _filename(name, invoice_type, fee)
    identity_entry = dict(entry)
    if invoice_type != INCOME_TYPE:
        row = rows_by_index.get(row_index) or {}
        identity_entry["fee_name"] = fee
        for field in ("amount", "date", "invoice_no", "invoice_number"):
            identity_entry[field] = entry.get(field) or row.get(field) or ""
    plan = {
        "invoice_type": invoice_type,
        "row_index": row_index,
        "identity": _invoice_identity(identity_entry),
        "invoice_no": _invoice_no(identity_entry),
        "category": CATEGORY_DIR[invoice_type],
        "fee_name": fee,
        "source_path": source,
        "source_relative_path": source.relative_to(batch_root).as_posix(),
        "sha256": actual_sha,
        "size": actual_size,
        "base_filename": base_filename,
        "filename": base_filename,
        "suffix": "",
        "store_id": store_id,
        "month": month,
        "country": country,
        "finance_store_name": name,
    }
    if "income_components" in entry or "source_archive" in entry:
        if invoice_type != INCOME_TYPE or country != "VN" or entry.get("income_delivery_mode") != "merged_workbook":
            raise _FileIssue("双本收入需要已支持的 merged_workbook 交付模式", invoice_type=invoice_type, row_index=row_index)
        from backend.services.shopee_id_income_report import validate_income_bundle
        from backend.services.shopee_monthly_income_workbook import TRANSFORM_VERSION
        try:
            validated = validate_income_bundle(entry, month, country, batch_root)
        except (OSError, ValueError) as exc:
            raise _FileIssue(str(exc), invoice_type=invoice_type, row_index=row_index) from None
        components = []
        for item in validated["income_components"]:
            component = dict(item)
            component["path"] = str(Path(component["path"]).resolve())
            component["source_relative_path"] = Path(component["path"]).relative_to(batch_root).as_posix()
            components.append(component)
        archive = dict(validated["source_archive"])
        archive["path"] = str(Path(archive["path"]).resolve())
        archive["source_relative_path"] = Path(archive["path"]).relative_to(batch_root).as_posix()
        proof = {"transform_version": TRANSFORM_VERSION,
                 "components": [{k: c.get(k) for k in ("component", "filename", "size", "sha256", "month", "period_start", "period_end", "currency")}
                                for c in sorted(components, key=lambda c: c["component"])],
                 "archive": {k: archive.get(k) for k in ("filename", "size", "sha256", "members")}}
        plan.update(generated=True, transform="merged_workbook", transform_version=TRANSFORM_VERSION,
                    source_components=components, source_archive=archive,
                    source_fingerprint=hashlib.sha256(json.dumps(proof, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest())
    return plan


def _assign_suffixes(plans: list[dict[str, Any]]) -> None:
    by_identity: dict[str, list[dict[str, Any]]] = {}
    for plan in plans:
        by_identity.setdefault(plan["identity"], []).append(plan)
    for group in by_identity.values():
        if len(group) > 1:
            for plan in group:
                plan["error"] = "同类发票身份重复或无票号且元数据相同，无法唯一确认，已拒绝猜选"
    groups: dict[str, list[dict[str, Any]]] = {}
    for plan in plans:
        if plan["invoice_type"] == INCOME_TYPE:
            continue
        groups.setdefault(plan["base_filename"].casefold(), []).append(plan)
    for group in groups.values():
        if len(group) <= 1:
            continue
        identities = [p["identity"] for p in group]
        ambiguous = {i for i in identities if identities.count(i) > 1}
        for plan in group:
            if plan["identity"] in ambiguous:
                plan["error"] = "同类发票身份重复或无票号且元数据相同，无法唯一确认，已拒绝猜选"
        used: set[str] = set()
        ordered = sorted(group, key=lambda item: item["identity"])
        for plan in ordered:
            seed = _sanitize_component(plan["invoice_no"], default="", limit=24) if plan["invoice_no"] else ""
            if not seed:
                seed = plan["identity"][:8]
            candidate = seed
            width = 8
            while candidate.casefold() in used and width < len(plan["identity"]):
                width = min(width + 4, len(plan["identity"]))
                candidate = f"{seed}-{plan['identity'][:width]}"
            if candidate.casefold() in used:
                candidate = f"{seed}-{plan['identity']}"
            used.add(candidate.casefold())
            plan["suffix"] = candidate
            plan["filename"] = _filename(
                plan["finance_store_name"], plan["invoice_type"], plan["fee_name"], candidate
            )
    targets: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for plan in plans:
        targets.setdefault((plan["category"], plan["filename"].casefold()), []).append(plan)
    for group in targets.values():
        if len(group) > 1:
            for plan in group:
                plan["error"] = "清洗后的 Windows 文件名仍冲突，已拒绝覆盖或吞掉文件"


def _target_path(
    delivery_root: Path, plan: Mapping[str, Any]
) -> Path:
    relative = PurePosixPath(
        plan["month"],
        COUNTRY_FOLDER[plan["country"]],
        CATEGORY_DIR[plan["invoice_type"]],
        plan["filename"],
    )
    target = delivery_root.joinpath(*relative.parts)
    if not _is_within(target, delivery_root):
        raise _FileIssue("目标路径超出财务交付目录", invoice_type=plan["invoice_type"], row_index=plan["row_index"])
    return target


def _atomic_copy(source: Path, target: Path, delivery_root: Path, sha256: str, size: int) -> None:
    io_path(target.parent).mkdir(parents=True, exist_ok=True)
    if not _is_within(target.parent, delivery_root):
        raise _FileIssue("目标路径超出财务交付目录，已拒绝写入")
    temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        with io_path(source).open("rb") as src, io_path(temporary).open("wb") as dst:
            while chunk := src.read(1 << 20):
                dst.write(chunk)
            dst.flush()
            os.fsync(dst.fileno())
        copied_sha, copied_size = _sha256_file(temporary)
        if copied_sha != sha256 or copied_size != size:
            raise _FileIssue("复制到临时文件后哈希或大小校验失败")
        _replace_with_retry(temporary, target)
        if _sha256_file(target) != (sha256, size):
            raise _FileIssue("交付文件最终回读哈希或大小校验失败")
    finally:
        if io_path(temporary).exists():
            try:
                io_path(temporary).unlink()
            except OSError:
                pass


def _deliver(
    plan: dict[str, Any],
    *,
    delivery_root: Path,
    prior_by_path: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, Any], str, str]:
    """Return (delivery entry, action, conflict reason)."""
    if plan.get("generated"):
        return _deliver_merged(plan, delivery_root=delivery_root, prior_by_path=prior_by_path)
    target = _target_path(delivery_root, plan)
    relative_path = target.relative_to(delivery_root).as_posix()
    exists = io_path(target).exists() or io_path(target).is_symlink()
    prior = prior_by_path.get(relative_path.casefold())
    owned = bool(prior and str(prior.get("store_id") or "") == plan["store_id"]
                 and str(prior.get("month") or "") == plan["month"]
                 and str(prior.get("country") or "") == plan["country"]
                 and str(prior.get("invoice_type") or "") == plan["invoice_type"]
                 and str(prior.get("identity") or "") == plan["identity"])
    unchanged_source = bool(owned and not prior.get("conflict") and prior.get("status") != "conflict"
                            and str(prior.get("source_sha256") or "").lower() == plan["sha256"]
                            and prior.get("source_size") == plan["size"]
                            and str(prior.get("sha256") or "").lower() == plan["sha256"]
                            and prior.get("size") == plan["size"])
    if prior and not unchanged_source:
        reason = "同一交付路径的归属或原件证据已变化，存在不同内容或不确定身份，旧副本已保留"
        if not exists:
            raise _FileIssue(reason, invoice_type=plan["invoice_type"], row_index=plan["row_index"])
        if not io_path(target).is_file():
            raise _FileIssue("目标路径已存在且不是普通文件", invoice_type=plan["invoice_type"], row_index=plan["row_index"])
        actual_sha, actual_size = _sha256_file(target)
        return _entry(plan, relative_path, target, actual_sha, actual_size, "conflict"), "conflict", reason

    if exists:
        if target.is_symlink() and not _is_within(target.resolve(), delivery_root):
            raise _FileIssue("目标文件为指向交付目录外的链接", invoice_type=plan["invoice_type"], row_index=plan["row_index"])
        if not io_path(target).is_file():
            raise _FileIssue("目标路径已存在且不是普通文件", invoice_type=plan["invoice_type"], row_index=plan["row_index"])
        actual_sha, actual_size = _sha256_file(target)
        if actual_sha == plan["sha256"] and actual_size == plan["size"]:
            return _entry(plan, relative_path, target, actual_sha, actual_size, "reused"), "reused", ""

        if unchanged_source:
            # The previously recorded copy is damaged. Ownership is confirmed by
            # the prior mapping, so rebuild it atomically from the source bytes.
            _atomic_copy(plan["source_path"], target, delivery_root, plan["sha256"], plan["size"])
            return _entry(plan, relative_path, target, plan["sha256"], plan["size"], "repaired"), "repaired", ""
        reason = (
            f"同一发票身份 {plan['identity'][:12]} 已存在不同内容，旧副本已保留"
            if owned else
            "目标文件已存在但无上次交付映射可确认归属，旧副本已保留"
        )
        return _entry(
            plan, relative_path, target, actual_sha, actual_size, "conflict"
        ), "conflict", reason

    _atomic_copy(plan["source_path"], target, delivery_root, plan["sha256"], plan["size"])
    return _entry(plan, relative_path, target, plan["sha256"], plan["size"], "delivered"), "delivered", ""


def _deliver_merged(plan: dict[str, Any], *, delivery_root: Path,
                    prior_by_path: Mapping[str, Mapping[str, Any]]) -> tuple[dict[str, Any], str, str]:
    from backend.services.shopee_monthly_income_workbook import merge_income_workbooks
    target = _target_path(delivery_root, plan)
    relative = target.relative_to(delivery_root).as_posix()
    prior = prior_by_path.get(relative.casefold())
    exists = io_path(target).exists() or io_path(target).is_symlink()
    owned = bool(prior and not prior.get("conflict") and prior.get("status") != "conflict"
                 and all(prior.get(k) == plan[k] for k in ("store_id", "month", "country", "invoice_type", "identity"))
                 and prior.get("generated") is True and prior.get("transform") == "merged_workbook"
                 and prior.get("transform_version") == plan["transform_version"]
                 and prior.get("source_fingerprint") == plan["source_fingerprint"]
                 and isinstance(prior.get("sheet_mapping"), list) and isinstance(prior.get("verification"), dict))
    if (prior and not owned) or (exists and not owned):
        reason = "合成收入的原件内容、转换版本或归属已变化，旧交付保留，不能自动覆盖"
        if not exists:
            raise _FileIssue(reason, invoice_type=INCOME_TYPE)
        if not io_path(target).is_file():
            raise _FileIssue("合成收入目标不是普通文件", invoice_type=INCOME_TYPE)
        sha, size = _sha256_file(target)
        return _entry(plan, relative, target, sha, size, "conflict"), "conflict", reason
    if exists:
        actual = _sha256_file(target)
        if actual == (prior.get("sha256"), prior.get("size")):
            entry = _entry(plan, relative, target, actual[0], actual[1], "reused")
            sources = {c["component"]: c["path"] for c in plan["source_components"]}
            mapping = [{**item, "source_path": sources[item["component"]]} for item in prior["sheet_mapping"]]
            entry.update(sheet_mapping=mapping, verification=prior["verification"])
            return entry, "reused", ""
    io_path(target.parent).mkdir(parents=True, exist_ok=True)
    if not _is_within(target, delivery_root):
        raise _FileIssue("合成收入目标超出财务交付目录", invoice_type=INCOME_TYPE)
    components = {c["component"]: c for c in plan["source_components"]}
    temporary = target.with_name(f".{target.stem}.{uuid4().hex}.tmp.xlsx")
    try:
        result = merge_income_workbooks(components["main"]["path"], components["shopee_xi"]["path"], temporary)
        for source in [*plan["source_components"], plan["source_archive"]]:
            if _sha256_file(Path(source["path"])) != (source["sha256"], source["size"]):
                raise _FileIssue("合成期间收入组件或源 ZIP 已变化，拒绝定稿", invoice_type=INCOME_TYPE)
        _replace_with_retry(temporary, target)
        if _sha256_file(target) != (result["sha256"], result["size"]):
            raise _FileIssue("合成收入最终回读哈希不一致", invoice_type=INCOME_TYPE)
        action = "repaired" if prior else "generated"
        entry = _entry(plan, relative, target, result["sha256"], result["size"], action)
        entry.update(sheet_mapping=result["sheet_mapping"], verification=result["verification"])
        return entry, action, ""
    except ValueError as exc:
        raise _FileIssue(str(exc), invoice_type=INCOME_TYPE) from None
    finally:
        io_path(temporary).unlink(missing_ok=True)


def _entry(
    plan: Mapping[str, Any],
    relative_path: str,
    target: Path,
    sha256: str,
    size: int,
    status: str,
) -> dict[str, Any]:
    result = {
        "store_id": plan["store_id"],
        "month": plan["month"],
        "country": plan["country"],
        "finance_store_name": plan["finance_store_name"],
        "invoice_type": plan["invoice_type"],
        "category": plan["category"],
        "fee_name": plan["fee_name"],
        "identity": plan["identity"],
        "invoice_no": plan["invoice_no"],
        "row_index": plan["row_index"],
        "relative_path": relative_path,
        "path": str(target),
        "sha256": sha256,
        "size": size,
        "source_relative_path": plan["source_relative_path"],
        "source_sha256": plan["sha256"],
        "source_size": plan["size"],
        "status": status,
        "conflict": status == "conflict",
    }
    if plan.get("generated"):
        for field in ("source_relative_path", "source_sha256", "source_size"):
            result.pop(field, None)
        for field in ("generated", "transform", "transform_version", "source_fingerprint", "source_components", "source_archive"):
            result[field] = plan[field]
    return result


def _csv_row(
    name: str, month: str, category: str, fee: str, relative_path: str, status: str, reason: str
) -> list[str]:
    return [name or "-", month, category, fee, relative_path, status, reason]


def _csv_safe(value: Any) -> str:
    text = str(value if value is not None else "")
    if text[:1] in {"=", "+", "-", "@", "\t", "\r"}:
        return "'" + text
    return text


def _write_csv(delivery_root: Path, rows: list[list[str]]) -> Path:
    target = delivery_root / CSV_NAME
    temporary = delivery_root / f".{CSV_NAME}.{uuid4().hex}.tmp"
    try:
        with io_path(temporary).open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(CSV_HEADERS)
            for row in rows:
                writer.writerow([_csv_safe(cell) for cell in row])
            stream.flush()
            os.fsync(stream.fileno())
        _replace_with_retry(temporary, target)
    finally:
        if io_path(temporary).exists():
            try:
                io_path(temporary).unlink()
            except OSError:
                pass
    return target


def _expected_row_indexes(store: Mapping[str, Any], rows_by_index: Mapping[int, Mapping[str, Any]]) -> list[int]:
    row_count = store.get("row_count")
    if type(row_count) is int and row_count > 0:
        return list(range(1, row_count + 1))
    return sorted(rows_by_index)


def _income_absence(evidence: Mapping[str, Any], month: str, country: str) -> bool:
    from backend.services.shopee_id_income_report import validate_empty_income_evidence
    absent = evidence.get("income_no_data")
    if not isinstance(absent, Mapping):
        return False
    return (validate_empty_income_evidence(dict(absent), month) if country == "ID"
            else validate_empty_income_evidence(dict(absent), month, country=country))


def _is_empty_month(store: Mapping[str, Any], evidence: Mapping[str, Any], month: str, country: str) -> bool:
    selected = _normalize(evidence.get("selected_month"))
    return (
        store.get("row_count") == 0
        and _normalize(evidence.get("empty_text")) == "No receipt found"
        and (selected == month or _months_in_text(selected) == {month})
        and _income_absence(evidence, month, country)
    )


def build_finance_delivery(manifest_path: str | Path, record: Mapping[str, Any]) -> dict[str, Any]:
    """Copy verified originals into the finance delivery tree and write its CSV.

    Prior ownership is retained in ``record["delivery_ownership_files"]`` and
    is not counted as a current successful delivery. Legacy mappings are read
    from ``record["finance_delivery"]`` (the
    return value persisted by the caller), ``record["delivery_files"]`` or
    ``record["finance_delivery_files"]``. They are used only to prove ownership
    when repairing a damaged copy and to detect same-identity content conflicts.
    """
    manifest = _validate_manifest_path(manifest_path)
    record = _validate_record(record)

    batch_root = manifest.parent
    invoices_root = (batch_root / "invoices").resolve()
    delivery_root = batch_root / DELIVERY_DIR_NAME
    for root, label in ((invoices_root, "invoices"), (delivery_root.resolve(), "财务交付")):
        if root == batch_root or not root.is_relative_to(batch_root):
            raise ValueError(f"{label} 根目录超出批次目录，已拒绝链接/junction 逃逸")
    if (delivery_root.resolve().is_relative_to(invoices_root)
            or invoices_root.is_relative_to(delivery_root.resolve())):
        raise ValueError("财务交付目录不能与原件目录重叠")
    try:
        io_path(delivery_root).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"无法创建财务交付目录：{exc}") from None
    delivery_root = delivery_root.resolve()
    if delivery_root == batch_root or not delivery_root.is_relative_to(batch_root):
        raise ValueError("财务交付根目录超出批次目录")

    prior_by_path: dict[str, Mapping[str, Any]] = {}
    for prior in _prior_entries(record):
        key = str(prior.get("relative_path")).replace("\\", "/").casefold()
        previous = prior_by_path.get(key)
        proof = ("store_id", "month", "country", "invoice_type", "identity", "sha256", "size",
                 "source_sha256", "source_size", "conflict", "generated", "transform_version", "source_fingerprint")
        if previous and any(previous.get(field) != prior.get(field) for field in proof):
            raise ValueError("同一目标路径的历史交付映射冲突，不能确认修复依据")
        prior_by_path[key] = prior

    reports = _resolve_reports(record)
    csv_rows: list[list[str]] = []
    all_delivery_files: list[dict[str, Any]] = []
    store_results: list[dict[str, Any]] = []
    error_messages: list[str] = []

    for report in reports:
        store = report["store"]
        month = report["month"]
        country = report["country"]
        name = report["finance_store_name"] or report["requested_name"]
        delivery_files: list[dict[str, Any]] = []
        store_errors: list[str] = []

        if report["error"]:
            store_errors.append(report["error"])
            csv_rows.append(_csv_row(name, month, "全部", "", "", STATUS_FAILED, report["error"]))
            store_results.append({
                "store_id": report["store_id"],
                "month": month,
                "country": country,
                "finance_store_name": report["finance_store_name"],
                "delivery_dir": "",
                "delivery_files": [],
                "delivery_status": DELIVERY_FAILED,
                "delivery_error": report["error"],
            })
            error_messages.append(report["error"])
            continue

        evidence = store.get("evidence") if isinstance(store.get("evidence"), Mapping) else {}
        policy = evidence.get("tax_invoice_policy", "required")
        tax_applicable = not (country == "VN" and policy == "not_applicable")
        if policy not in {"required", "not_applicable"} or (country != "VN" and policy == "not_applicable"):
            store_errors.append("站点税票策略无效，只有越南显式 not_applicable 才可不要求 Tax Invoice")
        if not tax_applicable and evidence.get("unavailable_documents"):
            store_errors.append("税票不适用与平台未提供税票的证据冲突")
        store_status = _normalize(store.get("status"))
        raw_files = store.get("files") if isinstance(store.get("files"), list) else []
        rows = [
            row for row in (store.get("rows") or [])
            if isinstance(row, Mapping) and _row_index(row) > 0
        ] if isinstance(store.get("rows"), list) else []
        rows_by_index = {_row_index(row): row for row in rows}

        income_entries: list[Mapping[str, Any]] = []
        other_entries: list[Mapping[str, Any]] = []
        for entry in raw_files:
            if not isinstance(entry, Mapping):
                store_errors.append("文件记录无效")
                continue
            invoice_type = _normalize(entry.get("invoice_type"))
            if invoice_type not in SUPPORTED_TYPES:
                issue = f"未知文件类型：{invoice_type or '空'}"
                store_errors.append(issue)
                csv_rows.append(_csv_row(
                    name, month, "全部", "", "", STATUS_FAILED, issue
                ))
                continue
            if invoice_type == INCOME_TYPE:
                income_entries.append(entry)
            else:
                if invoice_type == TAX_TYPE and not tax_applicable:
                    store_errors.append("税票不适用的站点包含 Tax Invoice 文件，需核对站点策略")
                other_entries.append(entry)

        if len(income_entries) > 1:
            issue = "同一店铺月份存在多份收入报表，最多允许 1 份"
            store_errors.append(issue)
            csv_rows.append(_csv_row(name, month, CATEGORY_DIR[INCOME_TYPE], "", "", STATUS_FAILED, issue))
            income_entries = []

        plans: list[dict[str, Any]] = []
        problem_keys: set[tuple[str, int]] = set()
        for entry in income_entries:
            try:
                plans.append(_prepare_plan(
                    entry,
                    store_id=report["store_id"], month=month, country=country, name=name,
                    batch_root=batch_root, invoices_root=invoices_root, rows_by_index=rows_by_index,
                ))
            except (OSError, _FileIssue) as exc:
                store_errors.append(str(exc))
                kind = getattr(exc, "invoice_type", INCOME_TYPE) or INCOME_TYPE
                problem_keys.add((kind, getattr(exc, "row_index", 0)))
                csv_rows.append(_csv_row(
                    name, month, CATEGORY_DIR.get(kind, "月度账单"),
                    "", "", STATUS_FAILED, str(exc),
                ))
        for entry in sorted(other_entries, key=lambda item: (_row_index(item), str(item.get("path") or ""))):
            try:
                plans.append(_prepare_plan(
                    entry,
                    store_id=report["store_id"], month=month, country=country, name=name,
                    batch_root=batch_root, invoices_root=invoices_root, rows_by_index=rows_by_index,
                ))
            except (OSError, _FileIssue) as exc:
                store_errors.append(str(exc))
                kind = getattr(exc, "invoice_type", entry.get("invoice_type", ""))
                problem_keys.add((kind, getattr(exc, "row_index", _row_index(entry))))
                csv_rows.append(_csv_row(
                    name, month, CATEGORY_DIR.get(kind, "全部"),
                    _normalize(entry.get("description")), "", STATUS_FAILED, str(exc),
                ))

        _assign_suffixes(plans)

        delivered_keys: set[tuple[str, int]] = set()
        for plan in sorted(plans, key=lambda item: (item["invoice_type"], item["row_index"], item["identity"])):
            try:
                if plan.get("error"):
                    raise _FileIssue(plan["error"], invoice_type=plan["invoice_type"], row_index=plan["row_index"])
                entry, action, conflict = _deliver(
                    plan, delivery_root=delivery_root, prior_by_path=prior_by_path
                )
            except (OSError, _FileIssue) as exc:
                store_errors.append(str(exc))
                problem_keys.add((plan["invoice_type"], plan["row_index"]))
                csv_rows.append(_csv_row(
                    name, month, plan["category"], plan["fee_name"],
                    "", STATUS_FAILED, str(exc),
                ))
                continue
            delivery_files.append(entry)
            if conflict:
                store_errors.append(conflict)
                csv_rows.append(_csv_row(
                    name, month, plan["category"], plan["fee_name"],
                    entry["relative_path"], STATUS_FAILED, conflict,
                ))
            else:
                delivered_keys.add((plan["invoice_type"], plan["row_index"]))
                csv_rows.append(_csv_row(
                    name, month, plan["category"], plan["fee_name"],
                    entry["relative_path"], STATUS_SUCCESS, "",
                ))

        unavailable_rows = {
            int(item.get("row_index"))
            for item in (evidence.get("unavailable_documents") or [])
            if isinstance(item, Mapping)
            and item.get("invoice_type") == TAX_TYPE
            and type(item.get("row_index")) is int
        }
        expected_rows = _expected_row_indexes(store, rows_by_index)
        income_no_data = _income_absence(evidence, month, country)
        if "income_no_data" in evidence and not income_no_data:
            store_errors.append("当月无收入报表的证据无效")
        if income_no_data and income_entries:
            store_errors.append("当月无收入证据与收入报表文件同时存在，需核对")
        empty_month = _is_empty_month(store, evidence, month, country)
        if store.get("row_count") == 0 and _normalize(evidence.get("empty_text")) != "No receipt found":
            store_errors.append("缺少当月费用账单空状态证据")

        if income_no_data:
            csv_rows.append(_csv_row(
                name, month, CATEGORY_DIR[INCOME_TYPE], "", "", STATUS_EMPTY,
                "下载器确认当月无收入报表",
            ))
        elif (INCOME_TYPE, 0) not in delivered_keys and (INCOME_TYPE, 0) not in problem_keys:
            if empty_month and store_status == "empty_month":
                csv_rows.append(_csv_row(
                    name, month, CATEGORY_DIR[INCOME_TYPE], "", "", STATUS_EMPTY,
                    "下载器确认当月无账单",
                ))
            else:
                csv_rows.append(_csv_row(
                    name, month, CATEGORY_DIR[INCOME_TYPE], "", "", STATUS_PENDING,
                    "收入报表尚未下载或不可用",
                ))
                store_errors.append("收入报表尚未下载或不可用")

        for index in expected_rows:
            if (MASTER_TYPE, index) not in delivered_keys and (MASTER_TYPE, index) not in problem_keys:
                row = rows_by_index.get(index) or {}
                fee = _normalize(row.get("description"))
                csv_rows.append(_csv_row(
                    name, month, CATEGORY_DIR[MASTER_TYPE], fee, "", STATUS_PENDING,
                    f"第 {index} 行费用账单尚未下载",
                ))
                store_errors.append(f"第 {index} 行费用账单尚未下载")
            if not tax_applicable or (TAX_TYPE, index) in delivered_keys or (TAX_TYPE, index) in problem_keys:
                continue
            row = rows_by_index.get(index) or {}
            fee = _normalize(row.get("description"))
            if index in unavailable_rows:
                reason = f"第 {index} 行平台未提供 Tax Invoice"
            else:
                reason = f"第 {index} 行税务发票尚未下载或不可用"
            csv_rows.append(_csv_row(
                name, month, CATEGORY_DIR[TAX_TYPE], fee, "", STATUS_PENDING, reason,
            ))
            store_errors.append(reason)

        if store.get("row_count") == 0 and _normalize(evidence.get("empty_text")) == "No receipt found":
            csv_rows.append(_csv_row(
                name, month, CATEGORY_DIR[MASTER_TYPE], "", "", STATUS_EMPTY,
                "平台显示 No receipt found，当月无费用账单和税务发票",
            ))

        missing_income = (
            not income_no_data
            and (INCOME_TYPE, 0) not in delivered_keys
            and (INCOME_TYPE, 0) not in problem_keys
            and not empty_month
        )
        missing_owner_files = any(
            (MASTER_TYPE, index) not in delivered_keys for index in expected_rows
        ) or (tax_applicable and any(
            (TAX_TYPE, index) not in delivered_keys for index in expected_rows
        ))

        if not delivery_files:
            if store_status in {"success", "empty_month"} and not store_errors and (
                empty_month or (income_no_data and not expected_rows)
            ):
                delivery_status = DELIVERY_COMPLETE
            elif store_errors or store_status in {"failed", "pending", "running"}:
                delivery_status = DELIVERY_FAILED
            else:
                delivery_status = DELIVERY_PARTIAL
        elif store_status not in {"success", "empty_month"}:
            delivery_status = DELIVERY_PARTIAL
        elif store_errors or missing_owner_files or missing_income:
            delivery_status = DELIVERY_PARTIAL
        else:
            delivery_status = DELIVERY_COMPLETE

        delivery_error = "；".join(dict.fromkeys(store_errors))
        if delivery_error:
            error_messages.append(f"{name} {month}：{delivery_error}")

        all_delivery_files.extend(delivery_files)
        country_dir = delivery_root / month / COUNTRY_FOLDER[country]
        store_results.append({
            "store_id": report["store_id"],
            "month": month,
            "country": country,
            "finance_store_name": report["finance_store_name"],
            "delivery_dir": str(country_dir),
            "delivery_files": delivery_files,
            "delivery_status": delivery_status,
            "delivery_error": delivery_error,
        })

    try:
        _write_csv(delivery_root, csv_rows)
    except (OSError, csv.Error) as exc:
        # The independently verified files already exist. Return their proofs
        # even if the summary is locked, so a retry can safely reuse/repair them.
        error = f"下载清单写入失败：{exc}"
        error_messages.append(error)
        for store in store_results:
            if store["delivery_status"] == DELIVERY_COMPLETE:
                store["delivery_status"] = DELIVERY_PARTIAL if store["delivery_files"] else DELIVERY_FAILED
            store["delivery_error"] = "；".join(filter(None, [store["delivery_error"], error]))

    statuses = [item["delivery_status"] for item in store_results]
    if statuses and all(status == DELIVERY_COMPLETE for status in statuses):
        overall = DELIVERY_COMPLETE
    elif statuses and all(status == DELIVERY_FAILED for status in statuses) and not all_delivery_files:
        overall = DELIVERY_FAILED
    else:
        overall = DELIVERY_PARTIAL

    return {
        "delivery_dir": str(delivery_root),
        "delivery_files": all_delivery_files,
        "delivery_status": overall,
        "delivery_error": "；".join(dict.fromkeys(error_messages)),
        "stores": store_results,
    }


__all__ = [
    "build_finance_delivery",
    "INCOME_TYPE",
    "MASTER_TYPE",
    "TAX_TYPE",
    "STATUS_SUCCESS",
    "STATUS_EMPTY",
    "STATUS_FAILED",
    "STATUS_PENDING",
    "DELIVERY_COMPLETE",
    "DELIVERY_PARTIAL",
    "DELIVERY_FAILED",
    "CSV_HEADERS",
    "CSV_NAME",
    "DELIVERY_DIR_NAME",
]
