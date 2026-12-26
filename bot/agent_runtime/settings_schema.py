"""Every setting of the ABP agent, described once.

The native agent is configured from `config/backends.yaml` (the `native_agent:` block, plus `swarm_budget:`,
`swarm_observability:` and `agent_control:`). Those keys used to be reachable only by editing the YAML by hand. This
module lists each one with its label, help text, type, bounds and default, grouped into the tabs of the dashboard's
Agents page. The page renders its forms from this description, so a setting cannot exist without appearing there
(tests/test_agent_settings_schema.py fails if a key in the shipped config has no entry here), and the same rules
validate what the page saves.

Per-model tables (limits, prices, context sizes) are edited as lines, `name = value` or `name = key value, key value`
(type "map"). The few settings left in YAML_ONLY are commands ABP would start by itself or raw arguments; the page says where
to edit them instead of hiding them.
"""
from __future__ import annotations

from typing import Any, Optional

from bot.agent_runtime import permissions, sandbox

TABS = [
    {"id": "runtime", "title": "Runtime", "description": "How an agent runs a turn: limits, instructions, context and tracing."},
    {"id": "safety", "title": "Safety", "description": "What an agent may do without asking, and where its commands run."},
    {"id": "tools", "title": "Tools", "description": "The web, a browser, code intelligence, skills and MCP."},
    {"id": "subagents", "title": "Sub-agents & swarms", "description": "Parallel workers, swarm spending limits and cross-bot control."},
    {"id": "models", "title": "Models", "description": "How model limits and free-tier allowances are enforced."},
    {"id": "channels", "title": "Voice & chat apps", "description": "Speaking with a bot, replies that appear while they are written, and limits per chat app. These apply to every bot."},
    {"id": "upkeep", "title": "Upkeep", "description": "How ABP looks after itself: checks and repairs, backups, clean-up, time limits, and what to do when a cloud provider runs out."},
]

# Settings that live in config/backends.yaml but are edited there, not on the page.
YAML_ONLY = [
    {"key": "native_agent.code_intel.lsp.servers / .formatters", "why": "language-server and formatter commands: programs ABP starts by itself"},
    {"key": "native_agent.mcp_trust", "why": "which MCP servers are trusted (set it on the MCP tab)"},
    {"key": "native_agent.sandbox.docker.extra_args / .ssh.extra_args / .wsl.extra_args", "why": "raw command-line arguments, which can undo the sandbox's own limits"},
    {"key": "sandbox_ns", "why": "the Sandbox Nervous System's memory and processor thresholds and its per-preset overrides (the processors to keep off are on the Safety tab)"},
    {"key": "voice.stt.command / voice.tts.command", "why": "your own speech programs, which ABP starts by itself"},
    {"key": "turn.secret", "why": "a password shared with your relay server (the rest of the relay is on the Voice & chat apps tab)"},
    {"key": "native_agent.skills.external_dirs", "why": "linked skill libraries: folders, or {path, exclude: [skill names]} (abp_import hermes / openclaw writes these)"},
]

_PERMISSION_MODE_HELP = {
    "default": "Ask before anything that changes something",
    "plan": "Read-only: the agent may look but not change anything",
    "accept_edits": "Edit files without asking; still ask for commands",
    "bypass": "Run everything without asking (needs 'Allow bypass mode')",
}


def _f(key: str, type: str, label: str, help: str, tab: str, section: str, default: Any, *, root: str = "native_agent",
       min: Optional[float] = None, max: Optional[float] = None, choices: Optional[list] = None, nullable: bool = False,
       advanced: bool = False, danger: str = "", danger_value: Any = True, applies: str = "next turn", unit: str = "",
       example: str = "", columns: Any = None) -> dict:
    """`columns` (type "map") says what each name holds: one kind ("int" or a tuple of words), or {column: kind}."""
    return {"id": f"{root}.{key}" if key else root, "root": root, "example": example, "columns": columns, "key": key, "type": type, "label": label, "help": help, "tab": tab,
            "section": section, "default": default, "min": min, "max": max, "choices": choices, "nullable": nullable,
            "advanced": advanced, "danger": danger, "danger_value": danger_value, "applies": applies, "unit": unit}


BACKUP_BACKENDS = ("opencode", "hermes_cli", "hermes_gateway", "openclaw", "native_agent")
R, S, T, W, M, C, U = "runtime", "safety", "tools", "subagents", "models", "channels", "upkeep"

_LIMIT_COLUMNS = {"rpm": "int", "rpd": "int", "tpm": "int", "tpd": "int", "concurrent": "int", "scope": ("model", "provider"),
                  "reset": ("rolling", "utc_midnight", "pacific_midnight"), "note": "text"}
_OVERRIDE_COLUMNS = {"context": "int", "max_output": "int", "tool_call": "bool", "vision": "bool", "reasoning": "bool", "free": "bool",
                     "price_input": "float", "price_output": "float", "knowledge": "text"}
_PRICE_COLUMNS = {"input": "float", "output": "float", "cache_read": "float", "cache_write": "float", "free": "bool"}

FIELDS: list[dict] = [
    # ------------------------------------------------------------------ runtime
    _f("limits.max_iterations", "int", "Steps per turn", "How many tool-use steps one message may take before the agent stops and reports back.", R, "Limits", 30, min=1, max=1000),
    _f("limits.max_seconds", "int", "Time limit per turn", "Stop a turn after this long. 0 means no limit.", R, "Limits", 0, min=0, max=86400, unit="seconds"),
    _f("limits.max_tokens", "int", "Token limit per turn", "Stop a turn after this many tokens have been spent on it. 0 means no limit.", R, "Limits", 0, min=0, unit="tokens"),
    _f("budget.max_usd_per_turn", "float", "Money limit per turn", "Stop a turn once its model calls have cost this many US dollars, counting any helper agents it started. Works from the prices ABP already has saved (nothing is looked up while a turn runs); models on this computer or your own network cost nothing. 0 means no limit.", R, "Limits", 0, min=0, unit="USD"),
    _f("budget.unknown_price", "enum", "Models with no known price", "What the money limit does when a model's price is not known: carry on (and note it once in the run's trace), or stop the turn.", R, "Limits", "allow", choices=[["allow", "Carry on"], ["stop", "Stop the turn"]]),
    _f("budget.prices", "map", "Your own model prices", "Dollars per million tokens, for models ABP has no price for. One per line; * matches any text. input and output are needed, or free yes for a model that costs nothing.", R, "Limits", {}, columns=_PRICE_COLUMNS, advanced=True, example="openrouter/some-model = input 0.5, output 1.5"),
    _f("prompt.guidance", "bool", "Built-in guidance", "The operating guidance ABP gives every agent (how to use tools, how to be careful). Turn off only if you supply your own.", R, "Instructions", True),
    _f("prompt.environment", "bool", "Describe the environment", "Tell the agent the date, operating system, working folder and git state.", R, "Instructions", True),
    _f("prompt.extra", "textarea", "Extra instructions", "Text added to every agent's instructions, after the built-in guidance. Applies to all bots.", R, "Instructions", ""),
    _f("project_rules.enabled", "bool", "Read project instruction files", "Load AGENTS.md and CLAUDE.md from the working folder so the agent follows a project's own rules.", R, "Instructions", True),
    _f("project_rules.max_chars", "int", "Project instructions size cap", "Longest project instruction text to load.", R, "Instructions", 40000, min=1000, max=400000, advanced=True, unit="characters"),
    _f("project_rules.parents", "bool", "Read instruction files from parent folders", "Also load AGENTS.md and CLAUDE.md from the folders above the working folder, up to the project root.", R, "Instructions", True),
    _f("project_rules.nested", "bool", "Read instruction files in sub-folders", "When the agent works on a file, also load the AGENTS.md or CLAUDE.md of the folder that file is in.", R, "Instructions", True),
    _f("project_rules.nested_max_chars", "int", "Sub-folder instructions size cap", "Longest instruction text to load from one sub-folder.", R, "Instructions", 8000, min=500, max=100000, advanced=True, unit="characters"),
    _f("context.compact_at", "float", "Condense the conversation at", "When this fraction of the model's context window is used, older tool output is condensed so the conversation keeps fitting.", R, "Context", 0.7, min=0.1, max=0.95),
    _f("context.keep_tool_results", "int", "Recent tool results always kept", "The most recent tool outputs are never condensed.", R, "Context", 6, min=0, max=100),
    _f("compression_threshold_chars", "int", "Shorten tool output longer than", "Very long tool output is shortened to this size before it goes back to the model. 0 turns it off.", R, "Context", 60000, min=0, unit="characters", advanced=True),
    _f("show_images", "bool", "Let agents look at pictures", "When an agent opens a picture or a screenshot, show it to the model as well. Pictures cost extra tokens, and go to the same provider as the rest of the chat.", R, "Behaviour", True),
    _f("show_thinking_summary", "bool", "Show a summary of the agent's thinking", "Include the model's reasoning summary in replies where the model provides one.", R, "Behaviour", False),
    _f("trace.enabled", "bool", "Record run traces", "Keep a step-by-step record of each run, used for debugging, session export and trajectory export.", R, "Behaviour", True),
    _f("prompt_caching.enabled", "bool", "Prompt caching", "Reuse the unchanged start of each prompt to cut cost and latency, on models that support it.", R, "Behaviour", True),
    _f("prompt_caching.ttl", "enum", "Prompt cache lifetime", "How long a cached prompt is kept. The longer lifetime costs more to write.", R, "Behaviour", "5m", choices=[["5m", "5 minutes"], ["1h", "1 hour"]], advanced=True),
    # ------------------------------------------------------------------ safety
    _f("permissions.mode", "enum", "Default permission mode", "What an agent does when nothing else decides. Each bot may choose a stricter mode of its own.", S, "Approval", "default",
       choices=[[m, f"{m.replace('_', ' ').capitalize()} - {_PERMISSION_MODE_HELP[m]}"] for m in permissions.MODES]),
    _f("permissions.allow_bypass", "bool", "Allow bypass mode", "Lets a bot be set to bypass mode, where every tool runs without asking. Off means bypass is ignored everywhere.", S, "Approval", False,
       danger="Bypass mode lets an agent change files and run commands with no approval."),
    _f("permissions.locked", "bool", "Lock permissions to this page", "When on, per-bot permission modes and rules are ignored and cannot be changed, and a run can only become stricter.", S, "Approval", False,
       danger="Per-bot permission settings stop working while this is on."),
    _f("permissions.rules", "rules", "Permission rules", "One rule per line: decision, tool, then an optional pattern. Decisions are allow, ask and deny. Example: deny run_shell rm -rf*   (add ' # note' to explain it).", S, "Approval", []),
    _f("require_read_before_write", "bool", "Read a file before changing it", "An agent must read an existing file before it may overwrite or edit it, so it cannot clobber what it has not seen.", S, "Approval", True),
    _f("sandbox.backend", "enum", "Where commands run", "Local runs shell commands directly on this computer. Docker runs them in a container (needs Docker). SSH runs them on a remote host. WSL runs them in a Linux distro on this computer. Windows job confines the process tree without a container.", S, "Sandbox", "local",
       choices=[[b, {"local": "Local - on this computer", "docker": "Docker - in a container", "ssh": "SSH - on a remote host",
                     "wsl": "WSL - a Linux distro on this computer", "windows_job": "Windows job - confined, no container",
                     "wsl_ephemeral": "WSL VM - a fresh isolated Linux VM per command"}[b]] for b in sandbox.BACKENDS], applies="new sessions",
       danger="Local commands run with this computer's own access.", danger_value="local"),
    _f("sandbox.network", "enum", "Network for commands", "Offline cuts every command off from the network, including this computer's own services. On Windows the command also sees only the working folder, system folders and the folders listed below. If this computer cannot enforce it, commands are refused, never run online.", S, "Sandbox", "allow",
       choices=[["allow", "Allowed"], ["none", "Offline - no network at all"], ["allowlist", "Only listed sites (Docker only)"]], applies="next command"),
    _f("sandbox.network_none.extra_paths", "list", "Offline: other folders commands may use", "Windows only. Folders an offline command may read and run programs from besides the working folder, such as a Python or Node install under your user folder. One per line.", S, "Sandbox", [], advanced=True, applies="next command"),
    _f("sandbox.allow_hosts", "list", "Only-listed sites: allowed hosts", "Used when the network is set to only listed sites (Docker backend only: other backends refuse to run commands). Commands can reach just these hosts, through a filtering proxy. One per line: a name (pypi.org), a whole domain (*.pythonhosted.org), optionally with a port (api.example.com:443). Anything else, and any private or local address, is refused.", S, "Sandbox", [], applies="next command"),
    _f("sandbox.allow_private_hosts", "list", "Only-listed sites: private hosts", "Hosts from the list above that may point at this computer or a private network, such as a service on your own network. Same format. Leave empty unless you mean it: it lets commands reach that machine.", S, "Sandbox", [], advanced=True, applies="next command"),
    _f("sandbox.env.mode", "enum", "Environment passed to commands", "Which environment variables a command can see.", S, "Sandbox", "secrets",
       choices=[["secrets", "Secrets removed - everything except keys and tokens"], ["minimal", "Minimal - only what is needed to run"], ["inherit", "Inherit - everything, including keys"]], applies="new sessions",
       danger="Commands can read every key and token in this app's environment.", danger_value="inherit"),
    _f("sandbox.docker.image", "text", "Docker: image", "The container image commands run in.", S, "Sandbox: Docker", "python:3.11-slim", advanced=True, applies="next command"),
    _f("sandbox.docker.network", "enum", "Docker: network", "None keeps the container off every network.", S, "Sandbox: Docker", "none", choices=[["none", "None"], ["bridge", "Bridge - the internet and your network"]], advanced=True, applies="next command"),
    _f("sandbox.docker.memory", "text", "Docker: memory limit", "Such as 512m or 2g.", S, "Sandbox: Docker", "1g", advanced=True, applies="next command"),
    _f("sandbox.docker.cpus", "text", "Docker: processors", "How many processors a command may use, such as 2 or 0.5.", S, "Sandbox: Docker", "2", advanced=True, applies="next command"),
    _f("sandbox.docker.pids", "int", "Docker: programs at once", "The most programs one command may have running.", S, "Sandbox: Docker", 256, min=1, max=100000, advanced=True, applies="next command"),
    _f("sandbox.docker.user", "text", "Docker: user", "Blank uses the image's own user.", S, "Sandbox: Docker", "", advanced=True, applies="next command"),
    _f("sandbox.docker.proxy_image", "text", "Docker: image of the filtering proxy", "Used when only listed sites are allowed. It needs Python. Blank uses the image above.", S, "Sandbox: Docker", "", advanced=True, applies="next command"),
    _f("sandbox.ssh.host", "text", "SSH: computer", "The computer commands run on. ABP uses your existing SSH key and never asks for a password; connect to it once yourself first.", S, "Sandbox: SSH", "", advanced=True, applies="next command"),
    _f("sandbox.ssh.port", "int", "SSH: port", "The port it listens on.", S, "Sandbox: SSH", 22, min=1, max=65535, advanced=True, applies="next command"),
    _f("sandbox.ssh.user", "text", "SSH: user", "Blank uses your SSH settings.", S, "Sandbox: SSH", "", advanced=True, applies="next command"),
    _f("sandbox.ssh.identity_file", "text", "SSH: key file", "The path of the private key. Blank uses your SSH settings.", S, "Sandbox: SSH", "", advanced=True, applies="next command"),
    _f("sandbox.ssh.remote_workspace_root", "text", "SSH: working folder there", "The folder on that computer that matches this one's working folder. ABP does not copy files between them.", S, "Sandbox: SSH", "", advanced=True, applies="next command"),
    _f("sandbox.ssh.connect_timeout", "int", "SSH: wait for a connection", "Give up after this long.", S, "Sandbox: SSH", 10, min=1, max=300, unit="seconds", advanced=True, applies="next command"),
    _f("sandbox.wsl.distro", "text", "WSL: distribution", "The name of the Linux distribution. Blank uses the default one.", S, "Sandbox: Windows", "", advanced=True, applies="next command"),
    _f("sandbox.windows_job.memory_mb", "int", "Windows job: memory limit", "For each program a command starts. 0 means no limit.", S, "Sandbox: Windows", 0, min=0, max=1048576, unit="MB", advanced=True, applies="next command"),
    _f("sandbox.windows_job.active_process_limit", "int", "Windows job: programs at once", "0 means no limit.", S, "Sandbox: Windows", 0, min=0, max=10000, advanced=True, applies="next command"),
    _f("avoid_cpus", "list", "Processors to keep off", "Numbers of logical processors (from 0) that no program ABP starts may use, for example ones with a fault. One per line.", S, "Sandbox: Windows", [], root="sandbox_ns", columns="int", advanced=True, applies="next command"),
    _f("shell.persistent", "bool", "Keep one shell between commands", "Let run_shell commands share one shell per conversation, so cd and exported variables carry over. An agent can also ask for it per command. Only the local and Windows job backends with the network allowed can do this; others run each command in a fresh shell.", S, "Sandbox", False, applies="next command"),
    _f("shell.idle_minutes", "int", "Close an unused shell after", "A kept shell that has not been used for this long is closed.", S, "Sandbox", 30, min=1, max=1440, unit="minutes", advanced=True, applies="next command"),
    _f("terminal.enabled", "bool", "Interactive terminals", "Let agents run programs that expect a person at the keyboard (installers that ask questions, debuggers, full-screen programs), see the screen and type. Opening one and typing into it ask for approval like a command, and rules about run_shell count for them too. Only the local and Windows job backends with the network allowed can do this.", S, "Sandbox", False, applies="next command"),
    _f("terminal.idle_minutes", "int", "Close an unused terminal after", "A terminal that nobody looked at or typed into for this long is closed, with everything it started.", S, "Sandbox", 30, min=1, max=1440, unit="minutes", advanced=True, applies="next command"),
    _f("apps.enabled", "bool", "Windows programs", "Let agents see and use the programs listed below: press their buttons and fill in their fields. They do it without using your mouse or keyboard, so you can keep working. Every press and every text asks for approval. What a program does is outside the sandbox: a program that can save files can save them anywhere you can. What a window shows goes to the model in use, which may be a cloud one.", S, "Windows programs", False, applies="next message"),
    _f("apps.allowed", "list", "Programs agents may use", "One per line, by file name, for example notepad.exe. Terminals, code editors, browsers, chat apps, password managers and Windows' own tools are never allowed, even if listed.", S, "Windows programs", [], columns="text", applies="next message"),
    _f("mcp_pinning", "bool", "Pin MCP tool descriptions", "Block an MCP tool whose description or inputs change after you approved it, since that is how a tool can be turned against you.", S, "External tools", True),
    # ------------------------------------------------------------------ tools
    _f("run_tests.timeout_s", "int", "Test run time limit", "How long the run_tests tool (pytest for agents that have no shell) may take before it is stopped. It runs in the same sandbox as shell commands.", T, "Tests", 300, min=10, max=3600, unit="seconds", applies="next command"),
    _f("run_script.timeout_s", "int", "Generator script time limit", "How long the run_script tool (the repository's own generator scripts, only in a confining sandbox without network) may take before it is stopped.", T, "Tests", 300, min=10, max=3600, unit="seconds", applies="next command"),
    _f("code_search.embeddings", "bool", "Search code by meaning", "Let code search match by meaning as well as by words, using a ModelMistress embeddings model. Falls back to keyword search when none is running.", T, "Code search", True),
    _f("code_search.embedding_model", "text", "Embeddings model", "The embeddings model code search asks ModelMistress for.", T, "Code search", "mm-embed-1", advanced=True),
    _f("code_search.embedding_max_chunks", "int", "Most code pieces to index by meaning", "Upper limit on how many pieces of code are embedded per project, to keep indexing quick.", T, "Code search", 512, min=1, max=100000, advanced=True),
    _f("code_search.embedding_batch", "int", "Pieces embedded per request", "How many pieces of code are sent to the embeddings model at once.", T, "Code search", 32, min=1, max=1024, advanced=True),
    _f("web.enabled", "bool", "Web search and fetch", "Let agents search the web and read pages. Content from the web is treated as untrusted.", T, "Web", False),
    _f("web.allow_hosts", "list", "Only these sites", "If set, agents may reach only these hosts. One per line; blank means any public site.", T, "Web", []),
    _f("web.deny_hosts", "list", "Never these sites", "Hosts an agent may never reach. One per line.", T, "Web", []),
    _f("browser.enabled", "bool", "Browser", "Let agents drive a real browser (Edge or Chrome). Needs the browser extras installed.", T, "Browser", False),
    _f("browser.headless", "bool", "Hide the browser window", "Off shows the browser as the agent uses it.", T, "Browser", True),
    _f("browser.channel", "enum", "Browser to use", "Which browser to drive.", T, "Browser", "", choices=[["", "Automatic"], ["msedge", "Microsoft Edge"], ["chrome", "Google Chrome"]]),
    _f("browser.profile", "text", "Browser profile name", "A separate profile keeps the agent's logins and cookies apart from yours.", T, "Browser", "default", advanced=True),
    _f("browser.trusted_sites", "list", "Sites the agent may act on without asking", "One host per line.", T, "Browser", []),
    _f("browser.allow_private_hosts", "list", "Private addresses the browser may open", "Local or LAN hosts, one per line. Empty blocks all private addresses.", T, "Browser", [], advanced=True),
    _f("browser.max_elements", "int", "Page elements shown to the agent", "How many clickable elements of a page the agent is shown at once.", T, "Browser", 80, min=10, max=1000, advanced=True),
    _f("browser.target", "enum", "Which browser an agent drives", "Auto prefers your real, paired browser (the ABP Bridge extension) when one is connected, since it already has your logins.", T, "Browser", "auto",
       choices=[["auto", "Automatic - prefer the paired extension when connected"], ["playwright", "Always the separate headless browser"], ["extension", "Always the paired extension (fails if none is connected)"]], advanced=True),
    _f("browser.extension.max_tabs", "int", "Tabs the extension may open", "How many tabs ABP may have open for itself at once, in its own browser tab group.", T, "Browser extension", 5, min=1, max=50),
    _f("browser.extension.actions_per_minute", "int", "Actions per minute", "Clicks, typing and similar actions, per minute, before the extension itself refuses more.", T, "Browser extension", 60, min=1, max=1000, advanced=True),
    _f("browser.extension.navigations_per_minute", "int", "Navigations per minute", "Page loads and tab opens, per minute.", T, "Browser extension", 20, min=1, max=500, advanced=True),
    _f("browser.extension.max_session_minutes", "int", "Longest a session may run", "The extension refuses to keep acting past this many minutes without a new session.", T, "Browser extension", 60, min=1, max=1440, advanced=True),
    _f("browser.extension.capabilities.uploads", "bool", "Let the agent attach files", "Lets ext_browser_act's upload action attach a file already in the workspace to a file-picker element on a page.", T, "Browser extension", False),
    _f("browser.extension.capabilities.downloads", "bool", "Let the agent see downloads", "Lets an agent list what your browser has downloaded (filenames and state, not file contents) after it triggers one.", T, "Browser extension", False),
    _f("browser.extension.capabilities.eval", "bool", "Let the agent run page JavaScript", "A broad capability, off by default: arbitrary script execution on the page it is looking at.", T, "Browser extension", False,
       danger="An agent could run any JavaScript on any page it can act on."),
    _f("browser.extension.capabilities.history", "bool", "Let the agent read browsing history", "Off by default; not currently used by any built-in tool.", T, "Browser extension", False),
    _f("browser.extension.sensitive_sites", "list", "Extra sites to always block", "Hosts or host/path prefixes the agent must never act on, in addition to the built-in list (banks, payment pages, password managers, admin consoles, login pages). One per line.", T, "Browser extension", []),
    _f("browser.extension.sensitive_grants", "list", "Sensitive sites the agent may read", "Hosts from the sensitive list above (or the built-in one) that you have specifically allowed the agent to READ - acting on them is still always refused. One per line.", T, "Browser extension", [], advanced=True),
    _f("code_intel.lsp.enabled", "bool", "Code intelligence (language servers)", "After an edit, check the file with its language server and tell the agent about new errors. Uses the ones installed on this computer: pyright, typescript-language-server, rust-analyzer, gopls, clangd.", T, "Code intelligence", False),
    _f("code_intel.lsp.wait_s", "int", "Wait for diagnostics", "How long to wait for a language server after an edit.", T, "Code intelligence", 4, min=1, max=120, unit="seconds", advanced=True),
    _f("code_intel.lsp.max_problems", "int", "Most problems reported", "Cap on how many problems are shown to the agent per edit.", T, "Code intelligence", 10, min=1, max=200, advanced=True),
    _f("code_intel.lsp.include_warnings", "bool", "Include warnings", "Report warnings as well as errors.", T, "Code intelligence", False, advanced=True),
    _f("server_tools.web_search", "bool", "Provider web search", "Use the model provider's own web search tool where the model has one.", T, "Provider-hosted tools", False),
    _f("server_tools.web_fetch", "bool", "Provider web fetch", "Use the provider's own page-fetch tool.", T, "Provider-hosted tools", False),
    _f("server_tools.code_execution", "bool", "Provider code execution", "Use the provider's own sandboxed code runner.", T, "Provider-hosted tools", False),
    _f("server_tools.tool_search", "bool", "Provider tool search", "Let the provider select from a large tool set on demand.", T, "Provider-hosted tools", False),
    _f("skills.allowed_hosts", "list", "Hosts skills may be fetched from", "Skill packs may only be installed from git hosts listed here, one per line. Empty allows none.", T, "Skills", []),
    _f("skills.trusted_keys", "list", "Trusted skill signing keys", "Public keys whose signed skill packs are installed without review, one per line.", T, "Skills", [], advanced=True),
    _f("skill_learning.enabled", "bool", "Learn skills from long tasks", "After a long, successful task the agent may draft a reusable skill. You review every draft before it is used.", T, "Skills", False),
    _f("skill_learning.min_tool_calls", "int", "Learn only from tasks with at least", "A task must use this many tool calls before a skill is drafted from it.", T, "Skills", 8, min=1, max=500, unit="tool calls", advanced=True),
    _f("user_model.enabled", "bool", "Learn about each person", "Every few turns the agent may propose notes about the person it talks to (preferences, expertise, standing instructions, goals). Nothing is used until that person approves it, and approved notes are preferences, never permissions.", T, "User model", False),
    _f("user_model.auto_approve", "bool", "Use proposed notes without asking", "Skip the person's approval. Notes are still checked for secrets and permission-like wording.", T, "User model", False, advanced=True,
       danger="The agent will act on what it concluded about people without them reviewing it."),
    _f("user_model.learn_every_turns", "int", "Look for notes every", "How many of a person's turns pass between two proposals (one extra model call each time).", T, "User model", 10, min=1, max=500, unit="turns", advanced=True),
    _f("user_model.max_chars", "int", "Largest profile in the prompt", "The most characters of approved notes put in the system prompt.", T, "User model", 1200, min=200, max=4000, unit="characters", advanced=True),
    _f("user_model.retention_days", "int", "Drop notes untouched for", "Notes nobody refreshed in this long are deleted. 0 keeps them until a person forgets them.", T, "User model", 0, min=0, max=3650, unit="days", advanced=True),
    _f("mcp_sampling.enabled", "bool", "Let MCP servers ask the model", "Allow connected MCP servers to request completions from a model (sampling).", T, "MCP", False),
    _f("mcp_sampling.provider", "text", "Sampling provider", "The provider that answers MCP sampling requests. Blank uses none.", T, "MCP", None, nullable=True, advanced=True),
    _f("mcp_sampling.model", "text", "Sampling model", "The model that answers MCP sampling requests.", T, "MCP", None, nullable=True, advanced=True),
    _f("toolkit.github_actions_templates", "bool", "GitHub Actions templates", "Let agents add a GitHub Actions workflow file (the github-ci-python and github-ci-node templates) to a project. Off: they are refused, and checks run locally.", T, "Project templates", False),
    # ------------------------------------------------------------------ sub-agents and swarms
    _f("max_concurrent_children", "int", "Sub-agents in parallel", "How many sub-agents one agent may run at the same time. A bot can override this in its own agent settings.", W, "Parallel sub-agents", 6, min=1, max=64),
    _f("max_global_background_children", "int", "Background jobs across all bots", "The most background sub-agents and shell jobs running at once, across every bot.", W, "Parallel sub-agents", 20, min=1, max=500, advanced=True),
    _f("enabled", "bool", "Swarm spending guard", "Check a swarm's estimated cost before it starts, and refuse or ask when it is too high.", W, "Swarm budget", True, root="swarm_budget"),
    _f("max_children", "int", "Most workers in one swarm", "A swarm asking for more workers than this is refused.", W, "Swarm budget", 6, root="swarm_budget", min=1, max=200),
    _f("max_estimated_usd", "float", "Most a swarm may cost", "A swarm estimated to cost more than this is refused.", W, "Swarm budget", 0.25, root="swarm_budget", min=0, unit="USD"),
    _f("require_confirm_above_usd", "float", "Ask before a swarm costs more than", "Between this and the maximum, a person must confirm first.", W, "Swarm budget", 1.0, root="swarm_budget", min=0, unit="USD"),
    _f("deny_unpriced_paid_models", "bool", "Refuse paid models with no known price", "A swarm cannot use a paid model whose price is unknown, since its cost cannot be checked.", W, "Swarm budget", False, root="swarm_budget"),
    _f("assumed_tokens_per_child.input", "int", "Assumed input tokens per worker", "Used to estimate a swarm's cost before it runs.", W, "Swarm budget", 2000, root="swarm_budget", min=0, advanced=True, unit="tokens"),
    _f("assumed_tokens_per_child.output", "int", "Assumed output tokens per worker", "Used to estimate a swarm's cost before it runs.", W, "Swarm budget", 1000, root="swarm_budget", min=0, advanced=True, unit="tokens"),
    _f("live_tool_events", "bool", "Show live tool activity from workers", "Stream each worker's tool calls to the Swarms view while it runs.", W, "Swarm behaviour", True, root="swarm_observability"),
    _f("mode", "enum", "Who may command whom", "Trust all lets any bot ask or command any other. Allowlist lets a bot target only the bots listed in its own settings.", W, "Cross-bot control", "trust_all", root="agent_control",
       choices=[["trust_all", "Trust all - any bot may target any other"], ["allowlist", "Allowlist - only bots it is allowed to target"]]),
    # ------------------------------------------------------------------ work board
    _f("enabled", "bool", "Work board for sub-agents", "Sub-agent children become tasks on a shared work board, the files they edit are locked for them, and a repeated spawn finds the existing task instead of running twice. Swarm runs always use the board.", W, "Work board", True, root="coordination"),
    _f("backend", "enum", "Which board", "Auto uses AgentSentinel's board when it answers (agents on the whole machine then share it) and ABP's own otherwise.", W, "Work board", "auto", root="coordination",
       choices=[["auto", "Auto - AgentSentinel if it answers, else ABP's own"], ["sentinel", "AgentSentinel only"], ["local", "ABP's own only"]]),
    _f("sentinel_url", "text", "AgentSentinel address", "Where AgentSentinel's API is. Blank uses its default address. The token is read from the AGENT_SENTINEL_TOKEN environment variable, never from this file.", W, "Work board", "", root="coordination", nullable=True, advanced=True),
    _f("lease_s", "int", "Task lease", "How long a task stays claimed without a sign of life before the board hands it to someone else. Working agents renew it every third of this.", W, "Work board", 120, root="coordination", min=5, max=3600, advanced=True, unit="seconds"),
    _f("file_lock_lease_s", "int", "File lock lease", "How long an edit lock lasts without being renewed.", W, "Work board", 60, root="coordination", min=5, max=3600, advanced=True, unit="seconds"),
    _f("swarm_workers", "int", "Workers per swarm step group", "How many workers pull steps from a swarm's board at once.", W, "Work board", 8, root="coordination", min=1, max=64, advanced=True),
    _f("stuck_watch", "bool", "Warn about stuck work", "Every minute or so, look at the work board and warn in the activity log (and on paired phones) about leases about to run out, tasks that failed after all their attempts, runnable tasks next to idle agents and locks held by vanished agents.", W, "Work board", True, root="coordination"),
    _f("stuck_watch_interval_s", "int", "Stuck-work check interval", "How often the work board is checked for stuck work.", W, "Work board", 60, root="coordination", min=5, max=3600, advanced=True, unit="seconds"),
    _f("stuck_alert_every_s", "int", "Repeat a stuck-work warning after", "The same stuck condition is reported at most this often.", W, "Work board", 1800, root="coordination", min=1, max=86400, advanced=True, unit="seconds"),
    # ------------------------------------------------------------------ models
    _f("models.enforce", "bool", "Enforce model limits", "Hold back a call that would cross a known per-minute or daily limit, and switch to a fallback when one is exhausted. Off keeps counting but never holds a call back.", M, "Limits", True),
    _f("models.max_wait_s", "int", "Longest wait for a limit to clear", "A call that would cross a per-minute limit waits up to this long instead of failing.", M, "Limits", 15, min=0, max=600, unit="seconds"),
    _f("models.timezone", "text", "Time zone for daily limits", "An IANA name such as America/New_York. Blank uses this computer's time zone.", M, "Limits", "", nullable=True),
    _f("models.limits", "map", "Your own limits per model", "What a provider really allows you, when ABP does not know it or has it wrong. One model per line; * matches any text. rpm / rpd: requests a minute / a day, tpm / tpd: tokens, concurrent: calls at once, scope: model or provider, reset: rolling, utc_midnight or pacific_midnight.", M, "Model limits", {}, columns=_LIMIT_COLUMNS, example="openrouter/*:free = rpm 20, rpd 1000"),
    _f("models.overrides", "map", "Corrections to what ABP knows about a model", "Figures that replace the model catalog's. One model per line: context, max_output, tool_call, vision, reasoning, free, price_input, price_output (dollars per million tokens), knowledge.", M, "Model limits", {}, columns=_OVERRIDE_COLUMNS, advanced=True, example="myprovider/my-model = context 32768, tool_call yes, vision no"),
    _f("context_windows", "map", "Context size per model", "How many tokens a model can hold, for a model ABP cannot look up. One per line; the start of a name is enough.", M, "Model limits", {}, columns="int", advanced=True, example="my-local-model = 32768"),
    _f("tool_call_modes", "map", "How a model calls tools", "native: the API's own tool calls. text: tools are described in the prompt, for a model or server without them. grammar: as text, with a strict reply format. One model per line; * is every model.", M, "Local and small models", {}, columns=("native", "text", "grammar"), example="modelmistress/qwen3 = text"),
    _f("small_model.enabled", "enum", "Small-model mode", "Sends a small model a short list of tools and a shorter prompt, so that more of its small window is left for the work.", M, "Local and small models", "auto", choices=[["auto", "Automatic - local models with a small window"], ["on", "Always on"], ["off", "Off"]]),
    _f("small_model.max_window", "int", "Small means at most", "Automatic mode treats a local model as small up to this context size.", M, "Local and small models", 32768, min=1024, max=2000000, unit="tokens", advanced=True),
    _f("small_model.tools", "list", "Tools a small model gets", "One tool name per line. Empty uses the core set: read, search, edit, write, run commands and tests.", M, "Local and small models", [], advanced=True),
    _f("small_model.compact_prompt", "bool", "Shorter prompt for small models", "Leave out the long optional parts: skills, the list of agents and code-navigation hints.", M, "Local and small models", True, advanced=True),
    _f("small_model.keep_tool_results", "int", "Tool results a small model keeps", "Older results are shortened once there are more than this.", M, "Local and small models", 3, min=0, max=100, advanced=True),
    _f("small_model.compact_at", "float", "Shorten a small model's conversation at", "The share of the context window that may fill before older messages are summarised.", M, "Local and small models", 0.6, min=0.1, max=0.95, advanced=True),
    _f("", "list", "Backup backends for every bot", "When a bot's own backend fails, these are tried in this order. One per line; empty means none. The Claude backends cannot be used here: a bot only uses Claude when you choose it for that bot.", M, "Automatic routing", ["opencode", "hermes_cli", "hermes_gateway"], root="backend_backup", columns=BACKUP_BACKENDS, applies="next message"),
    # ------------------------------------------------------------------ automatic routing
    _f("router.enabled", "bool", "Allow automatic model routing", "Let a bot whose model is set to \"auto\" actually use the model router to pick one. Off makes an \"auto\" bot fail with a clear error instead of picking anything.", M, "Automatic routing", True),
    _f("router.candidates", "list", "Models the router may pick from", "One \"provider/model\" per line. Blank uses every free model this app knows of (never an Anthropic model unless you list one here yourself).", M, "Automatic routing", []),
    _f("router.also", "list", "Also consider these models", "Extra \"provider/model\" candidates added to the automatic free-model list above. Only used when the list above is blank.", M, "Automatic routing", [], advanced=True),
    _f("router.auto_failover", "bool", "Automatic failover", "When a bot's model fails mid-turn, try more models from the router (beyond its own configured fallback model) before giving up.", M, "Automatic routing", False),
    _f("router.max_failover_hops", "int", "Failover attempts", "How many extra models to try, at most, when automatic failover is on.", M, "Automatic routing", 2, min=0, max=5, advanced=True),
    _f("router.allow_web_in_auto", "bool", "Let \"auto\" pick a browser-session model", "Off (default): \"auto\" never spends a logged-in chat session (Grok, Gemini, ...) - only you choosing \"web/...\" by name does. On lets the router pick one like any other model.", M, "Automatic routing", False, advanced=True),
    # ------------------------------------------------------------------ learning from past work
    _f("enabled", "bool", "Learn from past work", "Remember what each finished task needed, and which tools, skills and models worked for it.", R, "Learning from past work", True, root="memory_graph"),
    _f("semantic", "bool", "Find similar work by meaning", "Also match earlier tasks that say the same thing in other words. Uses the embedding model on this computer that memories use; without one, only shared words count.", R, "Learning from past work", False, root="memory_graph"),
    _f("codeintel", "bool", "Match by related code", "Also count earlier tasks that touched files connected to the ones named now.", R, "Learning from past work", True, root="memory_graph", advanced=True),
    _f("vault_fixes", "bool", "Remember how errors were fixed", "Link an error to the fix that worked, from the context vault.", R, "Learning from past work", True, root="memory_graph", advanced=True),
    _f("recall_k", "int", "Suggestions per question", "How many tools, skills and earlier tasks an agent is shown at most.", R, "Learning from past work", 5, root="memory_graph", min=1, max=50, advanced=True),
    _f("half_life_days", "float", "How fast old work fades", "After this many days an earlier task counts half as much.", R, "Learning from past work", 30.0, root="memory_graph", min=1, max=3650, unit="days", advanced=True),
    _f("max_episodes", "int", "Tasks to remember", "The oldest are forgotten beyond this many.", R, "Learning from past work", 5000, root="memory_graph", min=100, max=100000, advanced=True),
    # ------------------------------------------------------------------ voice and chat apps
    _f("stt.engine", "enum", "Understand voice messages", "Turn a voice message into text so the bot can answer it. A service or a local server needs the address, model and key below.", C, "Voice messages", "off", root="voice", choices=[["off", "Off"], ["openai_compatible", "A service or local server"], ["command", "My own program (config file)"]], applies="next message"),
    _f("stt.base_url", "text", "Speech service address", "Any server that speaks the OpenAI audio API, on this computer or online. Recordings are sent there.", C, "Voice messages", "https://api.groq.com/openai/v1", root="voice", applies="next message"),
    _f("stt.model", "text", "Speech model", "The name the service gives its speech-to-text model.", C, "Voice messages", "whisper-large-v3", root="voice", applies="next message"),
    _f("stt.api_key_env", "text", "Name of the speech key", "The environment variable that holds the key, never the key itself. Blank for a server without one.", C, "Voice messages", "GROQ_API_KEY", root="voice", applies="next message"),
    _f("stt.language", "text", "Spoken language", "A code such as en or de. Blank lets the model work it out.", C, "Voice messages", "", root="voice", applies="next message", advanced=True),
    _f("max_seconds", "int", "Longest voice message", "Longer ones are refused with a short explanation.", C, "Voice messages", 300, root="voice", min=5, max=7200, unit="seconds", applies="next message"),
    _f("reply_with_voice", "bool", "Answer voice with voice", "Send a spoken reply to a voice message. Needs a voice below.", C, "Spoken replies", False, root="voice", applies="next message"),
    _f("tts.engine", "enum", "Voice for replies", "The Windows voice is free and stays on this computer.", C, "Spoken replies", "off", root="voice", choices=[["off", "Off"], ["sapi", "Windows voice"], ["openai_compatible", "A service or local server"], ["command", "My own program (config file)"]], applies="next message"),
    _f("tts.voice", "text", "Voice name", "A voice of the service, or an installed Windows voice.", C, "Spoken replies", "alloy", root="voice", applies="next message"),
    _f("tts.base_url", "text", "Voice service address", "Any server that speaks the OpenAI audio API. The reply's text is sent there.", C, "Spoken replies", "https://api.openai.com/v1", root="voice", applies="next message"),
    _f("tts.model", "text", "Voice model", "The name the service gives its text-to-speech model.", C, "Spoken replies", "tts-1", root="voice", applies="next message"),
    _f("tts.api_key_env", "text", "Name of the voice key", "The environment variable that holds the key, never the key itself.", C, "Spoken replies", "OPENAI_API_KEY", root="voice", applies="next message"),
    _f("tts.format", "text", "Audio format", "What the service returns: opus, mp3, aac, flac or wav.", C, "Spoken replies", "opus", root="voice", applies="next message", advanced=True),
    _f("telegram", "bool", "Telegram", "Show the reply while it is being written, in one message that keeps updating. Off sends it when it is finished.", C, "Replies that appear while written", True, root="streaming", applies="next message"),
    _f("discord", "bool", "Discord", "Show the reply while it is being written, in one message that keeps updating. Off sends it when it is finished.", C, "Replies that appear while written", True, root="streaming", applies="next message"),
    _f("slack", "bool", "Slack", "Show the reply while it is being written, in one message that keeps updating. Off sends it when it is finished.", C, "Replies that appear while written", True, root="streaming", applies="next message"),
    _f("matrix", "bool", "Matrix", "Show the reply while it is being written, in one message that keeps updating. Off sends it when it is finished.", C, "Replies that appear while written", True, root="streaming", applies="next message"),
    _f("teams", "bool", "Teams", "Show the reply while it is being written, in one message that keeps updating. Off sends it when it is finished.", C, "Replies that appear while written", True, root="streaming", applies="next message"),
    _f("googlechat", "bool", "Google Chat", "Show the reply while it is being written, in one message that keeps updating. Off sends it when it is finished.", C, "Replies that appear while written", True, root="streaming", applies="next message"),
    _f("require_authentication", "bool", "Only trust verified senders", "Ignore mail whose sender could not be verified. A sender's address is easy to fake.", C, "E-mail, SMS and Signal", True, root="email", applies="next message", danger="Anyone who fakes an allowed address could then give the bot orders.", danger_value=False),
    _f("max_replies_per_hour", "int", "E-mail replies per hour", "Per sender, so two automatic mailboxes cannot answer each other forever.", C, "E-mail, SMS and Signal", 20, root="email", min=1, max=1000, applies="next message"),
    _f("poll_interval_s", "int", "Check e-mail every", "How often the inbox is read.", C, "E-mail, SMS and Signal", 30, root="email", min=5, max=86400, unit="seconds", applies="next start of the bot", advanced=True),
    _f("poll_interval_s", "float", "Check Signal every", "How often new Signal messages are fetched.", C, "E-mail, SMS and Signal", 2, root="signal", min=0.5, max=3600, unit="seconds", applies="next start of the bot", advanced=True),
    _f("public_url", "text", "Public address for SMS", "The exact address you entered at Twilio, if this server sits behind a proxy. Blank otherwise.", C, "E-mail, SMS and Signal", "", root="sms", applies="next message", advanced=True),
    _f("max_bytes", "int", "Largest canvas page", "The biggest page an agent may put on the canvas.", C, "Canvas and phone relay", 500000, root="canvas", min=10000, max=50000000, unit="bytes", applies="next page", advanced=True),
    _f("enabled", "bool", "Use a relay for phones", "When two devices cannot reach each other directly, pass their traffic through your own TURN server. Needs its addresses here and its password in the config file.", C, "Canvas and phone relay", False, root="turn", applies="next connection", advanced=True),
    _f("urls", "list", "Relay addresses", "One per line, for example turn:relay.example.com:3478.", C, "Canvas and phone relay", [], root="turn", applies="next connection", advanced=True),
    _f("ttl_s", "int", "Relay pass lasts", "How long the pass a device gets for the relay stays valid.", C, "Canvas and phone relay", 3600, root="turn", min=60, max=86400, unit="seconds", applies="next connection", advanced=True),
    # ------------------------------------------------------------------ upkeep
    _f("enabled", "bool", "Let ABP look after itself", "The checks, backups and repairs below.", U, "Checks and repairs", True, root="sentinel", applies="next check", danger="No daily backup, no damage check and no security check while this is off.", danger_value=False),
    _f("integrity.every_minutes", "int", "Check the database every", "Looks for damage and for a full disk.", U, "Checks and repairs", 60, root="sentinel", min=5, max=10080, unit="minutes", applies="next check", advanced=True),
    _f("integrity.auto_repair", "bool", "Repair a damaged database", "Rebuild it, save what can be read, or bring back the newest good backup. The damaged file is kept.", U, "Checks and repairs", True, root="sentinel", applies="next check"),
    _f("security.every_hours", "int", "Security check every", "Who can reach ABP, weak access tokens, open secret files, secrets in logs and changed program files.", U, "Checks and repairs", 6, root="sentinel", min=1, max=720, unit="hours", applies="next check", advanced=True),
    _f("security.auto_fix", "bool", "Fix simple security problems", "Close open file permissions and blank out secrets found in the log.", U, "Checks and repairs", True, root="sentinel", applies="next check"),
    _f("cve.enabled", "bool", "Look for known weaknesses", "Compare the installed packages with a public list of known security problems.", U, "Checks and repairs", True, root="sentinel", applies="next check"),
    _f("cve.every_hours", "int", "Look for them every", "How often the list is checked.", U, "Checks and repairs", 24, root="sentinel", min=1, max=720, unit="hours", applies="next check", advanced=True),
    _f("cve.include_checkout", "bool", "Include the source folder", "Also check the package lists of a source checkout, when there is one.", U, "Checks and repairs", True, root="sentinel", applies="next check", advanced=True),
    _f("cve.auto_fix", "bool", "Update weak packages by itself", "Install the fixed version, test that ABP still starts, and go back if it does not.", U, "Checks and repairs", False, root="sentinel", applies="next check", danger="ABP changes its own packages without asking first."),
    _f("bug_hunter.enabled", "bool", "Watch for new errors", "Tell you when an error is new, comes back, or suddenly happens often.", U, "Checks and repairs", True, root="sentinel", applies="next check"),
    _f("bug_hunter.kanban_instance_id", "int", "Put new errors on a bot's board", "The number of the bot whose board gets a card for each new error. Blank means none.", U, "Checks and repairs", None, root="sentinel", min=1, nullable=True, applies="next check", advanced=True),
    _f("watchdog.enabled", "bool", "Notice when ABP hangs", "Record what it was busy with, and restart it if something is there to do so.", U, "Checks and repairs", True, root="sentinel", applies="next start"),
    _f("watchdog.lag_warn_s", "float", "Report a pause longer than", "A shorter pause is not written down.", U, "Checks and repairs", 2.0, root="sentinel", min=0.1, max=600, unit="seconds", applies="next start", advanced=True),
    _f("watchdog.hang_after_s", "int", "Treat it as hung after", "No answer for this long.", U, "Checks and repairs", 180, root="sentinel", min=30, max=3600, unit="seconds", applies="next start", advanced=True),
    _f("watchdog.memory_limit_mb", "int", "Warn above this much memory", "How much memory ABP itself may use before you are told.", U, "Checks and repairs", 4096, root="sentinel", min=256, max=1048576, unit="MB", applies="next start", advanced=True),
    _f("backup.every_hours", "int", "Back up every", "The automatic backup on this computer. Bring one back on Storage, Recovery.", U, "Automatic backups", 24, root="sentinel", min=1, max=720, unit="hours", applies="next backup"),
    _f("backup.mirror_dir", "text", "Second place for backups", "A folder on another drive, a synced folder or a network drive that gets a copy of each one. It holds your keys and passwords too, so keep it private. Blank means none.", U, "Automatic backups", "", root="sentinel", applies="next backup"),
    _f("backup.keep_recent", "int", "Newest to keep", "Always keep this many of the newest.", U, "Automatic backups", 7, root="sentinel", min=1, max=1000, applies="next backup", advanced=True),
    _f("backup.keep_daily", "int", "Days to keep", "And one for each of this many days.", U, "Automatic backups", 14, root="sentinel", min=0, max=3650, applies="next backup", advanced=True),
    _f("backup.keep_weekly", "int", "Weeks to keep", "And one for each of this many weeks.", U, "Automatic backups", 8, root="sentinel", min=0, max=520, applies="next backup", advanced=True),
    _f("enabled", "bool", "Clean up old records", "Once a day, delete old measurements, job attempts and connection notes. Chats and the activity log are never touched.", U, "Clean-up", True, root="retention", applies="next clean-up"),
    _f("days", "int", "Keep records for", "Older ones are deleted.", U, "Clean-up", 90, root="retention", min=1, max=3650, unit="days", applies="next clean-up"),
    _f("checkpoints_days", "int", "Keep undo history for", "The saved states of a project folder, counted from its last one. 0 keeps them all.", U, "Clean-up", 30, root="retention", min=0, max=3650, unit="days", applies="next clean-up"),
    _f("bot_instances_backups_max_count", "int", "Copies of the bot list", "One is saved at every change to a bot; the oldest go beyond this many.", U, "Clean-up", 50, root="retention", min=1, max=10000, applies="next change to a bot", advanced=True),
    _f("auto_vacuum_every_days", "int", "Shrink the database every", "Give freed space back to the disk. ABP cannot save for a moment while it runs. 0 means never.", U, "Clean-up", 0, root="retention", min=0, max=365, unit="days", applies="next clean-up", advanced=True),
    _f("confirm_destructive", "bool", "Ask before risky chat commands", "A chat command that deletes or restarts something asks for a yes first.", U, "Everyday use", True, root="security", applies="next message", danger="Such a command then runs at once.", danger_value=False),
    _f("ui_automation_enabled", "bool", "Allow controlling Claude Desktop", "Let a bot work through the Claude Desktop window.", U, "Everyday use", True, root="features", applies="next message"),
    _f("verbose_telemetry", "bool", "Detailed measurements", "Record more about each request, for finding problems.", U, "Everyday use", True, root="features", applies="next message", advanced=True),
    _f("max_consecutive_failures", "int", "Stop a schedule after", "A scheduled command that fails this many times in a row is switched off, and you are told once.", U, "Everyday use", 5, root="scheduler", min=1, max=1000, unit="failures", applies="next run"),
    _f("", "bool", "Apply program changes while running", "Load a changed program file without a restart.", U, "Everyday use", True, root="hot_reload_enabled", applies="next change", advanced=True),
    _f("api", "int", "Claude API", "Give up on a reply after this long.", U, "Longest wait for a reply", 30, root="timeouts", min=5, max=86400, unit="seconds", applies="next message", advanced=True),
    _f("cli", "int", "Claude Code", "Give up on a reply after this long.", U, "Longest wait for a reply", 60, root="timeouts", min=5, max=86400, unit="seconds", applies="next message", advanced=True),
    _f("ui", "int", "Claude Desktop", "Give up on a reply after this long.", U, "Longest wait for a reply", 45, root="timeouts", min=5, max=86400, unit="seconds", applies="next message", advanced=True),
    _f("hermes_cli", "int", "Hermes", "Give up on a reply after this long.", U, "Longest wait for a reply", 300, root="timeouts", min=5, max=86400, unit="seconds", applies="next message", advanced=True),
    _f("hermes_gateway", "int", "Hermes gateway", "Give up on a reply after this long.", U, "Longest wait for a reply", 900, root="timeouts", min=5, max=86400, unit="seconds", applies="next message", advanced=True),
    _f("opencode", "int", "OpenCode", "Give up on a reply after this long.", U, "Longest wait for a reply", 600, root="timeouts", min=5, max=86400, unit="seconds", applies="next message", advanced=True),
    _f("openclaw", "int", "OpenClaw", "Give up on a reply after this long.", U, "Longest wait for a reply", 600, root="timeouts", min=5, max=86400, unit="seconds", applies="next message", advanced=True),
    _f("enabled", "bool", "Switch to local models when the cloud runs out", "Notice a used-up allowance and send new work to models on this computer until it is back.", U, "When a cloud provider runs out", True, root="capacity", applies="next task"),
    _f("mode", "enum", "Where work goes", "Automatic follows the allowances. The buttons on the Coordination page win over this.", U, "When a cloud provider runs out", "auto", root="capacity", choices=[["auto", "Automatic"], ["cloud-led", "Cloud first"], ["hybrid", "Only hard work to the cloud"], ["local-only", "This computer only"]], applies="next task"),
    _f("reroute_fixed_models", "bool", "Also move bots with a fixed cloud model", "They use a local model until the allowance is back, instead of failing.", U, "When a cloud provider runs out", True, root="capacity", applies="next message"),
    _f("local_providers", "list", "Local providers, in order", "One per line; the first that answers is used.", U, "When a cloud provider runs out", ["modelmistress", "ollama", "unsloth", "lmstudio", "llamacpp", "vllm"], root="capacity", applies="next task", advanced=True),
    _f("hybrid.cloud_classes", "list", "Work that stays in the cloud", "The kinds of task that still go to a cloud model while capacity is short.", U, "When a cloud provider runs out", ["hard_reasoning", "long_context"], root="capacity", applies="next task", advanced=True),
    _f("rate_limit_threshold", "int", "Short refusals before saving", "This many \"too many requests\" in a short time count as running out.", U, "When a cloud provider runs out", 3, root="capacity", min=1, max=604800, unit="refusals", applies="next task", advanced=True),
    _f("rate_limit_window_s", "int", "Counted within", "The time those refusals are counted in.", U, "When a cloud provider runs out", 300, root="capacity", min=1, max=604800, unit="seconds", applies="next task", advanced=True),
    _f("hybrid_hold_s", "int", "Save capacity for", "How long only hard work goes to the cloud after that.", U, "When a cloud provider runs out", 600, root="capacity", min=1, max=604800, unit="seconds", applies="next task", advanced=True),
    _f("long_retry_s", "int", "Used up when told to wait", "A longer wait than this counts as a used-up allowance.", U, "When a cloud provider runs out", 900, root="capacity", min=1, max=604800, unit="seconds", applies="next task", advanced=True),
    _f("cap_hold_s", "int", "Stay local for", "When the provider does not say when the allowance is back. Doubles each time.", U, "When a cloud provider runs out", 3600, root="capacity", min=1, max=604800, unit="seconds", applies="next task", advanced=True),
    _f("max_hold_s", "int", "Stay local for at most", "The longest such wait.", U, "When a cloud provider runs out", 21600, root="capacity", min=1, max=604800, unit="seconds", applies="next task", advanced=True),
    _f("probation_s", "int", "Return carefully for", "Only hard work goes to the cloud for this long after the wait.", U, "When a cloud provider runs out", 600, root="capacity", min=1, max=604800, unit="seconds", applies="next task", advanced=True),
]

FIELDS.sort(key=lambda f: [t["id"] for t in TABS].index(f["tab"]))      # each tab in one piece, whatever the order above
BY_ID: dict[str, dict] = {f["id"]: f for f in FIELDS}


def _path(field: dict) -> tuple[str, ...]:
    return (field["root"], *(field["key"].split(".") if field["key"] else ()))


# On the phone app's own settings screen (SettingsRepository.kt) as well as on the Agents page.
PHONE_SETTINGS = {("agent_control", "mode"), ("features", "ui_automation_enabled"), ("features", "verbose_telemetry"),
                  ("security", "confirm_destructive")}


def owner_only(path: Any) -> bool:
    """Whether a config path reaches an agent setting: one of the fields here, a part of one, or a branch that holds one.
    These are saved with the desktop's own token (POST /api/agent/config), so the general settings route must not be a way
    round that for a paired phone."""
    want = tuple(str(p) for p in path)
    if want[:1] == ("native_agent",):
        return True
    if want in PHONE_SETTINGS:
        return False
    return any(all(a == b for a, b in zip(want, _path(f))) for f in FIELDS)


def _lookup(tree: Any, path: tuple[str, ...]) -> Any:
    node = tree
    for part in path:
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


# ------------------------------------------------------------------- rules text
def rules_to_lines(rules: Any) -> list[str]:
    lines = []
    for r in rules or []:
        if isinstance(r, dict):
            line = f"{r.get('decision', '')} {r.get('tool', '')}".strip()
            if r.get("match"):
                line += f" {r['match']}"
            if r.get("note"):
                line += f"  # {r['note']}"
            lines.append(line)
    return lines


def lines_to_rules(lines: list[str]) -> list[dict]:
    out = []
    for raw in lines:
        text = str(raw).strip()
        if not text:
            continue
        note = ""
        if " # " in text:
            text, _, note = text.partition(" # ")
        parts = text.strip().split(None, 2)
        rule = {"decision": parts[0].lower() if parts else "", "tool": parts[1] if len(parts) > 1 else ""}
        if len(parts) > 2:
            rule["match"] = parts[2].strip()
        if note.strip():
            rule["note"] = note.strip()
        out.append(rule)
    return out


# ------------------------------------------------------------------- tables as lines
def _word(value: Any) -> str:
    return ("yes" if value else "no") if isinstance(value, bool) else str(value)


def map_to_lines(table: Any) -> list[str]:
    if not isinstance(table, dict):
        return []
    return [f"{name} = " + (", ".join(f"{k} {_word(v)}" for k, v in row.items()) if isinstance(row, dict) else _word(row)) for name, row in table.items()]


def _cell(kind: Any, text: str) -> Any:
    if isinstance(kind, tuple):
        if text.lower() not in kind:
            raise ValueError(f"{text!r} must be one of: {', '.join(kind)}")
        return text.lower()
    if kind == "bool":
        if text.lower() not in ("yes", "no", "true", "false", "on", "off"):
            raise ValueError(f"{text!r} must be yes or no")
        return text.lower() in ("yes", "true", "on")
    if kind in ("int", "float"):
        try:
            number = int(text.replace("_", "")) if kind == "int" else float(text)
        except ValueError:
            raise ValueError(f"{text!r} must be a {'whole ' if kind == 'int' else ''}number") from None
        if not 0 <= number < 1e12:                 # also refuses nan and inf
            raise ValueError(f"{text!r} must be 0 or more")
        return number
    return text


def lines_to_map(lines: list[str], columns: Any) -> dict:
    out: dict = {}
    for raw in lines:
        if not raw.strip():
            continue
        name, eq, rest = (part.strip() for part in raw.partition("="))
        if not (name and eq and rest):
            raise ValueError(f"{raw.strip()!r} must look like: name = value")
        if name in out:
            raise ValueError(f"{name} is listed twice")
        try:
            if not isinstance(columns, dict):
                out[name] = _cell(columns, rest)
                continue
            row: dict = {}
            for part in rest.split(","):
                key, _, value = part.strip().partition(" ")
                if key not in columns or not value.strip():
                    raise ValueError(f"{part.strip()!r} must be a word and its value; the words are {', '.join(columns)}")
                row[key] = _cell(columns[key], value.strip())
            out[name] = row
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}") from None
    return out


# ------------------------------------------------------------------- read
def current_values(cfg: dict) -> dict[str, Any]:
    """id -> the value in effect (the configured one, else the default). Rules come back as text lines."""
    values: dict[str, Any] = {}
    for f in FIELDS:
        raw = _lookup(cfg, _path(f))
        value = f["default"] if raw is None and not f["nullable"] else raw
        if f["type"] == "rules":
            value = rules_to_lines(raw)
        elif f["type"] == "list":
            value = [str(v) for v in (raw or [])]
        elif f["type"] == "map":
            value = map_to_lines(raw)
        elif f["type"] == "enum" and isinstance(raw, bool):       # `enabled: true` in the file
            value = "on" if raw else "off"
        values[f["id"]] = value
    return values


def configured_ids(cfg: dict) -> list[str]:
    """Ids whose key is explicitly present in the config (so the page can mark them as changed from the default)."""
    return [f["id"] for f in FIELDS if _lookup(cfg, _path(f)) is not None]


def describe() -> dict:
    fields = [{**f, "default": map_to_lines(f["default"])} if f["type"] == "map" else f for f in FIELDS]
    return {"tabs": TABS, "fields": fields, "yaml_only": YAML_ONLY}


# ------------------------------------------------------------------- write
def validate(changes: dict[str, Any]) -> tuple[dict[tuple[str, ...], Any], dict[str, str]]:
    """Check `changes` (id -> value). Returns (config edits by path, errors by id). Nothing is applied here."""
    edits: dict[tuple[str, ...], Any] = {}
    errors: dict[str, str] = {}
    for fid, value in (changes or {}).items():
        f = BY_ID.get(fid)
        if f is None:
            errors[fid] = "unknown setting"
            continue
        try:
            edits[_path(f)] = _coerce(f, value)
        except ValueError as exc:
            errors[fid] = str(exc)
    return edits, errors


def _coerce(f: dict, value: Any) -> Any:
    kind = f["type"]
    if value is None or (isinstance(value, str) and value == "" and f["nullable"]):
        if f["nullable"]:
            return None
        if kind == "text":
            return ""
        raise ValueError("a value is required")
    if kind == "bool":
        if not isinstance(value, bool):
            raise ValueError("must be on or off")
        return value
    if kind in ("int", "float"):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("must be a number")
        number = int(value) if kind == "int" else float(value)
        if kind == "int" and float(value) != number:
            raise ValueError("must be a whole number")
        if f["min"] is not None and number < f["min"]:
            raise ValueError(f"must be at least {f['min']:g}")
        if f["max"] is not None and number > f["max"]:
            raise ValueError(f"must be at most {f['max']:g}")
        return number
    if kind in ("text", "textarea"):
        if not isinstance(value, str):
            raise ValueError("must be text")
        if len(value) > 20000:
            raise ValueError("is too long (at most 20000 characters)")
        return value
    if kind == "enum":
        allowed = [c[0] for c in f["choices"]]
        if value not in allowed:
            raise ValueError("must be one of: " + ", ".join(repr(a) for a in allowed))
        return value
    if kind == "list":
        if isinstance(value, str):
            value = value.splitlines()
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError("must be a list of text lines")
        items = [v.strip() for v in value if v.strip()]
        if len(items) > 200 or any(len(v) > 500 for v in items):
            raise ValueError("is too long (at most 200 entries of 500 characters)")
        return [_cell(f["columns"], v) for v in items] if f["columns"] else items
    if kind == "map":
        if isinstance(value, dict):
            value = map_to_lines(value)
        if isinstance(value, str):
            value = value.splitlines()
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError("must be a list of text lines")
        if len(value) > 500 or any(len(v) > 500 for v in value):
            raise ValueError("is too long (at most 500 lines of 500 characters)")
        return lines_to_map(value, f["columns"])
    if kind == "rules":
        if isinstance(value, str):
            value = value.splitlines()
        if not isinstance(value, list):
            raise ValueError("must be a list of rule lines")
        rules = lines_to_rules([v if isinstance(v, str) else "" for v in value]) if all(isinstance(v, str) for v in value) else [dict(v) for v in value]
        problems = permissions.validate_rules(rules)
        if problems:
            raise ValueError("; ".join(problems))
        return rules
    raise ValueError(f"unsupported setting type {kind!r}")


def apply(changes: dict[str, Any], actor: str = "dashboard") -> tuple[dict[str, Any], dict[str, str]]:
    """Validate and save. Nothing is written unless every change is valid. Returns (values now in effect, errors)."""
    from bot.config import config

    edits, errors = validate(changes)
    if errors:
        return current_values(config.current), errors
    config.set_values(edits, actor=actor)
    return current_values(config.current), {}


def reset(ids: list[str], actor: str = "dashboard") -> dict[str, Any]:
    """Put settings back to their defaults (writes the default, so the file stays explicit and commented)."""
    from bot.config import config

    changes = {}
    for fid in ids:
        f = BY_ID.get(fid)
        if f is not None:
            changes[fid] = rules_to_lines(f["default"]) if f["type"] == "rules" else f["default"]
    edits, errors = validate(changes)
    if edits:
        config.set_values(edits, actor=actor)
    return current_values(config.current)
