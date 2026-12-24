"""Shopee 广告充值服务 — 路由层，动态调用 superbrowser_process 站点模块。"""

from __future__ import annotations

from backend.build_profile import require_dependency

import importlib
import re
import threading
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from types import ModuleType
from typing import Any, Callable

from backend.config_store import ConfigStore
from backend.ads_database import prepare_runtime_database, private_site_settings, verify_card_channel
from backend.runtime_paths import ensure_superbrowser_import_path

ProgressCallback = Callable[[str], None]

# ---------------------------------------------------------------------------
# 站点定义
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ShopeeAdsSite:
    code: str
    name: str
    label: str
    module_name: str


SITE_OPTIONS: tuple[ShopeeAdsSite, ...] = (
    ShopeeAdsSite(code="id", name="印尼", label="印尼", module_name="main.shopee.id_shopee_ads_recharge_operator_service"),
    ShopeeAdsSite(code="th", name="泰国", label="泰国", module_name="main.shopee.th_shopee_ads_recharge_operator_service"),
    ShopeeAdsSite(code="ph", name="菲律宾", label="菲律宾", module_name="main.shopee.ph_shopee_ads_recharge_operator_service"),
    ShopeeAdsSite(code="vn", name="越南", label="越南", module_name="main.shopee.vn_shopee_ads_recharge_operator_service"),
    ShopeeAdsSite(code="my", name="马来", label="马来", module_name="main.shopee.my_shopee_ads_recharge_operator_service"),
)

SITE_BY_CODE: dict[str, ShopeeAdsSite] = {s.code: s for s in SITE_OPTIONS}
BUDGET_DAY_SITES = ("id", "vn")

_STORE_COUNTRY_MARKERS = {
    "id": r"印尼|印度尼西亚|indonesia|(?<![a-z])id(?![a-z])",
    "th": r"泰国|thailand|(?<![a-z])th(?![a-z])",
    "ph": r"菲律宾|philippines|(?<![a-z])ph(?![a-z])",
    "vn": r"越南|viet\s?nam|(?<![a-z])vn(?![a-z])",
    "my": r"马来|malaysia|(?<![a-z])my(?![a-z])",
    "other": r"新加坡|台湾|巴西|墨西哥|哥伦比亚|智利|singapore|taiwan|brazil|mexico|colombia|chile|(?<![a-z])(?:sg|tw|br|mx|co|cl)(?![a-z])",
}


def _is_site_store(store: dict[str, str], site_code: str) -> bool:
    platform = store["platform_name"]
    if not re.search(r"shopee|虾皮", platform, re.IGNORECASE):
        return False
    country_text = f"{platform} {store['store_name']}"
    countries = {code for code, pattern in _STORE_COUNTRY_MARKERS.items()
                 if re.search(pattern, country_text, re.IGNORECASE)}
    return countries == {site_code}


def selectable_ads_stores(site_code: str, stores: list[dict[str, str]]) -> list[dict[str, str]]:
    _get_site(site_code)
    site_stores = [store for store in stores if _is_site_store(store, site_code)]
    name_counts: dict[str, int] = {}
    for store in site_stores:
        name = store["store_name"]
        name_counts[name] = name_counts.get(name, 0) + 1
    return sorted(
        (store for store in site_stores if name_counts[store["store_name"]] == 1),
        key=lambda store: store["store_name"].casefold(),
    )


# 统一的常量（所有站点相同）
MIN_CONCURRENT_STORES = 1
MAX_CONCURRENT_STORES = 4
DEFAULT_MAX_CONCURRENT_STORES = 2
MIN_PAYMENT_WAIT_SECONDS = 30
MAX_PAYMENT_WAIT_SECONDS = 300
DEFAULT_PAYMENT_WAIT_SECONDS = 150
DEFAULT_PAYMENT_CARD_TYPE = "payoneer"
PAYMENT_CARD_TYPES = {"payoneer", "world"}

# 桌面项目内置运行组件；安装包使用冻结模块。
_SUPERBROWSER_ROOT: str | None = None


def _ensure_superbrowser_path() -> None:
    """加载本项目随附的运行组件，不查找相邻项目或外部路径。"""
    require_dependency("superbrowser_process")
    global _SUPERBROWSER_ROOT
    if _SUPERBROWSER_ROOT is not None:
        return

    _SUPERBROWSER_ROOT = ensure_superbrowser_import_path()


def _get_site(code: str) -> ShopeeAdsSite:
    site = SITE_BY_CODE.get(code)
    if site is None:
        raise ValueError(f"不支持的 Shopee 站点：{code}")
    return site


def get_site_module(code: str) -> ModuleType:
    _ensure_superbrowser_path()
    site = _get_site(code)
    return importlib.import_module(site.module_name)


# ---------------------------------------------------------------------------
# 查询数据结构
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ShopeeAdsRechargeQuery:
    site_code: str
    company: str
    username: str
    password: str
    store_names: tuple[str, ...]
    recharge_mode: str = "sheet"
    custom_recharge_items: tuple[dict[str, str], ...] = ()
    payment_wait_seconds: int = DEFAULT_PAYMENT_WAIT_SECONDS
    payment_card_type: str = DEFAULT_PAYMENT_CARD_TYPE
    sms_verification_required: bool = False
    max_concurrent_stores: int = DEFAULT_MAX_CONCURRENT_STORES
    browser_window_mode: str = "normal"
    sync_database: bool = True
    client_path: str = ""
    webdriver_path: str = ""
    selected_stores: tuple[dict[str, str], ...] = ()
    budget_days: int | None = None


@dataclass(frozen=True)
class ShopeeAdsRechargeResult:
    success: bool
    message: str
    summary: str = ""
    record_file: str = ""
    log_file: str = ""
    matched_store_count: int = 0
    processed_store_count: int = 0


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------

def _emit(progress: ProgressCallback | None, message: str) -> None:
    if progress is not None:
        progress(message)


def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        v = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default
    if v < lo:
        return default
    if v > hi:
        return hi
    return v


def normalize_payment_card_type(value: Any) -> str:
    card_type = str(value or DEFAULT_PAYMENT_CARD_TYPE).strip().lower()
    return card_type if card_type in PAYMENT_CARD_TYPES else DEFAULT_PAYMENT_CARD_TYPE


def desktop_dingtalk_doc_credentials(app_settings: Any | None = None) -> dict[str, str]:
    settings = app_settings if app_settings is not None else ConfigStore().load()
    dingtalk = getattr(settings, "dingtalk", None)
    return {
        "app_key": str(getattr(dingtalk, "app_key", "") or "").strip(),
        "app_secret": str(getattr(dingtalk, "app_secret", "") or ""),
    }


def validate_sheet_dingtalk_credentials(
    recharge_mode: Any,
    credentials: dict[str, str],
) -> None:
    if str(recharge_mode or "sheet").strip().lower() != "sheet":
        return
    missing = []
    if not str(credentials.get("app_key") or "").strip():
        missing.append("钉钉 AppKey")
    if not str(credentials.get("app_secret") or ""):
        missing.append("钉钉 AppSecret")
    if missing:
        raise RuntimeError(
            "按钉钉表金额充值前，请先在桌面端“设置 > 钉钉应用配置”补齐："
            + "、".join(missing)
        )


def parse_store_names(value: Any) -> list[str]:
    """解析店铺名称输入（文本或列表）→ 去重去空。"""
    if isinstance(value, (list, tuple)):
        return [str(s).strip() for s in value if str(s).strip()]
    text = str(value or "")
    for ch in ("，", ","):
        text = text.replace(ch, "\n")
    return [line.strip() for line in text.splitlines() if line.strip()]


def parse_custom_recharge_items(value: Any) -> list[dict[str, str]]:
    """解析自定义充值条目（文本或列表）。"""
    if isinstance(value, (list, tuple)):
        items: list[dict[str, str]] = []
        for item in value:
            if isinstance(item, dict):
                sn = str(item.get("store_name") or "").strip()
                am = str(item.get("amount") or "").strip()
                if sn and am:
                    items.append({"store_name": sn, "amount": am})
        return items
    text = str(value or "").strip()
    if not text:
        return []
    items = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        for sep in ("\t", "，", ","):
            if sep in line:
                parts = line.split(sep, 1)
                break
        else:
            parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        sn = parts[0].strip()
        am = parts[1].strip()
        if sn and am:
            try:
                float(am)
            except ValueError:
                continue
            items.append({"store_name": sn, "amount": am})
    return items


# ---------------------------------------------------------------------------
# 验证
# ---------------------------------------------------------------------------

def _parse_store_selection(
    value: Any, site_code: str, recharge_mode: str
) -> tuple[tuple[dict[str, str], ...], list[dict[str, str]]]:
    if not isinstance(value, list) or not value:
        raise ValueError("请至少勾选一家充值店铺")
    selected = []
    custom_items = []
    seen_ids = set()
    seen_names = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("所选店铺无效，请重新加载列表")
        store = {key: str(item.get(key) or "").strip() for key in ("store_id", "store_name", "platform_name")}
        store_id = store["store_id"]
        name = store["store_name"]
        if not store_id.isdecimal() or not name or not _is_site_store(store, site_code):
            raise ValueError("所选店铺缺少稳定 ID 或与充值站点不符，请重新加载列表")
        if store_id in seen_ids or name in seen_names:
            raise ValueError("所选店铺存在重复 ID 或名称，请重新加载列表")
        seen_ids.add(store_id)
        seen_names.add(name)
        selected.append(store)
        if recharge_mode == "custom":
            amount = str(item.get("amount") or "").strip()
            try:
                number = Decimal(amount)
                valid = number.is_finite() and number > 0 and bool(re.fullmatch(r"\d+(?:\.\d+)?", amount))
            except InvalidOperation:
                valid = False
            if not valid:
                raise ValueError(f"请为「{name}」填写有效的正数充值金额")
            custom_items.append({"store_name": name, "amount": amount})
    return tuple(selected), custom_items


def _sheet_budget_days(options: dict[str, Any]) -> int:
    _ensure_superbrowser_path()
    from implement.shopee.ads_budget_guard import DEFAULT_BUDGET_DAYS, parse_budget_days

    return parse_budget_days(options.get("budget_days", DEFAULT_BUDGET_DAYS))


def validate_shopee_ads_payload(payload: dict[str, Any]) -> ShopeeAdsRechargeQuery:
    """校验前端传来的充值参数，返回不可变 Query 对象。"""
    site_code = str(payload.get("site_code") or "").strip()
    if not site_code or site_code not in SITE_BY_CODE:
        raise ValueError("请选择充值站点")

    company = str(payload.get("company") or "").strip()
    username = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")
    if not username:
        raise ValueError("请输入紫鸟账号")
    if not password:
        raise ValueError("请输入紫鸟密码")

    recharge_mode = str(payload.get("recharge_mode") or "sheet").strip()
    if recharge_mode not in ("sheet", "custom"):
        recharge_mode = "sheet"

    budget_days = None
    if site_code in BUDGET_DAY_SITES and recharge_mode == "sheet":
        budget_days = _sheet_budget_days(payload)

    raw_stores = payload.get("store_names")
    raw_custom = payload.get("custom_recharge_items")
    selected_stores = ()
    if "selected_stores" in payload:
        selected_stores, custom_items = _parse_store_selection(payload["selected_stores"], site_code, recharge_mode)
        store_names = tuple(store["store_name"] for store in selected_stores)
    elif recharge_mode == "custom":
        custom_items = parse_custom_recharge_items(raw_custom or raw_stores)
        if not custom_items:
            raise ValueError("自定义模式下请输入店铺名称和金额，每行一个")
        store_names = tuple(item["store_name"] for item in custom_items)
    else:
        store_list = parse_store_names(raw_stores)
        if not store_list:
            raise ValueError("请输入店铺名称，每行一个")
        store_names = tuple(store_list)
        custom_items = parse_custom_recharge_items(raw_custom) if raw_custom else []

    client_path = str(payload.get("client_path") or "").strip()
    webdriver_path = str(payload.get("webdriver_path") or "").strip()

    payment_wait = _clamp_int(
        payload.get("payment_wait_seconds"),
        DEFAULT_PAYMENT_WAIT_SECONDS,
        MIN_PAYMENT_WAIT_SECONDS,
        MAX_PAYMENT_WAIT_SECONDS,
    )
    max_concurrent = _clamp_int(
        payload.get("max_concurrent_stores"),
        DEFAULT_MAX_CONCURRENT_STORES,
        MIN_CONCURRENT_STORES,
        MAX_CONCURRENT_STORES,
    )

    browser_window_mode = str(payload.get("browser_window_mode") or "normal").strip()
    if browser_window_mode not in ("normal", "background"):
        browser_window_mode = "normal"

    sync_database = bool(payload.get("sync_database", True))
    payment_card_type = normalize_payment_card_type(payload.get("payment_card_type"))
    sms_verification_required = bool(payload.get("sms_verification_required", False))

    return ShopeeAdsRechargeQuery(
        site_code=site_code,
        company=company,
        username=username,
        password=password,
        store_names=store_names,
        recharge_mode=recharge_mode,
        custom_recharge_items=tuple(custom_items),
        payment_wait_seconds=payment_wait,
        payment_card_type=payment_card_type,
        sms_verification_required=sms_verification_required,
        max_concurrent_stores=max_concurrent,
        browser_window_mode=browser_window_mode,
        sync_database=sync_database,
        client_path=client_path,
        webdriver_path=webdriver_path,
        selected_stores=selected_stores,
        budget_days=budget_days,
    )


# ---------------------------------------------------------------------------
# 执行
# ---------------------------------------------------------------------------

def _stopped_result(message: str = "已手动停止运行") -> dict[str, Any]:
    return {
        "success": False,
        "stopped": True,
        "message": message,
        "summary": "",
        "record_file": "",
        "log_file": "",
        "output_dir": "",
        "matched_store_count": 0,
        "processed_store_count": 0,
    }


def run_shopee_ads_recharge(
    job: ShopeeAdsRechargeQuery,
    progress: ProgressCallback | None = None,
    stop_event: threading.Event | None = None,
) -> dict[str, Any]:
    """执行 Shopee 广告充值任务。返回结果 dict。"""
    if stop_event is not None and stop_event.is_set():
        _emit(progress, "已收到停止运行请求，任务已停止（尚未开始充值）")
        return _stopped_result()

    _emit(progress, "正在验证广告充值数据库配置...")
    prepare_runtime_database()
    if stop_event is not None and stop_event.is_set():
        _emit(progress, "已收到停止运行请求，任务已停止（尚未开始充值）")
        return _stopped_result()
    _emit(progress, f"正在加载 {SITE_BY_CODE[job.site_code].name} 站点模块...")

    try:
        module = get_site_module(job.site_code)
    except ImportError as exc:
        raise RuntimeError(
            f"无法加载站点模块，请确认桌面项目 runtime 目录完整：{exc}"
        ) from exc

    if stop_event is not None and stop_event.is_set():
        _emit(progress, "已收到停止运行请求，任务已停止（尚未开始充值）")
        return _stopped_result()

    _emit(progress, "正在构建运行配置...")

    dingtalk_doc_credentials = desktop_dingtalk_doc_credentials()
    validate_sheet_dingtalk_credentials(job.recharge_mode, dingtalk_doc_credentials)

    # 构建 AdsRechargeSettings
    settings = module.AdsRechargeSettings(
        company=job.company,
        username=job.username,
        password=job.password,
        store_names=list(job.store_names),
        client_path=job.client_path,
        webdriver_path=job.webdriver_path,
        sync_database=job.sync_database,
        recharge_mode=job.recharge_mode,
        custom_recharge_amount=job.custom_recharge_items[0]["amount"] if job.custom_recharge_items else "",
        custom_recharge_items=[dict(item) for item in job.custom_recharge_items],
        max_concurrent_stores=job.max_concurrent_stores,
        payment_wait_seconds=job.payment_wait_seconds,
        browser_window_mode=job.browser_window_mode,
        send_notifications=False,
        enable_quota_limit=False,
    )
    setattr(settings, "payment_card_type", job.payment_card_type)
    setattr(settings, "sms_verification_required", job.sms_verification_required)
    if job.site_code in BUDGET_DAY_SITES and job.recharge_mode == "sheet":
        if job.budget_days is not None:
            settings.budget_days = job.budget_days
        _emit(progress, f"按近 7 天日均消耗计算 {settings.budget_days} 天广告预算")
    if job.selected_stores:
        setattr(settings, "selected_stores", [dict(store) for store in job.selected_stores])
    setattr(settings, "dingtalk_doc_credentials", dingtalk_doc_credentials)
    business_settings = private_site_settings(job.site_code)
    setattr(settings, "private_site_settings", business_settings)
    if job.site_code in {"th", "my"} and job.payment_card_type == "world" and job.sms_verification_required:
        if verify_card_channel(business_settings):
            settings.browser_window_mode = "normal"
            _emit(progress, "遇到短信验证时，请在银行页面输入并提交验证码。")

    # 如果没有传入路径，尝试自动解析
    if not settings.client_path or not settings.webdriver_path:
        try:
            from util.ziniao_runtime_util import resolve_webdriver_path, resolve_ziniao_client_path

            _, cfg, _ = module.load_runtime_configs()
            browser_cfg = cfg.get("ziniao", {}).get("browser", {})
            if not settings.client_path:
                settings.client_path = resolve_ziniao_client_path(
                    browser_cfg.get("client_path"), browser_cfg.get("version", "v6")
                )
            if not settings.webdriver_path:
                settings.webdriver_path = resolve_webdriver_path(
                    browser_cfg.get("webdriver_path")
                )
        except Exception:
            pass

    _emit(progress, f"正在启动 {SITE_BY_CODE[job.site_code].name} 广告充值...")
    _emit(progress, f"账号：{job.username} | 店铺数：{len(job.store_names)} | 并发：{job.max_concurrent_stores}")

    if stop_event is not None and stop_event.is_set():
        _emit(progress, "已收到停止运行请求，任务已停止（尚未开始充值）")
        return _stopped_result()

    if stop_event is not None:
        result = module.run_ads_recharge(
            settings=settings,
            log_callback=lambda msg: _emit(progress, str(msg)),
            stop_event=stop_event,
        )
    else:
        result = module.run_ads_recharge(settings=settings, log_callback=lambda msg: _emit(progress, str(msg)))

    response = {
        "success": result.success,
        "stopped": bool(getattr(result, "stopped", False)),
        "message": result.message,
        "summary": result.summary,
        "record_file": result.record_file,
        "log_file": result.log_file,
        "output_dir": str(getattr(result, "log_directory", "") or ""),
        "matched_store_count": result.matched_store_count,
        "processed_store_count": result.processed_store_count,
    }
    if job.site_code == "th" and not response["stopped"]:
        # TaskManager uses is_complete, not business success, to set the desktop task state.
        response.update(is_complete=result.success, completion_message=result.message)
    return response


# ---------------------------------------------------------------------------
# 站点信息（供前端下拉框使用）
# ---------------------------------------------------------------------------

def get_site_options_list() -> list[dict[str, str]]:
    return [{"code": s.code, "name": s.name, "label": s.label} for s in SITE_OPTIONS]


def get_budget_days_by_site() -> dict[str, int]:
    days = {}
    for site in BUDGET_DAY_SITES:
        try:
            pcfg, _, _ = get_site_module(site).load_runtime_configs()
            days[site] = _sheet_budget_days(pcfg.get("operator", {}))
        except (ImportError, OSError, TypeError, ValueError, AttributeError):
            # A broken preference for one site must not disable the other sites.
            continue
    return days


def resolve_runtime_paths(site_code: str) -> dict[str, str]:
    """解析紫鸟客户端和驱动路径。"""
    try:
        module = get_site_module(site_code)
        _, cfg, _ = module.load_runtime_configs()
        browser_cfg = cfg.get("ziniao", {}).get("browser", {})
    except Exception:
        browser_cfg = {}

    try:
        from util.ziniao_runtime_util import resolve_webdriver_path, resolve_ziniao_client_path

        client_path = resolve_ziniao_client_path(
            browser_cfg.get("client_path"), browser_cfg.get("version", "v6")
        )
        driver_path = resolve_webdriver_path(browser_cfg.get("webdriver_path"))
    except Exception:
        client_path = ""
        driver_path = ""

    return {"client_path": client_path, "webdriver_path": driver_path}


def save_site_config(site_code: str, payload: dict[str, Any]) -> str:
    """保存站点充值配置到当前用户的 settings.json。返回保存路径。"""
    _ensure_superbrowser_path()
    module = get_site_module(site_code)

    # 构建 settings 对象
    custom_items = parse_custom_recharge_items(payload.get("custom_recharge_items") or payload.get("store_names"))
    recharge_mode = str(payload.get("recharge_mode") or "sheet").strip()
    if recharge_mode == "custom" and custom_items:
        store_names = [item["store_name"] for item in custom_items]
    else:
        store_names = parse_store_names(payload.get("store_names"))

    settings = module.AdsRechargeSettings(
        company=str(payload.get("company") or "").strip(),
        username=str(payload.get("username") or "").strip(),
        password=str(payload.get("password") or ""),
        store_names=store_names,
        client_path=str(payload.get("client_path") or "").strip(),
        webdriver_path=str(payload.get("webdriver_path") or "").strip(),
        sync_database=bool(payload.get("sync_database", True)),
        recharge_mode=recharge_mode,
        custom_recharge_amount=custom_items[0]["amount"] if custom_items else "",
        custom_recharge_items=[dict(item) for item in custom_items],
        max_concurrent_stores=_clamp_int(
            payload.get("max_concurrent_stores"),
            DEFAULT_MAX_CONCURRENT_STORES, MIN_CONCURRENT_STORES, MAX_CONCURRENT_STORES,
        ),
        payment_wait_seconds=_clamp_int(
            payload.get("payment_wait_seconds"),
            DEFAULT_PAYMENT_WAIT_SECONDS, MIN_PAYMENT_WAIT_SECONDS, MAX_PAYMENT_WAIT_SECONDS,
        ),
        browser_window_mode=str(payload.get("browser_window_mode") or "normal").strip(),
        send_notifications=False,
        enable_quota_limit=False,
    )
    setattr(settings, "payment_card_type", normalize_payment_card_type(payload.get("payment_card_type")))
    setattr(settings, "sms_verification_required", bool(payload.get("sms_verification_required", False)))
    if site_code in BUDGET_DAY_SITES and recharge_mode == "sheet":
        settings.budget_days = _sheet_budget_days(payload)

    return module.save_settings_to_config(settings)
