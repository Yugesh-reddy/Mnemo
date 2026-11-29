"""Which project a memory server works in: the repository's remote, else its path.

Coding agents start their MCP servers inside the project they are working on, so the
server's working directory identifies the project. Remote URLs normalize to
``host/owner/repo`` without credentials, ports or ``.git``, so an SSH clone and an
HTTPS clone of one repository share memory. A repository without a usable remote
falls back to its top-level path; outside a repository there is no project.

A repository that gains a remote changes its name from its path to the remote. The
memories saved under the path stay where they are and are read as part of the project
(``project_aliases``): searched, briefed, updated and retracted in place, while new
memories go to the remote's name. Nothing in the store is moved or rewritten.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

# scp-like syntax: [user@]host:path (a leading "/", "\\" or "." means a local path instead).
_SCP = re.compile(r"^(?:[^@/]+@)?(?P<host>[^:/]+):(?P<path>[^/\\].*)$")
_WIN_DRIVE = re.compile(r"^[A-Za-z]:")


def normalize_remote(url: str) -> str | None:
    """``host/owner/repo`` for a network remote; None for local or unparseable ones."""
    url = url.strip()
    if "://" in url:
        parts = urlsplit(url)
        host, path = parts.hostname, parts.path
    else:
        if _WIN_DRIVE.match(url):
            return None
        match = _SCP.match(url)
        if match is None:
            return None
        host, path = match["host"], match["path"]
    path = path.strip("/")
    path = path.removesuffix(".git")
    if not host or not path:
        return None
    return f"{host}/{path}".lower()


def normalize_project_path(path: Path | str) -> str:
    """Canonical path for ``path:`` lanes (stable drive-letter case and slash direction)."""
    text = str(path)
    windows_style = os.name == "nt" or text.startswith("\\\\") or bool(_WIN_DRIVE.match(text))
    if windows_style:
        if text[:8].upper() == "\\\\?\\UNC\\":
            text = "//" + text[8:]
        elif text.startswith("\\\\?\\"):
            text = text[4:]
        text = text.replace("\\", "/")
        if _WIN_DRIVE.match(text):
            text = text[0].upper() + text[1:]
            if len(text) > 2:
                stripped = text.rstrip("/")
                return stripped + "/" if len(stripped) == 2 else stripped
            return text
    if len(text) > 1 and not (windows_style and text == "//"):
        text = text.rstrip("/")
    return text


def _git(cwd: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    output = result.stdout.strip()
    return output if result.returncode == 0 and output else None


def detect_project(cwd: Path | str) -> str | None:
    """The project containing ``cwd``: origin (or another remote), else the repo path."""
    top = _git(Path(cwd), "rev-parse", "--show-toplevel")
    if top is None:
        return None
    remotes = (_git(Path(top), "remote") or "").split()
    for name in sorted(remotes, key=lambda remote: remote != "origin"):
        project = normalize_remote(_git(Path(top), "remote", "get-url", name) or "")
        if project:
            return project
    return f"path:{normalize_project_path(Path(top).resolve())}"


def project_aliases(namespace: str, project: str | None, cwd: Path | str | None) -> list[str]:
    """Namespaces that also belong to the project detected in ``cwd``: its path-named
    namespace when the project is named by a remote (what was saved before the remote
    was added). None when ``project`` is set explicitly, which names one namespace."""
    if project or cwd is None:
        return []
    top = _git(Path(cwd), "rev-parse", "--show-toplevel")
    if top is None:
        return []
    path = f"path:{normalize_project_path(Path(top).resolve())}"
    return [] if detect_project(cwd) == path else [f"{namespace}@{path}"]


def server_aliases(
    namespace: str, project: str | None, project_dir: str | None, cwd: Path | str
) -> list[str]:
    """``project_aliases`` for a Mnemo server started in ``cwd`` (see server_lanes)."""
    return project_aliases(namespace, project, project_root(project_dir, cwd))


def project_root(project_dir: str | None, cwd: Path | str) -> Path | None:
    """The directory to detect the project from: ``project_dir`` when it is set (None when
    it is empty, an unexpanded ``${...}`` variable or not a directory), else ``cwd``."""
    if project_dir is None:
        return Path(cwd)
    text = project_dir.strip()
    if not text or "${" in text:
        return None
    path = Path(text).expanduser()
    return path if path.is_dir() else None


def resolve_lanes(namespace: str, project: str | None, cwd: Path | str | None) -> dict[str, str]:
    """Scope -> namespace for a process working in ``cwd``: the project scope first (when
    there is a project: ``project``, else the one detected from ``cwd``), then global."""
    project = project or (detect_project(cwd) if cwd is not None else None)
    lanes = {"project": f"{namespace}@{project}"} if project else {}
    lanes["global"] = namespace
    return lanes


def server_lanes(
    namespace: str, project: str | None, project_dir: str | None, cwd: Path | str
) -> dict[str, str]:
    """The scopes a Mnemo server started in ``cwd`` reads and writes (the session brief
    uses the same rule): ``MNEMO_PROJECT_DIR`` when set, else the folder."""
    return resolve_lanes(namespace, project, project_root(project_dir, cwd))
