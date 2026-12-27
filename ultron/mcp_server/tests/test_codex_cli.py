from ultron.mcp_server import codex_cli, safety

def test_codex_stages_without_running(monkeypatch, tmp_path):
    safety._reset()
    called = []
    monkeypatch.setattr(codex_cli, "_run", lambda *args: called.append(args) or "done")
    result = codex_cli.codex_run("fix tests", str(tmp_path))
    assert "CONFIRM_REQUIRED" in result
    assert not called
    safety._reset()

def test_codex_uses_workspace_write(monkeypatch, tmp_path):
    captured = {}
    monkeypatch.setattr(codex_cli.shutil, "which", lambda name: "codex.exe")
    class Result:
        stdout, stderr = "ok", ""
        returncode = 0
    monkeypatch.setattr(codex_cli.subprocess, "run", lambda args, **kw: captured.update(args=args, kw=kw) or Result())
    codex_cli._run("fix tests", str(tmp_path))
    assert "workspace-write" in captured["args"]
    assert "--dangerously-bypass-approvals-and-sandbox" not in captured["args"]
