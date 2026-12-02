import csv
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
import zipfile
from unittest.mock import MagicMock, patch

from openpyxl import Workbook
from backend.services.lazada_ads_monthly_download import DownloadError, parse_coupon_file, compute_sha256
from backend.services.lazada_ads_monthly_verify import verify_daily_spend
from backend.core.ziniao_browser import ZiniaoBrowserError, ZiniaoClickNotDispatchedError
from backend.services.lazada_ads_monthly_page import monthly_entry_host, LazadaMonthlyPageAdapter
from tests.lazada_ads_monthly_fixtures import COUPON_HEADERS, coupon_row


class NativeExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def daily(self, rows=None, *, kind='ads', dimension=False):
        book = Workbook()
        if kind == 'ads':
            book.active.append(['Data Type: Storewide Overview'])
        book.active.append(['Date', 'Spend'])
        for row in rows or [['20261101', '1.01'], ['20261102', '2.02']]:
            book.active.append(row)
        path = self.root/'daily.xlsx'
        book.save(path)
        book.close()
        if dimension:
            with zipfile.ZipFile(path) as src:
                contents = {n: src.read(n) for n in src.namelist()}
            import re
            contents['xl/worksheets/sheet1.xml'] = re.sub(rb'<dimension ref="[^"]+"', b'<dimension ref="A1"', contents['xl/worksheets/sheet1.xml'])
            with zipfile.ZipFile(path, 'w') as dest:
                for name, data in contents.items():
                    dest.writestr(name, data)
        return path

    def verify(self, path, amount='3.03', kind='ads'):
        return verify_daily_spend(path, '2026-11-01', '2026-11-02', Decimal(amount), kind=kind, currency='THB')

    def test_actual_cells_ignore_wrong_dimension_without_changing_original(self):
        path = self.daily(dimension=True)
        checksum = compute_sha256(path)
        result = self.verify(path)
        self.assertEqual(result['day_count'], 2)
        self.assertEqual(result['spend_sum'], '3.03')
        self.assertEqual(compute_sha256(path), checksum)

    def test_missing_duplicate_outside_dates_even_with_same_sum_are_rejected(self):
        for rows in ([['20261101', '3.03']], [['20261101', '1.01'], ['20261101', '2.02']],
                     [['20261031', '1.01'], ['20261102', '2.02']]):
            with self.subTest(rows=rows), self.assertRaises(DownloadError):
                self.verify(self.daily(rows))

    def test_card_mismatch_is_not_silently_replaced_with_export(self):
        with self.assertRaises(DownloadError) as error:
            self.verify(self.daily(), '1.01')
        self.assertEqual(error.exception.code, 'spend_mismatch')

    def test_insight_export_and_ad_export_are_not_interchangeable(self):
        path = self.daily(kind='affiliate_insight')
        self.assertTrue(self.verify(path, kind='affiliate_insight')['verified'])
        with self.assertRaises(DownloadError):
            self.verify(path)

    def test_formula_and_shortened_spend_rejected(self):
        for value in ('=1+1', '2K', None):
            with self.subTest(value=value), self.assertRaises(DownloadError):
                self.verify(self.daily([['20261101', value], ['20261102', '1.03']]))

    def test_equal_foreign_currency_amount_cannot_pass_thb_verification(self):
        with self.assertRaises(DownloadError):
            self.verify(self.daily([['20261101', 'SGD 1.01'], ['20261102', '2.02']]))

    def coupon(self, *, ui_change=None, original_change=None, proof=True):
        rows = [coupon_row('2026-10-31', '9.75'), coupon_row('2026-11-02', '10.25')]
        evidence = {'all_pages_verified':True, 'page_count':2, 'start_date':'2026-11-01',
                    'end_date':'2026-11-29', 'expected_count':1, 'headers':COUPON_HEADERS,
                    'rows':deepcopy(rows[1:])}
        if ui_change:
            ui_change(evidence)
        if original_change:
            original_change(rows)
        path = self.root/'coupons.csv'
        with path.open('w', newline='', encoding='utf8') as stream:
            csv.writer(stream).writerows([COUPON_HEADERS, *rows])
        checksum = compute_sha256(path)
        result = parse_coupon_file(path, start_date='2026-11-01', end_date='2026-11-29',
                                   filters_verified=True, expected_count=1, currency='THB',
                                   page_evidence=evidence if proof else None)
        self.assertEqual(compute_sha256(path), checksum)
        return result

    def test_outside_rows_excluded_only_after_full_field_reconciliation(self):
        amount, audit = self.coupon()
        self.assertEqual(amount, Decimal('10.25'))
        self.assertEqual(audit.excluded_rows_count, 1)
        self.assertEqual(audit.detail_rows_count, 1)
        self.assertEqual(audit.min_date, '2026-11-02')
        self.assertTrue(audit.page_reconciliation['all_fields_match'])
        self.assertEqual(audit.page_reconciliation['excluded_out_of_range'][0][0], '2026-10-31 08:00:00')
        with self.assertRaises(DownloadError):
            self.coupon(proof=False)

    def test_equal_amount_but_changed_other_fields_are_rejected(self):
        for i, value in ((0,'2026-11-02 08:00:01'), (1,'Cash'), (2,'Spend'), (4,'Other'),
                         (5,'Other'), (6,'Other'), (7,'FAILED')):
            with self.subTest(column=i), self.assertRaises(DownloadError):
                self.coupon(ui_change=lambda e: e['rows'][0].__setitem__(i, value))

    def test_incomplete_page_range_and_duplicate_export_rejected(self):
        for mutation in (lambda e: e.update(all_pages_verified=False),
                         lambda e: e.update(start_date='2026-10-01'),
                         lambda e: e.update(expected_count=2)):
            with self.assertRaises(DownloadError):
                self.coupon(ui_change=mutation)
        with self.assertRaises(DownloadError):
            self.coupon(original_change=lambda rows: rows.append(rows[-1]))

    def test_unrelated_wrong_currency_row_not_discarded_as_date_noise(self):
        with self.assertRaises(DownloadError):
            self.coupon(original_change=lambda rows: rows[0].__setitem__(3, 'SGD 9.75'))

    def test_crossborder_routing_requires_country_and_platform(self):
        self.assertEqual(monthly_entry_host({'country':'TH','platform':'Lazada-全球(CN)'}), 'sellercenter-th.lazada-seller.cn')
        self.assertEqual(monthly_entry_host({'country':'TH','platform':'Lazada-泰国'}), 'sellercenter.lazada.co.th')

    def test_calendar_unmount_is_accepted_only_after_endpoint_is_committed(self):
        for actual, still_open, accepted in (
                ('01/11/2026 - 29/11/2026', False, True),
                ('01/11/2026 - 30/11/2026', False, False),
                ('01/11/2026 - 29/11/2026', True, False)):
            with self.subTest(actual=actual, still_open=still_open):
                browser = MagicMock()
                browser.input_text.side_effect = ZiniaoBrowserError('input unmounted')
                page = LazadaMonthlyPageAdapter(browser, 'example', 'TH')
                page.read = MagicMock(side_effect=[actual, still_open])
                if accepted:
                    page.input_calendar_endpoint('#date', '29/11/2026', '#range', 1)
                else:
                    with self.assertRaises(ZiniaoBrowserError):
                        page.input_calendar_endpoint('#date', '29/11/2026', '#range', 1)
                browser.input_text.assert_called_once()

    def test_auth_error_never_becomes_calendar_success(self):
        browser = MagicMock()
        browser.input_text.side_effect = ZiniaoBrowserError('expired', auth=True)
        page = LazadaMonthlyPageAdapter(browser, 'example', 'TH')
        page.read = MagicMock()
        with self.assertRaises(ZiniaoBrowserError):
            page.input_calendar_endpoint('#date', '29/11/2026', '#range', 1)
        page.read.assert_not_called()

    def simulate_rc_calendar(self, *, ignore_first=False, never_commit=False):
        page = LazadaMonthlyPageAdapter(MagicMock(), 'example', 'TH')
        state = {'parts':['03/11/2026','02/12/2026'], 'open':False, 'time':0, 'pending':None, 'inputs':0}
        def read(script):
            return ' - '.join(state['parts']) if '?.value' in script else state['open']
        def click(selector):
            state['open'] = selector == '#range'
            if not state['open']:
                state['pending'] = None  # Blur before commit loses the controlled value.
        def enter(target, value, selector, index):
            state['inputs'] += 1
            if not never_commit and not (ignore_first and state['inputs'] == 1):
                state['pending'] = (index, value, state['time'] + 1)
        def sleep(seconds):
            state['time'] += seconds
            if state['pending'] and state['time'] >= state['pending'][2]:
                i, value, _ = state['pending']
                state['parts'][i] = value
                state['pending'], state['open'] = None, False
        page.read, page.click = read, click
        page.element = lambda *args, **kwargs: '#input'
        page.input_calendar_endpoint = enter
        with patch('backend.services.lazada_ads_monthly_page.time.sleep', side_effect=sleep), patch(
                'backend.services.lazada_ads_monthly_page.time.monotonic', side_effect=lambda: state['time']):
            if never_commit:
                with self.assertRaisesRegex(ZiniaoBrowserError, '日期提交未生效'):
                    page.select_date_range_rc('#range', '2026-11-01', '2026-11-30', '#close')
            else:
                self.assertEqual(page.select_date_range_rc('#range', '2026-11-01', '2026-11-30', '#close'),
                                 '01/11/2026 - 30/11/2026')
        return state

    def test_rc_calendar_waits_for_committed_state_before_blurring(self):
        self.assertEqual(self.simulate_rc_calendar()['inputs'], 2)

    def test_rc_calendar_retries_only_observed_unapplied_date_once(self):
        self.assertEqual(self.simulate_rc_calendar(ignore_first=True)['inputs'], 3)

    def test_rc_calendar_stops_after_two_unapplied_edits(self):
        self.assertEqual(self.simulate_rc_calendar(never_commit=True)['inputs'], 2)

    def test_late_promotion_allows_same_date_to_be_reentered_after_dismissal(self):
        browser = MagicMock()
        browser.input_text.side_effect = [ZiniaoBrowserError('covered'), None]
        page = LazadaMonthlyPageAdapter(browser, 'example', 'ID')
        page.element = MagicMock(side_effect=['#old-input', '#replacement-input'])
        page.dismiss_overlays = MagicMock()
        page.read = MagicMock(side_effect=[True, False, '2026-11-01'])
        with patch('backend.services.lazada_ads_monthly_page.time.sleep'):
            page.input_date_ant('#range input', '2026-11-01')
        self.assertEqual(browser.input_text.call_count, 2)
        self.assertEqual(browser.input_text.call_args.args, ('example', '#replacement-input', '2026-11-01'))
        self.assertEqual(page.evidence['date_input_recoveries'], [{'value':'2026-11-01','reason':'late_dialog'}])

    def test_date_input_without_observed_dialog_or_with_auth_failure_is_not_replayed(self):
        for auth in (False, True):
            browser = MagicMock()
            browser.input_text.side_effect = ZiniaoBrowserError('failed', auth=auth)
            page = LazadaMonthlyPageAdapter(browser, 'example', 'ID')
            page.element = MagicMock(return_value='#input')
            page.dismiss_overlays = MagicMock()
            page.read = MagicMock(return_value=False)
            with self.subTest(auth=auth), self.assertRaises(ZiniaoBrowserError):
                page.input_date_ant('#range input', '2026-11-01')
            browser.input_text.assert_called_once()
            if auth:
                page.read.assert_not_called()

    def test_late_dialog_date_recovery_is_bounded(self):
        browser = MagicMock()
        browser.input_text.side_effect = ZiniaoBrowserError('covered')
        page = LazadaMonthlyPageAdapter(browser, 'example', 'ID')
        page.element = MagicMock(return_value='#input')
        page.dismiss_overlays = MagicMock()
        page.read = MagicMock(side_effect=[True, False])
        with self.assertRaises(ZiniaoBrowserError):
            page.input_date_ant('#range input', '2026-11-01')
        self.assertEqual(browser.input_text.call_count, 2)

    def test_disappeared_promotion_close_is_rechecked_only_before_click_dispatch(self):
        page = LazadaMonthlyPageAdapter(MagicMock(), 'example', 'VN')
        page.element = MagicMock(side_effect=['#old-close', None, None, None, None])
        page.browser.click.side_effect = ZiniaoClickNotDispatchedError('detached')
        with patch('backend.services.lazada_ads_monthly_page.time.sleep'):
            page.dismiss_overlays()
        page.browser.click.assert_called_once()
        self.assertEqual(page.element.call_count, 5)

    def test_uncertain_close_click_is_not_replayed(self):
        page = LazadaMonthlyPageAdapter(MagicMock(), 'example', 'VN')
        page.element = MagicMock(return_value='#close')
        page.browser.click.side_effect = ZiniaoBrowserError('unknown dispatch result')
        with self.assertRaises(ZiniaoBrowserError):
            page.dismiss_overlays()
        page.browser.click.assert_called_once()

    def test_ant_date_waits_for_commit_and_bounds_reverted_edits(self):
        for mode, expected_calls in (('delayed', 1), ('reverted', 2), ('never_commits', 2)):
            state = {'time':0, 'calls':0, 'pending':None, 'value':'2026-11-25'}
            page = LazadaMonthlyPageAdapter(MagicMock(), 'example', 'TH')
            page.element = MagicMock(return_value='#input')
            page.dismiss_overlays = MagicMock()
            def enter(*args, **kwargs):
                state['calls'] += 1
                if mode == 'delayed' or (mode == 'reverted' and state['calls'] == 2):
                    state['pending'] = state['time'] + 1
            def read(script):
                if state['pending'] is not None and state['time'] >= state['pending']:
                    state['value'] = '2026-11-01'
                return state['value']
            def sleep(seconds):
                state['time'] += seconds
            page.browser.input_text.side_effect = enter
            page.read = read
            with self.subTest(mode=mode), patch('backend.services.lazada_ads_monthly_page.time.sleep', side_effect=sleep), patch(
                    'backend.services.lazada_ads_monthly_page.time.monotonic', side_effect=lambda: state['time']):
                if mode == 'never_commits':
                    with self.assertRaisesRegex(ZiniaoBrowserError, '日期输入未生效'):
                        page.input_date_ant('#range input', '2026-11-01')
                else:
                    page.input_date_ant('#range input', '2026-11-01')
                    self.assertEqual(state['value'], '2026-11-01')
            self.assertEqual(state['calls'], expected_calls)


if __name__ == '__main__':
    unittest.main()
