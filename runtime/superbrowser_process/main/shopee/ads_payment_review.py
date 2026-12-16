"""One-shot payment execution and balance review for Shopee Indonesia and Vietnam."""

from __future__ import annotations

from functools import partial

from main.shopee.ads_recharge_success_log import is_success_status
from util.shopee_ads_store_selection import run_with_sheet_alias


class StoreTaskTimeout(TimeoutError):
    pass


def summarize_run_outcome(records: list[dict], target_count: int) -> tuple[bool, str, str]:
    counts = {"success": 0, "processing": 0, "skipped": 0, "failed": 0}
    for record in records:
        status = str(record.get("status") or "").strip().lower()
        if is_success_status(status):
            counts["success"] += 1
        elif status == "processing":
            counts["processing"] += 1
        elif status.startswith("skipped"):
            counts["skipped"] += 1
        else:
            counts["failed"] += 1

    missing_count = max(int(target_count or 0) - len(records), 0)
    counts["failed"] += missing_count
    success = counts["failed"] == 0
    run_status = "success" if success else "failed"
    message = (
        f"执行完成：共 {int(target_count or len(records))} 家，"
        f"成功 {counts['success']}，处理中 {counts['processing']}，"
        f"跳过 {counts['skipped']}，失败 {counts['failed']}"
    )
    return success, run_status, message


def _reconcile_payment(
    *, attempt, result, guard_info, driver, store_name, log, sheet_alias,
    guard, recharge_module, default_ads_wallet_url, run_with_timeout,
):
    """Only a matching wallet credit can confirm a payment after submission."""
    amount = guard_info.get("recharge_amount")
    before = guard_info.get("balance_before")
    after = None
    checked = False
    confirmed = False
    page_success = result.get("status") == "success"
    if before is not None and amount:
        try:
            # All post-click errors (including an explicit failure) are uncertain:
            # the wallet can be credited well after the original page closes.
            verification = guard.verify_recharge_status_with_balance_check(
                status="success" if page_success else "processing",
                message=result.get("message"), recharge_amount=amount,
                balance_before=before, balance_after=None, site_code=recharge_module.SITE_CODE,
                store_name=store_name, recharge_module=recharge_module, driver=driver,
                default_ads_wallet_url=default_ads_wallet_url, log=log,
                run_with_timeout=run_with_timeout, balance_check_attempts=3,
                balance_check_retry_delay_seconds=90,
            )
            checked = bool(verification["retry_balance_check"])
            after = verification["balance_after"]
            confirmed = checked and after is not None and is_success_status(verification["status"])
        except Exception as exc:
            log.warning(f"{store_name}: 余额复查异常（{type(exc).__name__}），请核对充值流水")
    details = f"充值金额：{amount}，充值前余额：{before}，复查余额：{after if after is not None else '未读到'}。"
    if confirmed:
        status = "success" if page_success else "corrected_success"
        message = f"余额复查确认支付成功！{details}"
        if page_success:
            # Preserve the VAT/PPN and checkout total for accounting.
            message += str(result.get("message") or "")
    else:
        status = "processing"
        message = f"支付待核验：尚未确认到账，请核对充值流水，勿重复支付。{details}"
    if attempt.write_result:
        try:
            message = run_with_sheet_alias(sheet_alias, partial(attempt.write_result, message=message))
        except Exception as exc:
            log.warning(f"{store_name}: 结果写回异常（{type(exc).__name__}）")
            message += "表格写回未确认，请人工核对，勿重复支付。"
    if confirmed:
        log.info(f"{store_name}: {message}")
    else:
        log.warning(f"{store_name}: {message}")
    return status, message, after, checked, confirmed and not page_success


def run_payment_attempt(
    execute_store, *, attempt, timeout_seconds, driver, store_name, log, sheet_alias,
    guard, guard_context, recharge_module, default_ads_wallet_url, run_with_timeout,
) -> tuple[dict, dict]:
    """Run once under the caller's store lock, then perform read-only wallet checks.

    The submit flag is set immediately before clicking Pay. Sheet amounts and quota
    reservations alone are never evidence that a payment was attempted.
    """
    def expire_store():
        attempt.expire()
        guard.force_close_current_store(driver, store_name, log)

    try:
        result = run_with_timeout(
            execute_store, timeout_seconds,
            f"{store_name}: 单店铺任务超过 {timeout_seconds} 秒，停止操作并检查提交状态",
            log, expire_store,
        ) or {"status": "failed", "message": "单店任务未返回执行结果"}
    except StoreTaskTimeout as exc:
        result = {"status": "failed", "message": str(exc), "task_timeout": True}
    except Exception as exc:
        if not attempt.submitted:
            raise
        result = {"status": "processing", "message": f"提交后异常（{type(exc).__name__}），仅复查余额"}

    guard_info = guard_context.pop(store_name) if guard_context else {}
    status = str(result.get("status") or "failed")
    message = str(result.get("message") or "未获得有效执行结果")
    balance_after = None
    checked = corrected = False
    if attempt.submitted:
        status, message, balance_after, checked, corrected = _reconcile_payment(
            attempt=attempt, result=result, guard_info=guard_info, driver=driver,
            store_name=store_name, log=log, sheet_alias=sheet_alias, guard=guard,
            recharge_module=recharge_module, default_ads_wallet_url=default_ads_wallet_url,
            run_with_timeout=run_with_timeout,
        )
    elif is_success_status(status) or status == "processing":
        status, message = "failed", "缺少本次支付提交记录，无法确认充值结果，请核对流水"

    reservation = guard_info.get("reservation")
    if reservation:
        try:
            # A pending submission can still settle. Never free that quota for a second charge.
            if attempt.submitted:
                guard.confirm_quota(reservation)
            else:
                guard.release_quota(reservation)
        except Exception as exc:
            log.error(f"{store_name}: 充值额度登记异常（{type(exc).__name__}），请人工核验额度")
            message += "额度登记异常，请核验额度。"

    result.update(
        status=status, message=message, balance_after=balance_after,
        retry_balance_check=checked, corrected_to_success=corrected,
    )
    return result, guard_info
