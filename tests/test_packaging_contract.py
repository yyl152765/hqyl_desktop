from pathlib import Path
import ast
import importlib.util
import json
import re
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from backend.update_sources import DEFAULT_UPDATE_MANIFEST_URL, installer_object_url
from scripts.package_release import _release_output_path, package_release, project_version


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class PackagingContractTests(unittest.TestCase):
    def test_application_and_installer_versions_match(self):
        bridge = (PROJECT_ROOT / "backend" / "app_bridge.py").read_text(encoding="utf-8")
        installer = (PROJECT_ROOT / "packaging" / "hqyl_automation.iss").read_text(encoding="utf-8")
        frontend = (PROJECT_ROOT / "frontend" / "assets" / "common.js").read_text(encoding="utf-8")

        app_version = re.search(r'^APP_VERSION = "([^"]+)"', bridge, re.MULTILINE)
        installer_version = re.search(r'^#define MyAppVersion "([^"]+)"', installer, re.MULTILINE)

        self.assertIsNotNone(app_version)
        self.assertIsNotNone(installer_version)
        self.assertEqual(app_version.group(1), installer_version.group(1))
        self.assertEqual(app_version.group(1), project_version(PROJECT_ROOT))
        self.assertIn(f'version: "{app_version.group(1)}"', frontend)

    def test_shopee_ads_runtime_is_bundled_by_pyinstaller(self):
        spec = (PROJECT_ROOT / "HQYLAutomation.spec").read_text(encoding="utf-8")

        self.assertIn('["desktop_entry.py"]', spec)
        self.assertNotIn('["launcher/main.py"]', spec)
        self.assertIn("build/runtime/superbrowser_source", spec)
        self.assertIn('str(superbrowser_process_root)', spec)
        self.assertNotIn('HQYL_SUPERBROWSER_SOURCE', spec)
        self.assertNotIn('HQYL_MABANG_UTIL_SOURCE', spec)
        self.assertIn("public_mabang_inputs.json", spec)
        self.assertIn('mabang_data.append((str(source), "mabang_process/util"))', spec)
        self.assertIn('"main/shopee/config"', spec)
        self.assertIn('public_runtime_config', spec)
        self.assertNotIn('superbrowser_process_root / "config" / "config.yaml"', spec)
        self.assertNotIn('superbrowser_process_root / "main" / "shopee" / "config"', spec)
        self.assertNotIn('mabang_process_root / "vietnam" / "config" / "BigSeller库存同步.yaml"', spec)
        self.assertIn('project_root / "backend" / "resources" / "user_map.yaml"', spec)
        self.assertNotIn('superbrowser_process_root / "config" / "user_map.yaml"', spec)
        self.assertIn('collect_submodules("selenium")', spec)

        for site_code in ("id", "th", "ph", "vn", "my"):
            module = f"main.shopee.{site_code}_shopee_ads_recharge_operator_service"
            self.assertIn(f'"{module}"', spec)

    def test_shopee_ads_packaging_dependencies_are_declared(self):
        requirements = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()

        for package in ("selenium", "psycopg2-binary", "alibabacloud-dingtalk"):
            self.assertIn(package, requirements)

    def test_arrival_xls_reader_is_declared_and_bundled(self):
        requirements = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
        spec = (PROJECT_ROOT / "HQYLAutomation.spec").read_text(encoding="utf-8")

        self.assertIn("xlrd", requirements)
        self.assertIn('collect_submodules("xlrd")', spec)

    def test_lz_inventory_is_statically_imported_and_its_page_is_packaged(self):
        spec = (PROJECT_ROOT / "HQYLAutomation.spec").read_text(encoding="utf-8")
        bridge = (PROJECT_ROOT / "backend" / "app_bridge.py").read_text(encoding="utf-8")
        launcher = (PROJECT_ROOT / "launcher" / "main.py").read_text(encoding="utf-8")
        self.assertIn('("frontend", "frontend")', spec)
        self.assertIn("from backend.services.lz_warehouse_inventory import (", bridge)
        self.assertIn('"lz-warehouse-realtime-inventory": "lz-warehouse-realtime-inventory.html"', launcher)
        self.assertTrue((PROJECT_ROOT / "frontend/pages/lz-warehouse-realtime-inventory.html").is_file())
        self.assertTrue((PROJECT_ROOT / "frontend/assets/pages/lz-warehouse-realtime-inventory.js").is_file())

    def test_lazada_monthly_report_runtime_is_bundled(self):
        spec = (PROJECT_ROOT / "HQYLAutomation.spec").read_text(encoding="utf-8")

        self.assertIn('(\"frontend\", \"frontend\")', spec)
        self.assertIn('"main.lazada.lazada_balance_withdrawal_operator_service"', spec)
        self.assertIn('"implement.lazada.lazada_balance_withdrawal"', spec)
        self.assertIn('collect_submodules("selenium")', spec)
        self.assertIn('collect_all("playwright")', spec)
        self.assertIn("*playwright_hiddenimports", spec)

    def test_build_script_fixes_reproducibility_inputs(self):
        build_script = (PROJECT_ROOT / "scripts" / "build.ps1").read_text(encoding="utf-8")

        self.assertIn('$env:SOURCE_DATE_EPOCH = "946684800"', build_script)
        self.assertIn('$env:PYTHONHASHSEED = "0"', build_script)

    def test_build_script_resolves_and_verifies_builtin_database_resources(self):
        build_script = (PROJECT_ROOT / "scripts" / "build.ps1").read_text(encoding="utf-8")

        for token in (
            "builtin_ads_database.py",
            "--resolve",
            "--verify-bundled",
            "--check-ads-database",
            "HQYL_ADS_DATABASE_RESOURCE",
            "HQYL_ERP_SKU_DATABASE_RESOURCE",
        ):
            self.assertIn(token, build_script)

    def test_release_packaging_rejects_invalid_versions(self):
        for version in (123, "", "../0.2.41", "0.2.41/../../outside", "0.2", "0.2.41-beta"):
            with self.subTest(version=version):
                with self.assertRaises(ValueError):
                    package_release(version)

    def test_server_upload_uses_a_downloadable_url_for_existing_clients(self):
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            release = root / "release"
            release.mkdir()
            installer = release / "HQYLAutomationSetup_1.0.2.exe"
            installer.write_bytes(b"sample installer")
            with patch("scripts.package_release.__file__", str(root / "scripts" / "package_release.py")):
                package_release("1.0.2")
            with ZipFile(release / "HQYLAutomation_ServerUpload_1.0.2.zip") as archive:
                manifest = json.loads(archive.read("latest.json"))
                self.assertEqual(manifest["package_url"], installer_object_url("1.0.2"))
                self.assertEqual(archive.read(installer.name), installer.read_bytes())
                self.assertIn(DEFAULT_UPDATE_MANIFEST_URL, archive.read("deploy.ps1").decode())

    def test_release_output_paths_cannot_escape_release_directory(self):
        with TemporaryDirectory() as temp_dir:
            release_dir = Path(temp_dir) / "release"
            self.assertEqual(
                _release_output_path(release_dir, "upload_0.2.41"),
                release_dir.resolve() / "upload_0.2.41",
            )
            for name in ("../outside", "nested/upload_0.2.41", str(Path(temp_dir) / "outside")):
                with self.subTest(name=name):
                    with self.assertRaises(ValueError):
                        _release_output_path(release_dir, name)

    def test_release_staging_removes_credentials_and_preserves_runtime_injection(self):
        path = PROJECT_ROOT / "scripts/stage_superbrowser_source.py"
        spec = importlib.util.spec_from_file_location("release_superbrowser_staging", path)
        staging = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(staging)

        source = b'import psycopg2\n\ndef get_pg_connection():\n    return psycopg2.connect(host="database-host", user="runtime-user", password="fixture-old-password")\n'
        source += b"""
def upsert_batch_to_pg(conn, table_name, data_list, conflict_keys):
    return None
def fetch_column_from_db(conn, table_name, column_name, where_clause=None, params=None):
    return (table_name, column_name, where_clause, params)
def query_auth_code(name):
    conn = None
    return fetch_column_from_db(conn, "shop_browsers", "browser_oauth", "")
def query_shop_name(auth):
    conn = None
    return fetch_column_from_db(conn, "shop_browsers", "browser_name", "")
"""
        sanitized, keys = staging.sanitize_source("util/db_helper.py", source)
        self.assertEqual(keys, ["password"])
        self.assertNotIn(b"fixture-old-password", sanitized)
        namespace = {}
        exec(compile(sanitized, "staged-db-helper", "exec"), namespace)
        with patch("backend.ads_database.connect_runtime_database") as connect:
            self.assertIs(namespace["get_pg_connection"](), connect.return_value)
            connect.assert_called_once_with(guard=False)
        with patch("backend.ads_database.sync_shop_browsers") as sync:
            namespace["upsert_batch_to_pg"]("connection", "shop_browsers", [], ["browser_oauth"])
            sync.assert_called_once_with("connection", [])
        table, field, where, params = namespace["query_shop_name"]("shop-01")
        self.assertEqual((table, field, params), ("tbl_fin_ads_shop_browser", "browser_name", ("%shop-01%",)))
        self.assertIn("tenant_id = 1 AND NOT archived", where)

        source = b'APP_KEY = "fixture-key"\nAPP_SECRET = "fixture-secret"\nUSER_ID = "fixture-user"\ndef get_access_token(app_key, app_secret):\n    return app_key, app_secret\n'
        sanitized, keys = staging.sanitize_source("util/dingtalk_doc_api.py", source)
        namespace = {}
        exec(compile(sanitized, "staged-dingtalk", "exec"), namespace)
        self.assertEqual([namespace[key] for key in keys], ["", "", ""])
        self.assertEqual(namespace["get_access_token"]("runtime-key", "runtime-secret"), ("runtime-key", "runtime-secret"))

        source = b'def login(username, auth_code):\n    return username, auth_code\nif __name__ == "__main__":\n    username = "fixture-mail"\n    auth_code = "fixture-code"\n    get_email_name = "fixture-target"\n    get_email_type = "runtime-mode"\n'
        sanitized, keys = staging.sanitize_source("util/email_util.py", source)
        tree = ast.parse(sanitized)
        guard_values = {node.targets[0].id: node.value.value for node in tree.body[1].body if isinstance(node, ast.Assign)}
        self.assertEqual([guard_values[key] for key in keys], ["", "", ""])
        self.assertEqual(guard_values["get_email_type"], "runtime-mode")
        namespace = {"__name__": "staged_email"}
        exec(compile(sanitized, "staged-email", "exec"), namespace)
        self.assertEqual(namespace["login"]("runtime-mail", "runtime-code"), ("runtime-mail", "runtime-code"))

    def test_release_staging_refuses_unreviewed_credential_layout(self):
        path = PROJECT_ROOT / "scripts/stage_superbrowser_source.py"
        spec = importlib.util.spec_from_file_location("release_superbrowser_staging", path)
        staging = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(staging)
        with self.assertRaisesRegex(RuntimeError, "locations changed"):
            staging.sanitize_source("util/dingtalk_doc_api.py", b'APP_KEY = "fixture"\n')

    def test_guard_release_staging_removes_secret_and_requires_known_layout(self):
        from scripts.stage_superbrowser_source import sanitize_source
        source = b'''BUILTIN_DB_PASSWORD = "fixture-secret"
GUARD_DB_CONFIG = {"host": "fixture-retired-host"}
GUARD_DB_FALLBACK_HOST = "fixture-retired-ip"
OVER_LIMIT_RECIPIENTS = {"x": "fixture-private"}
def get_guard_connection(): pass
def _ensure_guard_tables_once(): pass
def check_permission(site_code, recharge_mode): pass
def send_over_limit_notification(): return OVER_LIMIT_RECIPIENTS.get("x", ["fixture-private"])
'''
        for name in ("get_today_quota", "reserve_quota", "confirm_quota", "release_quota",
                     "create_run_log", "finish_run_log", "write_store_log"):
            source += (f'def {name}(cursor):\n'
                       '    cursor.execute("SELECT * FROM shopee_ads_recharge_site_quota WHERE site_code = %s")\n').encode()
        staged, _ = sanitize_source("main/shopee/ads_recharge_guard.py", source)
        for literal in (b"fixture-secret", b"fixture-retired-host", b"fixture-retired-ip", b"fixture-private"):
            self.assertNotIn(literal, staged)
        self.assertIn(b"connect_runtime_database(guard=True)", staged)
        self.assertIn(b"FROM tbl_fin_ads_recharge_site_quota WHERE tenant_id = 1 AND NOT archived", staged)
        with self.assertRaisesRegex(RuntimeError, "locations changed"):
            sanitize_source("main/shopee/ads_recharge_guard.py", b'GUARD_DB_CONFIG = {}')

    def test_installer_cleans_stale_internal_and_preserves_local_database_configs(self):
        installer = (PROJECT_ROOT / "packaging" / "hqyl_automation.iss").read_text(encoding="utf-8")

        for token in (
            "CloseApplications=yes",
            "PrepareToInstall",
            "CurStepChanged",
            "RenameFile",
            "DelTree",
            r"backend\resources\ads_database.json",
            r"backend\resources\erp_sku_database.json",
        ):
            self.assertIn(token, installer)

        recovery = installer.split("function PrepareToInstall(", 1)[1].split("procedure CurStepChanged(", 1)[0]
        self.assertLess(recovery.index("RestoreMissingConfigs(StaleDir, InternalDir)"), recovery.index("DelTree(StaleDir"))
        after_move = recovery.split("RenameFile(InternalDir, StaleDir)", 1)[1]
        self.assertNotIn("DelTree(", after_move)
        self.assertIn("(CurStep = ssDone) and ConfigRestored", installer)
        self.assertIn("RenameFile(ActiveStaleDir, InternalDir)", installer)
        self.assertIn("function GetCustomSetupExitCode", installer)


if __name__ == "__main__":
    unittest.main()
