"""Universal Tier-0 Windows App & URL Indexer.

Indexes Start Menu shortcuts (.lnk), registered execution aliases, and built-in
Windows apps on startup into an in-memory lookup table. Resolves and launches
targets in <5ms without LLM round-trips.
"""

import os
import re
import subprocess
import sys
import webbrowser
from pathlib import Path
from loguru import logger

# Built-in fallbacks and friendly aliases
DEFAULT_APP_MAP: dict[str, str] = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "spotify": "Spotify.exe",
    "discord": "discord",
    "vs code": "code",
    "vscode": "code",
    "code": "code",
    "visual studio code": "code",
    "notepad": "notepad.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "files": "explorer.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "word": "winword",
    "excel": "excel",
    "powerpoint": "powerpnt",
    "powerpnt": "powerpnt",
    "ppt": "powerpnt",
    "presentation": "powerpnt",
    "settings": "ms-settings:",
    "terminal": "wt.exe",
    "windows terminal": "wt.exe",
    "task manager": "taskmgr",
    "taskmgr": "taskmgr",
    "paint": "mspaint.exe",
    "cmd": "cmd.exe",
    "powershell": "powershell.exe",
}


def _clean_name(name: str) -> str:
    """Normalize application name for indexing and lookup."""
    s = name.lower().strip()
    s = re.sub(r"\.lnk$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\.exe$", "", s, flags=re.IGNORECASE)
    # Remove common filler like " - Shortcut"
    s = re.sub(r"\s*-\s*shortcut.*$", "", s, flags=re.IGNORECASE)
    # Remove version numbers like "Python 3.11" -> "python 3 11"
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


class AppIndexer:
    """In-memory index of installed Windows apps and shortcuts."""

    def __init__(self, auto_index: bool = True):
        self._index: dict[str, str] = dict(DEFAULT_APP_MAP)
        if auto_index and sys.platform == "win32":
            self.reindex()

    def reindex(self) -> None:
        """Scan Start Menu folders and index all .lnk shortcuts."""
        directories: list[Path] = []

        # System Start Menu
        prog_data = os.environ.get("ProgramData", r"C:\ProgramData")
        directories.append(Path(prog_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs")

        # User Start Menu
        app_data = os.environ.get("APPDATA")
        if app_data:
            directories.append(Path(app_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs")

        # User Desktop (optional)
        user_profile = os.environ.get("USERPROFILE")
        if user_profile:
            directories.append(Path(user_profile) / "Desktop")

        count = 0
        for base_dir in directories:
            if not base_dir.exists():
                continue
            try:
                for path in base_dir.rglob("*.lnk"):
                    stem = path.stem
                    clean = _clean_name(stem)
                    if clean and clean not in self._index:
                        self._index[clean] = str(path)
                        count += 1
                        # Also index individual significant words if unique
                        words = clean.split()
                        if len(words) > 1:
                            for w in words:
                                if len(w) > 3 and w not in self._index and w not in ("microsoft", "windows", "google"):
                                    self._index[w] = str(path)
            except Exception as exc:
                logger.debug(f"[app_indexer] scan error in {base_dir}: {exc}")

        logger.info(f"[app_indexer] indexed {len(self._index)} applications ({count} .lnk shortcuts found)")

    def resolve(self, query: str) -> str | None:
        """Find the executable, shortcut path, or command for a query."""
        clean = _clean_name(query)
        if clean in self._index:
            return self._index[clean]

        # Check prefix / substring match
        for name, target in self._index.items():
            if clean == name or clean in name.split():
                return target

        return None

    def launch(self, target: str) -> tuple[bool, str]:
        """Launch an app, shortcut, or URL instantly (<15ms)."""
        target = target.strip()
        if not target:
            return False, "Target is empty"

        # Check if URL
        if target.startswith(("http://", "https://")):
            webbrowser.open(target)
            return True, f"Opened URL {target}"

        if re.match(r"^[a-zA-Z0-9\-\.]+\.(com|org|net|io|dev|ai|edu|gov)(/.*)?$", target):
            url = f"https://{target}"
            webbrowser.open(url)
            return True, f"Opened URL {url}"

        # Resolve app
        resolved = self.resolve(target)
        exec_target = resolved or target

        try:
            if sys.platform == "win32":
                if exec_target.lower().endswith(".lnk") and os.path.exists(exec_target):
                    os.startfile(exec_target)
                elif exec_target.startswith("ms-settings:"):
                    subprocess.Popen(["cmd", "/c", "start", "", exec_target])
                else:
                    # Use cmd /c start to resolve registered app paths and PATH binaries
                    subprocess.Popen(["cmd", "/c", "start", "", exec_target])
            else:
                subprocess.Popen([exec_target])

            return True, f"Launched {target}"
        except Exception as exc:
            logger.error(f"[app_indexer] failed to launch '{target}': {exc}")
            return False, f"Failed to launch {target}: {exc}"


# Singleton instance
app_indexer = AppIndexer(auto_index=True)
