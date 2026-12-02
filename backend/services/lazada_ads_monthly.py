"""Lazada Ads Monthly Report batch service.

Orchestrates multi-store serial collection, WebDriver interaction, page adapters,
coupon file downloading/parsing, Decimal spend formula calculation,
evidence retention, manifest auditing, and Excel workbook delivery.
"""
from __future__ import annotations

import calendar
import json
import logging
import os
import re
import shutil
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from backend.core.ziniao_browser import ZiniaoBrowserError
from backend.services.lazada_ads_monthly_webdriver import ZiniaoMonthlyWebDriver, normalize_store_name
from backend.services.lazada_ads_monthly_download import (
    compute_sha256,
    DownloadError,
    ParseAudit,
    parse_coupon_file,
    snapshot_directory,
    wait_for_download,
)
from backend.services.lazada_ads_monthly_page import (
    LazadaMonthlyPageAdapter,
    SpendResult,
    detect_country_from_url_or_name,
    get_site_profile,
    monthly_entry_host,
)
from backend.services.lazada_ads_monthly_workbook import export_ads_monthly_workbook

logger = logging.getLogger(__name__)

SUPPORTED_COUNTRIES = ("AUTO", "PH", "MY", "TH", "ID", "VN", "SG")
FORMULA_VERSION = "B-D-F_v1"
SCHEMA_VERSION = "lazada_ads_monthly_webdriver_v4"
LEGACY_SCHEMA_VERSION = "lazada_ads_monthly_webdriver_v3"


def get_default_month() -> str:
    """Return previous complete calendar month (YYYY-MM)."""
    today = date.today()
    first_of_this_month = today.replace(day=1)
    last_month_end = first_of_this_month - timedelta(days=1)
    return last_month_end.strftime("%Y-%m")


def calculate_month_dates(month_str: str) -> tuple[str, str]:
    """Validate month YYYY-MM and return start_date, end_date (YYYY-MM-01, YYYY-MM-DD).

    Per spec 1.3:
    Rejects future months, current unended month, or invalid formats.
    """
    if not isinstance(month_str, str) or not re.match(r"^\d{4}-\d{2}$", month_str.strip()):
        raise ValueError(f"月份格式必须为 YYYY-MM，收到: '{month_str}'")

    year_str, m_str = month_str.strip().split("-")
    year, month = int(year_str), int(m_str)
    if month < 1 or month > 12:
        raise ValueError(f"月份必须在 01 至 12 之间，收到: {month}")

    date(year, month, 1)
    today = date.today()
    if year > today.year or (year == today.year and month >= today.month):
        raise ValueError(f"所选月份 {month_str} 尚未完整结束，仅支持历史完整自然月")

    _, last_day = calendar.monthrange(year, month)
    start_date = f"{year:04d}-{month:02d}-01"
    end_date = f"{year:04d}-{month:02d}-{last_day:02d}"
    return start_date, end_date


def validate_date_range(start_date: Any, end_date: Any) -> tuple[str, str]:
    """Validate an explicitly selected inclusive range of completed dates."""
    if not start_date or not end_date:
        raise ValueError('开始日期和结束日期必须同时提供')
    values = []
    for value in (start_date, end_date):
        if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            raise ValueError('日期格式必须为 YYYY-MM-DD')
        try:
            values.append(date.fromisoformat(value))
        except ValueError as exc:
            raise ValueError('请选择有效的开始日期和结束日期') from exc
    if values[0] > values[1]:
        raise ValueError('开始日期不能晚于结束日期')
    if values[1] >= date.today():
        raise ValueError('结束日期必须早于今天，仅支持已结束的日期')
    return values[0].isoformat(), values[1].isoformat()


def period_metadata(start_date: str, end_date: str) -> dict[str, str]:
    return {'start_date': start_date, 'end_date': end_date,
            'period_label': f'{start_date} 至 {end_date}',
            'period_key': f'{start_date.replace("-", "")}-{end_date.replace("-", "")}'}


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|]', "_", str(name or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = cleaned.rstrip('. ')[:100]
    if cleaned in ('', '.', '..') or re.fullmatch(r'(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])', cleaned, re.I):
        cleaned = '_' + cleaned.replace('.', '_')
    return cleaned


def default_output_root() -> Path:
    desktop = Path.home() / "Desktop"
    if not desktop.exists():
        desktop = Path.home()
    return desktop / "log"


def validate_ads_monthly_request(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate incoming request parameters."""
    if not isinstance(payload, dict):
        raise ValueError('请求必须是对象')
    if 'start_date' in payload or 'end_date' in payload:
        start_date, end_date = validate_date_range(payload.get('start_date'), payload.get('end_date'))
        # Compatibility label only. The explicit range controls all collection and validation.
        month = start_date[:7]
    else:
        month = str(payload.get("month") or "").strip() or get_default_month()
        start_date, end_date = calculate_month_dates(month)

    country = str(payload.get("country") or "AUTO").strip().upper()
    if country not in SUPPORTED_COUNTRIES:
        raise ValueError(f"不支持的站点选项: {country}，支持: {', '.join(SUPPORTED_COUNTRIES)}")

    # Extract store names
    raw_stores = payload.get("store_names") or []
    if isinstance(raw_stores, str):
        lines = raw_stores.splitlines()
    elif isinstance(raw_stores, list) and all(isinstance(s, str) for s in raw_stores):
        lines = raw_stores
    else:
        raise ValueError('店铺名称必须是逐行文本或字符串数组')

    store_names: list[str] = []
    seen = set()
    for s in lines:
        s = normalize_store_name(s)
        if s and s not in seen:
            seen.add(s)
            store_names.append(s)

    if not store_names:
        raise ValueError("请至少提供一个要采集的店铺名称")

    if len(store_names) > 200:
        raise ValueError("单批次店铺数量上限为 200 家，请分批次执行")

    output_root_raw = payload.get("output_root")
    output_root = Path(output_root_raw).resolve() if output_root_raw else default_output_root()

    return {
        "schema": SCHEMA_VERSION,
        "month": month,
        **period_metadata(start_date, end_date),
        "country": country,
        "store_names": store_names,
        "output_root": str(output_root),
    }


def atomic_json(path: Path, value: Any) -> None:
    temp = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    try:
        with temp.open('w', encoding='utf8') as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def image_valid(path: Path) -> bool:
    try:
        from PIL import Image
        with Image.open(path) as img:
            img.verify()
        return True
    except Exception:
        return False


_BATCH_LOCK = threading.Lock()


class LazadaAdsMonthlyService:
    def __init__(self, browser: ZiniaoMonthlyWebDriver):
        self.browser = browser

    def _resolve(self, browser, request):
        stores = browser.list_stores()
        resolved, issues, ids = [], [], set()
        for name in request['store_names']:
            try:
                st = browser.match_store(name, stores)
                if 'lazada' not in st.get('platform_name','').lower():
                    raise ValueError('目标不是 Lazada 店铺')
                raw_site = st.get('site','').upper()
                site = raw_site if raw_site in SUPPORTED_COUNTRIES[1:] else detect_country_from_url_or_name('', raw_site)
                if raw_site and not site:
                    raise ValueError('店铺站点元数据无法核实，请核对后重试')
                platform_site = detect_country_from_url_or_name('', st['platform_name'])
                name_site = detect_country_from_url_or_name('', st['store_name'])
                countries = {c for c in (site, platform_site, name_site) if c}
                if len(countries) > 1:
                    raise ValueError('店铺元数据、平台与名称的国家不一致，请核对后重试')
                site = site or platform_site or name_site
                get_site_profile(site)
                if request['country'] != 'AUTO' and request['country'] != site:
                    raise ValueError('指定国家与店铺识别的站点不一致')
                if st['store_id'] in ids:
                    raise ValueError('多个输入对应同一个店铺，请合并后重试')
                ids.add(st['store_id'])
                resolved.append({'requested_name':name,'store_id':st['store_id'], 'store_name':st['store_name'],
                                 'platform':st['platform_name'],'country':site})
            except (ValueError, ZiniaoBrowserError) as exc:
                issues.append({'requested_name':name,'error':str(exc)})
        return resolved, issues

    def preview_stores(self, request):
        request = validate_ads_monthly_request(request)
        browser = self.browser
        browser.ready()
        resolved, issues = self._resolve(browser, request)
        return {'ok':not issues,'matched_count':len(resolved),'matched':resolved,'issues':issues,'profile':browser.profile}

    def run_batch(self, request, progress_cb=None, is_cancelled=None):
        if not _BATCH_LOCK.acquire(blocking=False):
            raise ValueError('已有 Lazada 广告月报任务正在运行')
        try:
            request = validate_ads_monthly_request(request)
            browser = self.browser
            browser.prepare_task(progress=lambda note: progress_cb and progress_cb({'type':'runtime', 'note':note}))
            stores, issues = self._resolve(browser, request)
            if issues:
                raise ValueError('; '.join(f'{r["requested_name"]}: {r["error"]}' for r in issues))
            run_id = datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid4().hex[:6]
            batch_dir = Path(request['output_root']) / 'Lazada广告月报' / request['period_key'] / run_id
            batch_dir.mkdir(parents=True, exist_ok=False)
            manifest = {'schema_version':SCHEMA_VERSION,'formula_version':FORMULA_VERSION,'run_id':run_id,
                        'created_at':datetime.now().isoformat(),'month':request['month'],
                        **period_metadata(request['start_date'], request['end_date']),
                        'country_scope':request['country'],'account_profile':browser.profile,
                        'runtime':'ziniaowebdriver',
                        'account_fingerprint':browser.identity_fingerprint(), 'status':'pending',
                        'stores':[{**s,'month':request['month'],
                                   **period_metadata(request['start_date'], request['end_date']),
                                   'currency':get_site_profile(s['country'])['currency'],
                                   'run_id':run_id,'status':'pending','attempt':0} for s in stores]}
            atomic_json(batch_dir/'manifest.json', manifest)
            return self._execute(browser, batch_dir, manifest, progress_cb, is_cancelled)
        finally:
            _BATCH_LOCK.release()

    def _healthy(self, row, batch_dir):
        try:
            if row['status'] != 'success' or row['currency'] != get_site_profile(row['country'])['currency']:
                return False
            values = [Decimal(row[k]) for k in ('ads_spend','affiliate_spend','coupon_amount','actual_spend')]
            if not all(v.is_finite() for v in values) or values[0]-values[1]-values[2] != values[3]:
                return False
            hashes = row['artifacts']
            if not hashes or not row.get('metrics_path') or not row.get('parse_audit_path'):
                return False
            for value in ('evidence_ads','evidence_affiliate','evidence_coupon','metrics_path','parse_audit_path'):
                if row[value] not in hashes:
                    return False
            if row.get('raw_file') and row['raw_file'] not in hashes:
                return False
            for filename, checksum in hashes.items():
                path = Path(filename).resolve()
                if not path.is_relative_to(batch_dir.resolve()) or compute_sha256(path) != checksum:
                    return False
            if not all(image_valid(Path(row[k])) for k in ('evidence_ads','evidence_affiliate','evidence_coupon')):
                return False
            expected_dates = [row['start_date'], row['end_date']]
            metrics = json.loads(Path(row['metrics_path']).read_text(encoding='utf8'))
            if row.get('verification_version') != 1:
                return False
            for kind in ('ads', 'affiliate'):
                proof = metrics.get(kind, {}).get('daily_export')
                required = kind == 'ads' or metrics.get(kind, {}).get('estimated_commission')
                if required and (not isinstance(proof, dict) or proof.get('verified') is not True
                                 or proof.get('dates') != expected_dates or proof.get('file') not in hashes
                                 or proof.get('sha256') != hashes[proof['file']]
                                 or Decimal(proof['spend_sum']) != Decimal(row[kind + '_spend'])):
                    return False
            if any(metrics.get(kind, {}).get('dates') != expected_dates for kind in ('ads', 'affiliate')):
                return False
            coupon = metrics.get('coupon', {})
            if [coupon.get('start_date'), coupon.get('end_date')] != expected_dates:
                return False
            audit = json.loads(Path(row['parse_audit_path']).read_text(encoding='utf8'))
            audit_dates = audit.get('filters', {}) if audit.get('verified_empty') is True else audit
            if [audit_dates.get('start_date'), audit_dates.get('end_date')] != expected_dates:
                return False
            if Decimal(audit['total_amount']) != values[2]:
                return False
            if row.get('raw_file') and not audit.get('page_reconciliation', {}).get('all_fields_match'):
                return False
            if not row.get('raw_file') and not (audit.get('verified_empty') is True and values[2] == 0):
                return False
            return True
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
            return False

    def _execute(self, browser, batch_dir, manifest, progress_cb, is_cancelled):
        (batch_dir/'logs').mkdir(exist_ok=True)
        def event(kind, **data):
            record = {'timestamp':datetime.now().isoformat(),'type':kind,**data}
            with (batch_dir/'logs'/'events.jsonl').open('a',encoding='utf8') as f:
                f.write(json.dumps(record,ensure_ascii=False)+'\n')
            if progress_cb:
                progress_cb(record)
        def cancelled():
            return bool(is_cancelled and is_cancelled())
        def checkpoint():
            if cancelled():
                raise DownloadError('用户取消任务',code='cancelled')
        manifest_path = batch_dir/'manifest.json'
        manifest['status'] = 'running'
        manifest.pop('error', None)
        atomic_json(manifest_path, manifest)
        event('batch_start',run_id=manifest['run_id'],
              **period_metadata(manifest['start_date'], manifest['end_date']),stores_count=len(manifest['stores']))
        for idx, row in enumerate(manifest['stores'],1):
            if self._healthy(row,batch_dir):
                event('store_reused',store_name=row['store_name'])
                continue
            if cancelled():
                manifest['status']='cancelled'
                break
            row.update(status='running',attempt=int(row.get('attempt',0))+1, note='',actual_spend=None,
                       ads_spend=None,affiliate_spend=None,coupon_amount=None,
                       evidence_ads=None,evidence_affiliate=None,evidence_coupon=None,raw_file=None,
                       artifacts={},captured_at=datetime.now().isoformat())
            attempt = batch_dir/'stores'/f'{row["country"]}_{sanitize_filename(row["store_id"])}'/f'attempt-{row["attempt"]:03d}'
            (attempt/'evidence').mkdir(parents=True,exist_ok=False)
            (attempt/'raw').mkdir()
            event('store_start',index=idx,total=len(manifest['stores']),store_name=row['store_name'])
            atomic_json(manifest_path,manifest)
            stop = False
            adapter = None
            try:
                opened = browser.open_store(row['store_id'],row['store_name'],entry_url=f'https://{monthly_entry_host(row)}/sponsor/solutions/ads/report/')
                if isinstance(opened,dict):
                    row['window_reused'] = opened.get('reused')
                    atomic_json(manifest_path,manifest)
                adapter = LazadaMonthlyPageAdapter(browser,row['store_id'],row['country'])
                for kind,method,key in (('ads','collect_ads_spend','ads_spend'),('affiliate','collect_affiliate_spend','affiliate_spend')):
                    checkpoint()
                    event('store_step',store_name=row['store_name'],step=key)
                    screenshot = attempt/'evidence'/f'{kind}.png'
                    result = getattr(adapter,method)(manifest['start_date'],manifest['end_date'],screenshot)
                    if result.currency != row['currency']:
                        raise ValueError('金额币种与站点不一致')
                    if result.decimal_value is not None and result.decimal_value.is_finite() and result.precision == 'exact':
                        row[key] = str(result.decimal_value)
                    row['evidence_'+kind] = str(screenshot)
                    metric = adapter.evidence.get(kind, {})
                    row[kind + '_source'] = metric.get('source', '')
                    if kind == 'ads' or metric.get('estimated_commission'):
                        proof = metric.get('daily_export')
                        if not isinstance(proof, dict) or proof.get('verified') is not True:
                            raise DownloadError('缺少已核实的逐日原件')
                    if metric.get('estimated_commission'):
                        row['note'] += '联盟来源：投资洞察预计总佣金（非已结算佣金）；'
                checkpoint()
                event('store_step',store_name=row['store_name'],step='coupon_history')
                screenshot = attempt/'evidence'/'coupons.png'
                filters = adapter.prepare_and_search_coupons(manifest['start_date'],manifest['end_date'],screenshot)
                row['evidence_coupon'] = str(screenshot)
                if (filters.get('filters_verified') is not True or filters.get('expected_count') is None
                        or filters.get('all_pages_verified') is not True):
                    raise ValueError('优惠券筛选或完整记录数未核实')
                if filters.get('start_date') != manifest['start_date'] or filters.get('end_date') != manifest['end_date'] or filters.get('country') != row['country'] or filters.get('currency') != row['currency']:
                    raise ValueError('优惠券日期/国家/币种不一致')
                if filters.get('is_empty') is True and filters['expected_count'] == 0:
                    row['coupon_amount']='0'
                    audit={'verified_empty':True,'total_amount':'0','filters':filters}
                elif filters.get('has_download'):
                    checkpoint()
                    raw = adapter.capture_coupon_download_blob(attempt/'raw'/'coupons.xlsx',timeout=45)
                    if not isinstance(raw, Path) or not raw.resolve().is_relative_to((attempt/'raw').resolve()):
                        raise DownloadError('导出文件未返回可核实的本批次路径')
                    amount, parsed = parse_coupon_file(raw, start_date=manifest['start_date'], end_date=manifest['end_date'],
                                                       filters_verified=True,expected_count=filters['expected_count'],currency=row['currency'],
                                                       page_evidence=filters)
                    row['coupon_amount'],row['raw_file']=str(amount),str(raw)
                    audit=parsed.to_dict()
                    excluded = len(audit.get('page_reconciliation', {}).get('excluded_out_of_range', []))
                    if excluded:
                        row['note'] += f'原件含 {excluded} 条范围外记录，已排除并逐项核对范围内全部明细；'
                else:
                    raise DownloadError('优惠券记录存在，但没有可用导出入口')
                checkpoint()
                row['parse_audit_path']=str(attempt/'parse_audit.json')
                atomic_json(Path(row['parse_audit_path']),audit)
                row['metrics_path']=str(attempt/'metrics.json')
                atomic_json(Path(row['metrics_path']),adapter.evidence)
                row['verification_version'] = 1
                for key in ('evidence_ads','evidence_affiliate','evidence_coupon'):
                    if not image_valid(Path(row[key])):
                        raise ValueError('原始截图缺失或损坏，无法完成该店报表')
                for filename in (row['evidence_ads'],row['evidence_affiliate'],row['evidence_coupon'],row['metrics_path'],row['parse_audit_path'],row['raw_file']):
                    if filename:
                        row['artifacts'][filename]=compute_sha256(Path(filename))
                for proof in attempt.rglob('*'):
                    if proof.is_file() and proof.name != 'result.json':
                        row['artifacts'][str(proof)] = compute_sha256(proof)
                if all(row[k] is not None for k in ('ads_spend','affiliate_spend','coupon_amount')):
                    values=[Decimal(row[k]) for k in ('ads_spend','affiliate_spend','coupon_amount')]
                    result=values[0]-values[1]-values[2]
                    if any(len(v.as_tuple().digits)>15 for v in [*values,result]):
                        for key in ('ads_spend','affiliate_spend','coupon_amount'):
                            if len(Decimal(row[key]).as_tuple().digits)>15:
                                row[key]=None
                        raise ValueError('金额超过 Excel 15 位精度，需人工复核')
                    row['actual_spend'],row['status']=str(result),'success'
                else:
                    row['status'],row['note']='partial','precision_unverified：广告或联盟金额未精确获取'
            except Exception as exc:
                row['status']='cancelled' if isinstance(exc,DownloadError) and exc.code=='cancelled' else 'failed'
                row['note'],row['actual_spend']=row['note'] + str(exc),None
                if row['status']=='cancelled':
                    manifest['status'],stop='cancelled',True
                if (isinstance(exc,ZiniaoBrowserError) and exc.auth) or browser.cleanup_failed:
                    manifest['status'],stop='blocked',True
            finally:
                if adapter is not None:
                    row['metrics_path'] = str(attempt/'metrics.json')
                    atomic_json(Path(row['metrics_path']), adapter.evidence)
                    for proof in attempt.rglob('*'):
                        if proof.is_file() and proof.name != 'result.json':
                            row['artifacts'][str(proof)] = compute_sha256(proof)
                try:
                    browser.close_store(row['store_id'])
                except Exception as exc:
                    row['status'],row['actual_spend']='failed',None
                    row['note'] += '; 窗口关闭未确认，已停止批次: '+str(exc)
                    manifest['status'],stop='blocked',True
                atomic_json(attempt/'result.json',row)
                atomic_json(manifest_path,manifest)
                event('store_finish',store_name=row['store_name'],status=row['status'],note=row['note'])
            if stop:
                break
        if manifest['status'] == 'running':
            statuses = [r['status'] for r in manifest['stores']]
            manifest['status']='success' if all(s=='success' for s in statuses) else ('partial' if 'success' in statuses else 'failed')
        output = batch_dir/f'广告报表_{manifest["period_key"]}_{manifest["run_id"]}.xlsx'
        try:
            export_ads_monthly_workbook(output,manifest['stores'],run_meta=manifest)
            manifest['workbook_path']=str(output)
            manifest.pop('error', None)
        except Exception as exc:
            manifest['status'],manifest['error']='failed',str(exc)
            manifest['workbook_path']=''
        manifest['updated_at']=datetime.now().isoformat()
        atomic_json(manifest_path,manifest)
        event('batch_finish',status=manifest['status'],manifest=str(manifest_path))
        complete=manifest['status']=='success'
        return {'ok':complete,'is_complete':complete,'completion_message':'任务完成' if complete else (manifest.get('error') or '仍有店铺未完成，请查看说明并重试'),
                'run_id':manifest['run_id'],'status':manifest['status'],'batch_dir':str(batch_dir),
                **period_metadata(manifest['start_date'], manifest['end_date']),
                'workbook_path':manifest['workbook_path'],'manifest_path':str(manifest_path),'stores':manifest['stores']}

    def retry_batch(self, manifest_file, progress_cb=None, is_cancelled=None, *, start_date=None, end_date=None):
        if not _BATCH_LOCK.acquire(blocking=False):
            raise ValueError('已有 Lazada 广告月报任务正在运行')
        try:
            path=Path(manifest_file).resolve()
            manifest=json.loads(path.read_text(encoding='utf8'))
            legacy = manifest.get('schema_version') == LEGACY_SCHEMA_VERSION
            if manifest.get('schema_version') not in (SCHEMA_VERSION, LEGACY_SCHEMA_VERSION) or manifest.get('formula_version')!=FORMULA_VERSION:
                raise ValueError('批次结构或公式版本不一致，请新建批次重新采集')
            if not manifest.get('stores') or len({s['store_id'] for s in manifest['stores']}) != len(manifest['stores']):
                raise ValueError('批次店铺清单缺失或重复')
            period_request = ({'month': manifest['month']} if legacy else
                              {'start_date': manifest.get('start_date'), 'end_date': manifest.get('end_date')})
            request=validate_ads_monthly_request({**period_request,'country':manifest['country_scope'],
                                                'store_names':[s['requested_name'] for s in manifest['stores']]})
            if (request['start_date'],request['end_date']) != (manifest['start_date'],manifest['end_date']):
                raise ValueError('批次日期范围已变化')
            if start_date is not None or end_date is not None:
                if validate_date_range(start_date, end_date) != (request['start_date'], request['end_date']):
                    raise ValueError('重试日期范围必须与原批次一致，请新建批次采集其他日期')
            period = period_metadata(request['start_date'], request['end_date'])
            if not legacy and any(manifest.get(key) != value for key, value in period.items()):
                raise ValueError('批次日期范围标识不一致，请新建批次重新采集')
            for row in manifest['stores']:
                if row.get('month') != manifest['month'] or row.get('run_id') != manifest['run_id']:
                    raise ValueError('店铺记录与原批次身份不一致')
                if not legacy and any(row.get(key) != value for key, value in period.items()):
                    raise ValueError('店铺记录与原批次日期范围不一致')
            # Upgrade only a verified legacy whole-month range; never reinterpret it as a partial range.
            manifest.update(period, schema_version=SCHEMA_VERSION)
            for row in manifest['stores']:
                row.update(period)
            browser=self.browser
            if manifest.get('runtime') != 'ziniaowebdriver':
                raise ValueError('此批次不是 WebDriver 批次，请新建批次重新采集')
            if browser.profile != manifest['account_profile'] or browser.identity_fingerprint() != manifest['account_fingerprint']:
                raise ZiniaoBrowserError('重试账号与原批次不一致，请恢复原账号',auth=True)
            browser.prepare_task(progress=lambda note: progress_cb and progress_cb({'type':'runtime', 'note':note}))
            resolved,issues=self._resolve(browser,request)
            original=[{k:s[k] for k in ('requested_name','store_id','store_name','platform','country')} for s in manifest['stores']]
            if issues or resolved!=original:
                raise ValueError('店铺映射或国家已变化，请新建批次重新预检')
            return self._execute(browser,path.parent,manifest,progress_cb,is_cancelled)
        finally:
            _BATCH_LOCK.release()
