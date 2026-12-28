"""Group-only NCM recovery and audit tests with synthetic MAS responses."""
import csv
from contextlib import closing, contextmanager
from urllib.parse import parse_qs
from unittest.mock import Mock, patch

import httpx
import pytest
from openpyxl import load_workbook

from backend.core import mabang_sales_metadata as metadata
from backend.core import mabang_sales_report as sales
from backend.core.mabang_client import MabangApiError, MabangClient
from backend.services import group_sales_report as group
from tests.test_sales_report_spa_contract import page, product


def master(sku, stock_id, ncm="000123"):
    return {"stockSku": sku, "id": str(stock_id), "stockNcm": ncm}


def reply(*products, missing=()):
    payload = {"success": True, "notFoundItems": [
        {"item": sku, "reason": "库存SKU不存在或者不满足搜索条件"} for sku in missing
    ]}
    if missing and not products:
        payload.update(returnfindstockId="", pageHtml=False)
    else:
        payload.update(stockData=list(products))
    return payload


@contextmanager
def stock_client(*responses):
    pending = iter(responses)
    requests = []

    def post(request):
        assert request.method == "POST" and str(request.url) == metadata.STOCK_QUERY
        data = parse_qs(request.content.decode(), keep_blank_values=True)
        requests.append(data["stockData"][0].splitlines())
        assert data["status"] == [""] and data["isBatchSearch"] == ["1"]
        return httpx.Response(200, json=next(pending))

    with httpx.Client(transport=httpx.MockTransport(post)) as http:
        client = MabangClient("https://example.invalid", client=http)
        client._sales_stock_referer = metadata.STOCK_ORIGIN
        client._sales_ncm_cache = {}
        client._modern_sales_report_available = True
        yield client, requests


def test_short_response_rechecks_only_gaps_and_reuses_verified_identity_for_this_login():
    with stock_client(reply(master("A", 10)), reply(master("B", 11)), reply(master("A", 12, "0099"))) as (client, calls):
        rows = [product(stockSku="A"), product(stockSku="B", stockid=11)]
        assert metadata.enrich_ncm(client, rows, allow_deleted=True) == []
        assert [r["ncm"] for r in rows] == ["000123", "000123"]
        second = [product(stockSku="A", stockid=12), product(stockSku="B", stockid=11, quantity=84)]
        metadata.enrich_ncm(client, second, allow_deleted=True)
        assert [r["ncm"] for r in second] == ["0099", "000123"]
        assert second[1]["quantity"] == 84
        assert calls == [["A", "B"], ["B"], ["A"]]


@pytest.mark.parametrize("status,allow_deleted,second", [
    (3, True, reply(missing=["X"])),
    (-1, False, reply(missing=["X"])),
    (-1, True, reply()),
    (-1, True, reply(missing=["Y"])),
    (-1, True, dict(reply(missing=["X"]), message="权限不足")),
    (-1, True, dict(reply(missing=["X"]), pageHtml="共 1 条")),
    (-1, True, dict(reply(missing=["X"]), errorCode="403")),
    (-1, True, dict(reply(missing=["X"]), notFoundItems=[{"item": "X", "reason": "其他"}])),
    (-1, True, reply(master("X", 22))),
    (-1, True, reply(master("Y", 10))),
    (-1, True, reply(master("X", 10), missing=["X"])),
])
def test_absent_stock_never_masks_unverified_or_active_products(status, allow_deleted, second):
    row = product(stockSku="X", status=status)
    with stock_client(reply(missing=["X"]), second) as (client, _), pytest.raises(MabangApiError):
        metadata.enrich_ncm(client, [row], allow_deleted=allow_deleted)
    assert row["ncm"] is None


def test_deleted_replacement_must_be_stable_and_an_active_mismatch_always_fails():
    for status in (3, -1):
        with stock_client(reply(master("X", 71)), reply(master("X", 72))) as (client, _), pytest.raises(MabangApiError):
            metadata.enrich_ncm(client, [product(stockSku="X", status=status)], allow_deleted=True)


def test_all_deleted_missing_response_can_omit_stock_data_only_with_precise_confirmation():
    with stock_client(reply(missing=["X"]), reply(missing=["X"])) as (client, calls):
        row = product(stockSku="X", status=-1)
        gaps = metadata.enrich_ncm(client, [row], allow_deleted=True)
        assert calls == [["X"], ["X"]]
        assert gaps[0][:2] == ("X", 10) and row["ncm"] is None


def test_reused_sku_keeps_active_ncm_and_deleted_identity_separate():
    active = product(stockSku="X", stockid=22)
    deleted = product(stockSku="X", stockid=11, status=-1)
    response = reply(master("X", 22))
    with stock_client(response, response) as (client, calls):
        gaps = metadata.enrich_ncm(client, [deleted, active], allow_deleted=True)
        assert calls == [["X"], ["X"]]
        assert active["ncm"] == "000123" and deleted["ncm"] is None
        assert len(gaps) == 1 and gaps[0][:2] == ("X", 11)
        with pytest.raises(MabangApiError, match="多个商品 ID"):
            metadata.enrich_ncm(client, [active, product(stockSku="X")], allow_deleted=True)


def test_real_export_flow_keeps_deleted_sales_and_refunds_and_identifies_unresolved_items(tmp_path):
    rows = [product(stockSku="A"), product(stockSku="B", stockid=11, status=-1, quantity=1),
            product(stockSku="C", stockid=12, status=-1, quantity=0, saleMoney=0, gross="-5.25"),
            product(stockSku="A", stockid=0, status=-1, quantity=0, saleMoney=0, gross="-2.25")]
    first = reply(master("A", 10), master("C", 88, "DO-NOT-BORROW"), missing=["B"])
    second = reply(master("C", 88, "DO-NOT-BORROW"), missing=["B"])
    with stock_client(first, second) as (client, requests):
        session = Mock()
        session.post.return_value = page(rows)
        client.login = Mock()
        job = group.GroupSalesReportQuery("u", "p", (group.SalesGroup("甲", "1"),),
                                          "2026-11-01", "2026-11-30", tmp_path)
        logs = []
        with patch.object(group, "MabangClient", return_value=client), patch.object(sales, "_session", return_value=session):
            result = group.run_group_sales_report(job, logs.append)
    assert requests == [["A", "B", "C"], ["B", "C"]]
    assert result.record_count == 4 and result.warning_count == 3
    assert any("商品资料待核对" in message for message in logs)
    with next(result.output_dir.glob("*.csv")).open(encoding="utf-8-sig", newline="") as stream:
        data = list(csv.DictReader(stream))
    assert [(r["SKU"], r["NCM"]) for r in data] == [("A", "000123"), ("B", ""), ("A", ""), ("C", "")]
    assert data[-1]["毛利"] == "-5.2500" and data[-1]["退款金额"] == "-2.0000"
    assert data[1]["销售数量"] == "1.0000"
    with closing(load_workbook(result.output_file, read_only=True)) as book:
        assert book.sheetnames == ["甲", "商品资料待核对"]
        assert len(list(book["甲"].values)) == 5
        _, *review = book["商品资料待核对"].values
        assert {r[4:6] for r in review} == {("B", "11"), ("C", "12"), ("A", "0")}
        assert any("ID 已变" in row[6] for row in review)
