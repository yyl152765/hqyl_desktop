"""Validate and stream native KEC exports without trusting their A1 dimensions."""

from __future__ import annotations

import posixpath
import zlib
from collections.abc import Callable, Iterator
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from openpyxl.utils.cell import get_column_letter
from openpyxl.utils.datetime import MAC_EPOCH, WINDOWS_EPOCH, from_excel
from openpyxl.utils.escape import unescape

from backend.services.kec_download_workbook import HEADERS, SHEET_NAMES

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_ROW, _CELL, _VALUE, _TEXT, _FORMULA = (_NS + tag for tag in ("row", "c", "v", "t", "f"))
_IDS = {"inbound": {2: "入库单号", 9: "货品编码"}, "outbound": {3: "客户订单号", 23: "商品编码"}}
_DATES = {"inbound": (3, 4, 5, 6, 7, 12, 17, 18), "outbound": (2, 38)}
_FILTER_DATE = {"inbound": 7, "outbound": 2}


class KecSourceError(ValueError):
    """Report only row/column locations, never customer data or a signed URL."""


def _worksheet(archive: ZipFile) -> tuple[str, datetime]:
    workbook = ET.fromstring(archive.read("xl/workbook.xml"))
    sheets = workbook.findall(f"{_NS}sheets/{_NS}sheet")
    if len(sheets) != 1:
        raise KecSourceError("KEC 原始报表必须只有一张明细工作表")
    sheet_id = sheets[0].get(_REL + "id")
    links = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    targets = [link.get("Target") for link in links if link.get("Id") == sheet_id
               and link.get("Type", "").endswith("/worksheet") and not link.get("TargetMode")]
    if not sheet_id or len(targets) != 1 or not targets[0]:
        raise KecSourceError("KEC 工作表引用无效")
    path = posixpath.normpath(posixpath.join("xl", targets[0])).lstrip("/")
    if not path.startswith("xl/worksheets/") or not path.endswith(".xml"):
        raise KecSourceError("KEC 工作表路径无效")
    properties = workbook.find(_NS + "workbookPr")
    mac = properties is not None and properties.get("date1904") in ("true", "1")
    return path, MAC_EPOCH if mac else WINDOWS_EPOCH


def _items(stream, parent_tag: str, child_tag: str) -> Iterator[ET.Element]:
    # Keep only the current XML block and active record, including on six-figure exports.
    parent = None
    for event, element in ET.iterparse(stream, events=("start", "end")):
        if element.tag == parent_tag:
            parent = element if event == "start" else None
        elif element.tag == child_tag and event == "end":
            if parent is None:
                raise KecSourceError("KEC 报表记录结构异常")
            yield element
            element.clear()
            parent.clear()


def _text(element: ET.Element) -> str:
    text = "".join(node.text or "" for node in element.iter(_TEXT))
    # OOXML stores CR and literal escape sequences as _x000D_ and _x005F_.
    return unescape(text) if "_x" in text else text


def _value(cell: ET.Element, shared: list[str], where: str) -> str:
    dtype = cell.get("t", "n")
    if cell.find(_FORMULA) is not None or dtype in ("e", "f"):
        raise KecSourceError(f"{where}包含公式或 Excel 错误值")
    if dtype == "inlineStr":
        return _text(cell)
    value = cell.findtext(_VALUE, "")
    if dtype == "s":
        if not value.isdecimal() or len(value) > 10 or int(value) >= len(shared):
            raise KecSourceError(f"{where}共享字符串索引无效")
        return shared[int(value)]
    if dtype not in ("n", "str", "d", "b"):
        raise KecSourceError(f"{where}存在未知单元格类型")
    if dtype == "n" and value:
        # Do not pass long identifiers or quantities through a binary float.
        try:
            number = Decimal(value)
            if not number.is_finite() or abs(number.adjusted()) > 308 or abs(number.as_tuple().exponent) > 512:
                raise InvalidOperation
            if "e" in value.lower():
                return format(number, "f")
        except InvalidOperation:
            raise KecSourceError(f"{where}存在无效数值") from None
    return value


def _timestamp(value: str, epoch: datetime) -> datetime | None:
    raw = value.strip().replace("/", "-")
    try:
        if raw.replace(".", "", 1).isdigit():
            result = from_excel(float(raw), epoch)
        else:
            result = datetime.fromisoformat(raw)
        if isinstance(result, datetime) and result.tzinfo is None:
            return result
    except (OverflowError, ValueError):
        pass
    return None


def _validated(rows, kind, start, end, shared, epoch):
    headers = HEADERS[kind]
    indices = {get_column_letter(i + 1): i for i in range(len(headers))}
    label = SHEET_NAMES[kind]
    row_number = 0
    for row_number, row in enumerate(rows, 1):
        where = f"KEC {label}第 {row_number} 行"
        suffix = str(row_number)
        if row.get("r") != suffix or row_number > 1_048_576:
            raise KecSourceError(f"{where}行号不连续或超出 Excel 限制")
        # XLSX can omit blank cells, including optional trailing columns.
        values = [""] * len(headers)
        previous = -1
        for cell in row:
            ref = cell.get("r", "")
            column = indices.get(ref[:-len(suffix)], -1)
            if cell.tag != _CELL or not ref.endswith(suffix) or column <= previous:
                raise KecSourceError(f"{where}列数或单元格坐标异常")
            previous = column
            values[column] = _value(cell, shared, where)
        if row_number == 1:
            for i, (value, header) in enumerate(zip(values, headers), 1):
                if "".join(value.split()) != "".join(header.split()):
                    raise KecSourceError(f"KEC {label}第 {i} 列表头与原始模板不符")
            continue
        if not values[1].strip():
            raise KecSourceError(f"{where}缺少仓库代码")
        for i, field in _IDS[kind].items():
            if not values[i].strip():
                raise KecSourceError(f"{where}缺少{field}")
        for i in _DATES[kind]:
            parsed = _timestamp(values[i], epoch) if values[i] else None
            if i == _FILTER_DATE[kind]:
                field = headers[i].splitlines()[-1].strip()
                if parsed is None:
                    raise KecSourceError(f"{where}{field}为空或格式错误")
                if not start <= parsed.date() <= end:
                    raise KecSourceError(f"{where}{field}超出所选日期范围")
            if parsed is not None:
                values[i] = parsed.isoformat(" ", timespec="seconds")
        yield tuple(values)
    if not row_number:
        raise KecSourceError(f"KEC {label}缺少表头")


def read_kec_rows(
    path: Path, kind: str, start: date, end: date, *, check_cancel: Callable[[], None],
) -> Iterator[tuple[str, ...]]:
    """Yield full source rows for every warehouse. The writer applies warehouse scope."""
    if kind not in HEADERS or start > end:
        raise KecSourceError("KEC 报表类型或日期范围无效")
    check_cancel()
    try:
        with ZipFile(path) as archive:
            sheet_path, epoch = _worksheet(archive)
            shared = []
            if "xl/sharedStrings.xml" in archive.namelist():
                with archive.open("xl/sharedStrings.xml") as stream:
                    for entry in _items(stream, _NS + "sst", _NS + "si"):
                        if len(shared) % 1024 == 0:
                            check_cancel()
                        shared.append(_text(entry))
            with archive.open(sheet_path) as stream:
                rows = _items(stream, _NS + "sheetData", _ROW)
                for record in _validated(rows, kind, start, end, shared, epoch):
                    check_cancel()
                    yield record
    except (BadZipFile, ET.ParseError, KeyError, OSError, EOFError, zlib.error) as exc:
        if isinstance(exc, InterruptedError):
            raise
        raise KecSourceError(f"无法读取 KEC {SHEET_NAMES[kind]}，请检查下载文件是否完整") from None
