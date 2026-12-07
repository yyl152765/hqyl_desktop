from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from openpyxl import load_workbook

from backend.services.temu_financial_ranges import export_financial_parts, picker_date_ranges
from backend.services.temu_financial_workbook import inspect_workbook, merge_range_workbooks, file_sha256
from backend.services.temu_financial_gateway import TemuFinancialGateway
from tests.test_temu_financial_workbook import make_workbook


class FinancialRangeTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def collect(self, first, last, directory):
        path = make_workbook(directory / 'global.xlsx', {
            '结算': [['订单号', '金额'], ['001', 1.25]],
            '费用': [['业务号', '费用'], ['=literal', -2]], '空表': [],
        })
        return {'path': str(path), 'evidence': {'seller': 'Seller', 'start_date': first.isoformat(),
                'end_date': last.isoformat(), 'download_label': '下载财务明细(全球)'}}

    def test_full_period_is_contiguous_and_no_segment_exceeds_31_days(self):
        self.assertEqual(picker_date_ranges(date(2026,11,1),date(2026,12,7)),
                         [(date(2026,11,1),date(2026,11,30)),(date(2026,12,1),date(2026,12,7))])
        start, end = date(2024,1,17), date(2025,3,4)
        ranges = picker_date_ranges(start,end)
        self.assertEqual(ranges[0][0],start); self.assertEqual(ranges[-1][1],end)
        for previous,current in zip(ranges,ranges[1:]): self.assertEqual(previous[1]+timedelta(days=1),current[0])
        self.assertTrue(all((b-a).days<=30 for a,b in ranges))

    def test_segments_keep_all_sheets_text_types_numbers_formats_and_original_hashes(self):
        result=export_financial_parts(self.collect,date(2026,11,1),date(2026,12,7),self.root,'Seller')
        self.assertEqual(result['evidence']['row_count'],4)
        self.assertEqual(result['evidence']['sheet_count'],3)
        info=inspect_workbook(result['path'])
        self.assertEqual(info.sheet_order,('结算','费用','空表'))
        for segment in result['evidence']['segments']:
            self.assertEqual(file_sha256(self.root/segment['raw_file']),segment['sha256'])
        book=load_workbook(result['path']); self.addCleanup(book.close)
        self.assertEqual(book['结算']['A2'].value,'001')
        self.assertEqual(book['结算']['B3'].value,1.25)
        self.assertEqual(book['结算']['B3'].number_format,'#,##0.00')
        self.assertEqual(book['费用']['A3'].value,'=literal')
        self.assertEqual(book['费用']['A3'].data_type,'s')

    def test_failure_keeps_completed_original_but_never_writes_complete_merged_file(self):
        def fail(first,last,directory):
            if first.month==12: raise ValueError('download failed')
            return self.collect(first,last,directory)
        with self.assertRaisesRegex(ValueError,'2026-12-01.*download failed'):
            export_financial_parts(fail,date(2026,11,1),date(2026,12,7),self.root,'Seller')
        self.assertEqual(len(list(self.root.rglob('*.xlsx'))),1)
        self.assertFalse((self.root/'财务明细_全球_分段合并.xlsx').exists())

    def test_wrong_period_or_global_scope_cannot_be_merged(self):
        def wrong(first,last,directory):
            result=self.collect(first,last,directory);result['evidence']['download_label']='下载财务明细(欧区)';return result
        with self.assertRaisesRegex(ValueError,'全球下载条件不一致'):
            export_financial_parts(wrong,date(2026,11,1),date(2026,12,7),self.root,'Seller')
        self.assertFalse((self.root/'财务明细_全球_分段合并.xlsx').exists())

    def test_two_level_headers_align_across_reordered_columns_and_preserve_new_sheets(self):
        paths=[]
        for index in range(2):
            path=make_workbook(self.root/f'{index}.xlsx',{'结算':[],'费用':[['ID'],[str(index)]]})
            book=load_workbook(path);sheet=book['结算']
            sheet.append(['订单号','收支',None]);sheet.append([None,'收入' if index==0 else '支出','支出' if index==0 else '收入'])
            sheet.merge_cells('A1:A2');sheet.merge_cells('B1:C1')
            sheet.append(['000'+str(index),10 if index==0 else -3,-2 if index==0 else 20])
            if index: book.create_sheet('新增费用').append(['ID'])
            book.save(path);book.close();paths.append(path)
        merged=self.root/'merged.xlsx'; merge_range_workbooks(paths,merged)
        info=inspect_workbook(merged)
        self.assertEqual(info.sheet_order,('结算','费用','新增费用'))
        self.assertEqual(info.sheets[0].header_depth,2)
        book=load_workbook(merged);self.addCleanup(book.close)
        self.assertEqual(list(book['结算'].values)[2:],[('0000',10,-2),('0001',20,-3)])

    def test_gateway_collects_two_periods_with_one_store_lifecycle(self):
        browser=Mock(profile='p',auth_failed=False,cleanup_failed=False)
        gateway=TemuFinancialGateway('p',browser=browser)
        store={'store_id':'1','store_name':'示例-Seller','platform_name':'TEMU'}
        gateway.current_stores={'1':store}
        with (patch.object(gateway,'_open_reconciliation',return_value=('Seller',{})),
              patch.object(gateway,'_export_period',side_effect=lambda s,a,b,d:self.collect(a,b,d)) as collect):
            result=gateway.export(store,'2026-11-01','2026-12-07',self.root)
        self.assertEqual(collect.call_count,2)
        self.assertEqual(result['evidence']['row_count'],4)
        browser.open_store.assert_called_once();browser.close_store.assert_called_once_with('1')
