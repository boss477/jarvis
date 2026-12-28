from ultron.services.task_manager import TaskManager
from ultron.services.task_commands import TaskCommandService
from ultron.services.remote_gateway import IncomingMessage, RemoteGateway, UnconfiguredChannel
from ultron.services.agent_registry import AgentRegistry
from ultron.services.proactive import SuggestionStore
from ultron.services.channel_adapters import TelegramAdapter

def test_remote_gateway_routes_task_command(tmp_path):
    manager = TaskManager(tmp_path / "tasks.jsonl")
    task = manager.create("x", [{"tool": "windows"}], origin_channel="telegram",
                          origin_sender_id="u", origin_conversation_id="u")
    result = RemoteGateway(TaskCommandService(manager)).route_command(IncomingMessage("telegram", "u", f"/check {task.id}"))
    assert result["ok"] and result["task"]["id"] == task.id

def test_unconfigured_channel_never_claims_delivery():
    result = UnconfiguredChannel("whatsapp").send("u", "hello")
    assert not result.ok
    assert "not configured" in str(result.detail)

def test_specialist_and_suggestion_approval():
    agents = AgentRegistry(); agents.register("researcher", "research", {"web_research"})
    assert agents.choose("web_research").name == "researcher"
    suggestions = SuggestionStore(); item = suggestions.propose("prepare brief", "calendar")
    assert not item.approved; assert suggestions.approve(0).approved

def test_gateway_handles_provider_payload(tmp_path):
    manager = TaskManager(tmp_path / "tasks.jsonl")
    task = manager.create("x", [{"tool": "x"}], origin_channel="telegram",
                          origin_sender_id="1", origin_conversation_id="1")
    payload = {"message": {"from": {"id": 1}, "text": f"/check {task.id}"}}
    result = RemoteGateway(TaskCommandService(manager)).handle_payload(TelegramAdapter(), payload)
    assert result[0]["ok"]


def test_pending_lists_only_approval_tasks_for_current_conversation(tmp_path):
    manager = TaskManager(tmp_path / "tasks.jsonl")
    own = manager.create("send my report", [{"tool": "send"}],
                         origin_channel="whatsapp", origin_sender_id="15550000001",
                         origin_conversation_id="15550000001")
    manager.require_approval(own.id, "send via communication")
    other = manager.create("send private note", [{"tool": "send"}],
                           origin_channel="whatsapp", origin_sender_id="15550000002",
                           origin_conversation_id="15550000002")
    manager.require_approval(other.id, "send via communication")

    result = RemoteGateway(TaskCommandService(manager)).route_command(IncomingMessage(
        "whatsapp", "15550000001", "/pending", conversation_id="15550000001"))

    assert result["ok"]
    assert own.id in result["reply"]
    assert other.id not in result["reply"]
    assert manager.get(own.id).status.value == "waiting_approval"


def test_task_command_help_and_missing_id_do_not_fall_through_to_agent(tmp_path):
    manager = TaskManager(tmp_path / "tasks.jsonl")
    planned = []
    gateway = RemoteGateway(TaskCommandService(manager),
                            message_handler=lambda message: planned.append(message.text) or "planned")

    help_result = gateway.route_command(IncomingMessage("whatsapp", "15550000001", "/help"))
    usage_result = gateway.route_command(IncomingMessage("whatsapp", "15550000001", "/approve"))
    unknown_result = gateway.route_command(IncomingMessage("whatsapp", "15550000001", "/unknown"))

    assert "/pending" in help_result["reply"]
    assert usage_result["reply"] == "Usage: /approve <task-id>"
    assert "Unknown command" in unknown_result["reply"]
    assert planned == []


def test_pending_warns_about_interrupted_action_outcome(tmp_path):
    manager = TaskManager(tmp_path / "tasks.jsonl")
    task = manager.create("send a WhatsApp update", [{"tool": "send"}],
                          origin_channel="whatsapp", origin_sender_id="15550000001",
                          origin_conversation_id="15550000001")
    manager.start(task.id)
    assert manager.claim_step(task.id, 0)
    manager.recover_interrupted_tasks()

    result = RemoteGateway(TaskCommandService(manager)).route_command(IncomingMessage(
        "whatsapp", "15550000001", "/pending", conversation_id="15550000001"))

    assert result["ok"]
    assert task.id in result["reply"]
    assert "outcome uncertain" in result["reply"]
    assert "not replayed automatically" in result["reply"]
    check = RemoteGateway(TaskCommandService(manager)).route_command(IncomingMessage(
        "whatsapp", "15550000001", f"/check {task.id}",
        conversation_id="15550000001"))
    assert "outcome is uncertain" in check["reply"]


def test_whatsapp_approval_prompt_has_buttons_and_button_tap_resumes_owner_task(tmp_path):
    manager = TaskManager(tmp_path / "tasks.jsonl")
    task = manager.create(
        "send a WhatsApp message", [{"tool": "send"}],
        origin_channel="whatsapp", origin_sender_id="15550000001",
        origin_conversation_id="15550000001",
    )
    manager.require_approval(task.id, "send via communication")
    resumed = []
    gateway = RemoteGateway(
        TaskCommandService(manager),
        message_handler=lambda _message: f"Task {task.id} needs approval.",
        resume_handler=lambda task_id: resumed.append(task_id) or "Resumed",
    )

    prompt = gateway.route_command(IncomingMessage(
        "whatsapp", "15550000001", "send a WhatsApp message",
        conversation_id="15550000001",
    ))
    approved = gateway.route_command(IncomingMessage(
        "whatsapp", "15550000001", "Button reply: Approve",
        conversation_id="15550000001",
        metadata={"interactive_reply_id": f"task:approve:{task.id}"},
    ))

    assert prompt["actions"] == [
        {"id": f"task:approve:{task.id}", "title": "Approve"},
        {"id": f"task:deny:{task.id}", "title": "Deny"},
    ]
    assert approved["reply"] == "Resumed"
    assert resumed == [task.id]
    assert manager.get(task.id).status.value == "running"


def test_whatsapp_approval_button_rejects_other_sender(tmp_path):
    manager = TaskManager(tmp_path / "tasks.jsonl")
    task = manager.create(
        "send a WhatsApp message", [{"tool": "send"}],
        origin_channel="whatsapp", origin_sender_id="15550000001",
        origin_conversation_id="15550000001",
    )
    manager.require_approval(task.id, "send via communication")
    resumed = []
    gateway = RemoteGateway(
        TaskCommandService(manager), resume_handler=lambda task_id: resumed.append(task_id),
    )

    result = gateway.route_command(IncomingMessage(
        "whatsapp", "15550000002", "Button reply: Approve",
        conversation_id="15550000002",
        metadata={"interactive_reply_id": f"task:approve:{task.id}"},
    ))

    assert not result["ok"]
    assert "limited" in result["reply"]
    assert resumed == []
    assert manager.get(task.id).status.value == "waiting_approval"


def test_whatsapp_yes_keeps_single_pending_approval_context_without_approving(tmp_path):
    manager = TaskManager(tmp_path / "tasks.jsonl")
    task = manager.create(
        "send the approved report", [{"tool": "send"}],
        origin_channel="whatsapp", origin_sender_id="15550000001",
        origin_conversation_id="15550000001",
    )
    manager.require_approval(task.id, "send via communication")
    planned = []
    gateway = RemoteGateway(
        TaskCommandService(manager), message_handler=lambda message: planned.append(message.text),
    )

    result = gateway.route_command(IncomingMessage(
        "whatsapp", "15550000001", "yes", conversation_id="15550000001",
    ))

    assert "still waiting for approval" in result["reply"]
    assert result["actions"] == [
        {"id": f"task:approve:{task.id}", "title": "Approve"},
        {"id": f"task:deny:{task.id}", "title": "Deny"},
    ]
    assert planned == []
    assert manager.get(task.id).status.value == "waiting_approval"


def test_whatsapp_yes_with_multiple_pending_tasks_does_not_guess_which_to_approve(tmp_path):
    manager = TaskManager(tmp_path / "tasks.jsonl")
    tasks = []
    for prompt in ("send report A", "send report B"):
        task = manager.create(
            prompt, [{"tool": "send"}], origin_channel="whatsapp",
            origin_sender_id="15550000001", origin_conversation_id="15550000001",
        )
        manager.require_approval(task.id, "send via communication")
        tasks.append(task)
    gateway = RemoteGateway(TaskCommandService(manager), message_handler=lambda _message: "planned")

    result = gateway.route_command(IncomingMessage(
        "whatsapp", "15550000001", "yes, go ahead", conversation_id="15550000001",
    ))

    assert "/approve <task-id>" in result["reply"]
    assert all(task.id in result["reply"] for task in tasks)
    assert "actions" not in result
    assert all(manager.get(task.id).status.value == "waiting_approval" for task in tasks)
