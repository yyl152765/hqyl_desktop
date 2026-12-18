# ruff: noqa: DTZ001, S110
"""ERP SKU promotion-price mode query service (read-only PostgreSQL)."""
from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from backend.services.erp_sku_earliest_store_repository import (
    AuthorizedScope,
    DatabaseSettings,
    SkuQueryError,
    chunked,
)
from backend.services.erp_sku_promo_price_repository import (
    DEFAULT_MATCH_MODE,
    DEFAULT_STATUS_SCOPE,
    DEFAULT_TIE_BREAK,
    QUERY_CONTRACT,
    ErpSkuPromoPriceRepository,
    GroupShop,
    PromoVariantRow,
    ShopGroupOption,
    normalize_match_mode,
    normalize_status_scope,
    normalize_tie_break,
)
from backend.services.erp_sku_promo_price_workbook import (
    MAX_SKUS,
    PromoSkuInput,
    export_workbook,
    load_input,
    parse_sku_text,
)

PREVIEW_ROW_LIMIT = 500
DEFAULT_BATCH_SIZE = 20
SHANGHAI = timezone(timedelta(hours=8))
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
ProgressCallback = Callable[[str], None]

STATUS_SCOPE_LABELS: dict[str, str] = {
    "normal_only": "仅正常在售（不含已售完/下架）",
    "normal_with_sold_out": "正常在售 + 已售完（item_status=NORMAL）",
    "all_active": "全部未归档商品（含下架）",
}
MATCH_MODE_LABELS: dict[str, str] = {
    "fuzzy": "变体 SKU 模糊包含匹配（含组合品）",
    "exact": "变体 SKU 精确匹配（忽略大小写与两端空格）",
}
TIE_BREAK_LABELS: dict[str, str] = {
    "lowest": "并列时取最低价",
    "highest": "并列时取最高价",
}


@dataclass(frozen=True)
class PromoPriceJob:
    input: PromoSkuInput
    group_id: int
    output_dir: Path
    scope: AuthorizedScope
    db_settings: DatabaseSettings = field(repr=False)
    countries: tuple[str, ...] = ()
    status_scope: str = DEFAULT_STATUS_SCOPE
    match_mode: str = DEFAULT_MATCH_MODE
    tie_break: str = DEFAULT_TIE_BREAK
    batch_size: int = DEFAULT_BATCH_SIZE


def _listify(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    items = re.split(r"[\s,;，；]+", value) if isinstance(value, str) else list(value)
    return [str(item).strip() for item in items if str(item).strip()]


def list_erp_shop_groups(
    *,
    settings: DatabaseSettings | None = None,
    scope: AuthorizedScope | None = None,
    repository_factory: Callable[[DatabaseSettings], Any] | None = None,
) -> list[dict[str, Any]]:
    db_settings = settings or DatabaseSettings.from_environment()
    auth_scope = scope or AuthorizedScope.from_environment()
    repo = repository_factory(db_settings) if repository_factory else ErpSkuPromoPriceRepository(db_settings)
    with repo:
        groups: list[ShopGroupOption] = repo.list_shop_groups(auth_scope)
    return [
        {
            "group_id": g.group_id,
            "group_name": g.group_name,
            "shop_count": g.shop_count,
            "regions": list(g.regions),
        }
        for g in groups
    ]


def validate_payload(
    payload: Mapping[str, Any],
    *,
    settings: DatabaseSettings | None = None,
    scope: AuthorizedScope | None = None,
) -> PromoPriceJob:
    sku_text = str(payload.get("sku_text") or "").strip()
    source_text = str(payload.get("source_file") or "").strip()
    if sku_text and source_text:
        raise ValueError("手动输入 SKU 与来源 Excel 只能二选一")
    if not sku_text and not source_text:
        raise ValueError("请输入 SKU 或选择包含 SKU 的 Excel 文件")
    if source_text:
        sku_input = load_input(
            Path(source_text).expanduser().resolve(),
            str(payload.get("sheet_name") or "").strip() or None,
        )
    else:
        sku_input = parse_sku_text(sku_text)
    if not sku_input.skus or len(sku_input.skus) > MAX_SKUS:
        raise ValueError(f"每次支持 1 至 {MAX_SKUS:,} 个不同 SKU")

    raw_group = payload.get("group_id")
    if raw_group is None or str(raw_group).strip() == "":
        raise ValueError("请选择店铺组")
    try:
        group_id = int(str(raw_group).strip())
    except ValueError:
        raise ValueError("店铺组 ID 无效，请重新选择店铺组") from None
    if group_id <= 0:
        raise ValueError("店铺组 ID 无效，请重新选择店铺组")

    countries = tuple(dict.fromkeys(item.upper() for item in _listify(payload.get("countries"))))
    if any(not re.fullmatch(r"[A-Z]{2}", item) for item in countries):
        raise ValueError("站点筛选请填写两位国家代码，例如 PH、MY")

    status_scope = normalize_status_scope(payload.get("status_scope"))
    match_mode = normalize_match_mode(payload.get("match_mode"))
    tie_break = normalize_tie_break(payload.get("tie_break"))

    output = str(payload.get("output_dir") or "").strip()
    if not output:
        raise ValueError("请选择输出目录")
    output_dir = Path(output).expanduser().resolve()
    if output_dir.exists() and not output_dir.is_dir():
        raise ValueError("输出目录不能是文件")

    db_settings = settings or DatabaseSettings.from_environment()
    auth_scope = scope or AuthorizedScope.from_environment()
    return PromoPriceJob(
        input=sku_input,
        group_id=group_id,
        output_dir=output_dir,
        scope=auth_scope,
        db_settings=db_settings,
        countries=countries,
        status_scope=status_scope,
        match_mode=match_mode,
        tie_break=tie_break,
    )


def _fmt_price(value: Decimal) -> str:
    return f"{value:.2f}"


def _variant_matches_sku(sku: str, model_sku: str, match_mode: str) -> bool:
    sku_low = sku.strip().lower()
    model_low = (model_sku or "").lower()
    if match_mode == "exact":
        return model_low.strip() == sku_low
    return sku_low in model_low


def _query_batch_resilient(
    repo: Any,
    shops: Sequence[GroupShop],
    skus: tuple[str, ...],
    *,
    status_scope: str,
    match_mode: str,
) -> tuple[dict[str, list[PromoVariantRow]], dict[str, SkuQueryError]]:
    """Query a batch of SKUs; on timeout bisect so one heavy SKU does not sink neighbors."""
    try:
        variants = repo.query_variants_batch(
            shops, skus, status_scope=status_scope, match_mode=match_mode,
        )
    except SkuQueryError as exc:
        if exc.code == SkuQueryError.CODE_TIMEOUT and len(skus) > 1:
            mid = len(skus) // 2
            left_v, left_e = _query_batch_resilient(
                repo, shops, skus[:mid], status_scope=status_scope, match_mode=match_mode,
            )
            right_v, right_e = _query_batch_resilient(
                repo, shops, skus[mid:], status_scope=status_scope, match_mode=match_mode,
            )
            left_v.update(right_v)
            left_e.update(right_e)
            return left_v, left_e
        return {sku: [] for sku in skus}, {sku: exc for sku in skus}

    by_sku: dict[str, list[PromoVariantRow]] = {}
    for sku in skus:
        seen_keys: set[tuple[str, str, str]] = set()
        matched: list[PromoVariantRow] = []
        for variant in variants:
            if not _variant_matches_sku(sku, variant.model_sku, match_mode):
                continue
            key = (variant.shop_id, variant.item_id, variant.model_id)
            if key not in seen_keys:
                seen_keys.add(key)
                matched.append(variant)
        matched.sort(key=lambda v: (v.shop_id, v.item_id, v.model_id))
        by_sku[sku] = matched
    return by_sku, {}


def aggregate_sku_mode(
    sku: str,
    variants: Sequence[PromoVariantRow],
    *,
    tie_break: str = DEFAULT_TIE_BREAK,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    tie_key = normalize_tie_break(tie_break)
    sku_low = sku.strip().lower()
    details: list[dict[str, Any]] = []
    for v in variants:
        details.append({
            "input_sku": sku,
            "model_sku": v.model_sku,
            "is_exact": v.model_sku.strip().lower() == sku_low,
            "shop_id": v.shop_id,
            "shop_name": v.shop_name,
            "region": v.region,
            "item_id": v.item_id,
            "model_id": v.model_id,
            "currency": v.currency,
            "current_price": float(v.current_price) if v.current_price is not None else None,
            "original_price": float(v.original_price) if v.original_price is not None else None,
            "has_promotion": v.has_promotion,
            "stock_quantity": v.stock_quantity,
            "item_status": v.item_status,
            "item_business_status": v.item_business_status,
            "model_status": v.model_status,
            "clean_time": v.clean_time.strftime(TIME_FORMAT) if v.clean_time else "",
        })

    if not variants:
        return (
            {
                "sku": sku,
                "promo_price": None,
                "currency": "",
                "mode_count": 0,
                "total_count": 0,
                "is_tied": False,
                "tied_detail": "",
                "top5_dist": "",
                "has_fuzzy_extra": False,
                "status": "not_found",
                "message": "所选店铺组与商品状态范围内未命中变体 SKU",
            },
            details,
        )

    currencies = sorted({v.currency for v in variants if v.currency})
    has_fuzzy_extra = any(v.model_sku.strip().lower() != sku_low for v in variants)
    prices = [v.current_price for v in variants if v.current_price is not None]
    if not prices:
        return (
            {
                "sku": sku,
                "promo_price": None,
                "currency": ",".join(currencies),
                "mode_count": 0,
                "total_count": len(variants),
                "is_tied": False,
                "tied_detail": "",
                "top5_dist": "",
                "has_fuzzy_extra": has_fuzzy_extra,
                "status": "no_price",
                "message": f"命中 {len(variants)} 条变体，但均缺少有效促销价（current_price）",
            },
            details,
        )

    counts = Counter(prices)
    ordered = sorted(
        counts.items(),
        key=lambda kv: (-kv[1], kv[0] if tie_key == "lowest" else -kv[0]),
    )
    max_count = ordered[0][1]
    tied_prices = sorted(price for price, count in counts.items() if count == max_count)
    chosen_price = min(tied_prices) if tie_key == "lowest" else max(tied_prices)
    is_tied = len(tied_prices) > 1
    tied_detail = "、".join(f"{_fmt_price(p)}({max_count}条)" for p in tied_prices) if is_tied else ""
    top5_dist = "，".join(f"{_fmt_price(p)}({c}条)" for p, c in ordered[:5])

    notes: list[str] = []
    if is_tied:
        rule_label = "最低价" if tie_key == "lowest" else "最高价"
        notes.append(f"有 {len(tied_prices)} 个价格并列最多（各 {max_count} 条），已按规则取{rule_label}")
    if has_fuzzy_extra:
        notes.append("包含模糊扩展变体（如组合品/带空格变体）")
    if len(currencies) > 1:
        notes.append(f"命中多币种（{','.join(currencies)}），请核对站点筛选")

    return (
        {
            "sku": sku,
            "promo_price": float(chosen_price),
            "currency": ",".join(currencies),
            "mode_count": max_count,
            "total_count": len(prices),
            "is_tied": is_tied,
            "tied_detail": tied_detail,
            "top5_dist": top5_dist,
            "has_fuzzy_extra": has_fuzzy_extra,
            "status": "matched",
            "message": "；".join(notes),
        },
        details,
    )


def _failed_row(sku: str, error: SkuQueryError) -> dict[str, Any]:
    suffix = f"（SQLSTATE {error.sqlstate}）" if error.sqlstate else ""
    return {
        "sku": sku,
        "promo_price": None,
        "currency": "",
        "mode_count": 0,
        "total_count": 0,
        "is_tied": False,
        "tied_detail": "",
        "top5_dist": "",
        "has_fuzzy_extra": False,
        "status": "failed",
        "message": f"查询失败：{error.message}{suffix}",
    }


def _not_run_row(sku: str, reason: str) -> dict[str, Any]:
    return {
        "sku": sku,
        "promo_price": None,
        "currency": "",
        "mode_count": 0,
        "total_count": 0,
        "is_tied": False,
        "tied_detail": "",
        "top5_dist": "",
        "has_fuzzy_extra": False,
        "status": "not_run",
        "message": f"未执行：{reason}",
    }


def _write_text_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{uuid4().hex[:6]}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def run_erp_sku_promo_price(
    job: PromoPriceJob,
    progress: ProgressCallback,
    *,
    repository_factory: Callable[[DatabaseSettings], Any] | None = None,
    cancel: Callable[[], bool] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    clock = clock or (lambda: datetime.now(SHANGHAI))
    started_at = clock()
    source = job.input
    if not source.skus or len(source.skus) > MAX_SKUS:
        raise ValueError(f"每次支持 1 至 {MAX_SKUS:,} 个不同 SKU")

    run_dir = job.output_dir / f"ERP促销价导出_{started_at:%Y%m%d_%H%M%S}_{uuid4().hex[:8]}"
    log_lines: list[str] = []

    def log(message: str) -> None:
        log_lines.append(f"[{clock():%H:%M:%S}] {message}")
        progress(message)

    log(
        f"读取 {source.total_rows} 行、{len(source.skus)} 个不同 SKU；"
        f"{MATCH_MODE_LABELS[job.match_mode]} / {STATUS_SCOPE_LABELS[job.status_scope]} / {TIE_BREAK_LABELS[job.tie_break]}"
    )

    summary_map: dict[str, dict[str, Any]] = {}
    all_details: list[dict[str, Any]] = []
    clean_times: list[datetime] = []
    group_info: ShopGroupOption | None = None
    shops: list[GroupShop] = []
    stop_reason = ""
    completed = 0

    repo = repository_factory(job.db_settings) if repository_factory else ErpSkuPromoPriceRepository(job.db_settings)
    try:
        group_info, shops = repo.resolve_group_shops(job.group_id, job.scope, job.countries)
        log(
            f"已定位店铺组「{group_info.group_name}」（ID {group_info.group_id}）："
            f"有效店铺 {len(shops)} 家（站点：{','.join(group_info.regions) or '未知'}）"
        )
        for batch in chunked(source.skus, max(1, job.batch_size)):
            if cancel is not None and cancel():
                stop_reason = "用户取消查询"
                break
            variants_by_sku, errors_by_sku = _query_batch_resilient(
                repo,
                shops,
                batch,
                status_scope=job.status_scope,
                match_mode=job.match_mode,
            )
            stop_error: SkuQueryError | None = None
            for sku in batch:
                err = errors_by_sku.get(sku)
                if err is not None:
                    summary_map[sku] = _failed_row(sku, err)
                    if err.fatal or err.code == SkuQueryError.CODE_CONNECTION:
                        stop_error = stop_error or err
                else:
                    matched_variants = variants_by_sku.get(sku, [])
                    for v in matched_variants:
                        if v.clean_time is not None:
                            clean_times.append(v.clean_time)
                    row_summary, row_details = aggregate_sku_mode(
                        sku, matched_variants, tie_break=job.tie_break,
                    )
                    summary_map[sku] = row_summary
                    all_details.extend(row_details)
                completed += 1
            log(f"[ERP促销价进度 {completed}/{len(source.skus)}] 批次 {len(batch)} 个 SKU 已完成")
            if stop_error is not None:
                stop_reason = stop_error.message
                break
    except SkuQueryError as exc:
        stop_reason = exc.message
        log(f"查询中止：{stop_reason}")
    except Exception:  # noqa: BLE001
        stop_reason = "查询初始化或执行失败，请检查数据库连接配置与输入参数"
        log(f"查询中止：{stop_reason}")
    finally:
        repo.close()

    for sku in source.skus:
        if sku not in summary_map:
            summary_map[sku] = _not_run_row(sku, stop_reason or "任务提前结束")

    rows = [summary_map[sku] for sku in source.skus]
    counts = {
        key: sum(row["status"] == key for row in rows)
        for key in ("matched", "not_found", "no_price", "failed", "not_run")
    }
    tied_count = sum(1 for row in rows if row.get("is_tied"))
    confirmed = counts["matched"] + counts["not_found"] + counts["no_price"]
    complete = (counts["failed"] == 0 and counts["not_run"] == 0 and not stop_reason)

    if complete:
        message = (
            f"全部 {len(rows)} 个 SKU 查询完成：命中 {counts['matched']}，"
            f"未找到 {counts['not_found']}，并列按规则取值 {tied_count}"
        )
    else:
        parts = []
        if counts["failed"] or counts["not_run"]:
            parts.append(f"{counts['failed']} 个失败、{counts['not_run']} 个未执行")
        if stop_reason:
            parts.append(stop_reason)
        message = "结果不完整：" + "；".join(parts or ["存在未完成项"])

    group_name = group_info.group_name if group_info else f"店铺组_{job.group_id}"
    summary_items = [
        ("查询时间", started_at.strftime(TIME_FORMAT)),
        ("查询逻辑版本", QUERY_CONTRACT),
        ("店铺组", f"{group_name}（group_id={job.group_id}，有效店铺 {len(shops)} 家）"),
        ("站点筛选", ",".join(job.countries) or (",".join(group_info.regions) if group_info and group_info.regions else "全部")),
        ("商品状态范围", STATUS_SCOPE_LABELS[job.status_scope]),
        ("SKU 匹配方式", MATCH_MODE_LABELS[job.match_mode]),
        ("促销价字段", "biz_shopee.shopee_model_list.current_price"),
        ("众数与并列规则", f"按命中变体记录条数统计众数；{TIE_BREAK_LABELS[job.tie_break]}"),
        ("输入来源", f"{source.source_path.name} / {source.sheet_name}" if source.source_path else "手动输入 SKU"),
        ("输入 SKU 数", str(len(rows))),
        ("命中 SKU 数", f"{counts['matched']} / {len(rows)}"),
        ("未找到 / 无促销价 / 失败 / 未执行", f"{counts['not_found']} / {counts['no_price']} / {counts['failed']} / {counts['not_run']}"),
        ("并列按规则取值 SKU 数", str(tied_count)),
        ("命中变体明细条数", str(len(all_details))),
        (
            "数据采集时间范围",
            f"{min(clean_times):%Y-%m-%d %H:%M:%S} ~ {max(clean_times):%Y-%m-%d %H:%M:%S}" if clean_times else "无",
        ),
        ("结果是否完整", "是" if complete else "否"),
    ]

    output_file = ""
    export_error = ""
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        exported = export_workbook(
            source,
            rows,
            all_details,
            run_dir,
            {
                "group_name": group_name,
                "timestamp_tag": started_at.strftime("%Y%m%d_%H%M%S"),
                "is_complete": complete,
                "summary_items": summary_items,
            },
        )
        output_file = str(exported)
    except Exception:  # noqa: BLE001
        complete = False
        export_error = "Excel 导出失败，请检查输出目录权限或文件是否被占用"
        message = f"{message}；{export_error}"

    log(message)
    summary_payload = {
        "query_contract": QUERY_CONTRACT,
        "group_id": job.group_id,
        "group_name": group_name,
        "shop_count": len(shops),
        "regions": list(group_info.regions) if group_info else [],
        "countries": list(job.countries),
        "status_scope": job.status_scope,
        "match_mode": job.match_mode,
        "tie_break": job.tie_break,
        "input_kind": source.input_kind,
        "input_sha256": source.source_sha256,
        "sku_count": len(rows),
        "total_rows": source.total_rows,
        "confirmed_count": confirmed,
        "matched_count": counts["matched"],
        "not_found_count": counts["not_found"],
        "no_price_count": counts["no_price"],
        "failed_count": counts["failed"],
        "not_run_count": counts["not_run"],
        "tied_count": tied_count,
        "detail_count": len(all_details),
        "is_complete": complete,
        "completion_message": message,
        "output_file": output_file,
        "run_dir": str(run_dir),
    }
    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        _write_text_atomic(run_dir / "summary.json", json.dumps(summary_payload, ensure_ascii=False, indent=2))
        _write_text_atomic(run_dir / "process.log", "\n".join(log_lines) + "\n")
    except OSError:
        pass

    return {
        **summary_payload,
        "rows": rows[:PREVIEW_ROW_LIMIT],
        "preview_limited": len(rows) > PREVIEW_ROW_LIMIT,
        "output_dir": str(job.output_dir),
        "source_file": str(source.source_path or ""),
        "sheet_name": source.sheet_name,
        "export_error": export_error,
        "warnings": list(source.warnings),
    }
