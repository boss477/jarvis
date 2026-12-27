import json
import sys
import types

import pytest

from ultron import arena_suite as suite


class FakeMouse:
    def __init__(self, log): self.log = log
    def click(self, x, y): self.log.append(("click", x, y))
    def move(self, x, y, steps=1): self.log.append(("move", x, y))
    def down(self): self.log.append(("down",))
    def up(self): self.log.append(("up",))


class FakeKeyboard:
    def __init__(self, log): self.log = log
    def press(self, k): self.log.append(("press", k))
    def down(self, k): self.log.append(("kdown", k))
    def up(self, k): self.log.append(("kup", k))
    def type(self, t, delay=0): self.log.append(("type", t))


class FakePage:
    def __init__(self, report, finish_after=2):
        self.log, self.report, self.ticks, self.finish_after = [], report, 0, finish_after
        self.mouse, self.keyboard = FakeMouse(self.log), FakeKeyboard(self.log)

    def set_default_timeout(self, ms): pass
    def add_init_script(self, script): self.log.append(("init", "AudioBufferSourceNode" in script))
    def goto(self, url): self.log.append(("goto", url.rsplit("/", 1)[-1]))
    def click(self, selector): self.log.append(("ui", selector))
    def fill(self, selector, value): self.log.append(("fill", selector, value))
    def is_visible(self, selector):
        if selector in {"#download", "#rDownload"}:
            return self.ticks >= self.finish_after
        return selector in {"#btnSound", "#agentGuide", "#guideClose"}
    def text_content(self, selector): return "Muted" if selector == "#btnSound" else "Find the pearl."
    def input_value(self, selector): return "Agent prompt: draw bridges."
    def wait_for_timeout(self, ms): self.ticks += 1
    def screenshot(self, **kw): self.ticks += 1; return b"jpeg"
    def evaluate(self, js): return []

    def expect_download(self):
        page = self

        class Ctx:
            def __enter__(self):
                path = page.tmp / "report.json"
                path.write_text(json.dumps(page.report))
                self.value = types.SimpleNamespace(path=lambda: str(path))
                return self
            def __exit__(self, *a): return False
        return Ctx()


def install_fake_playwright(monkeypatch, page):
    class Browser:
        def new_page(self, **kw): return page
        def close(self): page.log.append(("closed",))

    class PW:
        chromium = types.SimpleNamespace(launch=lambda **kw: Browser())
        def __enter__(self): return self
        def __exit__(self, *a): return False

    module = types.ModuleType("playwright.sync_api")
    module.sync_playwright = lambda: PW()
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)


def test_thirteen_tasks():
    assert len(suite.TASKS) == 13 and len(set(suite.TASK_IDS)) == 13


def test_action_validation_bounds_everything():
    ok = suite.validate_actions([{"type": "click", "x": 10, "y": 20},
                                 {"type": "drag", "points": [[0, 0], [100, 50]]},
                                 {"type": "hold", "key": "s", "ms": 99999}, {"type": "key", "key": "Space"},
                                 {"type": "type", "text": "=SUM(B2:B9)"}, {"type": "wait", "ms": 1}])
    assert ok[2]["ms"] == 5000 and ok[5]["ms"] == 50
    for bad in [[{"type": "click", "x": 5000, "y": 1}], [{"type": "key", "key": "Meta"}],
                [{"type": "type", "text": "a\nb"}], [{"type": "eval", "code": "x"}],
                [{"type": "drag", "points": [[1, 1]]}], [{"type": "wait"}] * 9]:
        with pytest.raises(ValueError):
            suite.validate_actions(bad)


def test_perform_drives_mouse_and_keyboard():
    page = FakePage({})
    suite.perform(page, suite.validate_actions([{"type": "drag", "points": [[1, 1], [5, 5]]},
                                                {"type": "hold", "key": "s", "ms": 10}]))
    assert page.log == [("move", 1, 1), ("down",), ("move", 5, 5), ("up",), ("kdown", "s"), ("kup", "s")]


def test_report_validation():
    good = {"role": "agent", "mode": "single", "id": "stop", "level": 1, "voided": False, "score": 640}
    assert suite.validate_report(good, "stop", 1) == 640
    for bad in [{**good, "voided": True}, {**good, "role": "human"}, {**good, "id": "that"}, {**good, "score": 2000}]:
        with pytest.raises(ValueError):
            suite.validate_report(bad, "stop", 1)
    cups = {"player": {"type": "agent"}, "summary": {"score": 300, "max": 1200}, "rounds": [{"outcome": "correct"}]}
    assert suite.validate_report(cups, "cups", 1) == 250
    with pytest.raises(ValueError):
        suite.validate_report({**cups, "rounds": [{"outcome": "void"}]}, "cups", 1)


def test_run_task_sets_agent_mode_turns_sound_on_and_saves(tmp_path, monkeypatch):
    page = FakePage({"role": "agent", "mode": "single", "id": "stop", "level": 2, "voided": False, "score": 512})
    page.tmp = tmp_path
    install_fake_playwright(monkeypatch, page)
    result = suite.run_task(tmp_path, "stop", 2, suite.SmokePolicy(), tmp_path / "out", listen=True)
    assert result["score"] == 512 and not result["error"]
    ui = [e[1] for e in page.log if e[0] == "ui"]
    assert ui[:2] == ["#choose", '#role [data-value="agent"]'] and '#level [data-value="2"]' in ui
    assert "#btnSound" in ui and ui[-1] == "#download" and ("init", True) in page.log
    assert json.loads((tmp_path / "out" / "stop.json").read_text())["score"] == 512


def test_run_task_cups_and_errors(tmp_path, monkeypatch):
    page = FakePage({"player": {"type": "agent"}, "summary": {"score": 600, "max": 1200}, "rounds": []})
    page.tmp = tmp_path
    install_fake_playwright(monkeypatch, page)
    assert suite.run_task(tmp_path, "cups", 1, suite.SmokePolicy(), tmp_path / "o")["score"] == 500
    page = FakePage({"role": "agent", "mode": "single", "id": "duet", "level": 1, "voided": True, "score": 0})
    page.tmp = tmp_path
    install_fake_playwright(monkeypatch, page)
    result = suite.run_task(tmp_path, "duet", 1, suite.SmokePolicy(), tmp_path / "o")
    assert result["score"] is None and "voided" in result["error"]
    slow = FakePage({}, finish_after=10**9)
    slow.tmp = tmp_path
    install_fake_playwright(monkeypatch, slow)
    assert "TimeoutError" in suite.run_task(tmp_path, "mask", 1, suite.SmokePolicy(), tmp_path / "o",
                                            time_limit=0)["error"]


def test_model_policy_executes_only_validated_actions():
    page = FakePage({})
    ctx = suite.Context("that", "Click the photo the voice picks.")
    replies = iter(['{"actions":[{"type":"click","x":640,"y":400}]}', '{"actions":[{"type":"exec","code":"x"}]}'])
    policy = suite.ModelPolicy(budget=5, chat=lambda content: next(replies))
    policy.step(page, ctx)
    policy.step(page, ctx)
    assert ("click", 640, 400) in page.log and "unknown action" in ctx.notes[-1]


def test_ears_transcribes_captured_audio():
    page = FakePage({})
    page.evaluate = lambda js: [{"at": 1500.0, "pcm": "AAAA"}]
    ears = suite.Ears()
    assert ears.drain(page, transcribe=lambda pcm: "Stop, Ultron!") == ["Stop, Ultron!"]
    assert ears.heard == [(1.5, "Stop, Ultron!")]


def test_summary_table():
    table = suite.summary_table([{"task": "stop", "level": 1, "policy": "model", "score": 600, "error": ""},
                                 {"task": "duet", "level": 1, "policy": "model", "score": None, "error": "boom"}])
    assert "C1 Not You!" in table and "error: boom" in table and "**600.0**" in table
