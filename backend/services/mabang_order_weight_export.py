"""按发货月份汇总指定平台和站点的马帮订单，供核查重量。"""
from __future__ import annotations

import calendar
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable, Iterator

import httpx
import xlsxwriter

from backend.config_store import ensure_output_directory
from backend.core.mabang_client import MabangApiError, MabangClient
from backend.core.mabang_order_client import OrderShopInfo, list_order_filters
from backend.output_paths import COUNTRY_NAMES
from backend.services import mabang_order_weight_api as api
from backend.services.mabang_order_sku_export import MABANG_BASE_URL


TOOL = "mabang_order_weight_export"
TITLE = "出库订单重量核查"
BEIJING = timezone(timedelta(hours=8))
SHOP_BATCH = 80  # 两组重复的店铺表单字段均需位于 PHP 的参数数量上限内。
SHEET_CAPACITY = 1_048_575  # 为表头预留一行。
COUNTRY_MARKERS = {
    "TH": ("泰国", "thailand"), "PH": ("菲律宾", "philippines"), "MY": ("马来", "malaysia"),
    "ID": ("印尼", "印度尼西亚", "indonesia"), "VN": ("越南", "vietnam"),
}
SITE_CODE = re.compile(r"(?<![a-z])(?:lazada|shopee|tiktok(?:shop)?|lz|sp|tk)?(th|ph|my|id|vn)(?![a-z])", re.I)


@dataclass(frozen=True)
class WeightExportJob:
    username: str = field(repr=False)
    password: str = field(repr=False)
    start: datetime
    end: datetime
    countries: tuple[str, ...]
    platform_ids: tuple[str, ...]
    output_dir: Path


def default_period(now: datetime | None = None) -> dict[str, str]:
    current = now or datetime.now(BEIJING)
    if current.tzinfo:
        current = current.astimezone(BEIJING)
    end = current.replace(day=1, hour=0, minute=0, second=0, microsecond=0, tzinfo=None) - timedelta(seconds=1)
    start = end.replace(day=1, hour=0, minute=0, second=0)
    return {"start_time": start.isoformat(" "), "end_time": end.isoformat(" ")}


def _timestamp(value: Any, label: str) -> datetime:
    text = str(value or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?", text):
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            pass
    raise ValueError(f"请输入有效的{label}日期和时间")


def _selection(value: Any, label: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError(f"请至少选择一个{label}")
    selected = tuple(dict.fromkeys(str(v).strip() for v in value))
    if "" in selected:
        raise ValueError(f"{label}选项无效")
    return selected


def validate_job(payload: dict) -> WeightExportJob:
    period = default_period() if "start_time" not in payload and "end_time" not in payload else payload
    start = _timestamp(period.get("start_time"), "开始")
    end = _timestamp(period.get("end_time"), "结束")
    if start > end:
        raise ValueError("发货开始时间不能晚于结束时间")
    countries = _selection(payload.get("countries"), "站点")
    if any(code not in COUNTRY_NAMES for code in countries):
        raise ValueError("请选择泰国、菲律宾、马来西亚、印尼或越南")
    platforms = _selection(payload.get("platform_ids"), "平台")
    if not payload.get("username") or not payload.get("password"):
        raise ValueError("请先绑定并选择马帮账号")
    if not str(payload.get("output_dir") or "").strip():
        raise ValueError("请选择输出目录")
    return WeightExportJob(payload["username"], payload["password"], start, end, countries, platforms,
                           ensure_output_directory(payload["output_dir"]))


def month_periods(start: datetime, end: datetime) -> Iterator[tuple[datetime, datetime]]:
    while True:
        last_day = calendar.monthrange(start.year, start.month)[1]
        stop = min(end, start.replace(day=last_day, hour=23, minute=59, second=59))
        yield start, stop
        if stop == end:
            return
        start = stop + timedelta(seconds=1)


def shop_countries(name: str) -> set[str]:
    text = name.casefold()
    countries = {code for code, markers in COUNTRY_MARKERS.items() if any(marker in text for marker in markers)}
    countries.update(match.upper() for match in SITE_CODE.findall(text))
    return countries


def platform_options(username: str, password: str) -> list[dict]:
    try:
        with MabangClient(MABANG_BASE_URL) as client:
            client.login(username, password)
            platforms, shops = list_order_filters(client)
    except httpx.HTTPError:
        raise MabangApiError("读取马帮订单平台失败，请检查网络连接后重试") from None
    counts = Counter()
    for shop in shops:
        sites = shop_countries(shop.shop_name)
        if len(sites) == 1:
            counts[shop.platform_id, sites.pop()] += 1
    return [
        {"id": key, "name": name, "shops": {country: counts[key, country] for country in COUNTRY_NAMES}}
        for key, name in platforms.items() if any(counts[key, country] for country in COUNTRY_NAMES)
    ]


def _selected_shops(client: MabangClient, job: WeightExportJob) -> tuple[list[str], dict[str, list[OrderShopInfo]]]:
    platforms, shops = list_order_filters(client)
    if set(job.platform_ids) - platforms.keys():
        raise MabangApiError("所选平台与当前马帮账号不匹配，请刷新平台列表")
    groups: dict[str, list[OrderShopInfo]] = {country: [] for country in job.countries}
    for shop in shops:
        if shop.platform_id not in job.platform_ids:
            continue
        sites = shop_countries(shop.shop_name)
        if sites.isdisjoint(groups):
            continue
        if len(sites) != 1:
            raise MabangApiError(f"店铺「{shop.shop_name}」匹配多个站点，请在马帮核对店铺名称")
        groups[sites.pop()].append(shop)
    if not any(groups.values()):
        raise MabangApiError("当前账号在所选平台和站点没有匹配的店铺")
    return [platforms[key] for key in job.platform_ids], groups


def _numeric(value: Any) -> Any:
    if isinstance(value, str) and value.strip():
        try:
            number = float(value)
            if math.isfinite(number):
                return number
        except ValueError:
            pass
    return value


def _new_sheet(book, name, header):
    sheet = book.add_worksheet(name)
    sheet.freeze_panes(1, 2)
    sheet.set_column(0, 0, 34)
    sheet.set_column(1, 1, 32)
    sheet.set_column(2, 5, 18)
    sheet.write_row(0, 0, api.HEADERS, header)
    return sheet


def _write_order(sheet, index, row, percent_format):
    shop, order, product_weight, weight, margin, returned = row
    sheet.write_string(index, 0, shop)
    sheet.write_string(index, 1, order)
    sheet.write_row(index, 2, (_numeric(product_weight), _numeric(weight)))
    if isinstance(margin, str) and margin.strip().endswith("%"):
        rate = _numeric(margin.strip()[:-1])
        if isinstance(rate, float):
            sheet.write_number(index, 4, rate / 100, percent_format)
        else:
            sheet.write(index, 4, margin)
    else:
        sheet.write(index, 4, margin)
    sheet.write(index, 5, returned)


def _write_report(client: MabangClient, job: WeightExportJob, book, progress: Callable[[str], None]) -> dict:
    platforms, groups = _selected_shops(client, job)
    scope = "、".join(platforms) + " / " + "、".join(COUNTRY_NAMES[c] for c in groups)
    book.set_properties({
        "title": TITLE, "subject": scope,
        "comments": f"来源为马帮订单原生导出。全部状态，发货时间 {job.start} 至 {job.end}（UTC+8）。",
    })
    progress("匹配店铺：" + "，".join(f"{COUNTRY_NAMES[c]} {len(shops)} 家" for c, shops in groups.items()))
    template = api.load_weight_template(client)
    header = book.add_format({"bold": True, "font_color": "#FFFFFF", "bg_color": "#254667"})
    percent = book.add_format({"num_format": "0.00%"})
    summary = []
    for start, end in month_periods(job.start, job.end):
        month = start.strftime("%Y-%m")
        sheet = _new_sheet(book, month, header)
        part, sheet_rows = 1, 0
        for country, shops in groups.items():
            count = 0
            for i in range(0, len(shops), SHOP_BATCH):
                for orders in api.order_batches(client, shops[i:i + SHOP_BATCH], start, end):
                    rows = api.export_weight_rows(client, template, orders)
                    for row in rows:
                        if sheet_rows == SHEET_CAPACITY:
                            sheet.autofilter(0, 0, sheet_rows, len(api.HEADERS) - 1)
                            part += 1
                            sheet = _new_sheet(book, f"{month}_{part}", header)
                            sheet_rows = 0
                        sheet_rows += 1
                        _write_order(sheet, sheet_rows, row, percent)
                    count += len(rows)
                    progress(f"{month} {COUNTRY_NAMES[country]} 已核对 {count:,} 单")
            summary.append({"month": month, "country": country, "shops": len(shops), "orders": count})
        sheet.autofilter(0, 0, sheet_rows, len(api.HEADERS) - 1)
    return {"scope": scope, "start_time": str(job.start), "end_time": str(job.end),
            "summary": summary, "order_count": sum(item["orders"] for item in summary)}


def run_export(job: WeightExportJob, progress: Callable[[str], None]) -> dict:
    progress(f"查询全部状态，发货时间 {job.start} 至 {job.end}（北京时间）")
    with TemporaryDirectory(dir=job.output_dir, prefix=".mabang-weight-") as folder:
        temp = Path(folder) / "orders.xlsx"
        options = {"constant_memory": True, "tmpdir": folder, "strings_to_formulas": False, "strings_to_urls": False}
        try:
            with MabangClient(MABANG_BASE_URL) as client:
                client.login(job.username, job.password)
                with xlsxwriter.Workbook(str(temp), options) as book:
                    result = _write_report(client, job, book, progress)
        except httpx.HTTPError:
            # 下载地址可能带签名，只向任务日志提供操作级错误。
            raise MabangApiError("马帮订单请求或文件下载失败，请检查网络及登录状态后重试") from None
        suffix = Path(folder).name.removeprefix(".mabang-weight-")
        scope = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", result["scope"].replace(" / ", "_"))[:80]
        target = job.output_dir / f"马帮出库订单_{job.start:%Y%m%d}_{job.end:%Y%m%d}_{scope}_{suffix}.xlsx"
        temp.replace(target)
    return {**result, "output_file": str(target), "output_dir": str(job.output_dir)}
