from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook

from backend.services.kec_reconciliation import KecQuoteRules, KecReconciliationService
from backend.services.kec_warehouse_evidence import WarehouseBillAudit, load_warehouse_reference, unique_bill_warehouse


class KecWarehouseEvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / '业务凭证.xlsx'

    def reference(self, title, *rows):
        book = Workbook()
        sheet = book.active
        sheet.title = title
        for row in rows:
            sheet.append(row)
        book.save(self.path)
        book.close()
        return load_warehouse_reference(self.path)

    def audit(self, role, reference, headers, rows, warehouse='wh-a'):
        book = Workbook()
        self.addCleanup(book.close)
        source, output = book.active, book.create_sheet()
        source.append(headers)
        for row in rows:
            source.append(row)
        audit = WarehouseBillAudit(output, role, reference, source, warehouse)
        audit.append(['账单行号', *headers, '核对结果'])
        for number, row in enumerate(rows, 2):
            audit.append([number, *row, '正常'])
        return list(output.values)[1:], audit

    def test_duplicate_bill_or_duplicate_evidence_does_not_certify_either_charge(self):
        headers = ['ASN #', '方数']
        reference_headers = ['仓库代码', 'ASN', '实际方数']
        reference = self.reference('卸货明细', reference_headers, ['WH-A', 'A-1', 3])
        output, audit = self.audit('卸货费', reference, headers, [['A-1', 3], ['A-1', 3]])
        self.assertEqual([row[-1] for row in output], ['待确认', '待确认'])
        self.assertEqual(audit.pending, 2)
        reference = self.reference('卸货明细', reference_headers, ['WH-A', 'A-1', 3], ['WH-A', 'A-1', 3])
        output, audit = self.audit('卸货费', reference, headers, [['A-1', 3]])
        self.assertIn('多条凭证', output[0][-2])
        self.assertIn(' / 3', output[0][-4])

    def test_warehouse_must_be_evidenced_and_one_warehouse_cannot_match_another(self):
        reference = self.reference('卸货明细', ['仓库', 'ASN', '实际方数'], ['WH-A', 'A-1', 3], ['WH-B', 'A-1', 4])
        rows, _ = self.audit('卸货费', reference, ['ASN #', '方数', 'Warehouse'], [['A-1', 3, 'WH-A'], ['A-1', 4, 'WH-B']])
        self.assertEqual([row[-1] for row in rows], ['正常', '正常'])
        for bill_warehouse, reason in [('', '仓库名称或代码'), ('wh-c', '仓库与账单不符')]:
            rows, _ = self.audit('卸货费', reference, ['ASN #', '方数'], [['A-1', 3]], bill_warehouse)
            self.assertIn(reason, rows[0][-2])
        no_warehouse = self.reference('卸货明细', ['ASN', '实际方数'], ['A-1', 3])
        rows, _ = self.audit('卸货费', no_warehouse, ['ASN #', '方数'], [['A-1', 3]])
        self.assertEqual(rows[0][-1], '待确认')
        rows, _ = self.audit('卸货费', {}, ['ASN #', '方数'], [['A-1', 3]])
        self.assertIn('未提供', rows[0][-2])

    def test_ceiling_boundary_variance_does_not_pass_a_correctly_repriced_bill(self):
        evidence = self.reference('收货明细', ['仓库', 'ASN', '实际方数'], ['WH-A', 'ASN-X', 1], ['WH-A', 'ASN-Y', 1])
        book = Workbook()
        self.addCleanup(book.close)
        source, output = book.active, book.create_sheet()
        source.append(['日期', 'ASN #', '箱数', '方数', '重量', '备注', '卸货费'])
        for key, volume, charge in [('ASN-X', 1.00005, 54), ('ASN-Y', 1, 27)]:
            source.append(['2026-11-01', key, 1, volume, 1, '', charge])
        audit = WarehouseBillAudit(output, '卸货费', evidence, source, 'wh-a')
        amounts = KecReconciliationService()._write_unloading_sheet(audit, source, KecQuoteRules())
        rows = list(output.values)
        self.assertEqual([r[-1] for r in rows[1:]], ['异常', '正常'])
        self.assertEqual(rows[1][rows[0].index('核价结果')], '正常')
        self.assertIn('0.00005', rows[1][-2])
        self.assertEqual(amounts['卸货费_核对金额'], Decimal(81))
        self.assertEqual(audit.abnormal, 1)

    def test_piece_quantities_are_integers_and_misc_units_must_agree(self):
        stamp = date(2026, 11, 3)
        evidence = self.reference('库存快照', ['仓库', 'SKU', 'ASN', '快照日期', '库存数量'], ['WH-A', 'S', 'A', stamp, 2.5])
        output, _ = self.audit('仓储费', evidence, ['计费时间 (Bill time)', '入库单号', 'SKU Code', '数量 (PCS)'],
                               [[stamp, 'A', 'S', 2.5]])
        self.assertIn('非负整数', output[0][-2])
        evidence = self.reference('杂费明细', ['仓库', '业务单号', '费用说明', '实际数量', '数量单位'],
                                  ['WH-A', 'M1', '退仓费', 2, '件'], ['WH-A', 'M2', '贴标', 2, '箱'])
        output, _ = self.audit('杂费', evidence, ['订单号', '费用说明', '数量', '单位'],
                               [['M1', '退仓费', 2, '箱'], ['M2', '贴标', 2, '张']])
        self.assertEqual([row[-1] for row in output], ['待确认', '待确认'])
        output, _ = self.audit('杂费', evidence, ['订单号', '费用说明', '数量', '单位'],
                               [['M1', '退仓费', 2, 'PCS'], ['M2', '贴标', 2, '箱']])
        self.assertEqual([row[-1] for row in output], ['正常', '正常'])

    def test_unique_scope_inherited_only_for_single_warehouse_bill(self):
        book = Workbook()
        self.addCleanup(book.close)
        sheets = {role: book.create_sheet() for role in ('outbound', 'storage', 'return', 'unloading', 'misc')}
        sheets['outbound'].append(['Warehouse'])
        sheets['outbound'].append(['WH-A'])
        sheets['storage'].append(['计费地点 (Bill location)', '长(CM)', '宽(CM)', '高(CM)', '数量(PCS)'])
        sheets['storage'].append(['WH-A', 1, 1, 1, 1])
        self.assertEqual(unique_bill_warehouse(sheets), 'wh-a')
        sheets['storage'].append(['WH-B', 1, 1, 1, 1])
        self.assertEqual(unique_bill_warehouse(sheets), '')
