from ultron.mcp_server import antigravity, safety

def test_antigravity_stages_without_running(monkeypatch, tmp_path):
    safety._reset()
    called = []
    monkeypatch.setattr(antigravity, "_run", lambda *args: called.append(args) or "done")
    result = antigravity.antigravity_run("fix tests", str(tmp_path))
    assert "CONFIRM_REQUIRED" in result
    assert not called
    safety._reset()

def test_antigravity_rejects_missing_workspace(tmp_path):
    safety._reset()
    assert "does not exist" in antigravity._run("x", str(tmp_path / "missing"))
