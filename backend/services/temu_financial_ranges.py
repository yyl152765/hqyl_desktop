"""Collect complete global financial ranges within the 31-day picker limit."""
from pathlib import Path

from backend.services.temu_fee_refund_ranges import fee_date_ranges as picker_date_ranges
from backend.services.temu_financial_workbook import inspect_workbook, merge_range_workbooks


def export_financial_parts(collect, start, end, raw_dir, seller):
    root = Path(raw_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    segments, sources = [], []
    for first, last in picker_date_ranges(start, end):
        directory = root / f'{first.isoformat()}_{last.isoformat()}'
        directory.mkdir(exist_ok=False)
        try:
            result = collect(first, last, directory)
            evidence = result.get('evidence') or {}
            if (evidence.get('seller'), evidence.get('start_date'), evidence.get('end_date'),
                    evidence.get('download_label')) != (
                    seller, first.isoformat(), last.isoformat(), '下载财务明细(全球)'):
                raise ValueError('分段店铺、日期或全球下载条件不一致')
            source = Path(result.get('path') or '').resolve()
            if not source.is_file() or not source.is_relative_to(directory.resolve()):
                raise ValueError('分段原件不在对应日期目录内')
            info = inspect_workbook(source)
            sources.append(source)
            segments.append({
                'start_date': first.isoformat(), 'end_date': last.isoformat(),
                'raw_file': str(source.relative_to(root)), 'sha256': info.sha256,
                'row_count': info.row_count,
                'sheets': {s.title: s.row_count for s in info.sheets}, 'evidence': evidence,
            })
        except Exception as error:
            raise ValueError(f'财务明细分段 {first.isoformat()}～{last.isoformat()} 失败：{error}') from error
    destination = root / '财务明细_全球_分段合并.xlsx'
    merged = merge_range_workbooks(sources, destination)
    if merged['row_count'] != sum(s['row_count'] for s in segments):
        raise ValueError('财务明细合并行数与分段原件不一致')
    return {'path': str(destination), 'evidence': {
        'seller': seller, 'start_date': start.isoformat(), 'end_date': end.isoformat(),
        'download_label': '下载财务明细(全球)', 'segments': segments,
        'row_count': merged['row_count'], 'sheet_count': merged['sheet_count'],
    }}
