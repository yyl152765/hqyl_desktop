import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from openpyxl import Workbook

from backend.core.mabang_reconciliation_client import (
    MabangClient, MabangLookupResult, MabangOrderInfo, MabangRefundRecord, MabangReturnRecord,
)
from backend.services.kec_reconciliation import KecQuoteRules, KecReconciliationJob, KecReconciliationService
from backend.services.kec_return_receipts import ReturnKey, load_return_receipts


class KecReturnReceiptsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def receipts(self, header, rows):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = '入库记录'
        sheet.append(header)
        for row in rows:
            sheet.append(row)
        path = self.root / '上架明细.xlsx'
        workbook.save(path)
        workbook.close()
        return load_return_receipts(path)

    def test_absent_duplicate_invalid_and_confirmed_zero_are_distinct(self):
        receipts = self.receipts(['ASN #', '库存SKU', '实际入库上架数量'], [
            ['A', 'X', 0], ['B', 'X', ''], ['C', 'X', 2], ['C', 'X', 3], ['D', 'X', '3 pcs'],
        ])
        keys = [ReturnKey(asn, 'PO', 'X') for asn in 'ABCDE']
        matches = receipts.match(keys)
        self.assertEqual([matches[key].quantity for key in keys], [0, None, None, None, None])
        self.assertIn('行 2', matches[keys[0]].source)
        self.assertIn('多行', matches[keys[2]].note)
        self.assertIn('未找到', matches[keys[4]].note)

    def test_receipt_requires_unique_compatible_anchors_and_sku(self):
        receipts = self.receipts(['ASN #', '订单号', '库存SKU', '入库上架数量'], [
            ['A', 'P', 'X', 3], [None, 'Q', 'X', 7],
        ])
        keys = [ReturnKey('A', 'wrong', 'X'), ReturnKey('A', 'P', 'Y'),
                ReturnKey('C', 'Q', 'X'), ReturnKey('D', 'Q', 'X')]
        self.assertTrue(all(match.quantity is None for match in receipts.match(keys).values()))
        exact = ReturnKey('A', 'P', 'X')
        self.assertEqual(receipts.match([exact])[exact].quantity, 3)
        with self.assertRaisesRegex(ValueError, '实际上架|实际入库上架'):
            self.receipts(['ASN #', 'SKU', 'Actual QTY'], [['A', 'X', 3]])

    def test_split_putaways_can_be_summed_using_unique_transactions(self):
        receipts = self.receipts(['ASN #', 'SKU', '入库上架数量', '上架流水号'], [
            ['A', 'X', 1, 'LINE-1'], ['A', 'X', 2, 'LINE-2'],
            ['B', 'X', 2, 'LINE-3'], ['B', 'X', 2, 'LINE-3'],
        ])
        keys = [ReturnKey(asn, '', 'X') for asn in ('A', 'B')]
        matches = receipts.match(keys)
        self.assertEqual(matches[keys[0]].quantity, 3)
        self.assertIn('2、3', matches[keys[0]].source)
        self.assertIsNone(matches[keys[1]].quantity)

    def test_warehouse_filtered_receipts_never_confirm_another_warehouses_quantity(self):
        receipts = self.receipts(['ASN #', '库存SKU', '入库上架数量', '仓库(Warehouse)', '上架流水号'], [
            ['A', 'X', 0, 'WRONG', 'W1'], ['A', 'X', 3, 'KEC', 'K1'],
            ['B', 'X', 0, 'WRONG', 'W2'], ['C', 'X', 0, None, 'U1'],
            ['D', 'X', 2, 'KEC', 'CLASH'], ['D', 'X', 2, 'WRONG', 'CLASH'],
            ['E', 'X', 1, 'KEC', 'K3'], ['E', 'X', 0, None, 'U2'],
        ])
        book = Workbook()
        self.addCleanup(book.close)
        bill = book.active
        bill.append(['ASN #', 'PO Number', 'SKU Code', 'Is Return', 'Actual QTY', 'Amount', 'Warehouse'])
        for asn, warehouse, qty in [('A', 'KEC', 3), ('A', 'WRONG', 0), ('B', 'KEC', 0), ('C', 'KEC', 0),
                                    ('A', None, 3), ('D', 'KEC', 2), ('E', 'KEC', 1)]:
            bill.append([asn, asn, 'X', 'Y', qty, 2, warehouse])
        service = KecReconciliationService()
        _, totals = service._read_return_identifiers(bill)
        output = book.create_sheet()
        lookup = {asn: MabangLookupResult(asn, return_records=[MabangReturnRecord(asn, asn)]) for asn in 'ABCDE'}
        service._write_return_sheet(output, bill, KecQuoteRules(), totals, lookup, receipts=receipts, bill_warehouse='kec')
        rows = list(output.values)
        details = [dict(zip(rows[0], row)) for row in rows[1:]]
        self.assertEqual([d['入库上架数量'] for d in details], [3, 0, None, None, None, None, None])
        self.assertEqual([d['上架数量核对'] for d in details], ['一致', '一致', '待确认', '待确认', '待确认', '待确认', '待确认'])
        self.assertIn('仓库不符', details[2]['核对说明'])
        self.assertIn('仓库不明', details[4]['核对说明'])
        self.assertIn('流水号', details[5]['核对说明'])

    def test_bill_records_all_details_and_never_counts_same_receipt_twice(self):
        receipts = self.receipts(['PO Number', 'SKU Code', '入库上架数量'], [
            ['P', 'X', 2], ['P', 'Y', 0],
        ])
        book = Workbook()
        self.addCleanup(book.close)
        bill = book.active
        bill.append(['ASN #', 'PO Number', 'SKU Code', 'Is Return', 'Actual QTY', 'Amount'])
        bill.append(['A', 'P', 'X', 'Y', 1, 2])
        bill.append([None] * 6)
        bill.append(['A', 'P', 'X', 'Y', 2, 0])
        bill.append(['A', 'P', 'Y', 'Y', 0, 0])
        bill.append(['B', 'Q', 'Z', 'Y', 1, 2])
        service = KecReconciliationService()
        _, totals = service._read_return_identifiers(bill)
        refunds = [MabangRefundRecord('Q', refund_order_no='REFUND-Q')]
        lookups = {'A': MabangLookupResult('A', MabangOrderInfo('A', 'P', platform_order_status='CANCELLED'),
                                         return_records=[MabangReturnRecord('A', 'P', return_order_no='RET-P')]),
                   'B': MabangLookupResult('B', MabangOrderInfo('B', 'Q', platform_order_status='CANCELLED'),
                                         refund_records=refunds)}
        output = book.create_sheet()
        stats = service._write_return_sheet(output, bill, KecQuoteRules(), totals, lookups, receipts=receipts)
        rows = list(output.values)
        details = [dict(zip(rows[0], row)) for row in rows[1:]]
        self.assertEqual([r['账单行号'] for r in details], [2, 4, 5, 6])
        self.assertEqual([r['入库上架数量'] for r in details], [2, None, 0, None])
        self.assertEqual([r['数量差额（账单－上架）'] for r in details], [1, None, 0, None])
        self.assertEqual([r['核对结果'] for r in details], ['异常', '异常', '正常', '待确认'])
        self.assertEqual(details[-1]['马帮退款单号'], 'REFUND-Q')
        self.assertEqual(stats['退件上架数量_待确认行数'], 1)
        self.assertEqual(stats['退件上架数量_差异行数'], 2)

    def test_cancelled_order_falls_back_to_exact_po_and_samples_only_requested_asns(self):
        job = KecReconciliationJob('user', 'password', self.root / 'bill.xlsx', self.root)
        other = MabangLookupResult('A', MabangOrderInfo('A', 'OTHER'),
                                   return_records=[MabangReturnRecord('A', 'OTHER', return_order_no='wrong')])
        cancelled = MabangOrderInfo('ORIGINAL', 'P', platform_order_status='CANCELLED')
        refund = MabangRefundRecord('P', refund_order_no='REFUND')
        with patch('backend.services.kec_reconciliation.MabangLookupCoordinator') as coordinator, \
                patch('backend.services.kec_reconciliation.MabangClient') as client_class:
            coordinator.return_value.lookup_tracking_numbers.return_value = {'A': other}
            client = client_class.return_value.__enter__.return_value
            client.search_orders_by_platform_order_ids.return_value = {'P': cancelled}
            client.search_refunds_by_platform_order_id.return_value = [refund]
            results = KecReconciliationService()._fetch_return_lookups(
                job=job, tracking_numbers=['A'], orders_by_tracking={'A': {'P'}, 'UNSAMPLED': {'OTHER-PO'}})
        client.search_orders_by_platform_order_ids.assert_called_once_with(['P'], batch_size=job.order_batch_size)
        self.assertEqual(results['A', 'P'].order, cancelled)
        self.assertFalse(results['A', 'P'].has_return_hit)
        self.assertTrue(results['A', 'P'].has_refund_hit)

    def test_fuzzy_order_result_does_not_count_as_a_tracking_hit(self):
        with MabangClient('https://example.invalid') as client:
            response = MagicMock()
            response.json.return_value = {'success': True, 'orderDataList': [{'trackNumber': 'ABCX'}]}
            with patch.object(client, '_ensure_order_context'), patch.object(client.client, 'post', return_value=response):
                self.assertIsNone(client.search_order_by_tracking_number('ABC'))
