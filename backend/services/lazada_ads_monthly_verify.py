"""Verify native exports against the selected dates and visible transaction rows."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
import re

from backend.services.lazada_ads_monthly_download import (
    DownloadError, _clean_header, _find_column_index, _parse_decimal, compute_sha256,
)


def read_export_rows(path):
    """Read actual cells, including exports incorrectly declaring dimension A1."""
    from openpyxl import load_workbook
    book = load_workbook(path, read_only=True, data_only=False)
    try:
        if len(book.worksheets) != 1:
            raise DownloadError('导出必须只有一个明细工作表')
        sheet = book.worksheets[0]
        sheet.reset_dimensions()
        rows = []
        for cells in sheet.iter_rows():
            if any(c.data_type in ('f', 'e') for c in cells):
                raise DownloadError('原始导出包含公式或错误单元格')
            rows.append([c.value for c in cells])
        return rows
    finally:
        book.close()


def verify_daily_spend(path, start, end, card_amount, *, kind, currency):
    """Every requested day must occur exactly once; no rounding or inferred zeros."""
    path = Path(path)
    rows = read_export_rows(path)
    headers = [(i, r) for i, r in enumerate(rows) if len(r) >= 2
               and r[0] in ('Date', '日期') and r[1] in ('Spend', '花费')]
    if len(headers) != 1:
        raise DownloadError('逐日导出缺少唯一的 Date/Spend 表头')
    index, header = headers[0]
    if kind == 'ads' and not any('Data Type: Storewide Overview' == str(c).strip()
                                 for r in rows[:index] for c in r):
        raise DownloadError('广告导出不是 Storewide Overview')
    daily = []
    for row in rows[index + 1:]:
        if not any(v is not None and str(v).strip() for v in row):
            continue
        if len(row) < 2:
            raise DownloadError('逐日明细缺少日期或金额')
        codes = re.findall(r'\b(?:PHP|MYR|THB|IDR|VND|SGD|USD)\b', str(row[1]), re.I)
        if any(code.upper() != currency for code in codes):
            raise DownloadError('逐日明细币种与页面不一致', code='currency_unverified')
        try:
            value = row[0]
            if isinstance(value, (date, datetime)):
                day = value.strftime('%Y-%m-%d')
            elif re.fullmatch(r'\d{8}', str(value)):
                day = datetime.strptime(str(value), '%Y%m%d').date().isoformat()
            else:
                day = date.fromisoformat(str(value)).isoformat()
            amount = _parse_decimal(row[1])
        except Exception as exc:
            raise DownloadError('逐日导出日期或金额格式无法核实') from exc
        daily.append({'date': day, 'spend': str(amount)})
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    expected = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
    if not expected or sorted(r['date'] for r in daily) != expected:
        raise DownloadError('逐日导出有缺失、重复或范围外日期', code='date_unverified')
    total = sum((Decimal(r['spend']) for r in daily), Decimal('0'))
    if card_amount is None or total != card_amount:
        raise DownloadError('逐日导出合计与页面 Spend 不一致', code='spend_mismatch')
    return {'verified': True, 'file': str(path), 'sha256': compute_sha256(path),
            'source': kind, 'currency': currency, 'dates': [start, end],
            'day_count': len(daily), 'spend_sum': str(total), 'daily_rows': daily,
            'all_days_present_once': True, 'card_matches_export': True}


COUPON_FIELDS = (
    ('Date & Time', '日期&时间', '日期和时间'),
    ('WalletType', 'Wallet Type', 'Wallet', '钱包'),
    ('Segmentation', 'Transaction Type', '交易类型'),
    ('Amount', '金额'),
    ('type', 'Category', '类目'),
    ('subType', 'Sub Category', 'Subcategory', '子类目'),
    ('Method', 'Top Up Method', 'Top-up Method', 'Top-up Methods', 'Recharge Method', '充值方式'),
    ('Status', '状态'),
)


def coupon_record(headers, row):
    indices = [_find_column_index(headers, list(names)) for names in COUPON_FIELDS]
    if any(i is None for i in indices) or len(set(indices)) != 8:
        raise DownloadError('优惠券明细缺少日期、钱包、类型、金额、类目、子类目、方式或状态，无法逐项核对')
    if max(indices) >= len(row):
        raise DownloadError('优惠券明细行不完整')
    values = [_clean_header(row[i]) for i in indices]
    timestamp = None
    for fmt in ('%Y-%m-%d %H:%M:%S', '%d/%m/%Y %H:%M:%S'):
        try:
            timestamp = datetime.strptime(values[0], fmt).strftime('%Y-%m-%d %H:%M:%S')
            break
        except ValueError:
            pass
    if timestamp is None:
        raise DownloadError('优惠券交易时间必须精确到秒', code='date_unverified')
    values[0], values[3] = timestamp, str(_parse_decimal(values[3]).normalize())
    mappings = {
        1: {'coupon': 'coupon', 'coupons': 'coupon', 'voucher': 'coupon', '优惠券': 'coupon', '优惠券钱包': 'coupon'},
        2: {'topup': 'recharge', 'top up': 'recharge', 'top-up': 'recharge', 'recharge': 'recharge', '充值': 'recharge'},
        7: {'success': 'success', '成功': 'success', 'failed': 'failed', '失败': 'failed', 'pending': 'pending', '待处理': 'pending'},
    }
    for i, mapping in mappings.items():
        values[i] = mapping.get(values[i].lower(), values[i])
    if values[1:3] != ['coupon', 'recharge']:
        raise DownloadError('明细与优惠券充值筛选不一致', code='filters_unverified')
    return tuple(values)


def reconcile_coupon_rows(headers, rows, evidence, start, end):
    if (not isinstance(evidence, dict) or evidence.get('all_pages_verified') is not True
            or evidence.get('start_date') != start or evidence.get('end_date') != end):
        raise DownloadError('缺少相同日期范围的全部页面明细核对证据')
    page_rows = evidence.get('rows', [])
    if len(page_rows) != evidence.get('expected_count'):
        raise DownloadError('优惠券页面完整行数不一致')
    page = [coupon_record(evidence['headers'], r) for r in page_rows]
    if any(not start <= r[0][:10] <= end for r in page):
        raise DownloadError('页面仍包含目标范围外记录', code='date_unverified')
    original = [coupon_record(headers, r) for r in rows]
    included = [r for r in original if start <= r[0][:10] <= end]
    excluded = [r for r in original if not start <= r[0][:10] <= end]
    if Counter(included) != Counter(page):
        raise DownloadError('优惠券导出与全部页面明细逐项不一致', code='download_incomplete')
    return {'all_fields_match': True, 'page_count': evidence.get('page_count'),
            'matched_rows': len(included), 'excluded_out_of_range': [list(r) for r in excluded]}
