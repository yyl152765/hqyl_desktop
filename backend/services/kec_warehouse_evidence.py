"""Compare KEC storage, unloading and other service lines with independent warehouse exports."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from openpyxl import load_workbook

from backend.services.kec_previous_bill import iter_kec_detail_rows, kec_identifier


def _label(value):
    return re.sub(r'[\s_（）()#]+', '', str(value or '')).casefold()


ASN = ('ASN', 'ASN Number', '入库单号')
SKU = ('SKU', 'SKU Code', '库存SKU')
BILL_DATE = ('计费日期', '计费时间', '计费时间(Bill time)', 'Bill Date', 'Billing Date', '快照日期')
ORDER = ('业务单号', '订单号', '订单', 'SKU订单号', '单据编号')
SERVICE = ('费用说明', '服务项目', '费用项目')
WAREHOUSE = ('仓库', '仓库代码', '仓库编码', '仓库名称', 'Warehouse', 'Warehouse Code', '计费地点(Bill location)', 'Bill location')
QUANTITY_UNIT = ('数量单位', '业务数量单位', 'Quantity Unit', 'Qty Unit')
UNIT = (*QUANTITY_UNIT, '单位', 'Unit', '计量单位')


@dataclass(frozen=True)
class SourceLayout:
    tabs: tuple
    keys: tuple
    measures: tuple
    billed_measures: tuple
    unit: str


@dataclass(frozen=True)
class WarehouseRecord:
    quantity: Decimal | None
    source: str
    warehouse: str
    unit: str


LAYOUTS = {
    '仓储费': SourceLayout(('仓储明细', '库存明细', '库存快照'), (ASN, SKU, BILL_DATE),
                         ('库存数量', '在库数量', '结存数量'), ('数量(PCS)', 'PCS', '数量', 'Actual QTY'), '件'),
    '卸货费': SourceLayout(('卸货明细', '收货明细', '入库卸货明细'), (ASN,),
                         ('实际方数', '实收方数', '实际体积(CBM)'), ('方数', 'CBM'), '方'),
    '杂费': SourceLayout(('杂费明细', '增值服务明细'), (ORDER, SERVICE),
                       ('实际数量', '业务数量'), ('数量',), '账单单位'),
}


def _column(headers, aliases):
    accepted = {_label(a) for a in aliases}
    found = [i for i, label in enumerate(headers)
             if _label(label) in accepted or any(_label(part) in accepted for part in str(label or '').splitlines())]
    return found[0] if len(found) == 1 else None


def _cell(row, column):
    return row[column] if column is not None and column < len(row) else None


def _key(row, columns, layout):
    parts = []
    for column, aliases in zip(columns, layout.keys):
        value = _cell(row, column)
        if not kec_identifier(value):
            return None
        if aliases == BILL_DATE:
            if not isinstance(value, (datetime, date)):
                try:
                    value = datetime.fromisoformat(str(value).strip().replace('/', '-'))
                except ValueError:
                    return None
            value = value.strftime('%Y-%m-%d')
        parts.append(kec_identifier(value))
    return tuple(parts)


def _quantity(value):
    try:
        number = Decimal(str(value).strip())
        return number if number.is_finite() and number >= 0 else None
    except (ValueError, InvalidOperation):
        return None


def _unit(value):
    name = kec_identifier(value).casefold()
    if name in {'件', '个', 'pcs', 'pc', 'piece', 'pieces'}:
        return '件'
    if name in {'方', '立方', '立方米', 'cbm', 'm³', 'm3'}:
        return '方'
    return name


def unique_bill_warehouse(sheets):
    """An unlabeled fee row can inherit the warehouse only from a single-warehouse bill."""
    from backend.services.kec_reconciliation import _storage_header

    locations = set()
    for role in ('outbound', 'storage', 'return', 'unloading', 'misc'):
        sheet = sheets[role]
        if role == 'storage':
            header_row, headers = _storage_header(sheet)
        else:
            header_row, headers = 1, next(sheet.iter_rows(max_row=1, values_only=True), ())
        wh = _column(headers, WAREHOUSE)
        if wh is None:
            continue
        for (value,) in sheet.iter_rows(min_row=header_row + 1, min_col=wh + 1, max_col=wh + 1, values_only=True):
            location = kec_identifier(value).casefold()
            if location and location not in {'total', '合计', '总计', '小计'}:
                locations.add(location)
                if len(locations) > 1:
                    return ''
    return next(iter(locations), '')


def load_warehouse_reference(path: Path | None):
    if path is None:
        return {}
    try:
        book = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError('马帮仓库业务凭证无法打开，请选择未加密的 Excel 工作簿') from exc
    try:
        result = {}
        for role, layout in LAYOUTS.items():
            titles = [name for name in book.sheetnames if name.strip() in layout.tabs]
            if not titles:
                continue
            if len(titles) > 1:
                raise ValueError(f'马帮仓库业务凭证有多张{role}明细，请合并为同仓的一张表')
            sheet = book[titles[0]]
            rows = sheet.iter_rows(values_only=True)
            headers = next(rows, ())
            keys = [_column(headers, aliases) for aliases in layout.keys]
            measure = _column(headers, layout.measures)
            wh = _column(headers, WAREHOUSE)
            unit = _column(headers, UNIT)
            if None in keys or measure is None:
                required = '、'.join(aliases[0] for aliases in (*layout.keys, layout.measures))
                raise ValueError(f'马帮仓库业务凭证「{sheet.title}」需要唯一的表头：{required}')
            index = {}
            for n, row in enumerate(rows, 2):
                if not any(v is not None and v != '' for v in row):
                    continue
                key = _key(row, keys, layout)
                if key is None:
                    raise ValueError(f'马帮仓库业务凭证「{sheet.title}」第 {n} 行缺少有效匹配字段')
                index.setdefault(key, []).append(WarehouseRecord(
                    _quantity(_cell(row, measure)), f'{path.name} / {sheet.title} / {n}',
                    kec_identifier(_cell(row, wh)).casefold(), _unit(_cell(row, unit)),
                ))
            result[role] = index
        if not result:
            raise ValueError('马帮仓库业务凭证需要仓储明细、卸货明细或杂费明细工作表')
        return result
    finally:
        book.close()


class WarehouseBillAudit:
    """Enrich a streamed pricing row with separately traceable warehouse evidence."""

    def __init__(self, sheet, role, evidence, source_sheet, bill_warehouse=''):
        self.sheet = sheet
        self.layout = LAYOUTS[role]
        self.index = evidence.get(role)
        self.source_sheet = source_sheet
        self.bill_warehouse = bill_warehouse
        self.columns = None
        self.pending = self.abnormal = self.unverified = 0

    def append(self, row):
        if self.columns is None:
            row = list(row)
            self.columns = [_column(row, names) for names in self.layout.keys]
            self.measure = _column(row, self.layout.billed_measures)
            self.warehouse = _column(row, WAREHOUSE)
            self.quantity_unit = _column(row, QUANTITY_UNIT if self.layout.unit == '件' else UNIT)
            self.status = row.index('核对结果')
            self.uses = Counter()
            if self.index:
                # Count on the original bill before emitting any normal row. An ASN
                # charged twice cannot be justified twice by one warehouse receipt.
                for number, source_row in iter_kec_detail_rows(self.source_sheet.iter_rows(values_only=True), start=1):
                    source_data = (number, *source_row)
                    key = _key(source_data, self.columns, self.layout)
                    if key in self.index:
                        warehouse = kec_identifier(_cell(source_data, self.warehouse)).casefold() or self.bill_warehouse
                        self.uses[key, warehouse] += 1
            row[self.status] = '核价结果'
            self.sheet.append([*row, '马帮匹配键', '马帮凭证来源及行号', '马帮业务数量/方数', '马帮核验', '核对结果'])
            return
        key = _key(row, self.columns, self.layout)
        billed = _quantity(_cell(row, self.measure))
        location = kec_identifier(_cell(row, self.warehouse)).casefold() or self.bill_warehouse
        candidates = self.index.get(key, []) if self.index is not None and key else []
        records = [item for item in candidates if location and item.warehouse == location]
        record = records[0] if len(records) == 1 else None
        value = record.quantity if record is not None else None
        source = '；'.join(r.source for r in (records or candidates))
        billed_unit = _unit(_cell(row, self.quantity_unit))
        expected_unit = self.layout.unit if self.layout.unit != '账单单位' else ('件' if key and '退仓' in key[-1] else '')
        reference_unit = record.unit if record else ''
        if self.index is None:
            evidence_status = '待确认：未提供该项马帮仓库业务明细'
        elif not key:
            evidence_status = '待确认：账单缺少可匹配的业务字段'
        elif not candidates:
            evidence_status = '待确认：马帮凭证未匹配'
        elif not location or any(not item.warehouse for item in candidates):
            evidence_status = '待确认：缺少可核对的仓库名称或代码'
        elif not records:
            evidence_status = '待确认：同键凭证的仓库与账单不符'
        elif self.uses[key, location] > 1 or self.uses[key, '']:
            evidence_status = '待确认：多行账单共用匹配键，凭证不能逐行分摊'
        elif len(records) > 1:
            evidence_status = '待确认：同一匹配键有多条凭证'
        elif value is None or billed is None:
            evidence_status = '待确认：账单或凭证数量无效'
        elif expected_unit and any(unit and unit != expected_unit for unit in (billed_unit, reference_unit)):
            evidence_status = f'待确认：数量单位与{expected_unit}不符'
        elif not expected_unit and billed_unit != reference_unit:
            evidence_status = '待确认：两边的业务数量单位未对应'
        elif (expected_unit or billed_unit) == '件' and any(q != q.to_integral_value() for q in (billed, value)):
            evidence_status = '待确认：按件计数需要非负整数'
        elif billed != value:
            evidence_status = f'异常：账单与马帮相差 {billed - value} {self.layout.unit}'
        else:
            evidence_status = '一致'
        price_status = row[self.status]
        if price_status == '异常' or evidence_status.startswith('异常'):
            status = '异常'
            self.abnormal += 1
        elif price_status == '待确认' or evidence_status != '一致':
            status = '待确认'
            self.pending += 1
        else:
            status = '正常'
        self.unverified += int(evidence_status.startswith('待确认'))
        self.sheet.append([*row, ' / '.join(key or ()), source, float(value) if value is not None else None,
                           evidence_status, status])
