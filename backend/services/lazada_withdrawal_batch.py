"""Four-country monthly orchestration using the desktop WebDriver lifecycle."""
from __future__ import annotations

import hashlib
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from backend.core.ziniao_browser import ZiniaoBrowser
from backend.services.lazada_withdrawal_catalog import build_crossborder_catalog


_BATCH_LOCK = threading.Lock()


def _save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def browser_request(job):
    return {"account_id": job.account_id, "company": job.company, "username": job.username,
            "password": job.password, "client_path": job.client_path, "webdriver_path": job.webdriver_path}


def get_withdrawal_catalog(request, *, browser_factory=ZiniaoBrowser):
    transport = browser_factory(request)
    try:
        transport.ready()
        catalog = build_crossborder_catalog(transport.list_stores(), countries=request.get("countries") or ("PH", "MY", "TH", "VN"))
        return {"ok": True, "stores": catalog["selected"], **catalog}
    finally:
        transport.close()


@contextmanager
def _process_lock(root, month):
    """Cross-process lock on this executor; not a cross-machine lease."""
    # The target document is fixed, so changing the export directory must not
    # allow a second desktop process to mutate the same document/month.
    from backend.services.lazada_withdrawal_monthly import DOC_ID
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    path = local / "HQYLAutomation" / "locks" / ("withdrawal_" + DOC_ID + "_" + month + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt
            if path.stat().st_size == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        locked = True
        yield
    except OSError as exc:
        if not locked:
            raise RuntimeError("本机已有相同月份的提现登记任务，请等待完成") from exc
        raise
    finally:
        if locked and os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        handle.close()


def _select(catalog, job, operator, logger):
    selected = catalog["selected"]
    if job.store_scope == "all_crossborder":
        return selected
    if job.store_ids:
        expected = set(job.store_ids)
        selected = [store for store in selected if store["store_id"] in expected]
        if {store["store_id"] for store in selected} != expected:
            raise ValueError("补跑店铺不在本次授权的跨境名单中，请刷新名单")
        return selected
    rows = [{**store, "browserName": store["store_name"], "browserId": store["store_id"],
             "platformName": store["platform_name"]} for store in selected]
    # Preserve the established unique country/number alias rule for manual retry.
    matched, missing = operator._filter_lazada_stores(rows, list(job.store_names), logger)
    if missing:
        raise ValueError("补跑名单未唯一匹配：" + "、".join(missing))
    return matched


def _collect_store(transport, store, job, run_dir, logger):
    from backend.services import lazada_withdrawal_statistics as service
    store_id = store["store_id"]
    current_job = replace(job, country=store["country"], store_id=store_id,
                          store_names=(store["store_name"],), collect_evidence=True, defer_archive=True)
    destination = run_dir / store["country"] / service._safe_name(store_id + "_" + store["store_name"])
    destination.mkdir(parents=True, exist_ok=True)
    try:
        transport.open_store({"store_id": store_id, "store_name": store["store_name"]})
        driver = transport.drivers[store_id]
        driver._ziniao_loader = transport.browser
        driver._ziniao_store_name = store["store_name"]
        driver._lazada_target_country = store["country"]
        driver.set_window_size(1500, 950)
        if job.browser_window_mode == "background":
            driver.set_window_position(-32000, -32000)
        downloads = destination / "downloads"
        downloads.mkdir(exist_ok=True)
        driver.execute_cdp_cmd("Page.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(downloads)})
        result = service._process_ph_my(driver, current_job, store["store_name"], destination, logger,
                                        browser_download_dir=str(downloads))
        result.store_id = store_id
        result.requested_store_name = store["store_name"]
        # Merchant identity must come from the actual page, never from the
        # browser configuration ID. The page adapter fills it after navigation.
        result.merchant_id = str(getattr(driver, "_withdrawal_merchant_id", "") or "")
        return current_job, result
    except Exception as exc:
        return current_job, service.StoreResult(
            store["country"], store["store_name"], store["store_name"], job.start_date, job.end_date,
            status="failed", message=str(exc), store_id=store_id, finished_at=service._now_text(),
        )
    finally:
        try:
            transport.close_store(store_id)
        except Exception:
            # Preserve the collected result so the worker can checkpoint it;
            # cleanup_failed stops the next store after saving this outcome.
            transport.cleanup_failed = True


def run_monthly_withdrawal(job, progress=None, *, browser_factory=ZiniaoBrowser,
                           registrar_factory=None, archive_func=None, collect_func=None,
                           diagnostic_archive_func=None):
    from backend.services import lazada_withdrawal_statistics as service
    from backend.services.lazada_withdrawal_monthly import from_operator_service
    from backend.services.lazada_withdrawal_archive import archive_withdrawal_evidence, archive_withdrawal_diagnostics
    registrar_factory = registrar_factory or from_operator_service
    archive_func = archive_func or archive_withdrawal_evidence
    diagnostic_archive_func = diagnostic_archive_func or archive_withdrawal_diagnostics
    collect_func = collect_func or _collect_store
    root = Path(job.output_root or (Path.cwd() / "outputs"))
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:8]
    run_dir = root / "lazada_withdrawal_statistics" / job.month / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    logger, log_file = service._make_logger(run_dir, progress)
    results, errors, transports = [], [], []
    catalog = {"selected": [], "pending": [], "excluded": [], "counts": {}}
    registrar = None
    selected = []
    if not _BATCH_LOCK.acquire(blocking=False):
        for handler in list(logger.handlers):
            handler.close()
            logger.removeHandler(handler)
        raise RuntimeError("已有跨境提现任务运行中，请等待完成")
    try:
        with _process_lock(root, job.month):
            operator, withdrawal, _, _ = service._reference_modules()
            app_key, app_secret, user_id = service._resolve_drive_credentials(job)
            request = browser_request(job)
            primary = browser_factory(request)
            transports.append(primary)
            primary.prepare_task(progress=progress)
            rows = primary.list_stores()
            catalog = build_crossborder_catalog(rows, countries=job.countries)
            selected = _select(catalog, job, operator, logger)
            if not selected:
                raise ValueError("未找到本次范围中已明确国家和跨境身份的店铺")
            _save(run_dir / "catalog.json", {**catalog, "selected": selected, "month": job.month,
                                             "account_fingerprint": primary.profile})
            logger.info("本月 %s：明确跨境店铺 %s，待核对 %s", job.month, len(selected), len(catalog["pending"]))
            registrar = registrar_factory(operator, app_key=app_key,
                app_secret=app_secret, user_id=user_id,
                month=job.month, artifact_dir=run_dir / "registration", run_id=run_id)
            mapping = registrar.prepare(selected, partial_scope=job.store_scope == "selected")
            # One WebDriver owner per worker, each bound to the same account and
            # validated full catalog. Do not share mutable driver handles.
            workers = min(job.max_concurrent_stores, len(selected))
            for _ in range(1, workers):
                transport = browser_factory(request)
                transports.append(transport)
                # The automation client is global. Restart exactly once above;
                # restarting per worker would invalidate every active driver.
                fresh = transport.list_stores()
                if {(x["store_id"], x["store_name"]) for x in fresh} != {(x["store_id"], x["store_name"]) for x in rows}:
                    raise RuntimeError("运行期间紫鸟名单变化，请重新刷新后开始")
            withdrawal.configure_runtime(output_dir=str(run_dir), logger=logger)
            def execute_group(transport, group):
                group_results = []
                for store in group:
                    logger.info("开始 %s %s", store["country"], store["store_name"])
                    if store["store_id"] not in mapping:
                        result = service.StoreResult(store["country"], store["store_name"], store["store_name"],
                            job.start_date, job.end_date, store_id=store["store_id"], status="failed",
                            message="目标月份表未完成准备，未采集或登记")
                        group_results.append(result)
                        continue
                    current_job, result = collect_func(transport, store, job, run_dir, logger)
                    if result.status in {"success", "no_data"} and result.evidence_complete:
                        try:
                            receipt = archive_func(current_job, result, run_id=run_id)
                            result.evidence_url = receipt["evidence_url"]
                            result.evidence_upload_status = "uploaded"
                            result.uploaded_count = len(receipt["files"])
                            collection = receipt["collection"]
                            outcome = registrar.register(store, collection, evidence_url=result.evidence_url,
                                evidence_complete=result.evidence_complete, evidence_id=receipt["manifest_sha256"],
                                merchant_id=result.merchant_id)
                            result.sheet_write_status = outcome["status"]
                            result.sheet_write_reason = str(outcome.get("reason") or "")
                            if outcome["status"] != "written":
                                raise RuntimeError(result.sheet_write_reason or "登记未完成")
                            result.amount = str(outcome.get("amount") or collection.get("amount") or "")
                            result.usd_total = str(outcome.get("usd_total") or "")
                            result.online_sheet_url = operator.DINGTALK_DOC_NODE
                            result.message = "已确认无提现并登记" if result.no_data else "来源凭证已归档，在线登记及回读完成"
                            if result.country == "VN" and result.usd_total == "":
                                result.message += "；按越南盾 VND 登记，美元实付未确认"
                        except Exception as exc:
                            result.status = "partial_success"
                            result.message = f"采集已保存，归档或登记未完成：{exc}"
                            if not result.evidence_upload_status:
                                result.evidence_upload_status = "failed"
                            if not result.sheet_write_status:
                                result.sheet_write_status = "not_written"
                    elif result.evidence_manifest:
                        try:
                            receipt = diagnostic_archive_func(current_job, result, run_id=run_id)
                            result.evidence_url = receipt["evidence_url"]
                            result.evidence_upload_status = "diagnostic_uploaded"
                            result.uploaded_count = len(receipt["files"])
                        except Exception as exc:
                            result.evidence_upload_status = "failed"
                            result.message += f"；诊断凭证归档失败：{exc}"
                    if result.sheet_write_status != "written":
                        try:
                            failure = registrar.record_failure(store, result.message, evidence_url=result.evidence_url)
                            if failure and failure.get("status") == "failure_unrecorded":
                                result.message += "；在线失败状态回填未完成，详见本地回执"
                        except Exception as exc:
                            logger.warning("失败状态回填未完成：%s", type(exc).__name__)
                    result.finished_at = service._now_text()
                    _save(run_dir / "checkpoints" / (store["store_id"] + ".json"), asdict(result))
                    logger.info("%s：%s", store["store_name"], result.message)
                    group_results.append(result)
                    if transport.auth_failed or transport.cleanup_failed:
                        raise RuntimeError("紫鸟会话失效或店铺未确认关闭，停止本执行器后续店铺")
                return group_results
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(execute_group, transport, selected[index::workers])
                           for index, transport in enumerate(transports)]
                for future in as_completed(futures):
                    try:
                        results.extend(future.result())
                    except Exception as exc:
                        errors.append(str(exc))
            # Recover per-store checkpoints if a worker stopped after returning
            # some successful stores. Never lose already registered outcomes.
            known = {item.store_id for item in results}
            for file in (run_dir / "checkpoints").glob("*.json"):
                data = json.loads(file.read_text(encoding="utf-8"))
                if data["store_id"] not in known:
                    results.append(service.StoreResult(**data))
                    known.add(data["store_id"])
    except Exception as exc:
        errors.append(str(exc))
        logger.error("月度任务中断：%s", exc)
    finally:
        for transport in transports:
            try:
                transport.close()
            except Exception:
                errors.append("紫鸟店铺关闭状态未确认")
        _BATCH_LOCK.release()
    known = {item.store_id for item in results}
    for store in selected:
        if store["store_id"] not in known:
            results.append(service.StoreResult(store["country"], store["store_name"], store["store_name"],
                job.start_date, job.end_date, store_id=store["store_id"], status="failed", message="批次中断，待补跑"))
    results.sort(key=lambda item: (item.country, item.store_name, item.store_id))
    successful = sum(item.sheet_write_status == "written" for item in results)
    failed = len(results) - successful
    pending = catalog["pending"] if job.store_scope == "all_crossborder" else []
    registration = registrar.summary() if registrar else {}
    errors.extend(str(item) for item in registration.get("errors", []) if str(item) not in errors)
    # One unresolved legacy row and the store whose append it blocks describe
    # the same review problem. Count rows separately from catalog candidates,
    # never add the companion store-ID errors to the legacy-row count.
    legacy_rows = {}
    for item in registration.get("errors", []):
        if item.get("sheet_id") and item.get("row_number") is not None:
            key = (item.get("country"), item["sheet_id"], item["row_number"])
            legacy_rows.setdefault(key, dict(item))
    legacy_unbound_rows = list(legacy_rows.values())
    unavailable_stores = [
        {"store_id": item.store_id, "store_name": item.store_name, "country": item.country,
         "month": job.month, "start_date": job.start_date, "end_date": job.end_date,
         "reason": item.message, "evidence_url": item.evidence_url,
         "diagnostic_screenshot": item.diagnostic_screenshot, "finished_at": item.finished_at}
        for item in results if item.balance_page_unavailable or item.status == "page_unavailable"
    ]
    unavailable_file = run_dir / "unavailable-stores.json"
    _save(unavailable_file, {"month": job.month, "run_id": run_id, "stores": unavailable_stores})
    summary_message = (f"已登记 {successful}，待补跑 {failed}，目录待核对 {len(pending)}，"
                       f"旧表待核对 {len(legacy_unbound_rows)} 行，My Balance 未开放 {len(unavailable_stores)} 家")
    payload = {"success": bool(results) and not failed and not pending and not errors,
        "message": summary_message + ("；" + "；".join(errors) if errors else ""),
        "month": job.month, "countries": list(job.countries), "start_date": job.start_date, "end_date": job.end_date,
        "account_id": job.account_id, "input_store_count": len(selected), "matched_store_count": len(selected),
        "processed_store_count": len(results), "success_store_count": successful, "failed_store_count": failed,
        "partial_store_count": sum(item.status == "partial_success" for item in results),
        "unavailable_store_count": len(unavailable_stores),
        "unavailable_stores": unavailable_stores, "unavailable_stores_file": str(unavailable_file),
        "legacy_unbound_rows": legacy_unbound_rows, "legacy_unbound_row_count": len(legacy_unbound_rows),
        "pending_review_count": len(pending) + len(legacy_unbound_rows),
        "error_store_count": sum(item.status == "failed" for item in results),
        "output_dir": str(run_dir), "output_file": str(run_dir / "result.json"), "log_file": str(log_file),
        "stores": [asdict(item) for item in results], "pending": pending, "errors": errors,
        "registration": registration}
    payload["execution_complete"] = payload["success"]
    payload["completion_message"] = payload["message"]
    _save(run_dir / "result.json", payload)
    logger.info(payload["message"])
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)
    return payload
