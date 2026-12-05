<p align="center">
  <img src="zerocode-extension/icon.png" alt="ZeroCode Logo" width="96" />
</p>

<h1 align="center">ZeroCode</h1>

<p align="center">
  Turn <strong>DeepSeek</strong> and <strong>Qwen</strong> in your browser into a local AI coding agent via MCP.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey" alt="Platform" />
  <img src="https://img.shields.io/badge/python-3.9%2B-blue" alt="Python 3.9+" />
  <img src="https://img.shields.io/badge/license-GPL--3.0-blue" alt="GPL-3.0 License" />
</p>

---

**ZeroCode** connects browser-based AI chats directly to your local project folder through a Chrome/Edge extension, a lightweight WebSocket bridge, and a workspace-sandboxed MCP server. No API keys required.

## Supported Providers

- **DeepSeek** (`https://chat.deepseek.com`)
- **Qwen** (`https://chat.qwen.ai`)

## How It Works

```text
Browser AI Chat (DeepSeek / Qwen)
  -> zerocode-extension (Chrome / Edge MV3)
  -> bridge.py (ws://127.0.0.1:17614)
  -> coding_mcp.py (stdio JSON-RPC 2.0 MCP Server)
  -> Local Project Workspace
```

## Features

- **In-Page Control Bar:** Displays connection status, active workspace path, native folder picker, and start/stop controls directly inside the chat composer.
- **Native Folder Picker:** Switch project folders anytime from the bar without typing paths.
- **Workspace Sandboxing:** All file reads, edits, searches, and commands are scoped to the selected project folder.
- **Auto-Backup and Undo:** Every file overwrite, edit, or deletion automatically saves a snapshot under `.zerocode/backups/` so you can revert changes with `undo_file`.
- **Background Process Management:** Start dev servers or watchers with `run_command(background=true)`, inspect logs with `get_process_output`, and stop them cleanly with `stop_process`.
- **Extensible MCP Bridge:** Add extra stdio MCP servers in `config.json`.

## Setup

### 1. Load the Browser Extension

1. Open `chrome://extensions` (Chrome) or `edge://extensions` (Edge).
2. Enable **Developer mode**.
3. Click **Load unpacked** and select `ZeroCode/zerocode-extension`.

### 2. Start the Local Bridge

- **Windows:** Double-click `start.bat` (or run `start.bat "D:\path\to\your\project"`).
- **macOS / Linux:** Run `./MacOS_Start.command` (or `./MacOS_Start.command /path/to/your/project`).

The bridge listens on `ws://127.0.0.1:17614` and starts `coding_mcp.py` automatically.

### 3. Start Coding

1. Open `https://chat.deepseek.com` or `https://chat.qwen.ai` in a new chat.
2. Click the folder icon on the ZeroCode bar to choose your project folder.
3. Click the play icon to initialize the coding agent, then describe what you want to build or fix.

## Available Tools (`coding_mcp.py`)

| Tool | Description |
| :--- | :--- |
| `read_file` | Read text files with line numbers (`start_line`, `end_line`) |
| `write_file` | Create or overwrite files (auto-backs up existing files first) |
| `edit_file` | Exact search-and-replace edits (`old_string` -> `new_string`, auto-backs up first) |
| `delete_file` | Delete a single file inside the workspace (auto-backs up first) |
| `undo_file` | Revert a file to a previous auto-saved backup |
| `list_backups` | List available backups for a file or the entire workspace |
| `list_dir` | List directory tree (skips `.git`, `node_modules`, `__pycache__`, `.zerocode`) |
| `find_files` | Find files matching a glob pattern |
| `grep_search` | Search text or regex patterns across workspace files |
| `run_command` | Run foreground commands or background processes (`background: true`) |
| `get_process_output` | Check status and recent logs of background processes |
| `stop_process` | Terminate a running background process tree |
| `get_workspace` | Return active workspace path, OS, Python version, and git branch |
| `set_workspace` | Switch the active workspace root directory |

## Project Structure

```text
ZeroCode/
├── bridge.py              # Local WebSocket <-> stdio MCP bridge
├── coding_mcp.py          # Workspace-sandboxed coding MCP server
├── config.json            # MCP server configuration
├── start.bat              # Windows launcher
├── MacOS_Start.command    # macOS / Linux launcher
├── test_e2e.py            # End-to-end MCP + WebSocket tests
└── zerocode-extension/    # Chrome / Edge MV3 extension
    ├── manifest.json
    ├── background.js
    ├── popup.html / popup.js
    ├── overlay.css
    ├── core/
    └── providers/
```

## Requirements

- Windows, macOS, or Linux
- Python 3.9+ (`websockets` package, installed automatically by `start.bat` if missing)
- Google Chrome or Microsoft Edge
