"""Private build inputs must be explicit and stay outside published source."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.builtin_ads_database import (
    default_private_resource_candidates,
    release_connection_data,
    resolve_private_resource,
    verify_bundled_resources,
)


class BuiltinDatabasePackagingTests(unittest.TestCase):
    def test_requires_an_explicit_external_untracked_resource(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source_export = root / "export"
            source_export.mkdir()
            private = root / "private"
            private.mkdir()
            resource = private / "ads_database.json"
            resource.write_text(json.dumps({"host": "fixture.invalid", "dbname": "hrms", "user": "fixture",
                                            "password": "test-value", "sslmode": "prefer"}), encoding="utf-8")
            self.assertEqual(release_connection_data("", source_export), [])
            self.assertEqual(release_connection_data(str(resource), source_export), [(str(resource), "backend/resources")])
            with self.assertRaisesRegex(ValueError, "absolute"):
                release_connection_data("ads_database.json", source_export)
            with self.assertRaisesRegex(ValueError, "outside"):
                release_connection_data(str(resource), private)
            git_environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_CONFIG_")}
            with patch.dict(os.environ, git_environment, clear=True):
                subprocess.run(["git", "init", "--quiet", str(private)], check=True)
                subprocess.run(["git", "-C", str(private), "add", "--", resource.name], check=True)
                with self.assertRaisesRegex(ValueError, "tracked"):
                    release_connection_data(str(resource), source_export)

    def test_invalid_resource_stops_packaging(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            resource = root / "ads_database.json"
            resource.write_text('{"password": "fixture-only"}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "内置.*无效") as error:
                release_connection_data(str(resource), root / "export")
            self.assertNotIn("fixture-only", str(error.exception))

    def test_resolve_private_resource_prefers_explicit_env_and_discovers_localappdata(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source_export = root / "export"
            source_export.mkdir()
            local_app_data = root / "LocalAppData"
            current_dir = local_app_data / "HQYL" / "private-releases" / "current"
            legacy_dir = local_app_data / "HQYL" / "private-releases" / "1.0.6"
            current_dir.mkdir(parents=True)
            legacy_dir.mkdir(parents=True)

            legacy_ads = legacy_dir / "ads_database.json"
            legacy_ads.write_text(json.dumps({
                "host": "legacy.invalid", "port": "5432", "dbname": "hrms",
                "user": "fixture", "password": "legacy-secret", "sslmode": "prefer",
            }), encoding="utf-8")

            self.assertEqual(
                resolve_private_resource("", "ads_database.json", source_export, local_app_data=str(local_app_data)),
                legacy_ads.resolve(),
            )
            self.assertIsNone(
                resolve_private_resource("", "erp_sku_database.json", source_export, local_app_data=str(local_app_data))
            )

            current_ads = current_dir / "ads_database.json"
            current_ads.write_text(json.dumps({
                "host": "current.invalid", "port": "5432", "dbname": "hrms",
                "user": "fixture", "password": "current-secret", "sslmode": "prefer",
            }), encoding="utf-8")
            current_erp = current_dir / "erp_sku_database.json"
            current_erp.write_text(json.dumps({
                "host": "current.invalid", "port": 5432, "database": "globallink_ax",
                "username": "fixture", "password": "erp-secret", "sslmode": "disable",
            }), encoding="utf-8")

            self.assertEqual(
                resolve_private_resource("", "ads_database.json", source_export, local_app_data=str(local_app_data)),
                current_ads.resolve(),
            )
            self.assertEqual(
                resolve_private_resource("", "erp_sku_database.json", source_export, local_app_data=str(local_app_data)),
                current_erp.resolve(),
            )

            explicit_dir = root / "explicit"
            explicit_dir.mkdir()
            explicit_ads = explicit_dir / "ads_database.json"
            explicit_ads.write_text(json.dumps({
                "host": "explicit.invalid", "port": "5432", "dbname": "hrms",
                "user": "fixture", "password": "explicit-secret", "sslmode": "prefer",
            }), encoding="utf-8")
            self.assertEqual(
                resolve_private_resource(str(explicit_ads), "ads_database.json", source_export, local_app_data=str(local_app_data)),
                explicit_ads.resolve(),
            )
            self.assertEqual(default_private_resource_candidates("ads_database.json", ""), [])

            inside_repo = source_export / "ads_database.json"
            inside_repo.write_text(explicit_ads.read_text(encoding="utf-8"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "outside"):
                resolve_private_resource(str(inside_repo), "ads_database.json", source_export, local_app_data=str(local_app_data))

            git_environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_CONFIG_")}
            with patch.dict(os.environ, git_environment, clear=True):
                subprocess.run(["git", "init", "--quiet", str(explicit_dir)], check=True)
                subprocess.run(["git", "-C", str(explicit_dir), "add", "--", explicit_ads.name], check=True)
                with self.assertRaisesRegex(ValueError, "tracked"):
                    resolve_private_resource(str(explicit_ads), "ads_database.json", source_export, local_app_data=str(local_app_data))

    def test_verify_bundled_resources_validates_both_and_never_leaks_secrets(self):
        with TemporaryDirectory() as folder:
            resources = Path(folder) / "resources"
            resources.mkdir()
            with self.assertRaisesRegex(ValueError, "ads_database.json"):
                verify_bundled_resources(resources)

            ads_file = resources / "ads_database.json"
            ads_file.write_text(json.dumps({
                "host": "bundled.invalid", "port": "5432", "dbname": "hrms",
                "user": "fixture", "password": "synthetic-ads-secret", "sslmode": "prefer",
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "erp_sku_database.json"):
                verify_bundled_resources(resources)

            erp_file = resources / "erp_sku_database.json"
            erp_file.write_text(json.dumps({
                "host": "bundled.invalid", "port": 5432, "database": "globallink_ax",
                "username": "fixture", "password": "synthetic-erp-secret", "sslmode": "disable",
            }), encoding="utf-8")
            self.assertEqual(
                verify_bundled_resources(resources),
                {"ads_database": True, "erp_sku_database": True},
            )

            erp_file.write_text('{"password": "synthetic-erp-secret"}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "erp_sku_database.json") as erp_err:
                verify_bundled_resources(resources)
            self.assertNotIn("synthetic-erp-secret", str(erp_err.exception))

            ads_file.write_text('{"password": "synthetic-ads-secret"}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "ads_database.json") as ads_err:
                verify_bundled_resources(resources)
            self.assertNotIn("synthetic-ads-secret", str(ads_err.exception))
