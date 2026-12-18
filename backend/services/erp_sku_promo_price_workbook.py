# ruff: noqa: DTZ007
"""Excel input/output for ERP SKU promotion-price mode export.

Supports both headered SKU tables (e.g. "SKU", "变体SKU", "库存SKU", "库存SKU编号")
and headerless single-column SKU sheets (e.g. SKU values starting directly at A1).
Never modifies the source workbook.
"""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from backend.services import bigseller_claim_workbook as claim

try:
    from backend.core.legacy_excel import XLS_WARNING
    from backend.core.legacy_excel import read_legacy_workbook as _read_xls
except ImportError:
    from backend.services.bigseller_benchmark_workbook import XLS_WARNING, _read_xls

MAX_SKUS = 10_000
HEADER_SEARCH_ROWS = 10
SKU_HEADERS = ("库存SKU编号", "库存SKU", "变体SKU", "子SKU", "SKU")
SKU_HEADERS_UPPER = tuple(h.upper() for h in SKU_HEADERS)
STATUS_LABELS = {
    "matched": "已匹配",
    "not_found": "未找到",
    "no_price": "缺少有效促销价",
    "failed": "查询失败",
    "not_run": "未执行",
}


@dataclass(frozen=True)
class PromoSkuInput:
    source_path: Path | None
    sheet_name: str
    header_row: int | None
    sku_column: int
    skus: tuple[str, ...]
    total_rows: int
    source_sha256: str = ""
    warnings: tuple[str, ...] = ()
    input_kind: str = "file"
    has_header: bool = True


def _source_path(path: str | Path) -> Path:
    source = Path(path).expanduser().resolve()
    if source.suffix.lower() not in {".xlsx", ".xls"}:
        raise ValueError("仅支持 .xlsx 或 .xls；请用 Excel 或 WPS 另存为 .xlsx")
    if not source.is_file():
        raise ValueError("请选择存在的 Excel 文件")
    return source


def _open_book(source: Path, *, data_only: bool = False):
    if source.suffix.lower() == ".xls":
        try:
            return _read_xls(source)
        except Exception as exc:
            raise ValueError("无法读取 .xls，请确认文件未损坏、未加密，或另存为 .xlsx") from exc
    return claim._open_book(source, data_only=data_only)


def _find_header(sheet: Any) -> tuple[int, int] | None:
    candidates = []
    max_r = min(sheet.max_row or 0, HEADER_SEARCH_ROWS)
    for row in sheet.iter_rows(max_row=max_r):
        for cell in row:
            header = claim._header_text(cell.value).upper()
            if header in SKU_HEADERS_UPPER:
                candidates.append((SKU_HEADERS_UPPER.index(header), cell.row, cell.column))
    if not candidates:
        return None
    _, row_idx, col_idx = min(candidates)
    return row_idx, col_idx


def _extract_tokens_from_column(
    sheet: Any,
    cached_sheet: Any,
    *,
    start_row: int,
    col_idx: int,
) -> tuple[list[str], int, int]:
    skus_ordered: list[str] = []
    seen: set[str] = set()
    total_rows = 0
    invalid_count = 0
    max_r = sheet.max_row or 0
    if start_row > max_r:
        return skus_ordered, total_rows, invalid_count
    for cells in sheet.iter_rows(min_row=start_row, max_row=max_r, min_col=col_idx, max_col=col_idx):
        cell = cells[0]
        try:
            text = claim._cell_text(cell, cached_sheet.cell(cell.row, col_idx))
        except (TypeError, ValueError):
            invalid_count += 1
            continue
        if not text:
            continue
        tokens = [part.strip() for part in text.splitlines() if part.strip()]
        row_valid = False
        for token in tokens:
            if claim._skip_reason(token):
                continue
            row_valid = True
            if token not in seen:
                seen.add(token)
                skus_ordered.append(token)
                if len(skus_ordered) > MAX_SKUS:
                    raise ValueError(f"不同 SKU 超过 {MAX_SKUS:,} 个，请分批导入")
        if row_valid:
            total_rows += 1
    return skus_ordered, total_rows, invalid_count


def _sheet_input(source: Path, sheet: Any, cached_sheet: Any, fingerprint: str = "") -> PromoSkuInput:
    header_pos = _find_header(sheet)
    warnings: list[str] = []
    if source.suffix.lower() == ".xls":
        warnings.append(XLS_WARNING)
    if header_pos is not None:
        header_row, sku_col = header_pos
        has_header = True
        skus, total_rows, invalid_count = _extract_tokens_from_column(
            sheet, cached_sheet, start_row=header_row + 1, col_idx=sku_col,
        )
    else:
        # Fallback for headerless SKU sheets (e.g. SKUs directly starting at A1)
        header_row = None
        sku_col = 1
        has_header = False
        skus, total_rows, invalid_count = _extract_tokens_from_column(
            sheet, cached_sheet, start_row=1, col_idx=1,
        )
        if skus:
            warnings.append("未检测到标准 SKU 表头，已按第 1 列（无表头）读取全部 SKU")

    if not skus:
        raise ValueError(
            f"工作表“{sheet.title}”未找到可查询的 SKU（前 {HEADER_SEARCH_ROWS} 行无 SKU 表头，且第 1 列无有效内容）"
        )
    if invalid_count:
        warnings.append(f"有 {invalid_count} 个异常单元格（如公式无缓存/错误值/日期）已跳过")

    return PromoSkuInput(
        source_path=source,
        sheet_name=sheet.title,
        header_row=header_row,
        sku_column=sku_col,
        skus=tuple(skus),
        total_rows=total_rows,
        source_sha256=fingerprint,
        warnings=tuple(warnings),
        input_kind="file",
        has_header=has_header,
    )


def inspect_workbook(path: str | Path) -> dict[str, Any]:
    source = _source_path(path)
    book, cached = _open_book(source), _open_book(source, data_only=True)
    try:
        details: list[dict[str, Any]] = []
        for sheet in book.worksheets:
            item: dict[str, Any] = {
                "name": sheet.title,
                "sku_count": 0,
                "row_count": 0,
                "has_header": True,
                "error": "",
                "warnings": [],
            }
            try:
                data = _sheet_input(source, sheet, cached[sheet.title])
                item.update(
                    sku_count=len(data.skus),
                    row_count=data.total_rows,
                    has_header=data.has_header,
                    warnings=list(data.warnings),
                )
            except ValueError as exc:
                item["error"] = str(exc)
            details.append(item)
        if not details:
            raise ValueError("Excel 中没有可读取的工作表")
        valid = [item for item in details if not item["error"]]
        chosen = valid[0] if valid else details[0]
        return {
            "ok": True,
            "path": str(source),
            "sheets": [item["name"] for item in details],
            "sheet_name": chosen["name"],
            "sheet_details": details,
            "sku_count": chosen["sku_count"],
            "warnings": chosen["warnings"],
        }
    finally:
        book.close()
        cached.close()


def load_input(path: str | Path, sheet_name: str | None = None) -> PromoSkuInput:
    source = _source_path(path)
    fingerprint = hashlib.sha256(source.read_bytes()).hexdigest()
    book, cached = _open_book(source), _open_book(source, data_only=True)
    try:
        names = [sheet.title for sheet in book.worksheets]
        if not names:
            raise ValueError("Excel 中没有可读取的工作表")
        target = sheet_name.strip() if sheet_name else ""
        if target:
            if target not in names:
                raise ValueError(f"工作表“{target}”不存在")
            return _sheet_input(source, book[target], cached[target], fingerprint)
        last_error: ValueError | None = None
        for name in names:
            try:
                return _sheet_input(source, book[name], cached[name], fingerprint)
            except ValueError as exc:
                last_error = exc
        raise last_error or ValueError("未找到包含有效 SKU 的工作表")
    finally:
        book.close()
        cached.close()


def parse_sku_text(sku_text: str) -> PromoSkuInput:
    raw = str(sku_text or "")
    parts = [part.strip() for part in re.split(r"[\r\n,，;；\t]+", raw) if part.strip()]
    skus: list[str] = []
    seen: set[str] = set()
    for part in parts:
        if part not in seen:
            seen.add(part)
            skus.append(part)
            if len(skus) > MAX_SKUS:
                raise ValueError(f"每次支持 1 至 {MAX_SKUS:,} 个不同 SKU")
    if not skus:
        raise ValueError("请输入至少一个 SKU")
    fingerprint = hashlib.sha256("\n".join(skus).encode("utf-8")).hexdigest()
    return PromoSkuInput(
        source_path=None,
        sheet_name="手动输入",
        header_row=None,
        sku_column=1,
        skus=tuple(skus),
        total_rows=len(parts),
        source_sha256=fingerprint,
        warnings=(),
        input_kind="text",
        has_header=False,
    )


def _safe_text(value: Any) -> str:
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@"):
        return "'" + text
    return text


def _safe_filename_part(value: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(value or "").strip()).strip(" ._")
    return cleaned[:40] or "店铺组"


def export_workbook(
    source: PromoSkuInput,
    summary_rows: Sequence[Mapping[str, Any]],
    detail_rows: Sequence[Mapping[str, Any]],
    output_dir: Path,
    meta: Mapping[str, Any],
) -> Path:
    """Export 3-sheet Excel atomically into ``output_dir`` without mutating ``source``."""
    output_dir.mkdir(parents=True, exist_ok=True)
    group_tag = _safe_filename_part(str(meta.get("group_name") or "店铺组"))
    timestamp = str(meta.get("timestamp_tag") or uuid4().hex[:8])
    incomplete_suffix = "_结果不完整" if not meta.get("is_complete", True) else ""
    filename = f"{group_tag}_SKU促销价导出_{timestamp}{incomplete_suffix}.xlsx"
    target = output_dir / filename

    wb = Workbook()
    header_fill = PatternFill("solid", fgColor="1F4E78")
    header_font = Font(color="FFFFFF", bold=True)
    header_align = Alignment(horizontal="center", vertical="center")

    def write_headers(ws: Any, headers: Sequence[str], widths: Sequence[int]) -> None:
        ws.append(list(headers))
        for col_idx, width in enumerate(widths, 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = header_align
            ws.column_dimensions[cell.column_letter].width = width
        ws.freeze_panes = "A2"

    # Sheet 1: SKU促销价
    ws1 = wb.active
    ws1.title = "SKU促销价"
    write_headers(
        ws1,
        (
            "SKU", "促销价", "币种", "众数命中变体数", "总命中变体数",
            "是否并列", "并列价格明细", "价格分布(Top5)", "含模糊扩展变体", "查询状态", "说明",
        ),
        (20, 12, 8, 15, 14, 12, 28, 38, 15, 14, 42),
    )
    for row in summary_rows:
        price_val = row.get("promo_price")
        ws1.append([
            _safe_text(row.get("sku")),
            float(price_val) if price_val is not None else None,
            _safe_text(row.get("currency")),
            int(row.get("mode_count") or 0),
            int(row.get("total_count") or 0),
            "是" if row.get("is_tied") else "否",
            _safe_text(row.get("tied_detail")),
            _safe_text(row.get("top5_dist")),
            "是" if row.get("has_fuzzy_extra") else "否",
            STATUS_LABELS.get(str(row.get("status") or ""), str(row.get("status") or "")),
            _safe_text(row.get("message")),
        ])
        r_idx = ws1.max_row
        ws1.cell(r_idx, 1).number_format = "@"
        if price_val is not None:
            ws1.cell(r_idx, 2).number_format = "0.00"

    # Sheet 2: 命中变体明细
    ws2 = wb.create_sheet("命中变体明细")
    write_headers(
        ws2,
        (
            "输入SKU", "命中变体SKU", "精确匹配", "Shop ID", "店铺名称", "站点",
            "Item ID", "Model ID", "币种", "促销价", "吊牌价",
            "是否促销", "库存", "item_status", "item_business_status", "model_status", "采集时间",
        ),
        (18, 28, 14, 14, 26, 8, 16, 18, 8, 14, 14, 10, 10, 14, 20, 16, 20),
    )
    for detail in detail_rows:
        cp = detail.get("current_price")
        op = detail.get("original_price")
        sq = detail.get("stock_quantity")
        ws2.append([
            _safe_text(detail.get("input_sku")),
            _safe_text(detail.get("model_sku")),
            "是" if detail.get("is_exact") else "否（模糊扩展）",
            _safe_text(detail.get("shop_id")),
            _safe_text(detail.get("shop_name")),
            _safe_text(detail.get("region")),
            _safe_text(detail.get("item_id")),
            _safe_text(detail.get("model_id")),
            _safe_text(detail.get("currency")),
            float(cp) if cp is not None else None,
            float(op) if op is not None else None,
            "是" if detail.get("has_promotion") else ("否" if detail.get("has_promotion") is False else ""),
            int(sq) if sq is not None else None,
            _safe_text(detail.get("item_status")),
            _safe_text(detail.get("item_business_status")),
            _safe_text(detail.get("model_status")),
            _safe_text(detail.get("clean_time")),
        ])
        r_idx = ws2.max_row
        for c_idx in (1, 2, 4, 7, 8):
            ws2.cell(r_idx, c_idx).number_format = "@"
        if cp is not None:
            ws2.cell(r_idx, 10).number_format = "0.00"
        if op is not None:
            ws2.cell(r_idx, 11).number_format = "0.00"

    # Sheet 3: 查询口径说明
    ws3 = wb.create_sheet("查询口径说明")
    write_headers(ws3, ("项目", "说明"), (24, 90))
    for key, value in meta.get("summary_items") or ():
        ws3.append([_safe_text(key), _safe_text(value)])

    # Atomic save via temp file in same directory
    fd, tmp_name = tempfile.mkstemp(prefix=".erp_promo_", suffix=".xlsx.tmp", dir=str(output_dir))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        wb.save(tmp_path)
        tmp_path.replace(target)
    finally:
        wb.close()
        tmp_path.unlink(missing_ok=True)
    return target
