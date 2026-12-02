"""Synthetic native exports used by batch integrity tests."""
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from openpyxl import Workbook
from backend.services.lazada_ads_monthly_verify import verify_daily_spend

COUPON_HEADERS = ['Date & Time', 'WalletType', 'Segmentation', 'Amount', 'type', 'subType', 'Method', 'Status']


def daily_proof(screenshot, start, end, amount, currency='THB'):
    path = Path(screenshot).parent.parent / 'raw' / 'ads-daily.xlsx'
    book = Workbook()
    sheet = book.active
    sheet.append(['Data Type: Storewide Overview'])
    sheet.append(['Date', 'Spend'])
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    for i in range((last - first).days + 1):
        sheet.append([(first + timedelta(days=i)).strftime('%Y%m%d'), str(amount) if not i else '0'])
    book.save(path)
    book.close()
    return verify_daily_spend(path, start, end, Decimal(amount), kind='ads', currency=currency)


def coupon_row(day, amount):
    return [day + ' 08:00:00', 'Coupon', 'Top up', str(amount), 'Grant', 'Grant', 'Coupon', 'SUCCESS']
