// SPDX-License-Identifier: GPL-3.0-or-later
document.getElementById("ver").textContent = `v${chrome.runtime.getManifest().version}`;

function render(s) {
  const dot = document.getElementById("dot");
  const state = document.getElementById("state");
  const tools = document.getElementById("tools");
  const servers = document.getElementById("servers");
  const list = s.servers || [];
  const up = list.filter((x) => x.alive).length;
  const mcpOk = s.connected && (s.mcpAlive || up > 0 || s.tools > 0);
  dot.className = "dot " + (s.connected ? (mcpOk ? "on" : "warn") : "");
  state.textContent = s.connected
    ? (mcpOk ? "Connected · Coding MCP ready" : "Bridge OK · Coding MCP starting…")
    : "Bridge offline";
  tools.textContent = s.connected ? `${s.tools || 0} tools available` : "Run start.bat";
  servers.textContent = s.connected
    ? list.map((x) => `${x.id} (${x.alive ? x.tools + " tools" : "down"})`).join(" · ")
    : "";
}

function refresh() {
  chrome.runtime.sendMessage({ type: "status" }, (s) => s && render(s));
}

document.getElementById("reconnect").addEventListener("click", () => {
  chrome.runtime.sendMessage({ type: "reconnect" }, () => setTimeout(refresh, 600));
});

document.getElementById("restart").addEventListener("click", (e) => {
  const btn = e.currentTarget;
  const lbl = document.getElementById("restart-lbl");
  btn.disabled = true;
  lbl.textContent = "Restarting…";
  chrome.runtime.sendMessage({ type: "restart_mcp" }, () => {
    btn.disabled = false;
    lbl.textContent = "Restart coding MCP";
    setTimeout(refresh, 600);
  });
});

chrome.runtime.onMessage.addListener((msg) => {
  if (msg && msg.type === "zs-status") render(msg);
});
refresh();
setInterval(refresh, 2000);
