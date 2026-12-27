from ultron.services.agent_registry import AgentRegistry
from ultron.services.connectors import ConnectorRegistry
from ultron.services.orchestrator import StepPolicy, TaskOrchestrator
from ultron.services.remote_gateway import IncomingMessage, RemoteGateway
from ultron.services.task_commands import TaskCommandService
from ultron.services.task_manager import TaskManager, TaskStatus
from ultron.services.workers import WorkerRegistry

def test_remote_to_approved_completion(tmp_path):
    tasks = TaskManager(tmp_path / "tasks.jsonl")
    workers = WorkerRegistry(); workers.register("momo", {"browser"}); workers.set_online("momo")
    connectors = ConnectorRegistry(); connectors.register("gmail", {"draft"}); connectors.connect("gmail", "test")
    agents = AgentRegistry(); agents.register("email", "email assistant", {"email"})
    task = tasks.create("draft email", [{"tool": "draft_email", "args": {"body": "hello"}}],
                        origin_channel="whatsapp", origin_sender_id="user",
                        origin_conversation_id="user"); tasks.start(task.id)
    orchestrator = TaskOrchestrator(tasks, workers, connectors, agents)
    sent = []
    orchestrator.register_tool("draft_email", StepPolicy("browser", "gmail", "draft", True), lambda args: sent.append(args) or "drafted")

    gateway = RemoteGateway(TaskCommandService(tasks))
    assert gateway.route_command(IncomingMessage("whatsapp", "user", f"/check {task.id}"))["ok"]
    assert orchestrator.execute_next(task.id)["status"] == "waiting_approval"
    assert gateway.route_command(IncomingMessage("whatsapp", "user", f"/approve {task.id}"))["ok"]
    assert orchestrator.execute_next(task.id)["status"] == "completed"
    assert tasks.get(task.id).status == TaskStatus.COMPLETED
    assert sent == [{"body": "hello"}]
