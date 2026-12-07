from datetime import date, timedelta
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from backend.services.temu_fee_refund_ranges import export_fee_parts, fee_date_ranges


FIRST, LAST = date(2026, 11, 1), date(2026, 12, 7)
HEADERS = ['包裹号', '运单号', '账单类型', '币种', '对账单状态', '支出/退款时间(时区：GMT+8)', '附加字段']


def part(directory, first, last, *, empty=False, currency='USD', extra=False, actual_date=None):
    evidence = {'start_date': first.isoformat(), 'end_date': last.isoformat(),
                'kind': 'shipping', 'seller': 'seller', 'currency': currency,
                'bill_count': 0 if empty else 1}
    if empty:
        return {'no_data': True, 'row_count': 0, 'evidence': evidence}
    path = directory / 'original.xlsx'
    book = Workbook()
    sheet = book.active
    sheet.append(HEADERS + (['新增列'] if extra else []))
    sheet.append(['0001234567890123456789', 'waybill', '支出', currency, '已出账',
                  (actual_date or last).isoformat(), '=literal'] + (['extra'] if extra else []))
    sheet['A2'].number_format = '@'
    sheet['G2'].data_type = 's'
    book.save(path)
    book.close()
    return {'path': str(path), 'row_count': 1, 'evidence': evidence}


@pytest.mark.parametrize('first,last', [
    (FIRST, LAST), (date(2024, 1, 31), date(2024, 3, 2)),
    (date(2025, 12, 20), date(2026, 2, 3)), (date(2026, 11, 7), LAST),
    (LAST, LAST),
])
def test_chunks_cover_every_requested_day_once_and_never_exceed_31(first, last):
    ranges = fee_date_ranges(first, last)
    days = [start + timedelta(days=i) for start, end in ranges for i in range((end-start).days+1)]
    assert days == [first + timedelta(days=i) for i in range((last-first).days+1)]
    assert all((end-start).days < 31 for start, end in ranges)


def test_31_days_stays_one_export_but_long_range_splits_at_month_boundary():
    assert fee_date_ranges(FIRST, date(2026, 12, 1)) == [(FIRST, date(2026, 12, 1))]
    assert fee_date_ranges(FIRST, LAST) == [(FIRST, date(2026, 11, 30)), (date(2026, 12, 1), LAST)]


def test_merges_all_parts_once_and_preserves_text_ids_and_extra_fields(tmp_path):
    calls = []
    def collect(first, last, directory):
        calls.append((first, last))
        return part(directory, first, last)
    result = export_fee_parts(collect, 'shipping', FIRST, LAST, tmp_path, 'seller')
    assert calls == fee_date_ranges(FIRST, LAST)
    assert result['row_count'] == result['evidence']['bill_count'] == 2
    assert result['evidence']['end_date'] == LAST.isoformat()
    assert all((tmp_path / s['raw_file']).is_file() for s in result['evidence']['segments'])
    book = load_workbook(result['path'], data_only=False)
    try:
        sheet = book.active
        assert sheet.max_row == 3
        assert [c.value for c in sheet[1]] == HEADERS
        assert sheet['A2'].value == sheet['A3'].value == '0001234567890123456789'
        assert sheet['A2'].number_format == '@'
        assert sheet['G2'].value == '=literal' and sheet['G2'].data_type == 's'
        assert [sheet[f'F{r}'].value for r in (2, 3)] == ['2026-11-30', '2026-12-07']
    finally:
        book.close()


@pytest.mark.parametrize('all_empty', [False, True])
def test_verified_empty_segments_are_retained_without_inventing_rows(tmp_path, all_empty):
    result = export_fee_parts(lambda first, last, directory: part(directory, first, last,
                             empty=all_empty or first.month == 12),
                              'shipping', FIRST, LAST, tmp_path, 'seller')
    assert len(result['evidence']['segments']) == 2
    assert result['row_count'] == (0 if all_empty else 1)
    assert bool(result.get('no_data')) == all_empty
    if all_empty:
        assert not list(tmp_path.rglob('*.xlsx'))


def test_later_failure_preserves_original_but_never_publishes_partial_aggregate(tmp_path):
    def collect(first, last, directory):
        if first.month == 12:
            raise ValueError('下载校验失败')
        return part(directory, first, last)
    with pytest.raises(ValueError, match='2026-12-01～2026-12-07.*下载校验失败'):
        export_fee_parts(collect, 'shipping', FIRST, LAST, tmp_path, 'seller')
    assert len(list(tmp_path.rglob('original.xlsx'))) == 1
    assert not list(tmp_path.glob('*.xlsx'))


@pytest.mark.parametrize('change,expected', [('columns', '表头不一致'), ('currency', '币种不一致'),
                                           ('dates', '范围外'), ('count', '账单数')])
def test_inconsistent_or_wrong_segment_is_rejected(tmp_path, change, expected):
    def collect(first, last, directory):
        result = part(directory, first, last, extra=change == 'columns' and first.month == 12,
                      currency='EUR' if change == 'currency' and first.month == 12 else 'USD',
                      actual_date=LAST if change == 'dates' and first.month == 11 else None)
        if change == 'count':
            result['row_count'] = 2
        return result
    with pytest.raises(ValueError, match=expected):
        export_fee_parts(collect, 'shipping', FIRST, LAST, tmp_path, 'seller')
    assert not list(tmp_path.glob('*.xlsx'))


def test_changed_store_or_range_evidence_is_rejected_before_merge(tmp_path):
    def collect(first, last, directory):
        result = part(directory, first, last)
        result['evidence']['seller'] = 'different-seller'
        return result
    with pytest.raises(ValueError, match='条件与请求不一致'):
        export_fee_parts(collect, 'shipping', FIRST, LAST, tmp_path, 'seller')
