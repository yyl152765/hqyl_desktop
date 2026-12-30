from __future__ import annotations

import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Callable


class TaskCodePrompt:
    """Pass a one-time code to a waiting worker without exposing it in task snapshots."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._deadline = 0.0
        self._code = ""
        self._cancelled = False

    @property
    def waiting(self) -> bool:
        with self._condition:
            return not self._cancelled and not self._code and time.monotonic() < self._deadline

    def wait(self, timeout_seconds: float) -> str:
        with self._condition:
            self._deadline = time.monotonic() + timeout_seconds
            try:
                self._condition.wait_for(lambda: self._code or self._cancelled, timeout_seconds)
                if self._cancelled or not self._code:
                    raise TimeoutError("验证码等待已结束")
                return self._code
            finally:
                self._deadline = 0.0
                self._code = ""

    def submit(self, code: str) -> bool:
        with self._condition:
            if not self.waiting:
                return False
            self._code = code
            self._condition.notify()
            return True

    def cancel(self) -> None:
        with self._condition:
            self._cancelled = True
            self._code = ""
            self._condition.notify_all()


@dataclass
class TaskRecord:
    id: str
    name: str
    tool: str = ""
    status: str = "pending"
    logs: list[str] = field(default_factory=list)
    result: dict[str, Any] | None = None
    error: str = ""
    created_at: str = field(default_factory=lambda: _now_text())
    started_at: str = ""
    finished_at: str = ""
    context: dict[str, Any] = field(default_factory=dict)
    exclusive: bool = False
    cancellable: bool = False
    cancel_requested: bool = False
    cancel_event: threading.Event | None = None
    code_prompt: TaskCodePrompt | None = field(default=None, repr=False)


class TaskManager:
    def __init__(self) -> None:
        self._tasks: dict[str, TaskRecord] = {}
        self._lock = threading.RLock()
        self._exclusive_operation = False

    @contextmanager
    def exclusive_operation(self):
        """Reserve synchronous client access without blocking status snapshots."""
        with self._lock:
            if self._exclusive_operation or any(
                task.status in {"pending", "running"} for task in self._tasks.values()
            ):
                raise ValueError("已有任务或店铺预览正在运行，请等待完成后重试")
            self._exclusive_operation = True
        try:
            yield
        finally:
            with self._lock:
                self._exclusive_operation = False

    def start(
        self,
        name: str,
        runner: Callable[[Callable[[str], None]], dict[str, Any]],
        tool: str = "",
        context: dict[str, Any] | None = None,
        exclusive: bool = False,
        cancel_event: threading.Event | None = None,
        code_prompt: TaskCodePrompt | None = None,
    ) -> dict[str, Any]:
        task = TaskRecord(
            id=uuid.uuid4().hex,
            name=name,
            tool=str(tool or ""),
            context=context or {},
            exclusive=exclusive,
            cancellable=cancel_event is not None,
            cancel_event=cancel_event,
            code_prompt=code_prompt,
        )
        with self._lock:
            active = [item for item in self._tasks.values() if item.status in {"pending", "running"}]
            if self._exclusive_operation or (active and (exclusive or any(item.exclusive for item in active))):
                return {"ok": False, "error": "已有任务正在运行，请等待完成后再启动余额统计或其他流程"}
            self._tasks[task.id] = task

        try:
            thread = threading.Thread(target=self._run, args=(task.id, runner), daemon=True)
            thread.start()
        except Exception:
            self._set_status(task.id, 'failed', finished_at=_now_text())
            raise
        return self.snapshot(task.id)

    def request_stop(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return {"ok": False, "error": f"任务不存在: {task_id}"}
            if not task.cancellable or task.cancel_event is None:
                return {"ok": False, "error": "当前任务不支持停止运行"}
            if task.status not in {"pending", "running"}:
                return {**self.snapshot(task_id), "already_finished": True}
            if not task.cancel_requested:
                task.cancel_requested = True
                task.cancel_event.set()
                if task.code_prompt is not None:
                    task.code_prompt.cancel()
                message = "已收到停止运行请求，正在结束任务。"
                if task.tool == "shopee_ads":
                    message = "已收到停止运行请求，将停止未提交支付的店铺；已提交支付的店铺会完成状态核验后结束。"
                self._append_log(task_id, message)
            return self.snapshot(task_id)

    def submit_code(self, task_id: str, tool: str, code: str) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task or task.tool != tool or task.status != "running" or task.cancel_requested:
                return False
            return task.code_prompt is not None and task.code_prompt.submit(code)

    def snapshot(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return {"ok": False, "error": f"任务不存在: {task_id}"}
            return {
                "ok": True,
                "id": task.id,
                "name": task.name,
                "tool": task.tool,
                "status": task.status,
                "cancellable": task.cancellable,
                "stop_requested": task.cancel_requested,
                **({"waiting_for_code": task.code_prompt.waiting} if task.code_prompt is not None else {}),
                "logs": list(task.logs),
                "result": task.result,
                "error": task.error,
                "created_at": task.created_at,
                "started_at": task.started_at,
                "finished_at": task.finished_at,
                "context": dict(task.context or {}),
            }

    def latest_snapshot(self, tool: str = "") -> dict[str, Any]:
        target_tool = str(tool or "").strip()
        with self._lock:
            tasks = list(self._tasks.values())
            if target_tool:
                tasks = [task for task in tasks if task.tool == target_tool]
            if not tasks:
                return {"ok": False, "empty": True, "error": "暂无任务"}
            latest = tasks[-1]
        return self.snapshot(latest.id)

    def _run(self, task_id: str, runner: Callable[[Callable[[str], None]], dict[str, Any]]) -> None:
        self._set_status(task_id, "running", started_at=_now_text())
        self._append_log(task_id, "任务已启动")
        try:
            result = runner(lambda message: self._append_log(task_id, message))
            with self._lock:
                task = self._tasks[task_id]
                task.result = result
                task.finished_at = _now_text()
                # A run can finish successfully while some requested files are unavailable.
                if isinstance(result, dict) and result.get("stopped") is True:
                    task.status = "stopped"
                    task.logs.append(str(result.get("message") or "任务已停止"))
                elif isinstance(result, dict) and result.get("execution_complete", result.get("is_complete")) is False:
                    task.status = "failed"
                    task.error = str(result.get("completion_message") or "结果不完整，仍有查询失败项")
                    task.logs.append(task.error)
                else:
                    task.status = "success"
                    task.logs.append("任务完成")
        except Exception:
            with self._lock:
                task = self._tasks[task_id]
                task.status = "failed"
                task.error = traceback.format_exc()
                task.finished_at = _now_text()
                task.logs.append("任务失败")

    def _set_status(self, task_id: str, status: str, **times: str) -> None:
        with self._lock:
            task = self._tasks[task_id]
            task.status = status
            for key, value in times.items():
                setattr(task, key, value)

    def _append_log(self, task_id: str, message: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
        with self._lock:
            task = self._tasks[task_id]
            task.logs.append(line)


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
