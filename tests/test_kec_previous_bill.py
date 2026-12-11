from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from backend.core.mabang_reconciliation_client import MabangLookupResult, MabangOrderInfo, MabangReturnRecord
from backend.services.kec_previous_bill import iter_kec_detail_rows, load_previous_bill, write_cross_month_checks
from backend.services.kec_reconciliation import KecReconciliationService, run_kec_reconciliation
from tests.test_kec_reconciliation import EQUIVALENT_SHEETS, build_bill


class PreviousBillTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.resolve = KecReconciliationService()._resolve_source_sheets

    def bill(self, name, day, *, warehouse='WH-A', client='CLIENT-A', unload=(), outbound=(),
             returns=(), no_asn=False, storage_date=None, storage_warehouse=None):
        book = Workbook()
        book.active.title = 'Invoice'
        storage = book.create_sheet('仓储费')
        storage.append(['长(CM)', '宽(CM)', '高(CM)', '数量(PCS)', '计费时间', '计费地点'])
        if storage_date:
            storage.append([1, 1, 1, 1, storage_date, storage_warehouse])
        sheet = book.create_sheet('卸货费')
        sheet.append(['方数', '非查重字段' if no_asn else 'ASN #'])
        for row in unload:
            sheet.append(row)
        sheet = book.create_sheet('出库+耗材')
        sheet.append(['Tracking Number', 'Order #', 'Order Handovered Date', 'Warehouse', 'Client Code'])
        for order, tracking in outbound:
            sheet.append([tracking, order, day, warehouse, client])
        sheet = book.create_sheet('退件上架费')
        sheet.append(['PO Number', 'ASN Number', 'SKU Code'])
        for row in returns:
            sheet.append(row)
        book.create_sheet('杂费')
        path = self.root / name
        book.save(path)
        book.close()
        return path

    def compare(self, current, previous, current_month=None):
        return load_previous_bill(previous, current_path=current, current_month=current_month,
                                  resolve_sheets=self.resolve)

    def report(self, current, previous):
        comparison = self.compare(current, previous)
        source = load_workbook(current, read_only=True, data_only=True)
        output = Workbook()
        try:
            sheet = output.active
            stats = write_cross_month_checks(sheet, self.resolve(source), comparison, current_file=current)
            rows = iter(sheet.values)
            headers = next(rows)
            return stats, [dict(zip(headers, row)) for row in rows]
        finally:
            output.close()
            source.close()

    def test_previous_calendar_month_matches_each_fee_on_its_own_key_and_source_rows(self):
        previous = self.bill('prior.xlsx', date(2026, 12, 1),
                             unload=[(1, '001'), (), (1, '001'), ('合计', None)],
                             outbound=[('ORDER', 'A'), ('OTHER', 'B')],
                             returns=[('ORDER', 'R', 'SKU1'), ('ORDER', 'R', 'SKU2')])
        current = self.bill('current.xlsx', date(2027, 1, 3),
                            unload=[(1, '001'), (), (1, '1'), (1, 'R')],
                            outbound=[('ORDER', 'NEW'), ('NEW', 'B')],
                            returns=[('NEW', 'R', 'SKU1'), ('NEW', 'R', 'SKU2')])
        stats, rows = self.report(current, previous)
        self.assertEqual(stats['跨月查重_疑似重复行数'], 4)
        self.assertEqual(stats['跨月查重_本月行数'], 7)
        self.assertEqual(stats['跨月查重_待确认行数'], 0)
        self.assertEqual([(row['本月原始行号'], row['查重结果'], row['上月原始行号'])
                          for row in rows[:3]],
                         [(2, '疑似重复', '2, 4'), (4, '未发现跨月重复', ''), (5, '未发现跨月重复', '')])
        self.assertEqual([row['查重结果'] for row in rows[3:5]], ['未发现跨月重复', '疑似重复'])
        self.assertEqual([row['上月原始行号'] for row in rows[5:]], ['2-3', '2-3'])
        self.assertTrue(all(row['上月账单'] == 'prior.xlsx' and row['本月账单'] == 'current.xlsx' for row in rows))

    def test_missing_keys_do_not_match_each_other_and_incomplete_prior_is_visible(self):
        previous = self.bill('prior.xlsx', date(2026, 10, 1), unload=[(2, None)], outbound=[('O', 'T')])
        current = self.bill('current.xlsx', date(2026, 11, 1), unload=[(1, None), (2, 'NEW')],
                            outbound=[('O', 'T')], returns=[('O', 1234567890123456, 'SKU')])
        stats, rows = self.report(current, previous)
        self.assertEqual(stats['跨月查重_疑似重复行数'], 1)
        self.assertEqual(stats['跨月查重_待确认行数'], 3)
        self.assertEqual(rows[2]['查重结果'], '上月待确认')
        self.assertEqual(rows[2]['上月原始行号'], 2)
        self.assertEqual(rows[0]['查重结果'], rows[1]['查重结果'])
        self.assertIn('上月', rows[1]['核对说明（全账单）'])
        self.assertEqual(rows[-1]['查重结果'], '待确认')

    def test_missing_header_or_missing_bill_remain_unverified(self):
        previous = self.bill('prior.xlsx', date(2026, 10, 1), unload=[(1, 'K')], no_asn=True,
                             outbound=[('O', 'T')])
        current = self.bill('current.xlsx', date(2026, 11, 1), unload=[(1, 'K')], outbound=[('O', 'T')])
        stats, rows = self.report(current, previous)
        self.assertEqual(rows[0]['查重结果'], '待确认')
        self.assertIn('列', rows[0]['核对说明（全账单）'])
        stats, rows = self.report(current, None)
        self.assertEqual(stats['跨月查重_待确认行数'], 2)
        self.assertEqual(stats['跨月查重_上月账单'], '')
        self.assertTrue(all('未提供' in row['核对说明（全账单）'] for row in rows))

    def test_refuses_identical_file_wrong_month_wrong_warehouse_and_client(self):
        current = self.bill('current.xlsx', date(2027, 1, 1), outbound=[('O', 'T')])
        with self.assertRaisesRegex(ValueError, '同一个文件'):
            self.compare(current, current)
        for day, warehouse, client, message in [
            (date(2026, 11, 1), 'WH-A', 'CLIENT-A', '2026-12'),
            (date(2026, 12, 1), 'WH-B', 'CLIENT-A', '仓库'),
            (date(2026, 12, 1), 'WH-A', 'CLIENT-B', '客户代码'),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                previous = self.bill('previous.xlsx', day, warehouse=warehouse, client=client, outbound=[('O', 'T')])
                self.compare(current, previous)

    def test_unknown_warehouse_never_clears_rows(self):
        previous = self.bill('prior.xlsx', date(2026, 10, 1), warehouse=None, outbound=[('O', 'T')])
        current = self.bill('current.xlsx', date(2026, 11, 1), outbound=[('O', 'T2')])
        stats, rows = self.report(current, previous)
        self.assertEqual(stats['跨月查重_待确认行数'], 1)
        self.assertIn('单仓', rows[0]['核对说明（全账单）'])

    def test_month_and_warehouse_can_come_from_storage_when_no_shipments(self):
        previous = self.bill('prior.xlsx', None, unload=[(1, 'ASN')], storage_date=date(2026, 10, 1), storage_warehouse='WH-A')
        current = self.bill('current.xlsx', None, unload=[(1, 'ASN')], storage_date=date(2026, 11, 1), storage_warehouse='WH-A')
        stats, rows = self.report(current, previous)
        self.assertEqual(stats['跨月查重_疑似重复行数'], 1)
        self.assertEqual(rows[0]['查重结果'], '疑似重复')

    def test_labeled_footer_is_excluded_but_a_zero_or_a_sku_named_total_is_retained(self):
        rows = [(None, ''), (0, None), ('Total:', 4), ('编号', 'Total', 5), (None, '合计', '2.50', 'CNY'),
                (None, None, None, None, 'Total Amount：', 54, None)]
        self.assertEqual(list(iter_kec_detail_rows(rows)), [(3, rows[1]), (5, rows[3])])

    def test_report_without_previous_file_does_not_revalidate_months(self):
        current = self.bill('current.xlsx', date(2026, 11, 1), outbound=[('O1', 'T1')])
        book = load_workbook(current)
        book['出库+耗材'].append(['T2', 'O2', date(2026, 10, 1), 'WH-A', 'CLIENT-A'])
        book['卸货费'].append([0, None])
        book.save(current)
        book.close()
        stats, rows = self.report(current, None)
        self.assertEqual(stats['跨月查重_本月行数'], 3)
        self.assertTrue(all(row['查重结果'] == '待确认' for row in rows))

    def test_complete_report_keeps_charges_and_shows_actual_receipt_gap_on_cross_month_hits(self):
        paths = []
        for month in (10, 11):
            path = build_bill(self.root / f'bill-{month}.xlsx', [])
            book = load_workbook(path)
            inbound = book[EQUIVALENT_SHEETS['unloading']]
            inbound.append(['日期', 'ASN #', '箱数', '方数', '备注', '卸货费'])
            inbound.append([date(2026, month, 4), 'ASN-UNLOAD', 1, 1, '', 27])
            outbound = book[EQUIVALENT_SHEETS['outbound']]
            headers = [f'列{i}' for i in range(29)]
            headers[:3] = ['Warehouse', 'Client', 'Client Code']
            headers[4:7] = ['Order Handovered Date', 'Order #', 'Tracking Number']
            headers[8], headers[28] = 'Order Handover QTY', 'Total Amount'
            outbound.append(headers)
            row = [None] * len(headers)
            row[:3], row[4:7] = ['WH-A', '客户甲', 'CLIENT-A'], [date(2026, month, 5), 'ORDER-A', 'TRACK-A']
            row[8], row[25], row[28] = 1, 1.8, 1.8
            outbound.append(row)
            returns = book[EQUIVALENT_SHEETS['return']]
            headers = [f'列{i}' for i in range(21)]
            headers[5:9] = ['ASN #', 'PO Number', 'Is Return', 'SKU Code']
            headers[10], headers[20] = 'Actual QTY', 'Amount'
            returns.append(headers)
            for fee in (3, 0):
                row = [None] * len(headers)
                row[5:9], row[10], row[20] = ['ASN-RETURN', 'ORDER-R', 'Y', 'SKU-1'], 2, fee
                returns.append(row)
            book[EQUIVALENT_SHEETS['misc']].append(['日期', '订单', '数量', '费用说明', '总费用'])
            book.save(path)
            book.close()
            paths.append(path)

        receipt_path = self.root / 'warehouse-receipts.xlsx'
        book = Workbook()
        book.active.title = '已上架流水'
        book.active.append(['ASN #', '订单号', '库存SKU', '实际入库上架数量', '上架流水号'])
        book.active.append(['ASN-RETURN', 'ORDER-R', 'SKU-1', 3, 'PUTAWAY-001'])
        book.save(receipt_path)
        book.close()
        warehouse_path = self.root / 'warehouse-unloading.xlsx'
        book = Workbook()
        book.active.title = '卸货明细'
        book.active.append(['ASN #', '仓库代码', '实际方数'])
        book.active.append(['ASN-UNLOAD', 'WH-A', 1])
        book.save(warehouse_path)
        book.close()
        outbound_order = MabangOrderInfo('TRACK-A', 'ORDER-A', express_time='2026-11-05',
                                        raw_data={'order_ellipsis_title': '商品种类：1，商品个数：1'})
        returned = MabangReturnRecord('ASN-RETURN', 'ORDER-R', return_order_no='RET-001', return_status='已处理')
        lookup = MabangLookupResult('ASN-RETURN', return_records=[returned])
        with (patch.object(KecReconciliationService, '_fetch_outbound_orders', return_value=({'ORDER-A': outbound_order}, {})),
              patch.object(KecReconciliationService, '_fetch_return_lookups', return_value={'ASN-RETURN': lookup}),
              patch('httpx.Client.send', side_effect=AssertionError('offline ERP fixture'))):
            result = run_kec_reconciliation({'username': 'fixture', 'password': 'fixture',
                                             'input_file': str(paths[1]), 'previous_bill_file': str(paths[0]),
                                             'return_receipt_file': str(receipt_path),
                                             'warehouse_reference_file': str(warehouse_path),
                                             'output_dir': str(self.root / 'out')})

        book = load_workbook(result.output_file, read_only=True, data_only=True)
        self.addCleanup(book.close)

        def records(title):
            rows = iter(book[title].values)
            labels = next(rows)
            return [dict(zip(labels, row)) for row in rows]

        duplicates = records('跨月查重')
        self.assertEqual([row['费用'] for row in duplicates], ['卸货费', '出库费', '退件费', '退件费'])
        self.assertEqual([row['上月原始行号'] for row in duplicates], ['2', '2', '2-3', '2-3'])
        self.assertTrue(all(row['查重结果'] == '疑似重复' for row in duplicates))
        self.assertEqual(result.summary['跨月查重_疑似重复行数'], 4)
        unloading = records('卸货费核对')[0]
        self.assertEqual(unloading['卸货费'], 27)
        self.assertEqual([unloading[key] for key in ('核价结果', '马帮核验', '本月核对结果', '跨月查重结果', '核对结果')],
                         ['正常', '一致', '正常', '疑似重复', '待确认'])
        self.assertEqual(unloading['上月原始行号'], '2')
        outbound = records('出库耗材核对')[0]
        self.assertEqual(outbound['Total Amount'], 1.8)
        self.assertEqual([outbound[key] for key in ('本月核对结果', '跨月查重结果', '上月原始行号', '核对结果')],
                         ['正常', '疑似重复', '2', '待确认'])
        fees = records('退件上架费核对')
        self.assertEqual([row['账单行号'] for row in fees], [2, 3])
        self.assertEqual([row['Amount'] for row in fees], [3, 0])
        self.assertEqual([row['核对上架费'] for row in fees], [3, 0])
        self.assertEqual([row['入库上架数量'] for row in fees], [3, None])
        self.assertEqual(fees[0]['账单同组SKU件数'], 4)
        self.assertEqual(fees[0]['数量差额（账单－上架）'], 1)
        self.assertEqual(fees[0]['上架数量核对'], '数量不符')
        self.assertEqual(fees[0]['马帮退货单号'], 'RET-001')
        self.assertIn(receipt_path.name, fees[0]['上架数量凭证'])
        self.assertEqual([(row['跨月查重结果'], row['上月原始行号'], row['核对结果']) for row in fees],
                         [('疑似重复', '2-3', '异常'), ('疑似重复', '2-3', '异常')])
        for section, pending, abnormal in [('卸货费', 1, 0), ('出库+耗材', 1, 0), ('退件上架费', 0, 2)]:
            self.assertEqual((result.summary[f'{section}_待确认数'], result.summary[f'{section}_异常数']),
                             (pending, abnormal))
        for section, amount in [('卸货费', '27'), ('出库+耗材', '1.8'), ('退件上架费', '3')]:
            self.assertEqual(result.summary[f'{section}_账单金额'], Decimal(amount))
            self.assertEqual(result.summary[f'{section}_核对金额'], Decimal(amount))
