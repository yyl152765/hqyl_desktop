"""Validate native Mabang income detail pages before producing any report."""
from __future__ import annotations

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Mapping

from bs4 import BeautifulSoup


def income_page_info(page_html: str) -> tuple[int | None, int, int | None, tuple[int, int] | None]:
    text = BeautifulSoup(str(page_html or ""), "html.parser").get_text(" ", strip=True)
    page_match = re.search(r"(\d+)\s*/\s*(\d+)\s*页", text)
    count_match = re.search(r"共\s*([\d,]+)\s*条", text)
    range_match = re.search(r"当前显示第\s*([\d,]+)\s*-\s*([\d,]+)\s*条", text)
    bounds = None
    if range_match:
        bounds = (int(range_match[1].replace(",", "")), int(range_match[2].replace(",", "")))
    page_count = int(page_match.group(2)) if page_match else 1
    total_count = int(count_match.group(1).replace(",", "")) if count_match else None
    return int(page_match.group(1)) if page_match else None, page_count, total_count, bounds


def parse_income_pagination(page_html: str) -> tuple[int, int | None]:
    _, pages, total, _ = income_page_info(page_html)
    return pages, total


def _checked_detail_page(
    payload: dict[str, Any], page: int, first_page_size: int | None = None, *, allow_empty: bool = False,
) -> tuple[list[dict[str, Any]], int, int]:
    current, pages, total, bounds = income_page_info(str(payload.get("pageHtml") or ""))
    if total is None:
        raise RuntimeError(f"无法读取马帮收支明细第 {page} 页总条数")
    raw = payload.get("exportData")
    if not isinstance(raw, list) or any(not isinstance(row, dict) for row in raw):
        raise RuntimeError(f"马帮收支明细第 {page} 页缺少有效明细列表")
    # Mabang appends one totals-only object without an order number. A
    # detail with a blank number must not be discarded as if it were a footer.
    rows = list(raw)
    if rows:
        last = rows[-1]
        totals = {"itemTotal", "quantityTotal", "shippingTotal", "refundCost"}
        identifiers = {"platformOrder", "shopName", "stockSku", "orderId"}
        if str(last.get("platformOrder") or "").strip() == "合计" or (
            totals.issubset(last) and identifiers.isdisjoint(last)
        ):
            rows.pop()
    if any(str(row.get("platformOrder") or "").strip() in {"", "合计"} for row in rows):
        raise RuntimeError(f"马帮收支明细第 {page} 页缺少订单编号")
    if allow_empty and total == 0 and not rows and page == 1 and current in (None, 0, 1) and pages in (0, 1):
        return [], 1, 0
    if not rows or not total:
        raise RuntimeError(f"马帮收支明细第 {page} 页为空，请确认月份和店铺范围")
    # A single page may display just the count. Accept it only if every
    # detail is accounted for. Multi-page results must echo each page.
    if current is None:
        if page != 1 or len(rows) != total:
            raise RuntimeError(f"马帮收支明细第 {page} 页缺少分页信息")
    elif current != page or not page <= pages <= total:
        raise RuntimeError(f"马帮收支明细第 {page} 页返回的页码异常：{current}/{pages}")
    if bounds is not None:
        offset = (page - 1) * (first_page_size or len(rows))
        if bounds != (offset + 1, offset + len(rows)) or bounds[1] > total:
            raise RuntimeError(f"马帮收支明细第 {page} 页显示范围与返回的明细不一致")
    return rows, pages, total


def _detail_page_fingerprint(rows: list[dict[str, Any]], fields: Mapping[str, str]) -> bytes:
    # Ignore presentation-only fields such as row numbers in the response.
    # Different details of the same order must remain distinct.
    digests = []
    for row in rows:
        detail = [row.get(key) for key in fields]
        encoded = json.dumps(detail, ensure_ascii=False, sort_keys=True, default=str).encode()
        digests.append(hashlib.sha256(encoded).digest())
    return hashlib.sha256(b"".join(sorted(digests))).digest()


def fetch_checked_income_pages(
    fetch_page: Callable[[int], dict[str, Any]], *, fields: Mapping[str, str], max_pages: int,
    concurrency: int, progress: Callable[[str], None] | None, allow_empty: bool = False,
) -> tuple[list[dict[str, Any]], int, int]:
    first_rows, page_count, expected_count = _checked_detail_page(fetch_page(1), 1, allow_empty=allow_empty)
    if page_count > max_pages:
        raise RuntimeError(f"马帮收支明细页数超过保护上限：{page_count}")
    if progress:
        progress(f"马帮收支明细共 {expected_count} 条，{page_count} 页")
    page_rows = {1: first_rows}
    if page_count > 1:
        seen_pages = {_detail_page_fingerprint(first_rows, fields): 1}
        with ThreadPoolExecutor(max_workers=max(1, min(int(concurrency), 8))) as executor:
            futures = {executor.submit(fetch_page, page): page for page in range(2, page_count + 1)}
            for future in as_completed(futures):
                page = futures[future]
                rows, pages, total = _checked_detail_page(future.result(), page, len(first_rows))
                if (pages, total) != (page_count, expected_count):
                    raise RuntimeError(f"马帮收支明细第 {page} 页的总页数或总条数发生变化，请重新采集")
                fingerprint = _detail_page_fingerprint(rows, fields)
                if fingerprint in seen_pages:
                    raise RuntimeError(f"马帮收支明细第 {page} 页与第 {seen_pages[fingerprint]} 页完全重复")
                seen_pages[fingerprint] = page
                page_rows[page] = rows
                if progress:
                    progress(f"马帮收支明细第 {page}/{page_count} 页完成，{len(rows)} 条")

    rows = [row for page in sorted(page_rows) for row in page_rows[page]]
    if len(rows) != expected_count:
        raise RuntimeError(f"马帮收支明细不完整，页面总数 {expected_count}，实际获取 {len(rows)}")
    return rows, page_count, expected_count
