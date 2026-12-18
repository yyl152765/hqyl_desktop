"""The desktop order endpoints return record counts, not page counts."""
from unittest.mock import Mock, patch

import pytest

from backend.core import mabang_order_client as orders
from backend.core.mabang_client import MabangApiError
from backend.services import mabang_order_logistics_query as logistics
from backend.services import mabang_order_sku_export as sku


def page(index, items, total, capacity=200, **extra):
    return dict(success=True, page=index, pageCount=total, rowsPerPage=capacity, orderDataList=items, **extra)


@pytest.mark.parametrize("count", [0, 199, 200, 400, 401])
def test_sku_lookup_full_last_page_and_verified_missing_orders(count):
    numbers = [f"PO-{n}" for n in range(count)]
    records = [dict(id=n + 1, platformOrderId=number) for n, number in enumerate(numbers)]
    pages = [page(i // 200 + 1, records[i:i + 200], count, hasMore=i + 200 < count)
             for i in range(0, max(count, 1), 200)]
    with patch.object(orders, "_request_order_json", side_effect=pages) as post:
        hits, missing = sku._batch_search_orders(Mock(), [*numbers, "UNKNOWN"], rows_per_page=200)
    assert [o.platform_order_id for o in hits] == numbers
    assert missing == ["UNKNOWN"]
    assert [c.kwargs["payload"]["page"] for c in post.call_args_list] == [str(p["page"]) for p in pages]
    assert all(c.kwargs["payload"]["orderCursorMode"] == "1" for c in post.call_args_list)


@pytest.mark.parametrize("module", [sku, logistics])
def test_order_split_packages_keep_both_rows_when_server_limits_page_size(module):
    pages = [
        page(1, [dict(id="1", platformOrderId="PO-1")], 2, 1),
        page(2, [dict(id="2", platformOrderId="PO-1")], 2, 1, hasMore="false"),
    ]
    with patch.object(orders, "_request_order_json", side_effect=pages):
        hits, missing = module._batch_search_orders(Mock(), ["PO-1", "PO-2"], rows_per_page=200)
    assert len(hits) == 2 and missing == ["PO-2"]


@pytest.mark.parametrize("module, job_class, runner", [
    (sku, sku.OrderSkuExportJob, sku.run_mabang_order_sku_export),
    (logistics, logistics.OrderLogisticsQueryJob, logistics.run_mabang_order_logistics_query),
])
def test_internal_order_cannot_replace_another_batch_result(module, job_class, runner, tmp_path):
    job = job_class("user", "pass", ("PO-1", "PO-2"), tmp_path)
    pages = [page(1, [dict(id="same", platformOrderId=number)], 1) for number in job.order_numbers]
    with (
        patch.object(module, "MAX_ORDERS_PER_BATCH", 1),
        patch.object(module, "MabangClient"),
        patch.object(orders, "_get_order_page_html", return_value=""),
        patch.object(orders, "_parse_order_context"),
        patch.object(orders, "_request_order_json", side_effect=pages),
        pytest.raises(MabangApiError, match="不同查询批次"),
    ):
        runner(job)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("module", [sku, logistics])
@pytest.mark.parametrize("last", [
    page(2, [], 2, 1),
    page(2, [dict(id="1", platformOrderId="PO-1")], 2, 1),
    page(2, [dict(id="2", platformOrderId="OTHER")], 2, 1),
    page(2, [dict(id="2", platformOrderId="PO-2")], 2, 1, exactTotal=False),
    page(2, [dict(id="2", platformOrderId="PO-2")], 2, 1, hasMore=True),
    page(1, [dict(id="2", platformOrderId="PO-2")], 2, 1),
    page(2, [dict(id="2", platformOrderId="PO-2")], 2, 2),
])
def test_bad_order_pages_are_never_returned_as_not_found(module, last):
    first = page(1, [dict(id="1", platformOrderId="PO-1")], 2, 1)
    with patch.object(orders, "_request_order_json", side_effect=[first, last]), pytest.raises(MabangApiError):
        module._batch_search_orders(Mock(), ["PO-1", "PO-2"], rows_per_page=200)


def test_sample_order_missing_second_page_fails_instead_of_exporting_first():
    first = page(1, [dict(id="1", platformOrderId="PO-1", shopId="S")], 2, 1)
    with patch.object(orders, "_fetch_order_page", side_effect=[first, page(2, [], 2, 1)]), pytest.raises(MabangApiError):
        orders.fetch_orders_with_retry(Mock(), ["S"], "2026-01-01 00:00:00", "2026-01-01 23:59:59", max_retries=0)


def item_html(quantity):
    return (
        '<tr><td><a class="SkuNumber">SKU-1</a>'
        f'<b>× <span class="stock-product-nums">{quantity}</span></b>'
        '<span data-field="productName">商品</span></td><td data-field="sellPrice">3</td></tr>'
    )


def test_actual_unit_multiplier_and_order_summary_match():
    order = orders.OrderRecord(order_id="1", platform_order_id="PO", raw={"order_ellipsis_title": "商品个数：7"})
    with patch.object(orders, "_fetch_order_item_html_map", return_value={"1": item_html(2) + item_html(5)}):
        items = sku._fetch_items_for_orders(Mock(), [order], batch_size=30)
    details = sku.aggregate_detail_rows([order], items)
    assert [(r.quantity, r.amount) for r in details] == [(7, 21)]
    assert sku.build_unique_rows(details)[0].total_quantity == 7


def test_current_and_legacy_quantity_must_agree_and_price_keeps_thousands():
    order = orders.OrderRecord(order_id="1", platform_order_id="PO")
    html = item_html(2).replace("</tr>", '<td data-field="quantity">2.0</td></tr>').replace(">3<", ">1,300.25<")
    items = orders._parse_item_rows(html, order)
    assert sku.aggregate_detail_rows([order], {"1": items})[0].amount == 2600.5
    with pytest.raises(MabangApiError):
        orders._parse_item_rows(html.replace(">2.0<", ">1<"), order)


def test_primary_stock_summary_has_priority_over_alternative_summary():
    order = orders.OrderRecord(order_id="1", platform_order_id="PO", raw={
        "order_ellipsis_title": "商品个数: 2", "order_ellipsis_other_title": "商品个数: 1",
    })
    assert orders._parse_item_rows(item_html(2), order)[0].quantity == "2"
    with pytest.raises(MabangApiError):
        orders._parse_item_rows(item_html(1), order)


def test_check_secondary_order_total_and_never_export_missing_price_as_zero():
    order = orders.OrderRecord(order_id="1", platform_order_id="PO", raw={
        "order_ellipsis_title": "其他信息", "order_ellipsis_other_title": "商品个数: 2",
    })
    with pytest.raises(MabangApiError):
        orders._parse_item_rows(item_html(1), order)
    items = orders._parse_item_rows(item_html(2).replace(">3<", "><"), order)
    with pytest.raises(MabangApiError):
        sku.aggregate_detail_rows([order], {"1": items})
    assert sku.aggregate_detail_rows([order], {"1": items}, require_price=False)[0].quantity == 2


@pytest.mark.parametrize("result", [
    {}, {"wrong-id": item_html(2)}, {"1": ""}, {"1": item_html("")}, {"1": item_html("unknown")},
    {"1": item_html(0)}, {"1": item_html(1)}, {"1": item_html(2) + '<tr><td><a class="SkuNumber">Other</a></td></tr>'},
])
def test_absent_incomplete_or_mismatched_items_block_both_exports(result):
    order = orders.OrderRecord(order_id="1", platform_order_id="PO", raw={"order_ellipsis_title": "商品个数: 2"})
    with patch.object(orders, "_fetch_order_item_html_map", return_value=result):
        with pytest.raises(MabangApiError):
            sku._fetch_items_for_orders(Mock(), [order], batch_size=30)
        with pytest.raises(MabangApiError):
            orders.fetch_order_items(Mock(), [order])
