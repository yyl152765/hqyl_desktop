"""Exercise automatic ad budgets without opening a wallet or a real sheet."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime" / "superbrowser_process"))
from implement.shopee import ads_budget_guard as guard


class BudgetSheet:
    """Recalculate row 3 from the formulas actually submitted to the adapter."""

    columns = "ABCDEFGHIJKLMNOPQR"

    def __init__(self, site="vn", *, stale=None, recharge="=ROUND(F3-N3,-4)"):
        self.site = site
        self.stale = stale
        self.cells = dict.fromkeys(self.columns, "")
        self.cells.update(A="示例店", C=site, N="0", O=recharge)

    def get_sheet_row_count(self, *args):
        return 3

    def safe_read_range(self, *args, select):
        row = self.cells.copy()
        if row["F"] and select == "values":
            days, digits = re.fullmatch(r"=ROUND\(E3\*(\d+),-(\d+)\)", row["F"]).groups()
            row["E"] = Decimal(row["D"]) / 7
            row["F"] = (row["E"] * int(days)).quantize(Decimal(f"1E{digits}"), rounding=ROUND_HALF_UP)
            if self.stale == "value":
                row["F"] += 100
            if row["O"].startswith("="):
                row["O"] = (row["F"] - Decimal(row["N"])).quantize(Decimal("1E4"), rounding=ROUND_HALF_UP)
        elif row["F"] and self.stale == "formula":
            row["F"] = "=ROUND(E3*10,-2)"
        values = [row[column] for column in self.columns]
        return [[], values] if args[-1] == "A2:R3" else [values]

    def safe_update_range(self, *args, number_format):
        address, values = args[-2:]
        start, end = re.fullmatch(r"([A-R])3:([A-R])3", address).groups()
        columns = self.columns[self.columns.index(start):self.columns.index(end) + 1]
        self.cells.update(zip(columns, values[0], strict=True))


def sync(sheet, **options):
    now = datetime.now(timezone(timedelta(hours=7)))
    snapshot = dict(
        site_code=sheet.site, currency="VND" if sheet.site == "vn" else "IDR",
        timezone="GMT+7", parser_version="test", refresh_evidence={"verified": True},
        collected_at=now.isoformat(), balance_captured_at=now.isoformat(),
        start_date=(now.date() - timedelta(days=7)).isoformat(),
        end_date=(now.date() - timedelta(days=1)).isoformat(),
        amount=703325, text="703325",
    )
    with patch.object(guard, "READBACK_INTERVAL_SECONDS", 0):
        return guard.sync_verified_ads_budget(
            dtd=sheet, access_token="", union_id="", doc_id="", sheet_name="test",
            site_code=sheet.site, store_name="示例店", expense_snapshot=snapshot,
            balance=500000, balance_text="500000", **options,
        )


class BudgetDaysTests(unittest.TestCase):
    def test_competing_payment_during_collection_is_not_overwritten_by_error_handler(self):
        for site in ("vn", "id"):
            with self.subTest(site=site):
                sheet = BudgetSheet(site)
                original = sheet.safe_update_range

                def concurrent_write(*args, number_format):
                    original(*args, number_format=number_format)
                    if args[-2] == "P3:P3":
                        sheet.cells["R"] = "支付待核验：另一笔付款"

                with patch.object(sheet, "safe_update_range", side_effect=concurrent_write):
                    result = sync(sheet)
                self.assertFalse(result["ready"])
                self.assertEqual(sheet.cells["R"], "支付待核验：另一笔付款")
                self.assertEqual(sheet.cells["D"], "")

    def test_previous_day_success_still_allows_new_budget(self):
        for site in ("vn", "id"):
            with self.subTest(site=site):
                sheet = BudgetSheet(site)
                sheet.cells.update(Q="2000-01-01", R="余额复查确认支付成功！")
                self.assertTrue(sync(sheet)["ready"])

    def test_days_drive_formula_local_budget_and_payment_decision(self):
        # Daily spend is 100475. At 14 days, 1406650 rounds to different site budgets.
        for site, days, digits, budget, recharge in (
            ("vn", 14, -2, 1406700, 910000), ("vn", 3, -2, 301400, 0),
            ("id", 14, -4, 1410000, 910000), ("id", 3, -4, 300000, 0),
        ):
            with self.subTest(site=site, days=days):
                sheet = BudgetSheet(site)
                result = sync(sheet, budget_days=days)
                self.assertTrue(result["ready"], result["reasons"])
                self.assertEqual(sheet.cells["E"], "=D3/7")
                self.assertEqual(sheet.cells["F"], f"=ROUND(E3*{days},{digits})")
                self.assertEqual(sheet.cells["O"], "=ROUND(F3-N3,-4)")
                self.assertEqual(sheet.cells["P"], "需充值" if recharge else "无需充值")
                self.assertIn(f"{days}天预算", sheet.cells["R"])
                self.assertEqual(result["audit"]["budget_days"], days)
                self.assertEqual(result["local_budget"], budget)
                self.assertEqual(result["is_recharge"], bool(recharge))
                self.assertEqual(result["recharge_amount"], recharge)

    def test_omitted_days_keep_original_site_defaults(self):
        for site, digits, budget in (("vn", -2, 1004800), ("id", -4, 1000000)):
            with self.subTest(site=site):
                sheet = BudgetSheet(site)
                result = sync(sheet)
                self.assertTrue(result["ready"], result["reasons"])
                self.assertEqual(sheet.cells["F"], f"=ROUND(E3*10,{digits})")
                self.assertEqual(result["audit"]["budget_days"], 10)
                self.assertEqual(result["local_budget"], budget)

    def test_invalid_days_cannot_write_formulas_or_release_payment(self):
        for days in (0, -1, 1.5, True, "", "1+2", 2**53):
            with self.subTest(days=days):
                sheet = BudgetSheet()
                result = sync(sheet, budget_days=days)
                self.assertFalse(result["ready"])
                self.assertFalse(result["is_recharge"])
                self.assertFalse(any(sheet.cells[col] for col in "DEF"))

    def test_valid_days_but_unsafe_budget_cannot_release_payment(self):
        sheet = BudgetSheet()
        result = sync(sheet, budget_days=2**53 - 1)
        self.assertFalse(result["ready"])
        self.assertFalse(result["is_recharge"])
        self.assertIn("预算超过", sheet.cells["R"])
        self.assertEqual(sheet.cells["F"], "")

    def test_stale_formula_or_value_blocks_payment(self):
        for stale in ("formula", "value"):
            with self.subTest(stale=stale):
                sheet = BudgetSheet(stale=stale)
                result = sync(sheet, budget_days=14)
                self.assertFalse(result["is_recharge"])
                self.assertIsNone(result["recharge_amount"])
                self.assertEqual(sheet.cells["P"], "待核验")

    def test_manual_recharge_is_preserved_and_requires_review(self):
        sheet = BudgetSheet(recharge="910000")
        result = sync(sheet, budget_days=14)
        self.assertFalse(result["ready"])
        self.assertEqual(sheet.cells["F"], "=ROUND(E3*14,-2)")
        self.assertEqual(sheet.cells["O"], "910000")
        self.assertEqual(sheet.cells["P"], "待核验")


if __name__ == "__main__":
    unittest.main()
