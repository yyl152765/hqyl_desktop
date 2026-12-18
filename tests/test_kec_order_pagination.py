"""Offline regression tests for KEC order lookups using synthetic page data."""
from unittest.mock import Mock, patch

import pytest

from backend.core.mabang_reconciliation_client import MabangApiError, MabangClient, MabangOrderInfo


def order(identity, number):
    return {"id": identity, "trackNumber": number, "platformOrderId": number}


def page(index, rows, *, total=3, capacity=2):
    return {
        "success": True,
        "orderDataList": rows,
        "page": str(index),
        "rowsPerPage": str(capacity),
        "pageCount": total,
        "hasMore": index * capacity < total,
    }


def client_for(*payloads):
    http = Mock()
    http.post.side_effect = [Mock(**{"json.return_value": payload}) for payload in payloads]
    client = MabangClient("https://example.invalid", client=http)
    client._order_page_key = "synthetic"
    client._order_tab_id = "1"
    return client


@pytest.fixture(params=["tracking", "platform"])
def lookup(request):
    if request.param == "tracking":
        return MabangClient.search_orders_by_tracking_numbers
    return MabangClient.search_orders_by_platform_order_ids


def test_batch_obeys_smaller_server_capacity_and_preserves_first_split_order(lookup):
    client = client_for(
        page(1, [order("1", "A"), order("2", "A")]),
        page(2, [{"orderId": "3", "platformOrderId": "B", "trackNumber": "B"}]),
    )
    result = lookup(client, ["A", "A", "B"])
    assert {k: v.order_id for k, v in result.items()} == {"A": "1", "B": "3"}
    requests = [call.kwargs["data"] for call in client.client.post.call_args_list]
    assert [data["page"] for data in requests] == ["1", "2"]
    assert all(data["OrderSearch.batchSearchValue"] == "A,B" for data in requests)
    tracking = lookup is MabangClient.search_orders_by_tracking_numbers
    expected_field = "Order.trackNumber" if tracking else "Order.platformOrderId"
    assert all(data["OrderSearch.batchSearch"] == expected_field for data in requests)
    assert all(data["rowsPerPage"] == ("100" if tracking else "500") for data in requests)


def test_batch_uses_the_requested_field_and_rejects_fuzzy_matches(lookup):
    row = {"id": "1", "trackNumber": "WAY", "platformOrderId": "PO"}
    number = "WAY" if lookup is MabangClient.search_orders_by_tracking_numbers else "PO"
    client = client_for(page(1, [row], total=1))
    assert lookup(client, [number])[number].order_id == "1"
    client = client_for(page(1, [row], total=1))
    with pytest.raises(MabangApiError, match="未指定"):
        lookup(client, [number[:-1]])


def test_exact_full_last_page_does_not_send_an_extra_request(lookup):
    client = client_for(page(1, [order("1", "A"), order("2", "B")], total=2))
    assert set(lookup(client, ["A", "B"])) == {"A", "B"}
    assert client.client.post.call_count == 1


@pytest.mark.parametrize("second", [
    page(2, [order("1", "B")]),
    page(2, [order("", "B")]),
    page(2, []),
    page(2, [order("3", "B")], total=4),
    page(1, [order("3", "B")]),
    dict(page(2, [order("3", "B")]), hasMore=True),
])
def test_invalid_next_page_never_returns_partial_results_or_looks_up_misses(lookup, second):
    client = client_for(page(1, [order("1", "A"), order("2", "A")]), second)
    with patch.object(client, "search_order_by_tracking_number") as single, pytest.raises(MabangApiError):
        lookup(client, ["A", "B"])
    single.assert_not_called()
    assert client.client.post.call_count == 2


@pytest.mark.parametrize("payload", [
    {"success": True, "orderDataList": [], "rowsPerPage": 100},
    {"success": False, "message": "synthetic-secret"},
    ["synthetic-secret"],
])
def test_invalid_or_missing_page_metadata_is_not_a_miss(lookup, payload):
    client = client_for(payload)
    with pytest.raises(MabangApiError) as caught:
        lookup(client, ["A"])
    assert "synthetic-secret" not in str(caught.value)


def test_only_verified_tracking_misses_trigger_single_lookups():
    client = client_for(page(1, [order("1", "A")], total=1))
    fallback = MabangOrderInfo("B", "P")
    with patch.object(client, "search_order_by_tracking_number", return_value=fallback) as single:
        result = client.search_orders_by_tracking_numbers(["A", "B", "B"])
    single.assert_called_once_with("B")
    assert result["B"] is fallback
    client = client_for(page(1, [], total=0))
    assert client.search_orders_by_tracking_numbers(["B"], fallback_single=False) == {}
    assert client.client.post.call_count == 1


def test_busy_response_retries_the_same_platform_order_page():
    client = client_for({"success": False, "message": "busy"}, page(1, [order("1", "A")], total=1))
    with patch("backend.core.mabang_reconciliation_client.time.sleep"):
        assert client.search_orders_by_platform_order_ids(["A"])["A"].order_id == "1"
    assert [call.kwargs["data"]["page"] for call in client.client.post.call_args_list] == ["1", "1"]
