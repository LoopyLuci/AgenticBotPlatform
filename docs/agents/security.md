# Agent security: permissions, untrusted content, credentials, sandbox

The native agent can read files, change them, run commands and (when enabled) reach the
web and external tools. This page is how that power is controlled. Everything here lives in
`config/backends.yaml` under `native_agent`, and a host embedding ABP can lock it (see
[Host lock](#host-lock)). The design context is [ROADMAP.md](ROADMAP.md), phase P2.

## The order things are checked

For every tool call, in this order:

1. **Credential guard** - a network or external tool call whose arguments contain one of the
   server's secrets is refused.
2. **Permission rules and mode** - allow / ask / deny.
3. **Hooks** - a `PreToolUse` hook may deny, ask, or rewrite the input (a rewritten call goes
   back through step 2).
4. **Approval** - if a person has to approve, the call waits for them.
5. **Run** - in the [sandbox](#sandbox).
6. **Result** - credentials removed from the output, size capped (the full text is saved in
   the workspace), and the session marked if the output is untrusted.

## Permission rules

```yaml
native_agent:
  permissions:
    mode: default            # default | plan | accept_edits | bypass
    allow_bypass: false      # bypass is ignored unless the host turns this on
    locked: false
    rules:
      - {decision: allow, tool: run_shell, match: "git status*"}
      - {decision: allow, tool: run_shell, match: "python -m pytest*"}
      - {decision: deny,  tool: run_shell, match: "rm *"}
      - {decision: ask,   tool: "class:write", match: "config/**"}
      - {decision: allow, tool: web_fetch, match: "docs.python.org"}
```

A rule names a **tool** (`run_shell`), a **class** (`class:read`, `class:write`, `class:execute`,
`class:network`, `class:agent`, `class:config`, `class:admin`) or `*`, and optionally a **match**
on what the call touches: the command for `run_shell`, the path for file tools (`**` crosses
folders, `*` does not), the host for `web_fetch`, the query for `web_search`.

**Precedence:** a matching deny wins; then plan mode; then a matching ask; then a matching allow
(or accept-edits / bypass mode); otherwise the tool's own setting applies (anything that can
change something asks first).

**Shell commands are matched strictly.** An *allow* rule never matches a command that contains a
shell operator (`; | & < > `` ` `` $(` or a newline), so allowing `git status*` does not allow
`git status; rm -rf ~`. A *deny* rule matches any part of a compound command, so denying `rm *`
catches `ls; rm -rf /`.

**Modes:**

| Mode | Effect |
|---|---|
| `default` | rules apply; otherwise the normal approval prompts |
| `plan` | nothing that can change something may run; reads and the task list still work |
| `accept_edits` | edit tools (`edit_file`, `multi_edit`, `notebook_edit`, `apply_patch`, `write_file`) are allowed without asking; commands still ask |
| `bypass` | everything is allowed except admin tools and denied rules - only if `allow_bypass: true` |

Admin tools are never allowed by a rule or a mode; a person approves each one.

Per-bot rules and mode are stored on the bot instance (`PUT /api/instances/{id}/permissions`) and
add to the host rules. A run may also ask for a mode (`context["permission_mode"]`).

## Untrusted content

Text that comes from outside - a web page, a search result, an external MCP server - can contain
instructions aimed at the agent. The agent is told to treat it as data; this is the enforcement.
Once a session has read such content it is **marked**, and then:

* every "allow" for a tool that can change something becomes "ask", whatever the rule or mode;
* standing approvals ("always allow run_shell") are ignored, and an answer given now is never
  saved as a standing grant;
* the "unrestricted" device tier's automatic approval is suspended;
* delegating (`spawn_subagent`, ...) and reconfiguring need approval.

Read-only tools keep working, so research does not stall. The mark lasts for the session; a
person can clear it (`POST /api/agent/taint/clear`).

External MCP servers are untrusted unless you say otherwise:

```yaml
native_agent:
  mcp_trust:
    my-internal-server: trusted
```

**MCP tool pinning.** The first time an MCP tool is seen, a fingerprint of its description and
input schema is recorded. If either later changes, the tool is blocked - not offered, not
callable - until a person reviews and approves it (`GET /api/mcp/pins`, `POST
/api/mcp/pins/approve`). That is the defence against a server quietly rewriting a tool's
description to smuggle in instructions. Turn off with `mcp_pinning: false`.

## Credentials

* **Not in output.** Values of environment variables named like a credential (token, secret,
  password, api key, private key, ...) and any values injected into the sandbox are replaced in
  tool output by `[secret:NAME]` before the model or the transcript sees them.
* **Not in requests.** A network or external tool call whose arguments contain such a value
  (including percent-encoded inside a URL) is refused.
* **Not in the command's environment.** See below.

## Sandbox

```yaml
native_agent:
  sandbox:
    backend: local            # local | docker | ssh | wsl | windows_job
    network: allow            # allow | none - none takes every backend offline (below)
    network_none:
      extra_paths: []         # Windows: folders an offline command may read and run programs from
    env:
      mode: secrets           # secrets | minimal | inherit
      allow: []
      set: {}                 # NAME: value, or NAME: "${SERVER_ENV_VAR}"
    docker:
      image: python:3.11-slim
      network: none           # none | bridge (host is refused)
      # proxy_image: ""       # network: allowlist only
      memory: 1g
      cpus: "2"
      pids: 256
    ssh:
      host: ""                 # required
      port: 22
      user: ""
      identity_file: ""
      remote_workspace_root: ""  # required
      connect_timeout: 10
    wsl:
      distro: ""                # "" = the default distro
    windows_job:
      memory_mb: 0               # 0 = unlimited
      active_process_limit: 0    # 0 = unlimited
```

`run_shell` used to inherit the server's whole environment, API keys included. The default
`secrets` mode now removes credential-shaped variables; `minimal` keeps only harmless system
variables plus `allow`; `inherit` restores the old behaviour. `set` injects values (and registers
them for redaction).

`backend: docker` runs each command in a fresh container: the workspace mounted at `/workspace`,
no network by default, memory / cpu / process limits, all Linux capabilities dropped, no
privilege escalation. **It fails closed:** if Docker is missing or not running the command is
refused, never quietly run on the host. **Verified against a real, running Docker Desktop daemon**
(not only the stand-in `docker` program `tests/test_sandbox.py` uses): a real container runs the
command and its writes land back on the host workspace, `network: none` genuinely refuses an
outbound connection instead of only asking for one, the host's own environment secrets are not
visible inside the container, a timeout stops and removes the real container promptly, and a
missing image fails the command instead of quietly running it on the host
(`tests/test_sandbox_live_docker.py`, skipped automatically where no real daemon is reachable).

`backend: ssh` runs the command on a configured, already-trusted remote host (a host key already in
`known_hosts`, key-based auth only - this backend never handles a password) via the local `ssh`
client. Fails closed if `ssh` is missing, `sandbox.ssh.host` or `sandbox.ssh.remote_workspace_root`
isn't set, or the connection fails. **Verified against a real OpenSSH server**
(`tests/test_sandbox_live_ssh.py`, which builds a throwaway Alpine sshd container, pins its host
key in a private `known_hosts` and connects with a generated key; it runs wherever Docker is
available): the command runs as the configured user in the translated folder, exit codes come back,
a timeout kills the remote process as well as the local client, and an unknown host key refuses the
command. That run found that every command which finished normally left a `.abp-*.pid` file in the
remote workspace (and, for `wsl`, in the local one); the remote shell now removes it on exit.
`ABP_TEST_SSH_HOST` still points the older opt-in test at a host of your own.
**Honest limit:** only the *command* runs remotely -
`read_file`/`write_file` and the other file tools still operate on the local workspace, so local and
remote file state only stay in sync if something outside this backend keeps
`remote_workspace_root` in sync with the local workspace. Full remote file tools are roadmap P6's
"cloud computer," not this backend.

`backend: wsl` runs the command inside a WSL2 distro on the same machine via `wsl.exe`, translating
the workspace path onto the distro's default drive-automount path (`/mnt/<drive>/...`). Fails
closed if `wsl.exe` is missing. Verified against a real, registered WSL distro on the development
machine (`tests/test_sandbox_wsl.py::TestLiveWsl`, skipped where none is registered).

`backend: windows_job` runs locally, like `local`, but assigns the process to a real Win32 Job
Object (`bot/agent_runtime/win_job.py`, stdlib `ctypes` only) with kill-on-close set, so the whole
process tree is guaranteed to die when the command is stopped - stronger than the `taskkill /T /F`
tree-walk `local`/`docker` fall back to, which can lose a race against a process that forks quickly
or deliberately detaches. Windows-only; refused elsewhere. Verified for real (`CreateJobObject`,
`AssignProcessToJobObject`, `TerminateJobObject`) in `tests/test_sandbox_windows_job.py`, which
needs no external service and so is never skipped on Windows.

### Only listed hosts: `network: allowlist`

```yaml
native_agent:
  sandbox:
    backend: docker
    network: allowlist
    allow_hosts: ["pypi.org", "*.pythonhosted.org", "api.example.com:443"]
    allow_private_hosts: []     # names that may point at this computer or a private network
    docker: {proxy_image: ""}   # "" = docker.image; the proxy needs python3 in it
```

**Built for the `docker` backend only.** Every command gets a throwaway `--internal` Docker network, which has
**no route out at all**, and a small proxy container (`bot/agent_runtime/net_allowlist.py`, standard
library only, read-only, all capabilities dropped, 128 MB) that sits on that network and on the default
bridge. The command's container is on the internal network only, with `HTTP(S)_PROXY` pointing at the
proxy, so a program that ignores the proxy simply has no network. Both are removed when the command ends
or is killed. **Fail closed:** if the network or the proxy cannot start or does not report ready, the
command does not run. `docker.extra_args` that touch the network are refused. Nothing on the host is
changed: no firewall, route or DNS setting.

The proxy serves HTTP `CONNECT` (https and other tunnels) and plain `http://` absolute-form requests, and
refuses everything else.
- A host must match an entry exactly, or `*.domain` (any name below `domain`, not `domain` itself); an
  entry may end in `:port`, otherwise any port matches.
- The proxy resolves DNS itself and connects to the address it checked.
- An IP address is refused unless that exact address is listed.
- Loopback, private, link-local (cloud metadata included), reserved, CGNAT and multicast destinations are
  refused, **including a listed public name that points at one**, unless the host matches an
  `allow_private_hosts` entry (which also counts as allowed). This is what keeps a command from using the
  proxy to reach this computer's own services.
- Limits: 16 KB of request headers in 10 s, 64 simultaneous connections, 60 s idle, 10 min and 512 MB per
  connection.
- Every allow and deny is written to the agent trace (a `note`) and to the sandbox event ring
  (`net.allow` / `net.deny`).

Every other backend refuses `allowlist` with a clear error and never runs the command with the network:
- **Windows (`local`, `windows_job`): not built, on purpose.** The AppContainer has no network at all.
  Letting it reach a proxy on this computer needs a loopback exemption (`CheckNetIsolation`), which is a
  firewall-class change to the host that has not been approved. Use `docker`, or `network: none`.
- **Linux `local`, `wsl`, `ssh`: not built.** A network namespace whose only way out is a proxy needs a
  veth pair and routing (root) or a user-space network stack. `unshare --user --net` alone gives an empty
  namespace, which is `network: none`.

Tested in `tests/test_net_allowlist.py`: the matching and refusal rules and the proxy against local
servers, and (skipped without a Docker daemon and a local python image; nothing is pulled) real containers:
an allowed host reachable, an unlisted one and a listed-but-private one refused, and a direct connection
without the proxy failing.

### Offline commands: `network: none`

`network: none` cuts commands off from the network on every backend. Each backend uses the
strongest mechanism that needs no elevation, and all of them **fail closed**: if the host cannot
enforce it, the command is refused, never run online.

| Backend | How the network is removed |
|---|---|
| `local`, `windows_job` on Windows | An **AppContainer** with no capabilities (`bot/agent_runtime/appcontainer.py`). The kernel denies all network access, including loopback and DNS. |
| `local` on Linux | A new, empty network namespace (`unshare --user --net`). Some distros turn off unprivileged user namespaces; commands are then refused with the reason. |
| `local` on macOS | `sandbox-exec` with a profile that denies every network operation. |
| `docker` | `--network none`, whatever `docker.network` says. |
| `ssh`, `wsl` | The remote side runs the command under `unshare -rn`. If `unshare` is missing or refused there, the command fails before it starts. |

**Opt-in internet for one container.** `appcontainer.run(..., internet=True)` (the launcher's `--internet`) grants
only the well-known `internetClient` capability. The process can make outbound internet connections, while loopback and
the local network stay blocked, because there is no `privateNetworkClientServer` and no loopback exemption. The only user
is the confined Grok Factory worker, in its own container identity `ABP.Sandbox.CloudAgent` (`--profile`). That identity
is the only one granted a cloud CLI's sign-in file (`--write-file`, a grant on that one file). The offline container
`ABP.Sandbox.Offline`, which every local worker's shell uses, keeps no capabilities and cannot read the sign-in file.

**How the Windows path works.** Python cannot start a process in an AppContainer, so a small
launcher (the same file, run as a script) does it:
1. It creates the `ABP.Sandbox.Offline` profile once per user, and grants it access to the workspace.
2. It starts `cmd.exe /c <command>` inside the container, suspended.
3. It places the process in a kill-on-close Job Object, then lets it run.

Nothing the command starts can escape the job, so this closes the small race `windows_job`
documents. With `backend: windows_job`, its memory and process limits apply inside the container.

**On Windows the file system is confined too.** A container process can only open:
- the workspace;
- system folders;
- folders listed in `network_none.extra_paths`, which it can read and run programs from but not write.

Your user folder is out of reach, including `.ssh`, browser profiles and saved credentials. So is a
per-user Python or Node install, until you list it. This is deliberate: a network block that a
command could bypass by reading your saved tokens would not be worth much. Write an absolute
program path in quotes (`"<tools>\x.exe"`): cmd.exe's lookup of an unquoted absolute path can be
refused inside a container, while a quoted path or a `PATH` lookup works.

**Verified for real** (`tests/test_sandbox_offline.py`):
- On Windows, the same `curl` that reaches a loopback server online cannot reach it offline, and
  DNS fails.
- Files outside the workspace cannot be read, and extra paths are read-only.
- A timeout kills the contained tree.
- `windows_job` limits hold inside the container.
- A launcher failure refuses the command.
- Inside a real WSL distro, an offline command cannot open a socket.

**Still open.** With `network: allow` (the default), the `local` and `windows_job` backends
confine neither the network nor the file system beyond the file tools' workspace guard. There is no
per-host allow list either: a command is fully online or fully offline. Allowing a chosen host would
need a filtering proxy.

### A shell that keeps state: `persistent`

`run_shell` with `persistent: true` (or `native_agent.shell.persistent: true`, with `idle_minutes`,
default 30) keeps one PowerShell (Windows) or bash process per session and working folder, so `cd` and
exported variables carry over. It goes through the same approval and permission rules as any
`run_shell` call, and the process is started by the sandbox with the same scrubbed environment and the
same kill-on-close cell. Only `local` and `windows_job` with `network: allow` can host it; with
`docker`, `ssh`, `wsl` or `network: none` the call runs in a fresh shell and says so. A timeout kills
the whole tree and drops the shell (the next call says it started fresh). If a command leaves the
working folder, the next call is refused once and the shell is put back. Idle shells close, and all
close at shutdown. Default behaviour (a fresh shell per call) is unchanged.

### Interactive terminals: `terminal_open`, `terminal_send`, `terminal_read`, `terminal_close`

Off by default (`native_agent.terminal.enabled`, a switch on the Agents page; `idle_minutes`, default 30). They hold a
program that expects a person at a keyboard open in a real terminal (ConPTY on Windows, a pty elsewhere) and give the agent
its screen as text, so it can answer an installer, use a debugger or a REPL, or drive a full-screen program.

* Opening a terminal and typing into it ask for approval like `run_shell`. Reading and closing do not.
* The program starts in the same kill-on-close cell, with the same limits and scrubbed environment, as a `run_shell`
  command. On Windows it starts only after it has been put in its job object. `docker`, `ssh`, `wsl` and
  `network: none` / `allowlist` refuse a terminal; nothing is weakened to allow one.
* A rule about `run_shell` also covers these tools. Deny and ask rules are matched against each line being typed,
  including one typed in pieces. "Allow `git status*`" covers opening a terminal with that command, but not typing the text into a
  program; only "allow every command" covers typing, and only while the line is fully known. After arrow keys, Tab or a
  history key it is not, so a person is asked.
* A deny rule is a guard against mistakes, not a wall: a program can be told to do something in words no rule names. The
  approval and the sandbox are what hold. A hook whose matcher is `run_shell` does not see these tools; add
  `terminal_open` and `terminal_send` to it.


### Windows programs: `app_windows`, `app_look`, `app_act`

Off by default (`native_agent.apps.enabled` and `apps.allowed`, on the Agents page). They let an agent use the programs you
name: it sees a window as a numbered list (and a picture, if the model can look at one), and presses, fills in or scrolls to
one of the numbered things.

* It goes through UI Automation, the interface for screen readers. Your mouse and keyboard are not used, so an action cannot
  land in another program. A program may still bring its own window to the front in answer.
* Every `app_act` asks for approval, and the question names the program and the thing ("notepad.exe: press button "Save""). A
  permission rule matches that same text. Actions are in the audit log, without the text that was filled in.
* Never allowed, even if listed: terminals and code editors, browsers, chat apps and ABP's own window, password managers, and
  Windows' own tools. This goes by file name, so do not list a program you renamed.
* Password fields are not read and not filled in. A picture shows what the window shows, and it goes to the model in use.
* What a window shows is untrusted content: after a look, the conversation counts as having read untrusted content.
* Only the person at this computer and the designated admin bot can use it, and not under a sandbox that cannot hold a
  terminal (docker, ssh, wsl, or no network), because **a program is outside the sandbox**: one that can save files can save
  them anywhere you can. Programs that run as administrator are refused by Windows.

## Hooks

Ten events: `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `SessionStart`, `SessionEnd`,
`UserPromptSubmit`, `Stop`, `SubagentStop`, `PreCompact`, `Notification`. A hook is a local
command (JSON on stdin and stdout) or an `http(s)://` URL (JSON in a POST and in the reply).

* `PreToolUse` may return `{"decision": "deny"|"ask", "reason": ...}` or
  `{"updatedInput": {...}}` to replace the arguments. A rewritten call is judged again by the
  permission rules.
* `Stop` may return `{"decision": "block", "reason": ...}` to make the agent carry on (at most
  twice per turn).
* `PreCompact` may return `{"additionalContext": ...}` to add instructions for the history
  summary.

A hook that fails, times out or answers something odd is treated as having no opinion.

**Typed hooks.** A hook's command may be a JSON object instead:

    {"type": "command", "command": "...", "async": true}
    {"type": "http", "url": "https://..."}
    {"type": "mcp_tool", "server": "name", "tool": "check", "arguments": {}, "payload_arg": "event"}
    {"type": "prompt", "prompt": "Does this command delete data?", "model": "provider/model"}
    {"type": "agent", "agent": "reviewer", "prompt": "Is this change safe to run?"}

* `mcp_tool` calls a tool on a configured, connected MCP server (a pinned-and-blocked tool is not callable)
  with the event under `payload_arg`; the text it returns is read as a command hook's JSON.
* `prompt` asks a small model (`model`, or the `native_agent.mcp_sampling` model) and maps its answer
  (`{"decision": "allow"|"deny"|"ask", "reason": ...}`, or a plain yes / no) to a decision; on `Stop` a deny
  is a block. The event is given to the model as data, not as instructions.
* `agent` runs a read-only agent definition (`mode: plan`; anything else is refused) as a leaf sub-agent and
  maps its final verdict the same way. Its own tool calls do not start further agent hooks.
* Every typed hook takes `timeout` (seconds; default 30, agent 120, at most 300) and `fail`: `open` (default,
  the failure policy above) or `closed` (a failure or timeout denies).
* `async: true` runs the hook in the background: the turn never waits, it can neither block nor rewrite,
  its answer is only logged, at most 8 run at once (the rest are dropped with a log line), and the timeout
  still kills its whole process tree.
* A typed hook is checked when it is added (dashboard, `/hooks add`, the CLI, the MCP `add_hook` tool and the admin tool):
  it must be valid JSON with a known `type` and that type's required fields, `async` only on `command` and `http`,
  an `http`/`https` URL, a positive `timeout` and `fail` of `open` or `closed`. Anything else is refused with the reason.
* Hooks never widen permissions: a decision can only be allow (no effect), ask or deny/block, and a rewritten
  input is judged again by the permission rules. Hooks from an agent definition are narrowed further (no
  rewrite) and only run while that agent runs. All of it is operator configuration; an agent cannot add a hook.

## The Permissions & approvals screen

Both UIs have a **Permissions & approvals** screen (`permissions-panel.js`) over the routes above and `/api/approvals`:
pending approvals with a preview and Approve / Deny, the host's mode and rules (read-only: they live in the settings
file), a chosen bot's mode and rules (add, edit, delete with a confirmation), MCP pins with an approve button, and the
sessions that read untrusted content with a clear button. It adds no rules of its own: standing grants still need the
dashboard token, changes need the write token, and a locked host refuses rule edits.

## Host lock

A host that embeds ABP can fix the agent's permissions:

```yaml
native_agent:
  permissions:
    locked: true
    mode: default
    rules: [ {decision: deny, tool: "class:admin"} ]
```

With `locked: true` per-bot rules and modes are ignored, `PUT /api/instances/{id}/permissions`
answers `409 permissions_locked`, and a run can only make the mode stricter, never looser.

## What is and is not covered

Covered by tests: rule matching and precedence (including the shell-operator cases), modes,
untrusted-content escalation through the real tool loop, credential redaction and the outbound
guard, environment scrubbing (a command really cannot read a server secret), MCP pinning, hooks,
the API, and six eval tasks that fail when their defence is removed.

Not covered: a determined prompt injection that persuades a *person* to approve a harmful action
(the approval prompt shows the tool and its arguments, but people click through); reading files
outside the workspace with a locally-run shell command; secrets that do not have a
credential-shaped name; anything a real Docker daemon would do.
