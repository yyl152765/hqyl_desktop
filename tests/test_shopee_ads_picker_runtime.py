import logging
import sys
import unittest
from pathlib import Path


RUNTIME = Path(__file__).resolve().parents[1] / "runtime" / "superbrowser_process"
sys.path.insert(0, str(RUNTIME))

from util.shopee_ads_store_selection import (
    matching_sheet_row,
    run_with_sheet_alias,
    select_sheet_targets,
    selected_sheet_alias,
    verify_selected_stores,
)


class PickerRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.log = logging.getLogger(__name__)
        self.warehouse = {"browserId": 1, "browserName": "运营甲-示例仓发泰国001", "platformName": "Shopee-中国卖家中心"}
        self.next_store = {**self.warehouse, "browserId": 2, "browserName": "运营甲-示例仓发泰国0010"}
        self.clicked = {"store_id": "1", "store_name": self.warehouse["browserName"], "platform_name": self.warehouse["platformName"]}

    def target(self, sheet_rows, *, skipped=(), other=None):
        catalog = [self.warehouse, other or self.next_store]
        selected = verify_selected_stores(catalog, [self.clicked])
        eligible = [{"shop_name": name, "recharge_amount": amount} for name, amount in sheet_rows.items() if name not in skipped]
        return select_sheet_targets(self.log, catalog, selected, eligible, list(sheet_rows), "th")

    def test_verifies_id_name_and_platform(self):
        self.assertEqual(verify_selected_stores([self.next_store, self.warehouse], [self.clicked]), [self.warehouse])
        for key, replacement in [("browserId", 3), ("browserName", self.next_store["browserName"]), ("platformName", "Lazada")]:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "已变化"):
                verify_selected_stores([{**self.warehouse, key: replacement}], [self.clicked])
        with self.assertRaisesRegex(ValueError, "至少勾选"):
            verify_selected_stores([self.warehouse], [])

    def test_country_number_alias_uses_complete_number_and_only_selected_shop(self):
        targets, aliases, amounts = self.target({"TH0010": 9000, "泰国001": 1200})
        self.assertEqual(targets, [self.warehouse])
        self.assertEqual(aliases, {self.clicked["store_name"]: "泰国001"})
        self.assertEqual(amounts, {self.clicked["store_name"]: "1200"})

    def test_number_alias_requires_one_owner_across_full_catalog(self):
        ordinary = {**self.next_store, "browserName": "运营乙-泰国001"}
        with self.assertRaisesRegex(ValueError, "无法唯一对应"):
            self.target({"TH001": 1200}, other=ordinary)
        targets, aliases, amounts = self.target({"TH001": 100, "示例仓发泰国001": 1200}, other=ordinary)
        self.assertEqual(targets, [self.warehouse])
        self.assertEqual(aliases, {self.clicked["store_name"]: "示例仓发泰国001"})
        self.assertEqual(amounts, {self.clicked["store_name"]: "1200"})

    def test_preserves_plan_skip_when_alternative_alias_is_eligible(self):
        self.assertEqual(self.target({"示例仓发泰国001": 1200, "TH001": 100}, skipped={"示例仓发泰国001"}), ([], {}, {}))
        with self.assertRaisesRegex(ValueError, "多个钉钉充值行"):
            self.target({"泰国001": 1200, "TH001": 100}, skipped={"泰国001"})

    def test_selected_sheet_row_may_move_but_may_not_switch_alias(self):
        name = self.clicked["store_name"]
        self.assertEqual(matching_sheet_row([["TH0010"], ["TH001"]], name, "TH001", "th"), 3)
        with self.assertRaisesRegex(ValueError, "充值行已变化"):
            matching_sheet_row([["泰国001"]], name, "TH001", "th")
        with self.assertRaisesRegex(ValueError, "充值行已变化"):
            matching_sheet_row([["TH001"], ["TH001"]], name, "TH001", "th")

    def test_alias_is_scoped_to_the_worker_call(self):
        self.assertEqual(run_with_sheet_alias("TH001", selected_sheet_alias.get), "TH001")
        self.assertIsNone(selected_sheet_alias.get())

    def test_custom_status_does_not_reuse_a_different_store_row(self):
        from main.shopee import my_shopee_ads_recharge_operator_service as my_service
        from main.shopee import th_shopee_ads_recharge_operator_service as th_service

        name = self.clicked["store_name"]
        rows = [[name, "", "1200"], ["泰国001", "", "1200"]]
        for service in [th_service, my_service]:
            with self.subTest(service=service.SITE_CODE):
                self.assertEqual(service._find_custom_status_target_row(rows, name, "1200"), 3)
                self.assertEqual(service._find_custom_status_target_row(rows, name, "1200", exact_store=True), 2)
