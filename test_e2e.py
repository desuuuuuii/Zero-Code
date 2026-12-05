#!/usr/bin/env python3
"""End-to-end tests for ZeroCode (coding_mcp.py + bridge.py)."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def test_coding_mcp():
    print("=== Testing coding_mcp.py (stdio JSON-RPC) ===")
    with tempfile.TemporaryDirectory() as tmp:
        proc = subprocess.Popen(
            [sys.executable, "-u", str(HERE / "coding_mcp.py"), "--workspace", tmp],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            def rpc(method, params=None, rid=1):
                msg = {"jsonrpc": "2.0", "id": rid, "method": method}
                if params is not None:
                    msg["params"] = params
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                assert line, f"EOF waiting for {method}"
                return json.loads(line)

            init = rpc("initialize", {"protocolVersion": "2024-11-05"}, 1)
            assert init["result"]["serverInfo"]["name"] == "zerocode-coding-mcp"

            tools_res = rpc("tools/list", {}, 2)
            names = [t["name"] for t in tools_res["result"]["tools"]]
            for expected in ("read_file", "write_file", "edit_file", "delete_file", "undo_file", "list_backups", "list_dir", "find_files", "grep_search", "run_command", "get_process_output", "stop_process", "get_workspace", "set_workspace"):
                assert expected in names, f"Missing tool: {expected}"
            print(f"PASS tools/list ({len(names)} tools)")

            # write_file
            r = rpc("tools/call", {"name": "write_file", "arguments": {"path": "src/app.py", "content": "def greet():\n    return 'hello'\n"}}, 3)
            assert not r["result"]["isError"], r
            print("PASS write_file")

            # read_file
            r = rpc("tools/call", {"name": "read_file", "arguments": {"path": "src/app.py"}}, 4)
            assert "1→def greet():" in r["result"]["content"][0]["text"]
            print("PASS read_file")

            # edit_file
            r = rpc("tools/call", {"name": "edit_file", "arguments": {"path": "src/app.py", "old_string": "return 'hello'", "new_string": "return 'world'"}}, 5)
            assert not r["result"]["isError"], r
            print("PASS edit_file")

            # grep_search
            r = rpc("tools/call", {"name": "grep_search", "arguments": {"pattern": "world"}}, 6)
            assert "src/app.py:2:" in r["result"]["content"][0]["text"]
            print("PASS grep_search")

            # find_files
            r = rpc("tools/call", {"name": "find_files", "arguments": {"pattern": "*.py"}}, 7)
            assert "src/app.py" in r["result"]["content"][0]["text"]
            print("PASS find_files")

            # run_command
            r = rpc("tools/call", {"name": "run_command", "arguments": {"command": f'"{sys.executable}" -c "import sys; sys.path.insert(0, \'src\'); import app; print(app.greet())"'}}, 8)
            assert "world" in r["result"]["content"][0]["text"], r
            print("PASS run_command")

            # background run_command + get_process_output + stop_process
            bg_cmd = f'"{sys.executable}" -u -c "import time; print(\'BG_READY\', flush=True); time.sleep(30)"'
            r = rpc("tools/call", {"name": "run_command", "arguments": {"command": bg_cmd, "background": True, "startup_wait": 0.6}}, 9)
            bg_text = r["result"]["content"][0]["text"]
            assert not r["result"]["isError"] and "bg-1" in bg_text and "BG_READY" in bg_text, bg_text
            print("PASS run_command(background=True)")

            r = rpc("tools/call", {"name": "get_process_output", "arguments": {"process_id": "bg-1"}}, 10)
            assert not r["result"]["isError"] and "running" in r["result"]["content"][0]["text"], r
            print("PASS get_process_output")

            r = rpc("tools/call", {"name": "stop_process", "arguments": {"process_id": "bg-1"}}, 11)
            assert not r["result"]["isError"] and "Stopped process bg-1" in r["result"]["content"][0]["text"], r
            print("PASS stop_process")

            # path traversal blocked
            r = rpc("tools/call", {"name": "read_file", "arguments": {"path": "../outside.txt"}}, 12)
            assert r["result"]["isError"] and "Access denied" in r["result"]["content"][0]["text"]
            print("PASS path-traversal guard")

            # delete_file + undo_file (restore deleted & edited file)
            r = rpc("tools/call", {"name": "delete_file", "arguments": {"path": "src/app.py"}}, 13)
            assert not r["result"]["isError"]
            print("PASS delete_file")

            r = rpc("tools/call", {"name": "list_backups", "arguments": {"path": "src/app.py"}}, 14)
            assert not r["result"]["isError"] and ".bak" in r["result"]["content"][0]["text"], r
            print("PASS list_backups")

            # Undo delete -> restores edited version ('world')
            r = rpc("tools/call", {"name": "undo_file", "arguments": {"path": "src/app.py"}}, 15)
            assert not r["result"]["isError"]
            r_read = rpc("tools/call", {"name": "read_file", "arguments": {"path": "src/app.py"}}, 16)
            assert "world" in r_read["result"]["content"][0]["text"], r_read

            # Undo edit -> restores original version ('hello')
            r = rpc("tools/call", {"name": "undo_file", "arguments": {"path": "src/app.py"}}, 17)
            assert not r["result"]["isError"]
            r_read2 = rpc("tools/call", {"name": "read_file", "arguments": {"path": "src/app.py"}}, 18)
            assert "hello" in r_read2["result"]["content"][0]["text"], r_read2
            print("PASS undo_file (restore delete + edit)")
        finally:
            proc.terminate()
            proc.wait(timeout=3)


async def _ws_test(port, tmp):
    import websockets
    uri = f"ws://127.0.0.1:{port}"
    for _ in range(30):
        try:
            async with websockets.connect(uri) as ws:
                hello = json.loads(await ws.recv())
                assert hello["type"] == "hello"
                assert hello["mcp_alive"] is True
                assert len(hello["tools"]) == 14
                print(f"PASS bridge hello ({len(hello['tools'])} tools)")

                await ws.send(json.dumps({"type": "call_tool", "id": 101, "name": "write_file", "arguments": {"path": "hello.txt", "content": "hi from ws"}}))
                res = json.loads(await ws.recv())
                assert res["type"] == "tool_result" and res["id"] == 101 and res["ok"] is True, res
                print("PASS bridge call_tool -> write_file")

                await ws.send(json.dumps({"type": "call_tool", "id": 102, "name": "read_file", "arguments": {"path": "hello.txt"}}))
                res2 = json.loads(await ws.recv())
                assert res2["ok"] is True and "hi from ws" in res2["text"], res2
                print("PASS bridge call_tool -> read_file")
                return
        except OSError:
            await asyncio.sleep(0.2)
    raise RuntimeError("Could not connect to test bridge")


def test_bridge():
    print("=== Testing bridge.py (WebSocket <-> coding_mcp.py) ===")
    try:
        import websockets  # noqa: F401
    except ImportError:
        print("SKIP bridge.py WS test (websockets package not installed yet)")
        return

    port = 17699
    with tempfile.TemporaryDirectory() as tmp:
        env = os.environ.copy()
        env["ZC_BRIDGE_PORT"] = str(port)
        env["ZEROCODE_WORKSPACE"] = tmp
        proc = subprocess.Popen(
            [sys.executable, "-u", str(HERE / "bridge.py")],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=str(HERE),
        )
        try:
            asyncio.run(_ws_test(port, tmp))
        finally:
            proc.terminate()
            proc.wait(timeout=3)


if __name__ == "__main__":
    test_coding_mcp()
    test_bridge()
    print("ALL TESTS PASSED")
