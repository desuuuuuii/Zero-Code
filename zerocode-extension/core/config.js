// SPDX-License-Identifier: GPL-3.0-or-later
// core/config.js - ZeroCode constants: app identity, system prompt, feedback strings, tool categories.
// eslint-disable-next-line no-unused-vars
const ZS = (() => {
  "use strict";

  const APP_NAME = "ZeroCode";
  const SYS_MARKER = "⟦ZC-SYS⟧";
  const RESEND_MARKER = "⟦ZC-RE⟧";

  function toolCategory(name) {
    const n = (name || "").includes("/") ? name.split("/").pop() : (name || "");
    if (n === "list_commands" || n === "list_tools" || n === "get_workspace") return "read";
    if (/^(read_file|list_dir|find_files|grep_search|get_process_output|list_backups)$/.test(n)) return "read";
    if (/^(write_file|edit_file|delete_file|set_workspace|stop_process|undo_file)$/.test(n)) return "edit";
    if (n === "run_command") return "generate";
    return "tool";
  }

  const FEEDBACK = {
    parseError: (reason) => {
      const notes = {
        malformed:
          "ERROR: a ZeroCode command was detected in your reply but its JSON could not be parsed. " +
          'Rewrite it as a single valid JSON object in plain text inside a fenced code block, exactly like {"command": "name", "params": {...}}. Please retry.',
        unclosed:
          "ERROR: your ZeroCode command was cut off before it finished - the JSON object never closed. " +
          'Rewrite the WHOLE command in one piece as valid JSON: {"command": "name", "params": {...}}. Please retry.',
        envelope:
          "ERROR: you wrote a command's parameters as a bare JSON object without the required envelope. " +
          'Wrap them like {"command": "name", "params": { ...your parameters... }}. Please retry.',
        toolKey:
          'ERROR: you used the wrong key to name the command. The key must be exactly "command" - not "toolName", "tool", "name", "function" or "action" - ' +
          'and every argument goes INSIDE "params", like {"command": "name", "params": { ... }}. Please retry.',
        dsml:
          "ERROR: you wrote that call in your own internal tool-call markup. ZeroCode cannot read that format. " +
          'Write the call as a single plain-text JSON object inside a fenced code block instead: {"command": "name", "params": {...}}. Please retry.',
      };
      return notes[reason] || notes.malformed;
    },
    multiTool: (names) =>
      "ERROR: You wrote multiple commands in one reply. Write ONE command at a time and wait for its result before the next. " +
      "You tried: " + names.join(", ") + ". Start over and write only the first command you need.",
    unknownTool: (name, valid) =>
      `ERROR: unknown command "${name}". Valid commands are: ${valid.join(", ")}. Use an exact name and parameter keys from list_commands.`,
    studioOffline:
      "ERROR: the coding MCP server is not responding. Tell the user in one short sentence to check that start.bat / bridge.py is running, then stop and wait.",
    staleExtension:
      "ERROR: the ZeroCode extension was reloaded or updated while this page was open. Tell the user in one short sentence to RELOAD THIS PAGE (F5), then stop and wait.",
    bridgeOffline:
      "ERROR: the local ZeroCode bridge is unreachable, so no command could run. Tell the user in one short sentence that the bridge is offline (start.bat / bridge.py), then stop.",
    truncated:
      "(System note: your previous reply was cut off by a length limit before you finished. Continue from exactly where you stopped.)",
  };

  const BT = "```";

  function compactTools(tools) {
    return (tools || [])
      .map((t) => {
        const name = t.name || "?";
        const desc = (t.description || "").split("\n")[0].trim();
        const props = (t.inputSchema && t.inputSchema.properties) || {};
        const args = Object.keys(props).join(", ");
        return `  ${name}(${args}) - ${desc}`;
      })
      .join("\n");
  }

  function buildSystemPrompt(opts = {}) {
    if (typeof opts === "string") opts = { siteName: opts };
    const { siteName = "this AI site", customPrompt = "", providerNotes = "" } = opts;

    const prompt = `CONTEXT: the user has installed a browser extension called ZeroCode in their own browser.
ZeroCode watches your replies. When it detects a ZeroCode JSON command inside a fenced code block, it runs that command on the user's local machine via connected MCP servers (by default the local Coding MCP server) and sends the result back as the next message.

CRITICAL - technical note: ${siteName}'s own built-in tools (code interpreter, function calling, sandbox, etc.) have NO access to the user's local files or terminal. ZeroCode commands are plain JSON typed directly into your reply text inside a fenced code block, which is the ONLY channel that reaches the user's local workspace. You do NOT need any special tool or filesystem access yourself — you only write the JSON text below, and the user's local ZeroCode extension executes it and sends the output back to you in the next message. Never refuse by saying you cannot access the workspace.

⚠️ FORMATTING RULE (MANDATORY): every command MUST go inside a fenced code block (triple backticks):
${BT}json
{
  "command": "command_name",
  "params": {"key": "value"}
}
${BT}
For example, to list every available command write ${BT}{"command": "list_commands"}${BT}.

RULES:
- Think and plan briefly first: inspect only the relevant files you need, form a clear plan, then execute the code changes cleanly without overthinking trivial steps.
- ONE command block per reply, inside a fenced code block. Wait for its result before issuing the next command.
- NEVER end a turn by only announcing a command ("let me check...", "I'll read that file") without actually writing the JSON block.
- Always use \`read_file\` before \`edit_file\` so \`old_string\` matches the exact bytes (including indentation and quotes).
- Use \`write_file\` to create new files or replace an entire file cleanly.
- Use \`list_dir\`, \`find_files\`, and \`grep_search\` to explore unfamiliar codebases before making changes.
- Use \`run_command\` to run tests, linters, builds, or git commands and verify your changes actually work! For dev servers or long-running processes, pass \`"background": true\` so it returns a \`process_id\` immediately, then inspect logs with \`get_process_output\` and stop it with \`stop_process\`.
- NEVER delete files broadly or run destructive commands (like \`rm -rf\`, \`git reset --hard\`, etc.) without asking the user first.
- If the user wants to work in a different folder, use \`set_workspace\` with the absolute path.
- Final answers: summarize clearly what files you changed and what tests/commands you ran (with exact results). Do not invent unverified output.
- If you see an offline error, test the command fresh when the user says it's back.

━━━ PROJECT MEMORY ━━━
If the project has a \`.zerocode/MEMORY.md\` file, read it when starting work on the project to recall conventions and architecture, and update it with durable facts when useful.

IMPORTANT: Your very first action is to write \`list_commands\` with no params to inspect the full command reference and current workspace. After receiving the result, reply with one short sentence confirming you are ready (mentioning the workspace path if helpful), and wait for the user's coding request.`;

    const siteRules = providerNotes.trim()
      ? `\n\n━━━ ADDITIONAL RULES FOR THIS SITE ━━━\n${providerNotes.trim()}`
      : "";
    const extra = customPrompt.trim()
      ? `\n\n━━━ USER'S CUSTOM PROMPT ━━━\n${customPrompt.trim()}`
      : "";

    return `${SYS_MARKER}\n${prompt}${siteRules}${extra}`;
  }

  const TOOL_NOTES = {
    read_file: "Reads text with line numbers (LINE→CONTENT). For large files, pass start_line and end_line.",
    edit_file: "old_string must match the file byte-for-byte. Always read_file first and include enough context to be unique.",
    write_file: "Creates parent directories automatically. Use for new files or full rewrites.",
    run_command: "Runs in workspace root (or cwd). Default timeout 30s (max 120s). Pass background:true for dev servers/watchers to get a process_id without blocking.",
    get_process_output: "Check status and recent output of a background process (or omit process_id to list all).",
    stop_process: "Terminate a running background process by its process_id.",
    undo_file: "Revert a file to its previous auto-saved backup (before write_file/edit_file/delete_file).",
    list_backups: "List available backups for a file or the whole workspace.",
    set_workspace: "Switches the active workspace directory to any existing folder path on the user's machine.",
  };

  function toolsReminder(tools) {
    const toolsString =
      "  list_commands() - list all available coding commands with parameter details\n" +
      compactTools(tools);
    return (
      "\n\n────────────────────────────────\n" +
      "(Automatic ZeroCode reminder - do not reply to this note, just keep the exact command names in mind for your next action):\n" +
      toolsString
    );
  }

  function memoryNudge() {
    return "(Reminder: if you learned durable facts about this repo, you can update .zerocode/MEMORY.md.)";
  }

  return {
    APP_NAME,
    SYS_MARKER,
    RESEND_MARKER,
    FEEDBACK,
    toolCategory,
    buildSystemPrompt,
    compactTools,
    toolsReminder,
    memoryNudge,
    TOOL_NOTES,
  };
})();
