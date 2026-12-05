#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""
coding_mcp.py — Full-featured local Coding MCP Server (stdio JSON-RPC 2.0).

Exposes workspace-sandboxed file, search, and command execution tools to any
MCP client (including ZeroCode Bridge) using only the Python standard library.
"""
import argparse
import fnmatch
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

try:
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

SERVER_INFO = {"name": "zerocode-coding-mcp", "version": "1.0.0"}
PROTOCOL_VERSION = "2024-11-05"

IGNORED_DIRS = {
    ".git",
    ".zerocode",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".next",
    ".nuxt",
    "target",
}

MAX_READ_LINES = 400
MAX_GREP_MATCHES = 100
MAX_FIND_RESULTS = 200
MAX_CMD_OUTPUT_CHARS = 16000
MAX_BACKUPS_PER_FILE = 20
_BACKUP_SEQ = 0


def _backup_dir_for(target: Path) -> Path:
    rel = STATE.rel(target)
    return STATE.root / ".zerocode" / "backups" / rel


def _save_backup(target: Path):
    global _BACKUP_SEQ
    if not target.exists() or not target.is_file():
        return
    try:
        rel_parts = target.resolve().relative_to(STATE.root).parts
        if ".zerocode" in rel_parts:
            return
    except ValueError:
        return
    bdir = _backup_dir_for(target)
    bdir.mkdir(parents=True, exist_ok=True)
    _BACKUP_SEQ += 1
    stamp = time.strftime("%Y%m%d_%H%M%S")
    bpath = bdir / f"{stamp}_{_BACKUP_SEQ:04d}.bak"
    shutil.copy2(target, bpath)
    existing = sorted(bdir.glob("*.bak"))
    for old in existing[:-MAX_BACKUPS_PER_FILE]:
        try:
            old.unlink()
        except OSError:
            pass


def _tool_undo_file(args: dict) -> str:
    path_str = args.get("path")
    if not path_str:
        raise ValueError("'path' is required")
    steps = max(1, int(args.get("steps") or 1))
    target = STATE.resolve_path(path_str)
    bdir = _backup_dir_for(target)
    backups = sorted(bdir.glob("*.bak")) if bdir.exists() else []
    if not backups:
        raise FileNotFoundError(f"No backups found for {STATE.rel(target)}.")
    if steps > len(backups):
        raise ValueError(f"Only {len(backups)} backup(s) available for {STATE.rel(target)} (requested steps={steps}).")

    chosen = backups[-steps]
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(chosen, target)
    # Remove the restored snapshot and any newer ones popped by steps>1
    for b in backups[-steps:]:
        try:
            b.unlink()
        except OSError:
            pass
    remaining = len(backups) - steps
    return f"Reverted {STATE.rel(target)} from backup ({chosen.name}). {remaining} older backup(s) remaining."


def _tool_list_backups(args: dict) -> str:
    path_str = (args.get("path") or "").strip()
    root_bdir = STATE.root / ".zerocode" / "backups"
    if not root_bdir.exists():
        return "No backups saved yet."
    if path_str:
        target = STATE.resolve_path(path_str)
        bdir = _backup_dir_for(target)
        backups = sorted(bdir.glob("*.bak")) if bdir.exists() else []
        if not backups:
            return f"No backups for {STATE.rel(target)}."
        lines = [f"- {b.name} ({b.stat().st_size} B)" for b in reversed(backups)]
        return f"Backups for {STATE.rel(target)} (newest first):\n" + "\n".join(lines)

    summary = []
    for p in sorted(root_bdir.rglob("*.bak")):
        rel_file = str(p.parent.relative_to(root_bdir)).replace("\\", "/")
        summary.append((rel_file, p))
    if not summary:
        return "No backups saved yet."
    counts = {}
    for rf, _ in summary:
        counts[rf] = counts.get(rf, 0) + 1
    lines = [f"- {rf}: {cnt} backup(s)" for rf, cnt in counts.items()]
    return "Backed-up files:\n" + "\n".join(lines)


class WorkspaceState:
    def __init__(self, root: str):
        self.root = Path(root).resolve()

    def resolve_path(self, rel_or_abs: str) -> Path:
        if not rel_or_abs or rel_or_abs.strip() == "":
            return self.root
        p = Path(rel_or_abs)
        target = (p if p.is_absolute() else (self.root / p)).resolve()
        try:
            target.relative_to(self.root)
        except ValueError:
            raise ValueError(
                f"Access denied: '{rel_or_abs}' resolves outside workspace '{self.root}'. "
                f"Use set_workspace first if you want to work in another folder."
            )
        return target

    def rel(self, p: Path) -> str:
        try:
            r = p.resolve().relative_to(self.root)
            s = str(r).replace("\\", "/")
            return "." if s == "." else s
        except ValueError:
            return str(p)


STATE = WorkspaceState(os.environ.get("ZEROCODE_WORKSPACE") or os.getcwd())


def _is_binary(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            chunk = f.read(4096)
        return b"\x00" in chunk
    except Exception:
        return True


def _tool_read_file(args: dict) -> str:
    path_str = args.get("path")
    if not path_str:
        raise ValueError("'path' is required")
    target = STATE.resolve_path(path_str)
    if not target.exists():
        raise FileNotFoundError(f"File not found: {STATE.rel(target)}")
    if target.is_dir():
        raise IsADirectoryError(f"'{STATE.rel(target)}' is a directory; use list_dir instead")
    if _is_binary(target):
        raise ValueError(f"'{STATE.rel(target)}' appears to be a binary file ({target.stat().st_size} bytes)")

    start_line = int(args.get("start_line") or 1)
    if start_line < 1:
        start_line = 1
    end_line = args.get("end_line")
    end_line = int(end_line) if end_line is not None else None

    with open(target, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()

    total = len(lines)
    if total == 0:
        return f"File {STATE.rel(target)} is empty (0 lines)."

    if end_line is None:
        end_line = min(total, start_line + MAX_READ_LINES - 1)
    else:
        end_line = min(total, end_line, start_line + MAX_READ_LINES - 1)

    if start_line > total:
        return f"File {STATE.rel(target)} only has {total} lines (requested start_line={start_line})."

    out = [f"File: {STATE.rel(target)} (lines {start_line}-{end_line} of {total})"]
    for idx in range(start_line - 1, end_line):
        line_text = lines[idx].rstrip("\r\n")
        out.append(f"{idx + 1}→{line_text}")

    if end_line < total:
        out.append(f"... ({total - end_line} more lines; call read_file with start_line={end_line + 1} to continue)")
    return "\n".join(out)


def _tool_write_file(args: dict) -> str:
    path_str = args.get("path")
    content = args.get("content")
    if not path_str:
        raise ValueError("'path' is required")
    if content is None:
        raise ValueError("'content' is required")

    target = STATE.resolve_path(path_str)
    if target.exists() and target.is_dir():
        raise IsADirectoryError(f"'{STATE.rel(target)}' is a directory")

    existed = target.exists()
    if existed:
        _save_backup(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)

    line_count = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
    action = "Overwrote" if existed else "Created"
    return f"{action} {STATE.rel(target)} ({line_count} lines, {len(content)} chars)."


def _tool_edit_file(args: dict) -> str:
    path_str = args.get("path")
    old_string = args.get("old_string")
    new_string = args.get("new_string")
    replace_all = bool(args.get("replace_all", False))

    if not path_str:
        raise ValueError("'path' is required")
    if old_string is None:
        raise ValueError("'old_string' is required")
    if new_string is None:
        raise ValueError("'new_string' is required")
    if old_string == new_string:
        raise ValueError("'old_string' and 'new_string' are identical")

    target = STATE.resolve_path(path_str)
    if not target.exists():
        raise FileNotFoundError(f"File not found: {STATE.rel(target)}. Use write_file to create new files.")
    if target.is_dir():
        raise IsADirectoryError(f"'{STATE.rel(target)}' is a directory")

    with open(target, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()

    if old_string == "":
        raise ValueError("'old_string' cannot be empty in edit_file; use write_file to create or overwrite a file.")

    count = text.count(old_string)
    if count == 0:
        raise ValueError(
            f"old_string not found in {STATE.rel(target)}. "
            "Read the file first with read_file and copy the exact lines including whitespace."
        )
    if count > 1 and not replace_all:
        raise ValueError(
            f"old_string matched {count} times in {STATE.rel(target)}. "
            "Include more surrounding context to make it unique, or set replace_all=true."
        )

    if replace_all:
        updated = text.replace(old_string, new_string)
        replaced = count
    else:
        updated = text.replace(old_string, new_string, 1)
        replaced = 1

    _save_backup(target)
    with open(target, "w", encoding="utf-8", newline="\n") as f:
        f.write(updated)

    return f"Edited {STATE.rel(target)} ({replaced} replacement{'s' if replaced != 1 else ''})."


def _tool_delete_file(args: dict) -> str:
    path_str = args.get("path")
    if not path_str:
        raise ValueError("'path' is required")
    target = STATE.resolve_path(path_str)
    if not target.exists():
        raise FileNotFoundError(f"File not found: {STATE.rel(target)}")
    if target.is_dir():
        raise IsADirectoryError(f"Refusing to delete directory '{STATE.rel(target)}'; delete_file only removes single files.")
    if ".git" in target.parts:
        raise ValueError("Refusing to delete files inside .git")
    _save_backup(target)
    target.unlink()
    return f"Deleted {STATE.rel(target)}."


def _tool_list_dir(args: dict) -> str:
    path_str = args.get("path") or "."
    max_depth = int(args.get("max_depth") or 3)
    show_hidden = bool(args.get("show_hidden", False))
    target = STATE.resolve_path(path_str)
    if not target.exists():
        raise FileNotFoundError(f"Directory not found: {STATE.rel(target)}")
    if not target.is_dir():
        raise NotADirectoryError(f"'{STATE.rel(target)}' is a file, not a directory")

    lines = [f"Directory: {STATE.rel(target)} (workspace: {STATE.root})"]

    def walk(dir_path: Path, depth: int, prefix: str):
        if depth > max_depth:
            return
        try:
            entries = sorted(dir_path.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
        except PermissionError:
            lines.append(f"{prefix}[permission denied]")
            return

        for entry in entries:
            name = entry.name
            if not show_hidden and name.startswith(".") and name not in {".env.example", ".gitignore"}:
                continue
            if entry.is_dir() and name in IGNORED_DIRS:
                lines.append(f"{prefix}{name}/ (ignored)")
                continue
            if entry.is_dir():
                lines.append(f"{prefix}{name}/")
                if depth < max_depth:
                    walk(entry, depth + 1, prefix + "  ")
            else:
                try:
                    sz = entry.stat().st_size
                except OSError:
                    sz = 0
                lines.append(f"{prefix}{name} ({sz} B)")
            if len(lines) >= 400:
                lines.append("... (output truncated at 400 entries)")
                return

    walk(target, 1, "  ")
    return "\n".join(lines)


def _iter_workspace_files(base: Path):
    for root, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS and not d.startswith("."))
        for fname in sorted(files):
            yield Path(root) / fname


def _tool_find_files(args: dict) -> str:
    pattern = args.get("pattern") or "*"
    path_str = args.get("path") or "."
    base = STATE.resolve_path(path_str)
    if not base.exists() or not base.is_dir():
        raise NotADirectoryError(f"Directory not found: {STATE.rel(base)}")

    matches = []
    for p in _iter_workspace_files(base):
        rel = STATE.rel(p)
        if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(p.name, pattern):
            matches.append(rel)
            if len(matches) >= MAX_FIND_RESULTS:
                break

    if not matches:
        return f"No files matching '{pattern}' in {STATE.rel(base)}."
    header = f"Found {len(matches)} file(s) matching '{pattern}'"
    if len(matches) == MAX_FIND_RESULTS:
        header += f" (capped at {MAX_FIND_RESULTS})"
    return header + ":\n" + "\n".join(matches)


def _tool_grep_search(args: dict) -> str:
    pattern = args.get("pattern")
    if not pattern:
        raise ValueError("'pattern' is required")
    path_str = args.get("path") or "."
    file_glob = args.get("file_glob")
    case_sensitive = bool(args.get("case_sensitive", False))

    base = STATE.resolve_path(path_str)
    if not base.exists():
        raise FileNotFoundError(f"Path not found: {STATE.rel(base)}")

    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        rx = re.compile(pattern, flags)
    except re.error:
        rx = re.compile(re.escape(pattern), flags)

    files_to_scan = [base] if base.is_file() else _iter_workspace_files(base)
    results = []
    for fpath in files_to_scan:
        if file_glob and not (fnmatch.fnmatch(fpath.name, file_glob) or fnmatch.fnmatch(STATE.rel(fpath), file_glob)):
            continue
        if _is_binary(fpath):
            continue
        try:
            with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                for lineno, line in enumerate(f, 1):
                    if rx.search(line):
                        snippet = line.rstrip("\r\n")
                        if len(snippet) > 220:
                            snippet = snippet[:220] + "..."
                        results.append(f"{STATE.rel(fpath)}:{lineno}: {snippet}")
                        if len(results) >= MAX_GREP_MATCHES:
                            return f"Matches (capped at {MAX_GREP_MATCHES}):\n" + "\n".join(results)
        except OSError:
            continue

    if not results:
        return f"No matches for '{pattern}' in {STATE.rel(base)}."
    return f"Found {len(results)} match(es):\n" + "\n".join(results)


BG_PROCS = {}
BG_LOCK = threading.Lock()
BG_SEQ = 0


def _drain_bg_pipe(entry):
    proc = entry["proc"]
    try:
        if proc.stdout:
            for line in iter(proc.stdout.readline, ""):
                with entry["lock"]:
                    entry["lines"].append(line.rstrip("\r\n"))
    except Exception:
        pass
    finally:
        try:
            proc.wait(timeout=0.1)
        except Exception:
            pass


def _start_background_command(command: str, cwd: Path, startup_wait: float = 1.2) -> str:
    global BG_SEQ
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True

    proc = subprocess.Popen(
        command,
        shell=True,
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        **kwargs,
    )

    with BG_LOCK:
        BG_SEQ += 1
        proc_id = f"bg-{BG_SEQ}"
        entry = {
            "id": proc_id,
            "command": command,
            "cwd": str(cwd),
            "proc": proc,
            "started_at": time.time(),
            "lines": deque(maxlen=500),
            "lock": threading.Lock(),
        }
        BG_PROCS[proc_id] = entry

    t = threading.Thread(target=_drain_bg_pipe, args=(entry,), daemon=True)
    t.start()

    wait_s = max(0.2, min(float(startup_wait), 5.0))
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        time.sleep(0.1)

    rc = proc.poll()
    status = "running" if rc is None else f"exited (code {rc})"
    with entry["lock"]:
        initial = list(entry["lines"])[-50:]
    out_block = "\n".join(initial) if initial else "(no output yet)"
    return (
        f"Started background process {proc_id} (pid={proc.pid}, status={status})\n"
        f"Command: {command}\n"
        f"Initial output:\n{out_block}"
    )


def _tool_run_command(args: dict) -> str:
    command = args.get("command")
    if not command or not str(command).strip():
        raise ValueError("'command' is required")
    cwd_str = args.get("cwd") or "."
    cwd = STATE.resolve_path(cwd_str)
    if not cwd.is_dir():
        raise NotADirectoryError(f"Working directory not found: {STATE.rel(cwd)}")

    if args.get("background"):
        startup_wait = float(args.get("startup_wait") or 1.2)
        return _start_background_command(str(command), cwd, startup_wait=startup_wait)

    timeout = int(args.get("timeout") or 30)
    timeout = max(1, min(timeout, 120))

    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or "") + (e.stderr or "")
        return f"Command timed out after {timeout}s.\nPartial output:\n{out[:MAX_CMD_OUTPUT_CHARS]}"

    combined = []
    if proc.stdout:
        combined.append(proc.stdout.rstrip())
    if proc.stderr:
        combined.append("[stderr]\n" + proc.stderr.rstrip())
    body = "\n".join(combined).strip()
    if len(body) > MAX_CMD_OUTPUT_CHARS:
        body = body[:MAX_CMD_OUTPUT_CHARS] + f"\n... (truncated, total {len(body)} chars)"

    status = f"Exit code: {proc.returncode}"
    return f"{status}\n{body}" if body else f"{status} (no output)"


def _tool_get_process_output(args: dict) -> str:
    proc_id = (args.get("process_id") or "").strip()
    tail = max(1, min(int(args.get("tail") or 100), 500))

    with BG_LOCK:
        if not proc_id:
            if not BG_PROCS:
                return "No background processes tracked."
            rows = []
            for pid_key, e in BG_PROCS.items():
                rc = e["proc"].poll()
                st = "running" if rc is None else f"exited ({rc})"
                rows.append(f"- {pid_key} [{st}] pid={e['proc'].pid}: {e['command']}")
            return "Background processes:\n" + "\n".join(rows)
        entry = BG_PROCS.get(proc_id)

    if not entry:
        raise ValueError(f"Unknown process_id '{proc_id}'. Call get_process_output with no process_id to list all.")

    rc = entry["proc"].poll()
    status = "running" if rc is None else f"exited (code {rc})"
    with entry["lock"]:
        lines = list(entry["lines"])[-tail:]
    body = "\n".join(lines) if lines else "(no output)"
    if len(body) > MAX_CMD_OUTPUT_CHARS:
        body = body[-MAX_CMD_OUTPUT_CHARS:]
    return f"Process {proc_id} (pid={entry['proc'].pid}, status={status}):\n{body}"


def _tool_stop_process(args: dict) -> str:
    proc_id = (args.get("process_id") or "").strip()
    if not proc_id:
        raise ValueError("'process_id' is required")
    with BG_LOCK:
        entry = BG_PROCS.get(proc_id)
    if not entry:
        raise ValueError(f"Unknown process_id '{proc_id}'")

    proc = entry["proc"]
    if proc.poll() is not None:
        return f"Process {proc_id} already exited (code {proc.returncode})."

    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            timeout=5,
        )
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except Exception:
            proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                proc.kill()

    rc = proc.poll()
    return f"Stopped process {proc_id} (pid={proc.pid}, exit={rc})."


def _tool_get_workspace(_args: dict) -> str:
    git_branch = None
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(STATE.root),
            capture_output=True,
            text=True,
            timeout=3,
        )
        if proc.returncode == 0:
            git_branch = proc.stdout.strip()
    except Exception:
        pass
    info = {
        "workspace": str(STATE.root),
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "git_branch": git_branch,
    }
    return json.dumps(info, indent=2)


def _tool_set_workspace(args: dict) -> str:
    path_str = args.get("path")
    if not path_str:
        raise ValueError("'path' is required")
    p = Path(path_str).expanduser().resolve()
    if not p.exists() or not p.is_dir():
        raise NotADirectoryError(f"Directory does not exist: {p}")
    STATE.root = p
    return f"Workspace switched to: {STATE.root}"


TOOLS = [
    {
        "name": "read_file",
        "description": "Read a text file from the workspace with line numbers (LINE→CONTENT). Use start_line/end_line for large files.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path relative to workspace (or absolute path inside workspace)."},
                "start_line": {"type": "integer", "description": "1-based start line (default 1)."},
                "end_line": {"type": "integer", "description": "1-based end line (optional; max 400 lines per call)."},
            },
            "required": ["path"],
        },
        "handler": _tool_read_file,
    },
    {
        "name": "write_file",
        "description": "Create a new file or completely overwrite an existing file in the workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path relative to workspace."},
                "content": {"type": "string", "description": "Full file contents to write."},
            },
            "required": ["path", "content"],
        },
        "handler": _tool_write_file,
    },
    {
        "name": "edit_file",
        "description": "Edit an existing file by replacing an exact old_string with new_string. Always read_file first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path relative to workspace."},
                "old_string": {"type": "string", "description": "Exact existing text to replace (must match byte-for-byte)."},
                "new_string": {"type": "string", "description": "Replacement text."},
                "replace_all": {"type": "boolean", "description": "Replace all occurrences instead of requiring a unique match (default false)."},
            },
            "required": ["path", "old_string", "new_string"],
        },
        "handler": _tool_edit_file,
    },
    {
        "name": "delete_file",
        "description": "Delete a single file inside the workspace (saves a backup first).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path relative to workspace."},
            },
            "required": ["path"],
        },
        "handler": _tool_delete_file,
    },
    {
        "name": "undo_file",
        "description": "Revert a file in the workspace to its previous backed-up version (saved automatically before write_file, edit_file, or delete_file).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path relative to workspace."},
                "steps": {"type": "integer", "description": "How many edits back to revert (default 1 = most recent backup)."},
            },
            "required": ["path"],
        },
        "handler": _tool_undo_file,
    },
    {
        "name": "list_backups",
        "description": "List available auto-backups for a specific file or all backed-up files in the workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Optional file path relative to workspace."},
            },
        },
        "handler": _tool_list_backups,
    },
    {
        "name": "list_dir",
        "description": "List files and subdirectories in the workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory path relative to workspace (default '.')."},
                "max_depth": {"type": "integer", "description": "Recursion depth (default 3)."},
                "show_hidden": {"type": "boolean", "description": "Include dotfiles (default false)."},
            },
        },
        "handler": _tool_list_dir,
    },
    {
        "name": "find_files",
        "description": "Find files matching a glob pattern (e.g. '*.py', 'src/**/*.ts').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Glob pattern to match file name or relative path."},
                "path": {"type": "string", "description": "Subdirectory to search (default '.')."},
            },
            "required": ["pattern"],
        },
        "handler": _tool_find_files,
    },
    {
        "name": "grep_search",
        "description": "Search for a text or regex pattern across files in the workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Text or regex pattern to search for."},
                "path": {"type": "string", "description": "File or directory to search (default '.')."},
                "file_glob": {"type": "string", "description": "Optional filename filter like '*.py'."},
                "case_sensitive": {"type": "boolean", "description": "Case-sensitive search (default false)."},
            },
            "required": ["pattern"],
        },
        "handler": _tool_grep_search,
    },
    {
        "name": "run_command",
        "description": "Run a shell command in the workspace. Set background=true for dev servers/long-running processes so it returns a process_id immediately.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to execute."},
                "cwd": {"type": "string", "description": "Working directory relative to workspace (default '.')."},
                "timeout": {"type": "integer", "description": "Timeout in seconds for foreground commands (1-120, default 30)."},
                "background": {"type": "boolean", "description": "Run in background and return a process_id immediately (for dev servers, watchers, etc.)."},
                "startup_wait": {"type": "number", "description": "Seconds to wait for initial output when background=true (default 1.2, max 5)."},
            },
            "required": ["command"],
        },
        "handler": _tool_run_command,
    },
    {
        "name": "get_process_output",
        "description": "Check status and recent output of a background process started with run_command(background=true), or list all processes if process_id is omitted.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "process_id": {"type": "string", "description": "Process ID returned by run_command (e.g. 'bg-1'). Omit to list all."},
                "tail": {"type": "integer", "description": "Number of recent output lines to return (default 100, max 500)."},
            },
        },
        "handler": _tool_get_process_output,
    },
    {
        "name": "stop_process",
        "description": "Stop a running background process started with run_command(background=true).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "process_id": {"type": "string", "description": "Process ID to stop (e.g. 'bg-1')."},
            },
            "required": ["process_id"],
        },
        "handler": _tool_stop_process,
    },
    {
        "name": "get_workspace",
        "description": "Get the current workspace root path, OS, Python version, and git branch.",
        "inputSchema": {"type": "object", "properties": {}},
        "handler": _tool_get_workspace,
    },
    {
        "name": "set_workspace",
        "description": "Switch the active workspace root directory to another existing folder on this machine.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path to the project folder."},
            },
            "required": ["path"],
        },
        "handler": _tool_set_workspace,
    },
]

TOOL_MAP = {t["name"]: t for t in TOOLS}


def _send(obj: dict):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle_request(req: dict):
    req_id = req.get("id")
    method = req.get("method")
    params = req.get("params") or {}

    if method == "initialize":
        result = {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        }
        if req_id is not None:
            _send({"jsonrpc": "2.0", "id": req_id, "result": result})
        return

    if method == "notifications/initialized" or method == "initialized":
        return

    if method == "ping":
        if req_id is not None:
            _send({"jsonrpc": "2.0", "id": req_id, "result": {}})
        return

    if method == "tools/list":
        tool_defs = [
            {
                "name": t["name"],
                "description": t["description"],
                "inputSchema": t["inputSchema"],
            }
            for t in TOOLS
        ]
        if req_id is not None:
            _send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": tool_defs}})
        return

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        tool = TOOL_MAP.get(name)
        if not tool:
            if req_id is not None:
                _send({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "isError": True,
                        "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
                    },
                })
            return
        try:
            text = tool["handler"](arguments)
            res = {"isError": False, "content": [{"type": "text", "text": text}]}
        except Exception as e:
            res = {"isError": True, "content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}]}
        if req_id is not None:
            _send({"jsonrpc": "2.0", "id": req_id, "result": res})
        return

    if req_id is not None:
        _send({
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        })


def main():
    parser = argparse.ArgumentParser(description="ZeroCode Coding MCP Server")
    parser.add_argument("--workspace", help="Initial workspace root directory")
    args = parser.parse_args()
    if args.workspace:
        STATE.root = Path(args.workspace).expanduser().resolve()

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        handle_request(req)


if __name__ == "__main__":
    main()
