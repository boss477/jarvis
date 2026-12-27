"""Approval-gated bridge to the optional Antigravity CLI."""
from __future__ import annotations
import shutil
import subprocess
from pathlib import Path
from . import safety

def _run(prompt: str, workspace_path: str) -> str:
    workspace = Path(workspace_path).expanduser().resolve()
    if not workspace.is_dir():
        return f"Workspace does not exist: {workspace}"
    executable = shutil.which("antigravity")
    if not executable:
        return "Antigravity CLI is not installed or is not on PATH."
    proc = subprocess.run([executable, "run", prompt, "--cwd", str(workspace)], cwd=workspace,
                          capture_output=True, text=True, timeout=900)
    output = (proc.stdout or proc.stderr).strip()
    return output[-12000:] if output else f"Antigravity exited with code {proc.returncode}."

def antigravity_run(prompt: str, workspace_path: str = ".") -> str:
    """Run an Antigravity coding task after explicit confirmation."""
    prompt = prompt.strip()
    if not prompt:
        return "A non-empty prompt is required."
    return safety.stage(f"run Antigravity in '{workspace_path}' with prompt: {prompt}",
                        lambda: _run(prompt, workspace_path))
