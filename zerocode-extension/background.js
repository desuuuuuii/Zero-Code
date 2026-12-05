// SPDX-License-Identifier: GPL-3.0-or-later
// background.js - ZeroCode service worker.
// Owns ONE resilient WebSocket to the local bridge (ws://127.0.0.1:17614).

const PORT = 17614;
const URL = `ws://127.0.0.1:${PORT}`;

const PROVIDER_URLS = [
  "https://chat.deepseek.com/*",
  "https://chat.qwen.ai/*",
];

const RECONNECT_MIN = 1000;
const RECONNECT_MAX = 5000;
const HEARTBEAT_MS = 10000;
const STALE_SOCKET_MS = 25000;
const REQUEST_TIMEOUT_DEFAULT = 130000;

let ws = null;
let connected = false;
let reconnectDelay = RECONNECT_MIN;
let reconnectTimer = null;
let heartbeatTimer = null;
let lastMessageAt = 0;
let nextId = 1;
const pending = new Map();
let toolsCache = [];
let mcpAlive = false;
let serversCache = [];
let workspacePath = null;
let workspaceSelected = false;

function log(...a) {
  console.log("[zc-bg]", ...a);
}

function connect() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return;
  }
  clearTimeout(reconnectTimer);
  try {
    ws = new WebSocket(URL);
  } catch (e) {
    log("WebSocket ctor failed", e);
    scheduleReconnect();
    return;
  }

  ws.onopen = () => {
    connected = true;
    reconnectDelay = RECONNECT_MIN;
    lastMessageAt = Date.now();
    log("connected to bridge");
    startHeartbeat();
    broadcastStatus();
  };

  ws.onmessage = (ev) => {
    lastMessageAt = Date.now();
    let msg;
    try {
      msg = JSON.parse(ev.data);
    } catch {
      return;
    }
    handleBridgeMessage(msg);
  };

  ws.onclose = () => {
    connected = false;
    mcpAlive = false;
    workspacePath = null;
    serversCache = [];
    stopHeartbeat();
    failAllPending("bridge connection closed");
    broadcastStatus();
    scheduleReconnect();
  };

  ws.onerror = () => {
    try { ws.close(); } catch {}
  };
}

function scheduleReconnect() {
  clearTimeout(reconnectTimer);
  reconnectTimer = setTimeout(connect, reconnectDelay);
  reconnectDelay = Math.min(reconnectDelay * 1.7, RECONNECT_MAX);
}

function startHeartbeat() {
  stopHeartbeat();
  heartbeatTimer = setInterval(() => {
    if (connected) {
      if (lastMessageAt && Date.now() - lastMessageAt > STALE_SOCKET_MS) {
        log("socket stale, forcing reconnect");
        try { ws.close(); } catch {}
        return;
      }
      send({ type: "ping" }).catch(() => {});
      refreshWorkspaceStatus();
    }
  }, HEARTBEAT_MS);
}

function stopHeartbeat() {
  clearInterval(heartbeatTimer);
  heartbeatTimer = null;
}

function waitForConnection(timeout = 8000) {
  return new Promise((resolve) => {
    if (connected && ws && ws.readyState === WebSocket.OPEN) return resolve(true);
    connect();
    const t0 = Date.now();
    const iv = setInterval(() => {
      if (connected && ws && ws.readyState === WebSocket.OPEN) {
        clearInterval(iv);
        resolve(true);
      } else if (Date.now() - t0 > timeout) {
        clearInterval(iv);
        resolve(false);
      }
    }, 100);
  });
}

async function send(obj, timeout = REQUEST_TIMEOUT_DEFAULT) {
  if (!connected || !ws || ws.readyState !== WebSocket.OPEN) {
    await waitForConnection(8000);
  }
  return new Promise((resolve) => {
    if (!connected || !ws || ws.readyState !== WebSocket.OPEN) {
      resolve({ ok: false, kind: "disconnected", error: "bridge not connected" });
      return;
    }
    const id = nextId++;
    const payload = { ...obj, id };
    const timer = setTimeout(() => {
      if (pending.has(id)) {
        pending.delete(id);
        resolve({ ok: false, kind: "timeout", error: "bridge did not respond in time" });
      }
    }, timeout);
    pending.set(id, { resolve, timer });
    try {
      ws.send(JSON.stringify(payload));
    } catch (e) {
      clearTimeout(timer);
      pending.delete(id);
      resolve({ ok: false, kind: "disconnected", error: String(e) });
    }
  });
}

let wsProbing = false;
async function refreshWorkspaceStatus() {
  if (wsProbing || !connected) return;
  wsProbing = true;
  try {
    const r = await send({ type: "workspace_status" }, 8000);
    if (r && r.ok) {
      let changed = false;
      if (typeof r.workspace === "string" && r.workspace !== workspacePath) {
        workspacePath = r.workspace;
        changed = true;
      }
      if (typeof r.mcp_alive === "boolean" && r.mcp_alive !== mcpAlive) {
        mcpAlive = r.mcp_alive;
        changed = true;
      }
      if (changed) broadcastStatus();
    }
  } finally {
    wsProbing = false;
  }
}

function handleBridgeMessage(msg) {
  if (typeof msg.workspace === "string") {
    workspacePath = msg.workspace;
  }
  if (typeof msg.workspace_selected === "boolean") {
    workspaceSelected = msg.workspace_selected;
  } else if (typeof msg.workspace === "string" && msg.workspace && workspaceSelected !== true && !("workspace_selected" in msg)) {
    workspaceSelected = true;
  }
  if (msg.type === "hello" || msg.type === "connected") {
    mcpAlive = !!msg.mcp_alive;
    if (Array.isArray(msg.tools)) toolsCache = msg.tools;
    if (Array.isArray(msg.servers)) serversCache = msg.servers;
    broadcastStatus();
    return;
  }
  if (msg.type === "workspace_status") {
    if (Array.isArray(msg.servers)) serversCache = msg.servers;
    mcpAlive = !!msg.mcp_alive;
    resolvePending(msg.id, { ok: true, workspace: msg.workspace, mcp_alive: msg.mcp_alive });
    return;
  }
  if (msg.type === "workspace_set") {
    if (typeof msg.workspace === "string") workspacePath = msg.workspace;
    if (msg.ok) workspaceSelected = typeof msg.workspace_selected === "boolean" ? msg.workspace_selected : true;
    resolvePending(msg.id, { ok: !!msg.ok, workspace: workspacePath, workspaceSelected, cancelled: !!msg.cancelled, error: msg.error });
    broadcastStatus();
    return;
  }
  if (msg.type === "pong") {
    resolvePending(msg.id, { ok: true });
    return;
  }
  if (msg.type === "tools") {
    if (Array.isArray(msg.tools)) toolsCache = msg.tools;
    if (Array.isArray(msg.servers)) serversCache = msg.servers;
    mcpAlive = !!msg.mcp_alive;
    resolvePending(msg.id, { ok: true, tools: toolsCache });
    broadcastStatus();
    return;
  }
  if (msg.type === "tool_result") {
    resolvePending(msg.id, msg.ok
      ? { ok: true, text: msg.text, images: msg.images || [] }
      : { ok: false, kind: msg.kind, error: msg.error });
    return;
  }
  if (msg.type === "restart_result") {
    mcpAlive = !!msg.mcp_alive;
    if (Array.isArray(msg.tools)) toolsCache = msg.tools;
    if (Array.isArray(msg.servers)) serversCache = msg.servers;
    resolvePending(msg.id, { ok: !!msg.ok, info: msg.info, error: msg.ok ? null : msg.info });
    broadcastStatus();
    return;
  }
  if (msg.type === "server_op") {
    if (Array.isArray(msg.tools)) toolsCache = msg.tools;
    if (Array.isArray(msg.servers)) serversCache = msg.servers;
    resolvePending(msg.id, { ok: !!msg.ok, info: msg.info, error: msg.ok ? null : msg.info });
    broadcastStatus();
    return;
  }
  if (msg.type === "servers") {
    resolvePending(msg.id, { ok: true, servers: msg.servers, config: msg.config });
    return;
  }
  if (msg.type === "error") {
    resolvePending(msg.id, { ok: false, error: msg.error });
    return;
  }
}

function resolvePending(id, value) {
  const p = pending.get(id);
  if (!p) return;
  clearTimeout(p.timer);
  pending.delete(id);
  p.resolve(value);
}

function failAllPending(reason) {
  for (const [, p] of pending) {
    clearTimeout(p.timer);
    p.resolve({ ok: false, kind: "disconnected", error: reason });
  }
  pending.clear();
}

function statusObj() {
  return {
    type: "zs-status",
    connected,
    mcpAlive,
    workspace: workspacePath,
    workspaceSelected,
    tools: toolsCache.length,
    servers: serversCache,
  };
}

function broadcastStatus() {
  chrome.runtime.sendMessage(statusObj()).catch(() => {});
  chrome.tabs.query({ url: PROVIDER_URLS }, (tabs) => {
    for (const t of tabs) chrome.tabs.sendMessage(t.id, statusObj()).catch(() => {});
  });
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  (async () => {
    switch (msg.type) {
      case "status":
        if (!connected) connect();
        sendResponse(statusObj());
        break;
      case "list_tools": {
        const r = await send({ type: "list_tools" }, 10000);
        if (r.ok) sendResponse({ ok: true, tools: r.tools });
        else sendResponse({ ok: toolsCache.length > 0, tools: toolsCache, error: r.error });
        break;
      }
      case "call_tool": {
        const timeout = (msg.timeout || 120000) + 10000;
        const r = await send(
          { type: "call_tool", name: msg.name, arguments: msg.arguments, timeout: msg.timeout },
          timeout
        );
        if (r.ok && msg.name === "set_workspace") {
          refreshWorkspaceStatus();
        }
        sendResponse(r);
        break;
      }
      case "restart_mcp": {
        const r = await send({ type: "restart_mcp" }, 30000);
        sendResponse(r);
        break;
      }
      case "add_server": {
        const r = await send({
          type: "add_server",
          server_id: msg.server_id,
          spec: { command: msg.command, args: msg.args || [], env: msg.env || {} },
        }, 15000);
        sendResponse(r);
        break;
      }
      case "remove_server": {
        const r = await send({ type: "remove_server", server_id: msg.server_id }, 15000);
        sendResponse(r);
        break;
      }
      case "set_workspace": {
        const r = await send({ type: "set_workspace", path: msg.path }, 15000);
        sendResponse(r);
        break;
      }
      case "pick_workspace": {
        const r = await send({ type: "pick_workspace" }, 125000);
        sendResponse(r);
        break;
      }
      case "reconnect":
        reconnectDelay = RECONNECT_MIN;
        connect();
        sendResponse({ ok: true });
        break;
      default:
        sendResponse({ ok: false, error: "unknown message" });
    }
  })();
  return true;
});

chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);

connect();
