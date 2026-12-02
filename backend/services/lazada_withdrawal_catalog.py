"""Pure, conservative classification of the authorized Lazada browser catalog.

The catalog identifies candidates, not the merchant behind a logged-in page.
The collector must independently verify that identity before registering money.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Any, Iterable

COUNTRY_NAMES = {"PH": "菲律宾", "MY": "马来", "TH": "泰国", "VN": "越南"}
COUNTRY_CURRENCIES = {"PH": "PHP", "MY": "MYR", "TH": "THB", "VN": "VND"}
_LABELS = {
    "PH": ("菲律宾", "菲律賓", "philippines"),
    "MY": ("马来西亚", "馬來西亞", "马来", "馬來", "malaysia"),
    "TH": ("泰国", "泰國", "thailand"),
    "VN": ("越南", "vietnam"),
}


def normalize_name(value: Any) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or ""))).casefold()


def _text(row: dict, *keys: str) -> str:
    return next((str(row[key]).strip() for key in keys if row.get(key) not in (None, "")), "")


def country_mentions(name: str, platform: str = "") -> set[str]:
    """Country codes in warehouse-like names are deliberately not interpreted."""
    combined = unicodedata.normalize("NFKC", f"{name} {platform}").casefold()
    found = set()
    for country, labels in _LABELS.items():
        for label in labels:
            if (re.search(rf"\b{re.escape(label)}\b", combined) if label.isascii() else label in combined):
                found.add(country)
    found.update(re.findall(r"(?<![A-Z0-9])(PH|MY|TH|VN)(?![A-Z0-9])", platform.upper()))
    return found


def legacy_aliases(store: dict) -> set[str]:
    """Exact names and complete country/number aliases, never fuzzy substrings."""
    name = str(store.get("store_name") or store.get("browserName") or "").strip()
    country = str(store.get("country") or "")
    aliases = {normalize_name(name)} if name else set()
    if country not in _LABELS or country_mentions(name) != {country}:
        return aliases
    labels = "|".join(re.escape(label) for label in sorted(_LABELS[country], key=len, reverse=True) if not label.isascii())
    tokens = re.findall(rf"(?:{labels})[\s_-]*(\d+)(?![A-Za-z0-9])", name)
    numbers = {str(int(token)) for token in tokens}
    if len(numbers) == 1:
        number = numbers.pop()
        for label in _LABELS[country]:
            if not label.isascii():
                aliases.add(normalize_name(label + number))
    return aliases


def normalize_legacy_name(value: Any) -> str:
    text = normalize_name(value)
    labels = "|".join(re.escape(label) for values in _LABELS.values() for label in values if not label.isascii())
    match = re.fullmatch(rf"({labels})[\s_-]*(\d+)", text)
    return match.group(1) + str(int(match.group(2))) if match else text


def _explicit_master_account(name: str) -> bool:
    """Audited naming convention; only used after proving there is no country.

    The authorized catalog uses an explicit 主账号/主账户 label or a final 主.
    A 主 inside an ordinary country store name is not an exclusion criterion.
    """
    text = unicodedata.normalize("NFKC", str(name or "")).strip()
    return bool(re.search(r"主[账帳賬][号號户戶]|主$", text))


def build_crossborder_catalog(
    browser_list: Iterable[dict[str, Any]], countries: Iterable[str] = tuple(COUNTRY_NAMES),
) -> dict[str, Any]:
    """Return sanitized selected/pending/excluded entries without changing input.

    Explicit local labels exclude a store. Unclassified Lazada stores stay pending;
    a missing cross-border keyword is never evidence that a store is domestic.
    The observed global-CN + cross-border-name convention admits candidates only.
    """
    requested = tuple(dict.fromkeys(str(country).upper() for country in countries))
    if not requested or set(requested) - COUNTRY_NAMES.keys():
        raise ValueError("国家范围必须来自 PH/MY/TH/VN")
    if isinstance(browser_list, (str, bytes, dict)):
        raise ValueError("紫鸟店铺列表结构异常")
    records = list(browser_list)
    selected, pending, excluded = [], [], []
    normalized = []
    for index, row in enumerate(records):
        if not isinstance(row, dict):
            raise ValueError("紫鸟店铺列表包含无效记录")
        identity = _text(row, "browserId", "browser_id", "storeId", "store_id", "id")
        oauth = _text(row, "browserOauth")
        # The WebDriver API also supports a stable OAuth browser handle.
        identity = identity or oauth
        name = _text(row, "browserName", "storeName", "store_name", "name")
        platform = _text(row, "platform_name", "platformName", "platform")
        entry = {"store_id": identity, "store_name": name, "platform_name": platform,
                 "browserId": identity, "browserName": name,
                 "country": "", "reason": "", "identity_basis": ""}
        if not re.search(r"(?<![a-z0-9])lazada(?![a-z0-9])", platform.casefold()):
            entry["reason"] = "平台未确认" if not platform or "lazada" in name.casefold() or "LZ" in name.upper() else "非 Lazada 平台"
            (pending if entry["reason"] == "平台未确认" else excluded).append(entry)
            continue
        if not identity or not name:
            entry["reason"] = "缺少稳定店铺 ID 或名称"
            pending.append(entry)
            continue
        normalized.append((entry, index))

    # Conflicting duplicates block every incarnation. Identical transport repeats
    # are safely deduplicated and explicitly accounted for in the disposition.
    by_id: dict[str, list[dict]] = {}
    for entry, _ in normalized:
        by_id.setdefault(entry["store_id"], []).append(entry)
    for entries in by_id.values():
        signatures = {(entry["store_name"], entry["platform_name"]) for entry in entries}
        if len(signatures) > 1:
            for entry in entries:
                entry["reason"] = "同一稳定 ID 对应多个名称或平台"
                pending.append(entry)
            continue
        entry = entries[0]
        for duplicate in entries[1:]:
            duplicate["reason"] = "重复的相同紫鸟配置"
            excluded.append(duplicate)
        name, platform = entry["store_name"], entry["platform_name"]
        text = unicodedata.normalize("NFKC", name + " " + platform).casefold()
        cross = "跨境" in text or bool(re.search(r"\bcross[\s-]*border\b", text))
        local = any(label in text for label in ("本土", "本地", "local seller", "domestic"))
        normalized_platform = unicodedata.normalize("NFKC", platform)
        global_cn = bool(re.search(r"(?:全球|global)\s*\(\s*cn\s*\)", normalized_platform.casefold()))
        # Confirmed local-platform naming from the authorized catalog. This is
        # an exact platform label, not a country word found in a store name.
        local_platform = bool(re.fullmatch(
            r"lazada\s*[-－]\s*(?:菲律宾|馬來西亞|马来西亚|马来|泰国|越南|印尼|印度尼西亚|新加坡|"
            r"philippines|malaysia|thailand|vietnam|indonesia|singapore)"
            r"(?:\s*\((?:PH|MY|TH|VN|ID|SG)\))?", normalized_platform, re.IGNORECASE,
        ))
        local = local or local_platform
        if local and cross:
            entry["reason"] = "跨境与本土标识冲突"
            pending.append(entry)
            continue
        if local:
            entry["reason"] = "已核实的国家本土平台" if local_platform else "明确标记本土店铺"
            excluded.append(entry)
            continue
        if not (cross and global_cn):
            entry["reason"] = "跨境身份未确认"
            pending.append(entry)
            continue
        country_set = country_mentions(name, platform)
        if not country_set and _explicit_master_account(name):
            entry["reason"] = "主账号不参与统计"
            entry["identity_basis"] = "全球(CN)明确跨境、无国家、名称明确主账号/主账户或以主结尾"
            excluded.append(entry)
            continue
        if len(country_set) != 1:
            entry["reason"] = "跨境店铺未标明唯一国家" if not country_set else "店铺国家标识冲突"
            pending.append(entry)
            continue
        country = next(iter(country_set))
        entry["country"] = country
        if country not in requested:
            entry["reason"] = "不在本次国家范围"
            excluded.append(entry)
            continue
        entry["identity_basis"] = "Lazada 全球(CN)平台及明确跨境名称；待页面身份核验"
        entry["reason"] = "跨境店铺候选"
        selected.append(entry)
    duplicate_names = Counter((entry["country"], normalize_name(entry["store_name"])) for entry in selected)
    unambiguous = []
    for entry in selected:
        if duplicate_names[(entry["country"], normalize_name(entry["store_name"]))] > 1:
            entry["reason"] = "同国家店名对应多个稳定 ID，在线行身份待核对"
            pending.append(entry)
        else:
            unambiguous.append(entry)
    selected = unambiguous
    selected.sort(key=lambda entry: (requested.index(entry["country"]), normalize_name(entry["store_name"]), entry["store_id"]))
    counts = {country: sum(entry["country"] == country for entry in selected) for country in requested}
    return {"selected": selected, "pending": pending, "excluded": excluded, "counts": counts,
            "total_count": len(records), "selected_count": len(selected),
            "pending_count": len(pending), "excluded_count": len(excluded),
            "pending_reasons": dict(Counter(entry["reason"] for entry in pending))}
