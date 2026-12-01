"""Offline tests for migration and the recharge startup gate."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import psycopg2
from backend import ads_database as database
from backend.services import shopee_ads_recharge as service

class AdsDatabaseConfigurationTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"HQYL_GUARD_DB_HOST": "fixture.invalid", "HQYL_GUARD_DB_USER": "fixture",
                                     "HQYL_GUARD_DB_PASSWORD": "configured"}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_requires_correct_target(self):
        for key, value in (("HOST", "rpa.whhqyl.com.cn"), ("HOST", "47.112.20.68"), ("NAME", "rpa_db"), ("NAME", "wh_rpa"),
                           ("PORT", "65536"), ("SCHEMA", "bad;syntax")):
            with self.subTest(key=key, value=value), patch.dict(os.environ, {"HQYL_GUARD_DB_" + key: value}):
                with self.assertRaises(ValueError):
                    database.connection_parameters("configured")

    def test_one_private_url_is_used_for_both_connections(self):
        env = {"HQYL_GUARD_DATABASE_URL": "postgresql://worker:p%40ss@secure.example:5544/hrms?sslmode=verify-full",
               "HQYL_GUARD_DB_NAME": "rpa_db", "HQYL_GUARD_DB_PORT": "9999"}
        with patch.dict(os.environ, env), patch.object(psycopg2, "connect") as connect:
            for guard in (True, False):
                database.connect_runtime_database(guard)
                params = connect.call_args.kwargs
                self.assertEqual((params["dbname"], params["host"], params["port"], params["user"], params["password"]),
                                 ("hrms", "secure.example", "5544", "worker", "p@ss"))
                self.assertEqual(params["sslmode"], "verify-full")

    def test_hrms_proxy_authentication_stays_on_an_approved_transport(self):
        url = "postgresql://worker:dummy@finance.internal/hrms?sslmode=disable"
        with patch.dict(os.environ, {"HQYL_GUARD_DATABASE_URL": url}):
            with self.assertRaises(ValueError):
                database.connection_parameters()
            with patch.dict(os.environ, {"HQYL_GUARD_DB_PRIVATE_NETWORK": "1"}):
                self.assertEqual(database.connection_parameters()["require_auth"], "scram-sha-256,md5")
        self.assertEqual(database.connection_parameters()["require_auth"], "scram-sha-256")

    def test_private_url_rejects_old_targets_and_never_uses_another_password(self):
        for url in ("postgresql://worker:fixture@secure.example/rpa_db", "postgresql://worker:fixture@47.112.20.68/hrms",
                    "postgresql://worker:fixture@secure.example/hrms?options=bad", "postgresql://worker@secure.example/hrms",
                    "invalid-private-fixture"):
            with patch.dict(os.environ, {"HQYL_GUARD_DATABASE_URL": url}):
                with self.assertRaises(ValueError) as err:
                    database.connection_parameters()
                self.assertNotIn("private-fixture", str(err.exception))

    def test_absent_password_stops_before_stores(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(database, "builtin_connection_settings", return_value={}), \
                patch.object(service, "get_site_module") as load:
            with self.assertRaisesRegex(ValueError, "连接配置不完整"):
                service.run_shopee_ads_recharge(SimpleNamespace(site_code="id"))
        load.assert_not_called()

    def test_validation_checks_target_tables_readonly_and_closes(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        for row, valid in ((("hrms", True), True), (("hrms", False), False), (("other", True), False)):
            cursor.fetchone.side_effect = [row, (True,)]
            with patch.object(psycopg2, "connect", return_value=connection) as connect:
                if valid:
                    database.validate_connection("configured")
                else:
                    with self.assertRaises(ValueError):
                        database.validate_connection("configured")
            self.assertIn("default_transaction_read_only=on", connect.call_args.kwargs["options"])
            self.assertTrue(any(len(c.args) == 2 and "tbl_fin_ads_shop_browser" in c.args[1][0]
                                for c in cursor.execute.call_args_list))
        self.assertEqual(connection.close.call_count, 3)

    def test_no_credential_leak_or_legacy_retry(self):
        with patch.object(psycopg2, "connect", side_effect=psycopg2.OperationalError("private-fixture")) as connect:
            with self.assertRaisesRegex(ValueError, "连接失败") as err:
                database.validate_connection("configured")
        self.assertNotIn("private-fixture", str(err.exception))
        connect.assert_called_once()

    def test_both_recharge_and_shop_sync_use_provisioned_database(self):
        report = database.self_check()
        self.assertTrue(report["builtin_configuration_supported"])
        self.assertTrue(report["guard_and_sync_injection"])
        self.assertEqual(report["real_database_connections"], 0)

    def test_clean_install_loads_built_in_hrms_connection_for_both_consumers(self):
        fixture = {"host": "builtin.example.invalid", "port": "5432", "dbname": "hrms",
                   "user": "build-fixture", "password": "synthetic-secret", "sslmode": "prefer"}
        with TemporaryDirectory() as folder:
            resource = Path(folder) / "ads_database.json"
            resource.write_text(json.dumps(fixture), encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True), patch.object(database, "BUILTIN_CONNECTION_PATH", resource), \
                    patch.object(psycopg2, "connect") as connect:
                for guard in (True, False):
                    database.connect_runtime_database(guard)
                    params = connect.call_args.kwargs
                    self.assertEqual({key: params[key] for key in fixture}, fixture)
                    self.assertEqual(params["require_auth"], "scram-sha-256,md5")
                    self.assertIn("search_path=pg_catalog,shopee_ads", params["options"])

    def test_invalid_built_in_resource_never_reaches_database(self):
        fixture = {"host": "builtin.example.invalid", "dbname": "hrms", "user": "build-fixture",
                   "password": "synthetic-secret"}
        invalid = ["broken-synthetic-secret", json.dumps([]), json.dumps(dict(fixture, dbname="rpa_db")),
                   json.dumps(dict(fixture, options="private-synthetic-secret")),
                   json.dumps(dict(fixture, port=5432)), json.dumps(dict(fixture, private_network="true"))]
        with TemporaryDirectory() as folder:
            resource = Path(folder) / "ads_database.json"
            with patch.dict(os.environ, {}, clear=True), patch.object(database, "BUILTIN_CONNECTION_PATH", resource), \
                    patch.object(psycopg2, "connect") as connect:
                for payload in invalid:
                    with self.subTest(payload_type=type(payload).__name__):
                        resource.write_text(payload, encoding="utf-8")
                        with self.assertRaisesRegex(ValueError, "内置.*无效") as error:
                            database.connect_runtime_database()
                        self.assertNotIn("synthetic-secret", str(error.exception))
                connect.assert_not_called()

    def test_explicit_environment_overrides_built_in_without_mixing_credentials(self):
        with patch.object(database, "builtin_connection_settings") as builtin:
            self.assertEqual(database.connection_parameters()["password"], "configured")
            with patch.dict(os.environ, {"HQYL_GUARD_DATABASE_URL": "postgresql://url-user:url-secret@url.example/hrms"}):
                params = database.connection_parameters()
                self.assertEqual((params["user"], params["password"]), ("url-user", "url-secret"))
            with patch.dict(os.environ, {"HQYL_GUARD_DB_HOST": "partial.example"}, clear=True):
                with self.assertRaisesRegex(ValueError, "连接配置不完整"):
                    database.connection_parameters()
            builtin.assert_not_called()

    def test_machine_candidate_ips_prefers_real_ips_over_proxy_tun(self):
        with patch.object(database, "_local_host_ipv4s", return_value=["1.1.1.28", "172.19.48.1", "198.18.0.1"]):
            self.assertEqual(database.machine_candidate_ips("198.18.0.1"), ["1.1.1.28", "172.19.48.1"])
        with patch.object(database, "_local_host_ipv4s", return_value=["198.18.0.1"]):
            self.assertEqual(database.machine_candidate_ips("198.18.0.1"), ["198.18.0.1"])

    def test_authorized_machine_matches_lan_ip_when_proxy_tun_is_primary(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [("1.1.1.28", "all", True, True)]
        context = {"ip": "198.18.0.1", "computer_name": "DESKTOP-F6O165R", "windows_username": "Mayn"}
        with patch.object(database, "_local_host_ipv4s", return_value=["1.1.1.28", "172.19.48.1", "198.18.0.1"]), \
                patch.object(database, "connect_runtime_database", return_value=connection):
            result = database.authorized_machine(context, "id", "sheet")
        self.assertEqual(result["ip"], "1.1.1.28")
        self.assertEqual(cursor.execute.call_args.args[1], (["1.1.1.28", "172.19.48.1"],))

    def test_authorized_machine_denies_unlisted_or_disallowed_mode_with_ip_hint(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [("1.1.1.28", "th,ph", True, False)]
        context = {"ip": "198.18.0.1", "computer_name": "DESKTOP-F6O165R", "windows_username": "Mayn"}
        with patch.object(database, "_local_host_ipv4s", return_value=["1.1.1.28", "198.18.0.1"]), \
                patch.object(database, "connect_runtime_database", return_value=connection):
            with self.assertRaisesRegex(PermissionError, "1.1.1.28"):
                database.authorized_machine(context, "id", "sheet")
            with self.assertRaisesRegex(PermissionError, "1.1.1.28"):
                database.authorized_machine(context, "th", "custom")
            cursor.fetchall.return_value = []
            with self.assertRaisesRegex(PermissionError, "1.1.1.28"):
                database.authorized_machine(context, "th", "sheet")
