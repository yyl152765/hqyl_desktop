"""Archive a monthly withdrawal evidence bundle without overwriting past runs."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path


WITHDRAWAL_ROOT_ID = "228929324648"


def _metadata(client, identity):
    from alibabacloud_dingtalk.storage_1_0 import models
    from alibabacloud_tea_util import models as util_models
    response = client.client.get_dentry_with_options(
        client.space_id, str(identity), models.GetDentryRequest(union_id=client.union_id),
        client._headers(models.GetDentryHeaders), util_models.RuntimeOptions(),
    )
    return response.body.dentry


def _read_json(path):
    raw = path.read_bytes()
    value = json.loads(raw.decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("来源凭证必须是 JSON 对象")
    return value, hashlib.sha256(raw).hexdigest()


def _scope(job, result, payload):
    if not str(job.store_id or ""):
        raise ValueError("缺少稳定店铺身份")
    expected = {"store_id": str(job.store_id), "store_name": str(result.store_name),
                "country": str(job.country), "start_date": str(job.start_date),
                "end_date": str(job.end_date)}
    actual = payload.get("scope") or {}
    for field, value in expected.items():
        if not value or str(getattr(result, field, "")) != value or str(actual.get(field, "")) != value:
            raise ValueError(f"来源凭证与本次店铺或统计范围不一致：{field}")
    if actual.get("month") != str(job.start_date)[:7]:
        raise ValueError("来源凭证统计月份不一致")
    return expected


def _inside(root, path):
    path = Path(path).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size <= 0:
        raise ValueError("归档文件必须属于本店铺证据目录且非空")
    return path


def _collection(job, result, payload, expected, path, *, complete):
    collection, digest = _read_json(path)
    for field, value in expected.items():
        if str(collection.get(field, "")) != value:
            raise ValueError(f"逐笔明细与来源凭证统计范围不一致：{field}")
    if complete:
        merchant = str(getattr(result, "merchant_id", "") or "")
        if (not re.fullmatch(r"[1-9][0-9]*", merchant)
                or str(collection.get("merchant_id", "")) != merchant
                or str((payload.get("scope") or {}).get("merchant_id", "")) != merchant):
            raise ValueError("商户身份未与来源截图及逐笔明细一致绑定")
        records = collection.get("transaction_records")
        if records is None:
            records = collection.get("records")
        if not isinstance(records, list) or records != payload.get("records"):
            raise ValueError("待登记逐笔明细与截图凭证记录不一致")
        if "records" in collection and collection["records"] != records:
            raise ValueError("逐笔明细包含互相矛盾的记录集合")
        values = {"collection_outcome": collection.get("outcome") or collection.get("collection_outcome"),
                  "collection_complete": collection.get("collection_complete"),
                  "empty_confirmed": collection.get("empty_confirmed"),
                  "record_count": collection.get("record_count"), "currency": collection.get("currency"),
                  "amount": collection.get("amount")}
        if any(value != payload.get(field) for field, value in values.items()):
            raise ValueError("待登记汇总金额或采集状态与截图凭证不一致")
    return collection, digest


def _bundle(job, result, *, complete):
    from backend.services.lazada_withdrawal_evidence import _png_info, validate_evidence_manifest
    manifest = Path(result.evidence_manifest).resolve(strict=True)
    root = manifest.parent
    payload, manifest_digest = _read_json(manifest)
    expected = _scope(job, result, payload)
    if complete:
        if not result.evidence_complete:
            raise ValueError("缺少完整来源凭证")
        validate_evidence_manifest(manifest)
    files = [manifest]
    collection = None
    collection_path = str(getattr(result, "collection_file", "") or "")
    collection_digest = ""
    if complete or collection_path:
        path = _inside(root, collection_path)
        collection, collection_digest = _collection(job, result, payload, expected, path, complete=complete)
        files.append(path)
    local_files = getattr(result, "local_files", []) or []
    if complete and not any(Path(file).suffix.lower() == ".xlsx" for file in local_files):
        raise ValueError("完整归档缺少本次提现 Excel")
    for file in local_files:
        files.append(_inside(root, file))
    images = []
    for entry in payload.get("screenshots", []) or []:
        path = _inside(root, root / str(entry.get("path", "")))
        actual = _png_info(path)
        if any(entry.get(key) != actual[key] for key in ("size", "sha256", "width", "height")):
            raise ValueError("来源截图与证据清单的大小或哈希不一致")
        images.append(path)
    if complete:
        # Preserve all original PNGs; unexpected files are still fully checked.
        images.extend(_inside(root, path) for path in (root / "screenshots").glob("*.png"))
    else:
        for name in ("diagnostic_screenshot", "income_diagnostic_screenshot"):
            value = str(getattr(result, name, "") or "")
            if value:
                images.append(_inside(root, value))
    if not images:
        raise ValueError("没有可归档的真实来源截图")
    for path in images:
        _png_info(path)
    files.extend(images)
    inventory = {}
    for path in sorted(set(files)):
        path = _inside(root, path)
        raw = path.read_bytes()
        inventory[path] = {"path": path.relative_to(root).as_posix(), "bytes": len(raw),
                           "sha256": hashlib.sha256(raw).hexdigest()}
    if inventory[manifest]["sha256"] != manifest_digest:
        raise ValueError("来源清单在校验期间发生变化")
    if collection_path and inventory[Path(collection_path).resolve()]["sha256"] != collection_digest:
        raise ValueError("逐笔明细在校验期间发生变化")
    return root, manifest_digest, collection, inventory


def _assert_unchanged(inventory):
    for path, item in inventory.items():
        if not path.is_file():
            raise RuntimeError("来源凭证文件在归档期间消失")
        raw = path.read_bytes()
        if len(raw) != item["bytes"] or hashlib.sha256(raw).hexdigest() != item["sha256"]:
            raise RuntimeError("来源凭证文件在归档期间发生变化，已停止登记")


def _archive(job, result, *, run_id, client, complete):
    from backend.services import lazada_withdrawal_statistics as service
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(run_id)):
        raise ValueError("归档批次标识无效")
    root, manifest_digest, collection, inventory = _bundle(job, result, complete=complete)
    client = client or service._create_drive_client(job)
    country = service.COUNTRIES[job.country]
    parent = country["drive_root_id"]
    if not parent:
        parent = client.ensure_folder(WITHDRAWAL_ROOT_ID, "lazada" + country["name"]).id
    folder = client.ensure_path(
        [job.start_date[:7], service._safe_name(job.store_id + "_" + result.store_name),
         run_id if complete else run_id + "_diagnostic"],
        parent_id=parent,
    )
    uploaded = []
    for path, item in inventory.items():
        _assert_unchanged({path: item})
        relative = path.relative_to(root)
        destination = folder
        if len(relative.parts) > 1:
            destination = client.ensure_path(relative.parts[:-1], parent_id=folder.id)
        entry = client.upload_file(str(path), destination.id, file_name=path.name, overwrite=False)
        _assert_unchanged({path: item})
        actual = _metadata(client, entry.id)
        if str(actual.name) != path.name or int(actual.size or 0) != item["bytes"]:
            raise RuntimeError("钉盘归档读回的文件名或大小不一致")
        uploaded.append({**item, "dentry_id": str(entry.id)})
    actual_folder = _metadata(client, folder.id)
    node = str(getattr(actual_folder, "uuid", "") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", node):
        raise RuntimeError("钉盘未返回可用的长期文件夹节点，暂不登记金额")
    # UUID is returned by DingTalk; never construct a node from the numeric ID.
    url = "https://alidocs.dingtalk.com/i/nodes/" + node
    _assert_unchanged(inventory)
    receipt = {"folder_id": str(folder.id), "evidence_url": url, "files": uploaded,
               "manifest_sha256": manifest_digest, "diagnostic": not complete,
               "evidence_complete": complete}
    if complete:
        # The caller registers exactly this validated snapshot, never a fresh
        # read from a mutable local JSON after the evidence has been archived.
        receipt["collection"] = collection
    receipt_name = "archive-receipt.json" if complete else "diagnostic-archive-receipt.json"
    (root / receipt_name).write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    return receipt


def archive_withdrawal_evidence(job, result, *, run_id, client=None):
    """Archive and bind a complete bundle; return the validated collection."""
    return _archive(job, result, run_id=run_id, client=client, complete=True)


def archive_withdrawal_diagnostics(job, result, *, run_id, client=None):
    """Archive real failure evidence only; never authorize amount registration."""
    return _archive(job, result, run_id=run_id, client=client, complete=False)
