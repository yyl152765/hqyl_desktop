"""Read only new KEC login codes from a 163 inbox. No credentials or mail are persisted."""

from __future__ import annotations

import imaplib
import re
import ssl
import time
from contextlib import contextmanager, suppress
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
from html.parser import HTMLParser

_SOCKET_TIMEOUT = 12
_HEADERS = "(BODY.PEEK[HEADER.FIELDS (FROM TO DELIVERED-TO SUBJECT)])"
_BODY = "(BODY.PEEK[]<0.262144>)"
_KEC = re.compile(r"(?<![a-z])(?:kec|kerry[\s.-]*e-?commerce)(?![a-z])", re.IGNORECASE)
_LABEL = (
    r"(?:验证码|驗證碼|校验码|动态码|\botp\b|"
    r"\b(?:verification|security|login|authentication|one[- ]time)\s+(?:code|password)\b)"
)
_CODE = re.compile(
    rf"{_LABEL}\s*(?:is|为|為|是)?[\s:：-]*([0-9]{{6}})(?![a-z0-9])"
    rf"|(?<![a-z0-9])([0-9]{{6}})\s*(?:is your|是您的|为您的)\s*(?:KEC\s*)?{_LABEL}",
    re.IGNORECASE,
)


@contextmanager
def _mail_errors():
    """Never expose IMAP responses, mail contents or library exceptions to the job log."""
    try:
        yield
    except TimeoutError:
        raise TimeoutError("连接 163 邮箱超时，请检查网络后重试") from None
    except Exception:  # noqa: BLE001 - third-party mail content can also surface in parser errors
        raise ValueError("无法读取 163 收件箱，请检查邮箱、授权码、IMAP 服务及网络") from None


def validate_mail_credentials(address: str, password: str) -> tuple[str, str]:
    """Normalize locally for both the settings page and the IMAP client."""
    address = str(address or "").strip().lower()
    password = str(password or "").strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._+-]{0,63}@163\.com", address) or ".." in address or ".@" in address:
        raise ValueError("请输入完整的 163 邮箱地址")
    if not re.fullmatch(r"[!-~]+", password):
        raise ValueError("请输入有效的 163 邮箱客户端授权码")
    return address, password


@contextmanager
def _inbox(address, password, timeout=_SOCKET_TIMEOUT):
    address, password = validate_mail_credentials(address, password)
    client = None
    try:
        with _mail_errors():
            client = imaplib.IMAP4_SSL(
                "imap.163.com", 993, ssl_context=ssl.create_default_context(), timeout=min(timeout, _SOCKET_TIMEOUT)
            )
            client.debug = 0
            client.login(address, password)
            # 163 requires the RFC 2971 client ID before opening the mailbox.
            imaplib.Commands.setdefault("ID", ("AUTH", "SELECTED"))
            client_id = f'("name" "HQYL" "version" "1.0" "vendor" "HQYL" "contact" "{address}")'
            if client._simple_command("ID", client_id)[0] != "OK":
                raise imaplib.IMAP4.error()
            if client.select("INBOX", readonly=True)[0] != "OK":
                raise imaplib.IMAP4.error()
            validity = int(client.response("UIDVALIDITY")[1][0])
            if validity < 1:
                raise ValueError
        yield client, str(validity), address
    finally:
        if client is not None:
            with suppress(Exception):
                client.logout()


def _uids(client, *criteria):
    status, data = client.uid("SEARCH", None, *criteria)
    if status != "OK" or not data or data[0] is None:
        raise imaplib.IMAP4.error()
    return [int(value) for value in data[0].split()]


def mail_baseline(address: str, password: str) -> tuple[str, int]:
    """Call immediately before requesting the code, even on a resend."""
    with _inbox(address, password) as (client, validity, _), _mail_errors():
        next_uid = client.response("UIDNEXT")[1][0]
        # The '*' sequence set selects only the last message if UIDNEXT was omitted.
        last_uid = int(next_uid) - 1 if next_uid else max(_uids(client, "*"), default=0)
        if last_uid < 0:
            raise ValueError
        return validity, last_uid


def test_mail_connection(address: str, password: str) -> None:
    mail_baseline(address, password)


class _VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.text = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.hidden = True

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.hidden = False

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)


def _fetch(client, uid, query):
    status, parts = client.uid("FETCH", str(uid), query)
    if status != "OK":
        raise imaplib.IMAP4.error()
    # A message may have been removed between SEARCH and FETCH.
    return next((part[1] for part in parts if isinstance(part, tuple)), b"")


def _message_codes(client, uid, address, username=""):
    parser = BytesParser(policy=policy.default)
    headers = parser.parsebytes(_fetch(client, uid, _HEADERS), headersonly=True)
    recipients = headers.get_all("To", []) or headers.get_all("Delivered-To", [])
    subject = str(headers.get("Subject", ""))
    if address not in {addr.lower() for _, addr in getaddresses(recipients)}:
        return set()
    if username:
        # A shared inbox can receive simultaneous challenges for different KEC accounts.
        senders = getaddresses(headers.get_all("From", []))
        if len(senders) != 1 or not re.fullmatch(r"[^@\s]+@kln\.com", senders[0][1].casefold()):
            return set()
        login = re.fullmatch(r"(\S+\.kec)\s*-\s*登录验证\s*/\s*verification", subject.strip().casefold())
        if not login or login[1] != username.strip().casefold():
            return set()
    elif not _KEC.search(f"{headers.get('From', '')} {subject}"):
        return set()
    message = parser.parsebytes(_fetch(client, uid, _BODY))
    texts = [subject]
    for part in message.walk():
        if part.is_attachment() or part.get_content_type() not in ("text/html", "text/plain"):
            continue
        text = part.get_content()
        if part.get_content_type() == "text/html":
            html = _VisibleText()
            html.feed(text)
            text = " ".join(html.text)
        texts.append(text)
    return {a or b for text in texts for a, b in _CODE.findall(text)}


def wait_mail_code(address: str, password: str, baseline, *, username: str = "", check_cancel=lambda: None,
                   timeout=90) -> str:
    """Poll in one read-only session and leave caller cancellation exceptions untouched."""
    deadline = time.monotonic() + timeout

    def remaining():
        check_cancel()
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("未在规定时间内收到新的 KEC 验证码，请重新获取")
        return seconds

    validity, last_uid = baseline
    with _inbox(address, password, remaining()) as (client, current, recipient):
        if validity != current:
            raise ValueError("163 收件箱标识已变化，请重新获取 KEC 验证码")
        while True:
            remaining()
            with _mail_errors():
                # A reversed n:* range can return the old last message, so check each UID.
                uids = sorted(uid for uid in _uids(client, "UID", f"{last_uid + 1}:*") if uid > last_uid)
            codes = set()
            for uid in uids:
                remaining()
                with _mail_errors():
                    codes.update(_message_codes(client, uid, recipient, username))
                last_uid = uid
            remaining()
            if len(codes) > 1:
                raise ValueError("检测到多个不同的 KEC 验证码，请重新获取")
            if codes:
                return codes.pop()
            wake_at = min(time.monotonic() + 2, deadline)
            while (delay := wake_at - time.monotonic()) > 0:
                time.sleep(min(0.25, delay))
                remaining()
