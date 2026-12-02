"""Inclusive date ranges survive collection, export and retry unchanged."""
import json
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image
from openpyxl import load_workbook

from backend.services.lazada_ads_monthly import (
    LEGACY_SCHEMA_VERSION, SCHEMA_VERSION, LazadaAdsMonthlyService, period_metadata, validate_ads_monthly_request,
)
from backend.services.lazada_ads_monthly_download import compute_sha256
from backend.services.lazada_ads_monthly_page import SpendResult
from backend.services.lazada_ads_monthly_webdriver import ZiniaoMonthlyWebDriver


class FixedDate(date):
    @classmethod
    def today(cls):
        return cls(2026, 12, 15)


class DateRequestTests(unittest.TestCase):
    def setUp(self):
        clock = patch('backend.services.lazada_ads_monthly.date', FixedDate)
        clock.start()
        self.addCleanup(clock.stop)

    def request(self, **values):
        return validate_ads_monthly_request({'store_names': ['Example TH'], **values})

    def test_legacy_month_keeps_complete_month_and_history_limit(self):
        result = self.request(month='2026-11')
        self.assertEqual((result['start_date'], result['end_date']), ('2026-11-01', '2026-11-30'))
        with self.assertRaisesRegex(ValueError, '完整自然月'):
            self.request(month='2026-12')

    def test_explicit_partial_current_month_ignores_compatibility_month(self):
        result = self.request(month='invalid-or-future', start_date='2026-12-01', end_date='2026-12-14')
        self.assertEqual(result['month'], '2026-12')
        self.assertEqual(result['period_label'], '2026-12-01 至 2026-12-14')
        self.assertEqual(result['period_key'], '20261201-20261214')

    def test_cross_month_and_single_day_are_valid(self):
        for start, end in [('2026-10-31', '2026-11-02'), ('2026-11-29', '2026-11-29')]:
            with self.subTest(start=start, end=end):
                result = self.request(start_date=start, end_date=end)
                self.assertEqual((result['start_date'], result['end_date']), (start, end))

    def test_invalid_or_missing_dates_do_not_fall_back_to_month(self):
        values = [
            {'start_date': '2026-11-01'}, {'end_date': '2026-11-29'},
            {'start_date': '', 'end_date': ''}, {'start_date': None, 'end_date': None},
            {'start_date': '2026-11-30', 'end_date': '2026-11-29'},
            {'start_date': '2026-12-01', 'end_date': '2026-12-15'},
            {'start_date': '2026-12-01', 'end_date': '2027-01-01'},
            {'start_date': '2026-02-30', 'end_date': '2026-03-01'},
            {'start_date': '20261101', 'end_date': '2026-11-29'},
            {'start_date': '2026-11-01 ', 'end_date': '2026-11-29'},
        ]
        for value in values:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.request(month='2026-11', **value)


from tests.lazada_ads_monthly_fixtures import daily_proof, coupon_row, COUPON_HEADERS


class RangePage:
    calls = []
    export_dates = []

    def __init__(self, browser, store_id, country):
        self.evidence = {'source': 'synthetic range fixture'}

    def _capture(self, kind, start, end, path):
        self.calls.append((kind, start, end))
        if kind in ('ads', 'affiliate'):
            self.evidence[kind] = {'dates': [start, end]}
        Image.new('RGB', (20, 20), 'white').save(path)

    def collect_ads_spend(self, start, end, path):
        self._capture('ads', start, end, path)
        self.evidence['ads']['daily_export'] = daily_proof(path, start, end, '10')
        return SpendResult('10', Decimal('10'), 'exact', 'THB')

    def collect_affiliate_spend(self, start, end, path):
        self._capture('affiliate', start, end, path)
        return SpendResult('2', Decimal('2'), 'exact', 'THB')

    def prepare_and_search_coupons(self, start, end, path):
        self._capture('coupon', start, end, path)
        result = {'all_pages_verified':True, 'page_count':1, 'headers':COUPON_HEADERS, 'rows':[coupon_row(d, '2') for d in self.export_dates], 'is_empty': not self.export_dates, 'has_download': bool(self.export_dates),
                  'filters_verified': True, 'expected_count': len(self.export_dates),
                  'start_date': start, 'end_date': end, 'country': 'TH', 'currency': 'THB'}
        self.evidence['coupon'] = result
        return result

    def capture_coupon_download_blob(self, path, timeout):
        target = path.with_suffix('.csv')
        import csv
        with target.open('w', encoding='utf8', newline='') as f:
            csv.writer(f).writerows([COUPON_HEADERS, *[coupon_row(d, '2') for d in self.export_dates]])
        return target


class BatchDateRangeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.browser = MagicMock(spec=ZiniaoMonthlyWebDriver)
        self.browser.profile = 'synthetic-profile'
        self.browser.cleanup_failed = False
        self.browser.identity_fingerprint.return_value = 'synthetic-fingerprint'
        self.store = {'store_id': '123', 'store_name': 'Example TH', 'site': 'TH', 'platform_name': 'Lazada'}
        self.browser.list_stores.return_value = [self.store]
        self.browser.match_store.return_value = self.store
        self.service = LazadaAdsMonthlyService(self.browser)
        RangePage.calls, RangePage.export_dates = [], []
        page = patch('backend.services.lazada_ads_monthly.LazadaMonthlyPageAdapter', RangePage)
        page.start()
        self.addCleanup(page.stop)

    def run_range(self, start='2026-11-01', end='2026-11-29'):
        return self.service.run_batch({'month': '2099-01', 'start_date': start, 'end_date': end,
                                      'store_names': ['Example TH'], 'output_root': str(self.root)})

    def read_manifest(self, result):
        return json.loads(Path(result['manifest_path']).read_text(encoding='utf8'))

    def write_manifest(self, result, manifest):
        Path(result['manifest_path']).write_text(json.dumps(manifest), encoding='utf8')

    def test_cross_month_full_collection_records_exact_range_everywhere(self):
        start, end = '2026-10-31', '2026-11-02'
        RangePage.export_dates = [start, end]
        result = self.run_range(start, end)
        self.assertTrue(result['is_complete'], result['stores'][0].get('note'))
        self.assertEqual(RangePage.calls, [(kind, start, end) for kind in ('ads', 'affiliate', 'coupon')])
        self.assertEqual(result['stores'][0]['actual_spend'], '4')
        self.assertIn('20261031-20261102', result['workbook_path'])
        manifest = self.read_manifest(result)
        for record in (result, manifest, manifest['stores'][0]):
            self.assertEqual((record['start_date'], record['end_date']), (start, end))
            self.assertEqual(record['period_key'], '20261031-20261102')
        audit = json.loads(Path(result['stores'][0]['parse_audit_path']).read_text(encoding='utf8'))
        self.assertEqual((audit['start_date'], audit['end_date']), (start, end))
        wb = load_workbook(result['workbook_path'])
        self.addCleanup(wb.close)
        self.assertEqual(wb.active['K1'].value, '统计日期范围')
        self.assertEqual(wb.active['K2'].value, f'{start} 至 {end}')
        self.assertEqual(wb.active['H2'].value, 4)

    def test_partial_month_never_silently_accepts_next_day_export(self):
        RangePage.export_dates = ['2026-11-30']
        result = self.run_range()
        self.assertFalse(result['ok'])
        self.assertIsNone(result['stores'][0]['actual_spend'])
        self.assertEqual(result['end_date'], '2026-11-29')

    def test_retry_retains_original_partial_range_and_reuses_verified_artifacts(self):
        result = self.run_range()
        retry = self.service.retry_batch(result['manifest_path'], start_date='2026-11-01', end_date='2026-11-29')
        self.assertTrue(retry['ok'])
        self.assertEqual(retry['end_date'], '2026-11-29')
        self.assertEqual(retry['workbook_path'], result['workbook_path'])
        self.assertEqual(len(RangePage.calls), 3)

    def test_retry_changed_or_incomplete_range_rejected_before_client_prepare(self):
        result = self.run_range()
        self.browser.prepare_task.reset_mock()
        for dates in [{'start_date': '2026-11-01', 'end_date': '2026-11-30'},
                      {'start_date': '2026-11-01'}]:
            with self.subTest(dates=dates), self.assertRaises(ValueError):
                self.service.retry_batch(result['manifest_path'], **dates)
        self.browser.prepare_task.assert_not_called()

    def test_retry_manifest_and_row_date_changes_are_rejected(self):
        result = self.run_range()
        original = self.read_manifest(result)
        self.browser.prepare_task.reset_mock()
        for target in ('manifest', 'row'):
            manifest = json.loads(json.dumps(original))
            (manifest if target == 'manifest' else manifest['stores'][0])['end_date'] = '2026-11-30'
            self.write_manifest(result, manifest)
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, '日期范围'):
                self.service.retry_batch(result['manifest_path'])
        self.browser.prepare_task.assert_not_called()

    def test_old_v3_whole_month_is_upgraded_without_changing_dates(self):
        result = self.run_range('2026-11-01', '2026-11-30')
        manifest = self.read_manifest(result)
        manifest['schema_version'] = LEGACY_SCHEMA_VERSION
        for key in ('period_label', 'period_key'):
            manifest.pop(key)
        for row in manifest['stores']:
            for key in ('start_date', 'end_date', 'period_label', 'period_key'):
                row.pop(key)
        self.write_manifest(result, manifest)
        retry = self.service.retry_batch(result['manifest_path'])
        self.assertTrue(retry['ok'])
        upgraded = self.read_manifest(result)
        self.assertEqual(upgraded['schema_version'], SCHEMA_VERSION)
        self.assertEqual((upgraded['start_date'], upgraded['end_date']), ('2026-11-01', '2026-11-30'))
        self.assertEqual(len(RangePage.calls), 3)

    def test_changing_all_manifest_dates_cannot_reuse_old_period_artifacts(self):
        result = self.run_range()
        manifest = self.read_manifest(result)
        replacement = period_metadata('2026-11-01', '2026-11-28')
        manifest.update(replacement)
        manifest['stores'][0].update(replacement)
        self.write_manifest(result, manifest)
        retry = self.service.retry_batch(result['manifest_path'])
        self.assertTrue(retry['ok'])
        self.assertEqual(retry['stores'][0]['attempt'], 2)
        self.assertEqual(RangePage.calls[-3:], [(kind, '2026-11-01', '2026-11-28')
                                              for kind in ('ads', 'affiliate', 'coupon')])

    def test_missing_or_mismatched_hashed_date_proofs_are_not_healthy(self):
        result = self.run_range()
        row = result['stores'][0]
        path = Path(row['metrics_path'])
        original = path.read_text(encoding='utf8')
        for kind in ('ads', 'affiliate', 'coupon'):
            metrics = json.loads(original)
            metrics.pop(kind)
            path.write_text(json.dumps(metrics), encoding='utf8')
            row['artifacts'][str(path)] = compute_sha256(path)
            with self.subTest(kind=kind):
                self.assertFalse(self.service._healthy(row, Path(result['batch_dir'])))
        path.write_text(original, encoding='utf8')
        row['artifacts'][str(path)] = compute_sha256(path)
        audit_path = Path(row['parse_audit_path'])
        audit = json.loads(audit_path.read_text(encoding='utf8'))
        audit['filters']['end_date'] = '2026-11-28'
        audit_path.write_text(json.dumps(audit), encoding='utf8')
        row['artifacts'][str(audit_path)] = compute_sha256(audit_path)
        self.assertFalse(self.service._healthy(row, Path(result['batch_dir'])))

    def test_nonempty_coupon_audit_requires_same_range_even_with_valid_hash(self):
        RangePage.export_dates = ['2026-11-02']
        result = self.run_range()
        self.assertTrue(result['ok'], result['stores'][0].get('note'))
        row = result['stores'][0]
        path = Path(row['parse_audit_path'])
        audit = json.loads(path.read_text(encoding='utf8'))
        audit.pop('end_date')
        path.write_text(json.dumps(audit), encoding='utf8')
        row['artifacts'][str(path)] = compute_sha256(path)
        self.assertFalse(self.service._healthy(row, Path(result['batch_dir'])))

    def test_old_v3_partial_month_manifest_is_not_reinterpreted(self):
        result = self.run_range()
        manifest = self.read_manifest(result)
        manifest['schema_version'] = LEGACY_SCHEMA_VERSION
        self.write_manifest(result, manifest)
        self.browser.prepare_task.reset_mock()
        with self.assertRaisesRegex(ValueError, '日期范围'):
            self.service.retry_batch(result['manifest_path'])
        self.browser.prepare_task.assert_not_called()
