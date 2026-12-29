# ruff: noqa: DTZ007
"""Excel input/output for the ERP earliest-store query.

The source workbook is never modified: a new uniquely named ``.xlsx`` is written,
generated columns/sheets carry an ownership marker, and everything that holds an
identifier is written as text (no formula injection, no long-number precision loss).
"""
from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from backend.services import bigseller_claim_workbook as claim

try:
    from backend.core.legacy_excel import XLS_WARNING
    from backend.core.legacy_excel import read_legacy_workbook as _read_xls
except ImportError:
    from backend.services.bigseller_benchmark_workbook import XLS_WARNING, _read_xls
from backend.services.erp_sku_earliest_store_checkpoint import empty_row
from backend.services.erp_sku_earliest_store_repository import (
    DEFAULT_METRIC,
    ONLINE_LINK_METRIC,
    normalize_metric,
)

MAX_SKUS = 10_000
HEADER_SEARCH_ROWS = 10
SKU_HEADERS = ("库存SKU编号", "库存SKU", "SKU")  # priority order
PREFERRED_SHEET = "动销总表"
GENERATED_AUTHOR = "HQYL ERP SKU earliest store"
GENERATED_MARKER = "HQYL_ERP_SKU_EARLIEST_V1"
METRIC_WORKBOOK_CONFIG: dict[str, dict[str, Any]] = {
    "create_time": {
        "headers": {
            "shop": "创建时间第一店铺",
            "time": "最早平台创建时间",
            "status": "创建时间对标状态",
            "note": "创建时间对标说明",
        },
        "marker_keys": {"shop": "shop", "time": "time", "status": "status", "note": "note"},
        "widths": {"shop": 30, "time": 24, "status": 20, "note": 60},
        "detail_title": "ERP创建时间对标明细",
        "summary_title": "ERP创建时间对标汇总",
        "detail_kind": "detail",
        "summary_kind": "summary",
        "file_tag": "ERP创建时间对标",
        "value_key": "time",
        "value_field": "create_time",
        "value_kind": "datetime",
    },
    "views": {
        "headers": {
            "shop": "浏览量TOP1店铺",
            "value": "最高单商品浏览量",
            "status": "浏览量对标状态",
            "note": "浏览量对标说明",
        },
        "marker_keys": {
            "shop": "views:shop",
            "value": "views:value",
            "status": "views:status",
            "note": "views:note",
        },
        "widths": {"shop": 30, "value": 20, "status": 20, "note": 60},
        "detail_title": "ERP浏览量对标明细",
        "summary_title": "ERP浏览量对标汇总",
        "detail_kind": "detail:views",
        "summary_kind": "summary:views",
        "file_tag": "ERP浏览量对标",
        "value_key": "value",
        "value_field": "item_views",
        "value_kind": "int",
    },
    "sales": {
        "headers": {
            "shop": "销量TOP1店铺",
            "value": "最高单商品销量",
            "status": "销量对标状态",
            "note": "销量对标说明",
        },
        "marker_keys": {
            "shop": "sales:shop",
            "value": "sales:value",
            "status": "sales:status",
            "note": "sales:note",
        },
        "widths": {"shop": 30, "value": 20, "status": 20, "note": 60},
        "detail_title": "ERP销量对标明细",
        "summary_title": "ERP销量对标汇总",
        "detail_kind": "detail:sales",
        "summary_kind": "summary:sales",
        "file_tag": "ERP销量对标",
        "value_key": "value",
        "value_field": "item_sale",
        "value_kind": "int",
    },
    ONLINE_LINK_METRIC: {
        "headers": {
            "online_total": "ERP在线链接数",
            "normal_count": "ERP正常链接数",
            "sold_out_count": "ERP已售完链接数",
            "status": "ERP查询状态",
        },
        "marker_keys": {
            "online_total": "online_link_count:total",
            "normal_count": "online_link_count:normal",
            "sold_out_count": "online_link_count:sold_out",
            "status": "online_link_count:status",
        },
        "widths": {"online_total": 18, "normal_count": 18, "sold_out_count": 18, "status": 20},
        "detail_title": "ERP在线链接数量明细",
        "summary_title": "ERP在线链接数量汇总",
        "detail_kind": "detail:online_link_count",
        "summary_kind": "summary:online_link_count",
        "file_tag": "ERP在线链接数量",
        "value_key": "online_total",
        "value_field": "online_link_count",
        "value_kind": "int",
    },
}
OUTPUT_HEADERS = dict(METRIC_WORKBOOK_CONFIG[DEFAULT_METRIC]["headers"])
COLUMN_WIDTHS = dict(METRIC_WORKBOOK_CONFIG[DEFAULT_METRIC]["widths"])
STATUS_LABELS = {"matched": "已匹配", "not_found": "ERP留存范围未找到", "incomplete": "数据待核验",
                 "failed": "查询失败", "not_run": "未执行"}
ONLINE_LINK_STATUS_LABELS = {
    "matched": "已查询", "not_found": "无在线链接", "incomplete": "数据待核验",
    "failed": "查询失败", "not_run": "未执行",
}
ONLINE_LINK_COUNT_SLOTS = {
    "online_total": "online_link_count",
    "normal_count": "normal_link_count",
    "sold_out_count": "sold_out_link_count",
}
DETAIL_TITLE = METRIC_WORKBOOK_CONFIG[DEFAULT_METRIC]["detail_title"]
SUMMARY_TITLE = METRIC_WORKBOOK_CONFIG[DEFAULT_METRIC]["summary_title"]
DETAIL_HEADERS = (
    "来源工作表", "来源行号", "输入SKU", "对标状态", "匹配SKU", "匹配来源", "Shop ID", "店名", "站点", "Item ID",
    "Model ID", "平台创建时间", "单商品浏览量", "单商品销量", "商品状态", "商品归档", "变体归档", "匹配商品数",
    "匹配店铺数", "并列店铺数", "并列店铺", "数据问题数", "基础采集时间", "变体采集时间", "指标采集时间", "查询时间", "说明",
)
DETAIL_WIDTHS = (
    20, 10, 28, 18, 28, 18, 16, 28, 8, 18,
    18, 22, 14, 14, 16, 10, 10, 10,
    10, 10, 40, 10, 22, 22, 22, 22, 60,
)
TEXT_DETAIL_COLUMNS = {3, 5, 7, 8, 10, 11, 21}
TIME_DETAIL_COLUMNS = {12, 23, 24, 25, 26}
INT_DETAIL_COLUMNS = {13, 14}
ONLINE_LINK_DETAIL_HEADERS = (
    "来源工作表", "来源行号", "输入SKU", "查询状态", "在线链接数", "正常链接数", "已售完链接数",
    "涉及店铺数", "涉及站点", "基础采集时间", "变体采集时间", "查询时间", "说明",
)
ONLINE_LINK_DETAIL_WIDTHS = (20, 10, 28, 16, 14, 14, 14, 14, 18, 22, 22, 22, 60)
ONLINE_LINK_TEXT_DETAIL_COLUMNS = {3, 9}
ONLINE_LINK_TIME_DETAIL_COLUMNS = {10, 11, 12}
ONLINE_LINK_INT_DETAIL_COLUMNS = {5, 6, 7, 8}
DATE_FORMAT = "yyyy-mm-dd hh:mm:ss"
INT_FORMAT = "#,##0"
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


@dataclass(frozen=True)
class SkuInput:
    source_path: Path | None
    sheet_name: str
    header_row: int
    sku_column: int
    skus: tuple[str, ...]
    row_numbers: dict[str, tuple[int, ...]]
    row_skus: dict[int, tuple[str, ...]]
    source_sha256: str = ""
    warnings: tuple[str, ...] = ()
    skipped_rows: tuple[dict[str, Any], ...] = ()
    input_kind: str = "file"
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def total_rows(self) -> int:
        return len({number for numbers in self.row_numbers.values() for number in numbers})

    @property
    def fingerprint(self) -> str:
        return self.source_sha256


# ---------------------------------------------------------------- input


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


def _find_header(sheet: Any) -> tuple[int, int]:
    candidates = [
        (SKU_HEADERS.index(claim._header_text(cell.value)), cell.row, cell.column)
        for row in sheet.iter_rows(max_row=min(sheet.max_row, HEADER_SEARCH_ROWS))
        for cell in row if claim._header_text(cell.value) in SKU_HEADERS
    ]
    if not candidates:
        raise ValueError(f"前 {HEADER_SEARCH_ROWS} 行未找到“库存SKU编号”“库存SKU”或“SKU”表头")
    _, row, column = min(candidates)
    return row, column


def _is_generated_sheet(sheet: Any) -> bool:
    comment = sheet["A1"].comment
    return bool(comment and comment.author == GENERATED_AUTHOR and comment.text.startswith(GENERATED_MARKER + "\n"))


def _marker(kind: str, sheet_name: str, key: str = "") -> str:
    return f"{GENERATED_MARKER}\n{kind}\n{sheet_name}\n{key}"


def _owned_comment(comment: Any, *, kind: str, sheet_name: str, key: str = "") -> bool:
    return bool(comment and comment.author == GENERATED_AUTHOR and comment.text == _marker(kind, sheet_name, key))


def _sheet_input(source: Path, sheet: Any, cached_sheet: Any, fingerprint: str = "") -> SkuInput:
    header_row, sku_column = _find_header(sheet)
    row_numbers: dict[str, list[int]] = {}
    row_skus: dict[int, tuple[str, ...]] = {}
    skipped: list[dict[str, Any]] = []
    for cells in sheet.iter_rows(min_row=header_row + 1, min_col=sku_column, max_col=sku_column):
        cell = cells[0]
        try:
            text = claim._cell_text(cell, cached_sheet.cell(cell.row, sku_column))
        except (TypeError, ValueError) as exc:
            skipped.append({"row_number": cell.row, "value": str(cell.value or ""), "kind": "invalid", "reason": str(exc)})
            continue
        tokens = list(dict.fromkeys(part.strip() for part in text.splitlines() if part.strip()))
        valid = []
        for token in tokens:
            reason = claim._skip_reason(token)
            if reason:
                skipped.append({"row_number": cell.row, "value": token, "kind": reason[0], "reason": reason[1]})
                continue
            valid.append(token)
            row_numbers.setdefault(token, []).append(cell.row)
            if len(row_numbers) > MAX_SKUS:
                raise ValueError(f"不同 SKU 超过 {MAX_SKUS:,} 个，请分批导入")
        if valid:
            row_skus[cell.row] = tuple(valid)
    if not row_numbers:
        raise ValueError("所选工作表没有可查询的 SKU，请检查表头、批次标题或异常单元格")
    warnings = []
    if source.suffix.lower() == ".xls":
        warnings.append(XLS_WARNING)
    invalid = sum(item["kind"] == "invalid" for item in skipped)
    if invalid:
        warnings.append(f"有 {invalid} 条异常内容未查询，导出后请查看说明和明细")
    multi = sum(len(skus) > 1 for skus in row_skus.values())
    if multi:
        warnings.append(f"有 {multi} 个单元格包含多个换行 SKU，将分别查询并按 SKU 标注结果")
    spaced = sum(bool(re.search(r"\s", sku)) for sku in row_numbers)
    if spaced:
        warnings.append(f"有 {spaced} 个 SKU 含空格，将按完整文本精确匹配，请核对原表")
    return SkuInput(
        source_path=source, sheet_name=sheet.title, header_row=header_row, sku_column=sku_column,
        skus=tuple(row_numbers), row_numbers={sku: tuple(numbers) for sku, numbers in row_numbers.items()},
        row_skus=row_skus, source_sha256=fingerprint, warnings=tuple(warnings), skipped_rows=tuple(skipped),
    )


def inspect_workbook(path: str | Path) -> dict[str, Any]:
    source = _source_path(path)
    book, cached = _open_book(source), _open_book(source, data_only=True)
    try:
        details = []
        for sheet in book.worksheets:
            if _is_generated_sheet(sheet):
                continue
            item: dict[str, Any] = {"name": sheet.title, "sku_count": 0, "row_count": 0, "error": "", "warnings": []}
            try:
                data = _sheet_input(source, sheet, cached[sheet.title])
                item.update(sku_count=len(data.skus), row_count=data.total_rows, warnings=list(data.warnings))
            except ValueError as exc:
                item["error"] = str(exc)
            details.append(item)
        valid = [item for item in details if not item["error"]]
        selected = next((item for item in valid if item["name"] == PREFERRED_SHEET), valid[0] if valid else None)
        return {"path": str(source), "sheets": [item["name"] for item in details],
                "sheet_name": selected["name"] if selected else "", "sheet_details": details,
                "warnings": selected["warnings"] if selected else []}
    finally:
        book.close()
        cached.close()


def load_input(source_file: str | Path, sheet_name: str | None = None) -> SkuInput:
    source = _source_path(source_file)
    if not sheet_name:
        sheet_name = inspect_workbook(source)["sheet_name"]
        if not sheet_name:
            raise ValueError("工作簿中没有包含有效 SKU 的工作表")
    fingerprint = claim._sha256(source)
    book, cached = _open_book(source), _open_book(source, data_only=True)
    try:
        if sheet_name not in book.sheetnames or _is_generated_sheet(book[sheet_name]):
            raise ValueError("请选择存在的来源工作表")
        data = _sheet_input(source, book[sheet_name], cached[sheet_name], fingerprint)
        if claim._sha256(source) != fingerprint:
            raise ValueError("源工作簿在读取过程中已变化，请重新选择文件")
        return data
    finally:
        book.close()
        cached.close()


def parse_sku_text(text: str) -> SkuInput:
    """Single/bulk SKU entry. Only surrounding whitespace is removed; case and suffix are kept."""
    import hashlib

    skus = list(dict.fromkeys(part.strip() for part in re.split(r"[\r\n,，;；\t]+", str(text or "")) if part.strip()))
    if not skus:
        raise ValueError("请输入至少一个 SKU")
    if len(skus) > MAX_SKUS:
        raise ValueError(f"不同 SKU 超过 {MAX_SKUS:,} 个，请分批输入")
    row_numbers = {sku: (index + 2,) for index, sku in enumerate(skus)}
    row_skus = {index + 2: (sku,) for index, sku in enumerate(skus)}
    fingerprint = hashlib.sha256("\n".join(skus).encode("utf-8")).hexdigest()
    return SkuInput(source_path=None, sheet_name="SKU查询", header_row=1, sku_column=1, skus=tuple(skus),
                    row_numbers=row_numbers, row_skus=row_skus, source_sha256=fingerprint, input_kind="text")


# --------------------------------------------------------------- output


def _write(cell: Any, value: Any) -> None:
    if isinstance(value, str):
        cell.value = claim.ILLEGAL_CHARACTERS_RE.sub("", value)[:32767]
        cell.data_type = "s"  # keeps "=cmd" / "+1" literal text, never a formula
    else:
        cell.value = value


def _time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(str(value), TIME_FORMAT)
    except ValueError:
        return None


def _is_nonneg_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _normalize(sku: str, row: Mapping[str, Any] | None, metric: str = DEFAULT_METRIC) -> dict[str, Any]:
    if not row or row.get("sku") != sku:
        data = empty_row(sku, "本次未取得查询结果，请重新查询", "failed")
    else:
        data = dict(row)
        data.setdefault("item_views", None)
        data.setdefault("item_sale", None)
        data.setdefault("extra_clean_time", "")
        data.setdefault("normal_link_count", 0)
        data.setdefault("sold_out_link_count", 0)
        data.setdefault("online_link_count", 0)
    if data["status"] not in STATUS_LABELS:
        data = empty_row(sku, "查询结果状态异常，请重新查询", "failed")
    if data["status"] == "matched":
        if metric == "create_time" and _time(data["create_time"]) is None:
            data = empty_row(sku, "结果缺少有效创建时间，请重新查询", "failed")
        elif metric == "views" and not _is_nonneg_int(data.get("item_views")):
            data = empty_row(sku, "结果缺少有效浏览量，请重新查询", "failed")
        elif metric == "sales" and not _is_nonneg_int(data.get("item_sale")):
            data = empty_row(sku, "结果缺少有效销量，请重新查询", "failed")
        elif metric == ONLINE_LINK_METRIC and not all(
            _is_nonneg_int(data.get(key)) for key in ("normal_link_count", "sold_out_link_count", "online_link_count")
        ):
            data = empty_row(sku, "结果缺少有效在线链接数量，请重新查询", "failed")
    return data


def _style_header(cell: Any) -> None:
    cell.font = Font(name="微软雅黑", bold=True, color="FFFFFF")
    cell.fill = PatternFill("solid", fgColor="275D87")
    cell.alignment = Alignment(vertical="center", wrap_text=True)


def _output_columns(sheet: Any, header_row: int, config: Mapping[str, Any]) -> dict[str, int]:
    columns: dict[str, int] = {}
    headers: Mapping[str, str] = config["headers"]
    marker_keys: Mapping[str, str] = config["marker_keys"]
    widths: Mapping[str, int] = config["widths"]
    for slot, title in headers.items():
        marker_key = marker_keys[slot]
        owned = [cell for cell in sheet[header_row]
                 if cell.value == title and _owned_comment(cell.comment, kind="column", sheet_name=sheet.title, key=marker_key)]
        if len(owned) > 1:
            raise ValueError(f"检测到多列重复的模块标记：{title}，请保留一列后重试")
        # A header cell that is empty but has content below is never reused: always append.
        cell = owned[0] if owned else sheet.cell(header_row, sheet.max_column + 1)
        _write(cell, title)
        cell.comment = Comment(_marker("column", sheet.title, marker_key), GENERATED_AUTHOR)
        _style_header(cell)
        sheet.column_dimensions[get_column_letter(cell.column)].width = widths[slot]
        columns[slot] = cell.column
    return columns


def _generated_sheet(book: Any, kind: str, base_title: str, source_sheet: str, headers: Sequence[str] = ()) -> Any:
    matches = [sheet for sheet in book.worksheets
               if _owned_comment(sheet["A1"].comment, kind=kind, sheet_name=source_sheet)]
    if len(matches) > 1:
        raise ValueError(f"检测到重复的{base_title}，请保留一份后重试")
    if matches:
        sheet = matches[0]
        sheet.delete_rows(1, sheet.max_row)
    else:
        title, suffix = base_title, 1
        while title in book.sheetnames:  # never overwrite a user sheet with the same name
            suffix += 1
            title = f"{base_title}_{suffix}"
        sheet = book.create_sheet(title)
    for index, title in enumerate(headers, 1):
        _write(sheet.cell(1, index), title)
        _style_header(sheet.cell(1, index))
    sheet["A1"].comment = Comment(_marker(kind, source_sheet), GENERATED_AUTHOR)
    return sheet


def _append(
    sheet: Any, number: int, values: Sequence[Any],
    text_columns: set[int], time_columns: set[int], int_columns: set[int],
) -> None:
    for column, value in enumerate(values, 1):
        cell = sheet.cell(number, column)
        _write(cell, value)
        if column in time_columns:
            cell.number_format = DATE_FORMAT
        elif column in text_columns:
            cell.number_format = "@"
        elif column in int_columns and _is_nonneg_int(value):
            cell.number_format = INT_FORMAT
        else:
            cell.number_format = "General"
        cell.alignment = Alignment(vertical="top", wrap_text=True)


def _detail_values(sheet_name: str, number: int, sku: str, row: Mapping[str, Any]) -> tuple[Any, ...]:
    views = row.get("item_views")
    sale = row.get("item_sale")
    return (
        sheet_name, number, sku, STATUS_LABELS[row["status"]], row["matched_sku"], row["match_source"],
        row["candidate_shop_id"], row["candidate_shop_name"], row["region"], row["item_id"], row["model_id"],
        _time(row["create_time"]),
        views if _is_nonneg_int(views) else "",
        sale if _is_nonneg_int(sale) else "",
        row["item_status"], row["item_archived"], row["model_archived"],
        row["matched_item_count"], row["matched_shop_count"], row["tied_shop_count"], row["tied_shops"],
        row["data_issue_count"], _time(row["base_clean_time"]), _time(row["model_clean_time"]),
        _time(row.get("extra_clean_time", "")), _time(row["queried_at"]), row["message"],
    )


def _online_link_detail_values(sheet_name: str, number: int, sku: str, row: Mapping[str, Any]) -> tuple[Any, ...]:
    confirmed = row["status"] in {"matched", "not_found"}
    return (
        sheet_name, number, sku, ONLINE_LINK_STATUS_LABELS[row["status"]],
        row["online_link_count"] if confirmed else "",
        row["normal_link_count"] if confirmed else "",
        row["sold_out_link_count"] if confirmed else "",
        row["matched_shop_count"] if confirmed else "",
        row["region"] if confirmed else "",
        _time(row["base_clean_time"]), _time(row["model_clean_time"]),
        _time(row["queried_at"]), row["message"],
    )


def _fill_result_cells(
    sheet: Any, number: int, slot: str, column: int, lines_for: Sequence[tuple[str, dict]],
    skipped: Sequence[Mapping[str, Any]], config: Mapping[str, Any], *, metric: str = DEFAULT_METRIC,
) -> None:
    cell = sheet.cell(number, column)
    if metric == ONLINE_LINK_METRIC:
        multiple = len(lines_for) + len(skipped) > 1
        count_field = ONLINE_LINK_COUNT_SLOTS.get(slot)
        if multiple:
            lines = []
            for sku, row in lines_for:
                confirmed = row["status"] in {"matched", "not_found"}
                if count_field is not None:
                    shown: Any = row[count_field] if confirmed else None
                else:
                    shown = ONLINE_LINK_STATUS_LABELS[row["status"]]
                display = "—" if shown is None or shown == "" else str(shown)
                lines.append(f"{sku}：{display}")
            if slot == "status":
                lines.extend(f"{item['value']}：未查询" for item in skipped)
            _write(cell, "\n".join(lines))
            cell.number_format = "@"
        elif lines_for:
            _, row = lines_for[0]
            confirmed = row["status"] in {"matched", "not_found"}
            if count_field is not None:
                val = row[count_field] if confirmed else None
                _write(cell, val if _is_nonneg_int(val) else None)
                cell.number_format = INT_FORMAT
            else:
                _write(cell, ONLINE_LINK_STATUS_LABELS[row["status"]])
        elif skipped:
            _write(cell, "未查询" if slot == "status" else None)
        cell.alignment = Alignment(vertical="top", wrap_text=True)
        return
    value_field = config["value_field"]
    value_kind = config["value_kind"]
    is_value_slot = slot == config["value_key"]
    multiple = len(lines_for) + len(skipped) > 1
    if multiple:
        lines = []
        for sku, row in lines_for:
            if slot == "shop":
                shown: Any = row["candidate_shop_name"] if row["status"] == "matched" else ""
            elif is_value_slot:
                shown = row[value_field] if row["status"] == "matched" else None
            elif slot == "status":
                shown = STATUS_LABELS[row["status"]]
            else:
                shown = row["message"]
            display = "—" if shown is None or shown == "" else str(shown)
            lines.append(f"{sku}：{display}")
        if slot in {"status", "note"}:
            lines.extend(f"{item['value']}：{'未查询' if slot == 'status' else item['reason']}" for item in skipped)
        _write(cell, "\n".join(lines))
        cell.number_format = "@"
    elif lines_for:
        _, row = lines_for[0]
        if slot == "shop":
            _write(cell, row["candidate_shop_name"] if row["status"] == "matched" else None)
            cell.number_format = "@"
        elif is_value_slot:
            matched_val = row[value_field] if row["status"] == "matched" else None
            if value_kind == "datetime":
                _write(cell, _time(matched_val) if matched_val else None)
                cell.number_format = DATE_FORMAT
            else:
                _write(cell, matched_val if _is_nonneg_int(matched_val) else None)
                cell.number_format = INT_FORMAT
        elif slot == "status":
            _write(cell, STATUS_LABELS[row["status"]])
        else:
            _write(cell, row["message"])
    elif skipped:
        _write(cell, "未查询" if slot == "status" else skipped[0]["reason"] if slot == "note" else None)
    cell.alignment = Alignment(vertical="top", wrap_text=True)


def export_workbook(input_data: SkuInput, rows: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]],
                    output_dir: str | Path, metadata: Mapping[str, Any] | None = None) -> Path:
    destination = Path(output_dir).expanduser().resolve()
    if destination.exists() and not destination.is_dir():
        raise ValueError("输出目录不能是文件")
    metadata = dict(metadata or {})
    metric = normalize_metric(metadata.get("metric"))
    config = METRIC_WORKBOOK_CONFIG[metric]
    lookup = dict(rows) if isinstance(rows, Mapping) else {str(row.get("sku", "")): row for row in rows}
    results = {sku: _normalize(sku, lookup.get(sku), metric) for sku in input_data.skus}
    source = input_data.source_path
    if source is not None:
        source = _source_path(source)
        if input_data.source_sha256 and claim._sha256(source) != input_data.source_sha256:
            raise ValueError("源工作簿在查询期间已变化，请重新选择文件，避免结果写入错误行")
        book = _open_book(source)
        stem = re.sub(r'[\\/:*?"<>|]', "_", source.stem)[:70]
    else:
        book = Workbook()
        book.active.title = input_data.sheet_name
        _write(book.active.cell(1, 1), "SKU")
        for number, sku in ((n, s[0]) for n, s in sorted(input_data.row_skus.items())):
            cell = book.active.cell(number, 1)
            _write(cell, sku)
            cell.number_format = "@"
        book.active.column_dimensions["A"].width = 30
        stem = "SKU查询"
    temporary: Path | None = None
    try:
        if input_data.sheet_name not in book.sheetnames:
            raise ValueError("来源工作表已变化，请重新选择文件")
        sheet = book[input_data.sheet_name]
        if _find_header(sheet) != (input_data.header_row, input_data.sku_column):
            raise ValueError("来源表头已变化，请重新选择文件")
        is_online = metric == ONLINE_LINK_METRIC
        detail_headers = ONLINE_LINK_DETAIL_HEADERS if is_online else DETAIL_HEADERS
        detail_widths = ONLINE_LINK_DETAIL_WIDTHS if is_online else DETAIL_WIDTHS
        text_cols = ONLINE_LINK_TEXT_DETAIL_COLUMNS if is_online else TEXT_DETAIL_COLUMNS
        time_cols = ONLINE_LINK_TIME_DETAIL_COLUMNS if is_online else TIME_DETAIL_COLUMNS
        int_cols = ONLINE_LINK_INT_DETAIL_COLUMNS if is_online else INT_DETAIL_COLUMNS
        status_labels = ONLINE_LINK_STATUS_LABELS if is_online else STATUS_LABELS
        columns = _output_columns(sheet, input_data.header_row, config)
        detail = _generated_sheet(book, config["detail_kind"], config["detail_title"], sheet.title, detail_headers)
        for index, width in enumerate(detail_widths, 1):
            detail.column_dimensions[get_column_letter(index)].width = width
        detail.freeze_panes = "D2"
        skipped_by_row: dict[int, list[dict[str, Any]]] = {}
        for item in input_data.skipped_rows:
            skipped_by_row.setdefault(item["row_number"], []).append(item)
        for number in range(input_data.header_row + 1, sheet.max_row + 1):  # clear only our own columns
            for column in columns.values():
                sheet.cell(number, column).value = None
        next_row = 2
        for number in sorted(set(input_data.row_skus) | set(skipped_by_row)):
            skus = input_data.row_skus.get(number, ())
            skipped = skipped_by_row.get(number, [])
            pairs = [(sku, results[sku]) for sku in skus]
            for slot, column in columns.items():
                _fill_result_cells(sheet, number, slot, column, pairs, skipped, config, metric=metric)
            for sku, row in pairs:
                vals = _online_link_detail_values(sheet.title, number, sku, row) if is_online else _detail_values(sheet.title, number, sku, row)
                _append(detail, next_row, vals, text_cols, time_cols, int_cols)
                next_row += 1
            for item in skipped:
                blank = empty_row(item["value"], item["reason"], "not_run")
                vals = _online_link_detail_values(sheet.title, number, item["value"], blank) if is_online else _detail_values(sheet.title, number, item["value"], blank)
                _append(detail, next_row, vals, text_cols, time_cols, int_cols)
                next_row += 1
        detail.auto_filter.ref = f"A1:{get_column_letter(len(detail_headers))}{max(detail.max_row, 1)}"
        summary = _generated_sheet(book, config["summary_kind"], config["summary_title"], sheet.title)
        summary.column_dimensions["A"].width = 26
        summary.column_dimensions["B"].width = 100
        counts = {status: sum(row["status"] == status for row in results.values()) for status in status_labels}
        items = [("来源工作表", sheet.title), ("不同 SKU 数", len(results)), ("来源 SKU 行数", input_data.total_rows),
                 *((label, counts[status]) for status, label in status_labels.items()),
                 ("未查询内容数", len(input_data.skipped_rows))]
        items.extend(tuple(item) for item in metadata.get("summary_items", ()))
        for index, (label, value) in enumerate(items, 1):
            _write(summary.cell(index, 1), str(label))
            summary.cell(index, 1).font = Font(name="微软雅黑", bold=True)
            _write(summary.cell(index, 2), value if isinstance(value, (int, float)) else str(value))
            summary.cell(index, 2).alignment = Alignment(vertical="top", wrap_text=True)
        summary["A1"].comment = Comment(_marker(config["summary_kind"], sheet.title), GENERATED_AUTHOR)
        if source is not None and input_data.source_sha256 and claim._sha256(source) != input_data.source_sha256:
            raise ValueError("源工作簿在导出期间已变化，请重新选择文件")
        destination.mkdir(parents=True, exist_ok=True)
        incomplete = metadata.get("is_complete") is False or any(
            row["status"] in {"failed", "not_run", "incomplete"} for row in results.values())
        filename = (f"{stem}_{config['file_tag']}_{datetime.now().astimezone():%Y%m%d_%H%M%S}_{uuid4().hex[:8]}"
                    f"{'_结果不完整' if incomplete else ''}.xlsx")
        output_path = destination / filename
        with tempfile.NamedTemporaryFile(prefix=".erp-sku-", suffix=".xlsx", dir=destination, delete=False) as stream:
            temporary = Path(stream.name)
        book.save(temporary)
        claim._preserve_empty_strings(temporary)
        os.replace(temporary, output_path)  # atomic within the same directory; name is unique
        temporary = None
        return output_path
    finally:
        book.close()
        if temporary is not None:
            temporary.unlink(missing_ok=True)
