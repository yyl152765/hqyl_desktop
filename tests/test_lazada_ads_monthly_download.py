"""Coupon exports must describe exactly the requested inclusive date range."""
import tempfile
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook

from backend.services.lazada_ads_monthly_download import DownloadError, parse_coupon_file


class CouponDateRangeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def csv(self, dates, *, headers='Date,Wallet,Type,Status,Amount', amount='1.25'):
        path = self.root / 'synthetic.csv'
        path.write_text(headers + '\n' + ''.join(
            f'{value},Coupon,Top up,Success,{amount}\n' for value in dates), encoding='utf8')
        return path

    def test_partial_month_both_endpoints_inclusive_and_audited(self):
        path = self.csv(['2026-11-01 00:00:00', '29/11/2026 23:59:59'])
        total, audit = parse_coupon_file(path, start_date='2026-11-01', end_date='2026-11-29', expected_count=2)
        self.assertEqual(total, Decimal('2.50'))
        self.assertEqual((audit.start_date, audit.end_date), ('2026-11-01', '2026-11-29'))
        self.assertEqual((audit.min_date, audit.max_date), ('2026-11-01', '2026-11-29'))
        self.assertEqual(audit.to_dict()['end_date'], '2026-11-29')

    def test_cross_month_xlsx_dates_do_not_use_compatibility_month(self):
        path = self.root / 'synthetic.xlsx'
        wb = Workbook()
        wb.active.append(['Date', 'Wallet', 'Type', 'Status', 'Amount'])
        wb.active.append([datetime(2026, 10, 31), 'Coupon', 'Top up', 'Success', Decimal('2.25')])
        wb.active.append([datetime(2026, 11, 2, 23, 59), 'Coupon', 'Top up', 'Success', Decimal('3.75')])
        wb.save(path)
        wb.close()
        total, audit = parse_coupon_file(path, '2099-13', start_date='2026-10-31', end_date='2026-11-02', expected_count=2)
        self.assertEqual(total, Decimal('6.00'))
        self.assertEqual((audit.min_date, audit.max_date), ('2026-10-31', '2026-11-02'))

    def test_day_before_and_after_requested_range_rejected(self):
        for value in ('2026-10-31', '2026-11-30'):
            with self.subTest(value=value), self.assertRaisesRegex(DownloadError, '目标日期范围'):
                parse_coupon_file(self.csv([value]), start_date='2026-11-01', end_date='2026-11-29')

    def test_single_day_range(self):
        total, _ = parse_coupon_file(self.csv(['2026-11-29']), start_date='2026-11-29', end_date='2026-11-29')
        self.assertEqual(total, Decimal('1.25'))

    def test_invalid_or_incomplete_range_does_not_fall_back_to_month(self):
        path = self.csv(['2026-11-01'])
        cases = [
            {'start_date': '2026-11-01'}, {'end_date': '2026-11-29'},
            {'start_date': '', 'end_date': ''},
            {'start_date': '2026-11-29', 'end_date': '2026-11-01'},
            {'start_date': '2026-02-30', 'end_date': '2026-11-29'},
            {'start_date': '20261101', 'end_date': '2026-11-29'},
        ]
        for values in cases:
            with self.subTest(values=values), self.assertRaises(DownloadError):
                parse_coupon_file(path, '2026-11', **values)

    def test_legacy_month_still_checks_complete_month(self):
        total, audit = parse_coupon_file(self.csv(['2024-02-29']), '2024-02')
        self.assertEqual(total, Decimal('1.25'))
        self.assertEqual((audit.start_date, audit.end_date), ('2024-02-01', '2024-02-29'))
        with self.assertRaisesRegex(DownloadError, '目标月份'):
            parse_coupon_file(self.csv(['2024-03-01']), '2024-02')

    def test_missing_date_requires_verified_filters_and_keeps_count_check(self):
        path = self.root / 'missing-date.csv'
        path.write_text('Amount\n10\n', encoding='utf8')
        options = {'start_date': '2026-11-01', 'end_date': '2026-11-29'}
        with self.assertRaisesRegex(DownloadError, '页面筛选证据'):
            parse_coupon_file(path, **options)
        total, audit = parse_coupon_file(path, **options, filters_verified=True, expected_count=1)
        self.assertEqual(total, Decimal('10'))
        self.assertIsNone(audit.min_date)
        self.assertEqual(audit.end_date, '2026-11-29')
        with self.assertRaisesRegex(DownloadError, '完整性未通过'):
            parse_coupon_file(path, **options, filters_verified=True, expected_count=2)

    def test_explicit_range_preserves_currency_and_amount_guards(self):
        options = {'start_date': '2026-11-01', 'end_date': '2026-11-29', 'currency': 'THB'}
        for amount, code in [('USD 1', 'currency_unverified'), ('1K', 'amount_invalid')]:
            with self.subTest(amount=amount), self.assertRaises(DownloadError) as caught:
                parse_coupon_file(self.csv(['2026-11-02'], amount=amount), **options)
            self.assertEqual(caught.exception.code, code)
