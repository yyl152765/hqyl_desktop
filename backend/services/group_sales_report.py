from __future__ import annotations

import copy
import csv
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, DecimalException, InvalidOperation
from io import StringIO
from pathlib import Path
from typing import Any, Callable, Iterable

import httpx
from bs4 import BeautifulSoup
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from backend.config_store import ensure_output_directory
from backend.core.mabang_client import MabangApiError, MabangClient
from backend.core.mabang_sales_report import fetch_modern_filter_options

BASE_URL = "https://900853.private.mabangerp.com"
REPORT_URL = f"{BASE_URL}/index.php"
REPORT_PAGE_PATH = "/index.php?mod=reports.countryReports"
REPORT_PARAMS = {"mod": "reports.countryReports"}
DEFAULT_ROWS_PER_PAGE = "2000"
TEXT_COLUMNS = {
    "SKU",
    "商品中文名",
    "商品英文名",
    "item_id",
    "NCM",
    "主SKU",
    "状态",
    "创建时间",
    "销售员",
    "开发员",
}
TARGET_SALES_HEADERS = [
    "SKU",
    "商品中文名",
    "商品英文名",
    "item_id",
    "NCM",
    "主SKU",
    "状态",
    "统一成本价",
    "重量(单位:g)",
    "库存",
    "创建时间",
    "销售员",
    "开发员",
    "关联订单数",
    "销售数量",
    "平均单天销量",
    "平均销售价格",
    "收入-订单金额",
    "收入-运费",
    "收入-其他收入",
    "收入-补贴金额",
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
    "退款率%",
    "毛利",
    "毛利率%",
]
DEFAULT_GROUPS = (
    {"name": "菲S-雷莹莹团队", "shop_label_id": "1057656"},
    {"name": "菲S-严儒组", "shop_label_id": "1047454"},
    {"name": "菲S-余瑶怡组", "shop_label_id": "1047452"},
    {"name": "菲S-湛玉组", "shop_label_id": "1047451"},
    {"name": "菲S-孔简组（广州）", "shop_label_id": "1047456"},
    {"name": "菲S-徐成黎组", "shop_label_id": "1056889"},
    {"name": "菲S-黄景熙组-广州", "shop_label_id": "1059720"},
    {"name": "菲S-解爽组", "shop_label_id": "1059719"},
)
BASE_FORM_DATA = {
    "historyType": "1",
    "platformOrShop": "country",
    "table": "country",
    "timeStart2": "2021-12-01 00:00:00",
    "timeEnd2": "2021-12-31 23:59:59",
    "timeStart3": "2019-12-01 00:00:00",
    "timeEnd3": "2019-12-31 23:59:59",
    "timeKey": "payTime",
    "searchType": "stockSku",
    "operate": "eq",
    "moneyType": "RMB",
    "page": "1",
    "rowsPerPage": DEFAULT_ROWS_PER_PAGE,
}

ProgressCallback = Callable[[str], None]


@dataclass(frozen=True)
class SalesGroup:
    name: str
    shop_label_id: str

    @property
    def id(self) -> str:
        return self.shop_label_id


@dataclass(frozen=True)
class SalesPeriod:
    start: date
    end: date

    @property
    def label(self) -> str:
        return f"{self.start:%Y%m%d}_{self.end:%Y%m%d}"


@dataclass(frozen=True)
class GroupSalesReportQuery:
    username: str
    password: str
    groups: tuple[SalesGroup, ...]
    start_date: str
    end_date: str
    output_dir: Path
    periods: tuple[SalesPeriod, ...] = ()


@dataclass(frozen=True)
class GroupSalesReportResult:
    record_count: int
    group_count: int
    csv_file_count: int
    output_file: Path
    output_dir: Path
    period_count: int = 1
    warning_count: int = 0
    failed_count: int = 0


TOTAL_FIELDS = ("销售数量", "收入-订单金额", "退款金额", "毛利")
EXCEL_DATA_ROWS = 1_048_575


@dataclass
class GroupExport:
    period: SalesPeriod
    group: SalesGroup
    path: Path | None = None
    error: str = ""
    modern: bool = False
    gaps: list[tuple[str, int, str]] = field(default_factory=list)
    row_count: int = 0
    totals: dict[str, Decimal] = field(default_factory=lambda: dict.fromkeys(TOTAL_FIELDS, Decimal(0)))


def safe_text(value: object) -> str:
    return "" if value is None else str(value).strip()


def parse_group_options(html: str) -> tuple[SalesGroup, ...]:
    soup = BeautifulSoup(html, "html.parser")
    controls = soup.select('input[name="shopLabelIds[]"], select[name="shopLabelIds[]"] option')
    groups: list[SalesGroup] = []
    seen: set[str] = set()
    for control in controls:
        label_id = safe_text(control.get("value"))
        label = control if control.name == "option" else control.find_parent("label")
        name = label.get_text(" ", strip=True) if label else ""
        if not label_id or label_id in {"0", "-1"} or not name or label_id in seen:
            continue
        seen.add(label_id)
        groups.append(SalesGroup(name=name, shop_label_id=label_id))
    if not groups:
        raise MabangApiError("未能读取马帮自定义分类，请确认账号有销量报表权限后重新加载")
    return tuple(groups)


def get_group_options(username: str | None = None, password: str | None = None) -> list[dict[str, str]]:
    if username is None and password is None:
        # Keep app-wide startup offline; the report page loads the full account list separately.
        groups = _load_groups_from_mabang_config() or _default_groups()
    else:
        if not username or not password:
            raise ValueError("请先绑定并选择马帮账号")
        with MabangClient(BASE_URL) as client:
            client.login(username, password)
            if client.uses_modern_sales_report():
                options = fetch_modern_filter_options(client)
                groups = tuple(SalesGroup(name=item.name, shop_label_id=item.id) for item in options.categories)
                if not groups:
                    raise MabangApiError("未能读取新版马帮自定义分类，请确认账号有销量报表权限后重新加载")
            else:
                groups = parse_group_options(client.fetch_report_page_html(REPORT_PAGE_PATH))
    return [{"id": group.id, "name": group.name, "shop_label_id": group.shop_label_id} for group in groups]


def _report_today() -> date:
    return datetime.now(timezone(timedelta(hours=8))).date()


def _parse_periods(payload: dict[str, Any]) -> tuple[SalesPeriod, ...]:
    if "periods" in payload and ("start_date" in payload or "end_date" in payload):
        raise ValueError("单个日期范围与多时段不能同时提交")
    mode = payload.get("period_mode", "custom")
    if mode not in ("custom", "monthly"):
        raise ValueError("未知的付款时段选择方式")
    # Freeze the cutoff once for the entire batch, even if the export runs past midnight.
    cutoff = _report_today() if mode == "monthly" else None
    items = payload.get("periods", [payload])
    if not isinstance(items, list) or not items:
        raise ValueError("请至少选择一个付款时段")
    periods = []
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {index} 个时段格式无效")
        dates = []
        for key, name in (("start_date", "开始日期"), ("end_date", "结束日期")):
            text = safe_text(item.get(key))
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
                raise ValueError(f"第 {index} 个时段的{name}格式必须是 YYYY-MM-DD")
            try:
                dates.append(date.fromisoformat(text))
            except ValueError:
                raise ValueError(f"第 {index} 个时段的{name}无效") from None
        start, end = dates
        if start > end:
            raise ValueError(f"第 {index} 个时段的开始日期不能晚于结束日期")
        if cutoff is not None:
            if start.day != 1 or (start.year, start.month) != (end.year, end.month):
                raise ValueError(f"第 {index} 个按月时段必须从月初开始且不能跨月")
            if start > cutoff:
                continue
            end = min(end, cutoff)
        periods.append(SalesPeriod(start, end))
    if not periods:
        raise ValueError("所选月份尚未开始，请选择本月或之前的月份")
    periods.sort(key=lambda period: period.start)
    if any(left.end >= right.start for left, right in zip(periods, periods[1:])):
        raise ValueError("付款时段不能重叠，请检查起止日期")
    return tuple(periods)


def validate_group_sales_payload(payload: dict[str, Any]) -> GroupSalesReportQuery:
    username = safe_text(payload.get("username"))
    password = safe_text(payload.get("password"))
    output_dir_text = safe_text(payload.get("output_dir"))

    if not username:
        raise ValueError("请输入马帮账号")
    if not password:
        raise ValueError("请输入马帮密码")
    periods = _parse_periods(payload)
    if not output_dir_text:
        raise ValueError("请输入输出目录")

    selected_ids = _coerce_group_ids(payload.get("group_ids") or payload.get("group_id"))
    if not selected_ids:
        raise ValueError("请选择至少一个自定义分类")
    group_map = {
        item["id"]: SalesGroup(name=item["name"], shop_label_id=item["id"])
        for item in get_group_options(username, password)
    }
    selected_groups = tuple(group_map[group_id] for group_id in selected_ids if group_id in group_map)
    missing_ids = [group_id for group_id in selected_ids if group_id not in group_map]
    if missing_ids:
        raise ValueError(f"自定义分类不存在或当前账号不可见，请重新加载: {', '.join(missing_ids)}")
    if not selected_groups:
        raise ValueError("请选择至少一个自定义分类")

    output_dir = ensure_output_directory(output_dir_text)
    return GroupSalesReportQuery(
        username=username,
        password=password,
        groups=selected_groups,
        start_date=periods[0].start.isoformat(),
        end_date=periods[-1].end.isoformat(),
        output_dir=output_dir,
        periods=periods,
    )


def run_group_sales_report(
    job: GroupSalesReportQuery,
    progress: ProgressCallback | None = None,
) -> GroupSalesReportResult:
    periods = job.periods or _parse_periods({"start_date": job.start_date, "end_date": job.end_date})
    period_label = f"{periods[0].start:%Y%m%d}_{periods[-1].end:%Y%m%d}"
    run_name = f"菲律宾各组商品销量报表_{period_label}_{datetime.now():%H%M%S}"
    run_dir = job.output_dir / run_name
    suffix = 1
    while True:
        try:
            run_dir.mkdir(parents=True, exist_ok=False)
            break
        except FileExistsError:
            suffix += 1
            run_dir = job.output_dir / f"{run_name}_{suffix}"

    _emit(progress, f"输出目录: {run_dir}")
    groups = _distinct_groups(job.groups)
    parts = [GroupExport(period, group) for period in periods for group in groups]
    _emit(progress, f"正在登录马帮，共 {len(periods)} 个付款时段 × {len(groups)} 个分类")
    with MabangClient(BASE_URL, timeout_seconds=300, verify_ssl=False) as client:
        client.login(job.username, job.password)
        for index, part in enumerate(parts, 1):
            period = part.period
            label = f"[{index}/{len(parts)}] {period.start} 至 {period.end} · {part.group.name}"
            _emit(progress, f"{label} 开始导出")
            try:
                part.path = export_group_csv(client, run_dir, part.group, period.label, period.start, period.end,
                                             progress, part=part)
            except (MabangApiError, httpx.HTTPError) as exc:
                # A classic download error may contain a signed URL. Keep it out of the log and workbook.
                message = str(exc) if isinstance(exc, MabangApiError) else f"马帮请求失败（{type(exc).__name__}）"
                if len(periods) == 1:
                    raise MabangApiError(f"{label} {message}") from None
                part.error = message
                _emit(progress, f"{label} 失败，{message}")

    failed = sum(part.path is None for part in parts)
    warnings = sum(len(part.gaps) for part in parts)
    _emit(progress, "正在生成汇总工作簿…")
    summary_path = build_summary_workbook(run_dir, parts, period_label, multiple=len(periods) > 1)
    if warnings:
        _emit(progress, f"已保留 {warnings} 行已删除商品的销量明细，NCM 留空，详见「商品资料待核对」。")
    _emit(progress, f"工作簿已生成，成功 {len(parts) - failed} 项，失败 {failed} 项。文件保存在 {summary_path}")
    return GroupSalesReportResult(
        record_count=sum(part.row_count for part in parts),
        group_count=len(groups),
        csv_file_count=len(parts) - failed,
        output_file=summary_path,
        output_dir=run_dir,
        period_count=len(periods),
        warning_count=warnings,
        failed_count=failed,
    )


def decode_csv_content(content: bytes) -> str:
    if not content:
        raise MabangApiError("马帮导出返回空文件")
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8-sig", errors="replace")


def validate_sales_csv(content: bytes, context: str) -> None:
    text = decode_csv_content(content[:8192])
    if text.lstrip("\ufeff \r\n\t").startswith("<"):
        raise MabangApiError(f"{context} 导出结果不是 CSV")
    reader = csv.reader(StringIO(text))
    try:
        header = next(reader)
    except StopIteration as exc:
        raise MabangApiError(f"{context} 导出结果没有表头") from exc
    first_cell = (header[0] if header else "").lstrip("\ufeff").strip()
    if first_cell != "SKU":
        raise MabangApiError(f"{context} 导出表头异常: {header[:5]}")


def parse_number(value: str | None) -> float:
    text = str(value or "").strip().rstrip("\t").replace(",", "")
    if not text:
        return 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0


def parse_required_decimal(value: str | None, field_name: str, context: str) -> Decimal:
    text = str(value or "").strip().rstrip("\t").replace(",", "")
    if not text:
        raise MabangApiError(f"{context} {field_name}不是有效数字: {value!r}")
    try:
        parsed = Decimal(text)
    except InvalidOperation as exc:
        raise MabangApiError(f"{context} {field_name}不是有效数字: {value!r}") from exc
    if not parsed.is_finite():
        raise MabangApiError(f"{context} {field_name}不是有效数字: {value!r}")
    return parsed


def format_daily_average(quantity: Decimal, expected_days: int) -> str:
    try:
        value = (quantity / Decimal(expected_days)).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )
    except DecimalException as exc:
        raise MabangApiError(f"销量报表无法计算平均单天销量: 销售数量={quantity}") from exc
    return f"{value:.2f}\t"


def format_decimal(value: float, places: int = 4) -> str:
    if abs(value) < 0.0000001:
        return "0"
    return f"{value:.{places}f}"


def adjusted_header_for_row(header: list[str], row: list[str]) -> list[str]:
    adjusted = list(header)
    if "退款数量" in adjusted and len(row) == len(adjusted) - 1:
        adjusted.remove("退款数量")
    return adjusted


def row_dict_from_csv(header: list[str], row: list[str]) -> dict[str, str]:
    adjusted = adjusted_header_for_row(header, row)
    return {name: row[index] if index < len(row) else "" for index, name in enumerate(adjusted)}


def read_complete_sales_csv(
    content: bytes, context: str, *, allow_missing: tuple[str, ...] = (), classic_footer: bool = True,
) -> list[dict[str, str]]:
    """Validate the source schema before normalization can fill derived columns."""
    from backend.core.mabang_sales_report_classic import decimal_cell

    reader = csv.reader(StringIO(decode_csv_content(content)))
    header = [cell.lstrip("\ufeff").strip() for cell in next(reader, [])]
    required = set(TARGET_SALES_HEADERS) - {"平均单天销量", "平均销售价格"} - set(allow_missing)
    missing = required - set(header)
    if missing or len(header) != len(set(header)):
        raise MabangApiError(f"{context}导出列不完整或重复，缺少: {', '.join(sorted(missing))}")
    rows = []
    numeric = required - TEXT_COLUMNS - {"item_id"}
    for index, raw in enumerate(reader, start=2):
        if not raw or not any(cell.strip() for cell in raw):
            continue
        if classic_footer and raw[0].strip() in {"合计", "总计", "total"}:
            continue
        adjusted = adjusted_header_for_row(header, raw)
        if len(adjusted) != len(raw):
            raise MabangApiError(f"{context}明细列数不一致: row={index}")
        row = dict(zip(adjusted, raw))
        if not row.get("SKU", "").strip():
            raise MabangApiError(f"{context}商品标识为空: row={index}")
        for column in numeric:
            decimal_cell(row[column], f"{context} row={index} {column}")
        if row.get("平均销售价格", "").strip():
            decimal_cell(row["平均销售价格"], f"{context} row={index} 平均销售价格")
        rows.append(row)
    return rows


def normalize_status(value: str) -> str:
    text = str(value or "").strip()
    return "正常" if text == "正常销售" else text


def normalize_sales_csv(content: bytes, expected_days: int) -> bytes:
    if expected_days <= 0:
        raise ValueError("统计天数必须大于 0")

    text = decode_csv_content(content)
    reader = csv.reader(StringIO(text))
    try:
        header = [cell.lstrip("\ufeff") if index == 0 else cell for index, cell in enumerate(next(reader))]
    except StopIteration as exc:
        raise MabangApiError("马帮导出 CSV 没有表头") from exc
    missing_headers = [column for column in ("SKU", "销售数量") if column not in header]
    if missing_headers:
        raise MabangApiError(f"马帮导出 CSV 缺少必需列: {', '.join(missing_headers)}")

    output = StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(TARGET_SALES_HEADERS)
    for row in reader:
        if not row or not any(str(cell or "").strip() for cell in row):
            continue
        values = row_dict_from_csv(header, row)
        if values.get("SKU", "").strip() in {"合计", "总计", "total"} and not values.get("销售数量", "").strip():
            continue
        row_context = f"SKU={(values.get('SKU') or '-').strip()}"
        quantity_decimal = parse_required_decimal(values.get("销售数量"), "销售数量", row_context)
        order_income = parse_required_decimal(values.get("收入-订单金额") or "0", "收入-订单金额", row_context)
        daily_average_value = format_daily_average(quantity_decimal, expected_days)
        average_price_value = values.get("平均销售价格") or (
            f"{(order_income / quantity_decimal).quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP):.4f}\t"
            if quantity_decimal else "0\t"
        )
        normalized = []
        for column in TARGET_SALES_HEADERS:
            if column == "平均单天销量":
                normalized.append(daily_average_value)
            elif column == "平均销售价格":
                normalized.append(average_price_value)
            elif column == "状态":
                normalized.append(normalize_status(values.get(column, "")))
            else:
                normalized.append(values.get(column, ""))
        writer.writerow(normalized)
    return ("\ufeff" + output.getvalue()).encode("utf-8")


def build_form_data(label_id: str, start_date, end_date) -> dict[str, Any]:
    form_data = copy.deepcopy(BASE_FORM_DATA)
    form_data.update(
        {
            "historyType": "1",
            "platformOrShop": "country",
            "table": "country",
            "timeStart": f"{start_date:%Y-%m-%d} 00:00:00",
            "timeEnd": f"{end_date:%Y-%m-%d} 23:59:59",
            "timeKey": "payTime",
            "searchType": "stockSku",
            "operate": "eq",
            "moneyType": "RMB",
            "page": "1",
            "rowsPerPage": DEFAULT_ROWS_PER_PAGE,
            "shopLabelIds[]": str(label_id),
        }
    )
    return form_data


def export_group_csv(
    client: MabangClient,
    output_dir: Path,
    group: SalesGroup,
    period_label: str,
    start_date,
    end_date,
    progress: ProgressCallback | None = None,
    *,
    part: GroupExport | None = None,
) -> Path:
    output_path = output_dir / f"{safe_filename(group.name)}_{period_label}.csv"
    context = f"{group.name}_{period_label}"
    form_data = build_form_data(group.shop_label_id, start_date, end_date)
    export_file = client.download_product_sales_report_csv(
        url=REPORT_URL,
        params=REPORT_PARAMS,
        form_data=form_data,
        report_type="countryReports",
        platform_or_shop="country",
        allow_deleted_ncm_gap=part is not None,
    )
    content = export_file.content
    validate_sales_csv(content, context)
    modern = export_file.metadata.get("source") == "modern-product-sale-reports"
    rows = read_complete_sales_csv(content, context, classic_footer=not modern)
    if modern and len(rows) != export_file.metadata.get("total", len(rows)):
        raise MabangApiError(f"{context} 销量明细行数与马帮返回总数不一致")
    if not modern:
        from backend.core.mabang_sales_report_classic import verify_csv_rows

        note = verify_csv_rows(client, rows, url=REPORT_URL, params=REPORT_PARAMS,
                               form_data=form_data, referer=f"{BASE_URL}{REPORT_PAGE_PATH}", context=context,
                               export_snapshot=export_file.metadata.get("updateDateStr"))
        if note:
            _emit(progress, f"{group.name}：{note}")

    expected_days = (end_date - start_date).days + 1
    content = normalize_sales_csv(content, expected_days)
    validate_sales_csv(content, f"{context}_normalized")
    if part is not None:
        part.modern = modern
        part.totals = {
            col: sum((parse_required_decimal(row[col], col, context) for row in rows), Decimal(0))
            for col in TOTAL_FIELDS
        }
        part.gaps = export_file.metadata.get("ncm_gaps", [])
        part.row_count = len(rows)
        if part.gaps:
            _emit(progress, f"{group.name} 有 {len(part.gaps)} 行已删除商品未匹配到 NCM，保留销量和金额。")
    output_path.write_bytes(content)
    _emit(progress, f"{group.name} CSV 已生成: {output_path.name}")
    return output_path


def csv_text_for_workbook(path: Path) -> str:
    content = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            pass
    return content.decode("utf-8-sig", errors="replace")


def convert_cell(value: str, column_name: str):
    if value == "":
        return None
    if column_name in TEXT_COLUMNS:
        return value
    normalized = value.strip().replace(",", "")
    if re.fullmatch(r"-?\d+", normalized):
        try:
            return int(normalized)
        except ValueError:
            return value
    if re.fullmatch(r"-?(?:\d+\.\d*|\d*\.\d+)", normalized):
        try:
            return float(normalized)
        except ValueError:
            return value
    return value


def _distinct_groups(groups: Iterable[SalesGroup]) -> list[SalesGroup]:
    """Keep different category IDs separate even on a case-insensitive filesystem."""
    used = set()
    result = []
    for group in groups:
        name = group.name
        suffix = 1
        while safe_filename(name).casefold() in used:
            suffix += 1
            name = f"{group.name} ({group.id})" if suffix == 2 else f"{group.name} ({group.id}-{suffix})"
        used.add(safe_filename(name).casefold())
        result.append(SalesGroup(name, group.id))
    return result


def safe_sheet_name(name: str, used_names: set[str]) -> str:
    cleaned = re.sub(r"[\[\]:*?/\\]", "_", name).strip(" '") or "Sheet"
    base = cleaned[:31].rstrip("'")
    candidate = base
    index = 1
    while candidate.casefold() in used_names:
        suffix = f"_{index}"
        candidate = f"{base[:31 - len(suffix)]}{suffix}"
        index += 1
    used_names.add(candidate.casefold())
    return candidate


def _sheet(workbook, name, used_names, header, freeze="B2"):
    sheet = workbook.create_sheet(safe_sheet_name(name, used_names))
    sheet.freeze_panes = freeze
    widths = {"开始日期": 14, "结束日期": 14, "分类": 26, "SKU": 24, "主SKU": 24, "商品中文名": 34,
              "商品英文名": 34, "item_id": 24, "创建时间": 22, "原因": 42, "失败原因": 56, "分类 ID": 16}
    cells = []
    for index, title in enumerate(header, 1):
        sheet.column_dimensions[get_column_letter(index)].width = widths.get(title, 18)
        cell = WriteOnlyCell(sheet, value=title)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="20557D")
        cells.append(cell)
    sheet.append(cells)
    return sheet


def _append_row(sheet, values):
    # Literal names and identifiers from ERP must not turn into formulas.
    for index, value in enumerate(values):
        if isinstance(value, str) and value.startswith("="):
            cell = WriteOnlyCell(sheet, value=value)
            cell.data_type = "s"
            values[index] = cell
    sheet.append(values)


def append_csv_sheet(workbook: Workbook, path: Path, sheet_name: str, used_names: set[str]) -> None:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        header = next(reader)
        sheet = _sheet(workbook, sheet_name, used_names, header)
        for row in reader:
            _append_row(sheet, [convert_cell(cell, title) for title, cell in zip(header, row, strict=True)])


def _append_group_periods(workbook, group, parts, used_names):
    header = ["开始日期", "结束日期", *TARGET_SALES_HEADERS]
    last_column = get_column_letter(len(header))
    sheet = _sheet(workbook, group.name, used_names, header, "D2")
    written = 0
    for part in parts:
        prefix = [part.period.start.isoformat(), part.period.end.isoformat()]
        count = 0
        with part.path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.reader(stream)
            if next(reader) != TARGET_SALES_HEADERS:
                raise MabangApiError(f"{part.path.name} 汇总时表头不一致")
            for row in reader:
                if not part.modern and row[0].strip() in {"合计", "总计", "total"}:
                    continue
                if written == EXCEL_DATA_ROWS:
                    sheet.auto_filter.ref = f"A1:{last_column}{written + 1}"
                    sheet = _sheet(workbook, group.name, used_names, header, "D2")
                    written = 0
                values = [convert_cell(value, title) for title, value in zip(TARGET_SALES_HEADERS, row, strict=True)]
                _append_row(sheet, prefix + values)
                written += 1
                count += 1
        if count != part.row_count:
            raise MabangApiError(f"{part.path.name} 汇总时明细行数不一致")
    sheet.auto_filter.ref = f"A1:{last_column}{written + 1}"


def build_summary_workbook(
    output_dir: Path, parts: list[GroupExport], period_label: str, *, multiple: bool,
) -> Path:
    failed = sum(part.path is None for part in parts)
    suffix = "_未完整" if failed else ""
    summary_path = output_dir / f"菲律宾各组销量汇总_{period_label}{suffix}.xlsx"
    workbook = Workbook(write_only=True)
    used: set[str] = set()
    review = "商品资料待核对"
    needs_review = any(part.gaps for part in parts)
    if needs_review:
        used.add(review.casefold())
    if multiple:
        header = ["开始日期", "结束日期", "分类", "分类 ID", "导出状态", "商品行数", *TOTAL_FIELDS, "NCM 待核对", "失败原因"]
        summary = _sheet(workbook, "时段汇总", used, header, "D2")
        for part in parts:
            status = "失败" if part.path is None else ("已导出" if part.row_count else "无数据")
            # Blank failed amounts are deliberately distinct from verified zero sales.
            metrics = [part.row_count, *part.totals.values(), len(part.gaps)] if part.path else [None] * (len(TOTAL_FIELDS) + 2)
            _append_row(summary, [part.period.start.isoformat(), part.period.end.isoformat(), part.group.name,
                                  part.group.id, status, *metrics, part.error])
        summary.auto_filter.ref = f"A1:{get_column_letter(len(header))}{len(parts) + 1}"

    by_group: dict[SalesGroup, list[GroupExport]] = {}
    for part in parts:
        if part.path:
            by_group.setdefault(part.group, []).append(part)
    for group, exports in by_group.items():
        if multiple:
            _append_group_periods(workbook, group, exports, used)
        else:
            append_csv_sheet(workbook, exports[0].path, group.name, used)

    if needs_review:
        used.remove(review.casefold())
        sheet = _sheet(workbook, review, used, ["开始日期", "结束日期", "分类", "分类 ID", "SKU", "原商品 ID", "原因"], "D2")
        for part in parts:
            for sku, stock_id, reason in part.gaps:
                _append_row(sheet, [part.period.start.isoformat(), part.period.end.isoformat(), part.group.name,
                                    part.group.id, sku, str(stock_id), reason])
    temporary = summary_path.with_suffix(".xlsx.tmp")
    try:
        workbook.save(temporary)
        temporary.replace(summary_path)
    finally:
        workbook.close()
        temporary.unlink(missing_ok=True)
    return summary_path


def safe_filename(value: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\r\n\t]+', "_", value).strip(" .")
    return cleaned or "未命名"


def _default_groups() -> tuple[SalesGroup, ...]:
    return tuple(SalesGroup(name=item["name"], shop_label_id=item["shop_label_id"]) for item in DEFAULT_GROUPS)


def _load_groups_from_mabang_config() -> tuple[SalesGroup, ...]:
    from backend.runtime_paths import mabang_root

    config_path = (
        mabang_root()
        / "philippines"
        / "config"
        / "各组商品销量报表.yaml"
    )
    if not config_path.exists():
        return tuple()
    try:
        import yaml
    except ImportError:
        return tuple()
    try:
        payload = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except Exception:
        return tuple()
    groups = ((payload.get("process_config") or {}).get("groups")) or []
    result: list[SalesGroup] = []
    seen: set[str] = set()
    for item in groups:
        if not isinstance(item, dict):
            continue
        name = safe_text(item.get("name"))
        label_id = safe_text(item.get("shop_label_id"))
        if not name or not label_id or label_id in seen:
            continue
        seen.add(label_id)
        result.append(SalesGroup(name=name, shop_label_id=label_id))
    return tuple(result)


def _coerce_group_ids(value: Any) -> list[str]:
    if isinstance(value, str):
        values = [value]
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
    return result


def _emit(progress: ProgressCallback | None, message: str) -> None:
    if progress:
        progress(message)
