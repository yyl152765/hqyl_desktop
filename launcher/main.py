from __future__ import annotations

import sys
import ctypes
from pathlib import Path


def project_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parents[1]


ROOT = project_root()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher.runtime_guard import install_stale_namespace_guard

install_stale_namespace_guard()

from backend.app_bridge import AppBridge
from backend.build_profile import current_profile


PAGE_ENTRIES = {
    "temu-on-sale-export": "temu-on-sale-export.html",
    "temu-fee-refund-export": "temu-fee-refund-export.html",
    "temu-financial-export": "temu-financial-export.html",
    "temu-activity-export": "temu-activity-export.html",
    "temu-balance-statistics": "temu-balance-statistics.html",
    "lazada-balance-statistics": "lazada-balance-statistics.html",
    "dashboard": "dashboard.html",
    "mabang-arrival-query": "mabang-arrival-query.html",
    "mabang-income-expense-report": "mabang-income-expense-report.html",
    "warehouse-sales-export": "warehouse-sales-export.html",
    "ph-cancel-refund-sync": "ph-cancel-refund-sync.html",
    "mabang-order-sku-export": "mabang-order-sku-export.html",
    "mabang-order-weight-export": "mabang-order-weight-export.html",
    "mabang-order-logistics-query": "mabang-order-logistics-query.html",
    "temu-shipping-channel": "temu-shipping-channel.html",
    "mabang-warehouse-permission": "mabang-warehouse-permission.html",
    "mabang-developer-permission": "mabang-developer-permission.html",
    "sku-inventory-query": "sku-inventory-query.html",
    "lz-warehouse-realtime-inventory": "lz-warehouse-realtime-inventory.html",
    "developer-sales-income-summary": "developer-sales-income-summary.html",
    "bigseller-item-id-query": "bigseller-item-id-query.html",
    "bigseller-sku-benchmark": "bigseller-sku-benchmark.html",
    "bigseller-claim-query": "bigseller-claim-query.html",
    "bigseller-link-query": "bigseller-link-query.html",
    "erp-sku-earliest-store": "erp-sku-earliest-store.html",
    "erp-sku-promo-price": "erp-sku-promo-price.html",
    "lazada-monthly-report": "lazada-monthly-report.html",
    "lazada-withdrawal-statistics": "lazada-withdrawal-statistics.html",
    "lazada-ads-monthly": "lazada-ads-monthly.html",
    "lazada-ads-data": "lazada-ads-data.html",
    "lazada-bill-detail": "lazada-bill-detail.html",
    "lazada-campaign-download": "lazada-campaign-download.html",
    "lazada-campaign-workbook": "lazada-campaign-workbook.html",
    "vietnam-income-reconciliation": "vietnam-income-reconciliation.html",
    "kec-bill-download": "kec-bill-download.html",
    "kec-reconciliation": "kec-reconciliation.html",
    "shopee-id-monthly-invoice": "shopee-id-monthly-invoice.html",
    "tax-declaration": "tax-declaration.html",
}


def resolve_entry_html(argv: list[str] | None = None) -> Path:
    """Resolve a known desktop page without exposing arbitrary file paths."""
    args = sys.argv[1:] if argv is None else argv
    page_name = "dashboard"
    for argument in args:
        if argument.startswith("--page="):
            page_name = argument.partition("=")[2].strip()
            break

    filename = PAGE_ENTRIES.get(page_name)
    if filename is None:
        choices = ", ".join(sorted(PAGE_ENTRIES))
        raise ValueError(f"unknown desktop page: {page_name}; available: {choices}")

    entry_html = ROOT / "frontend" / "pages" / filename
    if not entry_html.exists():
        raise RuntimeError(f"frontend entry not found: {entry_html}")
    return entry_html


def _self_check_lazada_withdrawal(check_dir: Path) -> None:
    """Check the frozen monthly path using only synthetic local fixtures."""
    from datetime import date
    import inspect
    from PIL import Image
    from alibabacloud_dingtalk.storage_1_0 import models as storage_models
    from backend.services.lazada_withdrawal_archive import archive_withdrawal_evidence, archive_withdrawal_diagnostics
    from backend.services.lazada_withdrawal_batch import get_withdrawal_catalog, run_monthly_withdrawal
    from backend.services.lazada_withdrawal_catalog import build_crossborder_catalog
    from backend.services.lazada_withdrawal_evidence import (
        EvidenceCaptureError, WithdrawalEvidenceRecorder, _png_info, validate_evidence_manifest,
    )
    from backend.services.lazada_withdrawal_monthly import MonthlyWithdrawalRegistrar, month_period
    from backend.services.lazada_withdrawal_statistics import _reference_modules, validate_lazada_withdrawal_payload

    page = resolve_entry_html(["--page=lazada-withdrawal-statistics"])
    script = ROOT / "frontend" / "assets" / "pages" / "lazada-withdrawal-statistics.js"
    if not script.is_file() or "Lazada跨境店铺提现统计" not in page.read_text(encoding="utf-8"):
        raise RuntimeError("Lazada withdrawal frontend resources are incomplete")
    for function in (archive_withdrawal_evidence, archive_withdrawal_diagnostics, get_withdrawal_catalog,
                     run_monthly_withdrawal, build_crossborder_catalog, WithdrawalEvidenceRecorder,
                     validate_evidence_manifest, MonthlyWithdrawalRegistrar, storage_models.GetDentryRequest):
        if not callable(function):
            raise RuntimeError("Lazada withdrawal module entry point is incomplete")
    _, runtime, _, _ = _reference_modules()
    collector = getattr(runtime, "_collect_all_withdrawal_transaction_records", None)
    if not callable(collector) or "evidence_callback" not in inspect.signature(collector).parameters:
        raise RuntimeError("Lazada withdrawal bundled collector lacks evidence callbacks")

    job = validate_lazada_withdrawal_payload(
        {"username": "synthetic-self-check", "password": "synthetic-self-check", "store_scope": "all_crossborder"},
        today=date(2027, 1, 15), default_output_root=str(check_dir),
    )
    countries = ("PH", "MY", "TH", "VN")
    if (job.countries != countries or job.month != "2026-12" or job.store_names
            or (job.start_date, job.end_date) != ("2026-12-01", "2026-12-31")
            or not job.collect_evidence or not job.defer_archive
            or month_period("2028-02") != ("2028-02-01", "2028-02-29")):
        raise RuntimeError("Lazada withdrawal default month or country scope is invalid")
    stores = [{"store_id": str(index), "store_name": "合成-LZ跨境" + name,
               "platform_name": "Lazada - 全球(CN)"}
              for index, name in enumerate(("菲律宾1", "马来西亚2", "泰国3", "越南主账号4", "主账号", "未识别店"), 1)]
    catalog = build_crossborder_catalog(stores, countries=countries)
    if (catalog["counts"] != dict.fromkeys(countries, 1)
            or {row["store_id"] for row in catalog["selected"]} != {"1", "2", "3", "4"}
            or {row["store_id"] for row in catalog["excluded"]} != {"5"}
            or {row["store_id"] for row in catalog["pending"]} != {"6"}):
        raise RuntimeError("Lazada withdrawal country/master-account catalog contract is invalid")

    # These generated PNGs verify only local image/manifest integrity. They do
    # not stand in for business evidence and are deleted with the self-check temp directory.
    recorder = WithdrawalEvidenceRecorder(None, check_dir / "withdrawal", store_id="1",
        store_name="synthetic-self-check", country="PH", start_date=job.start_date, end_date=job.end_date)
    for phase in ("query", "empty", "final"):
        picture = recorder.directory / f"{phase}.png"
        with Image.new("RGB", (64, 32), "white") as image:
            image.save(picture, "PNG")
        recorder.screenshots.append({"path": picture.relative_to(recorder.store_dir).as_posix(),
                                     **_png_info(picture), "phase": phase})
    manifest = recorder.finalize({"outcome": "confirmed_empty", "collection_complete": True,
        "empty_confirmed": True, "record_count": 0, "amount": "0.00", "currency": "PHP", "transaction_records": []})
    if validate_evidence_manifest(manifest["manifest_path"])["complete"] is not True:
        raise RuntimeError("Lazada withdrawal synthetic evidence manifest did not validate")
    original = picture.read_bytes()
    try:
        picture.write_bytes(b"synthetic corrupted PNG")
        try:
            validate_evidence_manifest(manifest["manifest_path"])
        except EvidenceCaptureError:
            pass
        else:
            raise RuntimeError("Lazada withdrawal evidence did not reject a changed screenshot")
    finally:
        picture.write_bytes(original)
    print("LAZADA_WITHDRAWAL_SELF_CHECK=passed; modules=5; countries=4; default_month=cross_year; master=excluded; evidence=verified")


def self_check() -> int:
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace

    from openpyxl import Workbook, load_workbook

    from backend import app_bridge as bridge_module
    from backend.config_store import AppSettings

    for page_name in PAGE_ENTRIES:
        resolve_entry_html([f"--page={page_name}"])

    sample_html = ROOT / "frontend" / "pages" / "sample-registration.html"
    if not sample_html.exists():
        raise RuntimeError(f"sample registration page not found: {sample_html}")

    # Package checks must never read, migrate, or write the user's settings.
    # AppBridge.__init__ only creates store/task objects; no config is loaded.
    bridge = AppBridge()
    bridge.config_store = SimpleNamespace(load=AppSettings)
    original_group_options = bridge_module.get_group_options
    try:
        # The regular group picker can read a source YAML containing credentials.
        bridge_module.get_group_options = lambda: []
        info = bridge.get_app_info()
    finally:
        bridge_module.get_group_options = original_group_options
    if not info.get("ok"):
        raise RuntimeError(f"bridge self-check failed: {info}")
    if not any(item.get("key") == "lz_warehouse_inventory" for item in info.get("tools", [])):
        raise RuntimeError("lz warehouse inventory is missing from the tool catalog")
    lz_account_check = bridge.get_lz_warehouse_inventory_info()
    if lz_account_check.get("ok") or not lz_account_check.get("requires_account"):
        raise RuntimeError("lz inventory must require its configured account")

    from backend.services.bigseller_item_id_query import build_listing_query, export_item_ids
    if current_profile()["name"] == "full":
        # Exercise the dynamic imports that PyInstaller cannot discover on its own.
        from backend.services.shopee_ads_recharge import SITE_OPTIONS, get_site_module

        for site in SITE_OPTIONS:
            module = get_site_module(site.code)
            if not hasattr(module, "run_ads_recharge"):
                raise RuntimeError(f"Shopee Ads module is incomplete: {site.module_name}")

        from backend.ads_database import self_check as ads_database_self_check
        print("ADS_DATABASE_SELF_CHECK=" + str(ads_database_self_check()))

        # Check the bundled BigSeller loader without creating a session or logging in.
        from backend.services.bigseller_sync import load_bigseller_request_util

        bigseller_util = load_bigseller_request_util()
        for name in (
            "login_bigseller_by_request", "build_api_url", "get_request_user_agent",
            "get_listing_page_url", "build_request_headers",
        ):
            if not callable(getattr(bigseller_util, name, None)):
                raise RuntimeError(f"BigSeller request module is incomplete: {name}")

    else:
        unavailable = {tool["key"] for tool in info["tools"] if tool["status"] == "unavailable"}
        if unavailable != set(current_profile()["unavailable_tools"]):
            raise RuntimeError("Limited build capability catalog is inconsistent")
        for operation in (bridge.start_shopee_ads_recharge, bridge.start_bigseller_sync,
                          bridge.start_temu_financial_export, bridge.start_balance_statistics):
            result = operation({})
            if result.get("ok") or not result.get("unavailable"):
                raise RuntimeError("An unavailable operation was not blocked")
        print("INTERNAL_RUNTIME_IMPORTS=skipped; profile=limited; capability_guards=passed")

    query = build_listing_query("self-check SKU")
    expected_query = {
        "searchType": "sku", "searchContent": "self-check SKU", "inquireType": 0,
        "orderBy": "views", "desc": True, "pageNo": 1,
        "shopeeStatus": "live", "status": "active",
    }
    if (
        any(query.get(key) != value for key, value in expected_query.items())
        or query.get("desc") is not True
        or type(query.get("inquireType")) is not int
    ):
        raise RuntimeError("BigSeller Item ID query contract is invalid")

    # Only synthetic values are exported; the temporary directory is removed.
    from backend.services.sample_registration_config import load_config, validate_config

    with TemporaryDirectory(prefix="hqyl-self-check-") as temp_dir:
        check_dir = Path(temp_dir)
        if current_profile()["name"] == "full":
            _self_check_lazada_withdrawal(check_dir)
        # Exercise the shipped Lazada image/export dependencies using synthetic
        # data, including the blank amount that still requires processing proof.
        from PIL import Image as PillowImage
        from backend.services.balance_workbook import write_balance_workbook
        from backend.services.balance_evidence import capture_balance_page_evidence
        from backend.services.lazada_balance_view import balance_page_view

        if not callable(capture_balance_page_evidence) or not callable(balance_page_view):
            raise RuntimeError("Lazada full-page evidence helpers are unavailable")
        proof = check_dir / "synthetic-balance-proof.png"
        with PillowImage.new("RGB", (640, 400), "white") as picture:
            picture.save(proof, "PNG")
        balance_output = write_balance_workbook("lazada", [{
            "store_name": "self-check", "country": "TH", "currency": "THB", "status": "success",
            "values": {"income": "0.00", "balance": "1.25", "ads": "-0.83", "processing": None},
            "evidence": {field: str(proof) for field in ("income", "balance", "ads", "processing")},
            "evidence_exemptions": {"processing": "withdrawal_success"},
        }], check_dir / "lazada-balance.xlsx")
        balance_book = load_workbook(balance_output)
        try:
            sheet = balance_book.active
            if (balance_book.sheetnames != ["余额统计"]
                    or [cell.value for cell in sheet[1]][:9] != ["店铺名称", "Income", "Income截图", "Balance", "Balance截图", "Ads", "Ads截图", "processing", "processing截图"]
                    or [sheet[cell].value for cell in ("B2", "D2", "F2", "H2")] != [0, 1.25, -0.83, None]
                    or [picture.anchor._from.col for picture in sheet._images] != [2, 4, 6, 8]
                    or any(sheet[cell].value is not None for cell in ("C2", "E2", "G2", "I2"))
                    or sheet.row_dimensions[2].height > 156):
                raise RuntimeError("Lazada frozen workbook image/layout check failed")
        finally:
            balance_book.close()
        print("LAZADA_BALANCE_SELF_CHECK=passed; sheets=1; embedded_images=4; processing_amount=blank")
        from backend.services.temu_fee_refund_consolidated import (
            HEADERS as TEMU_FEE_HEADERS,
            SHEETS as TEMU_FEE_SHEETS,
            create_consolidated_workbook,
        )

        if not any(item.get("key") == "temu_fee_refund_export" for item in info.get("tools", [])):
            raise RuntimeError("TEMU fee/refund export is missing from the tool catalog")
        fee_record = {
            "start_date": "2026-09-01", "end_date": "2026-09-30",
            "stores": [{"exports": {
                kind: {"status": "no_data", "row_count": 0} for kind in TEMU_FEE_SHEETS
            }}],
        }
        fee_output = create_consolidated_workbook(check_dir / "manifest.json", fee_record)
        fee_book = load_workbook(check_dir / fee_output["file"], read_only=True)
        try:
            if fee_book.sheetnames != list(TEMU_FEE_SHEETS.values()):
                raise RuntimeError("TEMU consolidated workbook sheets are invalid")
            for kind, title in TEMU_FEE_SHEETS.items():
                if list(next(fee_book[title].values)) != TEMU_FEE_HEADERS[kind]:
                    raise RuntimeError("TEMU consolidated workbook headers are invalid")
        finally:
            fee_book.close()
        # Verify the new SKU coverage service is present and functional inside
        # the frozen executable without logging in or reading a real account.
        from backend.services.sku_inventory_query import DeveloperOption
        from backend.services.sku_warehouse_coverage import (
            coverage_record, export_coverage_records, parse_scope_warehouses,
            unclassified_warehouses,
        )

        coverage_html = '''<select name="defaultWarehouseId">
            <option value="TH01">泰国TH01仓</option>
            <option value="PH01">菲律宾PH01仓</option>
            <option value="TRANSIT">泰国中转仓</option>
            <option value="1100808">Ola-Ola海外仓</option>
            <option value="1100602">T&amp;C 海外 2 号仓-T&amp;C海外仓</option>
        </select>'''
        coverage_scope = parse_scope_warehouses(coverage_html, {})
        if len(coverage_scope) != 2 or unclassified_warehouses(coverage_html, {}):
            raise RuntimeError("SKU warehouse scope exclusions failed")
        coverage = coverage_record(
            {"stockSku": "=SKU-001", "nameCN": "自检商品", "livenessType": "1",
             "stockWarehouseData": [{"warehouseId": "TH01", "stockWarehouseAvailableInventory": 0}]},
            DeveloperOption("self-check", "自检-开发"), coverage_scope,
        )
        if coverage["missing_warehouse_ids"] != "PH01" or coverage["covered_warehouse_count"] != 1:
            raise RuntimeError("SKU zero-stock warehouse association check failed")
        coverage_output = export_coverage_records([coverage], coverage_scope, check_dir)
        coverage_book = load_workbook(coverage_output, read_only=True, data_only=False)
        try:
            if (coverage_book.sheetnames != ["SKU缺失仓库", "东南亚仓库范围", "查询口径"]
                    or coverage_book.worksheets[0]["B2"].value != "=SKU-001"
                    or coverage_book.worksheets[0]["B2"].data_type != "s"
                    or coverage_book.worksheets[0]["I2"].value != "PH01"
                    or coverage_book.worksheets[1].max_row != 3):
                raise RuntimeError("SKU coverage frozen workbook check failed")
        finally:
            coverage_book.close()
        cfg = load_config(check_dir / "sample_registration.json")
        _ = validate_config(cfg)
        sample_rows = [
            {"sku": "=1+1", "item_id": "001234567890123456789"},
            {"sku": "00001", "item_id": ""},
        ]
        output_file = export_item_ids(check_dir, sample_rows)
        workbook = load_workbook(output_file, read_only=True, data_only=False)
        try:
            sheet = workbook.active
            if (
                len(workbook.worksheets) != 1
                or sheet.max_column != 2
                or sheet.max_row != len(sample_rows) + 1
                or tuple(cell.value for cell in sheet[1]) != ("SKU", "Item ID")
            ):
                raise RuntimeError("BigSeller Excel must contain only SKU / Item ID columns")
            for index, row in enumerate(sample_rows, 2):
                for column, key in enumerate(("sku", "item_id"), 1):
                    cell = sheet.cell(index, column)
                    if (
                        (cell.value or "") != row[key]
                        or cell.number_format != "@"
                        or (row[key] and cell.data_type != "s")
                    ):
                        raise RuntimeError("BigSeller Excel text preservation check failed")
        finally:
            workbook.close()

        # Verify the TEMU workbook pipeline in the frozen runtime with synthetic
        # data. No CLI, browser session, real store, or user settings are accessed.
        from backend.services.temu_on_sale_workbook import COLUMNS, SHEET_NAME, inspect_source, merge_sources

        temu_source = check_dir / "temu-input.xlsx"
        temu_book = Workbook()
        temu_sheet = temu_book.active
        temu_sheet.title = SHEET_NAME
        temu_sheet.append(list(COLUMNS[1:]))
        temu_row = {"商品标题": "自检商品", "SPU ID": "0001", "SKC ID": "0002",
                    "SKU ID": "001234567890123456789", "商品状态": "在售中",
                    "申报价格状态": "已作废", "库存": 0}
        temu_sheet.append([temu_row.get(name) for name in COLUMNS[1:]])
        temu_sheet.row_dimensions[2].hidden = True
        temu_book.save(temu_source)
        temu_book.close()
        temu_output = check_dir / "temu-summary.xlsx"
        temu_info = inspect_source(temu_source)
        merged = merge_sources([("自检店铺", temu_info)], temu_output)
        temu_book = load_workbook(temu_output, read_only=True)
        try:
            values = list(temu_book[SHEET_NAME].iter_rows(values_only=True))
            if (merged["row_count"] != 1 or values[0] != COLUMNS
                    or values[1][0] != "自检店铺" or values[1][4] != temu_row["SKU ID"]
                    or values[1][14] != "已作废" or values[1][15] != 0
                    or inspect_source(temu_source).sha256 != temu_info.sha256):
                raise RuntimeError("TEMU frozen workbook preservation check failed")
        finally:
            temu_book.close()

        # Exercise SQLite's bundled native library and the benchmark exports
        # using synthetic data only; no account lookup or API query is needed.
        from backend.services.bigseller_benchmark_checkpoint import create_checkpoint, read_checkpoint
        from backend.services.bigseller_benchmark_workbook import export_benchmark_workbook, load_workbook_input
        from backend.services.bigseller_sku_benchmark import build_benchmark_query

        source_file = check_dir / "benchmark-input.xlsx"
        source_book = Workbook()
        source_book.active.append(["SKU"])
        source_book.active.append(["00001"])
        source_book.active.append(["00002"])
        source_book.save(source_file)
        source_book.close()
        input_data = load_workbook_input(source_file)
        benchmark_rows = [
            {"sku": "00001", "status": "matched", "shop_name": "Self-check shop",
             "metric_value": 0, "shop_count": 1, "attempts": 1},
            {"sku": "00002", "status": "failed", "message": "Self-check retry",
             "attempts": 2, "retry_not_before": 2000000000.0},
        ]
        summary = {"is_complete": False, "total_rows": 2, "sku_count": 2,
                   "matched_count": 1, "not_found_count": 0, "failed_count": 1,
                   "confirmed_count": 1, "retry_rounds_used": 1,
                   "recovered_count": 0, "resumed_count": 0}
        for metric, label in (("views", "浏览量"), ("sales", "销量")):
            query = build_benchmark_query("00001", metric)
            if query.get("orderBy") != metric or query.get("searchContent") != "00001":
                raise RuntimeError("BigSeller benchmark metric query contract is invalid")
            identity = {"source_file": str(source_file), "source_sha256": input_data.source_sha256,
                        "sheet_name": input_data.sheet_name, "metric": metric,
                        "account_key": "0" * 64, "skus": list(input_data.skus)}
            with create_checkpoint(check_dir, identity) as checkpoint:
                checkpoint.save_results(benchmark_rows)
                checkpoint_file = checkpoint.path
            restored = read_checkpoint(checkpoint_file, identity)
            if (set(restored) != {"00001", "00002"}
                    or restored["00001"]["metric_value"] != 0
                    or restored["00002"]["status"] != "failed"
                    or restored["00002"]["attempts"] != 2
                    or restored["00002"]["retry_not_before"] != 2000000000.0):
                raise RuntimeError("BigSeller benchmark checkpoint recovery check failed")
            output_file = export_benchmark_workbook(input_data, restored, metric, check_dir, summary=summary)
            workbook = load_workbook(output_file, read_only=True, data_only=False)
            try:
                summary_sheet = workbook[f"BigSeller{label}对标汇总"]
                pending_sheet = workbook[f"BigSeller{label}待补查"]
                if ("结果不完整" not in output_file.name
                        or summary_sheet["B2"].value != "结果不完整"
                        or pending_sheet["A2"].value != "00002"
                        or pending_sheet["C2"].value != 2
                        or pending_sheet.max_row != 2
                        or workbook[input_data.sheet_name]["A2"].value != "00001"):
                    raise RuntimeError("BigSeller benchmark Excel integrity check failed")
            finally:
                workbook.close()

        # Keep claim parsing, its SQLite schema, and original-workbook export
        # executable in the packaged runtime. These are synthetic local files.
        from backend.services.bigseller_claim_checkpoint import (
            create_claim_checkpoint,
            read_claim_checkpoint,
        )
        from backend.services.bigseller_claim_workbook import (
            export_claim_workbook,
            load_claim_input,
        )

        claim_source = check_dir / "claim-input.xlsx"
        claim_book = Workbook()
        claim_book.active.title = "Claim source"
        claim_book.active.append(["SKU", "上架时间"])
        claim_book.active.append(["00001", "Original manual time"])
        claim_book.active.append(["00001\n00002", "Keep original content"])
        claim_book.save(claim_source)
        claim_book.close()
        claim_source_bytes = claim_source.read_bytes()
        claim_input = load_claim_input(claim_source)
        if (claim_input.skus != ("00001", "00002") or claim_input.total_rows != 2
                or claim_input.row_numbers != {"00001": (2, 3), "00002": (3,)}):
            raise RuntimeError("BigSeller claim duplicate and multi-SKU parsing check failed")
        claim_rows = [
            {"sku": "00001", "shop_name": "Self-check shop", "item_id": "00123",
             "created_time": "2026-09-01 12:30:00", "listed_time": "2026-08-01 08:00:00",
             "status": "matched", "message": ""},
            {"sku": "00002", "shop_name": "", "item_id": "", "created_time": "", "listed_time": "",
             "status": "not_found", "message": "Self-check no match"},
        ]
        claim_identity = {"source_file": str(claim_source), "source_sha256": claim_input.source_sha256,
                          "sheet_name": claim_input.sheet_name, "account_key": "0" * 64,
                          "skus": list(claim_input.skus), "site": "all", "listing_scope": "live",
                          "query_contract": "parentSku-exact-earliest-create_time-v2"}
        claim_checkpoint = create_claim_checkpoint(check_dir, claim_identity)
        try:
            claim_checkpoint.save_results(claim_rows)
            claim_checkpoint.save_deadline(2000000000.0)
            claim_checkpoint_file = claim_checkpoint.path
        finally:
            claim_checkpoint.close()
        claim_restored, claim_deadline = read_claim_checkpoint(claim_checkpoint_file, claim_identity)
        if (claim_restored != {row["sku"]: row for row in claim_rows}
                or claim_deadline != 2000000000.0):
            raise RuntimeError("BigSeller claim checkpoint recovery check failed")
        claim_output = export_claim_workbook(claim_input, claim_restored, check_dir,
                                             metadata={"is_complete": True, "site": "all", "listing_scope": "live"})
        claim_book = load_workbook(claim_output, read_only=True, data_only=False)
        try:
            claim_sheet = claim_book[claim_input.sheet_name]
            claim_headers = {cell.value: cell.column for cell in claim_sheet[1]}
            shop_column = claim_headers.get("BS最早创建店铺")
            created_column = claim_headers.get("BS创建时间")
            if (not shop_column or not created_column
                    or claim_sheet["B2"].value != "Original manual time"
                    or claim_sheet["B3"].value != "Keep original content"
                    or claim_sheet["A3"].value != "00001\n00002"
                    or claim_sheet.cell(2, shop_column).value != "Self-check shop"
                    or "00001：Self-check shop" not in str(claim_sheet.cell(3, shop_column).value)
                    or "00002：" not in str(claim_sheet.cell(3, shop_column).value)
                    or str(claim_sheet.cell(2, created_column).value) != "2026-09-01 12:30:00"
                    or claim_source.read_bytes() != claim_source_bytes):
                raise RuntimeError("BigSeller claim frozen workbook preservation check failed")
        finally:
            claim_book.close()

        from backend.services.erp_sku_earliest_store_checkpoint import (
            create_checkpoint as create_erp_sku_checkpoint,
            empty_row as empty_erp_sku_row,
            read_checkpoint as read_erp_sku_checkpoint,
        )
        from backend.services.erp_sku_earliest_store_workbook import (
            export_workbook as export_erp_sku_workbook,
            load_input as load_erp_sku_input,
        )

        erp_source = check_dir / "erp-sku-input.xlsx"
        erp_book = Workbook()
        erp_book.active.title = "动销总表"
        erp_book.active.append(["库存SKU编号", "备注"])
        erp_book.active.append(["00001", "保留内容"])
        erp_book.active["A2"].number_format = "@"
        erp_book.save(erp_source)
        erp_book.close()
        erp_input = load_erp_sku_input(erp_source, "动销总表")
        erp_row = {
            **empty_erp_sku_row("00001", "", "matched"),
            "candidate_shop_id": "293688122",
            "candidate_shop_name": "Self-check ERP shop",
            "region": "PH",
            "item_id": "54166445713",
            "model_id": "401400266476",
            "matched_sku": "00001",
            "create_time": "2026-08-22 12:32:43",
            "item_status": "NORMAL",
            "match_source": "model_sku",
            "matched_item_count": 1,
            "matched_shop_count": 1,
            "tied_shop_count": 1,
            "queried_at": "2026-11-27 12:00:00",
        }
        erp_identity = {"skus": ["00001"], "source_sha256": erp_input.source_sha256}
        erp_cp = create_erp_sku_checkpoint(check_dir / "erp-cp", erp_identity)
        try:
            erp_cp.save_results([erp_row])
            erp_cp_path = erp_cp.path
        finally:
            erp_cp.close()
        if read_erp_sku_checkpoint(erp_cp_path, erp_identity) != {"00001": erp_row}:
            raise RuntimeError("ERP SKU earliest store checkpoint check failed")
        erp_out = export_erp_sku_workbook(erp_input, [erp_row], check_dir / "erp-out")
        if not erp_out.is_file():
            raise RuntimeError("ERP SKU earliest store workbook export check failed")

        from backend.services.erp_sku_promo_price_workbook import (
            export_workbook as export_erp_promo_workbook,
            load_input as load_erp_promo_input,
        )

        promo_source = check_dir / "erp-promo-input.xlsx"
        promo_book = Workbook()
        promo_book.active.title = "Sheet1"
        promo_book.active.append(["hqfw0124B"])
        promo_book.save(promo_source)
        promo_book.close()
        promo_input = load_erp_promo_input(promo_source, "Sheet1")
        promo_out = export_erp_promo_workbook(
            promo_input,
            [{"sku": "hqfw0124B", "promo_price": 37.0, "currency": "PHP", "mode_count": 4, "total_count": 4,
              "is_tied": False, "tied_detail": "", "top5_dist": "37.00(4条)", "has_fuzzy_extra": False,
              "status": "matched", "message": ""}],
            [],
            check_dir / "erp-promo-out",
            {"group_name": "自检店铺组", "timestamp_tag": "20261218_000000", "is_complete": True,
             "summary_items": [("店铺组", "自检店铺组")]},
        )
        if not promo_out.is_file():
            raise RuntimeError("ERP SKU promo price workbook export check failed")

    return 0


def self_check_cli() -> int:
    """Write a machine-readable result even for the windowed frozen executable."""
    from contextlib import redirect_stderr, redirect_stdout
    import hashlib
    import io
    import json
    import traceback
    from backend.app_bridge import APP_VERSION

    report_path = next((arg.partition("=")[2] for arg in sys.argv
                        if arg.startswith("--self-check-report=")), "")
    log = io.StringIO()
    report = {"version": APP_VERSION, "build_profile": current_profile(),
              "scope": "offline bridge, frontend resources and synthetic workbook/checkpoint checks",
              "live_business_validation": "not_run", "installation_acceptance": "not_run",
              "internal_runtime_imports": "skipped" if current_profile()["name"] == "limited" else "checked"}
    with redirect_stdout(log), redirect_stderr(log):
        try:
            exit_code = self_check()
            report["status"] = "passed" if exit_code == 0 else "failed"
        except Exception:
            traceback.print_exc()
            exit_code = 1
            report["status"] = "failed"
    report["log"] = log.getvalue()
    if getattr(sys, "frozen", False):
        digest = hashlib.sha256()
        with Path(sys.executable).open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        report["executable"] = {"file": Path(sys.executable).name, "sha256": digest.hexdigest().upper()}
    if report_path:
        Path(report_path).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if sys.stdout is not None:
        print(json.dumps(report, ensure_ascii=True, indent=2))
    return exit_code


def main() -> None:
    import webview

    if not getattr(sys, "frozen", False):
        from scripts.generate_feature_owners import OwnerGenerationError, generate_feature_owners

        try:
            generate_feature_owners(ROOT)
        except (OwnerGenerationError, OSError) as exc:
            import warnings

            warnings.warn(f"Feature owner labels could not be refreshed: {exc}", stacklevel=1)

    index_html = resolve_entry_html()
    icon_path = (
        ROOT / "HQYLAutomation.ico"
        if getattr(sys, "frozen", False)
        else ROOT / "packaging" / "HQYLAutomation.ico"
    )
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("HQYL.Automation")
    api = AppBridge()
    webview.create_window(
        "寰球云联自动化平台" + ("（精简版）" if current_profile()["name"] == "limited" else ""),
        index_html.as_uri(),
        js_api=api,
        width=1180,
        height=760,
        min_size=(980, 640),
    )
    webview.start(debug="--debug" in sys.argv, icon=str(icon_path))


if __name__ == "__main__":
    if "--self-check" in sys.argv:
        raise SystemExit(self_check_cli())
    main()
