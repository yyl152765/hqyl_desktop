from email.message import EmailMessage
from imaplib import IMAP4
from unittest import TestCase
from unittest.mock import Mock, patch

from backend.core import kec_mail

ADDRESS = "example-kec@163.com"
AUTH = "synthetic-test-password"


def message(body, *, subject="KEC 登录", sender="KEC <sender@example.invalid>",
            recipient=ADDRESS, html=False):
    email = EmailMessage()
    email["From"] = sender
    email["To"] = recipient
    email["Subject"] = subject
    email.set_content(body, subtype="html" if html else "plain")
    return email.as_bytes()


class MailTests(TestCase):
    def setUp(self):
        connection = patch.object(kec_mail.imaplib, "IMAP4_SSL")
        self.connect = connection.start()
        self.addCleanup(connection.stop)
        self.client = self.connect.return_value
        self.client._simple_command.return_value = ("OK", [])
        self.client.select.return_value = ("OK", [b"2"])
        self.responses = {"UIDVALIDITY": b"22", "UIDNEXT": b"41"}
        self.client.response.side_effect = lambda key: (key, [self.responses.get(key)])
        self.client.uid.side_effect = self.imap
        self.uids = [b"40 41"]
        self.mails = {}
        self.bodies = []

    def imap(self, command, uid, *args):
        if command == "SEARCH":
            return "OK", [self.uids.pop(0)]
        if command != "FETCH" or "BODY.PEEK" not in args[0]:
            raise AssertionError("expected read-only fetch")
        source = self.mails[int(uid)]
        if "HEADER.FIELDS" in args[0]:
            source = source.split(b"\n\n", 1)[0] + b"\n\n"
        else:
            self.bodies.append(int(uid))
        return "OK", [(b"1 (BODY[]", source), b")"]

    def wait(self, **options):
        return kec_mail.wait_mail_code(ADDRESS, AUTH, ("22", 40), **options)

    def test_test_connection_and_baseline_are_read_only(self):
        self.assertIsNone(kec_mail.test_mail_connection(ADDRESS, AUTH))
        self.client.select.assert_called_once_with("INBOX", readonly=True)
        self.assertEqual(self.client._simple_command.call_args.args[0], "ID")
        self.assertEqual(self.connect.call_args.args, ("imap.163.com", 993))
        self.assertTrue(self.connect.call_args.kwargs["ssl_context"].check_hostname)
        self.assertGreater(self.connect.call_args.kwargs["timeout"], 0)
        self.assertEqual(self.client.debug, 0)
        self.client.uid.assert_not_called()
        self.client.logout.assert_called_once()
        self.assertEqual(kec_mail.mail_baseline(ADDRESS, AUTH), ("22", 40))

    def test_uidnext_fallback_including_empty_inbox(self):
        self.responses.pop("UIDNEXT")
        self.uids = [b"40", b""]
        self.assertEqual(kec_mail.mail_baseline(ADDRESS, AUTH), ("22", 40))
        self.client.uid.assert_called_once_with("SEARCH", None, "*")
        self.assertEqual(kec_mail.mail_baseline(ADDRESS, AUTH), ("22", 0))

    def test_only_new_messages_with_correct_sender_and_recipient_are_read(self):
        self.uids = [b"40 41 42 43"]
        self.mails = {
            41: message("验证码：123456", sender="Shop <news@example.invalid>", subject="购物验证码"),
            42: message("验证码：345678", recipient="elsewhere@example.invalid"),
            43: message("请使用验证码：012345，五分钟内有效。"),
        }
        self.assertEqual(self.wait(), "012345")
        self.assertEqual(self.bodies, [43])
        self.assertEqual(self.client.uid.call_args_list[0].args, ("SEARCH", None, "UID", "41:*"))
        self.client.logout.assert_called_once()

    def test_account_login_checks_exact_sender_domain_and_full_title_before_body(self):
        title = "Sample-1.KeC - 登录验证/Verification"
        sender = "Example <test@KLN.COM>"
        self.mails = {
            41: message("验证码：123456", subject=title, sender="KEC <test@kln.com.example.invalid>"),
            42: message("验证码：123456", subject=title, sender="KEC <test@sub.kln.com>"),
            43: message("验证码：123456", subject=title, sender='"test@kln.com" <test@example.invalid>'),
            44: message("验证码：123456", subject=title, sender=sender + ", other@example.invalid"),
            45: message("验证码：123456", subject="Other" + title, sender=sender),
            46: message("验证码：123456", subject=title + " 转发", sender=sender),
            47: message("验证码：123456", subject="Sample-1.kec - 重置密码/Reset", sender=sender),
            48: message("验证码：123456", subject=title, sender=sender, recipient="other@example.invalid"),
            49: message("验证码：654321", subject=title, sender=sender),
        }
        self.uids = [b"41 42 43 44 45 46 47 48 49"]
        self.assertEqual(self.wait(username="sample-1.kec"), "654321")
        self.assertEqual(self.bodies, [49])

    def test_account_login_rejects_username_without_kec_suffix(self):
        self.mails = {41: message("验证码：123456", subject="demo - 登录验证/verification", sender="test@kln.com")}
        self.assertEqual(kec_mail._message_codes(self.client, 41, ADDRESS, username="demo"), set())
        self.assertEqual(self.bodies, [])

    def test_html_and_multipart_ignore_styles_and_attachments(self):
        mail = EmailMessage()
        mail["From"] = "KEC <sender@example.invalid>"
        mail["To"] = ADDRESS
        mail["Subject"] = "KEC Login"
        mail.set_content("Your verification code is 720031")
        mail.add_alternative("<style>OTP 222222</style><p>Verification code is&nbsp;<b>720031</b></p>",
                             subtype="html")
        mail.add_attachment("验证码：444444", filename="archive.txt")
        self.mails[41] = mail.as_bytes()
        self.assertEqual(self.wait(), "720031")

    def test_html_only_english(self):
        self.mails[41] = message("<div><b>023456</b> is your KEC verification code.</div>", html=True)
        self.assertEqual(self.wait(), "023456")

    def test_different_codes_are_not_guessed(self):
        self.uids = [b"41 42"]
        self.mails = {41: message("验证码为：123456"), 42: message("验证码为：456789")}
        with self.assertRaisesRegex(ValueError, "多个不同") as caught:
            self.wait()
        self.assertNotIn("123456", str(caught.exception))
        self.assertNotIn("456789", str(caught.exception))

    def test_ignore_unrelated_numbers_and_already_scanned_mail(self):
        self.uids = [b"40 41", b"41 42"]
        self.mails = {41: message("运单编号 123456，验证码服务暂不可用"), 42: message("验证码：654321")}
        with patch.object(kec_mail.time, "monotonic", side_effect=range(100)), \
                patch.object(kec_mail.time, "sleep"):
            self.assertEqual(self.wait(), "654321")
        self.assertEqual(self.bodies, [41, 42])
        self.assertEqual(self.client.uid.call_args_list[3].args, ("SEARCH", None, "UID", "42:*"))

    def test_changed_validity_stops_before_fetch(self):
        self.responses["UIDVALIDITY"] = b"23"
        with self.assertRaisesRegex(ValueError, "标识已变化"):
            self.wait()
        self.client.uid.assert_not_called()
        self.client.logout.assert_called_once()

    def test_cancel_preserved_and_session_closed(self):
        cancel = RuntimeError("cancelled")
        callback = Mock(side_effect=[None, None, cancel])
        with self.assertRaises(RuntimeError) as caught:
            self.wait(check_cancel=callback)
        self.assertIs(caught.exception, cancel)
        self.client.logout.assert_called_once()

    def test_timeout_does_not_read_old_mail(self):
        self.uids = [b"40"]
        with patch.object(kec_mail.time, "monotonic", side_effect=range(100)), \
                patch.object(kec_mail.time, "sleep"), self.assertRaisesRegex(TimeoutError, "未在规定时间"):
            self.wait(timeout=5)
        self.client.uid.assert_called_once_with("SEARCH", None, "UID", "41:*")
        self.client.logout.assert_called_once()

    def test_invalid_credentials_never_sent(self):
        for address, auth in (("example@example.invalid", AUTH), ("...@163.com", AUTH), (ADDRESS, ""),
                              (ADDRESS, "x\r\ny"), (ADDRESS, "x y")):
            with self.subTest(address=address), self.assertRaises(ValueError):
                kec_mail.mail_baseline(address, auth)
        self.connect.assert_not_called()

    def test_settings_validation_is_local_and_preserves_authorization_case(self):
        self.assertEqual(kec_mail.validate_mail_credentials(f" {ADDRESS.upper()} ", " AbCd "), (ADDRESS, "AbCd"))
        self.connect.assert_not_called()

    def test_errors_are_sanitized(self):
        for failure, expected in ((IMAP4.error(AUTH), ValueError), (TimeoutError(ADDRESS), TimeoutError)):
            self.client.login.side_effect = failure
            with self.assertRaises(expected) as caught:
                kec_mail.test_mail_connection(ADDRESS, AUTH)
            self.assertNotIn(AUTH, str(caught.exception))
            self.assertNotIn(ADDRESS, str(caught.exception))
        self.assertEqual(self.client.logout.call_count, 2)
