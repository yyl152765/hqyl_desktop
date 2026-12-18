from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from backend.app_bridge import AppBridge
from backend.services import erp_sku_promo_price_repository as repository
from backend.services import erp_sku_promo_price_service as service
from backend.services import erp_sku_promo_price_workbook as workbook
from backend.services.erp_sku_earliest_store_repository import (
    AuthorizedScope,
    DatabaseSettings,
    SkuQueryError,
)


def _dummy_settings() -> DatabaseSettings:
    return DatabaseSettings(
        host="db.invalid",
        database="erp",
        username="readonly",
        password="secret",
        port=5432,
        sslmode="require",
    )


def _make_variant(
    *,
    shop_id: str = "1001",
    shop_name: str = "PH Shop 1",
    region: str = "PH",
    item_id: str = "20001",
    model_id: str = "30001",
    model_sku: str = "hqfw0124B",
    currency: str = "PHP",
    current_price: Decimal | None = Decimal("37.00"),
    original_price: Decimal | None = Decimal("399.00"),
    has_promotion: bool = True,
    model_status: str = "MODEL_NORMAL",
    stock_quantity: int = 10,
    item_status: str = "NORMAL",
    item_business_status: str = "NORMAL",
    clean_time: datetime | None = datetime(2026, 12, 18, 11, 0, 0),
) -> repository.PromoVariantRow:
    return repository.PromoVariantRow(
        shop_id=shop_id,
        shop_name=shop_name,
        region=region,
        item_id=item_id,
        model_id=model_id,
        model_sku=model_sku,
        currency=currency,
        current_price=current_price,
        original_price=original_price,
        has_promotion=has_promotion,
        model_status=model_status,
        stock_quantity=stock_quantity,
        item_status=item_status,
        item_business_status=item_business_status,
        clean_time=clean_time,
    )


class _FakeRepo:
    def __init__(
        self,
        *,
        groups: list[repository.ShopGroupOption] | None = None,
        shops: list[repository.GroupShop] | None = None,
        variants: list[repository.PromoVariantRow] | None = None,
        timeout_skus: set[str] | None = None,
        fatal_error: SkuQueryError | None = None,
    ) -> None:
        self.groups = groups or [
            repository.ShopGroupOption(group_id=338, group_name="余瑶怡组", shop_count=2, regions=("PH",))
        ]
        self.shops = shops or [
            repository.GroupShop(shop_id=1001, shop_name="PH Shop 1", region="PH"),
            repository.GroupShop(shop_id=1002, shop_name="PH Shop 2", region="PH"),
        ]
        self.variants = variants or []
        self.timeout_skus = timeout_skus or set()
        self.fatal_error = fatal_error
        self.calls: list[tuple[str, ...]] = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        self.closed = True

    def list_shop_groups(self, _scope: AuthorizedScope) -> list[repository.ShopGroupOption]:
        return list(self.groups)

    def resolve_group_shops(
        self, group_id: int, _scope: AuthorizedScope, _countries: tuple[str, ...] = (),
    ) -> tuple[repository.ShopGroupOption, list[repository.GroupShop]]:
        for g in self.groups:
            if g.group_id == group_id:
                return g, list(self.shops)
        raise SkuQueryError(SkuQueryError.CODE_CONTRACT, "店铺组不存在")

    def query_variants_batch(
        self, _shops, skus, *, status_scope: str = "normal_only", match_mode: str = "fuzzy",
    ) -> list[repository.PromoVariantRow]:
        batch = tuple(skus)
        self.calls.append(batch)
        if self.fatal_error is not None:
            raise self.fatal_error
        if any(sku in self.timeout_skus for sku in batch):
            raise SkuQueryError(SkuQueryError.CODE_TIMEOUT, "查询超时", "57014")
        return list(self.variants)


class ErpSkuPromoPriceWorkbookTests(unittest.TestCase):
    def test_headerless_excel_and_leading_zeros(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "skus_no_header.xlsx"
            wb = Workbook()
            ws = wb.active
            ws.title = "Sheet1"
            ws.append(["000123A"])
            ws["A1"].number_format = "@"
            ws.append(["hqfw0124B"])
            ws.append(["hqfw0124B"])  # duplicate should be deduped preserving order
            wb.save(path)
            wb.close()

            info = workbook.inspect_workbook(path)
            self.assertTrue(info["ok"])
            self.assertEqual(info["sku_count"], 2)
            self.assertTrue(any("无表头" in w for w in info["warnings"]))

            loaded = workbook.load_input(path, "Sheet1")
            self.assertFalse(loaded.has_header)
            self.assertEqual(loaded.skus, ("000123A", "hqfw0124B"))
            self.assertEqual(loaded.total_rows, 3)

    def test_headered_excel_recognizes_variant_sku_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "skus_headered.xlsx"
            wb = Workbook()
            ws = wb.active
            ws.title = "数据"
            ws.append(["序号", "变体SKU", "备注"])
            ws.append([1, "HQqt0358", "a"])
            ws.append([2, "hqw12067C", "b"])
            wb.save(path)
            wb.close()

            loaded = workbook.load_input(path)
            self.assertTrue(loaded.has_header)
            self.assertEqual(loaded.sku_column, 2)
            self.assertEqual(loaded.skus, ("HQqt0358", "hqw12067C"))

    def test_parse_sku_text_dedupes_and_preserves_order(self) -> None:
        parsed = workbook.parse_sku_text("hqfw0124B\nhqfw0215A, hqfw0124B; hqfw0216")
        self.assertEqual(parsed.skus, ("hqfw0124B", "hqfw0215A", "hqfw0216"))
        self.assertEqual(parsed.total_rows, 4)


class ErpSkuPromoPriceServiceTests(unittest.TestCase):
    def test_mode_tie_break_lowest_and_highest_with_combo_fuzzy_variants(self) -> None:
        variants = [
            _make_variant(item_id="1", model_id="1", model_sku="HQqt0358", current_price=Decimal("59.00")),
            _make_variant(item_id="2", model_id="2", model_sku="HQqt0358", current_price=Decimal("89.00")),
            _make_variant(item_id="3", model_id="3", model_sku="HQqt0358@1$hqg50065E@1", current_price=Decimal("89.00")),
            _make_variant(item_id="4", model_id="4", model_sku="HQqt0358 ", current_price=Decimal("59.00")),
        ]
        low_row, details = service.aggregate_sku_mode("HQqt0358", variants, tie_break="lowest")
        self.assertEqual(low_row["status"], "matched")
        self.assertEqual(low_row["promo_price"], 59.0)
        self.assertEqual(low_row["mode_count"], 2)
        self.assertEqual(low_row["total_count"], 4)
        self.assertTrue(low_row["is_tied"])
        self.assertTrue(low_row["has_fuzzy_extra"])
        self.assertEqual(len(details), 4)

        high_row, _ = service.aggregate_sku_mode("HQqt0358", variants, tie_break="highest")
        self.assertEqual(high_row["promo_price"], 89.0)

    def test_timeout_bisection_isolates_single_slow_sku_and_exports_excel(self) -> None:
        variants = [
            _make_variant(item_id="1", model_id="1", model_sku="SKU-A", current_price=Decimal("39.00")),
            _make_variant(item_id="2", model_id="2", model_sku="SKU-A", current_price=Decimal("39.00")),
            _make_variant(item_id="3", model_id="3", model_sku="SKU-A", current_price=Decimal("49.00")),
            _make_variant(item_id="4", model_id="4", model_sku="SKU-C", current_price=Decimal("19.00")),
        ]
        fake_repo = _FakeRepo(variants=variants, timeout_skus={"SKU-B"})
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            job = service.validate_payload(
                {
                    "sku_text": "SKU-A\nSKU-B\nSKU-C\nSKU-D",
                    "group_id": 338,
                    "output_dir": str(out_dir),
                },
                settings=_dummy_settings(),
                scope=AuthorizedScope(company_wide=True),
            )
            result = service.run_erp_sku_promo_price(
                job,
                lambda _msg: None,
                repository_factory=lambda _settings: fake_repo,
                clock=lambda: datetime(2026, 12, 18, 12, 0, 0),
            )
            self.assertTrue(fake_repo.closed)
            self.assertFalse(result["is_complete"])
            self.assertEqual(result["matched_count"], 2)
            self.assertEqual(result["not_found_count"], 1)
            self.assertEqual(result["failed_count"], 1)
            by_sku = {r["sku"]: r for r in result["rows"]}
            self.assertEqual(by_sku["SKU-A"]["promo_price"], 39.0)
            self.assertEqual(by_sku["SKU-B"]["status"], "failed")
            self.assertEqual(by_sku["SKU-C"]["promo_price"], 19.0)
            self.assertEqual(by_sku["SKU-D"]["status"], "not_found")

            xlsx_path = Path(result["output_file"])
            self.assertTrue(xlsx_path.is_file())
            self.assertIn("结果不完整", xlsx_path.name)
            wb = load_workbook(xlsx_path)
            try:
                self.assertEqual(wb.sheetnames, ["SKU促销价", "命中变体明细", "查询口径说明"])
                self.assertEqual(wb["SKU促销价"]["A2"].value, "SKU-A")
                self.assertEqual(wb["SKU促销价"]["B2"].value, 39.0)
                self.assertEqual(wb["命中变体明细"].max_row, 5)  # 1 header + 4 variants
            finally:
                wb.close()

    def test_escape_like_pattern(self) -> None:
        self.assertEqual(repository.escape_like_pattern("A_B%C\\D"), "A\\_B\\%C\\\\D")

    def test_sql_whitelist_builders(self) -> None:
        sql_fuzzy = repository.build_variant_sql("normal_only", "fuzzy")
        self.assertIn("item_business_status = 'NORMAL'", sql_fuzzy)
        self.assertIn("ILIKE ANY(%(patterns)s::text[])", sql_fuzzy)

        sql_exact = repository.build_variant_sql("all_active", "exact")
        self.assertIn("lower(btrim(m.model_sku)) = ANY(%(skus_lower)s::text[])", sql_exact)

        with self.assertRaises(ValueError):
            repository.build_variant_sql("invalid_status", "fuzzy")

    def test_bridge_registration_and_methods(self) -> None:
        bridge = AppBridge()
        info = bridge.get_app_info()
        tools = {t["key"]: t for t in info["tools"]}
        self.assertIn("erp_sku_promo_price", tools)
        self.assertEqual(tools["erp_sku_promo_price"]["name"], "ERP SKU 促销价查询")

        with patch("backend.app_bridge.list_erp_shop_groups", return_value=[{"group_id": 338, "group_name": "余瑶怡组", "shop_count": 60, "regions": ["PH"]}]):
            resp = bridge.list_erp_shop_groups()
            self.assertTrue(resp["ok"])
            self.assertEqual(resp["groups"][0]["group_name"], "余瑶怡组")

        with patch("backend.app_bridge.validate_erp_sku_promo_price_payload") as mock_validate, \
             patch.object(bridge.tasks, "start", return_value={"ok": True, "task": {"id": "t1"}}) as mock_start, \
             patch.object(bridge.config_store, "save"):
            mock_validate.return_value = service.PromoPriceJob(
                input=workbook.parse_sku_text("hqfw0124B"),
                group_id=338,
                output_dir=Path("."),
                scope=AuthorizedScope(company_wide=True),
                db_settings=_dummy_settings(),
            )
            started = bridge.start_erp_sku_promo_price({"sku_text": "hqfw0124B", "group_id": 338, "output_dir": "."})
            self.assertTrue(started["ok"])
            self.assertEqual(mock_start.call_args.kwargs["tool"], "erp_sku_promo_price")


if __name__ == "__main__":
    unittest.main()
