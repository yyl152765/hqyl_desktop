"""Cooperative stop helpers for long-running Ziniao/Shopee ads recharge tasks."""

from __future__ import annotations

import threading
import time
from typing import Any


class StopRequestedError(RuntimeError):
    """Raised before payment submission when the user requests stopping the task."""


def _valid_event(candidate: Any) -> threading.Event | None:
    if isinstance(candidate, threading.Event):
        return candidate
    if candidate is None or getattr(type(candidate), "__module__", "").startswith("unittest.mock"):
        return None
    is_set = getattr(candidate, "is_set", None)
    if callable(is_set) and isinstance(is_set(), bool):
        return candidate
    return None


def resolve_stop_event(
    stop_event: threading.Event | None = None,
    *,
    driver: Any = None,
    module: Any = None,
) -> threading.Event | None:
    """Resolve the active stop event from explicit argument, driver, or module."""
    resolved = _valid_event(stop_event)
    if resolved is not None:
        return resolved
    if driver is not None:
        resolved = _valid_event(getattr(driver, "_ziniao_stop_event", None))
        if resolved is not None:
            return resolved
    if module is not None:
        resolved = _valid_event(getattr(module, "stop_event", None))
        if resolved is not None:
            return resolved
    return None


def is_stop_requested(
    stop_event: threading.Event | None = None,
    *,
    driver: Any = None,
    module: Any = None,
) -> bool:
    """Return True if a cooperative stop has been requested."""
    event = resolve_stop_event(stop_event, driver=driver, module=module)
    return bool(event is not None and event.is_set() is True)


def raise_if_stopped(
    stop_event: threading.Event | None = None,
    *,
    driver: Any = None,
    module: Any = None,
    message: str = "已收到停止运行请求，已停止后续充值",
) -> None:
    """Raise StopRequestedError if a cooperative stop has been requested."""
    if is_stop_requested(stop_event, driver=driver, module=module):
        raise StopRequestedError(message)


def sleep_or_stop(
    seconds: float,
    stop_event: threading.Event | None = None,
    *,
    driver: Any = None,
    module: Any = None,
    message: str = "已收到停止运行请求，已停止后续充值",
) -> None:
    """Sleep up to ``seconds`` unless a stop event is triggered."""
    event = resolve_stop_event(stop_event, driver=driver, module=module)
    delay = float(seconds or 0)
    if event is None:
        if delay > 0:
            time.sleep(delay)
        return
    if event.is_set():
        raise StopRequestedError(message)
    if delay <= 0:
        return
    if event.wait(delay):
        raise StopRequestedError(message)
