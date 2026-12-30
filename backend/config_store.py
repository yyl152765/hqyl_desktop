from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
from dataclasses import asdict, dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path, PureWindowsPath
from typing import Any

from backend.core.account_secrets import protect_password, unprotect_password
from backend.update_sources import DEFAULT_UPDATE_MANIFEST_URL, normalize_manifest_url
from backend.runtime_paths import superbrowser_root


APP_NAME = "HQYLAutomation"
DEFAULT_OUTPUT_DIR = "D:\\报表"
_GROUP_SALES_RUN_DIR = re.compile(r"菲律宾各组商品销量报表_\d{8}_\d{8}_\d{6}(?:_\d+)?")
_INCOME_EXPENSE_RUN_DIR = re.compile(r"马帮收支报表_\d{8}_\d{8}_\d{8}_\d{6}_\d{6}")
DEFAULT_ROWS_PER_PAGE = 500
_SETTINGS_LOCK = threading.RLock()
PROTECTED_ACCOUNT_VENDORS = frozenset({"kec", "mail"})


@dataclass(frozen=True)
class BoundAccount:
    id: str
    vendor: str
    name: str
    username: str
    password: str = field(repr=False)
    extra: dict[str, Any] = field(default_factory=dict)
    password_dpapi: str = field(default="", repr=False)

    def login_password(self) -> str:
        # Decrypt only the account being used, never while reading general settings.
        if self.password_dpapi and self.vendor in PROTECTED_ACCOUNT_VENDORS:
            return unprotect_password(self.password_dpapi)
        return self.password


@dataclass(frozen=True)
class DingTalkUserBinding:
    name: str
    user_id: str


@dataclass
class DingTalkSettings:
    app_key: str = ""
    app_secret: str = ""
    users: list[DingTalkUserBinding] = field(default_factory=list)


@dataclass
class AppSettings:
    output_dir: str = DEFAULT_OUTPUT_DIR
    rows_per_page: int = DEFAULT_ROWS_PER_PAGE
    update_manifest_url: str = DEFAULT_UPDATE_MANIFEST_URL
    captcha_username: str = ""
    captcha_password: str = ""
    dingtalk: DingTalkSettings = field(default_factory=DingTalkSettings)
    sales_group_ids: list[str] = field(default_factory=list)
    income_expense_category_ids: list[str] = field(default_factory=list)
    income_expense_warehouse_keys: list[str] = field(default_factory=list)
    accounts: list[BoundAccount] = field(default_factory=list)
    active_account_ids: dict[str, str] = field(default_factory=dict)
    vietnam_last_manifest_path: str = ""
    lazada_ads_client_path: str = ""
    lazada_ads_workbook_id: str = ""
    lazada_bill_client_path: str = ""
    lazada_bill_screenshot_dir: str = ""
    lazada_bill_workbook_id: str = ""
    lazada_bill_dws_node: str = ""
    tool_output_dirs: dict[str, str] = field(default_factory=dict)


def _base_app_data_dir() -> Path:
    return Path(os.getenv("APPDATA") or Path.home() / "AppData" / "Roaming") / APP_NAME


def _base_local_data_dir() -> Path:
    return Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / APP_NAME


def desktop_path() -> Path:
    desktop = Path.home() / "Desktop"
    return desktop if desktop.exists() else Path.cwd()


def normalize_output_directory(value: Any) -> str:
    """Recover a saved report root without retaining generated run directories."""
    text = str(value or "").strip().strip('"').strip()
    if not text:
        return DEFAULT_OUTPUT_DIR
    if text.startswith("\\\\?\\UNC\\"):
        text = "\\\\" + text[8:]
    elif text.startswith("\\\\?\\"):
        text = text[4:]
    path = PureWindowsPath(text) if "\\" in text or re.match(r"^[A-Za-z]:", text) else Path(text)
    root = path
    while _GROUP_SALES_RUN_DIR.fullmatch(root.name) or _INCOME_EXPENSE_RUN_DIR.fullmatch(root.name):
        root = root.parent
    if root != path:
        return str(root) if str(root) != "." else DEFAULT_OUTPUT_DIR
    return text


def ensure_output_directory(value: Any) -> Path:
    """Create a requested output root and verify it before saving the preference."""
    path = Path(normalize_output_directory(value)).expanduser()
    if not path.is_absolute():
        raise ValueError("请输入完整的输出目录路径，例如 D:\\报表\\")
    try:
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=path, prefix=".hqyl-write-check-"):
            pass
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法创建或写入输出目录：{path}。请检查盘符和写入权限，或更换目录。原因：{exc}") from exc
    return path


def default_date_range() -> dict[str, str]:
    end = date.today()
    start = end - timedelta(days=30)
    return {
        "start_date": start.strftime("%Y-%m-%d"),
        "end_date": end.strftime("%Y-%m-%d"),
    }


class ConfigStore:
    """Small JSON config store for desktop settings."""

    def __init__(self, config_path: Path | None = None) -> None:
        self._explicit_config_path = config_path is not None
        self.config_dir = config_path.parent if config_path is not None else _base_app_data_dir()
        self.local_data_dir = _base_local_data_dir()
        self.logs_dir = self.local_data_dir / "logs"
        self.config_path = config_path or self.config_dir / "settings.json"

    def ensure_dirs(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)

    def load(self) -> AppSettings:
        with _SETTINGS_LOCK:
            return self._load_unlocked()

    def _load_unlocked(self) -> AppSettings:
        self.ensure_dirs()
        if not self.config_path.exists():
            legacy_dingtalk = _load_legacy_dingtalk_credentials(
                include_source_fallback=not self._explicit_config_path,
            )
            settings = AppSettings(
                output_dir=DEFAULT_OUTPUT_DIR,
                dingtalk=_coerce_dingtalk_settings(legacy_dingtalk, seed_users=True),
            )
            self.save(settings)
            return settings
        try:
            payload = json.loads(self.config_path.read_text(encoding="utf-8-sig")) or {}
        except Exception:
            payload = {}
        accounts = _coerce_accounts(payload.get("accounts"))
        raw_dingtalk = payload.get("dingtalk")
        dingtalk_seed_users = not isinstance(raw_dingtalk, dict) or not raw_dingtalk.get("users")
        dingtalk = _coerce_dingtalk_settings(raw_dingtalk, seed_users=dingtalk_seed_users)
        migrated_dingtalk = False
        if not dingtalk.app_key or not dingtalk.app_secret:
            legacy_dingtalk = _load_legacy_dingtalk_credentials(
                include_source_fallback=not self._explicit_config_path,
            )
            legacy_app_key = str(legacy_dingtalk.get("app_key") or "").strip()
            legacy_app_secret = str(legacy_dingtalk.get("app_secret") or "")
            if legacy_app_key and legacy_app_secret:
                dingtalk = DingTalkSettings(
                    app_key=dingtalk.app_key or legacy_app_key,
                    app_secret=dingtalk.app_secret or legacy_app_secret,
                    users=dingtalk.users,
                )
                migrated_dingtalk = True
        legacy_username = str(payload.get("username") or "").strip()
        legacy_password = str(payload.get("password") or "")
        if legacy_username and legacy_password and not any(account.vendor == "mabang" for account in accounts):
            accounts.append(
                BoundAccount(
                    id="legacy-mabang",
                    vendor="mabang",
                    name=legacy_username,
                    username=legacy_username,
                    password=legacy_password,
                )
            )
        settings = AppSettings(
            output_dir=normalize_output_directory(payload.get("output_dir")),
            tool_output_dirs=_coerce_tool_output_dirs(payload.get("tool_output_dirs")),
            rows_per_page=_coerce_rows_per_page(payload.get("rows_per_page")),
            update_manifest_url=_coerce_update_manifest_url(payload.get("update_manifest_url")),
            captcha_username=str(payload.get("captcha_username") or "").strip(),
            captcha_password=str(payload.get("captcha_password") or ""),
            dingtalk=dingtalk,
            sales_group_ids=_coerce_string_list(payload.get("sales_group_ids")),
            income_expense_category_ids=_coerce_string_list(
                payload.get("income_expense_category_ids")
            ),
            income_expense_warehouse_keys=_coerce_string_list(
                payload.get("income_expense_warehouse_keys")
            ),
            accounts=accounts,
            active_account_ids=_coerce_active_account_ids(payload.get("active_account_ids"), accounts),
            vietnam_last_manifest_path=str(payload.get("vietnam_last_manifest_path") or "").strip(),
            lazada_ads_client_path=str(payload.get("lazada_ads_client_path") or "").strip(),
            lazada_ads_workbook_id=str(payload.get("lazada_ads_workbook_id") or "").strip(),
            lazada_bill_client_path=str(payload.get("lazada_bill_client_path") or "").strip(),
            lazada_bill_screenshot_dir=str(payload.get("lazada_bill_screenshot_dir") or "").strip(),
            lazada_bill_workbook_id=str(payload.get("lazada_bill_workbook_id") or "").strip(),
            lazada_bill_dws_node=str(payload.get("lazada_bill_dws_node") or "").strip(),
        )
        if migrated_dingtalk or (payload.get("output_dir") and settings.output_dir != payload["output_dir"]):
            self._write_settings(settings)
        return settings

    def save(self, settings: AppSettings | dict[str, Any]) -> AppSettings:
        with _SETTINGS_LOCK:
            return self._save_unlocked(settings)

    def _save_unlocked(self, settings: AppSettings | dict[str, Any]) -> AppSettings:
        self.ensure_dirs()
        if isinstance(settings, dict):
            current = self.load()
            accounts = _coerce_accounts(settings.get("accounts", current.accounts))
            dingtalk = _merge_dingtalk_settings(settings.get("dingtalk"), current.dingtalk)
            tool_output_dirs = dict(current.tool_output_dirs)
            tool_output_dirs.update(_coerce_tool_output_dirs(settings.get("tool_output_dirs")))
            settings = AppSettings(
                output_dir=normalize_output_directory(settings.get("output_dir", current.output_dir)),
                tool_output_dirs=tool_output_dirs,
                rows_per_page=_coerce_rows_per_page(settings.get("rows_per_page", current.rows_per_page)),
                update_manifest_url=_coerce_update_manifest_url(
                    settings.get("update_manifest_url", current.update_manifest_url)
                ),
                captcha_username=str(settings.get("captcha_username", current.captcha_username) or "").strip(),
                captcha_password=str(settings.get("captcha_password", current.captcha_password) or ""),
                dingtalk=dingtalk,
                sales_group_ids=_coerce_string_list(settings.get("sales_group_ids", current.sales_group_ids)),
                income_expense_category_ids=_coerce_string_list(
                    settings.get(
                        "income_expense_category_ids",
                        current.income_expense_category_ids,
                    )
                ),
                income_expense_warehouse_keys=_coerce_string_list(
                    settings.get(
                        "income_expense_warehouse_keys",
                        current.income_expense_warehouse_keys,
                    )
                ),
                accounts=accounts,
                active_account_ids=_coerce_active_account_ids(
                    settings.get("active_account_ids", current.active_account_ids),
                    accounts,
                ),
                vietnam_last_manifest_path=str(settings.get("vietnam_last_manifest_path", current.vietnam_last_manifest_path) or "").strip(),
                lazada_ads_client_path=str(settings.get("lazada_ads_client_path", current.lazada_ads_client_path) or "").strip(),
                lazada_ads_workbook_id=str(settings.get("lazada_ads_workbook_id", current.lazada_ads_workbook_id) or "").strip(),
                lazada_bill_client_path=str(settings.get("lazada_bill_client_path", current.lazada_bill_client_path) or "").strip(),
                lazada_bill_screenshot_dir=str(settings.get("lazada_bill_screenshot_dir", current.lazada_bill_screenshot_dir) or "").strip(),
                lazada_bill_workbook_id=str(
                    settings.get("lazada_bill_workbook_id", current.lazada_bill_workbook_id) or ""
                ).strip(),
                lazada_bill_dws_node=str(
                    settings.get("lazada_bill_dws_node", current.lazada_bill_dws_node) or ""
                ).strip(),
            )
        settings.output_dir = normalize_output_directory(settings.output_dir)
        settings.tool_output_dirs = _coerce_tool_output_dirs(settings.tool_output_dirs)
        settings.dingtalk = _coerce_dingtalk_settings(settings.dingtalk)
        settings.accounts = _coerce_accounts(settings.accounts)
        settings.active_account_ids = _coerce_active_account_ids(settings.active_account_ids, settings.accounts)
        settings.lazada_ads_client_path = str(settings.lazada_ads_client_path or "").strip()
        settings.lazada_ads_workbook_id = str(settings.lazada_ads_workbook_id or "").strip()
        settings.lazada_bill_client_path = str(settings.lazada_bill_client_path or "").strip()
        settings.lazada_bill_screenshot_dir = str(settings.lazada_bill_screenshot_dir or "").strip()
        settings.lazada_bill_workbook_id = str(settings.lazada_bill_workbook_id or "").strip()
        settings.lazada_bill_dws_node = str(settings.lazada_bill_dws_node or "").strip()
        self._write_settings(settings)
        return settings

    def _write_settings(self, settings: AppSettings) -> None:
        payload = asdict(settings)
        for account in payload["accounts"]:
            if account["vendor"] in PROTECTED_ACCOUNT_VENDORS:
                account.pop("password")
            else:
                account.pop("password_dpapi")
        self.config_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def _coerce_tool_output_dirs(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        key.strip(): str(path or "").strip()
        for key, path in value.items()
        if isinstance(key, str) and key.strip() and (isinstance(path, str) or path is None)
    }


def _legacy_dingtalk_config_candidates(*, include_source_fallback: bool) -> list[Path]:
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        install_root = Path(sys.executable).resolve().parent
        candidates.extend(
            [
                install_root / "_internal" / "config" / "config.yaml",
                install_root / "config" / "config.yaml",
                install_root
                / "_internal"
                / "main"
                / "shopee"
                / "config"
                / "Shopee马来广告充值.yaml",
            ]
        )
    elif include_source_fallback:
        runtime_root = superbrowser_root()
        candidates.extend(
            [
                runtime_root / "config" / "config.yaml",
                runtime_root
                / "main"
                / "shopee"
                / "config"
                / "Shopee马来广告充值.yaml",
            ]
        )

    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        normalized = str(path.resolve())
        if normalized in seen:
            continue
        seen.add(normalized)
        unique.append(path)
    return unique


def _load_legacy_dingtalk_credentials(*, include_source_fallback: bool) -> dict[str, str]:
    try:
        import yaml
    except ImportError:
        return {}

    for path in _legacy_dingtalk_config_candidates(
        include_source_fallback=include_source_fallback
    ):
        if not path.is_file():
            continue
        try:
            payload = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        dingtalk = payload.get("dingtalk") or {}
        if not isinstance(dingtalk, dict):
            continue
        app = dingtalk.get("app") or {}
        app_rpa = app.get("rpa") if isinstance(app, dict) else {}
        doc_config = dingtalk.get("doc_config") or {}
        for source in (app_rpa, doc_config):
            if not isinstance(source, dict):
                continue
            app_key = str(source.get("app_key") or "").strip()
            app_secret = str(source.get("app_secret") or "")
            if app_key and app_secret:
                return {"app_key": app_key, "app_secret": app_secret}
    return {}


def _coerce_rows_per_page(value: Any) -> int:
    try:
        rows = int(value)
    except (TypeError, ValueError):
        rows = DEFAULT_ROWS_PER_PAGE
    return max(50, min(rows, 1000))


def _coerce_string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple, set)):
        values = list(value)
    else:
        values = []
    result: list[str] = []
    seen: set[str] = set()
    for item in values:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def _coerce_update_manifest_url(value: Any) -> str:
    return normalize_manifest_url(str(value or ""))


def _coerce_accounts(value: Any) -> list[BoundAccount]:
    values = value if isinstance(value, (list, tuple)) else []
    result: list[BoundAccount] = []
    seen: set[str] = set()
    for item in values:
        if isinstance(item, BoundAccount):
            account = item
        elif isinstance(item, dict):
            extra_raw = item.get("extra")
            account = BoundAccount(
                id=str(item.get("id") or "").strip(),
                vendor=str(item.get("vendor") or "").strip().lower(),
                name=str(item.get("name") or item.get("username") or "").strip(),
                username=str(item.get("username") or "").strip(),
                password=str(item.get("password") or ""),
                extra=extra_raw if isinstance(extra_raw, dict) else {},
                password_dpapi=str(item.get("password_dpapi") or ""),
            )
        else:
            continue
        if not account.id or not account.vendor or not account.username or account.id in seen:
            continue
        if account.vendor in PROTECTED_ACCOUNT_VENDORS:
            protected = protect_password(account.password) if account.password else account.password_dpapi
            if not protected:
                continue
            extra = {}
            if account.vendor == "kec":
                extra = {"mail_account_id": str(account.extra.get("mail_account_id") or "").strip()}
            account = replace(account, password="", password_dpapi=protected, extra=extra)
        elif not account.password:
            continue
        seen.add(account.id)
        result.append(account)
    return result


def _coerce_dingtalk_settings(value: Any, *, seed_users: bool = False) -> DingTalkSettings:
    if isinstance(value, DingTalkSettings):
        users = _coerce_dingtalk_users(value.users)
        if seed_users and not users:
            users = _load_default_dingtalk_user_bindings()
        return DingTalkSettings(
            app_key=str(value.app_key or "").strip(),
            app_secret=str(value.app_secret or ""),
            users=users,
        )
    raw = value if isinstance(value, dict) else {}
    users = _coerce_dingtalk_users(raw.get("users"))
    if not users and (seed_users or "users" not in raw):
        users = _load_default_dingtalk_user_bindings()
    return DingTalkSettings(
        app_key=str(raw.get("app_key") or raw.get("appKey") or "").strip(),
        app_secret=str(raw.get("app_secret") or raw.get("appSecret") or ""),
        users=users,
    )


def _merge_dingtalk_settings(value: Any, current: DingTalkSettings) -> DingTalkSettings:
    if value is None:
        return _coerce_dingtalk_settings(current)
    raw = value if isinstance(value, dict) else {}
    app_key_update = str(raw.get("app_key") or raw.get("appKey") or "").strip()
    app_secret_update = str(raw.get("app_secret") or raw.get("appSecret") or "")
    users = current.users
    if "users" in raw:
        users = _coerce_dingtalk_users(raw.get("users"))
    return DingTalkSettings(
        app_key=app_key_update or current.app_key,
        app_secret=app_secret_update or current.app_secret,
        users=users,
    )


def _coerce_dingtalk_users(value: Any) -> list[DingTalkUserBinding]:
    if isinstance(value, dict):
        values = [{"name": name, "user_id": user_id} for name, user_id in value.items()]
    elif isinstance(value, (list, tuple)):
        values = list(value)
    else:
        values = []
    result: list[DingTalkUserBinding] = []
    seen: set[str] = set()
    for item in values:
        if isinstance(item, DingTalkUserBinding):
            binding = item
        elif isinstance(item, dict):
            binding = DingTalkUserBinding(
                name=str(item.get("name") or item.get("user_name") or item.get("username") or "").strip(),
                user_id=str(item.get("user_id") or item.get("userid") or item.get("userId") or "").strip(),
            )
        else:
            continue
        if not binding.name or not binding.user_id or binding.name in seen:
            continue
        seen.add(binding.name)
        result.append(binding)
    return result


def _load_default_dingtalk_user_bindings() -> list[DingTalkUserBinding]:
    for path in _default_user_map_candidates():
        if not path.exists():
            continue
        try:
            import yaml

            data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
        except Exception:
            continue
        users = data.get("users", data) if isinstance(data, dict) else {}
        bindings = _coerce_dingtalk_users(users)
        if bindings:
            return bindings
    return []


def _default_user_map_candidates() -> list[Path]:
    candidates = [Path(__file__).resolve().parent / "resources" / "user_map.yaml"]
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        candidates.append(Path(meipass) / "backend" / "resources" / "user_map.yaml")
        candidates.append(Path(meipass) / "config" / "user_map.yaml")
    candidates.append(Path.cwd() / "backend" / "resources" / "user_map.yaml")
    return candidates


def _coerce_active_account_ids(value: Any, accounts: list[BoundAccount]) -> dict[str, str]:
    requested = value if isinstance(value, dict) else {}
    by_vendor: dict[str, list[str]] = {}
    for account in accounts:
        by_vendor.setdefault(account.vendor, []).append(account.id)
    result: dict[str, str] = {}
    for vendor, account_ids in by_vendor.items():
        selected = str(requested.get(vendor) or "").strip()
        result[vendor] = selected if selected in account_ids else account_ids[0]
    return result
