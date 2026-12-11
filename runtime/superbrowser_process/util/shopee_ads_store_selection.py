"""Restrict a picker run to the confirmed ZiNiao shops and their sheet aliases."""

from collections import Counter, defaultdict
from contextvars import ContextVar
import re
import unicodedata


selected_sheet_alias = ContextVar("shopee_ads_selected_sheet_alias", default=None)
_SITE_MARKERS = {"th": "泰国|TH", "ph": "菲律宾|PH", "my": "马来西亚|马来|MY"}


def _text(value):
    return str(value or "").strip()


def _identity(browser):
    return _text(browser.get("browserId") or browser.get("browser_id") or browser.get("id"))


def _platform(browser):
    return _text(browser.get("platform_name") or browser.get("platformName"))


def _is_shopee(browser):
    platform = _platform(browser).casefold()
    return "shopee" in platform or "虾皮" in platform


def _name(value):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", _text(value))).strip()


def _name_tokens(value):
    normalized = _name(value)
    return {normalized, *(_name(part) for part in re.split(r"[-‐‑‒–—]", normalized))} - {""}


def _shop_number(token, site, *, allow_warehouse=False):
    markers = _SITE_MARKERS.get(site)
    if not markers:
        return None
    warehouse = r"(?:[^\s\-‐‑‒–—]*仓发)?" if allow_warehouse else ""
    match = re.fullmatch(rf"{warehouse}(?:{markers})[\s_]*([0-9]+)", token, re.I)
    if not match:
        return None
    return match.group(1).lstrip("0") or "0"


def _matching_names(tokens, sheet_names, site):
    exact = tokens.intersection(sheet_names)
    if exact and any(_shop_number(alias, site) is None for alias in exact):
        return exact
    numbers = {_shop_number(token, site, allow_warehouse=True) for token in tokens} - {None}
    return exact | {alias for alias in sheet_names if _shop_number(alias, site) in numbers}


def verify_selected_stores(browser_list, selection):
    """Validate the complete selection before starting any of its shops."""
    if not selection:
        raise ValueError("请至少勾选一个充值店铺")

    identity_counts = Counter(_identity(browser) for browser in browser_list)
    oauth_counts = Counter(_text(browser.get("browserOauth")) for browser in browser_list)
    by_id = {_identity(browser): browser for browser in browser_list}
    selected, seen_ids, seen_names = [], set(), set()
    for entry in selection:
        identity = entry["store_id"]
        name = entry["store_name"]
        browser = by_id.get(identity)
        if identity in seen_ids or name in seen_names:
            raise ValueError("所选店铺包含重复的 ID 或名称，请重新勾选")
        if (identity_counts[identity] != 1 or not browser or not _is_shopee(browser)
                or _text(browser.get("browserName")) != name or _platform(browser) != entry["platform_name"]):
            raise ValueError(f"{name} 的紫鸟店铺 ID、名称或平台已变化，请刷新店铺列表")
        oauth = _text(browser.get("browserOauth"))
        if oauth and oauth_counts[oauth] != 1:
            raise ValueError(f"{name} 的紫鸟浏览器标识重复，请核对店铺列表")
        seen_ids.add(identity)
        seen_names.add(name)
        selected.append(browser)
    return selected


def select_sheet_targets(log, browser_list, selected, recharge_plan, sheet_shop_names, site):
    """Map each eligible selected shop to exactly one complete A-column alias."""
    sheet_names = Counter(_name(name) for name in sheet_shop_names)
    eligible = {_name(item["shop_name"]): item for item in recharge_plan}
    alias_owners = defaultdict(set)
    number_owners = defaultdict(set)
    for browser in browser_list:
        if _is_shopee(browser):
            identity = _identity(browser)
            for token in _name_tokens(browser.get("browserName")):
                alias_owners[token].add(identity)
                number = _shop_number(token, site, allow_warehouse=True)
                if number is not None:
                    number_owners[number].add(identity)

    targets, aliases, amounts = [], {}, {}
    for browser in selected:
        name = _text(browser["browserName"])
        matches = _matching_names(_name_tokens(name), sheet_names, site)
        if not matches:
            log.info("%s：钉钉充值表未找到完整店名或店铺简称，跳过", name)
            continue
        if len(matches) != 1:
            raise ValueError(f"{name} 对应多个钉钉充值行，请核对表格店铺名称")
        alias = matches.pop()
        number = _shop_number(alias, site)
        owners = number_owners[number] if number is not None else alias_owners[alias]
        if sheet_names[alias] != 1 or owners != {_identity(browser)}:
            raise ValueError(f"{name} 的钉钉店铺简称无法唯一对应紫鸟店铺，请核对店铺名称")
        if alias not in eligible:
            log.info("%s：钉钉表的充值计划已跳过该店铺", name)
            continue
        targets.append(browser)
        aliases[name] = alias
        amounts[name] = _text(eligible[alias].get("recharge_amount"))
    return targets, aliases, amounts


def matching_sheet_row(rows, store_name, alias, site):
    """Recheck a selected shop's alias from a fresh read before using its row."""
    names = [_name(row[0]) if isinstance(row, (list, tuple)) and row else "" for row in rows]
    matching_names = _matching_names(_name_tokens(store_name), names, site)
    matches = [(index + 2, name) for index, name in enumerate(names) if name in matching_names]
    if len(matches) != 1 or matches[0][1] != alias:
        raise ValueError(f"{store_name} 的钉钉充值行已变化，请重新核对店铺名称")
    return matches[0][0]


def run_with_sheet_alias(alias, action):
    if alias is None:
        return action()
    token = selected_sheet_alias.set(alias)
    try:
        return action()
    finally:
        selected_sheet_alias.reset(token)
