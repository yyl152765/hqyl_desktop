"""Read independently exported KEC return putaway quantities and match bill lines."""

from __future__ import annotations

from collections import defaultdict
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, NamedTuple

from openpyxl import load_workbook

from backend.services.kec_previous_bill import kec_identifier
from backend.services.kec_warehouse_evidence import WAREHOUSE


class ReturnKey(NamedTuple):
    asn: str
    order: str
    sku: str
    warehouse: str = ''


@dataclass(frozen=True)
class Receipt:
    key: ReturnKey
    quantity: int | None
    row: int
    transaction: str = ''


@dataclass(frozen=True)
class ReceiptMatch:
    quantity: int | None = None
    source: str = ''
    note: str = ''


def piece_count(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        count = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not count.is_finite() or count < 0 or count != count.to_integral_value():
        return None
    return int(count)


class ReturnReceipts:
    def __init__(self, source: str, rows: Iterable[Receipt], *, has_warehouse: bool):
        self.source = source
        self.has_warehouse = has_warehouse
        self.by_asn = defaultdict(set)
        self.by_order = defaultdict(set)
        for receipt in rows:
            if receipt.key.asn:
                self.by_asn[receipt.key.asn, receipt.key.sku].add(receipt)
            if receipt.key.order:
                self.by_order[receipt.key.order, receipt.key.sku].add(receipt)

    def match(self, bill_keys: Iterable[ReturnKey]) -> dict[ReturnKey, ReceiptMatch]:
        bill_keys = list(bill_keys)
        mixed_bill = len({key.warehouse for key in bill_keys if key.warehouse}) > 1
        matches = {}
        owners = defaultdict(list)
        for key in bill_keys:
            if not key.sku or not (key.asn or key.order):
                matches[key] = ReceiptMatch(source=self.source, note='账单缺 SKU 或 ASN/订单号')
                continue
            if self.has_warehouse and not key.warehouse:
                matches[key] = ReceiptMatch(source=self.source, note='账单行仓库不明，无法核实同仓上架凭证')
                continue
            if not self.has_warehouse and mixed_bill:
                matches[key] = ReceiptMatch(source=self.source, note='账单含多个仓库，上架凭证需提供仓库列')
                continue
            candidates = self.by_asn.get((key.asn, key.sku), set()) | self.by_order.get((key.order, key.sku), set())
            compatible = {
                record for record in candidates
                if not (record.key.asn and key.asn and record.key.asn != key.asn)
                and not (record.key.order and key.order and record.key.order != key.order)
            }
            if self.has_warehouse and compatible:
                source = self._source_rows(compatible)
                if any(not record.key.warehouse for record in compatible):
                    matches[key] = ReceiptMatch(source=source, note='对应上架凭证有未标明仓库的行，无法确定实入数量')
                    continue
                same = {r for r in compatible if r.key.warehouse == key.warehouse}
                if not same:
                    matches[key] = ReceiptMatch(source=source, note='对应上架凭证的仓库与账单行仓库不符')
                    continue
                other_transactions = {r.transaction for r in compatible - same if r.transaction}
                if any(r.transaction in other_transactions for r in same):
                    matches[key] = ReceiptMatch(source=source, note='同一上架流水号的仓库不一致')
                    continue
                compatible = same
            for record in compatible:
                owners[record].append(key)
            if not compatible:
                note = '上架凭证的 ASN 与订单号未同时对应' if candidates else '未找到该单号及 SKU 的上架凭证'
                matches[key] = ReceiptMatch(source=self.source, note=note)
            else:
                source = self._source_rows(compatible)
                transactions = {record.transaction for record in compatible}
                if len(compatible) > 1 and ('' in transactions or len(transactions) != len(compatible)):
                    matches[key] = ReceiptMatch(source=source, note='同组凭证有多行且缺少唯一上架流水号，请核实合计数')
                elif any(record.quantity is None for record in compatible):
                    matches[key] = ReceiptMatch(source=source, note='凭证上架数量缺失或不是非负整数')
                else:
                    matches[key] = ReceiptMatch(sum(record.quantity for record in compatible), source)
        for record, keys in owners.items():
            if len(keys) > 1:
                for key in keys:
                    matches[key] = ReceiptMatch(source=f'{self.source} 行 {record.row}',
                                                note='同一凭证对应多个账单分组，请补齐 ASN 和订单号')
        return matches

    def _source_rows(self, records):
        numbers = '、'.join(str(r.row) for r in sorted(records, key=lambda r: r.row))
        return f'{self.source} 行 {numbers}'


_HEADERS = {
    'asn': ('ASN', 'ASN #', 'ASN号', '入库通知单号'),
    'order': ('PO Number', '订单号', '平台订单号', '订单编号'),
    'sku': ('SKU', 'SKU Code', '库存SKU', '商品SKU', 'SKU编码'),
    'quantity': ('实际入库上架数量', '入库上架数量', '实际上架数量', '已上架数量', '退货入库数量', '实际入库数量',
                 'Putaway Qty', 'Putaway Quantity'),
    'transaction': ('上架流水号', '入库明细流水号', '入库流水号', 'Putaway Transaction ID'),
}


def _text(value: object) -> str:
    return '' if value is None else str(value).strip()


def return_warehouse_columns(headers) -> list[int]:
    def normalize(value):
        return ''.join(value.casefold().split())
    accepted = {normalize(alias) for alias in (*WAREHOUSE, 'Warehouse Name')}
    return [index for index, label in enumerate(headers)
            if any(normalize(part) in accepted for part in re.split(r'[/\n()（）]+', _text(label)))]


def _columns(header: tuple) -> dict[str, int] | None:
    names = [''.join(_text(cell).split()).casefold() for cell in header]
    positions_by_field = {}
    for field, aliases in _HEADERS.items():
        normalized = {''.join(alias.split()).casefold() for alias in aliases}
        positions = [index for index, name in enumerate(names) if name in normalized]
        if positions:
            positions_by_field[field] = positions
    if not ('sku' in positions_by_field and 'quantity' in positions_by_field
            and ('order' in positions_by_field or 'asn' in positions_by_field)):
        return None
    warehouse_columns = return_warehouse_columns(header)
    if len(warehouse_columns) > 1:
        raise ValueError('退件上架凭证存在多个仓库候选列，请保留唯一仓库列')
    if warehouse_columns:
        positions_by_field['warehouse'] = warehouse_columns
    for field, positions in positions_by_field.items():
        if len(positions) > 1:
            raise ValueError(f'退件上架凭证存在多个「{_HEADERS[field][0]}」候选列，请保留一个')
    return {field: positions[0] for field, positions in positions_by_field.items()}


def load_return_receipts(path: Path | str) -> ReturnReceipts:
    path = Path(path)
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError('退件上架凭证无法打开，请选择未加密的 Excel 工作簿') from exc
    try:
        candidates = []
        for sheet in workbook.worksheets:
            for number, row in enumerate(sheet.iter_rows(max_row=15, values_only=True), 1):
                columns = _columns(row)
                if columns is not None:
                    candidates.append((sheet, number, columns))
                    break
        if len(candidates) != 1:
            raise ValueError('退件上架凭证须有一张明细表含 ASN 或订单号、库存SKU、实际入库上架数量，请核对表头')
        sheet, header_number, columns = candidates[0]
        records = []
        for number, row in enumerate(sheet.iter_rows(min_row=header_number + 1, values_only=True), header_number + 1):
            if not any(_text(cell) for cell in row):
                continue
            data = {field: row[index] if index < len(row) else None for field, index in columns.items()}
            key = ReturnKey(kec_identifier(data.get('asn')), kec_identifier(data.get('order')), kec_identifier(data['sku']),
                            kec_identifier(data.get('warehouse')).casefold())
            if key.sku and (key.asn or key.order):
                records.append(Receipt(key, piece_count(data['quantity']), number, kec_identifier(data.get('transaction'))))
        return ReturnReceipts(f'{path.name} / {sheet.title}', records, has_warehouse='warehouse' in columns)
    finally:
        workbook.close()
