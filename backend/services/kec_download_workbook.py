"""Stream KEC report rows to a validated single-warehouse workbook."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import xlsxwriter

WAREHOUSE = "KECVN-04"
SHEET_NAMES = {"inbound": "入库明细", "outbound": "出库明细"}
# Preserve the order, line breaks and spacing in KEC's two report templates.
HEADERS = {
    "inbound": (
        "Client\n客户编码", "Warehouse\n仓库代码", "ASN Number\n入库单号",
        "ASN Created Date\n创建时间", "ETA\n预计到仓时间", "Actual Arrival Date\n实际到仓时间",
        "Partially Received Completed At\n部分收货完成时间", "ASN Confirmed at\n入库单完成时间",
        "SKU Name\n货品名称", "SKU Code\n货品编码", "PO Number\n采购订单编号",
        "Estimated Qty\n预估数量", "Received at\n收货时间", "Received Qty\n实收数量",
        "Is Return ASN\n是否退件单", "Return Type\n退件类型", "Batch Number\n货品批次号",
        "Expiry Date\n过期日期", "Manufacture Date\n生产日期", "UDF 1\n", "UDF 2\n", "UDF 3\n",
        "Status\n", "Brand\n品牌", "Specification1\n属性1", "Specification2\n属性2", "Specification3\n属性3",
    ),
    "outbound": (
        "Client\n 客户", "Warehouse\n 仓库", "Order Created Date\n 订单创建时间",
        "Order Number\n 客户订单号", "Platform Order Number\n 平台订单号",
        "Tracking Number\n 追踪编号", "Order Status\n 订单状态",
        "Consignee Name\n 收货人姓名", "Consignee Company\n 收货人公司名",
        "Consignee Tel\n 收货人电话", "Consignee Address\n 收货人地址",
        "Consignee City\n 收货人城市", "Consignee Province\n 收货人省份",
        "Consignee Country\n 收货人国家", "Consignee Postal Code\n 收货人邮编",
        "Shipper Name\n 发货人姓名", "Shipper Company\n 发货人公司名",
        "Shipper Tel\n 发货人电话", "Shipper Address\n 发货人地址",
        "Shipper City\n 发货人城市", "Shipper Province\n 发货人省份",
        "Shipper Country\n 发货人国家", "Shipper Postal Code\n 发货人邮编",
        "SKU Code\n 商品编码", "SKU Barcode\n 商品条码", " Temperature Condition\n 商品温度条件",
        "Description\n 商品描述", " Declare Name\n 商品申报名称", "Order Required QTY\n 订单需求数量",
        "Order Packed QTY\n 订单打包数量 ", "UDF 1\n 自定义 1", "UDF 2\n 自定义 2", "UDF 3\n 自定义 3",
        "Serial Number\n 序列号", "Unit Price\n 商品单价", "Currency\n 币种",
        "Logistics Provider\n 物流供应商", "Logistics Code\n 物流供应商代码",
        "Requested Delivery Date\n 请求交货日期", "Requested Delivery Time\n 请求交货时间",
        "Remark\n 备注", "Hold Reason\n 挂起原因", "Hold Remark\n 挂起备注",
    ),
}

# Zero-based source columns. Neither an order nor an ASN is a unique detail key.
_COMPACT = {
    "inbound": (0, 1, 2, 3, 7, 9, 10, 11, 12, 13, 14, 15, 16, 22),
    "outbound": (0, 1, 2, 3, 4, 5, 6, 23, 28, 29, 36, 37),
}
_NUMERIC = {"inbound": {11, 13}, "outbound": {28, 29, 34}}
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")
_MAX_ROWS = 1_048_575  # One row is reserved for the header.


def _width(header: str) -> int:
    field = header.splitlines()[0].strip()
    if field.endswith(("Address", "Description", "Remark", "Name")):
        return 35
    if field.endswith(("Number", "Code", "Barcode")):
        return 27
    if field.endswith(("Date", "Time", " at", " At")):
        return max(23, len(field) + 4)
    return max(17, len(field) + 5)


class KecWorkbook:
    def __init__(self, output_file: Path, *, full_columns: bool, check_cancel: Callable[[], None]):
        self.output_file = Path(output_file)
        self.check_cancel = check_cancel
        self.counts = {kind: 0 for kind in HEADERS}
        self.excluded_count = 0
        self._columns = {
            kind: tuple(range(len(labels))) if full_columns else _COMPACT[kind]
            for kind, labels in HEADERS.items()
        }
        self._sheets = {}

    def __enter__(self):
        self._context = self._stream()
        return self._context.__enter__()

    def __exit__(self, *exc):
        return self._context.__exit__(*exc)

    @contextmanager
    def _stream(self):
        self.check_cancel()
        if self.output_file.exists():
            raise FileExistsError("同名文件已存在，请更换文件名后重试")
        self.output_file.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".kec-download-", dir=self.output_file.parent) as folder:
            temp = Path(folder) / "data.xlsx"
            options = {
                "constant_memory": True, "tmpdir": folder, "use_zip64": True,
                "strings_to_numbers": False, "strings_to_formulas": False, "strings_to_urls": False,
            }
            with xlsxwriter.Workbook(str(temp), options) as self._book:
                self._header = self._book.add_format({
                    "bold": True, "font_color": "#FFFFFF", "bg_color": "#195969",
                    "align": "center", "valign": "vcenter", "text_wrap": True,
                })
                yield self
                self.check_cancel()
                if not self._sheets:
                    raise ValueError("至少选择一类 KEC 明细")
                for kind, sheet in self._sheets.items():
                    sheet.autofilter(0, 0, self.counts[kind], len(self._columns[kind]) - 1)
            self._verify(temp)
            self.check_cancel()
            # The final operation must still refuse a file created by a competing task.
            if os.name == "nt":
                temp.rename(self.output_file)
            else:
                os.link(temp, self.output_file)

    def add_sheet(self, kind: str) -> None:
        self.check_cancel()
        if kind not in HEADERS or kind in self._sheets:
            raise ValueError("KEC 明细类型无效或工作表重复")
        sheet = self._book.add_worksheet(SHEET_NAMES[kind])
        self._sheets[kind] = sheet
        sheet.freeze_panes(1, 2)
        sheet.set_row(0, 40)
        sheet.set_tab_color("#195969" if kind == "inbound" else "#2D6897")
        for dest, source in enumerate(self._columns[kind]):
            label = HEADERS[kind][source]
            sheet.set_column(dest, dest, _width(label))
            sheet.write_string(0, dest, label, self._header)

    def append(self, kind: str, row: Sequence[str]) -> bool:
        self.check_cancel()
        if kind not in self._sheets:
            raise ValueError("请先添加相应的 KEC 明细工作表")
        label = SHEET_NAMES[kind]
        if len(row) != len(HEADERS[kind]):
            raise ValueError(f"{label}列数与导出模板不符，请核对 KEC 报表类型")
        warehouse = str(row[1] or "").strip()
        if not warehouse:
            raise ValueError(f"{label}缺少仓库代码，无法确认数据归属")
        if warehouse != WAREHOUSE:
            self.excluded_count += 1
            return False
        number = self.counts[kind] + 1
        if number > _MAX_ROWS:
            raise ValueError(f"{label}超过 Excel 单表行数上限，请缩小日期范围")
        sheet = self._sheets[kind]
        for dest, source in enumerate(self._columns[kind]):
            value = row[source]
            if value is None or value == "":
                continue
            text = warehouse if source == 1 else str(value)
            if source in _NUMERIC[kind] and len(text) <= 16 and _NUMBER.fullmatch(text.strip()):
                result = sheet.write_number(number, dest, Decimal(text))
            else:
                # Literal strings keep leading zeros, long identifiers and formula-like text intact.
                result = sheet.write_string(number, dest, text)
            if result:
                raise ValueError(f"{label}第 {number + 1} 行写入失败，请检查字段长度和 Excel 限制")
        self.counts[kind] = number
        return True

    def _verify(self, path: Path) -> None:
        # Stream the worksheet members to EOF so zipfile checks their CRC. Row tags
        # in literal data are XML-escaped. Keep a short tail for tags split across reads.
        with ZipFile(path) as archive:
            archive.getinfo("xl/workbook.xml")
            for index, kind in enumerate(self._sheets, 1):
                rows = 0
                tail = b""
                with archive.open(f"xl/worksheets/sheet{index}.xml") as stream:
                    while chunk := stream.read(1024 * 1024):
                        self.check_cancel()
                        block = tail + chunk
                        rows += block.count(b"<row ")
                        tail = block[-4:]
                if rows != self.counts[kind] + 1:
                    raise ValueError(f"{SHEET_NAMES[kind]}写入行数校验失败，本次未保存文件")
