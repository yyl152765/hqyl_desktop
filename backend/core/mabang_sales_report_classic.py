"""Validated classic report pagination shared by desktop sales services.

The page's filtered detail rows are authoritative; tableFoot and SKU membership
in a separately filtered export are not filtered financial totals.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from typing import Any, Iterator

from bs4 import BeautifulSoup, Tag

from backend.core.mabang_client import MabangApiError

TOTAL_PATTERN = re.compile(r"共\s*([\d,]+)\s*条")
MAX_TOTAL = 1_000_000


def _has_empty_placeholder(payload: dict[str, Any]) -> bool:
    """Recognize the actual classic zero-result row, never a missing body."""
    content = payload.get("tableContent")
    if not isinstance(content, str) or "alert-nodata" not in content or "group-nodata" not in content:
        return False
    soup = BeautifulSoup(content, "html.parser")
    rows = soup.find_all("tr")
    if len(rows) != 1:
        return False
    cells = rows[0].find_all("td", recursive=False)
    if len(cells) != 1 or cells[0].has_attr("data-field"):
        return False
    cell = cells[0]
    placeholder = cell.select_one("div.alert.alert-nodata.group-nodata")
    colspan = str(cell.get("colspan", ""))
    return (colspan.isdecimal() and int(colspan) > 1 and placeholder is not None
            and placeholder.get_text(" ", strip=True) == "暂无数据"
            and cell.get_text(" ", strip=True) == "暂无数据"
            and cell.find(attrs={"data-field": True}) is None
            and cell.find("a", attrs={"data-stock-id": True}) is None)


def decimal_cell(value: object, context: str) -> Decimal:
    text = str(value if value is not None else "").strip().replace(",", "")
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise MabangApiError(f"{context}不是有效数字") from None
    if not number.is_finite() or abs(number) > Decimal("1e20"):
        raise MabangApiError(f"{context}不是有效数字")
    return number


def report_total(payload: dict[str, Any], context: str) -> int:
    if payload.get("success") is not True or not isinstance(payload.get("pageHtml"), str):
        raise MabangApiError(f"{context}缺少有效分页总数")
    text = BeautifulSoup(payload["pageHtml"], "html.parser").get_text(" ", strip=True)
    match = TOTAL_PATTERN.search(text)
    if not match:
        if not payload["pageHtml"].strip() and _has_empty_placeholder(payload):
            return 0
        raise MabangApiError(f"{context}无法读取报表总数")
    total = int(match.group(1).replace(",", ""))
    if total > MAX_TOTAL:
        raise MabangApiError(f"{context}总行数超出范围")
    return total


def detail_rows(payload: dict[str, Any], context: str) -> list[Tag]:
    if not isinstance(payload.get("tableContent"), str):
        raise MabangApiError(f"{context}缺少明细字段")
    if _has_empty_placeholder(payload):
        return []
    soup = BeautifulSoup(payload["tableContent"], "html.parser")
    return [row for row in soup.find_all("tr") if row.find("td")]


def field_text(row: Tag, field: str, context: str) -> str:
    cell = row.find("td", attrs={"data-field": field})
    if cell is None:
        raise MabangApiError(f"{context}缺少字段 {field}")
    return cell.get_text(" ", strip=True)


def row_sku(row: Tag) -> str:
    product = row.find("a", attrs={"data-stock-id": True})
    if product is not None:
        return product.get_text(" ", strip=True)
    raise MabangApiError("销量明细缺少商品身份，不能把主 SKU 当作明细 SKU")


def _form_values(form: Any) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    for key, value in (form.items() if hasattr(form, "items") else form):
        values.setdefault(str(key).removesuffix("[]"), []).extend(
            str(v) for v in (value if isinstance(value, (list, tuple)) else [value])
        )
    return values


def validate_filter_echo(payload: dict[str, Any], form: Any, context: str) -> None:
    echo = payload.get("postdata")
    if echo is None:
        return
    if not isinstance(echo, dict):
        raise MabangApiError(f"{context}筛选回显结构无效")
    expected = _form_values(form)
    for key in ("shopLabelIds", "stockWarehouseId", "developid", "saleid", "moneyType", "timeKey", "timeStart", "timeEnd"):
        if key not in expected:
            continue
        actual = echo.get(key)
        if key in {"developid", "saleid"} and actual is None:
            # countryReports resolves personnel arrays to these SQL-filter
            # strings in its response (observed with the bound account).
            resolved = echo.get({"developid": "developIdIn", "saleid": "saleIdIn"}[key])
            if isinstance(resolved, str):
                actual = resolved.split(",") if resolved else []
        values = [str(v) for v in (actual if isinstance(actual, list) else [actual])]
        requested = expected[key]
        if key in {"timeStart", "timeEnd"}:
            # Classic PHP appends the day boundary a second time in its echo.
            values = [v[:19] for v in values]
        if sorted(values) != sorted(requested):
            raise MabangApiError(f"{context}筛选回显不一致: {key}")


def iter_report_pages(client: Any, *, url: str, params: dict, form_data: Any,
                      referer: str, context: str, page_size: int = 2000,
                      max_pages: int = 500, first_payload: dict | None = None,
                      ) -> Iterator[tuple[dict, list[Tag]]]:
    expected_total = None
    snapshot = None
    seen_pages: set[str] = set()
    seen_identities: set[tuple[str, str]] = set()
    for page in range(1, max_pages + 1):
        pairs = [(k, v) for k, v in (form_data.items() if hasattr(form_data, "items") else form_data)
                 if k not in {"page", "rowsPerPage"}]
        pairs.extend((("page", str(page)), ("rowsPerPage", str(page_size))))
        request = dict(pairs) if hasattr(form_data, "items") else pairs
        payload = first_payload if page == 1 and first_payload is not None else client._post_sales_report(
            url=url, params=params, form_data=request, referer=referer,
        )
        total = report_total(payload, context)
        validate_filter_echo(payload, request, context)
        current = payload.get("updateDateStr")
        if expected_total is None:
            expected_total, snapshot = total, current
            if total > page_size and (not isinstance(current, str) or not current.strip()):
                raise MabangApiError(f"{context}多页查询缺少统计快照")
            if (total + page_size - 1) // page_size > max_pages:
                raise MabangApiError(f"{context}收入分页超过 {max_pages} 页，已中止")
        if total != expected_total or current != snapshot:
            raise MabangApiError(f"{context}分页期间总数或统计快照发生变化")
        rows = detail_rows(payload, context)
        expected = min(page_size, max(0, total - (page - 1) * page_size))
        if len(rows) != expected:
            raise MabangApiError(f"{context}分页不完整: page={page} 预期={expected} 实际={len(rows)}")
        signature = []
        for row in rows:
            sku = row_sku(row)
            product = row.find("a", attrs={"data-stock-id": True})
            identity = (str(product.get("data-stock-id")) if product else "", sku)
            if not sku or identity in seen_identities:
                raise MabangApiError(f"{context}存在重复或无效商品明细")
            seen_identities.add(identity)
            signature.append((identity, [td.get_text(" ", strip=True) for td in row.find_all("td")[1:]]))
        fingerprint = hashlib.sha256(json.dumps(signature, ensure_ascii=False).encode()).hexdigest()
        if rows and fingerprint in seen_pages:
            raise MabangApiError(f"{context}返回重复分页")
        seen_pages.add(fingerprint)
        yield payload, rows
        if page * page_size >= total:
            return
    raise MabangApiError(f"{context}分页超出上限")


# Repeated data-field values follow the visible classic table's column order.
INCOME_COLUMNS = ("收入-订单金额", "收入-运费", "收入-其他收入", "收入-补贴金额", "收入-合计")
EXPENSE_COLUMNS = ("支出-商品成本", "支出-运费", "支出-包材费", "支出-平台费", "支出-转帐费", "支出-头程费",
                   "支出-FBA费用", "支出-优惠券", "支出-其他费用", "支出-其他支出", "支出-测评费", "支出-合计")
SINGLE_COLUMNS = {"主SKU": "salesSkuNewId", "状态": "status", "统一成本价": "defaultCost", "重量(单位:g)": "weight",
                  "库存": "stockQuantity", "创建时间": "timeCreated", "销售员": "sale", "开发员": "develop",
                  "关联订单数": "orderNum", "销售数量": "quantity", "支出-VAT税费": "vatTaxation",
                  "退款订单数": "refundNum", "退款商品数": "itemRefundNum", "退款金额": "refundMoney",
                  "退款率%": "returnRate", "毛利": "gross", "毛利率%": "grossRate"}


def table_sales_row(row: Tag, context: str = "商品仓库报表") -> dict[str, str]:
    result = {"SKU": row_sku(row)}
    for column, field in SINGLE_COLUMNS.items():
        result[column] = field_text(row, field, context)
    for field, columns in (("income", INCOME_COLUMNS), ("expenditure", EXPENSE_COLUMNS)):
        cells = row.find_all("td", attrs={"data-field": field})
        if len(cells) != len(columns):
            raise MabangApiError(f"{context} {field} 列结构不完整")
        result.update(zip(columns, (cell.get_text(" ", strip=True) for cell in cells)))
    product = row.find("a", attrs={"data-stock-id": True})
    if product is None:
        raise MabangApiError(f"{context}缺少商品身份")
    info = product.find_parent("td")
    names = info.select("p[title]")
    if len(names) != 2:
        raise MabangApiError(f"{context}商品名称结构无效")
    result["商品中文名"], result["商品英文名"] = (cell.get("title", "") for cell in names)
    return result


def _same_deleted_refund(csv_row: dict[str, str], query_row: Tag, context: str) -> bool:
    """Check the classic zero-ID refund's entire product and financial signature."""
    page = table_sales_row(query_row, context)
    if page["状态"] != "已删除" or page["商品中文名"] or page["商品英文名"]:
        return False
    for field in ("itemId", "salesSkuNewId"):
        cell = query_row.find("td", attrs={"data-field": field})
        if cell is None or cell.get("data-test") or cell.get_text(" ", strip=True) not in {"", "--"}:
            return False
    for column in ("创建时间", "销售员", "开发员"):
        if csv_row[column].strip() != "--" or page[column] != "--":
            return False

    # A zero stock ID cannot identify a sale. Only the observed refund-only
    # shape is comparable, including costs, all fees, rates and signed gross.
    refund_fields = {"退款订单数", "退款商品数", "退款金额", "毛利"}
    numeric = ("统一成本价", "重量(单位:g)", "库存", "关联订单数", "销售数量", *INCOME_COLUMNS,
               *EXPENSE_COLUMNS, "支出-VAT税费", "退款订单数", "退款商品数", "退款金额", "退款率%", "毛利", "毛利率%")
    for column in numeric:
        amount = decimal_cell(page[column], context)
        if amount != decimal_cell(csv_row[column], context) or (amount and column not in refund_fields):
            return False
    refund = decimal_cell(page["退款金额"], context)
    if (decimal_cell(page["退款订单数"], context) <= 0 or decimal_cell(page["退款商品数"], context) <= 0
            or not refund or decimal_cell(page["毛利"], context) != -refund):
        return False
    if decimal_cell(field_text(query_row, "quantityAvg", context), context):
        return False
    return all(not decimal_cell(csv_row[k], context) for k in ("平均单天销量", "平均销售价格")
               if csv_row.get(k, "").strip())


def verify_csv_rows(client: Any, rows: list[dict[str, str]], *, url: str, params: dict,
                    form_data: Any, referer: str, context: str, export_snapshot: str | None = None) -> str | None:
    """Compare the complete SKU multiset and financial values, for any row count."""
    columns = (("销售数量", "quantity"), ("收入-订单金额", "income"), ("毛利", "gross"))
    deleted_without_master = []
    if params.get("mod") == "reports.countryReports":
        deleted_without_master = [
            r for r in rows if r["状态"].strip() == "已删除"
            and not any(r[k].strip() for k in ("商品中文名", "商品英文名", "主SKU", "item_id", "NCM"))
        ]
    allow_refund_check = len(deleted_without_master) == 1
    normal_statuses = {"正常销售", "正常"}
    expected: Counter = Counter()
    normal_product_keys = set()
    for r in rows:
        key = (r["SKU"].strip(), *(decimal_cell(r[c], context) for c, _ in columns))
        expected[key] += 1
        if allow_refund_check and r["状态"].strip() in normal_statuses:
            normal_product_keys.add(key)
    actual: Counter = Counter()
    matched_product_skus: set[str] = set()
    zero_id_count = 0
    zero_id_row = None
    zero_id_key = None
    for payload, page_rows in iter_report_pages(client, url=url, params=params, form_data=form_data, referer=referer, context=context):
        total = report_total(payload, context)
        if total != len(rows):
            raise MabangApiError(f"{context}导出行数与查询不一致，可能被截断（CSV={len(rows)} 查询={total}）")
        query_snapshot = payload.get("updateDateStr")
        if export_snapshot and query_snapshot and export_snapshot != query_snapshot:
            allow_refund_check = False
        for row in page_rows:
            product = row.find("a", attrs={"data-stock-id": True})  # validated by iter_report_pages
            sku = product.get_text(" ", strip=True)
            key = (sku, *(decimal_cell(field_text(row, f, context), context) for _, f in columns))
            actual[key] += 1
            if allow_refund_check:
                stock_id = str(product["data-stock-id"])
                if stock_id == "0":
                    zero_id_count += 1
                    if zero_id_count == 1:
                        zero_id_key, zero_id_row = key, deepcopy(row)
                elif key in normal_product_keys and stock_id.isascii() and stock_id.isdecimal() and stock_id.strip("0"):
                    status = row.find("td", attrs={"data-field": "status"})
                    if status is not None and status.get_text(" ", strip=True) in normal_statuses:
                        matched_product_skus.add(sku)
    if expected == actual:
        return None

    csv_only = expected - actual
    query_only = actual - expected
    if (allow_refund_check and zero_id_count == 1 and csv_only.total() == query_only.total() == 1
            and zero_id_key in query_only and actual[zero_id_key] == 1):
        csv_key = next(iter(csv_only))
        csv_sku, query_sku = csv_key[0], zero_id_key[0]
        if (expected[csv_key] == 1 and csv_sku != query_sku and csv_key[1:] == zero_id_key[1:]
                and {csv_sku, query_sku} <= matched_product_skus):
            candidate = deleted_without_master[0]
            if candidate["SKU"].strip() == csv_sku and _same_deleted_refund(candidate, zero_id_row, context):
                return "1 条已删除商品的历史退款在马帮两个来源显示不同 SKU。退款及毛利等数值已核对，报表保留官方 CSV 的原始 SKU 和金额。"

    differences = []
    for index, label in enumerate(("SKU", *(column for column, _ in columns))):
        csv_keys, query_keys = Counter(), Counter()
        for unmatched, keys in ((csv_only, csv_keys), (query_only, query_keys)):
            for row_key, count in unmatched.items():
                key = row_key[0] if index == 0 else (row_key[0], row_key[index])
                keys[key] += count
        difference = sum((csv_keys - query_keys).values())
        if difference:
            dimension = label if index == 0 else f"SKU+{label}"
            differences.append(f"{dimension}={difference}")
    diagnosis = ("各项单独核对一致，同一 SKU 下的指标组合不同"
                 if not differences else "单侧差异行数：" + "，".join(differences))
    raise MabangApiError(
        f"{context}导出行数相同但与筛选明细不一致（CSV={len(rows)} 查询={sum(actual.values())}），"
        f"各有 {sum(csv_only.values())} 行未匹配。{diagnosis}"
    )
