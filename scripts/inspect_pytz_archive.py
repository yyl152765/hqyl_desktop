"""Read frozen module indexes without importing or executing the inspected application."""
from __future__ import annotations

import hashlib
import json
import marshal
from pathlib import Path
import struct
import sys
import zlib


MAGIC = b"MEI\014\013\012\013\016"
LIMIT = 8 * 1024 * 1024


def unpack_data(data: bytes) -> bytes:
    decoder = zlib.decompressobj()
    result = decoder.decompress(data, LIMIT + 1)
    if len(result) > LIMIT or not decoder.eof:
        raise ValueError("Archive entry exceeds inspection limit or is incomplete")
    return result


def inspect_archive(path: Path) -> dict:
    if path.name.lower() != "hqylautomation.exe":
        raise ValueError("Select HQYLAutomation.exe from the installation directory")
    if not 0 < path.stat().st_size <= 512 * 1024 * 1024:
        raise ValueError("Executable size is unsupported")
    data = path.read_bytes()
    if not data.startswith(b"MZ"):
        raise ValueError("Selected file is not a Windows executable")
    cookie = data.rfind(MAGIC)
    size = struct.calcsize("!8sIIII64s")
    if cookie < 0 or cookie + size > len(data):
        raise ValueError("Frozen application archive not found")
    _, archive_size, toc_offset, toc_size, python_version, _ = struct.unpack_from("!8sIIII64s", data, cookie)
    start = cookie + size - archive_size
    end = start + toc_offset + toc_size
    if start < 0 or not 0 < toc_size <= LIMIT or not start <= start + toc_offset < end <= cookie:
        raise ValueError("Invalid application archive bounds")
    outer = {}
    pos = start + toc_offset
    while pos < end:
        if pos + 18 > end:
            raise ValueError("Incomplete archive table")
        length, offset, packed_size, raw_size, compressed, kind = struct.unpack_from("!IIIIBc", data, pos)
        if length <= 18 or pos + length > end or start + offset + packed_size > cookie:
            raise ValueError("Invalid archive entry")
        name = data[pos + 18:pos + length].rstrip(b"\0").decode("utf-8")
        if kind != b"o":
            if name in outer:
                raise ValueError("Duplicate archive entry")
            outer[name] = (offset, packed_size, raw_size, compressed, kind)
        pos += length
    pyz_entries = [v for n, v in outer.items() if n.endswith(".pyz") and v[4] == b"z"]
    if len(pyz_entries) != 1 or "desktop_entry" not in outer:
        raise ValueError("Unsupported desktop application layout")
    offset, packed_size, _, compressed, _ = pyz_entries[0]
    if compressed:
        raise ValueError("Unsupported compressed PYZ container")
    pyz = data[start + offset:start + offset + packed_size]
    if len(pyz) < 12 or pyz[:4] != b"PYZ\0":
        raise ValueError("Invalid Python archive")
    table_start = struct.unpack_from("!i", pyz, 8)[0]
    if not 12 <= table_start < len(pyz) or len(pyz) - table_start > LIMIT:
        raise ValueError("Invalid Python archive table bounds")
    # Only the cross-version table of primitive names/offsets is unmarshaled.
    # Application code blobs are never unmarshaled or executed.
    entries = marshal.loads(pyz[table_start:])
    if not isinstance(entries, (dict, list, tuple)) or len(entries) > 100000:
        raise ValueError("Unsupported module table")
    modules = dict(entries)
    for name, entry in modules.items():
        if not isinstance(name, str) or not isinstance(entry, tuple) or len(entry) != 3:
            raise ValueError("Invalid module table entry")
        kind, offset, length = entry
        if any(type(v) is not int for v in entry) or kind not in (0, 1, 2, 3):
            raise ValueError("Unsupported module entry type")
        if offset < 0 or length < 0 or offset + length > table_start:
            raise ValueError("Invalid module entry bounds")
    required = {"backend.app_bridge", "launcher.main", "pandas", "pandas.compat._optional"}
    if not required.issubset(modules):
        raise ValueError("Selected program is not a supported HQYL desktop build")

    def raw(name: str) -> bytes:
        _, offset, length = modules[name]
        return unpack_data(pyz[offset:offset + length])

    self_check = b"--self-check-report=" in raw("launcher.main")
    has_pytz = any(n == "pytz" or n.startswith("pytz.") for n in modules)
    return {"ok": True, "sha256": hashlib.sha256(data).hexdigest(),
            "python_version": python_version, "module_count": len(modules),
            "has_pytz_modules": has_pytz, "supports_self_check": self_check,
            "eligible": not has_pytz and self_check}


if __name__ == "__main__":
    try:
        result = inspect_archive(Path(sys.argv[1]))
        print(json.dumps(result))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        raise SystemExit(1)
