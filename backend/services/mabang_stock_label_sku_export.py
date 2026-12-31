"""马帮「商品自定义分类」SKU 批量导出服务。

数据源是马帮库存列表页（``stock.list`` → ``stock.getStockList``）。
支持一次登录拉取账号可见的全部商品自定义分类（``labelId``），多选后按
「一分类一个 Sheet」或「合并单表」导出 Excel，并保留 SKU 文本格式与前导零。
"""
from __future__ import annotations

import html as html_lib
import os
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.parse import urlencode, urljoin

import httpx
import openpyxl
import xlsxwriter
from bs4 import BeautifulSoup

from backend.core.mabang_client import MabangApiError, MabangClient
from backend.output_paths import default_output_directories
from backend.services.sku_inventory_query import (
    open_stock_page,
    stock_page_rows,
    stock_pagination,
)


TOOL = "mabang_stock_label_sku_export"
TITLE = "自定义分类SKU导出"
BASE_URL = "https://900853.private.mabangerp.com"
PRIVATE_BASE_URL = "https://private-amz.mabangerp.com"
STOCK_LIST_API_URL = f"{PRIVATE_BASE_URL}/index.php?mod=stock.getStockList"

# 马帮库存列表接口硬上限为 100 行/页，按更大值判停会在第 1 页截断。
MAX_ROWS_PER_PAGE = 100
MAX_PAGE_COUNT = 2000
MAX_SCAN_ATTEMPTS = 3
PAGE_REQUEST_RETRIES = 3

STATUS_LABELS: dict[str, str] = {
    "": "全部状态",
    "1": "自动创建",
    "2": "等待开发",
    "3": "正常销售",
    "4": "商品清仓",
    "5": "停止销售",
}
EXPORT_MODES: dict[str, str] = {
    "per_label_sheet": "一分类一个 Sheet",
    "single_sheet": "合并到单个 Sheet（含自定义分类列）",
}
COLUMN_MODES: dict[str, str] = {
    "sku_only": "仅库存SKU",
    "with_details": "含商品基础信息",
}

SKU_ONLY_HEADERS: tuple[str, ...] = ("库存SKU",)
DETAIL_HEADERS: tuple[str, ...] = (
    "库存SKU",
    "商品中文名称",
    "主SKU",
    "状态",
    "开发员",
    "销售员",
    "统一成本价",
    "重量(g)",
    "库存数量",
    "创建时间",
    "所属自定义分类",
)
NUMERIC_HEADERS: frozenset[str] = frozenset({"统一成本价", "重量(g)", "库存数量"})
COLUMN_WIDTHS: dict[str, int] = {
    "自定义分类": 24,
    "库存SKU": 24,
    "商品中文名称": 44,
    "主SKU": 20,
    "状态": 12,
    "开发员": 18,
    "销售员": 18,
    "统一成本价": 14,
    "重量(g)": 12,
    "库存数量": 12,
    "创建时间": 20,
    "所属自定义分类": 34,
}
SHEET_CHAR_REPLACEMENTS: dict[str, str] = {
    "\\": "＼",
    "/": "／",
    "?": "？",
    "*": "＊",
    "[": "【",
    "]": "】",
    ":": "：",
}
SUMMARY_SHEET_NAME = "汇总统计"
SINGLE_DATA_SHEET_NAME = "自定义分类SKU汇总"

ProgressCallback = Callable[[str], None]


class _LabelTotalChangedError(MabangApiError):
    """分页期间分类 SKU 总数发生变化，需要整轮重读。"""


@dataclass(frozen=True)
class StockLabelOption:
    id: str
    name: str

    def to_dict(self) -> dict[str, str]:
        return {"id": self.id, "name": self.name}


@dataclass(frozen=True)
class StockLabelSkuExportJob:
    username: str
    password: str
    label_ids: tuple[str, ...]
    output_dir: Path
    status: str = ""
    export_mode: str = "per_label_sheet"
    column_mode: str = "sku_only"
    include_summary_sheet: bool = False


@dataclass(frozen=True)
class LabelExportSummary:
    label_id: str
    label_name: str
    sheet_name: str
    sku_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "label_id": self.label_id,
            "label_name": self.label_name,
            "sheet_name": self.sheet_name,
            "sku_count": self.sku_count,
        }


@dataclass(frozen=True)
class StockLabelSkuExportResult:
    label_count: int
    total_row_count: int
    unique_sku_count: int
    output_file: Path
    output_dir: Path
    labels: tuple[LabelExportSummary, ...]
    failed_labels: tuple[dict[str, str], ...] = ()

    @property
    def is_complete(self) -> bool:
        return not self.failed_labels


def safe_text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _clean_placeholder(value: object) -> str:
    text = safe_text(value)
    return "" if text in {"--", "None"} else text


def safe_sheet_name(value: str, used_names: set[str] | None = None) -> str:
    text = safe_text(value)
    for old, new in SHEET_CHAR_REPLACEMENTS.items():
        text = text.replace(old, new)
    base = (text or "未命名")[:31].rstrip() or "未命名"
    if used_names is None:
        return base
    candidate = base
    suffix = 2
    while candidate.casefold() in {name.casefold() for name in used_names}:
        tag = f"_{suffix}"
        candidate = f"{base[: max(1, 31 - len(tag))]}{tag}"
        suffix += 1
    used_names.add(candidate)
    return candidate


def safe_file_stem(value: str) -> str:
    text = safe_text(value)
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", text).strip(" ._")
    return (text or "未命名")[:60]


def _emit(progress: ProgressCallback | None, message: str) -> None:
    if progress is not None:
        progress(message)


def _coerce_ids(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        items: Sequence[Any] = [value]
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        items = []
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = safe_text(item)
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return tuple(result)


def _coerce_bool(value: Any, *, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = safe_text(value).casefold()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    return default


def parse_stock_label_options(stock_page_html: str) -> list[StockLabelOption]:
    """从库存列表页 HTML 提取商品自定义分类（忽略排序下拉等无关 data-id）。"""
    soup = BeautifulSoup(stock_page_html or "", "html.parser")
    container = soup.find("ul", id="logistics-ul-label")
    candidates = (
        container.find_all("li", attrs={"data-id": True})
        if container is not None
        else [
            li
            for li in soup.find_all("li", attrs={"data-id": True})
            if "labelId" in safe_text(li.get("onclick"))
        ]
    )
    options: list[StockLabelOption] = []
    seen_ids: set[str] = set()
    for li in candidates:
        label_id = safe_text(li.get("data-id"))
        anchor = li.find("a")
        raw_name = anchor.get_text(" ", strip=True) if anchor is not None else li.get_text(" ", strip=True)
        name = re.sub(r"\s+", " ", html_lib.unescape(raw_name)).strip()
        if not label_id or label_id in {"0", "-1"} or not name or label_id in seen_ids:
            continue
        if name in {"全部", "分类未设置"}:
            continue
        seen_ids.add(label_id)
        options.append(StockLabelOption(id=label_id, name=name))
    if not options:
        raise MabangApiError("未获取到商品自定义分类，请确认当前账号拥有库存商品列表权限后重试")
    return options


def fetch_stock_label_options(username: str, password: str) -> list[StockLabelOption]:
    if not safe_text(username) or not safe_text(password):
        raise ValueError("请先绑定并选择马帮账号")
    with MabangClient(BASE_URL, timeout_seconds=120, verify_ssl=False) as client:
        client.login(username, password)
        _, stock_page_html = open_stock_page(client)
    return parse_stock_label_options(stock_page_html)


def validate_export_payload(payload: dict[str, Any] | None) -> StockLabelSkuExportJob:
    data = dict(payload or {})
    username = safe_text(data.get("username"))
    password = safe_text(data.get("password"))
    label_ids = _coerce_ids(data.get("label_ids"))
    status = safe_text(data.get("status"))
    export_mode = safe_text(data.get("export_mode")) or "per_label_sheet"
    column_mode = safe_text(data.get("column_mode")) or "sku_only"
    include_summary_sheet = _coerce_bool(data.get("include_summary_sheet"), default=False)
    output_dir_text = safe_text(
        data.get("output_dir") or default_output_directories(TOOL)["output_dir"]
    )

    if not username:
        raise ValueError("请输入马帮账号")
    if not password:
        raise ValueError("请输入马帮密码")
    if not label_ids:
        raise ValueError("请至少选择一个商品自定义分类")
    if status not in STATUS_LABELS:
        raise ValueError("不支持的商品状态筛选")
    if export_mode not in EXPORT_MODES:
        raise ValueError("不支持的导出分表方式")
    if column_mode not in COLUMN_MODES:
        raise ValueError("不支持的导出列模式")
    if not output_dir_text:
        raise ValueError("请选择输出目录")
    output_dir = Path(output_dir_text).expanduser()
    if not output_dir.is_absolute():
        raise ValueError("请选择完整的输出目录")

    return StockLabelSkuExportJob(
        username=username,
        password=password,
        label_ids=label_ids,
        output_dir=output_dir,
        status=status,
        export_mode=export_mode,
        column_mode=column_mode,
        include_summary_sheet=include_summary_sheet,
    )


def build_stock_label_query_payload(
    *,
    label_id: str,
    status: str = "",
    page: int = 1,
    rows_per_page: int = MAX_ROWS_PER_PAGE,
) -> list[tuple[str, str]]:
    clamped_rows = max(1, min(int(rows_per_page), MAX_ROWS_PER_PAGE))
    return [
        ("searchKey", "Stock_stockSku"),
        ("operate", "likeStart"),
        ("orderBys[]", ""),
        ("Stock_stockSku", ""),
        ("Stock_nameCN", ""),
        ("Stock_nameEN", ""),
        ("Stock_defaultRetailNameCn", ""),
        ("StockPlus_financial", ""),
        ("search-content", "库存SKU"),
        ("searchValue", ""),
        ("status", status),
        ("parentCategoryId", ""),
        ("categoryId", ""),
        ("third_category_id", ""),
        ("parentBrandId", ""),
        ("list-brandId", ""),
        ("labelId", label_id),
        ("buyerId", ""),
        ("developerIdM", ""),
        ("dev_assistant", ""),
        ("artDesignerId", ""),
        ("salesId", ""),
        ("defaultStockWarehouseDetailId", ""),
        ("livenessType", ""),
        ("isNewType", ""),
        ("stock_type", ""),
        ("isMachining", ""),
        ("showstart", "1"),
        ("isCloud", ""),
        ("isGift", ""),
        ("exceptionDeclaration", ""),
        ("singleWarehouseType", ""),
        ("isGoogsExpireManageSearch", ""),
        ("page", str(max(1, int(page)))),
        ("rowsPerPage", str(clamped_rows)),
        ("stockOrderby", ""),
        ("warehouseIdArr", ""),
        ("warehouseIdStr", ""),
        ("warehouseMold", "all"),
        ("isBatchSearch", "0"),
    ]


def _extract_stock_row(row: dict[str, Any], *, page: int, label_name: str) -> dict[str, str]:
    sku = safe_text(row.get("stockSku"))
    if not sku:
        raise MabangApiError(f"自定义分类 [{label_name}] 第 {page} 页存在缺少 stockSku 的记录")
    raw_status = safe_text(row.get("status"))
    status_text = _clean_placeholder(row.get("statusText")) or STATUS_LABELS.get(raw_status, raw_status)
    return {
        "库存SKU": sku,
        "商品中文名称": _clean_placeholder(row.get("nameCN")),
        "主SKU": _clean_placeholder(row.get("salesSkuNew")),
        "状态": status_text,
        "开发员": _clean_placeholder(row.get("developerIdText")),
        "销售员": _clean_placeholder(row.get("salesIdText")),
        "统一成本价": _clean_placeholder(row.get("defaultCost")),
        "重量(g)": _clean_placeholder(row.get("weight")),
        "库存数量": _clean_placeholder(row.get("stockQuantity")),
        "创建时间": _clean_placeholder(row.get("timeCreated")),
        "所属自定义分类": _clean_placeholder(row.get("labelName")),
    }


def _request_label_page(
    client: MabangClient,
    *,
    referer: str,
    label: StockLabelOption,
    status: str,
    page: int,
) -> tuple[dict[str, Any], str]:
    current_referer = referer
    request_url = urljoin(current_referer, STOCK_LIST_API_URL)
    payload_pairs = build_stock_label_query_payload(
        label_id=label.id,
        status=status,
        page=page,
        rows_per_page=MAX_ROWS_PER_PAGE,
    )
    last_error: Exception | None = None
    for attempt in range(1, PAGE_REQUEST_RETRIES + 1):
        try:
            response = client.client.post(
                request_url,
                content=urlencode(payload_pairs, doseq=True),
                headers={
                    "Referer": current_referer,
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
            response.raise_for_status()
            try:
                data = response.json()
            except ValueError as exc:
                raise MabangApiError(
                    f"自定义分类 [{label.name}] 第 {page} 页返回非 JSON，可能登录已失效"
                ) from exc
            if not isinstance(data, dict):
                raise MabangApiError(f"自定义分类 [{label.name}] 第 {page} 页返回结构无效")
            if data.get("success") is not True:
                raise MabangApiError(f"自定义分类 [{label.name}] 第 {page} 页接口查询失败")
            return data, current_referer
        except (httpx.HTTPError, MabangApiError) as exc:
            last_error = exc
            if attempt >= PAGE_REQUEST_RETRIES:
                break
            time.sleep(min(float(attempt), 3.0))
            try:
                current_referer, _ = open_stock_page(client)
                request_url = urljoin(current_referer, STOCK_LIST_API_URL)
            except Exception:
                pass
    raise MabangApiError(
        f"自定义分类 [{label.name}] 第 {page} 页请求失败: {last_error}"
    ) from last_error


def _collect_label_rows_once(
    client: MabangClient,
    *,
    referer: str,
    label: StockLabelOption,
    status: str,
    progress: ProgressCallback | None = None,
    label_prefix: str = "",
) -> tuple[list[dict[str, str]], str]:
    current_referer = referer
    collected: list[dict[str, str]] = []
    seen_skus: set[str] = set()
    expected_total: int | None = None

    for page in range(1, MAX_PAGE_COUNT + 1):
        data, current_referer = _request_label_page(
            client,
            referer=current_referer,
            label=label,
            status=status,
            page=page,
        )
        rows = stock_page_rows(data, page)
        _, total_pages, page_total = stock_pagination(data)
        if page_total is not None:
            if expected_total is not None and page_total != expected_total:
                raise _LabelTotalChangedError(
                    f"自定义分类 [{label.name}] 分页期间总数变化（{expected_total} -> {page_total}）"
                )
            expected_total = page_total
            if expected_total == 0:
                _emit(progress, f"{label_prefix}{label.name}: 共 0 条 SKU")
                return [], current_referer

        prev_count = len(collected)
        for row in rows:
            extracted = _extract_stock_row(row, page=page, label_name=label.name)
            sku = extracted["库存SKU"]
            if sku not in seen_skus:
                seen_skus.add(sku)
                collected.append(extracted)

        if rows and len(collected) == prev_count:
            raise MabangApiError(
                f"自定义分类 [{label.name}] 第 {page} 页分页未前进，拒绝交付不完整结果"
            )

        is_last = (
            (expected_total is not None and len(collected) >= expected_total)
            or not rows
            or len(rows) < MAX_ROWS_PER_PAGE
        )
        if page == 1 or page % 5 == 0 or is_last:
            page_desc = f"{page}/{total_pages}" if total_pages else str(page)
            total_desc = f"/{expected_total}" if expected_total is not None else ""
            _emit(
                progress,
                f"{label_prefix}{label.name}: 第 {page_desc} 页，已采集 {len(collected)}{total_desc} 条 SKU",
            )

        if expected_total is not None:
            if len(collected) > expected_total:
                raise MabangApiError(
                    f"自定义分类 [{label.name}] 采集行数({len(collected)})超过页面总数({expected_total})"
                )
            if len(collected) == expected_total:
                return collected, current_referer

        if not rows or len(rows) < MAX_ROWS_PER_PAGE:
            if expected_total is not None and len(collected) != expected_total:
                raise MabangApiError(
                    f"自定义分类 [{label.name}] 分页提前结束（已采集 {len(collected)} / 预期 {expected_total}）"
                )
            return collected, current_referer

    raise MabangApiError(f"自定义分类 [{label.name}] 超过 {MAX_PAGE_COUNT} 页上限，已中止")


def collect_label_rows(
    client: MabangClient,
    *,
    referer: str,
    label: StockLabelOption,
    status: str = "",
    progress: ProgressCallback | None = None,
    label_prefix: str = "",
) -> tuple[list[dict[str, str]], str]:
    """带总数变更保护的严格分页采集。"""
    current_referer = referer
    for attempt in range(1, MAX_SCAN_ATTEMPTS + 1):
        try:
            return _collect_label_rows_once(
                client,
                referer=current_referer,
                label=label,
                status=status,
                progress=progress,
                label_prefix=label_prefix,
            )
        except _LabelTotalChangedError as exc:
            if attempt >= MAX_SCAN_ATTEMPTS:
                raise MabangApiError(
                    f"{exc}；已连续重试 {MAX_SCAN_ATTEMPTS} 轮仍未稳定，拒绝交付不完整结果"
                ) from exc
            _emit(progress, f"{label_prefix}{exc}，丢弃本轮结果并重读（第 {attempt + 1}/{MAX_SCAN_ATTEMPTS} 轮）")
            time.sleep(min(float(attempt), 3.0))
    raise AssertionError("unreachable label scan retry state")


def _active_headers(export_mode: str, column_mode: str) -> tuple[str, ...]:
    base = DETAIL_HEADERS if column_mode == "with_details" else SKU_ONLY_HEADERS
    if export_mode == "single_sheet":
        return ("自定义分类", *base)
    return base


def _write_cell(
    worksheet: Any,
    row_idx: int,
    col_idx: int,
    header: str,
    value: str,
    text_format: Any,
) -> None:
    if header in NUMERIC_HEADERS:
        cleaned = value.replace(",", "").strip()
        if cleaned and re.fullmatch(r"-?\d+(?:\.\d+)?", cleaned):
            number: int | float = float(cleaned) if "." in cleaned else int(cleaned)
            worksheet.write_number(row_idx, col_idx, number)
            return
    worksheet.write_string(row_idx, col_idx, value, text_format)


def build_workbook(
    *,
    output_path: Path,
    job: StockLabelSkuExportJob,
    exported: Sequence[tuple[StockLabelOption, list[dict[str, str]]]],
    failed: Sequence[dict[str, str]] = (),
) -> tuple[tuple[LabelExportSummary, ...], int, int]:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_name(f".{output_path.stem}.{uuid.uuid4().hex}.tmp.xlsx")
    headers = _active_headers(job.export_mode, job.column_mode)

    used_sheet_names: set[str] = set()
    summary_sheet_title = (
        safe_sheet_name(SUMMARY_SHEET_NAME, used_sheet_names)
        if job.include_summary_sheet
        else ""
    )
    single_sheet_title = (
        safe_sheet_name(SINGLE_DATA_SHEET_NAME, used_sheet_names)
        if job.export_mode == "single_sheet"
        else ""
    )

    label_summaries: list[LabelExportSummary] = []
    for option, rows in exported:
        sheet_title = (
            single_sheet_title
            if job.export_mode == "single_sheet"
            else safe_sheet_name(option.name, used_sheet_names)
        )
        label_summaries.append(
            LabelExportSummary(
                label_id=option.id,
                label_name=option.name,
                sheet_name=sheet_title,
                sku_count=len(rows),
            )
        )

    total_rows = sum(item.sku_count for item in label_summaries)
    unique_skus = {row["库存SKU"] for _, rows in exported for row in rows}
    unique_count = len(unique_skus)

    expected_sheets: list[tuple[str, tuple[str, ...], int]] = []
    try:
        workbook = xlsxwriter.Workbook(
            str(tmp_path),
            {
                "constant_memory": True,
                "strings_to_numbers": False,
                "strings_to_formulas": False,
                "strings_to_urls": False,
            },
        )
        header_fmt = workbook.add_format(
            {"bold": True, "bg_color": "#D9E1F2", "border": 1, "align": "left", "valign": "vcenter"}
        )
        text_fmt = workbook.add_format({"num_format": "@"})

        if job.include_summary_sheet:
            summary_headers = ("序号", "自定义分类", "分类ID", "工作表名称", "SKU数量")
            ws_summary = workbook.add_worksheet(summary_sheet_title)
            ws_summary.freeze_panes(1, 0)
            ws_summary.write_row(0, 0, summary_headers, header_fmt)
            row_cursor = 1
            for index, item in enumerate(label_summaries, start=1):
                ws_summary.write_number(row_cursor, 0, index)
                ws_summary.write_string(row_cursor, 1, item.label_name, text_fmt)
                ws_summary.write_string(row_cursor, 2, item.label_id, text_fmt)
                ws_summary.write_string(row_cursor, 3, item.sheet_name, text_fmt)
                ws_summary.write_number(row_cursor, 4, item.sku_count)
                row_cursor += 1
            ws_summary.write_string(row_cursor, 0, "合计", text_fmt)
            ws_summary.write_string(row_cursor, 1, f"{len(label_summaries)} 个分类（跨分类去重 {unique_count}）", text_fmt)
            ws_summary.write_string(row_cursor, 2, "", text_fmt)
            ws_summary.write_string(
                row_cursor,
                3,
                f"状态：{STATUS_LABELS.get(job.status, job.status)}",
                text_fmt,
            )
            ws_summary.write_number(row_cursor, 4, total_rows)
            row_cursor += 1
            for failed_item in failed:
                ws_summary.write_string(row_cursor, 0, "失败", text_fmt)
                ws_summary.write_string(row_cursor, 1, failed_item.get("label_name", ""), text_fmt)
                ws_summary.write_string(row_cursor, 2, failed_item.get("label_id", ""), text_fmt)
                ws_summary.write_string(row_cursor, 3, failed_item.get("error", ""), text_fmt)
                ws_summary.write_number(row_cursor, 4, 0)
                row_cursor += 1
            for col_idx, width in enumerate((8, 30, 14, 30, 14)):
                ws_summary.set_column(col_idx, col_idx, width)
            expected_sheets.append((summary_sheet_title, summary_headers, row_cursor - 1))

        if job.export_mode == "single_sheet":
            ws = workbook.add_worksheet(single_sheet_title)
            ws.freeze_panes(1, 0)
            ws.write_row(0, 0, headers, header_fmt)
            for col_idx, header in enumerate(headers):
                ws.set_column(col_idx, col_idx, COLUMN_WIDTHS.get(header, 18))
            row_cursor = 1
            for option, rows in exported:
                for row in rows:
                    for col_idx, header in enumerate(headers):
                        value = option.name if header == "自定义分类" else row.get(header, "")
                        _write_cell(ws, row_cursor, col_idx, header, value, text_fmt)
                    row_cursor += 1
            expected_sheets.append((single_sheet_title, headers, row_cursor - 1))
        else:
            for item, (_, rows) in zip(label_summaries, exported):
                ws = workbook.add_worksheet(item.sheet_name)
                ws.freeze_panes(1, 0)
                ws.write_row(0, 0, headers, header_fmt)
                for col_idx, header in enumerate(headers):
                    ws.set_column(col_idx, col_idx, COLUMN_WIDTHS.get(header, 18))
                for row_idx, row in enumerate(rows, start=1):
                    for col_idx, header in enumerate(headers):
                        _write_cell(ws, row_idx, col_idx, header, row.get(header, ""), text_fmt)
                expected_sheets.append((item.sheet_name, headers, len(rows)))

        workbook.close()
        _verify_workbook(tmp_path, expected_sheets)
        os.replace(tmp_path, output_path)
    finally:
        tmp_path.unlink(missing_ok=True)

    return tuple(label_summaries), total_rows, unique_count


def _verify_workbook(
    path: Path,
    expected_sheets: Sequence[tuple[str, tuple[str, ...], int]],
) -> None:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        expected_names = [name for name, _, _ in expected_sheets]
        if wb.sheetnames != expected_names:
            raise MabangApiError(
                f"输出工作簿工作表校验失败: expected={expected_names}, actual={wb.sheetnames}"
            )
        for sheet_name, expected_header, expected_rows in expected_sheets:
            ws = wb[sheet_name]
            iterator = ws.iter_rows(values_only=True)
            header_row = tuple("" if cell is None else str(cell) for cell in next(iterator, ()))
            if header_row != expected_header:
                raise MabangApiError(f"工作表 [{sheet_name}] 表头校验失败")
            actual_rows = sum(1 for _ in iterator)
            if actual_rows != expected_rows:
                raise MabangApiError(
                    f"工作表 [{sheet_name}] 行数校验失败: expected={expected_rows}, actual={actual_rows}"
                )
    finally:
        wb.close()


def _resolve_output_filename(options: Sequence[StockLabelOption], stamp: str) -> str:
    if len(options) == 1:
        return f"自定义分类SKU_{safe_file_stem(options[0].name)}_{stamp}.xlsx"
    return f"自定义分类SKU导出_{len(options)}个分类_{stamp}.xlsx"


def run_stock_label_sku_export(
    job: StockLabelSkuExportJob,
    progress: ProgressCallback | None = None,
) -> StockLabelSkuExportResult:
    job.output_dir.mkdir(parents=True, exist_ok=True)
    _emit(progress, f"输出目录: {job.output_dir}")
    _emit(
        progress,
        f"导出设置: 状态={STATUS_LABELS[job.status]} · 分表={EXPORT_MODES[job.export_mode]} · 字段={COLUMN_MODES[job.column_mode]}",
    )

    with MabangClient(BASE_URL, timeout_seconds=180, verify_ssl=False) as client:
        _emit(progress, "正在登录马帮并加载商品自定义分类目录…")
        client.login(job.username, job.password)
        referer, stock_page_html = open_stock_page(client)
        all_labels = parse_stock_label_options(stock_page_html)
        label_map = {item.id: item for item in all_labels}

        missing = [label_id for label_id in job.label_ids if label_id not in label_map]
        if missing:
            raise MabangApiError(
                f"所选自定义分类不存在或当前账号不可见，请重新加载分类列表（ID: {', '.join(missing[:5])}）"
            )
        selected = [label_map[label_id] for label_id in job.label_ids]
        _emit(progress, f"已确认 {len(selected)} 个商品自定义分类，开始逐分类采集 SKU…")

        exported: list[tuple[StockLabelOption, list[dict[str, str]]]] = []
        failed: list[dict[str, str]] = []
        for index, option in enumerate(selected, start=1):
            prefix = f"[{index}/{len(selected)}] "
            try:
                rows, referer = collect_label_rows(
                    client,
                    referer=referer,
                    label=option,
                    status=job.status,
                    progress=progress,
                    label_prefix=prefix,
                )
                exported.append((option, rows))
            except Exception as exc:  # noqa: BLE001 - 单分类失败不中断其余分类
                failed.append({"label_id": option.id, "label_name": option.name, "error": str(exc)})
                _emit(progress, f"{prefix}{option.name} 采集失败，已跳过（{exc}）")

    if not exported:
        raise MabangApiError("全部所选自定义分类均导出失败，请检查账号权限或网络状态后重试")

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_file = job.output_dir / _resolve_output_filename([opt for opt, _ in exported], stamp)
    _emit(progress, "正在写入并回读校验 Excel 工作簿…")
    summaries, total_rows, unique_count = build_workbook(
        output_path=output_file,
        job=job,
        exported=exported,
        failed=failed,
    )
    _emit(
        progress,
        f"导出完成并校验通过: {output_file}（{len(summaries)} 个分类，共 {total_rows} 行，跨分类去重 {unique_count} 个 SKU）",
    )
    return StockLabelSkuExportResult(
        label_count=len(summaries),
        total_row_count=total_rows,
        unique_sku_count=unique_count,
        output_file=output_file,
        output_dir=job.output_dir,
        labels=summaries,
        failed_labels=tuple(failed),
    )
