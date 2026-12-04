"""马帮订单号批量查询订单重量与物流渠道。

复用马帮「订单管理 -> 全部订单 -> 批量查询(按订单编号)」HTTP 接口（``mod=order.oTc``），
每批最多 2000 个订单号自动分批查询，支持粘贴最多 10,000 个订单号或文件导入（最多 50,000 个），
输出订单重量与物流渠道等 11 个字段（不含商品重量）及未查询到订单清单。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable, Mapping, Sequence

import xlsxwriter
from bs4 import BeautifulSoup

from backend.config_store import ensure_output_directory
from backend.core import mabang_order_client as order_client
from backend.core.mabang_client import MabangApiError, MabangClient
from backend.services.mabang_order_sku_export import (
    MABANG_BASE_URL,
    STATUS_TEXT_MAP,
    _chunked,
    _datetime_text,
    _emit,
    _is_header_text,
    _looks_like_order_number,
    _normalize_cell,
    _safe_text,
    _split_multi_value,
    parse_order_number_file,
)


ProgressCallback = Callable[[str], None]

TOOL = "mabang_order_logistics_query"
TITLE = "订单重量与物流渠道查询"
MAX_ORDERS_PER_BATCH = 2000
MAX_PASTE_ORDER_COUNT = 10_000
MAX_FILE_ORDER_COUNT = 50_000
DEFAULT_ROWS_PER_PAGE = 500
DEFAULT_MAX_PAGES_PER_BATCH = 100
DEFAULT_STEP_RETRIES = 3
OUTPUT_FILENAME_PREFIX = "马帮订单重量与物流查询"

HEADERS: tuple[str, ...] = (
    "订单编号",
    "店铺名",
    "平台",
    "订单重量(g)",
    "物流渠道",
    "物流公司",
    "买家自选物流",
    "货运单号",
    "发货仓库",
    "发货时间",
    "订单状态",
)

_CHANNEL_COMPANY_RE = re.compile(r"^(.*?)【([^【】]+)】\s*$")


@dataclass(frozen=True, slots=True)
class OrderLogisticsQueryJob:
    username: str
    password: str
    order_numbers: tuple[str, ...]
    output_dir: Path
    include_not_found: bool = True
    base_url: str = MABANG_BASE_URL
    rows_per_page: int = DEFAULT_ROWS_PER_PAGE
    step_retries: int = DEFAULT_STEP_RETRIES
    input_mode: str = "paste"


@dataclass(frozen=True, slots=True)
class OrderLogisticsRow:
    order_no: str
    mabang_order_id: str
    shop: str
    platform: str
    order_weight: str
    logistics_channel: str
    logistics_company: str
    shipping_service: str
    track_number: str
    warehouse: str
    ship_time: str
    order_status: str


@dataclass(frozen=True, slots=True)
class OrderLogisticsQueryResult:
    output_file: Path
    output_dir: Path
    input_order_count: int
    matched_order_count: int
    not_found_orders: tuple[str, ...]
    rows: tuple[OrderLogisticsRow, ...]
    preview_rows: tuple[dict[str, Any], ...]


def _clean_field(value: Any) -> str:
    text = _normalize_cell(value)
    return "" if text in {"", "--"} else " ".join(text.split())


def _format_weight(value: Any) -> str:
    text = _clean_field(value).replace(",", "")
    if not text:
        return ""
    try:
        number = float(text)
    except ValueError:
        return text
    if not math.isfinite(number):
        return ""
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    return ("%.4f" % number).rstrip("0").rstrip(".")


def _weight_number(value: str) -> float | None:
    if not value:
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def parse_pasted_order_numbers(raw_text: str) -> tuple[tuple[str, ...], int, int]:
    """解析粘贴文本中的订单编号，去重保序并统计重复与无效项。"""
    seen: dict[str, None] = {}
    duplicate_count = 0
    invalid_count = 0
    for line in str(raw_text or "").splitlines():
        normalized = _normalize_cell(line)
        if not normalized or _is_header_text(normalized):
            continue
        for item in _split_multi_value(normalized):
            if _is_header_text(item):
                continue
            if not _looks_like_order_number(item):
                invalid_count += 1
                continue
            if item in seen:
                duplicate_count += 1
                continue
            seen[item] = None
    return tuple(seen.keys()), duplicate_count, invalid_count


def validate_order_logistics_payload(payload: dict[str, Any]) -> OrderLogisticsQueryJob:
    username = _safe_text(payload.get("username"))
    password = str(payload.get("password") or "")
    if not username or not password:
        raise ValueError("请先绑定并选择马帮账号")

    source_file = _safe_text(payload.get("source_file"))
    raw_text = str(payload.get("order_text") or "")

    if source_file:
        preview = parse_order_number_file(source_file)
        numbers = preview.numbers
        input_mode = "file"
        if not numbers:
            raise ValueError("没有解析到有效订单编号，请检查文件内容")
        if len(numbers) > MAX_FILE_ORDER_COUNT:
            raise ValueError(
                f"文件导入单次最多支持 {MAX_FILE_ORDER_COUNT} 个订单编号，当前 {len(numbers)} 个，请拆分后重试"
            )
    elif raw_text.strip():
        numbers, _, _ = parse_pasted_order_numbers(raw_text)
        input_mode = "paste"
        if not numbers:
            raise ValueError("没有解析到有效订单编号，请检查粘贴内容")
        if len(numbers) > MAX_PASTE_ORDER_COUNT:
            raise ValueError(
                f"粘贴输入最多支持 {MAX_PASTE_ORDER_COUNT} 个订单编号，当前共 {len(numbers)} 个，请分批查询或改用文件导入"
            )
    else:
        raise ValueError("请粘贴订单编号，或上传订单编号文件")

    raw_output_dir = _safe_text(payload.get("output_dir"))
    if not raw_output_dir:
        raise ValueError("请选择输出目录")
    output_dir = ensure_output_directory(raw_output_dir)

    return OrderLogisticsQueryJob(
        username=username,
        password=password,
        order_numbers=numbers,
        output_dir=output_dir,
        include_not_found=bool(payload.get("include_not_found", True)),
        base_url=_safe_text(payload.get("base_url")) or MABANG_BASE_URL,
        input_mode=input_mode,
    )


def _find_logistics_html(raw: Mapping[str, Any]) -> str:
    primary = raw.get("cansend1logisticsHtml")
    if isinstance(primary, str) and primary.strip():
        return primary
    for key, value in raw.items():
        if key.lower().endswith("logisticshtml") and isinstance(value, str) and value.strip():
            return value
    return ""


def parse_logistics_html(raw: Mapping[str, Any]) -> tuple[str, str, str]:
    """从马帮订单行解析 (物流渠道, 物流公司, 货运单号)。"""
    html = _find_logistics_html(raw)
    channel = ""
    company = ""
    html_track = ""
    if html:
        soup = BeautifulSoup(html, "html.parser")
        channel_node = soup.select_one(".logisticsChannelText")
        if channel_node is not None:
            raw_channel = _clean_field(channel_node.get("title") or channel_node.get_text(" ", strip=True))
            if raw_channel:
                match = _CHANNEL_COMPANY_RE.match(raw_channel)
                if match:
                    channel = _clean_field(match.group(1))
                    company = _clean_field(match.group(2))
                else:
                    channel = raw_channel
        track_node = soup.select_one("a[data-field='trackNumber']")
        if track_node is not None:
            html_track = _clean_field(track_node.get_text(" ", strip=True))

    if not channel:
        channel = _clean_field(raw.get("logisticsChannel") or raw.get("myLogisticsChannelName"))
    if not company:
        company = _clean_field(raw.get("logisticsCompany") or raw.get("logisticsName"))
    track_number = _clean_field(raw.get("trackNumber")) or html_track
    return channel, company, track_number


def _extract_order_status(raw: Mapping[str, Any]) -> str:
    status_text = _clean_field(raw.get("showOrderStatusText"))
    if status_text:
        return status_text
    status_html = _safe_text(raw.get("order_status_image_html"))
    if status_html:
        text = _clean_field(BeautifulSoup(status_html, "html.parser").get_text(" ", strip=True))
        if text:
            return text
    status_code = _clean_field(raw.get("orderStatus"))
    if status_code:
        return STATUS_TEXT_MAP.get(status_code, status_code)
    return _clean_field(raw.get("platform_order_status"))


def order_row_from_raw(raw: Mapping[str, Any]) -> OrderLogisticsRow:
    logistics_channel, logistics_company, track_number = parse_logistics_html(raw)
    ship_time = _datetime_text(raw.get("expressTime") or raw.get("deliver_real_time") or raw.get("orderDeliverTime"))
    return OrderLogisticsRow(
        order_no=_clean_field(raw.get("platformOrderId")),
        mabang_order_id=_clean_field(raw.get("id") or raw.get("orderId")),
        shop=_clean_field(raw.get("shopIdText") or raw.get("shopName")),
        platform=_clean_field(raw.get("platformIdText") or raw.get("platformName")),
        order_weight=_format_weight(raw.get("orderWeight")),
        logistics_channel=logistics_channel,
        logistics_company=logistics_company,
        shipping_service=_clean_field(raw.get("shippingService")),
        track_number=track_number,
        warehouse=_clean_field(raw.get("shippingWarehouse")),
        ship_time=ship_time,
        order_status=_extract_order_status(raw),
    )


def _row_dedupe_key(row: OrderLogisticsRow) -> str:
    if row.mabang_order_id:
        return f"id:{row.mabang_order_id}"
    return f"fallback:{row.order_no}|{row.shop}|{row.track_number}"


def _batch_search_orders(
    client: MabangClient,
    numbers: Sequence[str],
    *,
    rows_per_page: int = DEFAULT_ROWS_PER_PAGE,
    retries: int = DEFAULT_STEP_RETRIES,
    progress: ProgressCallback | None = None,
) -> tuple[list[OrderLogisticsRow], list[str]]:
    """按订单编号批量查询（<=2000 单/批），正确处理马帮总记录数语义的分页。"""
    client.client.cookies.set("order_rows_per_page_data_cookie", str(rows_per_page))
    matched: list[OrderLogisticsRow] = []
    seen_keys: set[str] = set()
    not_found: list[str] = []
    seen_not_found: set[str] = set()
    page = 1

    while page <= DEFAULT_MAX_PAGES_PER_BATCH:
        payload: dict[str, Any] = order_client._build_order_payload_base(client, rows_per_page=rows_per_page, page=page)
        payload.update(
            {
                "platformTracknumberSearchInput": "platformOrderId",
                "platformTracknumberSearchtextarea": "\n".join(numbers),
                "orderCursorMode": "1",
            }
        )
        data = order_client._request_order_json(
            client,
            order_client.ORDER_QUERY_PATH,
            payload=payload,
            retries=retries,
            error_prefix="批量查询订单物流与重量",
        )
        raw_rows = data.get("orderDataList") or []
        if not isinstance(raw_rows, list):
            raise MabangApiError("马帮订单查询返回格式异常")

        for item in data.get("notFoundPlatformOrderIds") or []:
            text = _safe_text(item)
            if text and text not in seen_not_found:
                seen_not_found.add(text)
                not_found.append(text)

        if not raw_rows:
            break

        new_in_page = 0
        for raw in raw_rows:
            if not isinstance(raw, dict):
                continue
            row = order_row_from_raw(raw)
            key = _row_dedupe_key(row)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            matched.append(row)
            new_in_page += 1

        if new_in_page == 0:
            break

        # 马帮的 pageCount 字段表示记录总数（“共 N 条”），而不是总页数。
        try:
            total_records = int(data.get("pageCount") or 0)
        except (TypeError, ValueError):
            total_records = 0
        try:
            actual_size = int(data.get("rowsPerPage") or rows_per_page)
        except (TypeError, ValueError):
            actual_size = rows_per_page
        has_more = bool(data.get("hasMore"))

        if total_records > 0 and len(seen_keys) >= total_records:
            break
        if len(raw_rows) < max(1, actual_size) and not has_more:
            break
        page += 1

    _emit(progress, f"批次分页完成：共 {page} 页，命中 {len(matched)} 条订单记录")
    return matched, not_found


def _row_to_dict(row: OrderLogisticsRow) -> dict[str, str]:
    return {
        "order_no": row.order_no,
        "shop": row.shop,
        "platform": row.platform,
        "order_weight": row.order_weight,
        "logistics_channel": row.logistics_channel,
        "logistics_company": row.logistics_company,
        "shipping_service": row.shipping_service,
        "track_number": row.track_number,
        "warehouse": row.warehouse,
        "ship_time": row.ship_time,
        "order_status": row.order_status,
    }


def build_workbook(
    *,
    rows: Sequence[OrderLogisticsRow],
    not_found: Sequence[str],
    job: OrderLogisticsQueryJob,
    output_file: Path,
) -> None:
    """使用 xlsxwriter 生成结果工作簿，订单号和运单号强制文本写入防精度丢失。"""
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output_file.parent, prefix=".mabang-logistics-") as temp_dir:
        temp_file = Path(temp_dir) / output_file.name
        options = {
            "tmpdir": temp_dir,
            "strings_to_formulas": False,
            "strings_to_urls": False,
        }
        with xlsxwriter.Workbook(str(temp_file), options) as book:
            book.set_properties({"title": TITLE, "author": "HQYL Automation"})
            header_fmt = book.add_format(
                {"bold": True, "font_color": "#FFFFFF", "bg_color": "#1F4E79", "align": "center", "valign": "vcenter", "border": 1}
            )
            text_fmt = book.add_format({"valign": "vcenter", "border": 1})
            num_fmt = book.add_format({"valign": "vcenter", "align": "right", "border": 1})

            sheet = book.add_worksheet("订单重量与物流")
            widths = (24, 30, 14, 14, 34, 18, 18, 24, 12, 20, 14)
            for col_idx, width in enumerate(widths):
                sheet.set_column(col_idx, col_idx, width)
            sheet.freeze_panes(1, 1)
            sheet.write_row(0, 0, HEADERS, header_fmt)

            for row_idx, row in enumerate(rows, start=1):
                sheet.write_string(row_idx, 0, row.order_no, text_fmt)
                sheet.write_string(row_idx, 1, row.shop, text_fmt)
                sheet.write_string(row_idx, 2, row.platform, text_fmt)
                weight_num = _weight_number(row.order_weight)
                if weight_num is not None:
                    sheet.write_number(row_idx, 3, weight_num, num_fmt)
                else:
                    sheet.write_string(row_idx, 3, row.order_weight, text_fmt)
                sheet.write_string(row_idx, 4, row.logistics_channel, text_fmt)
                sheet.write_string(row_idx, 5, row.logistics_company, text_fmt)
                sheet.write_string(row_idx, 6, row.shipping_service, text_fmt)
                sheet.write_string(row_idx, 7, row.track_number, text_fmt)
                sheet.write_string(row_idx, 8, row.warehouse, text_fmt)
                sheet.write_string(row_idx, 9, row.ship_time, text_fmt)
                sheet.write_string(row_idx, 10, row.order_status, text_fmt)

            if rows:
                sheet.autofilter(0, 0, len(rows), len(HEADERS) - 1)

            if job.include_not_found:
                missing_sheet = book.add_worksheet("未查询到订单")
                missing_sheet.set_column(0, 0, 26)
                missing_sheet.set_column(1, 1, 28)
                missing_sheet.freeze_panes(1, 0)
                missing_sheet.write_row(0, 0, ("订单编号", "说明"), header_fmt)
                for row_idx, order_no in enumerate(not_found, start=1):
                    missing_sheet.write_string(row_idx, 0, order_no, text_fmt)
                    missing_sheet.write_string(row_idx, 1, "马帮未检索到该订单编号", text_fmt)
                if not_found:
                    missing_sheet.autofilter(0, 0, len(not_found), 1)

        temp_file.replace(output_file)


def run_mabang_order_logistics_query(
    job: OrderLogisticsQueryJob,
    progress: ProgressCallback | None = None,
) -> OrderLogisticsQueryResult:
    total = len(job.order_numbers)
    batches = _chunked(list(job.order_numbers), MAX_ORDERS_PER_BATCH)
    _emit(progress, f"待查询订单编号 {total} 个，分 {len(batches)} 批（每批最多 {MAX_ORDERS_PER_BATCH} 个）")

    matched_by_key: dict[str, OrderLogisticsRow] = {}
    api_not_found: set[str] = set()

    with MabangClient(job.base_url, timeout_seconds=300, verify_ssl=False) as client:
        _emit(progress, "正在登录马帮 ERP")
        client.login(job.username, job.password)
        order_client._parse_order_context(client, order_client._get_order_page_html(client))
        _emit(progress, "登录成功，开始批量查询订单重量与物流渠道")

        for index, chunk in enumerate(batches, start=1):
            _emit(progress, f"第 {index}/{len(batches)} 批：查询 {len(chunk)} 个订单编号")
            rows, missing = _batch_search_orders(
                client,
                chunk,
                rows_per_page=job.rows_per_page,
                retries=job.step_retries,
                progress=progress,
            )
            for row in rows:
                matched_by_key.setdefault(_row_dedupe_key(row), row)
            api_not_found.update(missing)
            _emit(progress, f"第 {index}/{len(batches)} 批：命中 {len(rows)} 条，未命中 {len(missing)} 个")

    input_index = {order_no: idx for idx, order_no in enumerate(job.order_numbers)}
    sorted_rows = sorted(
        matched_by_key.values(),
        key=lambda row: (input_index.get(row.order_no, len(input_index)), row.mabang_order_id, row.track_number),
    )

    matched_order_nos = {row.order_no for row in sorted_rows if row.order_no}
    not_found_orders = tuple(
        order_no for order_no in job.order_numbers if order_no not in matched_order_nos
    )

    _emit(progress, f"批量查询完成：命中 {len(sorted_rows)} 条订单记录，未命中 {len(not_found_orders)} 个")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_file = job.output_dir / f"{OUTPUT_FILENAME_PREFIX}_{timestamp}.xlsx"
    build_workbook(rows=sorted_rows, not_found=not_found_orders, job=job, output_file=output_file)
    _emit(progress, f"导出完成：{output_file}")

    preview_rows = tuple(_row_to_dict(row) for row in sorted_rows[:200])
    return OrderLogisticsQueryResult(
        output_file=output_file,
        output_dir=job.output_dir,
        input_order_count=total,
        matched_order_count=len(sorted_rows),
        not_found_orders=not_found_orders,
        rows=tuple(sorted_rows),
        preview_rows=preview_rows,
    )
