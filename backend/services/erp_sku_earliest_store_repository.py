# ruff: noqa: S110
"""Read-only PostgreSQL access for "SKU -> TOP1 store" (by create_time, views, or sales).

Design notes (see docs/ERP_SKU创建时间第一店铺开发说明.md):

* Only the four base tables are read (`shopee_model_list`, `shopee_item_base_info`,
  `shopee_item_extra_info`, `api_shop_info`); no wide table, no writes, no DDL.
* Every statement runs in a read-only autocommit session with explicit timeouts.
* TLS is decided by configuration (``ERP_SKU_DB_SSLMODE``); a failed TLS
  handshake is never silently downgraded.
* Errors are reduced to a safe code, a business message and the SQLSTATE.
  Raw driver text (which can echo hosts, users or SQL) is never propagated.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

QUERY_CONTRACT = "erp-sku-top1-store-v5"
ONLINE_LINK_QUERY_CONTRACT = "erp-sku-online-link-count-v1"
DEFAULT_METRIC = "create_time"
ONLINE_LINK_METRIC = "online_link_count"
VALID_METRICS = ("create_time", "views", "sales", ONLINE_LINK_METRIC)
DEFAULT_MATCH_MODE = "exact_with_parent"
VALID_MATCH_MODES = ("exact_with_parent", "contains", "exact_model_only")
STATUS_SCOPE = "fallback:normal_sold_out>unlist>seller_delete>reviewing>shopee_delete"
ONLINE_LINK_STATUS_SCOPE = "online:normal_sold_out_unarchived"
ALLOWED_ITEM_STATUSES = (
    "NORMAL",
    "SOLD_OUT",
    "UNLIST",
    "SELLER_DELETE",
    "REVIEWING",
    "SHOPEE_DELETE",
)
ITEM_STATUS_LABELS: dict[str, str] = {
    "NORMAL": "正常",
    "SOLD_OUT": "已售完",
    "UNLIST": "已下架",
    "SELLER_DELETE": "卖家删除",
    "REVIEWING": "审核中",
    "SHOPEE_DELETE": "平台删除",
    "BANNED": "已封禁",
}
FALLBACK_ITEM_STATUSES = frozenset({"UNLIST", "SELLER_DELETE", "REVIEWING", "SHOPEE_DELETE"})
APPLICATION_NAME = "hqyl_shopee_sku_earliest_store"
ENV_PREFIX = "ERP_SKU_DB_"
ALLOWED_SSL_MODES = frozenset({"require", "verify-ca", "verify-full", "disable"})

BUILTIN_AUTHORIZED_SHOPS = "*"

_METRIC_SQL_PARTS: dict[str, dict[str, str]] = {
    "create_time": {
        "metric_issue": "i.create_time IS NULL OR NOT isfinite(i.create_time)",
        "rank_order": "rank_time ASC NULLS LAST",
        "tie_col": "rank_time",
    },
    "views": {
        "metric_issue": "x.item_id IS NULL OR x.views IS NULL OR x.views < 0",
        "rank_order": "item_views DESC NULLS LAST",
        "tie_col": "item_views",
    },
    "sales": {
        "metric_issue": "x.item_id IS NULL OR x.sale IS NULL OR x.sale < 0",
        "rank_order": "item_sale DESC NULLS LAST",
        "tie_col": "item_sale",
    },
}

_MATCH_MODE_SQL_PARTS: dict[str, str] = {
    "exact_with_parent": """requested AS (
    SELECT DISTINCT unnest(%(skus)s::text[]) AS input_sku
), raw_candidates AS (
    SELECT q.input_sku, m.model_sku AS matched_sku,
           m.shop_id, m.item_id::text AS item_id, m.model_id,
           b.create_time,
           COALESCE(NULLIF(upper(btrim(b.item_business_status)), ''),
                    NULLIF(upper(btrim(b.item_status)), '')) AS item_status,
           b.has_model,
           b.archived AS item_archived, m.archived AS model_archived,
           b.clean_time AS base_clean_time, m.clean_time AS model_clean_time,
           (b.item_id IS NOT NULL) AS base_found,
           'model_sku'::text AS match_source, 0 AS source_priority
    FROM requested q
    JOIN biz_shopee.shopee_model_list m ON m.model_sku = q.input_sku
    LEFT JOIN biz_shopee.shopee_item_base_info b
      ON b.shop_id = m.shop_id AND b.item_id = m.item_id::text
    UNION ALL
    SELECT q.input_sku, b.item_sku,
           b.shop_id, b.item_id, 0::bigint,
           b.create_time,
           COALESCE(NULLIF(upper(btrim(b.item_business_status)), ''),
                    NULLIF(upper(btrim(b.item_status)), '')) AS item_status,
           b.has_model,
           b.archived, NULL::boolean,
           b.clean_time, NULL::timestamp, TRUE,
           CASE WHEN b.has_model IS FALSE THEN 'item_sku_no_model'
                ELSE 'parent_sku' END, 1
    FROM requested q
    JOIN biz_shopee.shopee_item_base_info b ON b.item_sku = q.input_sku
)""",
    "contains": """requested AS (
    SELECT input_sku, pattern
    FROM unnest(%(skus)s::text[], %(patterns)s::text[]) AS t(input_sku, pattern)
), model_hits AS MATERIALIZED (
    SELECT m.model_sku, m.shop_id, m.item_id, m.model_id, m.archived, m.clean_time
    FROM biz_shopee.shopee_model_list m
    WHERE m.model_sku ILIKE ANY(%(patterns)s::text[])
), base_hits AS MATERIALIZED (
    SELECT b.item_sku, b.shop_id, b.item_id, b.create_time, b.item_status, b.item_business_status,
           b.has_model, b.archived, b.clean_time
    FROM biz_shopee.shopee_item_base_info b
    WHERE b.item_sku ILIKE ANY(%(patterns)s::text[])
), raw_candidates AS (
    SELECT q.input_sku, m.model_sku AS matched_sku,
           m.shop_id, m.item_id::text AS item_id, m.model_id,
           b.create_time,
           COALESCE(NULLIF(upper(btrim(b.item_business_status)), ''),
                    NULLIF(upper(btrim(b.item_status)), '')) AS item_status,
           b.has_model,
           b.archived AS item_archived, m.archived AS model_archived,
           b.clean_time AS base_clean_time, m.clean_time AS model_clean_time,
           (b.item_id IS NOT NULL) AS base_found,
           CASE WHEN m.model_sku = q.input_sku THEN 'model_sku'
                ELSE 'model_sku_contains' END AS match_source,
           CASE WHEN m.model_sku = q.input_sku THEN 0 ELSE 2 END AS source_priority
    FROM requested q
    JOIN model_hits m ON m.model_sku ILIKE q.pattern
    LEFT JOIN biz_shopee.shopee_item_base_info b
      ON b.shop_id = m.shop_id AND b.item_id = m.item_id::text
    UNION ALL
    SELECT q.input_sku, b.item_sku,
           b.shop_id, b.item_id, 0::bigint,
           b.create_time,
           COALESCE(NULLIF(upper(btrim(b.item_business_status)), ''),
                    NULLIF(upper(btrim(b.item_status)), '')) AS item_status,
           b.has_model,
           b.archived, NULL::boolean,
           b.clean_time, NULL::timestamp, TRUE,
           CASE WHEN b.item_sku = q.input_sku AND b.has_model IS FALSE THEN 'item_sku_no_model'
                WHEN b.item_sku = q.input_sku THEN 'parent_sku'
                WHEN b.has_model IS FALSE THEN 'item_sku_no_model_contains'
                ELSE 'parent_sku_contains' END,
           CASE WHEN b.item_sku = q.input_sku THEN 1 ELSE 3 END
    FROM requested q
    JOIN base_hits b ON b.item_sku ILIKE q.pattern
)""",
    "exact_model_only": """requested AS (
    SELECT DISTINCT unnest(%(skus)s::text[]) AS input_sku
), raw_candidates AS (
    SELECT q.input_sku, m.model_sku AS matched_sku,
           m.shop_id, m.item_id::text AS item_id, m.model_id,
           b.create_time,
           COALESCE(NULLIF(upper(btrim(b.item_business_status)), ''),
                    NULLIF(upper(btrim(b.item_status)), '')) AS item_status,
           b.has_model,
           b.archived AS item_archived, m.archived AS model_archived,
           b.clean_time AS base_clean_time, m.clean_time AS model_clean_time,
           (b.item_id IS NOT NULL) AS base_found,
           'model_sku'::text AS match_source, 0 AS source_priority
    FROM requested q
    JOIN biz_shopee.shopee_model_list m ON m.model_sku = q.input_sku
    LEFT JOIN biz_shopee.shopee_item_base_info b
      ON b.shop_id = m.shop_id AND b.item_id = m.item_id::text
    UNION ALL
    SELECT q.input_sku, b.item_sku,
           b.shop_id, b.item_id, 0::bigint,
           b.create_time,
           COALESCE(NULLIF(upper(btrim(b.item_business_status)), ''),
                    NULLIF(upper(btrim(b.item_status)), '')) AS item_status,
           b.has_model,
           b.archived, NULL::boolean,
           b.clean_time, NULL::timestamp, TRUE,
           CASE WHEN b.has_model IS FALSE THEN 'item_sku_no_model'
                ELSE 'unknown_model_flag' END, 1
    FROM requested q
    JOIN biz_shopee.shopee_item_base_info b ON b.item_sku = q.input_sku
    WHERE b.has_model IS NOT TRUE
)""",
}

_SQL_TEMPLATE = """
WITH {candidate_cte}, items AS (
    SELECT DISTINCT ON (input_sku, shop_id, item_id) *
    FROM raw_candidates
    ORDER BY input_sku, shop_id, item_id, source_priority, model_id
), enriched AS (
    SELECT i.*, s.region,
           COALESCE(NULLIF(btrim(s.custom_name), ''),
                    NULLIF(btrim(s.shop_name), '')) AS shop_name,
           CASE WHEN i.create_time IS NOT NULL AND isfinite(i.create_time)
                THEN i.create_time END AS rank_time,
           x.views AS item_views,
           x.sale AS item_sale,
           x.clean_time AS extra_clean_time,
           CASE
               WHEN i.item_status IN ('NORMAL', 'SOLD_OUT') THEN 1
               WHEN i.item_status = 'UNLIST' THEN 2
               WHEN i.item_status = 'SELLER_DELETE' THEN 3
               WHEN i.item_status = 'REVIEWING' THEN 4
               WHEN i.item_status = 'SHOPEE_DELETE' THEN 5
               ELSE NULL
           END AS status_priority,
           (NOT i.base_found
            OR ({metric_issue})
            OR i.match_source = 'unknown_model_flag'
            OR s.shop_id IS NULL
            OR COALESCE(NULLIF(btrim(s.custom_name), ''),
                        NULLIF(btrim(s.shop_name), '')) IS NULL) AS data_issue
    FROM items i
    LEFT JOIN biz_shopee.shopee_item_extra_info x
      ON x.shop_id = i.shop_id AND x.item_id = i.item_id
    LEFT JOIN biz_shopee.api_shop_info s ON s.shop_id = i.shop_id
    WHERE (%(all_shops)s OR i.shop_id::text = ANY(%(shop_ids)s::text[]))
      AND (NOT %(filter_regions)s OR upper(btrim(s.region)) = ANY(%(regions)s::text[]))
      AND (NOT i.base_found OR i.item_status IN ('NORMAL', 'SOLD_OUT', 'UNLIST', 'SELLER_DELETE', 'REVIEWING', 'SHOPEE_DELETE'))
), tier_scoped AS (
    SELECT e.*,
           count(*) FILTER (WHERE data_issue)
             OVER (PARTITION BY input_sku) AS data_issue_count,
           min(status_priority) FILTER (WHERE NOT data_issue)
             OVER (PARTITION BY input_sku) AS winning_priority,
           min(status_priority)
             OVER (PARTITION BY input_sku) AS fallback_priority
    FROM enriched e
), active_tier AS (
    SELECT *
    FROM tier_scoped
    WHERE (winning_priority IS NOT NULL AND NOT data_issue AND status_priority = winning_priority)
       OR (winning_priority IS NULL AND status_priority IS NOT DISTINCT FROM fallback_priority)
), annotated AS (
    SELECT a.*,
           count(*) OVER (PARTITION BY input_sku) AS matched_item_count,
           row_number() OVER (
             PARTITION BY input_sku, shop_id
             ORDER BY data_issue ASC, {rank_order}, item_id, model_id
           ) AS shop_rn
    FROM active_tier a
), shop_best AS (
    SELECT * FROM annotated WHERE shop_rn = 1
), ranked AS (
    SELECT sb.*,
           count(*) FILTER (WHERE NOT data_issue) OVER (PARTITION BY input_sku) AS matched_shop_count,
           count(*) FILTER (WHERE NOT data_issue) OVER (PARTITION BY input_sku, {tie_col}) AS tied_shop_count,
           row_number() OVER (
             PARTITION BY input_sku
             ORDER BY data_issue ASC, {rank_order}, shop_id, item_id, model_id
           ) AS overall_rn
    FROM shop_best sb
)
SELECT q.input_sku,
       CASE WHEN r.input_sku IS NULL THEN 'NOT_FOUND'
            WHEN r.data_issue THEN 'INCOMPLETE_DATA'
            ELSE 'MATCHED' END AS result_status,
       r.shop_id::text AS candidate_shop_id, r.shop_name AS candidate_shop_name,
       r.region, r.item_id, r.model_id::text AS model_id, r.matched_sku,
       r.rank_time AS candidate_create_time, r.item_status,
       r.item_archived, r.model_archived, r.match_source,
       COALESCE(r.matched_item_count, 0) AS matched_item_count,
       COALESCE(r.matched_shop_count, 0) AS matched_shop_count,
       COALESCE(r.data_issue_count, 0) AS data_issue_count,
       CASE WHEN NOT COALESCE(r.data_issue, TRUE) AND r.{tie_col} IS NOT NULL THEN r.tied_shop_count ELSE 0 END AS tied_shop_count,
       r.base_clean_time, r.model_clean_time,
       r.item_views, r.item_sale, r.extra_clean_time,
       ties.tied_shop_ids, ties.tied_shop_names
FROM requested q
LEFT JOIN ranked r ON r.input_sku = q.input_sku AND r.overall_rn = 1
LEFT JOIN LATERAL (
    SELECT array_agg(t.shop_id::text ORDER BY t.shop_id, t.item_id) AS tied_shop_ids,
           array_agg(COALESCE(t.shop_name, '') ORDER BY t.shop_id, t.item_id) AS tied_shop_names
    FROM ranked t
    WHERE NOT COALESCE(r.data_issue, TRUE) AND r.{tie_col} IS NOT NULL
      AND NOT t.data_issue AND t.input_sku = r.input_sku AND t.{tie_col} = r.{tie_col}
) ties ON TRUE
ORDER BY q.input_sku
"""


_ONLINE_LINK_COUNT_SQL_TEMPLATE = """
WITH {candidate_cte}, active_candidates AS (
    SELECT *
    FROM raw_candidates
    WHERE base_found
      AND item_archived IS NOT TRUE
      AND model_archived IS NOT TRUE
      AND item_status IN ('NORMAL', 'SOLD_OUT')
), items AS (
    SELECT DISTINCT ON (input_sku, shop_id, item_id) *
    FROM active_candidates
    ORDER BY input_sku, shop_id, item_id, source_priority, model_id
), scoped AS (
    SELECT i.*,
           upper(btrim(s.region)) AS shop_region
    FROM items i
    JOIN biz_shopee.api_shop_info s ON s.shop_id = i.shop_id
    WHERE (%(all_shops)s OR i.shop_id::text = ANY(%(shop_ids)s::text[]))
      AND (NOT %(filter_regions)s OR upper(btrim(s.region)) = ANY(%(regions)s::text[]))
      AND s.archived IS NOT TRUE
), aggregated AS (
    SELECT input_sku,
           count(*) FILTER (WHERE item_status = 'NORMAL')::bigint AS normal_link_count,
           count(*) FILTER (WHERE item_status = 'SOLD_OUT')::bigint AS sold_out_link_count,
           count(*)::bigint AS online_link_count,
           count(DISTINCT shop_id)::bigint AS matched_shop_count,
           string_agg(DISTINCT NULLIF(shop_region, ''), ',' ORDER BY NULLIF(shop_region, '')) AS regions_text,
           max(base_clean_time) AS base_clean_time,
           max(model_clean_time) AS model_clean_time
    FROM scoped
    GROUP BY input_sku
)
SELECT q.input_sku,
       CASE WHEN COALESCE(a.online_link_count, 0) > 0 THEN 'MATCHED' ELSE 'NOT_FOUND' END AS result_status,
       ''::text AS candidate_shop_id,
       ''::text AS candidate_shop_name,
       COALESCE(a.regions_text, '') AS region,
       ''::text AS item_id,
       ''::text AS model_id,
       ''::text AS matched_sku,
       NULL::timestamp AS candidate_create_time,
       ''::text AS item_status,
       NULL::boolean AS item_archived,
       NULL::boolean AS model_archived,
       ''::text AS match_source,
       COALESCE(a.online_link_count, 0) AS matched_item_count,
       COALESCE(a.matched_shop_count, 0) AS matched_shop_count,
       0::bigint AS data_issue_count,
       0::bigint AS tied_shop_count,
       a.base_clean_time,
       a.model_clean_time,
       NULL::bigint AS item_views,
       NULL::bigint AS item_sale,
       NULL::timestamp AS extra_clean_time,
       NULL::text[] AS tied_shop_ids,
       NULL::text[] AS tied_shop_names,
       COALESCE(a.normal_link_count, 0) AS normal_link_count,
       COALESCE(a.sold_out_link_count, 0) AS sold_out_link_count,
       COALESCE(a.online_link_count, 0) AS online_link_count
FROM requested q
LEFT JOIN aggregated a ON a.input_sku = q.input_sku
ORDER BY q.input_sku
"""


def normalize_metric(metric: Any) -> str:
    value = str(metric or "").strip().lower()
    if not value:
        return DEFAULT_METRIC
    if value not in VALID_METRICS:
        raise ValueError("请选择有效的查询维度（创建时间、浏览量、销量或在线链接数量）")
    return value


def normalize_match_mode(match_mode: Any) -> str:
    value = str(match_mode or "").strip().lower()
    if not value:
        return DEFAULT_MATCH_MODE
    if value not in VALID_MATCH_MODES:
        raise ValueError("请选择有效的 SKU 匹配方式（精确匹配含主SKU、包含匹配或仅变体精确匹配）")
    return value


def escape_like_pattern(value: str) -> str:
    """Escape SQL LIKE/ILIKE wildcard characters using backslash."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def sql_for_metric(metric: str = DEFAULT_METRIC, match_mode: str = DEFAULT_MATCH_MODE) -> str:
    key = normalize_metric(metric)
    mode = normalize_match_mode(match_mode)
    if key == ONLINE_LINK_METRIC:
        return _ONLINE_LINK_COUNT_SQL_TEMPLATE.format(candidate_cte=_MATCH_MODE_SQL_PARTS[mode])
    return _SQL_TEMPLATE.format(candidate_cte=_MATCH_MODE_SQL_PARTS[mode], **_METRIC_SQL_PARTS[key])


CORE_SQL = sql_for_metric(DEFAULT_METRIC, DEFAULT_MATCH_MODE)


class SkuQueryError(RuntimeError):
    """Sanitised failure. ``code`` is one of the CODE_* constants below."""

    CODE_CONFIG = "config"
    CODE_AUTH = "auth"
    CODE_CONNECTION = "connection"
    CODE_TIMEOUT = "timeout"
    CODE_SQL = "sql"
    CODE_DATABASE = "database"
    CODE_CONTRACT = "contract"

    def __init__(self, code: str, message: str, sqlstate: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.sqlstate = sqlstate

    @property
    def retryable_connection(self) -> bool:
        return self.code == self.CODE_CONNECTION

    @property
    def fatal(self) -> bool:
        """Errors for which later batches cannot succeed either."""
        return self.code in {self.CODE_CONFIG, self.CODE_AUTH, self.CODE_SQL, self.CODE_CONTRACT}


@dataclass(frozen=True)
class DatabaseSettings:
    host: str
    database: str
    username: str
    password: str = field(repr=False)
    port: int = 5432
    sslmode: str = "require"
    connect_timeout_seconds: int = 10
    statement_timeout_ms: int = 15000
    lock_timeout_ms: int = 1000
    idle_in_transaction_timeout_ms: int = 10000

    def __repr__(self) -> str:  # never print host/user/secret
        return f"DatabaseSettings(database={self.database!r}, sslmode={self.sslmode!r}, <redacted>)"

    @classmethod
    def from_mapping(cls, values: Mapping[str, str]) -> DatabaseSettings:
        def pick(name: str) -> str:
            return str(values.get(ENV_PREFIX + name) or "").strip()

        has_env_override = any(
            ENV_PREFIX + name in values
            for name in ("HOST", "PORT", "DATABASE", "USERNAME", "PASSWORD", "SSLMODE")
        )
        if not has_env_override:
            builtin = builtin_database_settings()
            if builtin is None:
                raise SkuQueryError(SkuQueryError.CODE_CONFIG, "未配置 ERP 只读数据库连接，请安装包含授权连接配置的版本或联系管理员配置 ERP_SKU_DB_*。")
            return builtin

        missing = [name for name in ("HOST", "DATABASE", "USERNAME", "PASSWORD") if not pick(name)]
        if missing:
            raise SkuQueryError(
                SkuQueryError.CODE_CONFIG,
                "未配置 ERP 只读数据库连接，请联系管理员配置 " + "、".join(ENV_PREFIX + name for name in missing),
            )
        port_text = pick("PORT") or "5432"
        if not port_text.isdigit() or not 0 < int(port_text) < 65536:
            raise SkuQueryError(SkuQueryError.CODE_CONFIG, "ERP 数据库端口配置无效")
        host = pick("HOST")
        database = pick("DATABASE")
        sslmode = (pick("SSLMODE") or "require").lower()
        if sslmode not in ALLOWED_SSL_MODES:
            raise SkuQueryError(SkuQueryError.CODE_CONFIG, "ERP 数据库 SSL 模式配置无效")
        return cls(host=host, database=database, username=pick("USERNAME"),
                   password=str(values.get(ENV_PREFIX + "PASSWORD") or ""), port=int(port_text), sslmode=sslmode)

    @classmethod
    def from_environment(cls) -> DatabaseSettings:
        return cls.from_mapping(os.environ)


def builtin_database_settings(path: Path | None = None) -> DatabaseSettings | None:
    """Load a private release resource; public source contains no connection values."""
    source = path if path is not None else Path(__file__).resolve().parents[1] / "resources" / "erp_sku_database.json"
    try:
        values = json.loads(source.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, ValueError):
        raise SkuQueryError(SkuQueryError.CODE_CONFIG, "安装包内置 ERP 连接配置无效，请重新安装已校验的版本。") from None
    required = {"host", "database", "username", "password"}
    if (not isinstance(values, dict) or not required.issubset(values)
            or set(values) - required - {"port", "sslmode"}
            or any(not isinstance(v, str) and not (k == "port" and type(v) is int) for k, v in values.items())):
        raise SkuQueryError(SkuQueryError.CODE_CONFIG, "安装包内置 ERP 连接配置无效，请重新安装已校验的版本。")
    return DatabaseSettings.from_mapping({ENV_PREFIX + key.upper(): str(value) for key, value in values.items()})


@dataclass(frozen=True)
class AuthorizedScope:
    """Trusted store/site boundary applied *before* ranking.

    ``company_wide`` must be granted explicitly; an empty scope fails closed.
    """

    company_wide: bool = False
    shop_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.company_wide and not self.shop_ids:
            raise SkuQueryError(SkuQueryError.CODE_CONFIG, "未取得可信的店铺授权范围，已拒绝查询")

    @property
    def digest_text(self) -> str:
        return "*" if self.company_wide else ",".join(sorted(self.shop_ids))

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> AuthorizedScope:
        mapping = environ if environ is not None else os.environ
        if "ERP_SKU_AUTHORIZED_SHOPS" not in mapping:
            text = BUILTIN_AUTHORIZED_SHOPS
        else:
            text = str(mapping.get("ERP_SKU_AUTHORIZED_SHOPS") or "").strip()
        if text == "*":
            return cls(company_wide=True)
        shops = tuple(dict.fromkeys(part for part in re.split(r"[\s,;，；]+", text) if part))
        if not shops or not all(part.isdigit() for part in shops):
            raise SkuQueryError(
                SkuQueryError.CODE_CONFIG,
                "未配置店铺授权范围 ERP_SKU_AUTHORIZED_SHOPS（* 表示公司级，或填写授权 Shop ID），已拒绝查询",
            )
        return cls(shop_ids=shops)


@dataclass(frozen=True)
class QuerySpec:
    skus: tuple[str, ...]
    scope: AuthorizedScope
    shop_ids: tuple[str, ...] = ()   # user filter; intersected with the scope
    countries: tuple[str, ...] = ()  # user filter on api_shop_info.region
    metric: str = DEFAULT_METRIC
    match_mode: str = DEFAULT_MATCH_MODE

    def effective_shop_filter(self) -> tuple[bool, list[str]]:
        """Return (all_shops, shop_ids) after intersecting user filter with the authorised scope."""
        if self.scope.company_wide:
            return (not self.shop_ids), list(self.shop_ids)
        allowed = set(self.scope.shop_ids)
        chosen = [shop for shop in self.shop_ids if shop in allowed] if self.shop_ids else sorted(allowed)
        return False, chosen


@dataclass(frozen=True)
class CandidateRow:
    input_sku: str
    result_status: str
    candidate_shop_id: str
    candidate_shop_name: str
    region: str
    item_id: str
    model_id: str
    matched_sku: str
    candidate_create_time: datetime | None
    item_status: str
    item_archived: bool | None
    model_archived: bool | None
    match_source: str
    matched_item_count: int
    matched_shop_count: int
    data_issue_count: int
    tied_shop_count: int
    base_clean_time: datetime | None
    model_clean_time: datetime | None
    tied_shop_ids: tuple[str, ...]
    tied_shop_names: tuple[str, ...]
    item_views: int | None = None
    item_sale: int | None = None
    extra_clean_time: datetime | None = None
    normal_link_count: int = 0
    sold_out_link_count: int = 0
    online_link_count: int = 0


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _optional_bool(value: Any) -> bool | None:
    return None if value is None else bool(value)


def _optional_int(value: Any) -> int | None:
    return None if value is None else int(value)


def _datetime(value: Any) -> datetime | None:
    return value if isinstance(value, datetime) else None


def _row_from_mapping(raw: Mapping[str, Any]) -> CandidateRow:
    return CandidateRow(
        input_sku=_text(raw["input_sku"]), result_status=_text(raw["result_status"]),
        candidate_shop_id=_text(raw.get("candidate_shop_id")), candidate_shop_name=_text(raw.get("candidate_shop_name")),
        region=_text(raw.get("region")), item_id=_text(raw.get("item_id")), model_id=_text(raw.get("model_id")),
        matched_sku=_text(raw.get("matched_sku")), candidate_create_time=_datetime(raw.get("candidate_create_time")),
        item_status=_text(raw.get("item_status")), item_archived=_optional_bool(raw.get("item_archived")),
        model_archived=_optional_bool(raw.get("model_archived")), match_source=_text(raw.get("match_source")),
        matched_item_count=int(raw.get("matched_item_count") or 0),
        matched_shop_count=int(raw.get("matched_shop_count") or 0),
        data_issue_count=int(raw.get("data_issue_count") or 0), tied_shop_count=int(raw.get("tied_shop_count") or 0),
        base_clean_time=_datetime(raw.get("base_clean_time")), model_clean_time=_datetime(raw.get("model_clean_time")),
        tied_shop_ids=tuple(_text(item) for item in (raw.get("tied_shop_ids") or ())),
        tied_shop_names=tuple(_text(item) for item in (raw.get("tied_shop_names") or ())),
        item_views=_optional_int(raw.get("item_views")),
        item_sale=_optional_int(raw.get("item_sale")),
        extra_clean_time=_datetime(raw.get("extra_clean_time")),
        normal_link_count=int(raw.get("normal_link_count") or 0),
        sold_out_link_count=int(raw.get("sold_out_link_count") or 0),
        online_link_count=int(raw.get("online_link_count") or 0),
    )


def classify_database_error(exc: BaseException, *, connecting: bool = False) -> SkuQueryError:
    """Map a driver exception to a sanitised ``SkuQueryError`` without leaking its text."""
    if isinstance(exc, SkuQueryError):
        return exc
    sqlstate = _text(getattr(exc, "pgcode", ""))
    name = type(exc).__name__
    lowered = _text(exc).casefold()
    if sqlstate in {"57014", "55P03"}:
        return SkuQueryError(SkuQueryError.CODE_TIMEOUT, "ERP 数据库查询超时，已记为查询失败，不代表未找到", sqlstate)
    if sqlstate.startswith("28") or sqlstate == "42501" or (
            connecting and ("authentication failed" in lowered or "password" in lowered and "fail" in lowered)):
        return SkuQueryError(SkuQueryError.CODE_AUTH, "ERP 数据库认证或权限失败，请联系管理员检查只读账号", sqlstate)
    if sqlstate.startswith(("42", "22")):
        return SkuQueryError(SkuQueryError.CODE_SQL, "ERP 数据库查询结构或参数错误，请联系开发人员", sqlstate)
    if (sqlstate.startswith("08") or sqlstate in {"57P01", "57P02", "57P03"}
            or isinstance(exc, (OSError, ConnectionError)) or name in {"OperationalError", "InterfaceError"}):
        return SkuQueryError(SkuQueryError.CODE_CONNECTION,
                             "无法连接或中断连接 ERP 数据库，请检查网络、TLS 与连接配置", sqlstate)
    return SkuQueryError(SkuQueryError.CODE_DATABASE, "ERP 数据库查询失败，请稍后重试", sqlstate)


def _default_connection_factory(settings: DatabaseSettings) -> Any:
    import psycopg2  # imported lazily so unit tests never need a database driver

    options = " ".join((
        "-c default_transaction_read_only=on",
        f"-c statement_timeout={int(settings.statement_timeout_ms)}",
        f"-c lock_timeout={int(settings.lock_timeout_ms)}",
        f"-c idle_in_transaction_session_timeout={int(settings.idle_in_transaction_timeout_ms)}",
        "-c TimeZone=Asia/Shanghai",
    ))
    return psycopg2.connect(
        host=settings.host, port=settings.port, dbname=settings.database, user=settings.username,
        password=settings.password, sslmode=settings.sslmode, connect_timeout=settings.connect_timeout_seconds,
        application_name=APPLICATION_NAME, options=options,
    )


class ErpSkuRepository:
    """Single-connection repository; always use as a context manager or call ``close``."""

    def __init__(self, settings: DatabaseSettings,
                 connection_factory: Callable[[DatabaseSettings], Any] | None = None) -> None:
        self._settings = settings
        self._factory = connection_factory or _default_connection_factory
        self._connection: Any = None

    def __enter__(self):
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except Exception:  # noqa: BLE001 - cleanup must never mask the real outcome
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

    def _execute(self, spec: QuerySpec) -> list[dict[str, Any]]:
        all_shops, shop_ids = spec.effective_shop_filter()
        regions = [country.strip().upper() for country in spec.countries if country.strip()]
        mode = normalize_match_mode(spec.match_mode)
        unique_skus = list(dict.fromkeys(spec.skus))
        params: dict[str, Any] = {
            "skus": unique_skus, "all_shops": all_shops, "shop_ids": shop_ids,
            "filter_regions": bool(regions), "regions": regions,
        }
        if mode == "contains":
            params["patterns"] = [f"%{escape_like_pattern(sku)}%" for sku in unique_skus]
        sql = sql_for_metric(spec.metric, mode)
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

    def query_batch(self, spec: QuerySpec) -> list[CandidateRow]:
        """Return exactly one row per distinct input SKU, or raise ``SkuQueryError``."""
        if not spec.skus:
            return []
        if (not spec.scope.company_wide and not spec.effective_shop_filter()[1]):
            raise SkuQueryError(SkuQueryError.CODE_CONFIG, "所选店铺不在授权范围内，已拒绝查询")
        last_error: SkuQueryError | None = None
        for attempt in range(2):  # one controlled reconnect for recoverable read failures
            try:
                records = self._execute(spec)
                break
            except SkuQueryError as exc:
                last_error = exc
            except Exception as exc:  # noqa: BLE001
                last_error = classify_database_error(exc)
            self.close()
            if not last_error.retryable_connection or attempt == 1:
                raise last_error
        else:  # pragma: no cover - loop always breaks or raises
            raise last_error or SkuQueryError(SkuQueryError.CODE_DATABASE, "ERP 数据库查询失败")
        try:
            rows = [_row_from_mapping(record) for record in records]
        except (KeyError, TypeError, ValueError):
            raise SkuQueryError(SkuQueryError.CODE_CONTRACT, "ERP 查询返回结构异常，已停止") from None
        expected = set(spec.skus)
        returned = [row.input_sku for row in rows]
        if len(returned) != len(set(returned)) or set(returned) != expected:
            raise SkuQueryError(SkuQueryError.CODE_CONTRACT, "ERP 查询结果与输入 SKU 不一致，已停止")
        return rows


def chunked(values: Sequence[str], size: int) -> Iterable[tuple[str, ...]]:
    for start in range(0, len(values), size):
        yield tuple(values[start:start + size])
