"""Export complete fee ranges within TEMU's inclusive 31-day picker limit."""
from __future__ import annotations

import calendar
from datetime import date, timedelta
from pathlib import Path
from uuid import uuid4

from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell

from backend.services.temu_fee_refund_fees import TITLES, validate_fee_workbook


def fee_date_ranges(start: date, end: date) -> list[tuple[date, date]]:
    if start > end:
        raise ValueError('开始日期不能晚于结束日期')
    if (end - start).days <= 30:
        return [(start, end)]
    ranges = []
    first = start
    while True:
        last = min(end, date(first.year, first.month, calendar.monthrange(first.year, first.month)[1]))
        ranges.append((first, last))
        if last == end:
            return ranges
        first = last + timedelta(days=1)


def _merge_fee_files(paths, destination, kind, start, end, count, currency):
    if count > 1_048_575:
        raise ValueError('面单合并明细超过 Excel 单表行数上限，请缩小日期范围')
    if destination.exists():
        raise ValueError('面单合并文件已存在，不能覆盖本次原件')
    header = None
    # Check all headers before opening a streaming writer. Changed platform
    # columns must not silently drop data or shift amounts into another column.
    for source in paths:
        book = load_workbook(source, read_only=True, data_only=False)
        try:
            sheet = book.worksheets[0]
            sheet.reset_dimensions()
            current = tuple(cell.value for cell in next(sheet.iter_rows(), ()))
            if not current or not any(value is not None for value in current):
                raise ValueError('面单分段文件缺少表头')
            if header is not None and current != header:
                raise ValueError('面单分段文件表头不一致，不能安全合并')
            header = current
        finally:
            book.close()
    temporary = destination.with_name(f'.{destination.stem}.{uuid4().hex}.pending.xlsx')
    output = Workbook(write_only=True)
    sheet = output.create_sheet(TITLES[kind])
    written = 0
    try:
        for index, source in enumerate(paths):
            book = load_workbook(source, read_only=True, data_only=False)
            try:
                original = book.worksheets[0]
                original.reset_dimensions()
                for row_number, row in enumerate(original.iter_rows()):
                    if row_number == 0 and index:
                        continue
                    if row_number and all(cell.value is None for cell in row):
                        continue
                    cells = []
                    for cell in row:
                        if cell.data_type == 'f':
                            raise ValueError('面单分段文件包含公式，无法确认原始数据')
                        copied = WriteOnlyCell(sheet, value=cell.value)
                        # Keep text IDs and literal strings starting with '='.
                        if cell.data_type == 's':
                            copied.data_type = 's'
                        copied.number_format = cell.number_format
                        cells.append(copied)
                    sheet.append(cells)
                    if row_number:
                        written += 1
            finally:
                book.close()
        if written != count:
            raise ValueError('面单合并行数与各段校验行数之和不一致')
        output.save(temporary)
        validate_fee_workbook(temporary, kind, start, end, count, currency)
        temporary.replace(destination)
    finally:
        output.close()
        temporary.unlink(missing_ok=True)


def export_fee_parts(collect, kind, start, end, raw_dir, seller):
    """Collect each non-overlapping interval once; publish only complete results.

    ``collect`` retains the ordinary page, task identity and download checks.
    Every original file stays in its dated directory, including on failure.
    """
    if kind not in TITLES:
        raise ValueError('面单导出类型无效')
    root = Path(raw_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    segments, paths, currencies = [], [], set()
    total = 0
    for first, last in fee_date_ranges(start, end):
        directory = root / f'{first.isoformat()}_{last.isoformat()}'
        directory.mkdir(exist_ok=False)
        try:
            result = collect(first, last, directory)
            evidence = result.get('evidence') or {}
            if (evidence.get('start_date'), evidence.get('end_date'), evidence.get('seller'), evidence.get('kind')) != (
                    first.isoformat(), last.isoformat(), seller, kind):
                raise ValueError('面单分段导出条件与请求不一致')
            count = result.get('row_count')
            if type(count) is not int or count < 0:
                raise ValueError('面单分段缺少有效行数校验')
            segment = {'start_date': first.isoformat(), 'end_date': last.isoformat(),
                       'row_count': count, 'evidence': evidence}
            if result.get('no_data'):
                if count != 0 or evidence.get('bill_count') != 0:
                    raise ValueError('面单分段无数据状态与账单数不一致')
                segment['no_data'] = True
            else:
                source = Path(result.get('path') or '').resolve()
                if not source.is_file() or not source.is_relative_to(directory.resolve()):
                    raise ValueError('面单分段文件不在对应日期原件目录内')
                currency = evidence.get('currency')
                if not isinstance(currency, str) or len(currency) != 3 or evidence.get('bill_count') != count:
                    raise ValueError('面单分段币种或账单数未确认')
                currencies.add(currency)
                if len(currencies) > 1:
                    raise ValueError('面单分段币种不一致，不能合并为同一份报表')
                validate_fee_workbook(source, kind, first, last, count, currency)
                paths.append(source)
                segment['raw_file'] = str(source.relative_to(root))
            segments.append(segment)
            total += count
        except Exception as error:
            raise ValueError(f'面单分段 {first.isoformat()}～{last.isoformat()} 失败：{error}') from error
    currency = next(iter(currencies), None)
    evidence = {'seller': seller, 'kind': kind, 'start_date': start.isoformat(), 'end_date': end.isoformat(),
                'currency': currency, 'bill_count': total, 'segments': segments}
    if not paths:
        return {'no_data': True, 'row_count': 0, 'evidence': evidence}
    destination = root / f'{TITLES[kind]}_合并.xlsx'
    _merge_fee_files(paths, destination, kind, start, end, total, currency)
    return {'path': str(destination), 'row_count': total, 'evidence': evidence}
