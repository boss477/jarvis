"""Approval-gated bridge to the installed OpenAI Codex CLI."""
from __future__ import annotations
import shutil
import subprocess
from pathlib import Path
from . import safety

def _run(prompt: str, workspace_path: str) -> str:
    workspace = Path(workspace_path).expanduser().resolve()
    if not workspace.is_dir():
        return f"Workspace does not exist: {workspace}"
    executable = shutil.which("codex")
    if not executable:
        return "Codex CLI is not installed or is not on PATH."
    proc = subprocess.run(
        [executable, "exec", "--sandbox", "workspace-write", "--cd", str(workspace), "--json", prompt],
        cwd=workspace, capture_output=True, text=True, timeout=900,
    )
    output = (proc.stdout or proc.stderr).strip()
    return output[-12000:] if output else f"Codex exited with code {proc.returncode}."

def codex_run(prompt: str, workspace_path: str = ".") -> str:
    """Run a Codex coding task after explicit confirmation."""
    prompt = prompt.strip()
    if not prompt:
        return "A non-empty prompt is required."
    return safety.stage(f"run Codex in '{workspace_path}' with prompt: {prompt}",
                        lambda: _run(prompt, workspace_path))
