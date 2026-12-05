#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""
ZeroCode Bridge — Local WebSocket <-> Coding MCP Server(s).
Browser extension talks to this over ws://127.0.0.1:17614.
"""
import asyncio
import json
import os
import queue
import subprocess
import sys
import threading
import time

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    import websockets
except ImportError:
    print("[bridge] Missing dependency. Run: pip install websockets")
    sys.exit(1)

HOST = "127.0.0.1"
BRIDGE_VERSION = "1.0.0"
PORT = int(os.environ.get("ZC_BRIDGE_PORT", "17614"))
HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
PRIMARY_SERVER_ID = "coding"

LOGS_DIR = os.path.join(HERE, "logs")
os.makedirs(LOGS_DIR, exist_ok=True)
LOG_PATH = os.path.join(LOGS_DIR, "bridge_debug.log")
try:
    _log_file = open(LOG_PATH, "a", encoding="utf-8", errors="replace")
except Exception:
    _log_file = None


def _enable_ansi_colors():
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if not k.GetConsoleMode(h, ctypes.byref(mode)):
            return False
        return bool(k.SetConsoleMode(h, mode.value | 0x0004))
    except Exception:
        return False


if _enable_ansi_colors():
    C = {"reset": "\033[0m", "dim": "\033[2m", "gr": "\033[92m", "yl": "\033[93m", "rd": "\033[91m", "cy": "\033[96m"}
else:
    C = {k: "" for k in ("reset", "dim", "gr", "yl", "rd", "cy")}


def log(msg, color=None, terminal=True):
    ts = time.strftime("%H:%M:%S")
    if _log_file is not None:
        try:
            _log_file.write(f"[{ts}] {msg}\n")
            _log_file.flush()
        except Exception:
            pass
    if terminal:
        c = C.get(color, "")
        r = C["reset"] if c else ""
        print(f"{C['dim']}[{ts}]{C['reset']} {c}{msg}{r}", flush=True)


def _read_config():
    if os.path.isfile(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
                if isinstance(cfg, dict):
                    cfg.setdefault("mcpServers", {})
                    return cfg
        except Exception as e:
            log(f"config.json parse error: {e}", "yl")
    return {"mcpServers": {PRIMARY_SERVER_ID: {"command": "coding_mcp.py", "args": []}}}


def _write_config(cfg):
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    os.replace(tmp, CONFIG_PATH)


def _resolve_command(cmd, args):
    if cmd.endswith(".py") and not os.path.isabs(cmd):
        local = os.path.join(HERE, cmd)
        if os.path.isfile(local):
            return [sys.executable, "-u", local, *args]
    return [cmd, *args]


class McpClient:
    def __init__(self, server_id, spec):
        self.id = server_id
        self.spec = spec
        self.proc = None
        self.lock = threading.Lock()
        self.call_lock = threading.Lock()
        self.pending = {}
        self.next_id = 1
        self.tools_cache = []
        self.last_error = None

    def is_alive(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        with self.lock:
            self._stop_locked()
            cmd = self.spec.get("command", "")
            args = list(self.spec.get("args") or [])
            if not cmd:
                raise ValueError(f"Server '{self.id}' has empty command")
            full_cmd = _resolve_command(cmd, args)
            env = os.environ.copy()
            for k, v in (self.spec.get("env") or {}).items():
                env[str(k)] = str(v)

            kwargs = {}
            if sys.platform == "win32":
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

            self.proc = subprocess.Popen(
                full_cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self.spec.get("cwd") or HERE,
                env=env,
                bufsize=0,
                **kwargs,
            )
            threading.Thread(target=self._read_stdout, daemon=True).start()
            threading.Thread(target=self._drain_stderr, daemon=True).start()

        init_res = self._rpc(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "zerocode-bridge", "version": BRIDGE_VERSION},
            },
            timeout=15.0,
        )
        if "error" in init_res:
            raise RuntimeError(f"MCP initialize failed: {init_res['error']}")
        self._notify("notifications/initialized", {})
        self.refresh_tools()
        self.last_error = None
        log(f"[{self.id}] MCP server ready ({len(self.tools_cache)} tools)", "gr")

    def _stop_locked(self):
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None
        for q in list(self.pending.values()):
            try:
                q.put_nowait({"error": {"message": "MCP server stopped"}})
            except Exception:
                pass
        self.pending.clear()

    def stop(self):
        with self.lock:
            self._stop_locked()

    def _read_stdout(self):
        proc = self.proc
        if not proc or not proc.stdout:
            return
        try:
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                rid = msg.get("id")
                if rid is not None and rid in self.pending:
                    self.pending[rid].put(msg)
        except Exception:
            pass
        finally:
            for q in list(self.pending.values()):
                try:
                    q.put_nowait({"error": {"message": f"MCP server '{self.id}' exited"}})
                except Exception:
                    pass

    def _drain_stderr(self):
        proc = self.proc
        if not proc or not proc.stderr:
            return
        try:
            for raw in iter(proc.stderr.readline, b""):
                text = raw.decode("utf-8", errors="replace").rstrip()
                if text:
                    log(f"[{self.id} stderr] {text}", "dim", terminal=False)
        except Exception:
            pass

    def _notify(self, method, params=None):
        if not self.is_alive():
            return
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            self.proc.stdin.write(line)
            self.proc.stdin.flush()
        except Exception:
            pass

    def _rpc(self, method, params=None, timeout=60.0):
        if not self.is_alive():
            raise RuntimeError(f"MCP server '{self.id}' is not running")
        with self.lock:
            rid = self.next_id
            self.next_id += 1
            q = queue.Queue(maxsize=1)
            self.pending[rid] = q
            payload = {"jsonrpc": "2.0", "id": rid, "method": method}
            if params is not None:
                payload["params"] = params
            line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
            try:
                self.proc.stdin.write(line)
                self.proc.stdin.flush()
            except Exception as e:
                self.pending.pop(rid, None)
                raise RuntimeError(f"Write to '{self.id}' failed: {e}")
        try:
            return q.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError(f"MCP call '{method}' on '{self.id}' timed out after {timeout}s")
        finally:
            self.pending.pop(rid, None)

    def refresh_tools(self):
        res = self._rpc("tools/list", {}, timeout=15.0)
        if "error" in res:
            raise RuntimeError(str(res["error"]))
        tools = (res.get("result") or {}).get("tools") or []
        self.tools_cache = tools
        return tools

    def call_tool(self, tool_name, arguments, timeout=120.0):
        with self.call_lock:
            if not self.is_alive():
                self.start()
            try:
                res = self._rpc(
                    "tools/call",
                    {"name": tool_name, "arguments": arguments or {}},
                    timeout=timeout,
                )
            except Exception as first_err:
                if not self.is_alive():
                    log(f"[{self.id}] restarting after crash: {first_err}", "yl")
                    self.start()
                    res = self._rpc(
                        "tools/call",
                        {"name": tool_name, "arguments": arguments or {}},
                        timeout=timeout,
                    )
                else:
                    raise

        if "error" in res:
            err = res["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise RuntimeError(msg)

        result = res.get("result") or {}
        content = result.get("content") or []
        texts = []
        images = []
        for item in content:
            if not isinstance(item, dict):
                continue
            itype = item.get("type")
            if itype == "text":
                texts.append(item.get("text", ""))
            elif itype == "image" and item.get("data"):
                images.append({"data": item["data"], "mimeType": item.get("mimeType", "image/png")})
            else:
                texts.append(json.dumps(item, ensure_ascii=False))
        joined = "\n".join(t for t in texts if t != "")
        if result.get("isError"):
            raise RuntimeError(joined or "Tool returned an error")
        return {"text": joined, "images": images}


class ServerManager:
    def __init__(self):
        self.clients = {}
        self.tool_routes = {}

    def start_all(self):
        cfg = _read_config()
        servers = cfg.get("mcpServers") or {}
        for sid, spec in servers.items():
            client = McpClient(sid, spec)
            self.clients[sid] = client
            try:
                client.start()
            except Exception as e:
                client.last_error = str(e)
                log(f"[{sid}] failed to start: {e}", "rd")
        self._rebuild_routes()

    def _rebuild_routes(self):
        routes = {}
        primary = self.clients.get(PRIMARY_SERVER_ID)
        if primary:
            for t in primary.tools_cache:
                routes[t["name"]] = (PRIMARY_SERVER_ID, t["name"])
        for sid, client in self.clients.items():
            if sid == PRIMARY_SERVER_ID:
                continue
            for t in client.tools_cache:
                name = t["name"]
                routes[f"{sid}/{name}"] = (sid, name)
                if name not in routes:
                    routes[name] = (sid, name)
        self.tool_routes = routes

    def list_tools(self, refresh=False):
        if refresh:
            for client in self.clients.values():
                if client.is_alive():
                    try:
                        client.refresh_tools()
                    except Exception:
                        pass
            self._rebuild_routes()
        out = []
        seen = set()
        primary = self.clients.get(PRIMARY_SERVER_ID)
        if primary:
            for t in primary.tools_cache:
                out.append(t)
                seen.add(t["name"])
        for sid, client in self.clients.items():
            if sid == PRIMARY_SERVER_ID:
                continue
            for t in client.tools_cache:
                bare = t["name"]
                pub_name = bare if bare not in seen else f"{sid}/{bare}"
                seen.add(pub_name)
                copy_t = dict(t)
                copy_t["name"] = pub_name
                out.append(copy_t)
        return out

    def call(self, name, arguments, timeout=120.0):
        route = self.tool_routes.get(name)
        if not route and "/" in name:
            sid, bare = name.split("/", 1)
            if sid in self.clients:
                route = (sid, bare)
        if not route:
            self._rebuild_routes()
            route = self.tool_routes.get(name)
        if not route:
            raise ValueError(f"Unknown tool '{name}'")
        sid, bare = route
        client = self.clients.get(sid)
        if not client:
            raise RuntimeError(f"Server '{sid}' not configured")
        return client.call_tool(bare, arguments, timeout=timeout)

    def restart(self, sid=None):
        target_ids = [sid] if sid else list(self.clients.keys())
        for s in target_ids:
            client = self.clients.get(s)
            if client:
                client.start()
        self._rebuild_routes()

    def any_alive(self):
        return any(c.is_alive() for c in self.clients.values())

    def health(self):
        out = []
        for sid, c in self.clients.items():
            out.append({
                "id": sid,
                "alive": c.is_alive(),
                "tools": len(c.tools_cache),
                "error": c.last_error,
            })
        return out

    def add_server(self, sid, spec):
        if sid == PRIMARY_SERVER_ID:
            return False, f"'{PRIMARY_SERVER_ID}' is the primary server and cannot be edited"
        cfg = _read_config()
        cfg["mcpServers"][sid] = spec
        _write_config(cfg)
        client = McpClient(sid, spec)
        self.clients[sid] = client
        try:
            client.start()
            self._rebuild_routes()
            return True, f"Added '{sid}' ({len(client.tools_cache)} tools)"
        except Exception as e:
            client.last_error = str(e)
            return False, f"Saved '{sid}' but failed to start: {e}"

    def remove_server(self, sid):
        if sid == PRIMARY_SERVER_ID:
            return False, f"'{PRIMARY_SERVER_ID}' is the primary server and cannot be removed"
        cfg = _read_config()
        if sid not in cfg.get("mcpServers", {}):
            return False, f"Server '{sid}' not found"
        del cfg["mcpServers"][sid]
        _write_config(cfg)
        old = self.clients.pop(sid, None)
        if old:
            old.stop()
        self._rebuild_routes()
        return True, f"Removed '{sid}'"


mgr = ServerManager()
_workspace_selected = bool(os.environ.get("ZEROCODE_WORKSPACE"))
_cached_workspace = os.path.abspath(os.environ.get("ZEROCODE_WORKSPACE") or os.path.dirname(HERE))


def get_workspace_path():
    return _cached_workspace


def refresh_workspace_cache():
    global _cached_workspace
    try:
        res = mgr.call("get_workspace", {}, timeout=5.0)
        data = json.loads(res["text"])
        if data.get("workspace"):
            _cached_workspace = data["workspace"]
    except Exception:
        pass
    return _cached_workspace


def pick_workspace_dialog(initial_dir=None):
    code = (
        "import tkinter as tk, tkinter.filedialog as fd, sys; "
        "root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True); "
        "p = fd.askdirectory(initialdir=sys.argv[1] if len(sys.argv) > 1 else None, title='Select ZeroCode Project Folder'); "
        "print(p or '')"
    )
    start_dir = initial_dir or get_workspace_path() or os.getcwd()
    proc = subprocess.run(
        [sys.executable, "-c", code, start_dir],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    chosen = (proc.stdout or "").strip()
    return chosen or None


def safe_call(name, arguments, timeout):
    try:
        result = mgr.call(name, arguments, timeout)
        return {"ok": True, "text": result["text"], "images": result["images"]}
    except TimeoutError as e:
        return {"ok": False, "error": str(e), "kind": "timeout"}
    except Exception as e:
        return {"ok": False, "error": str(e), "kind": type(e).__name__}


async def run_tool_task(ws, name, args, timeout, rid):
    global _cached_workspace, _workspace_selected
    res = await asyncio.to_thread(safe_call, name, args, timeout)
    if res["ok"] and name == "set_workspace":
        _workspace_selected = True
        await asyncio.to_thread(refresh_workspace_cache)
    log(f"<- {'OK' if res['ok'] else 'ERR'} {name}", "gr" if res["ok"] else "rd", terminal=False)
    try:
        await ws.send(json.dumps({"type": "tool_result", "id": rid, **res}))
    except Exception:
        pass


async def ws_handler(ws):
    global _workspace_selected
    log("Browser extension connected", "cy")
    try:
        tools = mgr.list_tools()
        ws_path = await asyncio.to_thread(get_workspace_path)
        await ws.send(json.dumps({
            "type": "hello",
            "version": BRIDGE_VERSION,
            "tools": tools,
            "mcp_alive": mgr.any_alive(),
            "workspace": ws_path,
            "workspace_selected": _workspace_selected,
            "servers": mgr.health(),
        }))
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            mtype = msg.get("type")
            rid = msg.get("id")

            if mtype == "ping":
                await ws.send(json.dumps({"type": "pong", "id": rid}))

            elif mtype == "workspace_status":
                await ws.send(json.dumps({
                    "type": "workspace_status",
                    "id": rid,
                    "workspace": _cached_workspace,
                    "workspace_selected": _workspace_selected,
                    "mcp_alive": mgr.any_alive(),
                    "servers": mgr.health(),
                }))

            elif mtype == "set_workspace":
                target = (msg.get("path") or "").strip()
                res = await asyncio.to_thread(safe_call, "set_workspace", {"path": target}, 10.0)
                if res["ok"]:
                    _workspace_selected = True
                ws_path = await asyncio.to_thread(refresh_workspace_cache) if res["ok"] else _cached_workspace
                await ws.send(json.dumps({
                    "type": "workspace_set",
                    "id": rid,
                    "ok": res["ok"],
                    "workspace": ws_path,
                    "workspace_selected": _workspace_selected,
                    "error": res.get("error"),
                }))

            elif mtype == "pick_workspace":
                try:
                    chosen = await asyncio.to_thread(pick_workspace_dialog)
                    if not chosen:
                        await ws.send(json.dumps({"type": "workspace_set", "id": rid, "ok": False, "cancelled": True, "workspace": _cached_workspace, "workspace_selected": _workspace_selected}))
                    else:
                        res = await asyncio.to_thread(safe_call, "set_workspace", {"path": chosen}, 10.0)
                        if res["ok"]:
                            _workspace_selected = True
                        ws_path = await asyncio.to_thread(refresh_workspace_cache) if res["ok"] else _cached_workspace
                        log(f"Workspace set to: {ws_path}", "cy")
                        await ws.send(json.dumps({
                            "type": "workspace_set",
                            "id": rid,
                            "ok": res["ok"],
                            "workspace": ws_path,
                            "workspace_selected": _workspace_selected,
                            "error": res.get("error"),
                        }))
                except Exception as e:
                    await ws.send(json.dumps({"type": "workspace_set", "id": rid, "ok": False, "error": str(e)}))

            elif mtype == "list_tools":
                busy = any(c.call_lock.locked() for c in mgr.clients.values())
                tools = mgr.list_tools(False) if busy else await asyncio.to_thread(mgr.list_tools, True)
                await ws.send(json.dumps({
                    "type": "tools",
                    "id": rid,
                    "tools": tools,
                    "mcp_alive": mgr.any_alive(),
                    "workspace": _cached_workspace,
                    "workspace_selected": _workspace_selected,
                    "servers": mgr.health(),
                }))

            elif mtype == "call_tool":
                name = msg.get("name", "")
                args = msg.get("arguments") or {}
                timeout = float(msg.get("timeout", 120000)) / 1000.0
                log(f"-> tool {name}({', '.join(args.keys())})", "cy", terminal=False)
                asyncio.create_task(run_tool_task(ws, name, args, timeout, rid))

            elif mtype == "restart_mcp":
                sid = msg.get("server_id") or PRIMARY_SERVER_ID
                try:
                    await asyncio.to_thread(mgr.restart, sid)
                    ok, info = True, f"Restarted {sid}"
                except Exception as e:
                    ok, info = False, str(e)
                ws_path = await asyncio.to_thread(get_workspace_path)
                await ws.send(json.dumps({
                    "type": "restart_result",
                    "id": rid,
                    "ok": ok,
                    "info": info,
                    "tools": mgr.list_tools(),
                    "mcp_alive": mgr.any_alive(),
                    "workspace": ws_path,
                    "servers": mgr.health(),
                }))

            elif mtype == "list_servers":
                await ws.send(json.dumps({
                    "type": "servers",
                    "id": rid,
                    "servers": mgr.health(),
                    "config": _read_config().get("mcpServers", {}),
                }))

            elif mtype == "add_server":
                sid = (msg.get("server_id") or "").strip()
                spec = msg.get("spec") or {}
                ok, info = await asyncio.to_thread(mgr.add_server, sid, spec)
                await ws.send(json.dumps({
                    "type": "server_op",
                    "id": rid,
                    "ok": ok,
                    "info": info,
                    "tools": mgr.list_tools(),
                    "servers": mgr.health(),
                }))

            elif mtype == "remove_server":
                sid = (msg.get("server_id") or "").strip()
                ok, info = await asyncio.to_thread(mgr.remove_server, sid)
                await ws.send(json.dumps({
                    "type": "server_op",
                    "id": rid,
                    "ok": ok,
                    "info": info,
                    "tools": mgr.list_tools(),
                    "servers": mgr.health(),
                }))
    except websockets.exceptions.ConnectionClosed:
        pass
    finally:
        log("Browser extension disconnected", "dim")


async def main():
    log(f"ZeroCode Bridge v{BRIDGE_VERSION}", "cy")
    log(f"Initial workspace: {os.environ.get('ZEROCODE_WORKSPACE') or os.getcwd()}", "dim")
    await asyncio.to_thread(mgr.start_all)
    async with websockets.serve(ws_handler, HOST, PORT, max_size=32 * 1024 * 1024):
        log(f"Listening on ws://{HOST}:{PORT}", "gr")
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        for c in mgr.clients.values():
            c.stop()
