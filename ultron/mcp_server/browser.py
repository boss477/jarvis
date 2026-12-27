"""Controllable browser via Playwright - read/click/fill/code the web by API, not GUI.

Two design choices, both for speed and correctness:

1. ONE persistent browser, launched lazily and kept alive across tool calls, so
   navigation state survives and we never pay browser-startup cost per command.
2. Playwright's sync objects are bound to the thread that created them, but
   FastMCP runs tools on a thread POOL. So all Playwright work happens on a
   single dedicated worker thread (`_EXEC`); every tool marshals its closure
   there with `_run(...)`. This is the only thread that ever touches `_page`.

Uses the installed Chrome (channel="chrome") - no extra browser download.
Includes Generation 3 Code-Mode capabilities:
- browser_inspect_a11y: semantic YAML accessibility snapshot (~400 tokens)
- browser_batch_exec: multi-step python script execution in 1 local turn (~1.5s)
"""

import os
import shutil
from concurrent.futures import ThreadPoolExecutor

_USER_DATA = os.getenv(
    "ULTRON_CHROME_USER_DATA",
    os.path.expandvars(r"%LOCALAPPDATA%\Ultron\ChromeProfile"),
)
_PROFILE = os.getenv("ULTRON_CHROME_PROFILE", "Default")

_SEED_USER_DATA = os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data")
_SEED_PROFILE = os.getenv("ULTRON_CHROME_SEED_PROFILE", "Default")

_SEED_SKIP = (
    "Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache",
    "GrShaderCache", "ShaderCache", "Service Worker", "Application Cache",
)


def _seed_profile():
    if os.path.exists(_USER_DATA):
        return
    src_profile = os.path.join(_SEED_USER_DATA, _SEED_PROFILE)
    if not os.path.isdir(src_profile):
        return
    os.makedirs(_USER_DATA, exist_ok=True)

    def _safe_copy(src, dst):
        try:
            shutil.copy2(src, dst)
        except OSError:
            pass

    src_ls = os.path.join(_SEED_USER_DATA, "Local State")
    if os.path.isfile(src_ls):
        _safe_copy(src_ls, os.path.join(_USER_DATA, "Local State"))

    shutil.copytree(
        src_profile,
        os.path.join(_USER_DATA, _PROFILE),
        ignore=shutil.ignore_patterns(*_SEED_SKIP),
        copy_function=_safe_copy,
        dirs_exist_ok=True,
    )


_EXEC = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ultron-browser")
_pw = None
_browser = None
_page = None


def _run(fn):
    return _EXEC.submit(fn).result()


def _alive() -> bool:
    is_connected = getattr(_browser, "is_connected", lambda: True)
    return (
        _page is not None
        and not _page.is_closed()
        and _browser is not None
        and is_connected()
    )


def _hard_reset():
    global _pw, _browser, _page
    for closer in (lambda: _browser and _browser.close(), lambda: _pw and _pw.stop()):
        try:
            closer()
        except Exception:
            pass
    _pw = _browser = _page = None


def _ensure_page():
    global _pw, _browser, _page
    if _alive():
        return _page
    _hard_reset()
    from playwright.sync_api import sync_playwright

    _seed_profile()
    _pw = sync_playwright().start()
    _browser = _pw.chromium.launch_persistent_context(
        _USER_DATA,
        channel="chrome",
        headless=False,
        args=[f"--profile-directory={_PROFILE}"],
    )
    _page = _browser.pages[0] if _browser.pages else _browser.new_page()
    return _page


def browser_open(url: str) -> str:
    """Open `url` in Ultron's controllable browser (waits for load)."""
    if "://" not in url:
        url = "https://" + url

    def _do():
        page = _ensure_page()
        page.goto(url, wait_until="domcontentloaded")
        return f"Opened {page.url} - '{page.title()}'."

    return _run(_do)


def browser_read() -> str:
    """Return the visible text of the current page (capped)."""
    def _do():
        if not _alive():
            _hard_reset()
            return "The browser is closed. Use browser_open first."
        text = _page.inner_text("body")
        return text[:3000] + " ...(truncated)" if len(text) > 3000 else text

    return _run(_do)


def browser_click(text: str) -> str:
    """Click the first link/button whose visible text contains `text`."""
    def _do():
        if not _alive():
            _hard_reset()
            return "The browser is closed. Use browser_open first."
        loc = _page.get_by_text(text, exact=False).first
        if loc.count() == 0:
            return f"No element with text '{text}'."
        loc.click()
        _page.wait_for_load_state("domcontentloaded")
        return f"Clicked '{text}' - now at '{_page.title()}'."

    return _run(_do)


def browser_fill(label: str, value: str, submit: bool = False) -> str:
    """Type `value` into the field identified by `label` (placeholder/label/name)."""
    def _do():
        if not _alive():
            _hard_reset()
            return "The browser is closed. Use browser_open first."
        loc = _page.get_by_label(label).or_(_page.get_by_placeholder(label)).first
        if loc.count() == 0:
            return f"No field labelled '{label}'."
        loc.fill(value)
        if submit:
            loc.press("Enter")
            _page.wait_for_load_state("domcontentloaded")
            return f"Filled '{label}' and submitted."
        return f"Filled '{label}'."

    return _run(_do)


def browser_inspect_a11y() -> str:
    """Extract clean semantic Accessibility Tree (ariaSnapshot) of the active page.
    Returns clean YAML hierarchy with roles and names (~400 tokens, zero screenshot bloat)."""
    def _do():
        if not _alive():
            _hard_reset()
            return "The browser is closed. Use browser_open first."
        try:
            body = _page.locator("body")
            if hasattr(body, "aria_snapshot"):
                snapshot = body.aria_snapshot()
            else:
                snapshot = str(_page.accessibility.snapshot())
            return snapshot[:4000] + "\n...(truncated)" if len(snapshot) > 4000 else snapshot
        except Exception as e:
            return f"A11y inspection failed: {e}"

    return _run(_do)


def browser_batch_exec(code: str) -> str:
    """Execute a multi-step Python code snippet directly inside the live Playwright session.
    Provides `page`, `browser`, and `context` objects in global/local scope.
    This is arbitrary local Python execution and requires explicit confirmation."""
    from . import safety
    def _do():
        page = _ensure_page()
        ctx = {
            "page": page,
            "browser": _browser,
            "context": _browser,
            "__builtins__": __builtins__,
        }
        try:
            wrapped = (
                "def __run_code(page, browser, context):\n"
                + "\n".join(f"    {line}" for line in code.strip().splitlines())
                + "\n__result = __run_code(page, browser, context)"
            )
            exec(wrapped, ctx)
            res = ctx.get("__result")
            return f"Executed successfully. Result: {res}" if res is not None else "Executed successfully."
        except Exception as err:
            return f"Batch execution error: {err}"

    return safety.stage(f"run local Python browser code:\n{code}", lambda: _run(_do))


def browser_close() -> str:
    """Close Ultron's controllable browser and free resources."""
    def _do():
        if _browser is None:
            return "Browser not open."
        _hard_reset()
        return "Browser closed."

    return _run(_do)
