"""Connection settings shared by Shopee recharge controls and store synchronization."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
from contextlib import closing
from pathlib import Path

import psycopg2
from psycopg2 import sql
from psycopg2.extras import execute_values


MISSING_PASSWORD = "广告充值数据库连接配置不完整，请更新至包含内置配置的最新安装包或联系管理员。"
GUARD_TABLES = (
    "tbl_fin_ads_recharge_ip_whitelist", "tbl_fin_ads_recharge_site_quota",
    "tbl_fin_ads_recharge_run_log", "tbl_fin_ads_recharge_store_log", "tbl_fin_ads_shop_browser",
    "tbl_fin_ads_recharge_cutover", "tbl_fin_ads_recharge_site_settings",
)
RETIRED_HOSTS = {"rpa.whhqyl.com.cn", "47.112.20.68"}
BUILTIN_CONNECTION_PATH = Path(__file__).with_name("resources") / "ads_database.json"
CONNECTION_FIELDS = {"host", "port", "dbname", "user", "password", "sslmode", "sslrootcert"}
_PROXY_TUN_NETWORK = ipaddress.IPv4Network("198.18.0.0/15")


def builtin_connection_settings(path: Path | None = None) -> dict:
    """Read the connection injected into an authorized release at build time."""
    source = path if path is not None else BUILTIN_CONNECTION_PATH
    try:
        settings = json.loads(source.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, ValueError):
        raise ValueError("安装包内置的广告充值连接配置无效，请重新安装已校验的版本。") from None
    if (not isinstance(settings, dict) or set(settings) - CONNECTION_FIELDS - {"private_network"}
            or any(not isinstance(value, str) for key, value in settings.items() if key != "private_network")
            or not all(settings.get(key, "").strip() for key in ("host", "dbname", "user", "password"))
            or settings["dbname"] != "hrms"
            or ("private_network" in settings and type(settings["private_network"]) is not bool)):
        raise ValueError("安装包内置的广告充值连接配置无效，请重新安装已校验的版本。")
    return settings


def direct_connection_settings() -> dict[str, str]:
    value = os.getenv("HQYL_GUARD_DATABASE_URL", "").strip()
    if not value:
        return {}
    try:
        settings = psycopg2.extensions.parse_dsn(value)
    except psycopg2.Error:
        raise ValueError("广告充值数据库连接地址格式无效，请检查本机连接设置。") from None
    if set(settings) - CONNECTION_FIELDS or not all(settings.get(k) for k in ("host", "user", "password")):
        raise ValueError("广告充值数据库连接须包含主机、充值账号和密码。")
    return settings


def resolve_password(guard: bool = True) -> str:
    for name in ("HQYL_GUARD_DB_PASSWORD", "PGPASSWORD"):
        if os.getenv(name):
            return os.environ[name]
    raise ValueError(MISSING_PASSWORD)


def connection_parameters(password: str | None = None) -> dict:
    settings = direct_connection_settings()
    builtin = False
    explicit_environment = any(
        value for key, value in os.environ.items()
        if key.startswith("HQYL_GUARD_DB_") or key == "PGPASSWORD"
    )
    if not settings and not explicit_environment and password is None:
        settings = builtin_connection_settings()
        builtin = bool(settings)
    if settings:
        host = settings["host"].strip()
        database = settings.get("dbname", "hrms").strip()
        user = settings["user"].strip()
        password = settings["password"]
    else:
        host = os.getenv("HQYL_GUARD_DB_HOST", "").strip()
        database = os.getenv("HQYL_GUARD_DB_NAME", "hrms").strip()
        user = os.getenv("HQYL_GUARD_DB_USER", "").strip()
        if password is None:
            password = resolve_password()
    if not all((host, database, user, password)):
        raise ValueError(MISSING_PASSWORD)
    if any(part.strip().casefold().rstrip(".") in RETIRED_HOSTS for part in host.split(",")):
        raise ValueError("广告充值仍配置为旧数据库，请联系管理员设置新库地址。")
    if database != "hrms":
        raise ValueError("广告充值的目标数据库必须为 hrms。")
    if not re.fullmatch(r"[A-Za-z0-9.:_-]+", host):
        raise ValueError("广告充值数据库主机名无效。")
    port = settings.get("port", "5432") if settings else os.getenv("HQYL_GUARD_DB_PORT", "5432")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError("广告充值数据库端口无效。")
    schema = "shopee_ads" if settings else os.getenv("HQYL_GUARD_DB_SCHEMA", "shopee_ads").strip()
    if schema != "shopee_ads":
        raise ValueError("广告充值数据库 schema 无效。")
    mode = (settings.get("sslmode", "require") if settings else os.getenv("HQYL_GUARD_DB_SSLMODE", "require")).lower()
    if mode not in {"require", "verify-ca", "verify-full"} and not (builtin and mode == "prefer"):
        private_network = settings.get("private_network", False) or os.getenv("HQYL_GUARD_DB_PRIVATE_NETWORK") == "1"
        if mode != "disable" or not private_network:
            raise ValueError("请使用加密连接或管理员批准的专用网络。")
    params = {
        "host": host, "port": port, "dbname": database, "user": user, "password": password,
        "connect_timeout": 8, "sslmode": mode,
        # The normal HRMS proxy also negotiates PostgreSQL MD5 authentication.
        "require_auth": "scram-sha-256,md5" if builtin or mode in {"disable", "verify-ca", "verify-full"} else "scram-sha-256",
        "options": f"-c search_path=pg_catalog,{schema} -c timezone=Asia/Shanghai",
    }
    if settings.get("sslrootcert"):
        params["sslrootcert"] = settings["sslrootcert"]
    return params


def connect_runtime_database(guard: bool = True):
    return psycopg2.connect(**connection_parameters())


def validate_connection(password: str | None = None) -> None:
    params = connection_parameters(password)
    params["options"] += " -c default_transaction_read_only=on -c statement_timeout=5000"
    connection = None
    try:
        connection = psycopg2.connect(**params)
        with connection.cursor() as cursor:
            # Prevent an unprepared target from silently recreating empty quota
            # and payment history. Store changes only start after this succeeds.
            cursor.execute("SELECT current_database(), bool_and(to_regclass(t) IS NOT NULL) "
                           "FROM unnest(%s::text[]) AS names(t)", (list(GUARD_TABLES),))
            if cursor.fetchone() != (params["dbname"], True):
                raise ValueError("新充值数据库缺少充值风控或店铺资料表，请先完成迁移。")
            cursor.execute("SELECT active FROM tbl_fin_ads_recharge_cutover WHERE tenant_id=1 AND singleton AND NOT archived")
            if cursor.fetchone() != (True,):
                raise ValueError("充值数据尚未完成切换，请联系管理员。")
    except psycopg2.Error:
        raise ValueError("广告充值数据库连接失败，请检查新库设置及网络。") from None
    finally:
        if connection is not None:
            connection.close()


def prepare_runtime_database() -> None:
    validate_connection()
    from backend.services.shopee_ads_recharge import _ensure_superbrowser_path
    _ensure_superbrowser_path()
    from main.shopee import ads_recharge_guard
    if getattr(ads_recharge_guard, "BUILTIN_DB_PASSWORD", None) != "" or ads_recharge_guard.GUARD_DB_CONFIG:
        raise ValueError("当前源码仍加载旧版充值模块，请先运行发布准备脚本。")


def _local_host_ipv4s() -> list[str]:
    try:
        entries = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    return sorted({item[4][0] for item in entries if item and len(item) >= 5 and item[4]})


def _usable_ipv4(raw: str) -> ipaddress.IPv4Address | None:
    try:
        address = ipaddress.IPv4Address(str(raw or "").strip())
    except ipaddress.AddressValueError:
        return None
    if address.is_loopback or address.is_link_local or address.is_unspecified or address.is_multicast:
        return None
    return address


def machine_candidate_ips(primary_ip: str = "") -> list[str]:
    """Order real LAN/host IPv4s ahead of local proxy-TUN virtual addresses."""
    primary_addr = _usable_ipv4(primary_ip)
    regular: list[str] = []
    if primary_addr is not None and primary_addr not in _PROXY_TUN_NETWORK:
        regular.append(str(primary_addr))
    for raw in _local_host_ipv4s():
        addr = _usable_ipv4(raw)
        if addr is not None and addr not in _PROXY_TUN_NETWORK:
            text = str(addr)
            if text not in regular:
                regular.append(text)
    if regular:
        return regular
    if primary_addr is not None:
        return [str(primary_addr)]
    return []


def authorized_machine(context, site_code, mode):
    candidates = machine_candidate_ips(str(context.get("ip") or "").strip())
    rows: dict[str, tuple] = {}
    if candidates:
        with closing(connect_runtime_database()) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT ip, allowed_sites, allow_dingtalk_recharge, allow_custom_recharge "
                "FROM tbl_fin_ads_recharge_ip_whitelist "
                "WHERE tenant_id=1 AND NOT archived AND ip = ANY(%s::text[]) AND enabled",
                (candidates,),
            )
            rows = {row[0]: row for row in cur.fetchall()}
    for candidate_ip in candidates:
        row = rows.get(candidate_ip)
        if not row:
            continue
        sites = {s.lower() for s in re.split(r"[,，;\s]+", row[1]) if s}
        if ("all" in sites or site_code.lower() in sites) and (
                (mode == "custom" and row[3]) or (mode == "sheet" and row[2])):
            return dict(context, ip=candidate_ip, allowed_sites=row[1],
                        allow_dingtalk_recharge=row[2], allow_custom_recharge=row[3])
    shown = ", ".join(candidates) or str(context.get("ip") or "").strip() or "未知"
    raise PermissionError(f"当前电脑或充值方式未获得授权，请联系管理员。（本机IP: {shown}）")


def private_site_settings(site_code):
    with closing(connect_runtime_database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT settings FROM tbl_fin_ads_recharge_site_settings WHERE tenant_id=1 AND NOT archived AND site_code=%s", (site_code,))
        row = cur.fetchone()
    return row[0] if row else {}


def verify_card_channel(site_settings):
    sms = site_settings.get("shopee", {}).get("world_card_sms", {})
    if sms.get("verification_mode") == "bank_page":
        return True
    with closing(connect_runtime_database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT to_regclass('shopee_ads.world_card_payment_messages') IS NOT NULL")
        if not cur.fetchone()[0] or not str(sms.get("sim_number") or "").strip():
            raise ValueError("本站点尚未配置新的 WORLD 卡验证服务。请联系管理员选择银行页面验证或接入已授权的接收服务。")
    return False


def ensure_daily_quotas(currencies, daily_limit) -> None:
    from datetime import date

    with closing(connect_runtime_database()) as conn, conn, conn.cursor() as cur:
        for site, currency in currencies.items():
            cur.execute(
                "INSERT INTO tbl_fin_ads_recharge_site_quota "
                "(site_code, quota_date, currency, daily_limit, used_amount, reserved_amount, enabled, remark) "
                "VALUES (%s, %s, %s, %s, 0, 0, TRUE, 'daily quota') "
                "ON CONFLICT (tenant_id, site_code, quota_date) DO NOTHING",
                (site, date.today(), currency, daily_limit(site)),
            )


SHOP_FIELDS = frozenset((
    "browser_oauth", "browser_ip", "browser_name", "is_dynamic", "is_expired", "platform_id",
    "platform_name", "proxy_type", "site_id", "store_username", "tags",
))


def sync_shop_browsers(connection, rows):
    if not rows:
        return
    columns = tuple(rows[0])
    if "browser_oauth" not in columns or not set(columns) <= SHOP_FIELDS:
        raise ValueError("店铺同步字段不匹配。")
    updates = [sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(k)) for k in columns if k != "browser_oauth"]
    updates.extend([sql.SQL("updated_on = CURRENT_TIMESTAMP"), sql.SQL("version = shop.version + 1")])
    statement = sql.SQL(
        "INSERT INTO tbl_fin_ads_shop_browser AS shop ({}) VALUES %s "
        "ON CONFLICT (tenant_id, browser_oauth) DO UPDATE SET {} WHERE NOT shop.archived"
    ).format(sql.SQL(", ").join(map(sql.Identifier, columns)), sql.SQL(", ").join(updates))
    with connection.cursor() as cursor:
        execute_values(cursor, statement, [[row.get(k) for k in columns] for row in rows])
    connection.commit()


def self_check() -> dict:
    """Check both release consumers without accessing the real database or stores."""
    from unittest.mock import Mock, patch
    from backend.services.shopee_ads_recharge import _ensure_superbrowser_path
    _ensure_superbrowser_path()
    from main.shopee import ads_recharge_guard
    from util import db_helper

    config = {"HQYL_GUARD_DATABASE_URL": "", "HQYL_GUARD_DB_HOST": "example.invalid", "HQYL_GUARD_DB_NAME": "hrms",
              "HQYL_GUARD_DB_USER": "test_user", "HQYL_GUARD_DB_PASSWORD": "self-check-only",
              "PGPASSWORD": "", "HQYL_GUARD_DB_PORT": "5432", "HQYL_GUARD_DB_SCHEMA": "shopee_ads"}
    with patch.dict(os.environ, config, clear=True), patch.object(psycopg2, "connect", return_value=Mock()) as connect:
        ads_recharge_guard.get_guard_connection().close()
        db_helper.get_pg_connection().close()
        if len(connect.call_args_list) != 2 or any(
            c.kwargs.get("host") != "example.invalid" or c.kwargs.get("password") != "self-check-only"
            for c in connect.call_args_list
        ):
            raise RuntimeError("充值或店铺同步未使用配置的新库")
    fixture = {"host": "builtin.example.invalid", "dbname": "hrms", "user": "fixture",
               "password": "builtin-self-check", "sslmode": "require"}
    with patch.dict(os.environ, {}, clear=True), patch.object(Path, "read_text", return_value=json.dumps(fixture)), \
            patch.object(psycopg2, "connect", return_value=Mock()) as connect:
        ads_recharge_guard.get_guard_connection().close()
        db_helper.get_pg_connection().close()
        if len(connect.call_args_list) != 2 or any(
            call.kwargs.get("host") != fixture["host"] or call.kwargs.get("password") != fixture["password"]
            for call in connect.call_args_list
        ):
            raise RuntimeError("充值或店铺同步未使用内置连接配置")
    return {"status": "passed", "builtin_configuration_supported": True, "guard_and_sync_injection": True,
            "real_database_connections": 0}
