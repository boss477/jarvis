from services.task_manager import TaskManager
from ultron.mcp_server import task_tools

def test_check_task_reads_shared_store(monkeypatch, tmp_path):
    manager = TaskManager(tmp_path / "tasks.jsonl")
    task = manager.create("demo", [{"tool": "x"}])
    monkeypatch.setenv("TASKS_PATH", str(tmp_path / "tasks.jsonl"))
    assert task.id in task_tools.check_task(task.id)
