import unittest

from backend.services.lazada_withdrawal_catalog import build_crossborder_catalog, legacy_aliases, normalize_legacy_name


class CatalogTests(unittest.TestCase):
    def test_four_sites_and_all_three_transport_shapes(self):
        records = [
            {"browserId": "1", "browserName": "负责人-LZ跨境菲律宾001-仓码PH004", "platformName": "Lazada-全球(CN)"},
            {"storeId": "2", "storeName": "LZ跨境马来02", "platformName": "Lazada-全球(CN)"},
            {"store_id": "3", "store_name": "LZ跨境泰国03", "platform_name": "Lazada-全球(CN)"},
            {"browserOauth": "stable-browser-handle", "browserName": "LZ跨境越南14", "platform": "Lazada-全球(CN)"},
        ]
        result = build_crossborder_catalog(records)
        self.assertEqual(result["counts"], {"PH": 1, "MY": 1, "TH": 1, "VN": 1})
        self.assertEqual(result["pending"], [])
        self.assertNotIn("browserOauth", result["selected"][0])

    def test_unclassified_stores_without_explicit_master_identity_stay_pending(self):
        records = [
            {"browserId": "1", "browserName": "跨境未定站点", "platformName": "Lazada-全球(CN)"},
            {"browserId": "2", "browserName": "菲律宾001", "platformName": "Lazada-全球(CN)"},
            {"browserId": "3", "browserName": "LZ跨境泰国01", "platformName": "Lazada-未知"},
            {"browserId": "4", "browserName": "LZ跨境泰国越南01", "platformName": "Lazada-全球(CN)"},
        ]
        result = build_crossborder_catalog(records)
        self.assertEqual(result["pending_count"], 4)
        self.assertEqual(result["selected_count"], 0)

    def test_countryless_explicit_master_accounts_are_traceably_excluded(self):
        names = ("LZ跨境示例甲主", "负责人-LZ跨境示例乙主", "LZ跨境主账号", "LZ跨境主账户", "LZ跨境主帳號")
        rows = [{"store_id": str(index), "store_name": name, "platform_name": "Lazada-全球(CN)"}
                for index, name in enumerate(names, 1)]
        result = build_crossborder_catalog(rows)
        self.assertEqual(result["selected_count"], 0)
        self.assertEqual(result["pending_count"], 0)
        self.assertEqual(result["excluded_count"], len(names))
        self.assertTrue(all(item["reason"] == "主账号不参与统计" for item in result["excluded"]))
        self.assertTrue(all(item["identity_basis"] for item in result["excluded"]))

    def test_country_stores_containing_master_word_are_not_excluded(self):
        names = ("LZ跨境越南示例主-户外店", "LZ跨境泰国主账号", "LZ跨境菲律宾示例主")
        rows = [{"store_id": str(index), "store_name": name, "platform_name": "Lazada-全球(CN)"}
                for index, name in enumerate(names, 1)]
        result = build_crossborder_catalog(rows)
        self.assertEqual(result["selected_count"], len(names))
        self.assertEqual(result["pending_count"], 0)
        self.assertEqual(result["excluded_count"], 0)

    def test_master_character_alone_does_not_exclude_ambiguous_accounts(self):
        rows = [
            {"store_id": "1", "store_name": "LZ跨境示例主-户外", "platform_name": "Lazada-全球(CN)"},
            {"store_id": "2", "store_name": "LZ跨境未知", "platform_name": "Lazada-全球(CN)"},
            {"store_id": "3", "store_name": "LZ跨境泰国越南示例主", "platform_name": "Lazada-全球(CN)"},
            {"store_id": "4", "store_name": "LZ跨境主账号", "platform_name": "Lazada-未知"},
        ]
        result = build_crossborder_catalog(rows)
        self.assertEqual(result["pending_count"], len(rows))
        self.assertEqual(result["excluded_count"], 0)

    def test_explicit_local_platforms_are_excluded_but_conflicting_labels_are_pending(self):
        records = [
            {"browserId": "1", "browserName": "菲律宾01", "platformName": "Lazada-菲律宾(PH)"},
            {"browserId": "2", "browserName": "跨境本土菲律宾01", "platformName": "Lazada-全球(CN)"},
            {"browserId": "3", "browserName": "跨境泰国01", "platformName": "Lazada-泰国"},
            {"browserId": "4", "browserName": "店铺", "platformName": "Shopee-泰国"},
        ]
        result = build_crossborder_catalog(records)
        self.assertEqual(result["excluded_count"], 2)
        self.assertEqual(result["pending_count"], 2)
        self.assertIn("本土平台", next(item for item in result["excluded"] if item["store_id"] == "1")["reason"])

    def test_duplicate_identity_conflicts_and_identical_rows_are_accounted_for(self):
        base = {"browserId": "1", "browserName": "跨境泰国01", "platformName": "Lazada-全球(CN)"}
        result = build_crossborder_catalog([base, dict(base)])
        self.assertEqual((result["selected_count"], result["excluded_count"]), (1, 1))
        result = build_crossborder_catalog([base, {**base, "browserName": "跨境泰国02"}])
        self.assertEqual(result["pending_count"], 2)
        self.assertEqual(result["selected_count"], 0)

    def test_country_codes_inside_warehouse_name_do_not_override_country(self):
        result = build_crossborder_catalog([{"store_id": "1", "store_name": "LZ跨境泰国01-MY004", "platform_name": "Lazada-全球(CN)"}])
        self.assertEqual(result["selected"][0]["country"], "TH")

    def test_aliases_never_match_partial_store_numbers_or_warehouse_codes(self):
        aliases = legacy_aliases({"store_name": "负责人-LZ跨境泰国011-TH004", "country": "TH"})
        self.assertIn(normalize_legacy_name("泰国0011"), aliases)
        self.assertNotIn("泰国1", aliases)
        self.assertNotIn("泰国4", aliases)

    def test_unrequested_country_is_traceable_and_raw_secrets_not_returned(self):
        source = {"store_id": "1", "store_name": "LZ跨境越南01", "platform_name": "Lazada-全球(CN)", "password": "not-for-output"}
        result = build_crossborder_catalog([source], ("PH",))
        self.assertEqual(result["excluded"][0]["reason"], "不在本次国家范围")
        self.assertNotIn("password", str(result))

    def test_same_display_name_under_two_ids_requires_review(self):
        rows = [{"store_id": identity, "store_name": "LZ跨境泰国1", "platform_name": "Lazada-全球(CN)"}
                for identity in ("1", "2")]
        result = build_crossborder_catalog(rows)
        self.assertEqual(result["selected"], [])
        self.assertEqual(result["pending_count"], 2)
        self.assertTrue(all("多个稳定 ID" in item["reason"] for item in result["pending"]))

    def test_indonesia_singapore_local_platforms_are_excluded_from_four_site_scope(self):
        platforms = ("Lazada-印尼", "Lazada-印度尼西亚", "Lazada-新加坡", "Lazada-Indonesia",
                     "Lazada-Singapore", "Lazada-印尼(ID)", "Lazada-印度尼西亚（ID）",
                     "Lazada-Indonesia(ID)", "Lazada-新加坡(SG)", "Lazada-Singapore(SG)")
        rows = [{"store_id": str(index), "store_name": "本土店铺" + str(index), "platform_name": platform}
                for index, platform in enumerate(platforms, 1)]
        result = build_crossborder_catalog(rows)
        self.assertEqual(result["selected_count"], 0)
        self.assertEqual(result["pending_count"], 0)
        self.assertEqual(result["excluded_count"], len(platforms))
        self.assertTrue(all(item["reason"] == "已核实的国家本土平台" for item in result["excluded"]))

    def test_indonesia_singapore_local_platform_with_crossborder_name_stays_pending(self):
        rows = [{"store_id": "1", "store_name": "LZ跨境印尼1", "platform_name": "Lazada-印尼(ID)"},
                {"store_id": "2", "store_name": "LZ跨境新加坡2", "platform_name": "Lazada-Singapore(SG)"}]
        result = build_crossborder_catalog(rows)
        self.assertEqual(result["pending_count"], 2)
        self.assertEqual(result["excluded_count"], 0)
        self.assertTrue(all(item["reason"] == "跨境与本土标识冲突" for item in result["pending"]))


if __name__ == "__main__":
    unittest.main()
