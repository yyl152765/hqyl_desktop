"""Trace the three KEC fee identifiers against the preceding monthly bill."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from openpyxl import load_workbook


FEE_KEYS = {
    'unloading': ('卸货费', 'ASN #', ('ASN', 'ASN #', 'ASN Number', 'ASN No.', 'ASN号')),
    'outbound': ('出库费', 'Tracking Number', ('Tracking Number', 'Tracking No.', '货运单号', '物流单号', '运单号')),
    'return': ('退件费', 'ASN #', ('ASN', 'ASN #', 'ASN Number', 'ASN No.', 'ASN号')),
}
WAREHOUSE = ('Warehouse', 'Warehouse Code', '仓库', '仓库代码', '仓库编码', '仓库名称')
CLIENT = ('Client Code', 'Customer Code', '客户编码', '客户代码')
HANDOVER_DATE = ('Order Handovered Date', 'Order Handover Date', '交接日期', '交接时间', '出库日期')
FOOTERS = {'合计', '小计', '总计', '金额合计', 'total', 'total amount', 'subtotal', 'grand total', '合计 total', 'total 合计'}


def _header(value):
    return re.sub(r'[\s().#_-]+', '', unicodedata.normalize('NFKC', str(value or '')).casefold())


def _column(headers, aliases):
    accepted = {_header(alias) for alias in aliases}
    matches = [i for i, cell in enumerate(headers)
               if any(_header(part) in accepted for part in re.split(r'[\n/]', str(cell or '')))]
    return matches[0] if len(matches) == 1 else None


def _value(row, index):
    return row[index] if index is not None and index < len(row) else None


def kec_identifier(value):
    """Preserve literal reference numbers; unusable Excel cells yield an empty key."""
    if isinstance(value, bool):
        return ''
    if isinstance(value, (int, float)):
        # Excel retains at most 15 significant digits for a numeric identifier.
        if not math.isfinite(value) or value != int(value) or abs(value) >= 10**15:
            return ''
        value = int(value)
    text = str(value if value is not None else '').strip()
    missing = {'-', '—', 'n/a', 'na', 'null', 'none', 'nan', '无',
               '#n/a', '#value!', '#ref!', '#div/0!', '#name?', '#num!', '#null!'}
    return '' if text.casefold() in missing else text


@dataclass
class _FeeRows:
    sheet: str
    has_key_column: bool
    rows: list[tuple[int, str]] = field(default_factory=list)


@dataclass
class _Bill:
    name: str
    sections: dict[str, _FeeRows] = field(default_factory=dict)
    months: set[date] = field(default_factory=set)
    warehouses: set[str] = field(default_factory=set)
    clients: set[str] = field(default_factory=set)


@dataclass
class _Comparison:
    current: _Bill
    previous: _Bill
    scope_note: str


def _add_month(bill, value):
    from backend.services.kec_reconciliation import _parse_datetime

    stamp = _parse_datetime(value)
    if stamp:
        bill.months.add(stamp.date().replace(day=1))
        if len(bill.months) > 1:
            raise ValueError(f'{bill.name} 包含多个账期，请按同一自然月提供账单')


def iter_kec_detail_rows(rows, *, start=2):
    """Keep actual source row numbers, zero amounts and incomplete detail lines."""
    for number, row in enumerate(rows, start):
        populated = False
        footer = False
        for cell in row:
            if cell is None or cell == '':
                continue
            populated = True
            if isinstance(cell, (int, float)):
                continue
            label = str(cell).strip().strip(':：').casefold()
            if label in FOOTERS:
                footer = True
            elif label not in {'cny', 'vnd', 'usd', 'rmb', '元'} and not re.fullmatch(r'[+-]?[\d,.]+', label):
                # A business identifier, SKU, date or description is detail evidence.
                footer = False
                break
        if populated and not footer:
            yield number, row


def _read_fee_rows(bill, role, sheet, *, collect_scope=True):
    rows = sheet.iter_rows(values_only=True)
    headers = next(rows, ())
    key_index = _column(headers, FEE_KEYS[role][2])
    warehouse_index = _column(headers, WAREHOUSE)
    client_index = _column(headers, CLIENT)
    date_index = _column(headers, HANDOVER_DATE) if role == 'outbound' else None
    section = _FeeRows(sheet.title, key_index is not None)
    bill.sections[role] = section
    for number, row in iter_kec_detail_rows(rows):
        key = kec_identifier(_value(row, key_index))
        section.rows.append((number, key))
        if not collect_scope:
            continue
        warehouse = kec_identifier(_value(row, warehouse_index))
        client = kec_identifier(_value(row, client_index))
        if warehouse:
            bill.warehouses.add(warehouse.casefold())
        if client:
            bill.clients.add(client.casefold())
        if date_index is not None:
            _add_month(bill, _value(row, date_index))


def _read_bill(path, resolve_sheets, known_month=None):
    bill = _Bill(path.name)
    if known_month:
        bill.months.add(known_month.replace(day=1))
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError(f'无法打开 KEC 账单 {path.name}，请提供未加密的 Excel 原始账单') from exc
    try:
        sheets = resolve_sheets(workbook)
        for role in FEE_KEYS:
            _read_fee_rows(bill, role, sheets[role])
        # A month with no shipments can still have daily storage charges.
        need_month = not bill.months
        need_warehouse = not bill.warehouses
        if need_month or need_warehouse:
            from backend.services.kec_reconciliation import _storage_header

            sheet = sheets['storage']
            header_row, headers = _storage_header(sheet)
            date_index = _column(headers, ('Bill time', '计费时间', '计费日期')) if need_month else None
            wh_index = _column(headers, (*WAREHOUSE, 'Bill location', '计费地点')) if need_warehouse else None
            if date_index is not None or wh_index is not None:
                for _, row in iter_kec_detail_rows(sheet.iter_rows(min_row=header_row + 1, values_only=True),
                                                  start=header_row + 1):
                    if date_index is not None:
                        _add_month(bill, _value(row, date_index))
                    wh = kec_identifier(_value(row, wh_index))
                    if wh:
                        bill.warehouses.add(wh.casefold())
        return bill
    finally:
        workbook.close()


def load_previous_bill(previous_file, *, current_path, current_month, resolve_sheets):
    """Index both originals once; reject a wrong month or an identifiable scope mismatch."""
    if previous_file is None:
        return None
    current_path, previous_path = Path(current_path), Path(previous_file)
    if not previous_path.is_file():
        raise ValueError(f'上月 KEC 原始账单不存在：{previous_path}')
    if current_path.samefile(previous_path):
        raise ValueError('本月账单与上月账单是同一个文件')
    current = _read_bill(current_path, resolve_sheets, current_month)
    previous = _read_bill(previous_path, resolve_sheets)
    if not previous.months or not current.months:
        raise ValueError('无法从出库交接日期或仓储计费日期确认两份账单的账期')
    expected_month = (next(iter(current.months)) - timedelta(days=1)).replace(day=1)
    if previous.months != {expected_month}:
        raise ValueError(f'上月账单账期应为 {expected_month:%Y-%m}，实际为 {next(iter(previous.months)):%Y-%m}')
    for label, left, right in [('仓库', current.warehouses, previous.warehouses),
                               ('客户代码', current.clients, previous.clients)]:
        if left and right and left != right:
            raise ValueError(f'两份账单的{label}不一致，请选择同一仓库、同一客户的上月账单')
    scope_note = ''
    if len(current.warehouses) != 1 or len(previous.warehouses) != 1:
        scope_note = '未能确认两份账单属于同一单仓'
    elif len(current.clients | previous.clients) > 1 or bool(current.clients) != bool(previous.clients):
        scope_note = '未能确认两份账单的客户范围一致'
    return _Comparison(current, previous, scope_note)


def _row_ranges(numbers):
    """Compact consecutive original Excel rows while preserving all references."""
    ranges = []
    for number in numbers:
        if ranges and number == ranges[-1][1] + 1:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    return [str(start) if start == end else f'{start}-{end}' for start, end in ranges]


class CrossMonthFeeAudit:
    """Attach the same cross-month decision to the corresponding fee detail line."""

    def __init__(self, sheet, results):
        self.sheet = sheet
        self.results = results
        self.status_column = None
        self.pending = self.abnormal = 0

    def append(self, row):
        if self.status_column is None:
            headers = list(row)
            self.status_column = len(headers) - 1 - headers[::-1].index('核对结果')
            headers[self.status_column] = '本月核对结果'
            self.sheet.append([*headers, '跨月查重结果', '上月原始行号', '跨月查重说明', '核对结果'])
            return
        cross_status, references, note = self.results.get(row[0], ('待确认', '', '查重表未找到该账单行'))
        final_status = row[self.status_column]
        if final_status == '正常' and cross_status != '未发现跨月重复':
            final_status = '待确认'
        self.pending += int(final_status == '待确认')
        self.abnormal += int(final_status == '异常')
        self.sheet.append([*row, cross_status, references, note, final_status])


def write_cross_month_checks(worksheet, sheets, previous, *, current_file, detail_results=None):
    """Emit full-bill row evidence. No rows or money are deducted on a key match."""
    current = previous.current if previous else _Bill(Path(current_file).name)
    previous_name = previous.previous.name if previous else ''
    worksheet.append(['费用', '本月账单', '本月子表', '本月原始行号', '查重字段', '本月单号',
                      '上月账单', '上月子表', '上月原始行号', '查重结果', '核对说明（全账单）'])
    stats = {'跨月查重_本月行数': 0, '跨月查重_疑似重复行数': 0, '跨月查重_待确认行数': 0,
             '跨月查重_上月账单': previous_name}
    for role, (label, key_name, _) in FEE_KEYS.items():
        by_row = {}
        if detail_results is not None:
            detail_results[role] = by_row
        if not previous:
            _read_fee_rows(current, role, sheets[role], collect_scope=False)
        section = current.sections[role]
        prior = previous.previous.sections[role] if previous else None
        indexed = defaultdict(list)
        if prior:
            for number, key in prior.rows:
                indexed[key].append(number)
        for number, key in section.rows:
            stats['跨月查重_本月行数'] += 1
            status, note, matched = '待确认', '', ()
            if not prior:
                note = '未提供上月账单，未执行跨月查重'
            elif previous.scope_note:
                note = previous.scope_note
                if key and key in indexed:
                    note += '；上月存在同号，请核实仓库后判断'
                    matched = indexed[key]
            elif not section.has_key_column or not prior.has_key_column:
                note = f'本月或上月未识别唯一的 {key_name} 列'
            elif not key:
                note = '本月单号为空或不可用'
            elif key in indexed:
                status, note = '疑似重复', '同一费用的单号在两个月均出现，请复核是否重复收费'
                matched = indexed[key]
                stats['跨月查重_疑似重复行数'] += 1
            elif '' in indexed:
                note = '上月有单号缺失或不可用的明细，无法排除重复'
            else:
                status = '未发现跨月重复'
            if status == '待确认':
                stats['跨月查重_待确认行数'] += 1
            # Bound each cell well below Excel's text limit for highly fragmented matches.
            refs = _row_ranges(matched)
            for offset in range(0, max(1, len(refs)), 1500):
                references = ', '.join(refs[offset:offset + 1500])
                if detail_results is not None and offset == 0:
                    detail_refs = references if len(refs) <= 1500 else references + '；完整行号见跨月查重表'
                    by_row[number] = (status, detail_refs, note)
                worksheet.append([label, current.name, section.sheet, number, key_name, key,
                                  previous_name, prior.sheet if prior else '', references,
                                  status, note])
        if prior:
            for number in indexed.get('', ()):
                worksheet.append([label, current.name, section.sheet, None, key_name, '', previous_name,
                                  prior.sheet, number, '上月待确认', '上月单号缺失或不可用'])
    return stats
