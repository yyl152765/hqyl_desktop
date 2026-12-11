"""Lossless sheet-level composition of the two verified Vietnam income books.

No totals or formulas are introduced. Source files are never written. The
caller owns publication; this module writes only the supplied temporary file.
"""
from __future__ import annotations

from collections import Counter
from copy import copy, deepcopy
from datetime import date, datetime, time, timedelta
import gc
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile
from uuid import uuid4

from openpyxl import load_workbook
from openpyxl.utils.cell import coordinate_from_string, column_index_from_string

from backend.services.shopee_monthly_paths import io_path


TRANSFORM_VERSION = 1
MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_EXPANDED_BYTES = 128 * 1024 * 1024
MAX_CELLS = 1_200_000
MAX_SHEETS = 64
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
UNSUPPORTED_SHEET_TAGS = {
    "f", "conditionalFormatting", "dataValidations", "tableParts", "extLst",
    "hyperlinks", "oleObjects", "controls", "legacyDrawing", "legacyDrawingHF",
}


def file_digest(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with io_path(path).open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def _inspect(path: Path) -> dict:
    if io_path(path).stat().st_size > MAX_SOURCE_BYTES:
        raise ValueError("收入原工作簿超过安全合成大小上限，原件已保留")
    cells = 0
    media = []
    blanks = {}
    with ZipFile(io_path(path)) as archive:
        infos = archive.infolist()
        if sum(i.file_size for i in infos) > MAX_EXPANDED_BYTES:
            raise ValueError("收入工作簿解压后超过安全合成大小上限")
        if any(i.filename.startswith(("xl/externalLinks/", "xl/pivot", "xl/tables/", "xl/charts/",
                                      "xl/embeddings/", "xl/ctrlProps/", "xl/threadedComments/"))
               or "vbaProject" in i.filename or i.filename == "xl/connections.xml" for i in infos):
            raise ValueError("工作簿包含尚未支持的外链、数据表、图表或复杂结构，不能安全合成")
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        if workbook.findall(f"{NS}definedNames/{NS}definedName"):
            raise ValueError("工作簿包含命名公式/区域，未验证重命名兼容性，不能安全合成")
        sheets = workbook.findall(f"{NS}sheets/{NS}sheet")
        if len(sheets) > MAX_SHEETS:
            raise ValueError("工作簿工作表数量超过合成上限")
        sheet_parts = _sheet_parts(archive)
        for info in infos:
            if info.filename.endswith(".rels"):
                relationships = ET.fromstring(archive.read(info))
                if any(r.get("TargetMode") == "External" for r in relationships):
                    raise ValueError("工作簿包含外部链接，不能安全合成")
            if info.filename.startswith("xl/media/"):
                media.append(hashlib.sha256(archive.read(info)).hexdigest())
            if not (info.filename.startswith("xl/worksheets/sheet") and info.filename.endswith(".xml")):
                continue
            with archive.open(info) as stream:
                for _, element in ET.iterparse(stream, events=("end",)):
                    tag = element.tag.rsplit("}", 1)[-1]
                    if tag in UNSUPPORTED_SHEET_TAGS:
                        raise ValueError(f"工作簿包含尚未支持的公式或复杂结构（{tag}），原件已保留")
                    if tag == "c":
                        cells += 1
                        if cells > MAX_CELLS:
                            raise ValueError("收入单元格数量超过安全合成内存上限")
                        dtype = element.get("t", "n")
                        value = element.find(f"{NS}v")
                        if dtype != "n" and (value is None or value.text is None) and element.find(f"{NS}is") is None:
                            blanks.setdefault(info.filename, {})[element.get("r")] = dtype
                    if tag in {"c", "row"}:
                        element.clear()
    return {"cell_count": cells, "sheet_count": len(sheets), "media": media,
            "blanks": {name: blanks.get(part, {}) for name, part in sheet_parts.items()}}


def _sheet_parts(archive: ZipFile) -> dict[str, str]:
    workbook = ET.fromstring(archive.read("xl/workbook.xml"))
    rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    targets = {r.get("Id"): r.get("Target") for r in rels}
    result = {}
    for sheet in workbook.findall(f"{NS}sheets/{NS}sheet"):
        target = targets[sheet.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")]
        result[sheet.get("name")] = target.lstrip("/") if target.startswith("/") else posixpath.normpath("xl/" + target)
    return result


def _restore_serialization_metadata(output: Path, mapping: list[dict], inspected: list[dict],
                          serialization_metadata: dict[str, dict]) -> int:
    """Restore exact source empty-text and style metadata omitted by openpyxl.

    No nonempty value is changed. Some Shopee exports encode empty cells as t=s
    with no value; changing them to implicit numeric blanks fails strict source
    comparisons, including blanks inside merged ranges.
    Empty strings and explicit style 0 also require explicit XML metadata.
    """
    by_component = {"main": inspected[0], "shopee_xi": inspected[1]}
    temporary = output.with_name(f".{output.name}.{uuid4().hex}.types.xlsx")
    restored = 0
    try:
        with ZipFile(io_path(output)) as source, ZipFile(io_path(temporary), "w") as target:
            parts = _sheet_parts(source)
            patches = {parts[m["target_sheet"]]: by_component[m["component"]]["blanks"].get(m["source_sheet"], {})
                       for m in mapping}
            for info in source.infolist():
                data = source.read(info)
                wanted = patches.get(info.filename)
                dimension_styles = serialization_metadata.get(info.filename, {})
                if wanted or dimension_styles:
                    root = ET.fromstring(data)
                    sheet_data = root.find(f"{NS}sheetData")
                    rows = {int(r.get("r")): r for r in sheet_data}
                    for coordinate, dtype in (wanted or {}).items():
                        col, row_no = coordinate_from_string(coordinate)
                        row = rows.get(row_no)
                        if row is None:
                            row = ET.Element(f"{NS}row", {"r": str(row_no)})
                            sheet_data.append(row)
                            rows[row_no] = row
                        cell = next((c for c in row if c.get("r") == coordinate), None)
                        if cell is None:
                            cell = ET.SubElement(row, f"{NS}c", {"r": coordinate})
                        if cell.find(f"{NS}v") is not None or cell.find(f"{NS}is") is not None or cell.find(f"{NS}f") is not None:
                            raise ValueError("空类型补正遇到已有值单元格，拒绝修改")
                        cell.set("t", dtype)
                        row[:] = sorted(row, key=lambda c: column_index_from_string(coordinate_from_string(c.get("r"))[0]))
                        restored += 1
                    sheet_data[:] = sorted(sheet_data, key=lambda r: int(r.get("r")))
                    # openpyxl omits style=0 for dimensions, but Shopee's
                    # explicit style 0 can differ from an implicit blank style.
                    for column in root.findall(f"{NS}cols/{NS}col"):
                        if int(column.get("min")) in dimension_styles.get("columns", []):
                            column.set("style", "0")
                    for row_no in dimension_styles.get("rows", []):
                        if row_no in rows:
                            rows[row_no].set("s", "0")
                    for coordinate, style_id in dimension_styles.get("cells", {}).items():
                        _, row_no = coordinate_from_string(coordinate)
                        row = rows.get(row_no)
                        cell = next((c for c in row if c.get("r") == coordinate), None) if row is not None else None
                        if cell is not None:
                            cell.set("s", str(style_id))
                    for coordinate in dimension_styles.get("empty_strings", []):
                        _, row_no = coordinate_from_string(coordinate)
                        row = rows.get(row_no)
                        cell = next((c for c in row if c.get("r") == coordinate), None) if row is not None else None
                        if cell is None or len(cell):
                            raise ValueError("空字符串补正遇到非预期单元格，拒绝修改")
                        cell.set("t", "inlineStr")
                        ET.SubElement(ET.SubElement(cell, f"{NS}is"), f"{NS}t")
                    data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
                target.writestr(info, data)
        os.replace(io_path(temporary), io_path(output))
    finally:
        io_path(temporary).unlink(missing_ok=True)
    return restored


def _xml(value) -> str:
    return ET.tostring(value.to_tree(), encoding="unicode")


def _style(cell) -> tuple:
    return (cell.number_format, _xml(cell.font), _xml(cell.fill), _xml(cell.border),
            _xml(cell.alignment), _xml(cell.protection))


def _value(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # Excel has one numeric type; 0 and 0.0 are exactly equal values.
        return ["number", int(value) if isinstance(value, float) and value.is_integer() else value]
    if isinstance(value, (datetime, date, time)):
        return [type(value).__name__, value.isoformat()]
    if isinstance(value, timedelta):
        return ["timedelta", value.days, value.seconds, value.microseconds]
    return [type(value).__name__, value]


def _digest_row(digest, row) -> None:
    digest.update(json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"))
    digest.update(b"\n")


def _dimension(dim, attributes):
    return [*(getattr(dim, key, None) for key in attributes), _style(dim)]


def _metadata(sheet) -> dict:
    return {
        "state": sheet.sheet_state,
        "freeze_panes": str(sheet.freeze_panes or ""),
        "merged_cells": sorted(str(r) for r in sheet.merged_cells.ranges),
        "columns": {key: _dimension(value, ("width", "min", "max", "hidden", "bestFit", "outlineLevel", "collapsed"))
                    for key, value in sheet.column_dimensions.items()},
        "rows": {str(key): _dimension(value, ("height", "hidden", "outlineLevel", "collapsed", "thickTop", "thickBot"))
                 for key, value in sheet.row_dimensions.items()},
        "sheet_format": _xml(sheet.sheet_format),
        "properties": _xml(sheet.sheet_properties),
        "margins": _xml(sheet.page_margins),
        "print_options": _xml(sheet.print_options),
        "page_setup": _xml(sheet.page_setup),
        "header_footer": _xml(sheet.HeaderFooter),
        "auto_filter": _xml(sheet.auto_filter),
        "protection": _xml(sheet.protection),
        "image_count": len(sheet._images),
    }


def _snapshot(sheet) -> dict:
    content, numbers, styles = hashlib.sha256(), hashlib.sha256(), hashlib.sha256()
    style_cache = {}
    count = max_row = max_column = 0
    for (row, column), cell in sorted(sheet._cells.items()):
        if cell.data_type == "f":
            raise ValueError("收入工作簿包含公式，不能静默改变公式或丢失计算缓存")
        # Unmaterialized blank/default cells have the same spreadsheet meaning;
        # styled blanks and explicit value types are always included.
        if cell.value is None and not cell.has_style and cell.data_type == "n":
            continue
        count += 1
        max_row, max_column = max(max_row, row), max(max_column, column)
        _digest_row(content, [row, column, cell.data_type, _value(cell.value)])
        _digest_row(numbers, [row, column, cell.number_format])
        style_id = cell.style_id
        if style_id not in style_cache:
            style_cache[style_id] = hashlib.sha256(json.dumps(_style(cell), ensure_ascii=False).encode("utf-8")).hexdigest()
        _digest_row(styles, [row, column, style_cache[style_id]])
    return {"cell_count": count, "max_row": max_row, "max_column": max_column,
            "content_sha256": content.hexdigest(), "number_format_sha256": numbers.hexdigest(),
            "style_sha256": styles.hexdigest(), "metadata": _metadata(sheet)}


def _copy_style(source, target) -> None:
    for key in ("font", "fill", "border", "alignment", "protection"):
        setattr(target, key, copy(getattr(source, key)))
    target.number_format = source.number_format


def _copy_sheet(source, target) -> None:
    for (row, column), cell in source._cells.items():
        dest = target.cell(row, column)
        dest._value, dest.data_type = cell.value, cell.data_type
        # Even a source default style can differ from the main book's style 0.
        _copy_style(cell, dest)
        if getattr(cell, "comment", None):
            dest.comment = copy(cell.comment)
    for attr in ("sheet_properties", "sheet_format", "views", "page_margins", "page_setup", "print_options",
                 "HeaderFooter", "auto_filter", "protection", "row_breaks", "col_breaks"):
        setattr(target, attr, deepcopy(getattr(source, attr)))
    target.sheet_state = source.sheet_state
    target.freeze_panes = source.freeze_panes
    for key, dimension in source.column_dimensions.items():
        new = copy(dimension)
        new.parent = target
        _copy_style(dimension, new)
        target.column_dimensions[key] = new
    for key, dimension in source.row_dimensions.items():
        new = copy(dimension)
        new.parent = target
        _copy_style(dimension, new)
        target.row_dimensions[key] = new
    for merged in source.merged_cells.ranges:
        target.merge_cells(str(merged))
    for image in source._images:
        target.add_image(deepcopy(image))


def _xi_name(source: str, used: set[str]) -> str:
    base = "XI " + source
    candidate = base[:31]
    serial = 2
    while candidate.casefold() in used:
        suffix = f" ({serial})"
        candidate = base[:31 - len(suffix)] + suffix
        serial += 1
    used.add(candidate.casefold())
    return candidate


def merge_income_workbooks(main_path: str | Path, xi_path: str | Path, output_path: str | Path) -> dict:
    main_path, xi_path, output_path = (Path(p).resolve() for p in (main_path, xi_path, output_path))
    if output_path in {main_path, xi_path} or main_path == xi_path:
        raise ValueError("合成目标不能覆盖原收入文件")
    before = {str(p): file_digest(p) for p in (main_path, xi_path)}
    inspected = [_inspect(p) for p in (main_path, xi_path)]
    if sum(item["cell_count"] for item in inspected) > MAX_CELLS:
        raise ValueError("两套收入单元格总数超过安全合成内存上限，原件已保留")
    expected, mapping = [], []
    serialization_metadata = {}
    main = xi = None
    try:
        main = load_workbook(io_path(main_path), data_only=False, keep_links=True)
        xi = load_workbook(io_path(xi_path), data_only=False, keep_links=True)
        if main.epoch != xi.epoch or main.loaded_theme != xi.loaded_theme:
            raise ValueError("两套收入日期系统或主题不同，不能安全保留格式")
        used = {name.casefold() for name in main.sheetnames}
        for sheet in main.worksheets:
            mapping.append({"component": "main", "source_path": str(main_path),
                            "source_sheet": sheet.title, "target_sheet": sheet.title})
            expected.append(_snapshot(sheet))
        for sheet in xi.worksheets:
            name = _xi_name(sheet.title, used)
            mapping.append({"component": "shopee_xi", "source_path": str(xi_path),
                            "source_sheet": sheet.title, "target_sheet": name})
            expected.append(_snapshot(sheet))
            _copy_sheet(sheet, main.create_sheet(name))
        for index, sheet in enumerate(main.worksheets, 1):
            serialization_metadata[f"xl/worksheets/sheet{index}.xml"] = {
                "columns": [d.min or column_index_from_string(k)
                            for k, d in sheet.column_dimensions.items() if d.style_id == 0],
                "rows": [k for k, d in sheet.row_dimensions.items() if d.style_id == 0],
                "cells": {c.coordinate: c.style_id for c in sheet._cells.values()
                          if not c.has_style and c.style_id != 0},
                "empty_strings": [c.coordinate for c in sheet._cells.values()
                                  if c.data_type == "s" and c.value == ""],
            }
        main.save(io_path(output_path))
    finally:
        if main is not None:
            main.close()
        if xi is not None:
            xi.close()
        main = xi = None
        gc.collect()
    restored = _restore_serialization_metadata(output_path, mapping, inspected, serialization_metadata)
    verified = load_workbook(io_path(output_path), data_only=False, keep_links=True)
    evidence = []
    try:
        if verified.sheetnames != [m["target_sheet"] for m in mapping]:
            raise ValueError("合成回读工作表数量或顺序与两套原件不一致")
        for item, wanted, sheet in zip(mapping, expected, verified.worksheets):
            actual = _snapshot(sheet)
            if actual != wanted:
                failed = ", ".join(key for key in wanted if actual.get(key) != wanted[key])
                raise ValueError(f"合成回读校验失败：{item['target_sheet']} 的 {failed} 与原件不一致")
            evidence.append({k: item[k] for k in ("component", "source_sheet", "target_sheet")} |
                            {k: actual[k] for k in actual if k != "metadata"})
    finally:
        verified.close()
    with ZipFile(io_path(output_path)) as archive:
        output_media = [hashlib.sha256(archive.read(n)).hexdigest() for n in archive.namelist() if n.startswith("xl/media/")]
    if Counter(output_media) != Counter(m for item in inspected for m in item["media"]):
        raise ValueError("合成回读图片资源与源工作簿不一致")
    if any(file_digest(Path(path)) != digest for path, digest in before.items()):
        raise ValueError("合成期间收入原件发生变化，已拒绝定稿")
    digest, size = file_digest(output_path)
    return {"sha256": digest, "size": size, "sheet_mapping": mapping,
            "verification": {"method": "full_cell_roundtrip", "formula_policy": "reject",
                             "formula_count": 0, "sheets": evidence,
                             "media_count": len(output_media), "typed_blanks_restored": restored,
                             "source_unchanged": True},
            "transform_version": TRANSFORM_VERSION}
