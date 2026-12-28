"""Synthetic checks for batch exports across independent payment periods."""
import csv
from calendar import monthrange
from contextlib import closing
from datetime import date
from unittest.mock import patch

import httpx
import pytest
from openpyxl import load_workbook

from backend.core.mabang_client import MabangApiError, MabangExportFile
from backend.services import group_sales_report as group
from tests.sales_report_fixtures import page_payload, sales_csv, sales_row


def period(start, end):
    return {"start_date": start, "end_date": end}


JAN = period("2024-01-01", "2024-01-31")


def payload(root, periods, ids=("1",)):
    return {"username": "test", "password": "test", "group_ids": list(ids),
            "output_dir": str(root), "periods": periods}


def modern_export(rows):
    return MabangExportFile("sales.csv", "csv", "", sales_csv(rows), {"source": "modern-product-sale-reports"})


def run_export(root, periods, download, names=("甲组",), pages=None, *, monthly=False):
    options = [{"id": str(i), "name": name} for i, name in enumerate(names, 1)]
    data = payload(root, periods, [g["id"] for g in options])
    if monthly:
        data["period_mode"] = "monthly"
    with patch.object(group, "get_group_options", return_value=options):
        job = group.validate_group_sales_payload(data)
    with patch.object(group, "MabangClient") as factory:
        client = factory.return_value.__enter__.return_value
        client.download_product_sales_report_csv.side_effect = download
        client._post_sales_report.side_effect = pages
        result = group.run_group_sales_report(job)
    factory.assert_called_once()
    client.login.assert_called_once_with("test", "test")
    return result


@pytest.mark.parametrize("periods", [
    None, [], JAN, [None], [{}], [period("2024-02-01", "2024-02-30")],
    [period("2024-04-01", "2024-03-31")], [JAN, JAN],
    [period("2024-01-31", "2024-02-01"), JAN],
])
def test_invalid_periods_fail_before_login(tmp_path, periods):
    with patch.object(group, "get_group_options") as lookup, pytest.raises(ValueError):
        group.validate_group_sales_payload(payload(tmp_path, periods))
    lookup.assert_not_called()


def test_ambiguous_single_and_multiple_periods_are_rejected(tmp_path):
    with patch.object(group, "get_group_options") as lookup, pytest.raises(ValueError):
        group.validate_group_sales_payload({**payload(tmp_path, [JAN]), **JAN})
    lookup.assert_not_called()


def test_monthly_cutoff_controls_request_dates_and_daily_sales_in_both_outputs(tmp_path):
    months = [period("2026-11-01", "2026-11-30"), period("2026-12-01", "2026-12-31")]
    ends = []

    def download(*, form_data, **kwargs):
        ends.append(form_data["timeEnd"])
        return modern_export([sales_row(quantity="280")])

    with patch.object(group, "_report_today", return_value=date(2026, 12, 28)):
        result = run_export(tmp_path, months, download, monthly=True)
    assert ends == ["2026-11-30 23:59:59", "2026-12-28 23:59:59"]
    assert "20261101_20261228" in result.output_file.name
    csv_path, = result.output_dir.glob("*_20261201_20261228.csv")
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        assert float(next(csv.DictReader(stream))["平均单天销量"]) == 10
    with closing(load_workbook(result.output_file, read_only=True)) as book:
        header, *rows = book["甲组"].values
        assert [r[1] for r in rows] == ["2026-11-30", "2026-12-28"]
        assert [r[header.index("平均单天销量")] for r in rows] == [9.33, 10]


def test_monthly_cutoff_skips_future_months_but_leaves_custom_ranges_unchanged():
    months = [period(f"2024-{m:02}-01", f"2024-{m:02}-{monthrange(2024, m)[1]}") for m in range(1, 13)]
    with patch.object(group, "_report_today", return_value=date(2024, 3, 1)):
        parsed = group._parse_periods({"period_mode": "monthly", "periods": months})
        assert [p.end for p in parsed] == [date(2024, 1, 31), date(2024, 2, 29), date(2024, 3, 1)]
        assert parsed[-1].start == parsed[-1].end
        assert group._parse_periods({"periods": months})[-1].end == date(2024, 12, 31)
        assert group._parse_periods(months[2])[0].end == date(2024, 3, 31)
        with pytest.raises(ValueError, match="尚未开始"):
            group._parse_periods({"period_mode": "monthly", "periods": months[3:]})


def test_full_leap_year_uses_each_month_once_per_group(tmp_path):
    months = [period(f"2024-{m:02}-01", f"2024-{m:02}-{monthrange(2024, m)[1]}") for m in range(1, 13)]
    requests = []

    def download(*, form_data, **kwargs):
        assert form_data["timeKey"] == "payTime"
        label = form_data["shopLabelIds[]"]
        requests.append((form_data["timeStart"], form_data["timeEnd"], label))
        return modern_export([sales_row("000" + label, quantity="29", item_id="000123456789012345678")])

    result = run_export(tmp_path, months[::-1], download, names=("甲组", "乙组"))
    assert requests == [(p["start_date"] + " 00:00:00", p["end_date"] + " 23:59:59", label)
                        for p in months for label in ("1", "2")]
    assert (result.period_count, result.group_count, result.record_count, result.csv_file_count) == (12, 2, 24, 24)
    files = list(result.output_dir.rglob("*.csv"))
    assert len(files) == 24
    for path in files:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            assert next(csv.reader(stream)) == group.TARGET_SALES_HEADERS
    with closing(load_workbook(result.output_file, read_only=True)) as book:
        assert len(list(book["时段汇总"].values)) == 25
        for label, name in enumerate(("甲组", "乙组"), 1):
            header, *rows = book[name].values
            assert list(header) == ["开始日期", "结束日期", *group.TARGET_SALES_HEADERS]
            assert [r[:3] for r in rows] == [(p["start_date"], p["end_date"], f"000{label}") for p in months]
            assert rows[1][header.index("item_id")] == "000123456789012345678"
            assert [float(row[header.index("平均单天销量")]) for row in rows[:3]] == [0.94, 1, 0.94]


def test_disjoint_periods_keep_empty_result_and_exclude_classic_footer_from_totals(tmp_path):
    prior = period("2023-11-01", "2023-11-03")
    row = sales_row(quantity="3", income="12.34", 退款金额="1.25", 毛利="-0.15")
    footer = {**row, "SKU": "合计"}
    downloads = [MabangExportFile("sales.csv", "csv", "", sales_csv(rows)) for rows in ([row, footer], [])]
    result = run_export(tmp_path, [JAN, prior], downloads, pages=[page_payload([row]), page_payload([])])
    assert (result.period_count, result.csv_file_count, result.record_count) == (2, 2, 1)
    with closing(load_workbook(result.output_file, read_only=True)) as book:
        header, first, second = book["时段汇总"].values
        fields = ["开始日期", "结束日期", "商品行数", "销售数量", "收入-订单金额", "退款金额", "毛利"]
        assert [first[header.index(k)] for k in fields] == ["2023-11-01", "2023-11-03", 1, 3, 12.34, 1.25, -0.15]
        assert [second[header.index(k)] for k in fields] == ["2024-01-01", "2024-01-31", 0, 0, 0, 0, 0]


def test_single_period_preserves_layout_without_overwriting_same_name_groups(tmp_path):
    downloads = [modern_export([sales_row(sku)]) for sku in ("001", "002")]
    result = run_export(tmp_path, [JAN], downloads, names=("同名", "同名"))
    assert (result.period_count, result.record_count, result.csv_file_count) == (1, 2, 2)
    skus = []
    for path in result.output_dir.rglob("*.csv"):
        with path.open(encoding="utf-8-sig", newline="") as stream:
            skus.append(next(csv.DictReader(stream))["SKU"])
    assert sorted(skus) == ["001", "002"]
    with closing(load_workbook(result.output_file, read_only=True)) as book:
        assert len(book.worksheets) == 2
        assert sorted(sheet["A2"].value for sheet in book) == ["001", "002"]
        assert all(list(next(sheet.values)) == group.TARGET_SALES_HEADERS for sheet in book)


def test_partial_periods_keep_later_exports_and_never_report_failed_amounts_as_zero(tmp_path):
    periods = [JAN, period("2024-02-01", "2024-02-03"), period("2024-03-01", "2024-03-31")]
    downloads = [httpx.ReadTimeout("private-url"), MabangApiError("商品资料异常"), modern_export([sales_row("total")])]
    result = run_export(tmp_path, periods, downloads)
    assert (result.csv_file_count, result.failed_count, result.record_count) == (1, 2, 1)
    assert "未完整" in result.output_file.name
    with closing(load_workbook(result.output_file, read_only=True)) as book:
        header, *rows = book["时段汇总"].values
        assert [row[header.index("销售数量")] for row in rows] == [None, None, 1]
        assert "private-url" not in str(rows) and "商品资料异常" in str(rows)
        assert list(book["甲组"].values)[1][2] == "total"


def test_overflow_rolls_into_another_sheet_without_losing_period_or_text(tmp_path):
    downloads = [modern_export([sales_row("=TEST")]), modern_export([sales_row("0002")])]
    with patch.object(group, "EXCEL_DATA_ROWS", 1):
        result = run_export(tmp_path, [JAN, period("2024-02-01", "2024-02-02")], downloads)
    with closing(load_workbook(result.output_file)) as book:
        assert book["甲组"]["C2"].data_type == "s" and book["甲组"]["C2"].value == "=TEST"
        assert book["甲组_1"]["C2"].value == "0002"
        assert book["甲组_1"]["A2"].value == "2024-02-01"
