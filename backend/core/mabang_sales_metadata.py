"""Product-master NCM enrichment for the MAS sales DTO, which returns null NCM.

Uses the stock page's native, read-only 500-SKU batch contract. It does not
read legacy sales reports or replace any sales, cost, refund or profit value.
"""
from __future__ import annotations

from urllib.parse import urlencode, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from backend.core.mabang_client import MabangApiError

STOCK_PAGE = "/index.php?mod=stock.list&searchStatus=3"
STOCK_ORIGIN = "https://private-amz.mabangerp.com"
STOCK_QUERY = STOCK_ORIGIN + "/index.php?mod=stock.getStockList"
BATCH_SIZE = 500


def _open_stock_page(client) -> str:
    try:
        outer = client.client.get(client._url(STOCK_PAGE))
        if outer.status_code != 200:
            raise MabangApiError(f"商品资料入口被拒绝: HTTP={outer.status_code}")
        soup = BeautifulSoup(outer.text, "html.parser")
        frame = soup.find("iframe", id="iframeContent") or soup.find("iframe", src=True)
        target = urljoin(str(outer.url), frame.get("src", "") if frame else "")
        parsed = urlsplit(target)
        if (parsed.scheme != "https" or parsed.hostname != "private-amz.mabangerp.com"
                or parsed.port not in (None, 443) or parsed.username or parsed.password or parsed.path != "/index.php"):
            raise MabangApiError("商品资料入口不符合已验证的地址契约")
        response = client.client.get(target, headers={"Referer": str(outer.url)})
        if response.status_code != 200 or 'name="stockData"' not in response.text:
            raise MabangApiError("商品资料批量查询入口不可用")
        # Never retain the SSO query in diagnostics or public metadata.
        return STOCK_ORIGIN + STOCK_PAGE
    except httpx.HTTPError:
        raise MabangApiError("商品资料入口网络异常") from None
    except ValueError:
        raise MabangApiError("商品资料入口地址无效") from None


def _lookup_batch(client, referer: str, batch: list[str]) -> tuple[dict[str, tuple[str, object]], set[str]]:
    form = {"searchKey": "Stock_stockSku", "operate": "=", "searchValue": batch[0] if len(batch) == 1 else "",
            "status": "", "isBatchSearch": "1", "selecttype": "stockSku", "stockData": "\n".join(batch),
            "page": "1", "rowsPerPage": "500", "warehouseMold": "all", "stockOrderby": ""}
    try:
        response = client.client.post(STOCK_QUERY, content=urlencode(form), headers={
            "Referer": referer, "Origin": STOCK_ORIGIN,
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest",
        })
    except httpx.HTTPError:
        raise MabangApiError("商品资料批量查询网络异常") from None
    if response.status_code != 200:
        raise MabangApiError(f"商品资料批量查询被拒绝: HTTP={response.status_code}")
    try:
        payload = response.json()
    except ValueError:
        raise MabangApiError("商品资料批量查询返回非 JSON") from None
    if (not isinstance(payload, dict) or payload.get("success") is not True
            or payload.get("error") or payload.get("errorCode")):
        raise MabangApiError("商品资料批量查询结构无效或无权限")
    # A native all-miss response omits stockData. A bare empty page, an
    # unrecognized reason, or an error must never stand in for SKU evidence.
    requested = set(batch)
    missing = set()
    notices = payload.get("notFoundItems", [])
    if not isinstance(notices, list):
        raise MabangApiError("商品资料未命中明细格式无效")
    for item in notices:
        sku = item.get("item") if isinstance(item, dict) else None
        if (not isinstance(sku, str) or sku not in requested or sku in missing
                or item.get("reason") != "库存SKU不存在或者不满足搜索条件"):
            raise MabangApiError("商品资料未命中明细无法核实")
        missing.add(sku)
    products = payload.get("stockData")
    if "stockData" not in payload and missing == requested and (
        "hasData" not in payload and payload.get("returnfindstockId") == "" and payload.get("pageHtml") is False
    ):
        products = []
    if (not isinstance(products, list) or (not products and payload.get("hasData") is True)
            or (missing and any(word in str(payload.get("message", "")) for word in ("登录", "权限不足", "请求失败", "系统异常")))):
        raise MabangApiError("商品资料批量查询结构无效或无权限")
    found = {}
    for product in products:
        if not isinstance(product, dict):
            raise MabangApiError("商品资料明细格式无效")
        sku = str(product.get("stockSku") or "")
        stock_id = str(product.get("id") or "")
        if sku not in requested or not stock_id.isascii() or not stock_id.isdecimal() or int(stock_id) <= 0:
            raise MabangApiError("商品资料 SKU/商品 ID 不匹配，不能猜选")
        if sku in found or sku in missing or "stockNcm" not in product:
            raise MabangApiError("商品资料重复、矛盾或缺少 NCM 字段")
        found[sku] = (stock_id, product["stockNcm"])
    return found, missing


def enrich_ncm(client, rows: list[dict], *, allow_deleted: bool = False) -> list[tuple[str, int, str]]:
    """Return confirmed gaps only to a group report with a review sheet."""
    # A group job uses one login across periods. Reuse verified master data
    # by both identifiers only, never negative results or sales measures.
    cache = getattr(client, "_sales_ncm_cache", {}) if allow_deleted else {}
    deleted = set()
    active = {}
    pending = {}
    for row in rows:
        sku, stock_id = row["stockSku"], row.get("stockid", 0)
        if allow_deleted and str(row.get("status")) == "-1":
            deleted.add((sku, stock_id))
        elif stock_id > 0 and active.setdefault(sku, stock_id) != stock_id:
            raise MabangApiError("商品资料同 SKU 对应多个商品 ID，不能猜选")
        if stock_id > 0 and row.get("ncm") is None and (sku, stock_id) not in cache:
            if not sku or "\n" in sku or "\r" in sku:
                raise MabangApiError("商品资料 SKU 无法用于批量查询")
            pending.setdefault(sku, []).append(stock_id)

    unresolved = {}
    if pending:
        referer = getattr(client, "_sales_stock_referer", None)
        if referer is None:
            referer = _open_stock_page(client)
            client._sales_stock_referer = referer

        def query(skus: list[str], size: int) -> dict[tuple[str, int], str]:
            # Reused SKUs can appear for both the deleted and new IDs in one
            # period. A current master must never fill a different identity.
            gaps = {}
            for offset in range(0, len(skus), size):
                batch = skus[offset:offset + size]
                found, misses = _lookup_batch(client, referer, batch)
                for sku in batch:
                    for stock_id in pending[sku]:
                        key = (sku, stock_id)
                        if key in cache:
                            continue
                        if sku not in found:
                            gaps[key] = "not_found" if sku in misses else ""
                        elif found[sku][0] == str(stock_id):
                            cache[key] = found[sku][1]
                        elif key in deleted:
                            gaps[key] = found[sku][0]
                        else:
                            raise MabangApiError("商品资料 SKU/商品 ID 不匹配，不能猜选")
            return gaps

        first = query(list(pending), BATCH_SIZE)
        if first:
            unresolved = query(list(dict.fromkeys(sku for sku, _ in first)), 50)
            if any(key not in deleted or not reason or reason != first[key] for key, reason in unresolved.items()):
                raise MabangApiError(f"商品资料批量结果不完整，补查后仍有 {len(unresolved)} 条无法核实，不能生成报表")

    gaps = []
    for row in rows:
        if row.get("ncm") is not None:
            continue
        key = (row["stockSku"], row.get("stockid", 0))
        if key in cache:
            row["ncm"] = cache[key]
        elif key in deleted:
            if not key[1]:
                reason = "已删除，销量记录无有效商品 ID"
            elif unresolved[key] == "not_found":
                reason = "已删除，复查未找到商品资料"
            else:
                reason = "已删除，复查同名 SKU 的商品 ID 已变"
            gaps.append((*key, reason))
    return gaps
