<div align="center">
  <img src="zerocode-extension/icon.png" alt="ZeroCode Logo" width="96" />
  <h1>Zero Code</h1>
  <p><strong>Turn DeepSeek and Qwen in your browser into a local Coding AI Agent via MCP.</strong></p>

  <p>
    <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey" alt="Platform" />
    <img src="https://img.shields.io/badge/python-3.9%2B-blue" alt="Python 3.9+" />
    <img src="https://img.shields.io/badge/license-GPL--3.0-green" alt="GPL-3.0 License" />
    <img src="https://img.shields.io/badge/providers-DeepSeek%20%7C%20Qwen-6366f1" alt="Providers" />
  </p>
</div>

---

**Zero Code** connects **DeepSeek** (`chat.deepseek.com`) and **Qwen** (`chat.qwen.ai`) directly to your local project folder through a lightweight Chrome/Edge extension and a local Python MCP bridge — no API keys required.

## ✨ Features

- **Workspace-Sandboxed Coding Tools:** Read, write, edit, search (`grep_search`, `find_files`, `list_dir`), and delete files safely inside your chosen project directory.
- **Native Folder Picker (`📁`):** Select any project folder directly from the in-page bar.
- **Background Process Support:** Run dev servers (`npm run dev`, `python app.py`, etc.) with `background: true`, inspect logs with `get_process_output`, and stop them cleanly with `stop_process`.
- **Auto-Backup & Undo:** Every `write_file`, `edit_file`, or `delete_file` automatically snapshots the previous version under `.zerocode/backups/` so `undo_file` can revert changes in one step.
- **Compact Thinking UI:** Keeps DeepSeek and Qwen reasoning blocks compact and scrollable so they don't take over your chat.
- **Extensible MCP Bridge:** Add extra `mcpServers` in `config.json` alongside the built-in `coding` server.

## 🧱 Architecture

```text
DeepSeek / Qwen (Browser)
   │
   ▼
zerocode-extension (Chrome / Edge MV3)
   │  ws://127.0.0.1:17614
   ▼
bridge.py (WebSocket <-> stdio MCP aggregator)
   │
   ▼
coding_mcp.py (Workspace-sandboxed Coding MCP Server)
```

## 🚀 Setup

### 1. Load the Browser Extension
1. Open `chrome://extensions` (Chrome) or `edge://extensions` (Edge).
2. Enable **Developer mode** (top right).
3. Click **Load unpacked** and select the `zerocode-extension` folder.

### 2. Start the Local Bridge
- **Windows:** Double-click `start.bat` (or pass a folder: `start.bat "D:\my-project"`).
- **macOS / Linux:** Run `./MacOS_Start.command` (or `./MacOS_Start.command /path/to/project`).

*(Python 3.9+ required; `start.bat` installs `websockets` automatically if missing.)*

### 3. Start Coding
1. Open [DeepSeek](https://chat.deepseek.com/) or [Qwen](https://chat.qwen.ai/) in a new chat.
2. Click **📁** on the **Zero Code** bar to pick your project folder.
3. Click **▶** to start the coding agent (and **■** to stop).

## 🛠 Available Tools (`coding_mcp.py`)

| Tool | Description |
| :--- | :--- |
| `read_file` | Read text files with line numbers (`start_line` / `end_line`) |
| `write_file` | Create or overwrite files (auto-backups existing files) |
| `edit_file` | Exact `old_string` → `new_string` replacement (auto-backups first) |
| `delete_file` | Delete a single file inside the workspace (auto-backups first) |
| `undo_file` | Revert a file to its previous auto-saved backup |
| `list_backups` | List available backups for a file or the workspace |
| `list_dir` | List directory tree |
| `find_files` | Glob search for files |
| `grep_search` | Regex/text search across workspace files |
| `run_command` | Run foreground commands or background servers (`background: true`) |
| `get_process_output` | Check status and logs of background processes |
| `stop_process` | Terminate a running background process tree |
| `get_workspace` | Show current workspace path, OS, Python version, and git branch |
| `set_workspace` | Switch the active project directory |

## 🧪 Tests

```bash
python test_e2e.py
```

## 📄 License

Licensed under the [GPL-3.0](LICENSE) license.
