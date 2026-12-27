import ast
from pathlib import Path


from ultron.services import autonomy
from ultron.services.duplex import VoiceCoordinator


def test_autonomy_is_opt_in_and_respects_desktop_switch(monkeypatch):
    monkeypatch.delenv("AUTONOMY", raising=False)
    assert autonomy.build_autonomy() == (None, None)
    monkeypatch.setenv("AUTONOMY", "1")
    monkeypatch.setenv("AGENT_DESKTOP_ENABLED", "0")
    assert autonomy.build_autonomy() == (None, None)
    monkeypatch.setenv("AGENT_DESKTOP_ENABLED", "1")
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:1234/v1")
    monkeypatch.setenv("LLM_MODEL", "local")
    coordinator, control = autonomy.build_autonomy()
    assert isinstance(coordinator, VoiceCoordinator) and control.watches is None
    loop = control.loop_factory()
    assert loop.router.fast.config.model == "local"


def test_memory_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "m.db"))
    from ultron.services import long_memory
    monkeypatch.setattr(long_memory, "STATE", tmp_path)
    monkeypatch.delenv("SCREEN_MEMORY", raising=False)
    commands, injector, recorder = autonomy.build_memory()
    assert commands and injector and recorder is None
    monkeypatch.setenv("SCREEN_MEMORY", "1")
    assert autonomy.build_memory(history=None)[2] is None  # needs LIVE_SCREEN
    monkeypatch.setenv("PERSONAL_MEMORY", "0")
    monkeypatch.setenv("SCREEN_MEMORY", "0")
    assert autonomy.build_memory() == (None, None, None)


def test_main_pipeline_places_task_and_memory_processors():
    source = Path(autonomy.__file__).parents[1].joinpath("main.py").read_text(encoding="utf-8")
    ast.parse(source)
    order = ["TranscriptFilter()", "background_voice,", "coordinator,", "memory_commands,", "agg.user()",
             "vision_injector,", "memory_injector,", "plan_proc,"]
    positions = [source.index(token, source.index("pipeline = Pipeline(")) for token in order]
    assert positions == sorted(positions)


def test_background_agents_wiring(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("BACKGROUND_AGENTS_ENABLED", "0")
    assert autonomy.build_background() == (None, None)
    monkeypatch.setenv("BACKGROUND_AGENTS_ENABLED", "1")
    for name in ("LLM_BASE_URL", "LLM_MODEL", "AGENT_FAST_MODEL", "AGENT_DEEP_MODEL", "AUTONOMY"):
        monkeypatch.delenv(name, raising=False)
    assert autonomy.build_background() == (None, None)  # no model configured
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:1234/v1")
    monkeypatch.setenv("LLM_MODEL", "local")
    monkeypatch.setenv("AUTONOMY", "1")
    _, control = autonomy.build_autonomy()
    processor, pool = autonomy.build_background(control=control, mcp_url="http://127.0.0.1:8765/mcp/")
    assert processor and pool.loop_factory and control.pool is pool
    assert pool.resources.foreground_active() is False
