"""马帮「商品仓库报表」按月/按区间多维导出。

数据源是 ``reports.warehouseReports``（商品仓库报表）。支持多选店铺自定义分类
（``shopLabelIds[]``）、仓库（``stockWarehouseId[]``）、开发员（``developid[]``）
与销售员（``saleid[]``），同维度多选取并集、跨维度取交集。

支持：
- 按月分 Sheet 或自定义日期区间整段导出；
- 按时段分 Sheet 或按所选自定义分类分 Sheet；
- 付款日期（``payTime``）/ 发货时间（``expressTime``）与 RMB / USD 切换；
- 完整资料模式（补齐 ``item_id/NCM`` 并与完整分页明细逐项复核）或快速原表模式
  （保留原表字段，仅做搜索回显、总条数与天数反推核验，大表导出大幅提速）；
- 可选在每个工作表末尾保留「合计」行。
"""

from __future__ import annotations

import copy
import csv
import io
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable, Sequence

import xlsxwriter
from bs4 import BeautifulSoup

from backend.core.mabang_client import MabangApiError, MabangClient
from backend.core.mabang_sales_report import (
    fetch_modern_filter_options,
    modern_query_sales_report_summary,
)
from backend.services.group_sales_report import (
    BASE_FORM_DATA,
    TARGET_SALES_HEADERS,
    TEXT_COLUMNS,
    convert_cell,
    csv_text_for_workbook,
    decode_csv_content,
    normalize_sales_csv,
    read_complete_sales_csv,
    safe_sheet_name,
    safe_text,
    validate_sales_csv,
)

ProgressCallback = Callable[[str], None]

BASE_URL = "https://900853.private.mabangerp.com"
REPORT_URL = f"{BASE_URL}/index.php"
REPORT_PARAMS: dict[str, str] = {"mod": "reports.warehouseReports"}
REPORT_REFERER = "/index.php?mod=reports.warehouseReports&salesSwitch=&supplierId="
REPORT_TYPE = "warehouseReports"
PLATFORM_OR_SHOP = "warehouse"
CATEGORY_FIELD = "shopLabelIds[]"
WAREHOUSE_FIELD = "stockWarehouseId[]"
DEVELOPER_FIELD = "developid[]"
SALESPERSON_FIELD = "saleid[]"
DEFAULT_EXPORT_ROWS_PER_PAGE = "2000"
MAX_EXPORT_ATTEMPTS = 4
RETRY_DELAYS = (10, 30, 60)
METADATA_BATCH_SIZE = 500
TOTAL_PATTERN = re.compile(r"共\s*([\d,]+)\s*条")
MONTH_PATTERN = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TEXT_FORCE_COLUMNS = set(TEXT_COLUMNS) | {
    "item_id",
    "商品SKU",
    "商品中文名称",
    "商品英文名称",
    "仓库名称",
    "二级目录",
    "三级目录",
    "二级品牌",
}
SHEET_NAME_NOTE = "导出说明"

TIME_KEY_LABELS: dict[str, str] = {
    "payTime": "付款日期",
    "expressTime": "发货时间",
}
MONEY_TYPE_LABELS: dict[str, str] = {
    "RMB": "RMB",
    "USD": "USD",
}
PERIOD_MODE_LABELS: dict[str, str] = {
    "monthly": "按月分表",
    "range": "自定义日期区间（整段）",
}
SPLIT_MODE_LABELS: dict[str, str] = {
    "by_period": "按时段分 Sheet",
    "by_category": "按自定义分类分 Sheet",
}
ADDITIVE_TOTAL_COLUMNS: frozenset[str] = frozenset({
    "库存",
    "关联订单数",
    "销售数量",
    "收入-订单金额",
    "收入-运费",
    "收入-其他收入",
    "收入-补贴金额",
    "收入-调整收入",
    "收入-合计",
    "支出-商品成本",
    "支出-运费",
    "支出-包材费",
    "支出-平台费",
    "支出-转帐费",
    "支出-头程费",
    "支出-FBA费用",
    "支出-VAT税费",
    "支出-优惠券",
    "支出-其他费用",
    "支出-其他支出",
    "支出-测评费",
    "支出-合计",
    "退款订单数",
    "退款商品数",
    "退款金额",
    "毛利",
})
INTEGER_TOTAL_COLUMNS: frozenset[str] = frozenset({
    "库存",
    "关联订单数",
    "销售数量",
    "退款订单数",
    "退款商品数",
})
NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


@dataclass(frozen=True)
class FilterOption:
    id: str
    name: str


@dataclass(frozen=True)
class ReportFilterOptions:
    categories: tuple[FilterOption, ...]
    warehouses: tuple[FilterOption, ...]
    developers: tuple[FilterOption, ...] = ()
    salespeople: tuple[FilterOption, ...] = ()


@dataclass(frozen=True)
class ExportSlice:
    start: date
    end: date
    label: str
    stamp: str

    @property
    def expected_days(self) -> int:
        return (self.end - self.start).days + 1


@dataclass(frozen=True)
class WarehouseSalesExportJob:
    username: str
    password: str
    category_ids: tuple[str, ...]
    warehouse_ids: tuple[str, ...]
    start_month: str
    end_month: str
    output_dir: Path
    developer_ids: tuple[str, ...] = ()
    salesperson_ids: tuple[str, ...] = ()
    time_key: str = "payTime"
    money_type: str = "RMB"
    period_mode: str = "monthly"
    start_date: str = ""
    end_date: str = ""
    split_mode: str = "by_period"
    include_total_row: bool = False
    enrich_product_metadata: bool = True

    @property
    def months(self) -> tuple[tuple[int, int], ...]:
        if self.period_mode == "range":
            return ()
        return month_sequence(self.start_month, self.end_month)

    @property
    def export_slices(self) -> tuple[ExportSlice, ...]:
        if self.period_mode == "range":
            start = date.fromisoformat(self.start_date)
            end = date.fromisoformat(self.end_date)
            stamp = f"{start:%Y%m%d}_{end:%Y%m%d}"
            label = f"{start:%Y%m%d}-{end:%Y%m%d}"
            return (ExportSlice(start=start, end=end, label=label, stamp=stamp),)
        slices: list[ExportSlice] = []
        for year, month in month_sequence(self.start_month, self.end_month):
            start, end, stamp = month_bounds(year, month)
            slices.append(
                ExportSlice(
                    start=start,
                    end=end,
                    label=month_label(year, month),
                    stamp=stamp,
                )
            )
        return tuple(slices)


@dataclass(frozen=True)
class MonthExport:
    label: str
    record_count: int
    csv_path: Path
    expected_days: int = 0
    update_date: str = ""


@dataclass
class WarehouseSalesExportResult:
    month_count: int
    record_count: int
    output_file: Path
    output_dir: Path
    months: tuple[MonthExport, ...]
    failed_months: tuple[str, ...] = ()
    category_names: tuple[str, ...] = ()
    warehouse_names: tuple[str, ...] = ()
    developer_names: tuple[str, ...] = ()
    salesperson_names: tuple[str, ...] = ()
    csv_files: tuple[Path, ...] = field(default_factory=tuple)


# --------------------------------------------------------------------------- 选项


def _collect_options(
    soup: BeautifulSoup,
    field_name: str,
    *,
    allow_zero: bool = False,
    zero_label: str = "",
    ignored_names: Sequence[str] = (),
) -> tuple[FilterOption, ...]:
    options: list[FilterOption] = []
    seen: set[str] = set()
    ignored = set(ignored_names)
    selector = f'input[name="{field_name}"], select[name="{field_name}"] option'
    for tag in soup.select(selector):
        value = safe_text(tag.get("value"))
        if not value or value in {"-1", "all"} or value in seen:
            continue
        if value == "0" and not allow_zero:
            continue
        container = tag if tag.name == "option" else tag.find_parent("label")
        name = container.get_text(" ", strip=True) if container is not None else ""
        name = re.sub(r"\s+", " ", name.replace("□", " ")).strip()
        if value == "0" and zero_label:
            name = zero_label
        if not name or name in ignored:
            continue
        seen.add(value)
        options.append(FilterOption(id=value, name=name))
    return tuple(options)


def parse_all_report_options(html: str) -> ReportFilterOptions:
    soup = BeautifulSoup(html or "", "html.parser")
    categories = _collect_options(soup, CATEGORY_FIELD)
    warehouses = _collect_options(soup, WAREHOUSE_FIELD)
    developers = _collect_options(
        soup,
        DEVELOPER_FIELD,
        allow_zero=True,
        zero_label="未分配开发员",
        ignored_names=("全部开发员",),
    )
    salespeople = _collect_options(
        soup,
        SALESPERSON_FIELD,
        allow_zero=True,
        zero_label="未分配销售员",
        ignored_names=("全部销售员",),
    )
    if not categories and not warehouses and not developers and not salespeople:
        raise MabangApiError("未能读取商品仓库报表的分类与仓库，请确认账号有报表权限后重试")
    return ReportFilterOptions(
        categories=categories,
        warehouses=warehouses,
        developers=developers,
        salespeople=salespeople,
    )


def parse_report_options(html: str) -> tuple[tuple[FilterOption, ...], tuple[FilterOption, ...]]:
    parsed = parse_all_report_options(html)
    if not parsed.categories and not parsed.warehouses:
        raise MabangApiError("未能读取商品仓库报表的分类与仓库，请确认账号有报表权限后重试")
    return parsed.categories, parsed.warehouses


def fetch_all_report_options(username: str, password: str) -> ReportFilterOptions:
    if not username or not password:
        raise ValueError("请先绑定并选择马帮账号")
    with MabangClient(BASE_URL, timeout_seconds=180, verify_ssl=False) as client:
        client.login(username, password)
        return _fetch_all_report_options(client)


def fetch_report_options(username: str, password: str) -> tuple[tuple[FilterOption, ...], tuple[FilterOption, ...]]:
    options = fetch_all_report_options(username, password)
    return options.categories, options.warehouses


def _fetch_all_report_options(client: MabangClient) -> ReportFilterOptions:
    if client.uses_modern_sales_report():
        options = fetch_modern_filter_options(client)
        categories = tuple(FilterOption(id=item.id, name=item.name) for item in options.categories)
        warehouses = tuple(FilterOption(id=item.id, name=item.name) for item in options.warehouses)
        developers = tuple(
            FilterOption(id=item.id, name=item.name or ("未分配开发员" if item.id == "0" else item.id))
            for item in options.developers
        )
        salespeople = tuple(
            FilterOption(id=item.id, name=item.name or ("未分配销售员" if item.id == "0" else item.id))
            for item in options.salespeople
        )
        if not categories and not warehouses and not developers and not salespeople:
            raise MabangApiError("未能读取新版商品仓库报表的分类与仓库，请确认账号有报表权限后重试")
        return ReportFilterOptions(
            categories=categories,
            warehouses=warehouses,
            developers=developers,
            salespeople=salespeople,
        )
    return parse_all_report_options(client.fetch_report_page_html(REPORT_REFERER))


def _fetch_report_options(client: MabangClient) -> tuple[tuple[FilterOption, ...], tuple[FilterOption, ...]]:
    options = _fetch_all_report_options(client)
    return options.categories, options.warehouses


def get_report_option_payload(username: str | None = None, password: str | None = None) -> dict[str, Any]:
    """供启动页离线加载；未给账号时返回空清单，不联网。"""
    if username or password:
        options = fetch_all_report_options(username or "", password or "")
        category_payload = [{"id": item.id, "name": item.name} for item in options.categories]
        warehouse_payload = [{"id": item.id, "name": item.name} for item in options.warehouses]
        developer_payload = [{"id": item.id, "name": item.name} for item in options.developers]
        salesperson_payload = [{"id": item.id, "name": item.name} for item in options.salespeople]
    else:
        category_payload, warehouse_payload, developer_payload, salesperson_payload = [], [], [], []
    return {
        "categories": category_payload,
        "warehouses": warehouse_payload,
        "developers": developer_payload,
        "salespeople": salesperson_payload,
        "month_range": default_month_range(),
    }


# --------------------------------------------------------------------------- 月份与日期


def parse_month(value: str, label: str) -> tuple[int, int]:
    text = safe_text(value)
    match = MONTH_PATTERN.match(text)
    if not match:
        raise ValueError(f"{label}格式必须是 YYYY-MM")
    return int(match.group(1)), int(match.group(2))


def month_sequence(start_month: str, end_month: str) -> tuple[tuple[int, int], ...]:
    start_year, start_value = parse_month(start_month, "开始月份")
    end_year, end_value = parse_month(end_month, "结束月份")
    cursor = start_year * 12 + (start_value - 1)
    last = end_year * 12 + (end_value - 1)
    if cursor > last:
        raise ValueError("开始月份不能晚于结束月份")
    months: list[tuple[int, int]] = []
    while cursor <= last:
        months.append((cursor // 12, cursor % 12 + 1))
        cursor += 1
    return tuple(months)


def month_bounds(year: int, month: int) -> tuple[date, date, str]:
    start = date(year, month, 1)
    next_first = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    end = date.fromordinal(next_first.toordinal() - 1)
    return start, end, f"{year:04d}{month:02d}"


def month_label(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def default_month_range(today: date | None = None, span: int = 6) -> dict[str, str]:
    """默认最近 6 个自然月（含当月）。"""
    current = today or date.today()
    end_index = current.year * 12 + (current.month - 1)
    start_index = end_index - (max(1, span) - 1)
    return {
        "start_month": f"{start_index // 12:04d}-{start_index % 12 + 1:02d}",
        "end_month": f"{end_index // 12:04d}-{end_index % 12 + 1:02d}",
    }


def _parse_iso_date(value: str, label: str) -> date:
    text = safe_text(value)
    if not DATE_PATTERN.match(text):
        raise ValueError(f"{label}格式必须是 YYYY-MM-DD")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{label}不是有效日期") from exc


# --------------------------------------------------------------------------- 入参


def _coerce_ids(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        values: Sequence[Any] = [value]
    elif isinstance(value, (list, tuple, set)):
        values = list(value)
    else:
        values = []
    result: list[str] = []
    seen: set[str] = set()
    for item in values:
        text = safe_text(item)
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return tuple(result)


def _coerce_bool(value: Any, *, default: bool) -> bool:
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


def _normalize_money_type(value: Any) -> str:
    text = safe_text(value).upper() or "RMB"
    if text == "US":
        return "USD"
    if text not in MONEY_TYPE_LABELS:
        raise ValueError("金额币种仅支持 RMB 或 USD")
    return text


def _form_money_type(money_type: str) -> str:
    return "US" if safe_text(money_type).upper() in {"USD", "US"} else "RMB"


def validate_export_payload(payload: dict[str, Any]) -> WarehouseSalesExportJob:
    username = safe_text(payload.get("username"))
    password = safe_text(payload.get("password"))
    category_ids = _coerce_ids(payload.get("category_ids"))
    warehouse_ids = _coerce_ids(payload.get("warehouse_ids"))
    developer_ids = _coerce_ids(payload.get("developer_ids"))
    salesperson_ids = _coerce_ids(payload.get("salesperson_ids"))
    time_key = safe_text(payload.get("time_key")) or "payTime"
    money_type = _normalize_money_type(payload.get("money_type"))
    period_mode = safe_text(payload.get("period_mode")) or "monthly"
    split_mode = safe_text(payload.get("split_mode")) or "by_period"
    include_total_row = _coerce_bool(payload.get("include_total_row"), default=False)
    enrich_product_metadata = _coerce_bool(payload.get("enrich_product_metadata"), default=True)
    start_month = safe_text(payload.get("start_month"))
    end_month = safe_text(payload.get("end_month"))
    start_date = safe_text(payload.get("start_date"))
    end_date = safe_text(payload.get("end_date"))
    output_dir_text = safe_text(payload.get("output_dir"))
    output_dir = Path(output_dir_text).expanduser()

    if not username:
        raise ValueError("请输入马帮账号")
    if not password:
        raise ValueError("请输入马帮密码")
    if not category_ids and not warehouse_ids and not developer_ids and not salesperson_ids:
        raise ValueError("请至少选择一个自定义分类或一个仓库（或开发员、销售员）")
    if time_key not in TIME_KEY_LABELS:
        raise ValueError("时间口径仅支持付款日期（payTime）或发货时间（expressTime）")
    if period_mode not in PERIOD_MODE_LABELS:
        raise ValueError("不支持的时间粒度模式")
    if split_mode not in SPLIT_MODE_LABELS:
        raise ValueError("不支持的分表方式")
    if split_mode == "by_category" and not category_ids:
        raise ValueError("按自定义分类分表导出时，请至少选择一个自定义分类")

    if period_mode == "monthly":
        months = month_sequence(start_month, end_month)
        if len(months) > 60:
            raise ValueError("一次最多导出 60 个月，请缩小月份区间")
        start_date = ""
        end_date = ""
    else:
        parsed_start = _parse_iso_date(start_date, "开始日期")
        parsed_end = _parse_iso_date(end_date, "结束日期")
        if parsed_start > parsed_end:
            raise ValueError("开始日期不能晚于结束日期")
        if (parsed_end - parsed_start).days + 1 > 1830:
            raise ValueError("单次自定义日期区间最多支持 5 年，请缩小范围")
        start_month = f"{parsed_start:%Y-%m}"
        end_month = f"{parsed_end:%Y-%m}"

    if not output_dir_text:
        raise ValueError("请选择输出目录")

    return WarehouseSalesExportJob(
        username=username,
        password=password,
        category_ids=category_ids,
        warehouse_ids=warehouse_ids,
        start_month=start_month,
        end_month=end_month,
        output_dir=output_dir,
        developer_ids=developer_ids,
        salesperson_ids=salesperson_ids,
        time_key=time_key,
        money_type=money_type,
        period_mode=period_mode,
        start_date=start_date,
        end_date=end_date,
        split_mode=split_mode,
        include_total_row=include_total_row,
        enrich_product_metadata=enrich_product_metadata,
    )


# --------------------------------------------------------------------------- 请求


def build_report_form(
    category_ids: Sequence[str],
    warehouse_ids: Sequence[str],
    start: date,
    end: date,
    *,
    developer_ids: Sequence[str] = (),
    salesperson_ids: Sequence[str] = (),
    time_key: str = "payTime",
    money_type: str = "RMB",
    page: int = 1,
    rows_per_page: int = 100,
) -> list[tuple[str, str]]:
    form = copy.deepcopy(BASE_FORM_DATA)
    form.update(
        {
            "platformOrShop": PLATFORM_OR_SHOP,
            "table": "warehouse",
            "timeStart": f"{start:%Y-%m-%d} 00:00:00",
            "timeEnd": f"{end:%Y-%m-%d} 23:59:59",
            "timeKey": time_key or "payTime",
            "moneyType": _form_money_type(money_type),
            "page": str(max(1, page)),
            "rowsPerPage": str(max(1, rows_per_page)),
        }
    )
    form.pop(CATEGORY_FIELD, None)
    form.pop(WAREHOUSE_FIELD, None)
    form.pop(DEVELOPER_FIELD, None)
    form.pop(SALESPERSON_FIELD, None)
    pairs: list[tuple[str, str]] = [(key, str(value)) for key, value in form.items()]
    pairs.extend((CATEGORY_FIELD, category_id) for category_id in category_ids)
    pairs.extend((WAREHOUSE_FIELD, warehouse_id) for warehouse_id in warehouse_ids)
    pairs.extend((DEVELOPER_FIELD, developer_id) for developer_id in developer_ids)
    pairs.extend((SALESPERSON_FIELD, salesperson_id) for salesperson_id in salesperson_ids)
    return pairs


def query_report_total(client: MabangClient, form: list[tuple[str, str]], context: str) -> int:
    from backend.core.mabang_sales_report_classic import report_total

    if client.uses_modern_sales_report():
        payload = modern_query_sales_report_summary(
            client, form_data=form, report_type=REPORT_TYPE, platform_or_shop=PLATFORM_OR_SHOP,
        )
        total = payload.get("total")
        if payload.get("success") is not True or type(total) is not int:
            raise MabangApiError(f"{context}缺少有效分页总数")
        return total
    payload = client.post_form_json("/index.php", params=REPORT_PARAMS, form_data=form,
                                    context=f"{context} 总数复核", referer=REPORT_REFERER)
    return report_total(payload, context)


def count_detail_rows(content: bytes) -> int:
    text = content.decode("utf-8-sig", errors="replace") if content else ""
    reader = csv.reader(io.StringIO(text))
    try:
        next(reader)
    except StopIteration:
        return 0
    total = 0
    for row in reader:
        sku = (row[0] if row else "").lstrip("\ufeff").strip()
        if sku and sku != "合计":
            total += 1
    return total


def _parse_decimal_or_none(raw: str) -> Decimal | None:
    text = safe_text(raw).replace("\t", "").replace(",", "")
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def verify_total_row_day_span(content: bytes, expected_days: int, context: str) -> None:
    """用马帮原表「合计」行的「销售数量 ÷ 平均单天销量」反推天数，防御串月/旧会话残留。"""
    if expected_days <= 0 or not content:
        return
    text = decode_csv_content(content)
    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) < 2:
        return
    header = [cell.lstrip("\ufeff").strip() if idx == 0 else cell.strip() for idx, cell in enumerate(rows[0])]
    if "销售数量" not in header or "平均单天销量" not in header:
        return
    total_row = None
    for candidate in reversed(rows[1:]):
        if candidate and candidate[0].lstrip("\ufeff").strip() == "合计":
            total_row = candidate
            break
    if total_row is None:
        return
    qty_idx = header.index("销售数量")
    avg_idx = header.index("平均单天销量")
    if qty_idx >= len(total_row) or avg_idx >= len(total_row):
        return
    total_qty = _parse_decimal_or_none(total_row[qty_idx])
    avg_daily = _parse_decimal_or_none(total_row[avg_idx])
    if total_qty is None or avg_daily is None or total_qty < Decimal(50) or avg_daily < Decimal(1):
        return
    observed_days = total_qty / avg_daily
    tolerance = Decimal("0.5") if expected_days >= 15 else Decimal("1.5")
    if abs(observed_days - Decimal(expected_days)) > tolerance:
        raise MabangApiError(
            f"{context} 合计行覆盖天数与目标时段不符（反推约 {observed_days:.2f} 天，预期 {expected_days} 天），"
            "可能因会话未刷新导致串月，拒绝交付"
        )


# --------------------------------------------------------------------------- 导出


def require_full_sales_columns(content: bytes, context: str) -> None:
    read_complete_sales_csv(content, context)


def _add_product_metadata(
    client,
    rows,
    job: WarehouseSalesExportJob,
    start: date,
    end: date,
    progress=None,
    *,
    category_ids: Sequence[str] | None = None,
):
    """Only countryReports supplies item_id/NCM; never use it for warehouse metrics."""
    if not rows:
        return
    needed = sorted({row["SKU"].strip() for row in rows})
    if any(not sku or "\n" in sku or "\r" in sku for sku in needed):
        raise MabangApiError("商品 SKU 无法用于逐行批量查询")
    effective_categories = job.category_ids if category_ids is None else tuple(category_ids)
    metadata_form = [
        (key, "country" if key in {"platformOrShop", "table"} else value)
        for key, value in build_report_form(
            effective_categories,
            (),
            start,
            end,
            developer_ids=job.developer_ids,
            salesperson_ids=job.salesperson_ids,
            time_key=job.time_key,
            money_type=job.money_type,
        )
    ]
    required = {"SKU", "item_id", "NCM"}
    metadata = {}
    for offset in range(0, len(needed), METADATA_BATCH_SIZE):
        batch = needed[offset:offset + METADATA_BATCH_SIZE]
        # These are the classic page's actual batch-search controls. Limiting
        # the official export avoids downloading every SKU in the tenant.
        form = metadata_form + [("formType", "2"), ("selectTypeMore", "stockSkuIn"),
                                ("selectValueMore", "\n".join(batch))]
        _emit(progress, f"正在补齐商品资料: {offset + 1}~{offset + len(batch)}/{len(needed)}")
        exported = client.download_product_sales_report_csv(
            url=REPORT_URL, params={"mod": "reports.countryReports"}, form_data=form,
            report_type="countryReports", platform_or_shop="country",
            referer=f"{BASE_URL}/index.php?mod=reports.countryReports", fields=("salesSkuNewId",),
        )
        reader = csv.DictReader(io.StringIO(decode_csv_content(exported.content)))
        if (not reader.fieldnames or not required.issubset(reader.fieldnames)
                or len(reader.fieldnames) != len(set(reader.fieldnames))):
            raise MabangApiError("国家报表缺少或重复商品资料列，不能补全仓库报表")
        for item in reader:
            sku = str(item.get("SKU") or "").strip()
            if sku in {"合计", "总计", "total"} or not any(item.values()):
                continue
            if sku not in batch:
                raise MabangApiError("商品资料批量筛选未生效，返回范围外 SKU")
            if any(item.get(key) is None for key in required) or None in item:
                raise MabangApiError("商品资料明细列不完整")
            pair = (item["item_id"], item["NCM"])
            if sku in metadata and metadata[sku] != pair:
                raise MabangApiError("商品资料存在同 SKU 多个 item_id/NCM，不能猜选")
            metadata[sku] = pair
        if any(sku not in metadata for sku in batch):
            raise MabangApiError("商品资料导出被截断或不完整，不能生成仓库报表")
    for row in rows:
        if row["SKU"].strip() not in metadata:
            raise MabangApiError("商品资料导出被截断或不完整，不能生成仓库报表")
        row["item_id"], row["NCM"] = metadata[row["SKU"].strip()]


def _rows_to_complete_csv(rows, expected_days: int, *, headers: Sequence[str] = TARGET_SALES_HEADERS) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=list(headers), lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    content = ("\ufeff" + stream.getvalue()).encode("utf-8")
    if tuple(headers) == tuple(TARGET_SALES_HEADERS):
        read_complete_sales_csv(content, "商品仓库报表")
        return normalize_sales_csv(content, expected_days)
    return content


def export_intersection_csv(
    client: MabangClient,
    job: WarehouseSalesExportJob,
    start: date,
    end: date,
    expected_days: int,
    progress: ProgressCallback | None = None,
    *,
    category_ids: Sequence[str] | None = None,
) -> bytes:
    """Read the actual category/warehouse intersection, with all selected IDs.

    Classic export drops financial columns for this combination. Use its
    filtered table for all metrics; the category export supplies item_id/NCM
    only when ``enrich_product_metadata`` is enabled.
    """
    from backend.core.mabang_sales_report_classic import (
        iter_report_pages,
        table_sales_row,
    )

    effective_categories = job.category_ids if category_ids is None else tuple(category_ids)
    form = build_report_form(
        effective_categories,
        job.warehouse_ids,
        start,
        end,
        developer_ids=job.developer_ids,
        salesperson_ids=job.salesperson_ids,
        time_key=job.time_key,
        money_type=job.money_type,
        rows_per_page=2000,
    )
    if client.uses_modern_sales_report():
        export = client.download_product_sales_report_csv(
            url=REPORT_URL,
            params=REPORT_PARAMS,
            form_data=form,
            report_type=REPORT_TYPE,
            platform_or_shop=PLATFORM_OR_SHOP,
            referer=f"{BASE_URL}{REPORT_REFERER}",
            skip_ncm_enrichment=not job.enrich_product_metadata,
        )
        if job.enrich_product_metadata:
            read_complete_sales_csv(export.content, "新版仓库交集")
            return normalize_sales_csv(export.content, expected_days)
        validate_sales_csv(export.content, "新版仓库交集")
        return export.content

    rows = []
    for _, page_rows in iter_report_pages(client, url=REPORT_URL, params=REPORT_PARAMS,
                                         form_data=form, referer=f"{BASE_URL}{REPORT_REFERER}",
                                         context="商品仓库报表交集"):
        rows.extend(table_sales_row(row) for row in page_rows)
    if job.enrich_product_metadata:
        _add_product_metadata(client, rows, job, start, end, progress, category_ids=effective_categories)
        _emit(progress, f"分类+仓库交集: {len(rows)} 行（原生筛选）")
        return _rows_to_complete_csv(rows, expected_days)
    for row in rows:
        row.setdefault("item_id", "")
        row.setdefault("NCM", "")
    _emit(progress, f"分类+仓库交集（快速原表）: {len(rows)} 行")
    return _rows_to_complete_csv(rows, expected_days)


def _emit(progress: ProgressCallback | None, message: str) -> None:
    if progress is not None:
        progress(message)


def export_period(
    client: MabangClient,
    run_dir: Path,
    job: WarehouseSalesExportJob,
    slice_item: ExportSlice,
    *,
    category_ids: Sequence[str] | None = None,
    sheet_label: str | None = None,
    file_stamp: str | None = None,
    progress: ProgressCallback | None = None,
) -> MonthExport:
    effective_categories = job.category_ids if category_ids is None else tuple(category_ids)
    label = sheet_label or slice_item.label
    stamp = file_stamp or slice_item.stamp
    csv_path = run_dir / f"{stamp}.csv"
    expected_days = slice_item.expected_days
    context = f"{label} 商品仓库报表"
    last_error = ""

    for attempt in range(1, MAX_EXPORT_ATTEMPTS + 1):
        try:
            if effective_categories and job.warehouse_ids:
                content = export_intersection_csv(
                    client,
                    job,
                    slice_item.start,
                    slice_item.end,
                    expected_days,
                    progress,
                    category_ids=effective_categories,
                )
                rows = count_detail_rows(content)
                csv_path.write_bytes(content)
                _emit(progress, f"{label}: 分类+仓库交集 {rows} 行")
                return MonthExport(
                    label=label,
                    record_count=rows,
                    csv_path=csv_path,
                    expected_days=expected_days,
                )

            form = build_report_form(
                effective_categories,
                job.warehouse_ids,
                slice_item.start,
                slice_item.end,
                developer_ids=job.developer_ids,
                salesperson_ids=job.salesperson_ids,
                time_key=job.time_key,
                money_type=job.money_type,
                page=1,
                rows_per_page=int(DEFAULT_EXPORT_ROWS_PER_PAGE),
            )
            export_kwargs: dict[str, Any] = {
                "url": REPORT_URL,
                "params": REPORT_PARAMS,
                "form_data": form,
                "report_type": REPORT_TYPE,
                "platform_or_shop": PLATFORM_OR_SHOP,
                "referer": f"{BASE_URL}{REPORT_REFERER}",
            }
            if not job.enrich_product_metadata:
                export_kwargs["skip_ncm_enrichment"] = True
            export_file = client.download_product_sales_report_csv(**export_kwargs)
            content = export_file.content
            if not content:
                raise MabangApiError(f"{context} 导出结果为空")
            validate_sales_csv(content, context)
            update_date = safe_text((export_file.metadata or {}).get("updateDateStr"))

            if not job.enrich_product_metadata:
                # 快速原表模式：保留官方原始导出列与合计行，校验筛选回显、总条数和天数一致性。
                actual_rows = count_detail_rows(content)
                meta = export_file.metadata or {}
                if meta.get("source") != "modern-product-sale-reports":
                    from backend.core.mabang_sales_report_classic import validate_filter_echo

                    if isinstance(meta.get("searchPostdata"), dict):
                        validate_filter_echo({"postdata": meta["searchPostdata"]}, form, context)
                    expected_total = meta.get("searchTotal")
                    if not isinstance(expected_total, int):
                        expected_total = query_report_total(client, form, context)
                    if actual_rows != expected_total:
                        raise MabangApiError(
                            f"{context} 导出行数与查询不一致，可能被截断（CSV={actual_rows} 查询={expected_total}）"
                        )
                    verify_total_row_day_span(content, expected_days, context)
                csv_path.write_bytes(content)
                _emit(progress, f"{label}: 已快速导出 {actual_rows} 行")
                return MonthExport(
                    label=label,
                    record_count=actual_rows,
                    csv_path=csv_path,
                    expected_days=expected_days,
                    update_date=update_date,
                )

            detail = read_complete_sales_csv(content, context, allow_missing=("item_id", "NCM"))
            rows = len(detail)
            if (export_file.metadata or {}).get("source") != "modern-product-sale-reports":
                from backend.core.mabang_sales_report_classic import verify_csv_rows

                verify_csv_rows(client, detail, url=REPORT_URL, params=REPORT_PARAMS,
                                form_data=form, referer=f"{BASE_URL}{REPORT_REFERER}", context=context)
            if any("item_id" not in row or "NCM" not in row for row in detail):
                _add_product_metadata(
                    client,
                    detail,
                    job,
                    slice_item.start,
                    slice_item.end,
                    progress,
                    category_ids=effective_categories,
                )
            content = _rows_to_complete_csv(detail, expected_days)
            validate_sales_csv(content, f"{context} 整理后")
            csv_path.write_bytes(content)
            _emit(progress, f"{label}: 已导出 {rows} 行")
            return MonthExport(
                label=label,
                record_count=rows,
                csv_path=csv_path,
                expected_days=expected_days,
                update_date=update_date,
            )
        except Exception as exc:  # noqa: BLE001 - 逐时段重试，最后汇总失败
            last_error = f"{type(exc).__name__}: {exc}"
            csv_path.unlink(missing_ok=True)
            if attempt < MAX_EXPORT_ATTEMPTS:
                delay = RETRY_DELAYS[min(attempt - 1, len(RETRY_DELAYS) - 1)]
                _emit(progress, f"{label}: 第 {attempt} 次导出失败（{last_error}），{delay}s 后重试")
                time.sleep(delay)

    raise MabangApiError(f"{label} 连续 {MAX_EXPORT_ATTEMPTS} 次导出失败：{last_error}")


def export_month(
    client: MabangClient,
    run_dir: Path,
    job: WarehouseSalesExportJob,
    year: int,
    month: int,
    progress: ProgressCallback | None = None,
) -> MonthExport:
    start, end, stamp = month_bounds(year, month)
    slice_item = ExportSlice(start=start, end=end, label=month_label(year, month), stamp=stamp)
    return export_period(client, run_dir, job, slice_item, progress=progress)


def run_warehouse_sales_export(
    job: WarehouseSalesExportJob,
    progress: ProgressCallback | None = None,
) -> WarehouseSalesExportResult:
    slices = job.export_slices
    if job.period_mode == "range":
        period = f"{job.start_date.replace('-', '')}_{job.end_date.replace('-', '')}"
        period_desc = f"{job.start_date} ~ {job.end_date}（整段）"
    else:
        period = f"{job.start_month.replace('-', '')}_{job.end_month.replace('-', '')}"
        period_desc = f"{job.start_month} ~ {job.end_month}，共 {len(slices)} 个月"
    run_dir = job.output_dir / f"商品仓库报表_{period}_{datetime.now():%H%M%S}"
    run_dir.mkdir(parents=True, exist_ok=True)
    _emit(progress, f"输出目录: {run_dir}")
    _emit(
        progress,
        f"导出参数: {period_desc} · 口径={TIME_KEY_LABELS[job.time_key]} · 币种={job.money_type} · "
        f"分表={SPLIT_MODE_LABELS[job.split_mode]} · {'快速原表' if not job.enrich_product_metadata else '完整资料'}",
    )

    with MabangClient(BASE_URL, timeout_seconds=900, verify_ssl=False) as client:
        _emit(progress, "正在登录马帮…")
        client.login(job.username, job.password)
        options = _fetch_all_report_options(client)

        category_names = _resolve_names(job.category_ids, options.categories, "分类")
        warehouse_names = _resolve_names(job.warehouse_ids, options.warehouses, "仓库")
        developer_names = _resolve_names(job.developer_ids, options.developers, "开发员")
        salesperson_names = _resolve_names(job.salesperson_ids, options.salespeople, "销售员")
        _emit(progress, f"分类 {len(job.category_ids)} 个：{_preview(category_names)}")
        _emit(progress, f"仓库 {len(job.warehouse_ids)} 个：{_preview(warehouse_names)}")
        if developer_names:
            _emit(progress, f"开发员 {len(developer_names)} 个：{_preview(developer_names)}")
        if salesperson_names:
            _emit(progress, f"销售员 {len(salesperson_names)} 个：{_preview(salesperson_names)}")

        tasks: list[tuple[ExportSlice, tuple[str, ...], str, str]] = []
        if job.split_mode == "by_category":
            for cat_index, (cat_id, cat_name) in enumerate(zip(job.category_ids, category_names), start=1):
                for slice_item in slices:
                    sheet_title = cat_name if len(slices) == 1 else f"{cat_name}_{slice_item.label}"
                    stamp = f"cat{cat_index:02d}_{slice_item.stamp}"
                    tasks.append((slice_item, (cat_id,), sheet_title, stamp))
        else:
            for slice_item in slices:
                tasks.append((slice_item, job.category_ids, slice_item.label, slice_item.stamp))

        exported: list[MonthExport] = []
        failed: list[str] = []
        for index, (slice_item, task_categories, sheet_title, stamp) in enumerate(tasks, start=1):
            _emit(progress, f"[{index}/{len(tasks)}] 开始导出 {sheet_title}")
            try:
                exported.append(
                    export_period(
                        client,
                        run_dir,
                        job,
                        slice_item,
                        category_ids=task_categories,
                        sheet_label=sheet_title,
                        file_stamp=stamp,
                        progress=progress,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - 单项失败不中断其余项
                failed.append(sheet_title)
                _emit(progress, f"{sheet_title}: 导出失败，已跳过（{exc}）")

    if not exported:
        raise MabangApiError("全部导出项均失败，请检查账号权限或稍后重试")

    output_file = run_dir / f"商品仓库报表_{period}.xlsx"
    _emit(progress, "正在合并工作簿…")
    total_rows = build_workbook(
        run_dir=run_dir,
        output_path=output_file,
        job=job,
        months=exported,
        category_names=category_names,
        warehouse_names=warehouse_names,
        developer_names=developer_names,
        salesperson_names=salesperson_names,
        failed_months=tuple(failed),
        progress=progress,
    )
    _emit(progress, f"工作簿已生成: {output_file}（共 {total_rows} 行）")
    return WarehouseSalesExportResult(
        month_count=len(exported),
        record_count=total_rows,
        output_file=output_file,
        output_dir=run_dir,
        months=tuple(exported),
        failed_months=tuple(failed),
        category_names=category_names,
        warehouse_names=warehouse_names,
        developer_names=developer_names,
        salesperson_names=salesperson_names,
        csv_files=tuple(item.csv_path for item in exported),
    )


def _resolve_names(ids: Sequence[str], options: Sequence[FilterOption], label: str = "选项") -> tuple[str, ...]:
    if not ids:
        return ()
    mapping = {item.id: item.name for item in options}
    if any(item_id not in mapping for item_id in ids):
        raise MabangApiError(f"所选{label}不存在或当前账号不可见，请重新加载选项")
    return tuple(mapping[item_id] for item_id in ids)


def _preview(names: Sequence[str], limit: int = 4) -> str:
    if not names:
        return "（未选择）"
    head = "、".join(names[:limit])
    return head if len(names) <= limit else f"{head} 等 {len(names)} 个"


# --------------------------------------------------------------------------- 工作簿


def _clean_cell(raw: str, column: str):
    text = str(raw or "").replace("\t", "").strip()
    if not text:
        return None
    if column in TEXT_FORCE_COLUMNS:
        return text
    if NUMBER_RE.match(text):
        return float(text) if "." in text else int(text)
    return convert_cell(text, column)


def _build_computed_total_row(
    headers: Sequence[str],
    sums: dict[str, Decimal],
    expected_days: int,
) -> list[Any]:
    row: list[Any] = []
    for index, column in enumerate(headers):
        if index == 0:
            row.append("合计")
            continue
        if column == "平均单天销量" and expected_days > 0 and "销售数量" in sums:
            avg = (sums["销售数量"] / Decimal(expected_days)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            row.append(float(avg))
            continue
        if column in sums:
            total = sums[column]
            if column in INTEGER_TOTAL_COLUMNS and total == total.to_integral_value():
                row.append(int(total))
            else:
                row.append(float(total))
            continue
        row.append(None)
    return row


def _write_note_sheet(
    worksheet,
    header_format,
    job: WarehouseSalesExportJob,
    months: Sequence[MonthExport],
    category_names: Sequence[str],
    warehouse_names: Sequence[str],
    developer_names: Sequence[str],
    salesperson_names: Sequence[str],
    failed: Sequence[str],
) -> None:
    period_text = (
        f"{job.start_date} ~ {job.end_date}（自定义日期区间）"
        if job.period_mode == "range"
        else f"{job.start_month} ~ {job.end_month}"
    )
    update_dates = sorted({item.update_date for item in months if item.update_date})
    rows: list[tuple[str, str]] = [
        ("账号", job.username),
        ("数据源", "马帮 ERP · 商品仓库报表（reports.warehouseReports）"),
        ("时间口径", f"{TIME_KEY_LABELS.get(job.time_key, job.time_key)}（{job.time_key}）"),
        ("金额币种", job.money_type),
        ("时间区间", period_text),
        ("分表方式", SPLIT_MODE_LABELS.get(job.split_mode, job.split_mode)),
        ("导出模式", "完整资料（含 item_id/NCM 复核）" if job.enrich_product_metadata else "快速原表（保留官方原始列）"),
        ("末尾合计行", "保留" if job.include_total_row else "不写入"),
        ("成功工作表", f"{len(months)} 个"),
        ("自定义分类", f"{len(job.category_ids)} 个：{'、'.join(category_names) if category_names else '（未选择）'}"),
        ("仓库", f"{len(job.warehouse_ids)} 个：{'、'.join(warehouse_names) if warehouse_names else '（未选择）'}"),
        ("开发员", f"{len(job.developer_ids)} 个：{'、'.join(developer_names) if developer_names else '（未选择）'}"),
        ("销售员", f"{len(job.salesperson_ids)} 个：{'、'.join(salesperson_names) if salesperson_names else '（未选择）'}"),
        ("多选口径", "同一维度多选取并集，跨维度之间取交集"),
        ("导出时间", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    ]
    if update_dates:
        rows.append(("马帮数据截止", " / ".join(update_dates)))
    if failed:
        rows.append(("失败项", "、".join(failed)))
    rows.append(("各表行数", " / ".join(f"{item.label}={item.record_count}" for item in months)))
    rows.append(("合计行数", str(sum(item.record_count for item in months))))

    worksheet.write_row(0, 0, ("项目", "内容"), header_format)
    for index, (key, value) in enumerate(rows, start=1):
        worksheet.write(index, 0, key)
        worksheet.write(index, 1, value)
    worksheet.set_column(0, 0, 14)
    worksheet.set_column(1, 1, 120)


def build_workbook(
    *,
    run_dir: Path,
    output_path: Path,
    job: WarehouseSalesExportJob,
    months: Sequence[MonthExport],
    category_names: Sequence[str],
    warehouse_names: Sequence[str],
    developer_names: Sequence[str] = (),
    salesperson_names: Sequence[str] = (),
    failed_months: Sequence[str] = (),
    progress: ProgressCallback | None = None,
) -> int:
    workbook = xlsxwriter.Workbook(
        str(output_path),
        {"constant_memory": True, "strings_to_numbers": False, "strings_to_formulas": False},
    )
    header_format = workbook.add_format({"bold": True, "bg_color": "#F2F2F2", "border": 1})
    total_format = workbook.add_format({"bold": True, "bg_color": "#EEF4FA", "top": 1})
    used_names: set[str] = set()

    note_sheet = workbook.add_worksheet(safe_sheet_name(SHEET_NAME_NOTE, used_names))
    _write_note_sheet(
        note_sheet,
        header_format,
        job,
        months,
        category_names,
        warehouse_names,
        developer_names,
        salesperson_names,
        failed_months,
    )

    total_rows = 0
    for item in months:
        worksheet = workbook.add_worksheet(safe_sheet_name(item.label, used_names))
        worksheet.freeze_panes(1, 0)
        text = csv_text_for_workbook(item.csv_path)
        reader = csv.reader(io.StringIO(text))
        try:
            raw_header = next(reader)
        except StopIteration:
            worksheet.write_row(0, 0, list(TARGET_SALES_HEADERS), header_format)
            continue
        csv_header = [
            cell.lstrip("\ufeff").strip() if index == 0 else cell.strip()
            for index, cell in enumerate(raw_header)
        ]
        headers = list(TARGET_SALES_HEADERS) if job.enrich_product_metadata else csv_header
        worksheet.write_row(0, 0, headers, header_format)
        worksheet.set_column(0, 0, 18)
        if len(headers) > 1:
            worksheet.set_column(1, 1, 46)

        index_map = {name: position for position, name in enumerate(csv_header)}
        written = 0
        native_total_row: list[str] | None = None
        additive_sums: dict[str, Decimal] = {
            column: Decimal(0) for column in headers if column in ADDITIVE_TOTAL_COLUMNS
        }

        for row in reader:
            sku = (row[0] if row else "").lstrip("\ufeff").strip()
            if not sku:
                continue
            if sku == "合计":
                native_total_row = row
                continue
            values = []
            for column in headers:
                position = index_map.get(column)
                raw = row[position] if position is not None and position < len(row) else ""
                values.append(_clean_cell(raw, column))
                if job.include_total_row and column in additive_sums:
                    parsed = _parse_decimal_or_none(raw)
                    if parsed is not None:
                        additive_sums[column] += parsed
            worksheet.write_row(written + 1, 0, values)
            written += 1

        if job.include_total_row and written > 0:
            if native_total_row is not None:
                total_values = []
                for idx, column in enumerate(headers):
                    if idx == 0:
                        total_values.append("合计")
                        continue
                    position = index_map.get(column)
                    raw = native_total_row[position] if position is not None and position < len(native_total_row) else ""
                    total_values.append(_clean_cell(raw, column))
            else:
                total_values = _build_computed_total_row(headers, additive_sums, item.expected_days)
            worksheet.write_row(written + 1, 0, total_values, total_format)

        total_rows += written
        _emit(progress, f"{item.label}: 写入 {written} 行")

    workbook.close()
    return total_rows
