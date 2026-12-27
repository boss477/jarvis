from ultron.mcp_server import browser, safety


def test_python_browser_code_does_not_run_until_confirmed(monkeypatch):
    safety._reset()
    page = type("Page", (), {"title": lambda self: "test title"})()
    calls = []
    monkeypatch.setattr(browser, "_ensure_page", lambda: calls.append("browser opened") or page)
    monkeypatch.setattr(browser, "_run", lambda fn: fn())
    result = browser.browser_batch_exec("return page.title()")
    assert "CONFIRM_REQUIRED" in result and calls == []
    assert "test title" in safety.confirm_action(safety._pending.id)
    assert calls == ["browser opened"]
    safety._reset()
