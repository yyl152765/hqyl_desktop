from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app_bridge import AccountRequiredError, AppBridge
from backend.config_store import ConfigStore


class KecAccountTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("backend.config_store._load_legacy_dingtalk_credentials", return_value={}))
        self.enterContext(patch("backend.config_store._load_default_dingtalk_user_bindings", return_value=[]))
        if sys.platform != "win32":
            # Exercise binding and validation without requiring Windows on CI.
            self.enterContext(patch("backend.core.account_secrets._dpapi",
                                    side_effect=lambda data, **_: data[::-1]))
        self.path = root / "settings.json"
        self.bridge = AppBridge()
        self.bridge.config_store = ConfigStore(self.path)
        self.bridge.config_store.logs_dir = root / "logs"

    def _add(self, vendor, username, password, **extra):
        result = self.bridge.add_account({"vendor": vendor, "username": username, "password": password, "extra": extra})
        self.assertTrue(result["ok"], result.get("error"))
        self.assertNotIn(password, json.dumps(result))
        return result["account_state"]["accounts"][-1]

    def _mail(self, user="fixture"):
        return self._add("mail", f"{user}@163.com", f"Token-{user}", unsafe_field="discard")

    def _kec(self, mail, user="operator"):
        return self._add("kec", user, f"Password-{user}", mail_account_id=mail["id"], unsafe_field="discard")

    def test_secrets_never_returned_and_only_bound_mail_is_used(self):
        mail = self._mail()
        kec = self._kec(mail)
        unrelated = self._mail("other")
        self.assertEqual(mail["extra"], {})
        self.assertEqual(kec["extra"], {"mail_account_id": mail["id"]})
        self.assertTrue(self.bridge.save_settings({"rows_per_page": 200})["ok"])
        raw = self.path.read_text(encoding="utf-8")
        data = json.loads(raw)
        for account in data["accounts"]:
            self.assertNotIn("password", account)
            self.assertTrue(account["password_dpapi"])
        self.assertEqual(data["active_account_ids"]["mail"], unrelated["id"])
        public = json.dumps(self.bridge.get_app_info())
        for secret in ("Token-fixture", "Token-other", "Password-operator", "discard"):
            self.assertNotIn(secret, raw)
            self.assertNotIn(secret, public)
        self.assertNotIn("password_dpapi", public)
        self.assertNotIn("Password-operator", repr(self.bridge.config_store.load().accounts))
        payload = self.bridge._payload_with_account({
            "username": "wrong", "password": "wrong", "mail_account_id": unrelated["id"],
            "mail_address": "wrong", "mail_password": "wrong", "month": "2026-11",
        }, "kec")
        self.assertEqual(payload, {
            "account_id": kec["id"], "username": "operator", "password": "Password-operator",
            "mail_account_id": mail["id"], "mail_address": "fixture@163.com",
            "mail_password": "Token-fixture", "month": "2026-11",
        })

    def test_switch_rebind_rotate_and_delete(self):
        mail, other = self._mail(), self._mail("other")
        first = self._kec(mail)
        second = self._kec(other, "second")
        self.assertEqual(self.bridge._payload_with_account({}, "kec")["account_id"], second["id"])
        self.assertTrue(self.bridge.select_account("kec", first["id"])["ok"])
        self.assertFalse(self.bridge.delete_account(mail["id"])["ok"])
        edited = self.bridge.update_account(dict(first, name="测试", password="", extra={"mail_account_id": other["id"]}))
        self.assertTrue(edited["ok"])
        self.assertTrue(self.bridge.delete_account(mail["id"])["ok"])
        self.assertFalse(self.bridge.delete_account(other["id"])["ok"])
        self.assertTrue(self.bridge.update_account(dict(other, password="Updated-token"))["ok"])
        resolved = self.bridge._payload_with_account({}, "kec")
        self.assertEqual(resolved["password"], "Password-operator")
        self.assertEqual(resolved["mail_password"], "Updated-token")
        self.assertEqual(resolved["mail_address"], other["username"])
        changed = self.bridge.update_account(dict(edited["account_state"]["accounts"][2], password="Updated-pass"))
        self.assertTrue(changed["ok"])
        self.assertEqual(self.bridge._payload_with_account({}, "kec")["password"], "Updated-pass")
        self.assertTrue(self.bridge.delete_account(first["id"])["ok"])
        self.assertFalse(self.bridge.delete_account(other["id"])["ok"])
        self.assertTrue(self.bridge.delete_account(second["id"])["ok"])
        self.assertTrue(self.bridge.delete_account(other["id"])["ok"])
        with self.assertRaises(AccountRequiredError):
            self.bridge._payload_with_account({}, "kec")

    def test_validate_email_vendor_and_binding(self):
        mail = self._mail()
        other = self._add("mabang", "erp-demo", "fixture-erp-pass")
        for email, token in [("test@example.com", "abc"), ("demo@163.com", " "), ("FIXTURE@163.COM", "abc")]:
            self.assertFalse(self.bridge.add_account({"vendor": "mail", "username": email, "password": token})["ok"])
        for extra in ({}, {"mail_account_id": "missing"}, {"mail_account_id": other["id"]}):
            self.assertFalse(self.bridge.add_account({"vendor": "kec", "username": "demo", "password": "kec",
                                                          "extra": extra})["ok"])
        self.assertFalse(self.bridge.update_account(dict(mail, username="renamed@163.com"))["ok"])
        self.assertFalse(self.bridge.update_account(dict(other, password="unsafe"))["ok"])
        self.assertFalse(self.bridge.save_settings({"accounts": []})["ok"])
        self.assertEqual(self.bridge._payload_with_account({}, "mabang")["password"], "fixture-erp-pass")

    def test_test_connection_requires_mail_id_and_hides_errors(self):
        mail = self._mail()
        kec = self._kec(mail)
        with patch("backend.core.kec_mail.test_mail_connection") as connect:
            for invalid in ("", None, kec["id"], "unknown"):
                self.assertFalse(self.bridge.test_mail_connection(invalid)["ok"])
            connect.assert_not_called()
            self.assertEqual(self.bridge.test_mail_connection(mail["id"]), {"ok": True})
            connect.assert_called_once_with("fixture@163.com", "Token-fixture")
            for failure in (ValueError("Token-fixture"), TimeoutError("Token-fixture")):
                connect.side_effect = failure
                result = self.bridge.test_mail_connection(mail["id"])
                self.assertFalse(result["ok"])
                self.assertNotIn("Token-fixture", result["error"])

    def test_corrupt_credential_does_not_break_other_settings_or_get_replaced(self):
        mail = self._mail()
        self._kec(mail)
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        payload["accounts"][0]["password_dpapi"] = "invalid!"
        self.path.write_text(json.dumps(payload), encoding="utf-8")
        self.assertTrue(self.bridge.save_settings({"rows_per_page": 300})["ok"])
        self.assertEqual(self.bridge.config_store.load().accounts[0].password_dpapi, "invalid!")
        with self.assertRaisesRegex(ValueError, "Windows"):
            self.bridge._payload_with_account({}, "kec")
        with patch("backend.core.kec_mail.test_mail_connection") as connect:
            self.assertFalse(self.bridge.test_mail_connection(mail["id"])["ok"])
            connect.assert_not_called()
        self.assertTrue(self.bridge.update_account(dict(mail, password="Replaced-token"))["ok"])
        self.assertEqual(self.bridge._payload_with_account({}, "kec")["mail_password"], "Replaced-token")

    def test_no_cleartext_fallback_if_dpapi_cannot_save(self):
        self._mail()
        before = self.path.read_bytes()
        with patch("backend.core.account_secrets._dpapi", side_effect=OSError("fixture-secret")):
            result = self.bridge.add_account({"vendor": "mail", "username": "new@163.com", "password": "fixture-secret"})
        self.assertFalse(result["ok"])
        self.assertNotIn("fixture-secret", str(result))
        self.assertEqual(before, self.path.read_bytes())


if __name__ == "__main__":
    unittest.main()
