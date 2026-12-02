"""Collector serialization and verification must agree for real-size totals."""
from decimal import Decimal
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from backend.services import lazada_withdrawal_statistics as service


class GroupedAmountTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, cls.withdrawal, _, _ = service._reference_modules()

    def collection(self, currency):
        records = self.withdrawal._serialize_withdrawal_transaction_records([
            dict(transaction_number='synthetic-1', time='12 Nov 2026 09:00:00',
                 raw_amount='-123,456.00', amount_abs=Decimal('123456.00'),
                 remark='Synthetic receipt', raw_remark='Synthetic receipt'),
            dict(transaction_number='synthetic-2', time='19 Nov 2026 09:00:00',
                 raw_amount='-1,234.50', amount_abs=Decimal('1234.50'),
                 remark='Synthetic receipt', raw_remark='Synthetic receipt'),
        ], currency)
        return dict(collection_outcome='complete', transaction_records=records, record_count=2,
                    start_date='2026-11-01', end_date='2026-11-30',
                    trade_time='2026-11-01~2026-11-30', amount='124,690.50', currency=currency)

    def test_real_serializer_grouped_values_validate_for_all_four_currencies(self):
        for currency in ('PHP', 'MYR', 'THB', 'VND'):
            with self.subTest(currency=currency):
                self.assertEqual(self.withdrawal.validate_transaction_record_consistency(self.collection(currency)), (True, ''))

    def test_malformed_grouping_and_nonfinite_amounts_are_rejected(self):
        for value in ('12,34.00', '1,23,456.00', '1.234,56', 'NaN', 'Infinity', '-123456.00'):
            with self.subTest(value=value):
                data = self.collection('VND')
                data['transaction_records'][0]['amount_abs'] = value
                self.assertFalse(self.withdrawal.validate_transaction_record_consistency(data)[0])

    def test_grouped_summary_must_still_equal_exact_detail_sum(self):
        data = self.collection('VND')
        data['amount'] = '124,690.51'
        self.assertFalse(self.withdrawal.validate_transaction_record_consistency(data)[0])

    def test_vietnam_dotted_grouping_exports_exact_signed_amount(self):
        for raw, total in (('-123.456₫', '123,456.00'), ('-123.456,50 VND', '123,456.50')):
            with self.subTest(raw=raw):
                data = self.collection('VND')
                data.update(outcome='complete', collection_complete=True, empty_confirmed=False, record_count=1, amount=total)
                data['transaction_records'] = data['transaction_records'][:1]
                data['transaction_records'][0].update(raw_amount=raw, amount_abs=total)
                task = service.LazadaWithdrawalStatisticsQuery(company='', username='test', password='test', country='VN',
                    start_date='2026-11-01', end_date='2026-11-30', store_names=('Synthetic',))
                with patch.object(self.withdrawal, 'collect_withdrawal_transaction_details', return_value=data):
                    records, _ = service._collect_verified_withdrawals(Mock(), task, self.withdrawal)
                self.assertEqual(records[0]['amount'], -Decimal(total.replace(',', '')))

    def test_excel_readback_detects_amount_and_remark_changes(self):
        from openpyxl import load_workbook
        records = [dict(transaction_time=datetime(2026,11,12,9),type='Withdrawal',amount=Decimal('-123456.50'),remarks='Synthetic receipt')]
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / 'test.xlsx'
            service._write_withdrawal_workbook(file, records, country_name='越南', store_name='Synthetic')
            service.validate_withdrawal_workbook(file, records, country_name='越南', store_name='Synthetic')
            book = load_workbook(file)
            book['提现流水']['C2'] = -123.4565
            book.save(file)
            book.close()
            with self.assertRaisesRegex(RuntimeError, '不一致'):
                service.validate_withdrawal_workbook(file, records, country_name='越南', store_name='Synthetic')

    def test_logs_remove_sso_and_download_query_values(self):
        with tempfile.TemporaryDirectory() as folder:
            progress = []
            logger, file = service._make_logger(Path(folder), progress.append)
            logger.info('SSO: %s', 'https://gsp.lazada-seller.cn/api/tbpass/add?params=synthetic-secret#private')
            for handler in list(logger.handlers):
                handler.close()
                logger.removeHandler(handler)
            for value in (file.read_text(encoding='utf-8'), '\n'.join(progress)):
                self.assertIn('/api/tbpass/add', value)
                self.assertNotIn('synthetic-secret', value)
                self.assertNotIn('private', value)
