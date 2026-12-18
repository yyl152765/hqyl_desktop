# ruff: noqa: S110
"""Read-only PostgreSQL access for ERP SKU promotion-price mode export.

Reuses the trusted read-only connection settings, authorization scope and
error sanitization from ``erp_sku_earliest_store_repository``.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from backend.services.erp_sku_earliest_store_repository import (
    AuthorizedScope,
    DatabaseSettings,
    SkuQueryError,
    _default_connection_factory,
    classify_database_error,
)

QUERY_CONTRACT = "erp-sku-promo-price-v1"
DEFAULT_STATUS_SCOPE = "normal_only"
VALID_STATUS_SCOPES = ("normal_only", "normal_with_sold_out", "all_active")
DEFAULT_MATCH_MODE = "fuzzy"
VALID_MATCH_MODES = ("fuzzy", "exact")
DEFAULT_TIE_BREAK = "lowest"
VALID_TIE_BREAKS = ("lowest", "highest")

_STATUS_SQL_CONDITIONS: dict[str, str] = {
    "normal_only": "b.item_status = 'NORMAL' AND b.item_business_status = 'NORMAL'",
    "normal_with_sold_out": "b.item_status = 'NORMAL'",
    "all_active": "TRUE",
}


def normalize_status_scope(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return DEFAULT_STATUS_SCOPE
    if text not in VALID_STATUS_SCOPES:
        raise ValueError("请选择有效的商品状态范围（仅正常在售、正常+已售完或全部未归档）")
    return text


def normalize_match_mode(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return DEFAULT_MATCH_MODE
    if text not in VALID_MATCH_MODES:
        raise ValueError("请选择有效的 SKU 匹配方式（模糊匹配或精确匹配）")
    return text


def normalize_tie_break(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return DEFAULT_TIE_BREAK
    if text not in VALID_TIE_BREAKS:
        raise ValueError("请选择有效的并列取值规则（取最低价或取最高价）")
    return text


def escape_like_pattern(value: str) -> str:
    """Escape SQL LIKE/ILIKE wildcard characters using backslash."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(frozen=True)
class ShopGroupOption:
    group_id: int
    group_name: str
    shop_count: int
    regions: tuple[str, ...] = ()


@dataclass(frozen=True)
class GroupShop:
    shop_id: int
    shop_name: str
    region: str


@dataclass(frozen=True)
class PromoVariantRow:
    shop_id: str
    shop_name: str
    region: str
    item_id: str
    model_id: str
    model_sku: str
    currency: str
    current_price: Decimal | None
    original_price: Decimal | None
    has_promotion: bool | None
    model_status: str
    stock_quantity: int | None
    item_status: str
    item_business_status: str
    clean_time: datetime | None


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _optional_bool(value: Any) -> bool | None:
    return None if value is None else bool(value)


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    return int(value)


def _optional_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _datetime(value: Any) -> datetime | None:
    return value if isinstance(value, datetime) else None


def _variant_from_mapping(raw: dict[str, Any], shop_map: dict[int, GroupShop]) -> PromoVariantRow:
    shop_id_int = int(raw["shop_id"])
    shop = shop_map.get(shop_id_int)
    shop_name = shop.shop_name if shop else _text(raw.get("shop_name"))
    region = shop.region if shop else _text(raw.get("region"))
    return PromoVariantRow(
        shop_id=str(shop_id_int),
        shop_name=shop_name,
        region=region,
        item_id=_text(raw.get("item_id")),
        model_id=_text(raw.get("model_id")),
        model_sku=_text(raw.get("model_sku")),
        currency=_text(raw.get("currency")),
        current_price=_optional_decimal(raw.get("current_price")),
        original_price=_optional_decimal(raw.get("original_price")),
        has_promotion=_optional_bool(raw.get("has_promotion")),
        model_status=_text(raw.get("model_status")),
        stock_quantity=_optional_int(raw.get("stock_quantity")),
        item_status=_text(raw.get("item_status")),
        item_business_status=_text(raw.get("item_business_status")),
        clean_time=_datetime(raw.get("clean_time")),
    )


_LIST_GROUPS_SQL = """
SELECT g.id AS group_id,
       btrim(g.group_name) AS group_name,
       COUNT(DISTINCT sgs.shop_id) AS shop_count,
       ARRAY_REMOVE(
           ARRAY_AGG(DISTINCT upper(NULLIF(btrim(COALESCE(s.region, sgs.region)), ''))),
           NULL
       ) AS regions
FROM biz_shopee.shopee_shop_group g
JOIN biz_shopee.shopee_shop_group_shop sgs
  ON sgs.group_id = g.id AND (sgs.archived IS NOT TRUE)
LEFT JOIN biz_shopee.api_shop_info s ON s.shop_id = sgs.shop_id
WHERE (g.archived IS NOT TRUE)
  AND NULLIF(btrim(g.group_name), '') IS NOT NULL
  AND (%(all_shops)s OR sgs.shop_id::text = ANY(%(shop_ids)s::text[]))
GROUP BY g.id, btrim(g.group_name)
HAVING COUNT(DISTINCT sgs.shop_id) > 0
ORDER BY btrim(g.group_name) ASC, g.id ASC
"""

_RESOLVE_GROUP_SHOPS_SQL = """
SELECT g.id AS group_id,
       btrim(g.group_name) AS group_name,
       sgs.shop_id,
       COALESCE(
           NULLIF(btrim(s.custom_name), ''),
           NULLIF(btrim(s.shop_name), ''),
           NULLIF(btrim(sgs.shop_name), ''),
           ''
       ) AS shop_name,
       upper(COALESCE(NULLIF(btrim(s.region), ''), NULLIF(btrim(sgs.region), ''), '')) AS region
FROM biz_shopee.shopee_shop_group g
JOIN biz_shopee.shopee_shop_group_shop sgs
  ON sgs.group_id = g.id AND (sgs.archived IS NOT TRUE)
LEFT JOIN biz_shopee.api_shop_info s ON s.shop_id = sgs.shop_id
WHERE g.id = %(group_id)s
  AND (g.archived IS NOT TRUE)
  AND (%(all_shops)s OR sgs.shop_id::text = ANY(%(shop_ids)s::text[]))
  AND (
      NOT %(filter_regions)s
      OR upper(COALESCE(NULLIF(btrim(s.region), ''), NULLIF(btrim(sgs.region), ''), '')) = ANY(%(regions)s::text[])
  )
ORDER BY sgs.shop_id ASC
"""

_VARIANT_QUERY_TEMPLATE = """
SELECT m.shop_id,
       m.item_id,
       m.model_id,
       m.model_sku,
       m.currency,
       m.current_price,
       m.original_price,
       m.has_promotion,
       m.model_status,
       m.stock_quantity,
       m.clean_time,
       b.item_status,
       b.item_business_status
FROM biz_shopee.shopee_model_list m
JOIN biz_shopee.shopee_item_base_info b
  ON b.shop_id = m.shop_id AND b.item_id = m.item_id::text
WHERE m.shop_id = ANY(%(shop_ids)s::bigint[])
  AND (m.archived IS NOT TRUE)
  AND (b.archived IS NOT TRUE)
  AND ({status_condition})
  AND ({sku_condition})
"""


def build_variant_sql(status_scope: str = DEFAULT_STATUS_SCOPE, match_mode: str = DEFAULT_MATCH_MODE) -> str:
    status_key = normalize_status_scope(status_scope)
    match_key = normalize_match_mode(match_mode)
    sku_condition = (
        "m.model_sku ILIKE ANY(%(patterns)s::text[])"
        if match_key == "fuzzy"
        else "lower(btrim(m.model_sku)) = ANY(%(skus_lower)s::text[])"
    )
    return _VARIANT_QUERY_TEMPLATE.format(
        status_condition=_STATUS_SQL_CONDITIONS[status_key],
        sku_condition=sku_condition,
    )


class ErpSkuPromoPriceRepository:
    """Single-connection read-only repository; use as context manager or call ``close``."""

    def __init__(
        self,
        settings: DatabaseSettings,
        connection_factory: Callable[[DatabaseSettings], Any] | None = None,
    ) -> None:
        self._settings = settings
        self._factory = connection_factory or _default_connection_factory
        self._connection: Any = None

    def __enter__(self) -> ErpSkuPromoPriceRepository:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except Exception:  # noqa: BLE001
                pass

    def _connect(self) -> Any:
        if self._connection is None:
            try:
                connection = self._factory(self._settings)
            except Exception as exc:  # noqa: BLE001
                raise classify_database_error(exc, connecting=True) from None
            try:
                connection.autocommit = True
            except Exception:  # noqa: BLE001
                pass
            self._connection = connection
        return self._connection

    def _run_query(self, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        last_error: SkuQueryError | None = None
        for attempt in range(2):
            try:
                connection = self._connect()
                cursor = connection.cursor()
                try:
                    cursor.execute(sql, params)
                    names = [column[0] for column in cursor.description]
                    return [dict(zip(names, record)) for record in cursor.fetchall()]
                finally:
                    try:
                        cursor.close()
                    except Exception:  # noqa: BLE001
                        pass
            except SkuQueryError as exc:
                last_error = exc
            except Exception as exc:  # noqa: BLE001
                last_error = classify_database_error(exc)
            self.close()
            if not last_error.retryable_connection or attempt == 1:
                raise last_error
        raise last_error or SkuQueryError(SkuQueryError.CODE_DATABASE, "ERP 数据库查询失败")

    def list_shop_groups(self, scope: AuthorizedScope) -> list[ShopGroupOption]:
        params = {
            "all_shops": scope.company_wide,
            "shop_ids": [] if scope.company_wide else list(scope.shop_ids),
        }
        records = self._run_query(_LIST_GROUPS_SQL, params)
        result: list[ShopGroupOption] = []
        for raw in records:
            regions_raw = raw.get("regions") or ()
            regions = tuple(sorted({str(r).strip().upper() for r in regions_raw if str(r or "").strip()}))
            result.append(
                ShopGroupOption(
                    group_id=int(raw["group_id"]),
                    group_name=_text(raw["group_name"]),
                    shop_count=int(raw.get("shop_count") or 0),
                    regions=regions,
                )
            )
        return result

    def resolve_group_shops(
        self,
        group_id: int,
        scope: AuthorizedScope,
        countries: Sequence[str] = (),
    ) -> tuple[ShopGroupOption, list[GroupShop]]:
        regions = [str(c).strip().upper() for c in countries if str(c).strip()]
        params = {
            "group_id": int(group_id),
            "all_shops": scope.company_wide,
            "shop_ids": [] if scope.company_wide else list(scope.shop_ids),
            "filter_regions": bool(regions),
            "regions": regions,
        }
        records = self._run_query(_RESOLVE_GROUP_SHOPS_SQL, params)
        if not records:
            raise SkuQueryError(
                SkuQueryError.CODE_CONTRACT,
                "所选店铺组在授权及站点筛选范围内没有有效店铺，请刷新店铺组后重试",
            )
        seen: dict[int, GroupShop] = {}
        group_name = _text(records[0]["group_name"])
        for raw in records:
            sid = int(raw["shop_id"])
            if sid not in seen:
                seen[sid] = GroupShop(
                    shop_id=sid,
                    shop_name=_text(raw.get("shop_name")),
                    region=_text(raw.get("region")),
                )
        shops = list(seen.values())
        found_regions = tuple(sorted({s.region for s in shops if s.region}))
        group = ShopGroupOption(
            group_id=int(group_id),
            group_name=group_name,
            shop_count=len(shops),
            regions=found_regions,
        )
        return group, shops

    def query_variants_batch(
        self,
        shops: Sequence[GroupShop],
        skus: Sequence[str],
        *,
        status_scope: str = DEFAULT_STATUS_SCOPE,
        match_mode: str = DEFAULT_MATCH_MODE,
    ) -> list[PromoVariantRow]:
        if not shops or not skus:
            return []
        match_key = normalize_match_mode(match_mode)
        sql = build_variant_sql(status_scope=status_scope, match_mode=match_key)
        shop_map = {shop.shop_id: shop for shop in shops}
        params: dict[str, Any] = {"shop_ids": list(shop_map.keys())}
        if match_key == "fuzzy":
            params["patterns"] = [f"%{escape_like_pattern(sku)}%" for sku in skus]
        else:
            params["skus_lower"] = [sku.strip().lower() for sku in skus]
        records = self._run_query(sql, params)
        try:
            return [_variant_from_mapping(record, shop_map) for record in records]
        except (KeyError, TypeError, ValueError):
            raise SkuQueryError(SkuQueryError.CODE_CONTRACT, "ERP 变体促销价返回结构异常，已停止") from None
