"""MCP task-control tools backed by the shared JSONL task store."""
from __future__ import annotations
import os
try:
    from services.task_manager import TaskManager
    from services.task_commands import TaskCommandService
except ModuleNotFoundError:
    from ultron.services.task_manager import TaskManager
    from ultron.services.task_commands import TaskCommandService

def _service() -> TaskCommandService:
    return TaskCommandService(TaskManager(os.getenv("TASKS_PATH", "ultron/tasks.jsonl")))

def check_task(task_id: str) -> str:
    """Return current task status and checkpoint information."""
    return str(_service().check(task_id))

def pause_task(task_id: str) -> str: return str(_service().pause(task_id))
def resume_task(task_id: str) -> str: return str(_service().resume(task_id))
def cancel_task(task_id: str) -> str: return str(_service().cancel(task_id))
def approve_task(task_id: str) -> str: return str(_service().approve(task_id))
def deny_task(task_id: str) -> str: return str(_service().deny(task_id))
