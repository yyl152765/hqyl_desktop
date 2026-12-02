"""马帮订单高级搜索与原生六字段导出，复用桌面端的登录会话。"""
from __future__ import annotations

import time
from collections import Counter
from collections.abc import Iterator, Sequence
from datetime import datetime
from io import BytesIO
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from openpyxl import load_workbook

from backend.core import mabang_order_client as order_page
from backend.core.mabang_client import MabangApiError, MabangClient, decode_html_page
from backend.services.mabang_arrival_query import ExportTemplate, parse_export_template


HEADERS = ("店铺名", "订单编号", "商品总重量", "重量", "订单利润率", "退货标识")
EXPORT_PAGE = "/index.php?mod=order.exportOrderByTemplate&isCloud=2&tableBase=&os=&orderItemOrderBy=id+asc%2CstockId+asc"
EXPORT_ACTION = "/index.php?mod=order.doExportByTemplateData"
PAGE_SIZE = 500
EXPORT_BATCH = 2000
OrderKey = tuple[str, str]  # 店铺名、平台订单编号


def _true(value: Any) -> bool:
    return str(value).strip().lower() in {"true", "1"}


def _request_page(client: MabangClient, payload: dict) -> dict:
    for attempt in range(3):
        try:
            data = client.post_form_json(
                order_page.ORDER_QUERY_PATH, form_data=payload, referer=order_page.ORDER_PAGE_PATH,
                context="查询出库订单",
            )
            if attempt == 0 and not _true(data.get("success")):
                order_page._refresh_order_context_for_retry(client)
                payload["orderPageKey"] = client._order_page_key
                continue
            return data
        except (httpx.TimeoutException, httpx.NetworkError):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def _check_ship_time(value: Any, start: datetime, end: datetime) -> bool:
    # 列表经常只展示到分钟。秒级边界由高级搜索执行，只比较响应实际提供的精度。
    text = str(value or "").strip()
    try:
        stamp = datetime.fromisoformat(text)
        if len(text) == 16:
            return start.replace(second=0) <= stamp <= end
        return len(text) >= 19 and start <= stamp <= end
    except (ValueError, TypeError):
        return False


def order_batches(
    client: MabangClient, shops: Sequence[order_page.OrderShopInfo], start: datetime, end: datetime,
) -> Iterator[list[OrderKey]]:
    """每批店铺单独校验平台、发货时间和总订单数，按原生导出上限分批。"""
    if not shops:
        raise ValueError("请选择至少一家匹配的店铺")
    by_id = {shop.shop_id: shop for shop in shops}
    client.client.cookies.set("order_rows_per_page_data_cookie", str(PAGE_SIZE))
    filters = {
        "tabId": "222", "Order.orderStatus": "", "queryTime": "expressTime",
        "startTime1": start.isoformat(" "), "endTime1": end.isoformat(" "),
        "platformId[]": list(dict.fromkeys(shop.platform_id for shop in shops)),
        "Order.shops[]": list(by_id), "shopIdMultiple[]": list(by_id),
    }
    expected_total = None
    seen_ids: set[str] = set()
    batch: list[OrderKey] = []
    page = 1
    while True:
        payload = order_page._build_order_payload_base(client, page=page, rows_per_page=PAGE_SIZE)
        data = _request_page(client, {**payload, **filters})
        rows = data.get("orderDataList")
        if not _true(data.get("success")) or not isinstance(rows, list):
            raise MabangApiError("马帮订单查询失败，请确认账号有全部订单查询权限")
        try:
            # 马帮的 pageCount 是记录总数（分页栏的“共 N 条”），不是总页数。
            total, size, returned_page = (int(data[k]) for k in ("pageCount", "rowsPerPage", "page"))
        except (KeyError, TypeError, ValueError):
            raise MabangApiError("订单接口缺少有效的分页总数") from None
        if expected_total is None:
            expected_total = total
        if (total < 0 or size < 1 or total != expected_total or returned_page != page
                or len(rows) != min(size, total - len(seen_ids))):
            raise MabangApiError("订单分页条数发生变化或结果不完整，请重新导出")
        for row in rows:
            if not isinstance(row, dict):
                raise MabangApiError("马帮订单行格式异常")
            shop = by_id.get(str(row.get("shopId", "")))
            order_id = str(row.get("id") or "").strip()
            number = str(row.get("platformOrderId") or "").strip()
            if not shop or str(row.get("platformId", "")) != shop.platform_id or (
                str(row.get("shopIdText") or "").strip() != shop.shop_name
            ):
                raise MabangApiError("订单返回的店铺或平台与所选范围不符，请刷新店铺后重试")
            if not _check_ship_time(row.get("expressTime"), start, end):
                raise MabangApiError("订单返回的发货时间与所选范围不符")
            if not number or not order_id or order_id in seen_ids:
                raise MabangApiError("马帮订单缺少唯一编号或出现重复分页，请重新导出")
            seen_ids.add(order_id)
            batch.append((shop.shop_name, number))
            if len(batch) == EXPORT_BATCH:
                yield batch
                batch = []
        if len(seen_ids) == total:
            break
        page += 1
    if batch:
        yield batch


def load_weight_template(client: MabangClient) -> ExportTemplate:
    response = client.client.get(client._url(EXPORT_PAGE), headers={"Referer": client._url(order_page.ORDER_PAGE_PATH)})
    response.raise_for_status()
    html = decode_html_page(response)
    frame = BeautifulSoup(html, "html.parser").select_one("iframe[src*='order.exportOrderByTemplate']")
    if frame:
        response = client.client.get(urljoin(str(response.url), frame["src"]), headers={"Referer": str(response.url)})
        response.raise_for_status()
        html = decode_html_page(response)
    template = parse_export_template(html, page_url=str(response.url), context="订单导出")
    selected = []
    for name in HEADERS:
        matches = [field for field in template.fields if field.label == name]
        if len(matches) != 1:
            raise MabangApiError(f"马帮导出模板无法唯一确定「{name}」字段，请核对导出权限")
        selected.append(matches[0])
    return ExportTemplate(template.page_url, template.hidden_defaults, tuple(selected))


def _export_file(client: MabangClient, template: ExportTemplate, orders: Sequence[OrderKey]) -> bytes:
    endpoint = urljoin(template.page_url, EXPORT_ACTION)

    def step(payload: dict, stage: int) -> dict:
        data = client.post_form_json(endpoint, form_data={**payload, f"step{stage}": "1"},
                                     referer=template.page_url, context=f"马帮订单导出第 {stage} 步")
        if not _true(data.get("success")):
            raise MabangApiError(f"马帮订单导出第 {stage} 步失败，请核对导出权限或重试")
        return data

    codes = [field.code for field in template.fields]
    payload = dict(template.hidden_defaults)
    payload.update({
        "orderIds": "\n".join(dict.fromkeys(number for _, number in orders)),
        "fieldlabel": codes, "map-uq[]": codes, "map-name[]": list(HEADERS), "map-text[]": [""] * len(codes),
        "tableBase": "", "hbddgyxx": "1",
    })
    data = step(payload, 1)
    if not (data.get("file_url") or data.get("gourl")):
        sn = data.get("sn")
        tasks = str(data.get("subtask_num", ""))
        if str(data.get("success_type")) != "2" or not sn or not tasks.isdecimal() or int(tasks) < 1:
            raise MabangApiError("马帮未返回有效的订单导出任务")
        for sub in range(1, int(tasks) + 1):
            step({"sn": sn, "sub_no": str(sub)}, 2)
        data = step({"sn": sn}, 3)
        if _true(data.get("async")):
            task_id = data.get("taskId")
            if not task_id:
                raise MabangApiError("马帮未返回异步导出任务编号")
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                data = step({"sn": sn, "taskId": task_id}, 4)
                if _true(data.get("state")) and (data.get("file_url") or data.get("gourl")):
                    break
                time.sleep(1)
            else:
                raise MabangApiError("等待马帮生成订单导出文件超时")
    url = data.get("file_url") or data.get("gourl")
    if not url:
        raise MabangApiError("马帮未返回订单导出文件")
    response = client.client.get(urljoin(template.page_url, url), headers={"Referer": template.page_url})
    response.raise_for_status()
    return response.content


def read_weight_rows(content: bytes, orders: Sequence[OrderKey]) -> list[tuple]:
    expected = Counter(orders)
    numbers = {number for _, number in expected}
    try:
        book = load_workbook(BytesIO(content), read_only=True, data_only=True)
        try:
            if len(book.worksheets) != 1:
                raise MabangApiError("马帮订单导出工作表数量异常")
            rows = book.active.values
            if tuple(str(v or "").strip() for v in next(rows, ())) != HEADERS:
                raise MabangApiError("马帮导出文件的六个字段与所选模板不一致")
            result = []
            for row in rows:
                if not any(v is not None and v != "" for v in row):
                    continue
                shop, number = (str(v or "").strip() for v in row[:2])
                # 马帮按平台订单编号导出。同号订单也可能属于本批以外的其他店铺。
                if shop and (shop, number) not in expected and number in numbers:
                    continue
                result.append((shop, number, *row[2:]))
        finally:
            book.close()
    except MabangApiError:
        raise
    except Exception:
        raise MabangApiError("马帮返回的订单 Excel 无法读取，请重新导出") from None
    if Counter(row[:2] for row in result) != expected:
        raise MabangApiError(f"原生导出与查询的店铺和订单编号不一致（查询 {len(orders)} 单，导出 {len(result)} 行）")
    return result


def export_weight_rows(client: MabangClient, template: ExportTemplate, orders: Sequence[OrderKey]) -> list[tuple]:
    return read_weight_rows(_export_file(client, template, orders), orders)
