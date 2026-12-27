"""Construction helpers for the Windows persistent action agent."""
from __future__ import annotations

from loguru import logger

from pathlib import Path
from typing import Any, Callable

from .agent_controller import TaskAgentController
from .agent_tools import register_agent_tools
from .communication_hub import CommunicationHub, build_default_hub
from .orchestrator import TaskOrchestrator
from .persistent_agent import AgentRuntimeConfig, PersistentAgentRuntime
from .remote_gateway import IncomingMessage, RemoteGateway
from .task_commands import TaskCommandService
from .task_manager import TaskManager
from .memory_store import MemoryStore
from .workers import WorkerRegistry
from .agent_schedule import AgentSchedule
from .composio_mcp import ComposioMCP
from .desktop_control import DesktopControl


def build_persistent_agent(
    planner: Callable[[str], list[dict[str, Any]]],
    *,
    state_path: str | Path = "agent-state/tasks.jsonl",
    hub: CommunicationHub | None = None,
    workers: WorkerRegistry | None = None,
    config: AgentRuntimeConfig | None = None,
) -> PersistentAgentRuntime:
    """Build the complete agent runtime with durable local task state.

    Provider credentials are read by the channel adapters from environment
    variables. The planner is injected so the same runtime works with a local
    LLM, a remote LLM, or a deterministic test planner.
    """
    tasks = TaskManager(state_path)
    worker_registry = workers or WorkerRegistry()
    if "communication" not in worker_registry._items:
        worker_registry.register("communication", {"communication"})
    worker_registry.set_online("communication")
    orchestrator = TaskOrchestrator(tasks, worker_registry)
    communication_hub = hub or build_default_hub()
    memory = MemoryStore(Path(state_path).with_name("memory.jsonl"))
    schedule = AgentSchedule(Path(state_path).with_name("schedule.jsonl"), tasks, communication_hub)
    desktop = DesktopControl()
    composio = ComposioMCP()
    register_agent_tools(orchestrator, communication_hub, worker_registry, memory,
                         desktop=desktop, composio=composio, schedule=schedule)
    controller = TaskAgentController(tasks, orchestrator, planner)
    command_gateway = RemoteGateway(TaskCommandService(tasks),
        resume_handler=controller.advance, command_handler=schedule.command)

    def handle_polled_message(message):
        if message.text.lstrip().startswith("/"):
            result = command_gateway.route_command(IncomingMessage(
                message.channel, message.sender_id, message.text, message.message_id,
                message.conversation_id, message.metadata))
            if result.get("reply"):
                return str(result["reply"])
            summary = result.get("task", {})
            return f"Task {summary.get('id', '')}: {summary.get('status', 'unknown')}"
        return controller.handle(message)

    runtime = PersistentAgentRuntime(
        communication_hub, handle_polled_message, config,
        history_path=Path(state_path).with_name("conversations.jsonl"),
    )
    runtime.tasks = tasks
    runtime.memory = memory
    runtime.orchestrator = orchestrator
    runtime.controller = controller
    runtime.schedule = schedule
    runtime.desktop = desktop
    runtime.composio = composio
    runtime.on_tick = schedule.tick
    # Phase 6: read-only connected-app monitoring (MONITOR_ENABLED=1).
    from .app_monitor import build_monitor, notify_target
    target = notify_target()

    def monitor_notify(text):
        if target:
            result = communication_hub.send(target[0], target[1], "Ultron: " + text)
            if not result.ok:
                logger.warning("monitor alert delivery failed")
        else:
            logger.info(f"[monitor] {text}")

    runtime.monitor = build_monitor(monitor_notify, state=Path(state_path).parent)
    if runtime.monitor is not None:
        schedule.extra_brief = runtime.monitor.digest
    controller.history_provider = lambda message: [
        ("Agent: " if item.sender_id == "agent" else f"{item.sender_id}: ") + item.text
        for item in runtime.agent.recent_history(
            message.channel, message.conversation_id, limit=12,
            exclude_message_id=message.message_id,
        )
    ]
    def handle_webhook_message(message):
        from .communication_hub import CommunicationMessage
        result = runtime.agent.process_message(CommunicationMessage(
            channel=message.channel, conversation_id=message.conversation_id or message.sender_id,
            sender_id=message.sender_id, text=message.text, message_id=message.message_id,
            metadata=message.metadata,
        ), deliver=False)
        return result.reply

    runtime.webhook_gateway = RemoteGateway(
        TaskCommandService(tasks), message_handler=handle_webhook_message,
        resume_handler=controller.advance,
        delivery_handler=runtime.agent.record_delivery,
        delivery_claim_handler=runtime.agent.claim_delivery,
        command_handler=schedule.command,
    )
    return runtime
