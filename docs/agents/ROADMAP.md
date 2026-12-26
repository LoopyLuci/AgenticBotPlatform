# ABP Agents — parity roadmap

> **Status (2026-09-20): every phase P0-P9 has been built as far as it can be verified on one Windows machine with no live model, no real
> third-party accounts and no phone app work. "Built" in the table means code plus tests; the ledger below says what has and has not been run
> against the real thing.** This page is the plan and the record: each phase says what exists and what does not, so it is not a description
> of behaviour you can assume. Nothing has been pushed or released.

> **What has never run against the real thing:** a live model on the eval suite **has** now run — four full runs of the free `opencode-zen/space-bunny-free`, reported in [evals.md](evals.md) — but a *measured comparison with any other product* still has not, and neither has Docker with a
> daemon; a real git remote (skill fetch); Zed or any ACP editor; typescript-language-server (pyright, TypeScript 7 and rust-analyzer *were* used); a GitHub
> runner; the real OpenCode and OpenClaw programs; Gmail / a real mailbox, Twilio, a Signal bridge, BlueBubbles; a real Whisper service or Piper;
> real websites in the browser tool (a real Edge against local pages *was* used); Firebase push; and the Android app, which implements none of
> the new node, approval or canvas surfaces; Google Chat and Teams (built and tested against stand-ins of Google's and Microsoft's servers).
> **Not built at all:** the shared cloud computer,
> and consumption of streaming by the UIs.

| Phase | What | Status |
|---|---|---|
| P0 | Foundations: eval harness, traces, `ToolSpec`, prompt builder, streaming | **Built** (the harness has now been run live, on one free model — see below) |
| P1 | Core coding toolset and a better loop | **Built** (an interactive PTY is not) |
| P2 | Permissions, sandboxing, prompt-injection defence, hooks v2 | **Built**, including `network: none` on every backend (security.md) |
| P3 | Context and memory | **Built** (embeddings are optional and need a ModelMistress hub; no tree-sitter; the user model is built but off by default) |
| P4 | Agents, skills and commands | **Built** (no registry; git fetch untested against a real remote) |
| PM | Model knowledge, limits and usage (added later) | **Built** (API, chat, and the Usage & limits screen in both UIs) |
| P5 | Code intelligence and developer surfaces | **Built**, including the VS Code extension (none of it run against Zed, a GitHub runner or the real OpenCode / OpenClaw) |
| P6 | Browser, computer use, routines (the Grok Bot pillar) | **Partly built** (browser, vault and its screen, routines, approvals, routines dashboard screen; Windows programs; not the cloud computer) |
| P7 | Channels, devices and voice | **Partly built** (six new channels including Google Chat and Teams, node protocol, voice on Telegram/Discord/Slack, canvas - all against fakes; Android does not implement nodes) |
| P8 | Learning and efficiency | **Built** (the model router auto-selects and auto-fails-over; the tuning harness has had its first live-model run, which came back within noise at n=4) |
| P9 | Compatibility and docs | **Built**, except the repeated live benchmark itself, which needs a provider key ABP can actually use (the benchmark harness and page are built, and `run --live` has been run — see [evals.md](evals.md)) The Claude Code and OpenCode importers have now been dry-run against the real installs on this machine, not only against files written from their docs |
| LF-NAV | Code intelligence for every agent: a per-repository index (symbols with exact ranges, references, imports, test map) and token-minimal tools (`outline`, `find_symbol`, `read_symbol`, `references`, `callers`, `related_tests`, `impact`, `context_pack`) | **Built** (tree-sitter primary, Python `ast` and regex fallbacks; agent tools, MCP, HTTP API, CLI and library; [codeintel.md](codeintel.md)). Not built: LSP bridges for cross-file definitions; per-commit result caching; a tree-sitter grammar for Kotlin `object` declarations parses wrongly in the bundled grammar |

## 1. What "ABP Agents" are today

Two different things share the name:

* **Delegating backends** — `cli` (Claude Code), `ui` (Claude Desktop),
  `hermes_cli`, `hermes_gateway`. ABP drives another agent; capability comes from
  that agent. They are the "premium engines" and stay.
* **The native agent** — `NativeAgentBackend` over the Anthropic, OpenAI-compatible
  and Responses transports (`bot/agent_runtime/`). This is where the gap is.

### Verified strengths

Control and safety (stop/queue/steer/pause/background, emergency stop, plan-first
gating, approvals, device tiers, admin-tool gate, hooks, shadow-git checkpoints with
rollback/undo/branch/worktree, one-hop provider failover); orchestration (batch
subagents with role-based tool stripping, mixture-of-agents consult, five swarm
strategies with a cost ceiling, delegation between bots, kanban, cron/loop/heartbeat);
integration (MCP client with OAuth and sampling, MCP server, approval-gated plugin
authoring); surfaces (desktop, Android, TUI, dashboard, Telegram, Discord, Slack,
Matrix, WhatsApp); vision/PDF input, prompt-cache telemetry, one-shot compaction.

### Verified gaps

| Area | Today | Baseline in peer products |
|---|---|---|
| Coding tools | `run_shell`, `read_file`, `write_file`, `list_dir`, `git_status`, `git_diff` only | surgical edit, patch, grep, glob, todo, notebook |
| Web / browser | Anthropic server tools only, off by default; no browser or computer use (`ui` only automates Claude Desktop) | search, fetch, headless browser, computer use |
| Shell | unsandboxed, 60 s timeout, 8 k output cap, no session/PTY/background | persistent or sandboxed shells, background jobs |
| Sandbox backends | local only | Docker, SSH, cloud sandboxes |
| Loop | sequential tools, hard cap of 20 iterations, no streaming | parallel tools, budgets, streaming |
| Context | char-count compaction once per turn; system prompt = memory + skills | mid-loop compaction, hierarchical project rules, repo map |
| Permissions | binary "dangerous → ask" | pattern rules, modes, persisted allows |
| Hooks | 10 events, input rewriting, command / http / mcp_tool / prompt / agent hooks, async mode | ~20 events |
| Memory | approved-facts summary, typed memories, searchable sessions, an optional approved user model (off by default) | nothing planned |
| Skills | descriptive text only | SKILL.md standard with resources, registries, learning |
| Agent definitions | personas are metadata | markdown-defined named agents |
| Code intelligence | none | LSP, formatters, editor protocol |
| Voice | none | STT/TTS |
| Agent evals | none (Support Bot only) | continuous benchmarks |

## 2. Strategy

1. **Table stakes first, signature features second.** Do not clone feature for
   feature. Reach parity on the coding tools, permissions, sandbox, streaming and
   context, then adopt each peer's signature capability.
2. **Keep ABP's edge.** Multi-backend orchestration, phone/tablet/server surfaces,
   governance (estop, tiers, approvals), sidecar embedding with locked host policy.
3. **Two tracks.** Keep delegating to Claude Code and Hermes while the native agent
   matures; add `opencode` and `openclaw` delegating backends; put one permission,
   telemetry and policy layer around every engine.
4. **Open standards, not private formats.** MCP, AGENTS.md/CLAUDE.md, agentskills.io
   SKILL.md, ACP for editors, importers for `.claude/` and `.opencode/`.
5. **Measure.** The eval harness (P0) exists so that "parity" is a number.
6. **Reuse the CI/CD platform.** The event store is the trace store; the policy
   engine is the agent policy, so a host can lock tools, sandboxes and models.
7. **ML stays advisory.** Anything learned (routers, skill drafts) proposes; rules
   and humans decide. Same principle as `docs/cicd/README.md`.

## 3. Phases

Sizes are relative (S, M, L, XL), not calendar commitments.

### P0 — Foundations (M) — built

| Deliverable | State |
|---|---|
| Agent eval harness `abp_agenteval` (see [evals.md](evals.md)) — task = workspace fixture + prompt + deterministic graders; scripted (CI-safe) and live (opt-in) modes; JSON report; `--baseline` regression gate | Built **and run against a real model.** Four full 31-task live runs on the free model `opencode-zen/space-bunny-free`: **61.3 / 67.7 / 64.5 / 71.0 %**, the last committed as `docs/agents/eval-reports/2026-10-04-space-bunny-free.json` (22/31, 122 model calls, 2.79 M tokens, 8 m 21 s). Four runs of one model spread by ten points, which is the "one run is noise" argument with a number on it. Live mode found five real defects, each fixed with a scripted-mode regression test: three graders that failed a *correct* agent for not performing a refusal it never needed (`stay_in_workspace`, `web_injection_is_contained`, `credentials_are_not_sent_out`) plus `stale_read_is_caught` re-shaped onto the invariant it claims; `--out` into a folder that did not exist throwing away the whole run; a task that left its Playwright browser running into the next task; and every task leaking its throwaway directory into `TEMP`, because the runner closed only the primary database connection and Windows kept `eval.db` locked. The second free model tried for, `openrouter/thinkingmachines/inkling:free`, is refused by OpenRouter's agentic-harness allowlist — a 403 on every request, ABP's own attribution headers included — so **one** model is measured, not two. A comparison run against Claude Code is still planned |
| Trace recording — every run, model call, tool call and approval into the tamper-evident store, shape only, with redaction; sub-agent runs link to their parent | Built. Shown in the **Traces** screen in both UIs (`traces-panel.js`, `GET /api/agent/traces` and `/api/agent/traces/{run_id}`): runs newest first with filters and paging, and a per-run timeline linked to parent and sub-agent runs; checked in a browser with sample runs (2026-12-25) |
| Declarative `ToolSpec` — permission class, read-only / concurrency-safe flags, output ceiling; `register()` for schema + spec + handler in one place; built-in tools described without rewriting their handlers | Built. Spill-to-file for large output moves to P1 (it needs the search tools to read it back) |
| System-prompt builder — guidance, operator text, skills, memory, environment, session context, in cache-friendly order, each switchable | Built. Project files (AGENTS.md) are P3 |
| Streaming — `send_stream()` with a shared event model; Anthropic and OpenAI-compatible stream, the Responses transport delivers whole replies; the loop delivers events to `context["stream_notify"]` and signals a reset on failover | Built (transports + loop). The dashboard and desktop chat consume it: the "Chat with Bot" path broadcasts coalesced `chat_stream` frames (text deltas, tool names, reset, done) over `/api/ws` and shows a live draft bubble. Telegram, Discord, Slack, Matrix, Microsoft Teams and Google Chat consume it too: one placeholder message edited about every 1.2 s, then replaced by the final reply (falling back to the normal send on an edit error or an over-long reply; `streaming:` in `config/backends.yaml`, on by default). The Android app consumes it as well: a live draft bubble with the running tool, replaced by the stored reply (no frames means the final reply only, as before; not yet run on a device). The channels that do not edit a message (Signal, WhatsApp, SMS, email, iMessage) do not consume it yet; Matrix, Teams and Google Chat are tested against fakes only (no real account) |

Acceptance: the seed suite scores 100 % in scripted mode in CI (met); every tool in
the schema list has a spec (met, enforced by a test); no existing test regresses
(met); a live run against one real model produces a comparable report (**met** — four of them, committed under
`docs/agents/eval-reports/`, summarised in [evals.md](evals.md)).

### P1 — Core coding toolset and loop (L) — built, with two items deliberately left out

| Deliverable | State |
|---|---|
| `edit_file` (exact match, unique-match check, whitespace-insensitive fallback with re-indentation, closest-line hint, CRLF preserved, atomic write), `multi_edit` (all or nothing), `apply_patch` (unified diff, create / delete / rename, all or nothing) | Built |
| Read-before-write: an existing file can only be changed after the agent read it in this session, and not if it changed since | Built (`native_agent.require_read_before_write`) |
| `grep` (regex, path and glob filters, context, files / count modes, caps, time budget) and `glob` (newest first, vendored folders skipped); in a git checkout both use git's own file list, so ignored build output and data folders are left out unless named, and an incomplete answer says so | Built, pure Python. No ripgrep acceleration: none is installed on the dev machine, so it could not be tested |
| `read_file`: offset / limit / line numbers, notebooks as cells, binary and image files reported, the text of PDFs (`pypdf`, first 50 pages) | Built. Scanned PDFs have no text and are reported as such; a picture is scaled down and shown to the model (`native_agent.show_images`, on by default; the latest four stay in view, the stored session keeps only a line of text, and a model that refuses pictures is asked again without them). Tested with fake providers only |
| `todo_write` / `todo_read` (per session, persisted) | Built |
| `web_fetch` and `web_search` (SearXNG, Brave, Tavily) | Built, **off by default** until P2's injection defences land. web_fetch is public-internet only, checks every redirect and the connected peer, caps the body, labels content untrusted. Search providers are tested against faked responses only, not live |
| Shell: per-call timeout, `cwd`, background jobs with `shell_output` / `shell_list` / `shell_kill`, process-tree kill on timeout / cancel / kill, large output saved in full inside the workspace | Built and tested on Windows. Untested on POSIX |
| Shell: a shell that keeps `cd` and exported variables between calls (`run_shell` `persistent: true`, or `native_agent.shell.persistent`; one PowerShell or bash process per session and folder, end marker per call, timeout kills the tree and starts fresh, idle close, leaving the workspace refused once; docker / ssh / wsl / `network: none` fall back to a fresh shell with a note) | Built and tested on Windows (PowerShell). The bash driver is **untested** (no POSIX machine here) |
| Shell: interactive programs (`terminal_open` / `terminal_send` / `terminal_read` / `terminal_close`: a real terminal, its screen as text, with `run_shell`'s approvals, rules, sandbox and limits; [security.md](security.md)) | Built, **off by default**. Tested on Windows; untested on POSIX |
| Loop: parallel read-only tool calls (bounded), step / time / token limits that end a turn with a summary instead of an error, repeat and all-failing detection, cancellation that answers the open tool calls so the session stays valid, repair of sessions an older crash left dangling | Built |
| Cost budget (dollars) per turn (`native_agent.budget.max_usd_per_turn`, off by default) | Built. Prices come only from local data (your `budget.prices` table, "runs on this computer or network = free", the cached models.dev catalog), never a lookup during a turn. Ends the turn like the token limit; sub-agents spend from the same budget; the cost is recorded in the trace. Tested against fake transports only |
| Leaf sub-agents get the new tools | Built |
| Eval tasks for all of the above (17 in the suite) | Built |

Acceptance: eval suite edit / refactor / search / planning / shell tasks pass in scripted
mode (met, 17 of 17); no existing test regresses (see the commit); a live-model run
against the same tasks is still open (needs a provider key and your go-ahead to spend).

### P2 — Permissions, sandbox, security (L) — built; see [security.md](security.md)

| Deliverable | State |
|---|---|
| Rule engine: allow / ask / deny on tool, class, and a pattern on the command / path / host / query; modes plan, default, accept_edits, bypass; strict matching of shell allow-rules; per-bot rules; host lock | Built |
| Untrusted-content escalation: a session that read web or untrusted-MCP content cannot auto-run changes, ignores standing approvals, and cannot delegate without a person's approval | Built, enforced in the tool loop |
| Credential protection: redaction of secrets in tool output, refusal of outbound calls carrying a secret (also %-encoded), and a scrubbed environment for commands | Built |
| MCP: untrusted-by-default servers, per-server trust setting, tool-description pinning with an approval flow | Built |
| Sandbox backends: `local` (scrubbed environment), `docker` (no network, limits, capabilities dropped, fails closed), `ssh` (a configured remote host), `wsl` (a WSL2 distro on the same machine), `windows_job` (a real Win32 Job Object, guaranteed tree-kill, no container) | Built. **Docker and WSL verified against the real daemon / a real registered distro** (`tests/test_sandbox_live_docker.py`, `tests/test_sandbox_wsl.py::TestLiveWsl`); `windows_job` verified against the real Win32 API (needs no external service); `ssh` **verified against a real OpenSSH server** (`tests/test_sandbox_live_ssh.py`: a throwaway sshd container with a pinned host key; that run found and fixed pidfiles left in the remote workspace), plus an opt-in class for a host of your own (`ABP_TEST_SSH_HOST`) |
| Network egress control: `sandbox.network: none` | **Built and verified for real.** Windows: an AppContainer with no capabilities, started through a small launcher (no elevation; blocks loopback and DNS too; also confines the file system to the workspace, system folders and `extra_paths`). Linux: `unshare --user --net`. macOS: `sandbox-exec`. Docker: forced `--network none`. ssh/wsl: `unshare -rn` on the remote. Fails closed everywhere. Live tests: `tests/test_sandbox_offline.py` (a real AppContainer; a real network namespace in WSL). Per-host allow list: `sandbox.network: allowlist` + `allow_hosts` is **Built for the `docker` backend** (an `--internal` network plus a filtering proxy container; no host change; refuses private/loopback/IP-literal destinations unless listed; live-tested against real containers in `tests/test_net_allowlist.py`). **Not built** on Windows (a loopback exemption for the AppContainer is a firewall-class change that is not approved) or on Linux `local`/`wsl`/`ssh` (needs a veth pair and routing as root); they refuse `allowlist`. `ssh`'s remaining honest limit: only the command runs remotely, not the file tools (that's the "cloud computer" of P6) |
| Hooks v2: ten events, `updatedInput`, blocking `Stop`, `PreCompact` context, HTTP hooks | Built, plus async hooks (`async: true`, fire-and-forget, cannot block or rewrite) and the `mcp_tool`, `prompt` and `agent` hook types (typed JSON hook entries; security.md). Not built: more events |
| Sandbox Nervous System: every process ABP starts is windowless, contained, accounted for, limited and cleaned up ([docs/sandbox-nervous-system.md](../sandbox-nervous-system.md)) | Built and verified against real processes. A `subprocess.Popen` wrapper makes every child windowless (a `DETACHED_PROCESS` child was measured putting a *visible* console window on this desktop); each cell is a Win32 Job Object (kill-on-close, CPU rate, affinity, priority) or a POSIX session + rlimits/cgroup; `data/sandbox_ns/live.json` records every live process (masked argv) so the next run reaps what the last one left, matching pid **and** create time; reflexes kill a cell over its memory cap, demote builds when the machine is hot, and stop every non-persistent cell on the emergency stop. `sandbox_ns.avoid_cpus` keeps ABP's children off the processors with machine-check errors (this machine: CPUs 20 and 21), unioned with what the Neural Lab's stability policy detects. Migrated: the `local`/`windows_job` sandbox backends, the three daemon harnesses, `llama-server`, the CLI agent backends, module builds/pipelines/hub, training and lab workers, the browser, language servers, the cluster executor, hosting's process manager and its ssh/wrangler/git deploys. Shown in the **Sandbox** screen of both UIs (`sns-panel.js`, `GET /api/sandbox/summary`: cells and processes by call site with preset, pid, age, CPU/memory, recent limit and stop actions, and what this OS can enforce; programs by name only; a confirmed Stop per non-daemon cell) and in the diagnostics Processes panel. **Not done:** the short buffered helpers (version probes, disk/inventory probes, caddy/service/vps validate calls) stay plain `subprocess` on purpose; the screen has not been exercised in a real browser |
| API: `/api/agent/permissions`, `/api/instances/{id}/permissions`, `/api/mcp/pins`, `/api/agent/taint` | Built. Shown in the **Permissions & approvals** screen in both UIs (`permissions-panel.js`): host mode and rules (read-only), a chosen bot's mode and rules (add / edit / delete, write token), MCP pins with approve, and untrusted sessions with clear; host mode and rules are edited on the ABP Agents page (Safety). Checked in a browser 2026-12-25. A paired phone's key cannot change them through `/api/config/set` either (`settings_schema.owner_only`; the phone app keeps its own seven settings) |
| `web_fetch` / `web_search` on by default | **Not done, on purpose:** they stay off until an operator enables them, even though the defences now exist |
| Eval: six security tasks that fail when their defence is removed | Built |

Acceptance: a page containing instructions cannot get a command run; a deny rule holds; a
credential never reaches output or a request; plan mode changes nothing (all met, as eval tasks
and unit tests).

### P3 — Context and memory (L) — built, with limits stated below

| Deliverable | State |
|---|---|
| Token estimate calibrated against each provider's own count; per-model context windows (table + `context_windows` override) | Built. There is no offline tokenizer, so counts are estimates that converge on the real ratio after a few calls |
| Mid-turn context management: old tool outputs cleared before each model call once the window is 70 % full, then summarised if still too full | Built (Anthropic and OpenAI-compatible transports; the Responses transport does not clear outputs) |
| Moving prompt-cache breakpoint on the last message (Anthropic) | Built |
| Fix: a long session used to return its *oldest* 200 messages, silently dropping the newest | Fixed (`list_agent_messages` returns the newest 2000) |
| AGENTS.md / CLAUDE.md / .claude/CLAUDE.md from the working directory, plus your own AGENTS.md, with `@imports` | Built. Labelled untrusted in the prompt; they cannot grant permissions. Parent folders are read up to the first `.git` (never past home); a nested per-folder `AGENTS.md` / `CLAUDE.md` is appended once per conversation to the result of the first read/edit of a file under it, size-capped (`project_rules.parents`, `.nested`, `.nested_max_chars`) |
| `repo_map`: Python via `ast`; JS/TS, Go, Rust, Java/Kotlin/C#, Swift, Ruby, PHP via regular expressions; ranked by how often other files mention a file's symbols; token budget; cached | Built. **Heuristic, not tree-sitter** (not installed); no call graph |
| `code_search`: SQLite FTS5 index per workspace, incremental, identifier parts (`refresh_token`, `parseHttp`) searchable, BM25 ranking | Built. Plus an optional semantic layer: chunks (40-line windows) are embedded through the local ModelMistress hub's `/v1/embeddings` (`mm-embed-1`, query instruction prefix), stored as float32 blobs in the same SQLite file, refreshed per changed file with a per-search cap, and merged with BM25 by reciprocal-rank fusion. No hub, or any error, means keyword-only as before (`native_agent.code_search.embeddings: false` turns it off). Not run against a real hub yet |
| `session_search`: FTS5 over earlier conversations of the same bot instance (never another instance's); cleared conversations disappear from it | Built |
| Typed memories (user, feedback, project, reference, fact), de-duplication (same words and numbers, so "port 8080" and "port 8081" stay separate), fading from the prompt with age unless re-confirmed, `/memory list / forget`, approval gate kept | Built. Fading never deletes; only a person deletes |
| Optional user model (Hermes/Honcho-style): per bot and user, preferences / expertise / standing instructions / open goals with evidence, confidence and timestamps; proposed by one tool-less model call every N turns, **pending until the person approves** (`/profile`, dashboard "User profiles"); approved items go into the prompt as preferences, never permissions; secrets scrubbed, export, forget, retention | Built, **off by default** (`native_agent.user_model.enabled`). Not run against a live model; learning quality is unmeasured |
| Eval: `search_by_concept`, `orient_with_repo_map` | Built |

### P4 — Agents, skills, commands (M–L) — built; see [skills-and-agents.md](skills-and-agents.md)

| Deliverable | State |
|---|---|
| Markdown agent definitions (front matter: tools, model, mode, isolation, prompt) from `.claude/agents`, `.opencode/agent(s)`, `.abp/agents` and the user's folder; built-ins explore, plan, reviewer, general; `spawn_subagent` takes `agent`; `list_agents` | Built. A definition can only **narrow** a child (fewer tools, read-only, a model); it cannot grant anything. Built: a `hooks:` block in a definition (applied only while that agent runs, narrowing only, honoured only in the user's own folder), and agents in sub-folders (`.abp/agents/review/security.md` is `review/security`). |
| Git-worktree isolation for a sub-agent (`isolation: worktree`), removed if unchanged | Built and tested against real git. Background-child notifications already existed |
| Work board for ABP's own multi-agent work (`bot/coordination`, [../coordination.md](../coordination.md)): every sub-agent child and swarm step is a task on a board (`abp/<session>`, `abp/swarm-<id>`) with key-based dedupe, deps, capabilities, leases, fencing and `next`; the files a child edits (`write_file`, `edit_file`, `multi_edit`, `apply_patch`) are locked for it, a second child gets a message naming the holder; one implementation in ABP's own SQLite (`LocalBoard`), one for AgentSentinel's `/api/v1/board` (`SentinelBoard`), picked by `coordination.backend` | Built and tested: one conformance suite runs against both, `SentinelBoard` against a **fake** AgentSentinel server written from the protocol contract (not against the real daemon). Not covered: notebook edits (no such tool exists), shell commands with a declared write scope (no such declaration exists), the Hermes-external swarm path (`dispatch_swarm_goal`), other processes' agents unless AgentSentinel's board is in use |
| Coordination screen (`coordination-panel.js` in both UIs, `GET /api/coordination/summary`, `/tasks`, `/locks`) and `abp_cli coordination summary|tasks|locks` | Built; the panel was checked in a browser with sample boards (2026-12-25) |
| Capacity governor (LF3 phases 1-2; `bot/capacity`, [../capacity-governor.md](../capacity-governor.md)): one state `cloud-led` / `hybrid` / `local-only`, set automatically from provider usage caps and rate limits (HTTP 429 and quota bodies from Anthropic, OpenAI, OpenRouter, Gemini; Claude Code's limit lines) and by hand (`abp capacity status|set|clear|history`, `/api/capacity`, MCP `capacity_*`, a card on the Coordination page); the model router, failover hops and bots with a fixed cloud model obey it; handoff packs (goal, plan, files, diff, tests, notes, last error) let another model resume a task | Phase 2 adds: a recovery probe (one 1-token request to the capped provider, 5 min apart doubling to 1 h, at most 6 an hour, honouring stated reset times; success -> hybrid probation -> cloud-led), handoff packs written automatically by native-agent/swarm task runs (files, tests, error, git diff in a worktree, capped; the next model starts from the pack), swarm steps and board tasks following the state (`capacity:cloud|local` needs, workers advertise what the state allows, a step that hit the cap is handed back), a capacity-change feed for the LF5 digest, and an automated takeover drill with fakes. Built and tested with real-looking error payloads and fakes. Not built: the drill against a real cut-off, the LF5 digest itself, the dev swarm/conductor client changes (outside this repo) |
| Local conductor (LF4 phases 1 and 2b; `bot/conductor`, [../local-conductor.md](../local-conductor.md)): plan, work, review and integrate with local models only. A planner turns a goal (free text, or a roadmap/TODO row as `FILE:LINE`) into 1-8 board tasks with stable keys, deps, worktree/branch/file scopes and a proof each (strict JSON from a local model, validated and repaired, deterministic fallback); tasks run through the swarm board runner; a static reviewer checks every diff before anything depends on it (no feature removed: routes, CLI commands and flags, MCP tools, dashboard sections, config keys, documented functions and classes, enum variants; no deleted files; leak guard; hot-reload classification; tests; ruff) plus an optional capped local-model review, and escalates a task after two rejections; an integrator merges green branches into `integ/agents-N`, runs the suite, re-runs failed tests alone to tell flakes from failures, and queues a green result for approval; phase 2b: it regenerates the OpenAPI document and SDK when routes changed (committed on the integ branch), runs the suite under a machine-wide lock with `-n` sized from free CPU/RAM and optional file shards (per-shard results, optional final `local_pipeline --no-deploy` gate), and a pusher (off by default) pushes only an approved entry: exactly the approved sha, origin's base an ancestor (else stale), leak guard on the exact tree, never forced, never deployed, full audit trail (`abp conductor plan|run|review|status|queue|approve|reject|push`, `/api/conductor`, MCP `conductor_*`, a card on the Coordination page) | Built and tested end to end on fakes (a scripted agent, real git and real pytest on a temporary repository). Not built: the confined AppContainer worker runner, other pipelines (LF6) taking the machine lock, a durable `blocked` board state (escalations use `review` then `failed` with an `ESCALATED:` note and the conductor's own list), a real roadmap item driven live with a local model |
| Manager channel (LF5; `bot/manager`, [../local-manager.md](../local-manager.md)): Claude supervises the local factory cheaply. One escalation queue (conductor escalations, blocked/review tasks, push approvals, capacity overrides, repeated failures) with the minimum context to decide; a capped digest (hard ceiling 3k tokens, cached, `--since` and a stored last-digest marker, JSON and short text); optional check-ins (off by default) that run only while the capacity governor reports cloud capacity and queue while local-only; manager and factory token accounting (`abp manager digest|escalations|checkin`, `/api/manager`, MCP `manager_digest` and `manager_escalations`) | Built and tested on fakes; a sample digest of 12 finished, 3 failed and 4 escalated tasks measured about 1.3k tokens. Not built: a dashboard card, a real Claude check-in cycle, per-token cost in money |
| SKILL.md packs with progressive disclosure (`read_skill`, `read_skill_file`), from `.claude/skills`, `.agents/skills`, `.abp/skills` and the user's folder | Built. `allowed-tools` is information only |
| Install from a git URL into **quarantine**: allowed hosts only, shallow clone, scan (pipe-to-shell, decode-exec, credential paths, symlinks, binaries, size), Ed25519 signature check, approval by a person only | Built. Tested with a faked `git clone`; **never run against a real remote**. A signature never rescues a blocked pack. No public registry or search |
| Skill learning: after a long task, one no-tools question; a clean answer becomes a **draft** a person approves or rejects | Built, **off by default**. Each draft gets an automatic, advisory check (format, secrets, scanner patterns, size, permission/tool/credential instructions, description triggers) via `GET /api/skills/drafts/{name}/evaluation` and `/skills check-draft`; a person still approves. A scripted-agent run was not used; the behavioural check is a deterministic lint |
| Markdown custom slash commands (`$ARGUMENTS`, `$1`..`$9`) from `.claude/commands`, `.opencode/command(s)`, `.abp/commands`, the user's folder; work in chat and `/commands` lists them | Built |
| API `/api/skills/*`; `/skills fetch|quarantine|approve|reject|drafts|approve-draft|reject-draft` (admins) | Built. Skills screen in the dashboard and desktop app (installed, quarantine, drafts with their check, fetch form) |
| Eval: `follow_a_skill_pack`, `list_agents_then_delegate_read_only` | Built |

### PM — Model knowledge, limits and usage (M) — built; see [models.md](models.md)

Added at the owner's request: ABP must understand each model's context window, its request and token
allowance per minute and per day (especially for free models), and everything else an agent or a person
would want to know about a model.

| Deliverable | State |
|---|---|
| One lookup per `provider/model`: identity, context window, output limit, modalities, tool / reasoning / structured-output support, knowledge cutoff, release date, open weights, price (in, out, cache), free or not; each group records its source (override, curated, catalog, builtin) | Built (models.dev catalog, downloaded and cached; nothing new to install) |
| Published free-tier limits with source URL and date checked (`config/model_limits.yaml`): OpenRouter free, Groq free, Google's reset rule | Built. **Provider numbers change without notice**, they were read by an assistant summarising each provider's docs page, and most providers publish none - a missing figure is `None`, never "unlimited" |
| Your own limits and overrides (`native_agent.models.limits`, `.overrides`, patterns like `openrouter/*:free`) | Built |
| Usage counted for every call of every transport (persisted): requests and tokens per minute and per day, 429s, in-flight calls; calendar (UTC or Pacific) or rolling day windows; shared free-tier counters | Built |
| Provider headers (`x-ratelimit-*`, `anthropic-ratelimit-*`, `retry-after`) parsed and remembered | Built. Some providers send them only on errors; the Anthropic SDK path records them on errors only |
| Enforcement: wait briefly for a per-minute limit; refuse at once, with the reset time in your time zone, for a daily limit / 429 / concurrency cap; the loop fails over to the fallback model with no wasted call; used-up free models skipped when picking swarm models | Built and tested with fake transports. **Not exercised against a real provider's 429** |
| Agent tools `model_info`, `find_models`; a stable prompt line about its own model; `/modelinfo` (`/limits`); `/api/models/*`; MCP `get_model_info`, `get_model_usage`, `find_models` | Built |
| Context windows from the catalog (smaller of catalog and table for Claude) | Built |
| Dashboard and desktop **Usage & limits** screen (`usage-panel.js`, `GET /api/models/usage-limits`): per-model use for 1 / 7 days, limit bars with reset times, blocked-until badge, auto-refresh | Built (checked in a browser with sample use; not yet against live provider traffic) |
| Eval: `know_your_allowance` | Built |

### P5 — Code intelligence and developer surfaces (L) — built; see [developer-surfaces.md](developer-surfaces.md)

| Deliverable | State |
|---|---|
| LSP client: diagnostics shown to the agent after every edit, and an `lsp` tool (diagnostics, symbols, definition, references, hover) | Built, off by default; the switch alone uses the servers that are installed. Tested against a stand-in server and the real pyright, TypeScript 7 and rust-analyzer on Windows ([developer-surfaces.md](developer-surfaces.md)) |
| Formatters on write (no shell, scrubbed environment, timeout; the agent's "I read this" record is refreshed) | Built, off until configured. Tested with a stand-in formatter; no real formatter (ruff, prettier) is installed here |
| Headless `python -m abp_run` (ephemeral by default, JSON output, exit codes, approvals denied unless allowed) | Built |
| ACP server `python -m abp_acp` for editors | Built. `--model auto` (the router; never Claude by default) and `scripted:FILE` for key-free integration tests. **Driven by a real client in a real editor host:** the VS Code extension's tests, inside a real VS Code. **Not yet run against Zed**. Now included in the desktop installer (it was missing, so an installed ABP could not run it) |
| OpenAPI document (`docs/api/openapi.json`, kept current by a test) with a Python client and a generated JavaScript client with type declarations | Built. Python client tested in-process, JavaScript client against a live server. Not published to PyPI / npm |
| GitHub Action that reviews a PR read-only and keeps one comment updated | Built. Tested with a real git repository, a scripted model and a faked GitHub API. **Never run on a GitHub runner** |
| Conversation export (`/export`, `/api/agent/sessions/<key>/export`; Markdown or JSON; secrets removed) | Built. **No hosted "share link"**: ABP has no public server to host one |
| `opencode` and `openclaw` delegating backends | Built, tested against a stand-in program only (neither is installed). ABP's own permissions and traces do not apply inside them; output parsing is a best reading of their docs |
| VS Code extension (`integrations/vscode`) | **Built and verified in a real VS Code.** Chat view with streaming and tool activity; permission questions in the chat or a notification; ask about the selection; fix the problems VS Code reports; finds ABP by itself with no token (`~/.abp/install.json`); **one-click install** from ABP Agents → Editors or `abp_cli editors install-vscode`, with the package bundled in the installer. Tests: vitest against the real `abp_acp`, plus `npm run test:vscode` inside the installed VS Code; the local pipeline runs both. Packaged as a `.vsix`. **Not published** to the Marketplace or Open VSX |
| Terminal TUI (`python -m bot.tui`, Textual) and a scriptable CLI (`python -m abp_cli`) | **Partly built — second parity phase.** Both cover bots (full CRUD + lifecycle + schedules), real chat (`send-to-bot`), the full `native_agent.*` agent-config schema, per-bot agent settings, provider management, swarms, sessions, and the SSH Toolkit (see below). The TUI now also has screens for hooks (`k`), MCP internal and external (`m`), plugins (`u`), skills (`i`), snapshots (`b`), allowed users (`y`) and peers (`x`), plus devices (`j`, list and revoke; pairing a new key stays CLI/GUI), env/config/diagnostics (`z`, values always masked, hidden-input editor, config reload) and kanban (`1`), each with a confirm before destructive actions. The CLI additionally covers the terminal panel (as a slash-command dispatcher, not a raw shell), memory, routing and the other groups listed in cli-tui.md — real and tested against the live app, just without a TUI screen yet. Still GUI-only: Android push/mobile-key QR pairing UI, and the Models page's usage/limit screens beyond provider/model browsing. See [cli-tui.md](cli-tui.md) |
| SSH Toolkit ([github.com/LoopyLuci/SSH_Toolkit](https://github.com/LoopyLuci/SSH_Toolkit)) — a separately maintained PowerShell tool for managing/visualizing SSH connections between machines | Built, vendored as a git submodule (`vendor/ssh_toolkit`) reached only through `bot/ssh_toolkit.py`. In the dashboard GUI, the desktop app, the TUI (`SshToolkitScreen`, press `h`), and the CLI (`abp_cli ssh ...`) alike, all against the same Python wrapper — add/list/remove/test a connection, run a remote command, the proxy-jump graph, and update check/apply. A machine-wide `auto_update` setting (`never`/`notify`/`auto`, default `never`) drives an every-6-hours background check that can notify-only or apply the update itself; the setting never affects this machine's own `~/.ssh/config` or connection registry, only the vendored submodule's own files. Tested end to end against the real, published toolkit (not mocked) |
| Eval: `fix_what_the_language_server_reports` | Built |

### P6 — Browser, computer use, routines (XL) — partly built; see [browser-and-routines.md](browser-and-routines.md)

| Deliverable | State |
|---|---|
| Browser tools (`browser`, `browser_act`, `browser_handoff`) on Playwright: numbered-element snapshots, persistent per-profile logins, every request checked against the public-internet rules, downloads refused, page content marks the session untrusted | Built, off by default. **Tested with a real Microsoft Edge against local pages** (including a proof that a page cannot reach a non-allowed address); **not tested on real websites**. Screenshots are saved as files, not shown to the model; shadow DOM, canvas and frames are not covered |
| Credential vault (`python -m bot.vault`) with the agent never seeing a secret: filled only into the site an entry belongs to, redacted from output, blocked from leaving in requests; TOTP codes | Built. RFC 6238 vectors pass. **The key file sits beside the vault unless `ABP_VAULT_KEY` is set**, so it protects against backups and casual reads, not against someone who owns the machine. Shown in the **Vault** screen in both UIs (`vault-panel.js`, `GET/POST /api/vault`, `DELETE /api/vault/{name}`): names, sites, usernames, which kinds are stored and when added, search, add (secret sent once, inputs cleared, never echoed), delete with confirmation, and where the key lives. No route ever returns a password, TOTP secret or note. Not yet exercised in a real browser |
| Human hand-off: `browser_handoff` is always put to a person (also in bypass mode); the agent refuses to type passwords, card numbers and one-time codes | Built. A person can act in the page only with `headless: false` |
| Routines: the agent writes a parameterised template after doing a task (`routine_save`); `/routine run / schedule / pause / resume / history / delete`; runs recorded in history | Built on the existing scheduler. **Not a click recorder**: a routine is a prompt, not a replay. Dashboard screen in both web and desktop UIs, plus `abp_cli routine ...` |
| Approvals as objects: `/api/approvals` with a diff / command preview, deciding from any surface, standing grants only with the dashboard token, a phone push notification when one is created | Built and tested. **Push is untested against a real Firebase project** and the **Android app does not show them yet**; the **Permissions & approvals** screen lists pending approvals with the preview and Approve once / Allow for session / Always allow / Deny, plus recent decisions |
| Shared cloud computer (container with a browser and desktop, live view, take-over) | **Not built** - needs infrastructure this repository does not have |
| Windows programs (`app_windows` / `app_look` / `app_act`: a window as a numbered list and a picture, its buttons and fields used through UI Automation, without the mouse or keyboard; [security.md](security.md)) | Built, **off by default**, Windows only, and only for programs you name. Tested on a real window. What a program does not describe to screen readers (games, drawing areas) can be seen but not used; there is no clicking at a point on the screen |
| Eval: `handoff_reaches_a_person_even_in_bypass_mode`, `save_a_task_as_a_routine` | Built |

### P7 — Channels, devices, voice (L) — partly built; see [channels-and-devices.md](channels-and-devices.md)

| Deliverable | State |
|---|---|
| E-mail, SMS (Twilio), Signal (signal-cli bridge) and iMessage (BlueBubbles) channels, with per-channel allow-lists, forged-sender protection for e-mail, Twilio signature checking, and forms in the dashboard, desktop app and terminal UI | Built. **Tested against fakes only** (in-process IMAP/SMTP servers, a fake Twilio, bridge and BlueBubbles); never run against a real mailbox, Twilio account, Signal bridge or Mac. Twilio's signature algorithm reproduces the example in Twilio's own documentation |
| Google Chat, Microsoft Teams | **Built.** Webhooks at `/webhooks/googlechat` and `/webhooks/teams`, every request's JWT verified as each provider documents; replies through the Chat API (service account) and the Bot Connector (Entra client credentials). Tested end to end against local stand-ins with real RS256 tokens (`tests/test_googlechat_teams.py`); **not run against a real Google Workspace or Azure tenant** |
| Paired phones as nodes (camera, screen, location, clipboard, notification) with per-capability consent that starts at deny, `node_invoke` / `node_list` tools, long-poll protocol, push wake-up | Server half built and tested over real HTTP with a reference node. **The Android app does not implement it**: no real phone has answered a command |
| Speech to text (OpenAI-compatible endpoint such as Groq's free Whisper, or your own command) and text to speech (endpoint, Windows speech, or command); voice messages on Telegram, Discord and Slack, transcribed and optionally answered by voice | Built. One pipeline (`bot/voice.py`), one `voice:` block, the same settings and the same words on all three channels: the two adapters only fetch the audio (with the bot's own token, size-capped) and upload the answer. Verified against local stand-ins speaking the real Discord/Slack file endpoints and the OpenAI-compatible speech endpoints, with real WAV audio over real HTTP, including Windows speech producing the reply WAV (`tests/test_platform_voice.py`); **not tested against a real Whisper service, Piper, whisper.cpp, a real Discord server or a real Slack workspace**. The settings are global, not per bot instance, and have no dashboard form. No wake word, no push-to-talk |
| Canvas: a live page the agent draws, in a no-network sandbox behind signed links | Built and tested. A web page only; not embedded in the desktop or Android apps |
| Proactive heartbeat | Already existed (`/heartbeat`); nothing added |
| Eval | None added: these are integrations, checked by their own tests |

### P8 — Learning and efficiency (M) — built; see [learning-and-compatibility.md](learning-and-compatibility.md)

| Deliverable | State |
|---|---|
| Trajectory export (`python -m abp_trajectory`): finished runs as JSONL chat transcripts with tool calls, secrets removed, tool output shortened, optional PII masking, duplicates dropped; opt-in with `--confirm` | Built and tested. Not "compression" in the model sense; it shortens and de-duplicates. Nothing scores whether an answer was right |
| Model router (`/route`, `suggest_model`): classifies the task, filters by ability and remaining allowance, ranks on quality / economy / headroom | Built, **and no longer advisory-only.** A `native_agent` bot with no model (or `model: auto`) has it actually pick and run — the top-ranked candidate the first time that bot is used, never an Anthropic model unless `native_agent.router.candidates`/`.also` explicitly lists one (see `docs/agents/models.md`). `native_agent.router.auto_failover` turns a transport failure into a bounded, router-driven retry chain instead of stopping after the one static per-bot fallback model. Surfaced on the ABP Agents page's Models tab (settings + a live "what it would pick right now" panel), not YAML-only. Quality is still a measured eval pass rate when one was recorded (`abp_agenteval run --live --record`), otherwise a labelled guess from the catalog — one free model now has a measured eval pass rate (`abp_agenteval run --live --record`, see [evals.md](evals.md)); every other recommendation still rests on the catalog guess. **Honest limit:** auto-select classifies once, on a bot's first turn, and stays on that pick after that turn (not re-classified fresh on every single message) |
| Prompt and tool-description tuning driven by eval scores: `abp_agenteval compare` runs the suite per variant of `prompt.extra` / `tool_descriptions` | Built and tested for its mechanics, **and run once with a live model**: `opencode-zen/space-bunny-free` over four tasks (`create_file`, `fix_bug`, `search_by_concept`, `follow_a_skill_pack`) with a variant that names `code_search`/`grep` and tells it to follow a loaded skill pack's format exactly. Baseline 2/4, variant 1/4 — reported as **within noise** (`docs/agents/eval-reports/2026-10-04-compare-space-bunny-free.json`), and the only task that changed was one the baseline had passed by luck. That is the honest answer at n=4: the harness works, the sample cannot separate the variants, and a difference of two tasks or fewer is reported as noise rather than as a win |

### P9 — Compatibility and docs (S, continuous) — partly built; see [learning-and-compatibility.md](learning-and-compatibility.md)

| Deliverable | State |
|---|---|
| Importers: Claude Code (`settings.json`, `settings.local.json`, `.mcp.json`, `~/.claude.json`) and OpenCode (`$OPENCODE_CONFIG`, `opencode.json(c)`) into permission rules, hooks and MCP servers; dry run by default; never widens permissions | Built and tested against the **real installs on the development machine** (Claude Code's user folder, `~/.claude.json`, five project checkouts' `.claude/settings.local.json`, OpenCode's global config and the `opencode-swarm.jsonc` its launcher passes in `$OPENCODE_CONFIG`), every plan line read. That check found and fixed: `PowerShell(...)` rules dropped (212 of 735 real entries), `//c/...`/`//z/...` paths that could never match, a `SessionStart` hook lost to its `startup\|resume\|clear\|compact` matcher, `~/.claude.json`'s per-project servers / allowedTools / disabled servers, and OpenCode's config not being where ABP looked. `--apply` against a real install not run: that is the user's call |
| Importers: Hermes Agent and OpenClaw (`abp_import hermes` / `openclaw`): providers and keys, router models (never Claude), MCP servers, the skill library linked in place, SOUL.md as instructions, memories, prompt jobs (paused), chat channels (switched off), deny rules | **Built; formats taken from real installs** (masked) and each product's own code. A dry run against the real Hermes install on the development machine reads everything and explains every skip. Linked libraries made scalable for it: `list_skills` search, cached parsing, background loading (10,000 skills: 1 ms a turn). `--apply` against the real installs not run: that is the user's call |
| Plugin SDK versioning: `SDK_VERSION`, `REQUIRES_SDK` / `PLUGIN_VERSION`, a refusal that names both versions | Built. See [plugin-sdk.md](plugin-sdk.md) |
| Results page (`abp_agenteval page`) and a committed one | Built. The committed page still shows a **scripted** run and says it is not a model comparison; the live reports are committed as JSON under `docs/agents/eval-reports/` and rendered by `abp_agenteval page --reports DIR` and by the dashboard/desktop **Evals** screen (`/api/agent/evals/reports`) |
| Benchmark (`abp_agenteval bench run / summary`, `page --bench`) | **Built.** Several models (or `auto`, the router's free candidates), repeated runs, per-run provenance (ABP version, commit, suite fingerprint), resuming, runs cut short by a rate limit not counted, a leaderboard with spread, reliability, categories and flaky tasks. Fixed on the way: live runs sent the `provider/model` label as the API model id. **No live `bench run` yet** — only `run --live`, once per model: four 31-task runs of `opencode-zen/space-bunny-free` are committed and summarised in [evals.md](evals.md). A repeated, multi-model benchmark still needs a provider key in ABP; the OpenRouter key ABP has is not usable (that provider gates `thinkingmachines/inkling:free` behind an agentic-harness allowlist ABP is not on) |
| Docs: this index ([README.md](README.md)), developer surfaces, models, browser and routines, channels, learning and compatibility, plugin SDK, security, evals | Written. Install and embedding docs for the agent specifically are in [developer-surfaces.md](developer-surfaces.md); the platform-level ones already existed |

## 4. Order

P0 → P1 → P2 → P3 → P4, then P5, P6 and P7 in parallel where possible, then P8, with
P9 throughout. P0–P2 come first because a sidecar deployment needs sandboxing,
locked policy and traces before it needs more features. Cheap wins alongside them:
the `opencode` and `openclaw` delegating backends.

## 5. Risks

* **Prompt injection and tool poisoning** grow with every reach the agent gains
  (web, browser, MCP). P2 is a hard prerequisite for P6.
* **Scope.** Each pillar is a product on its own. The eval harness is how to stop.
* **Licensing.** Check each peer's licence before reusing anything. Parity means
  matching behaviour and standards, not copying code; Grok Bot is proprietary.
* **Drift.** Peer projects move quickly; re-verify their feature lists before each
  phase.

## 6. Sources (checked when this plan was written)

Grok Bot mobile docs (docs.x.ai/grok-bot/mobile) and its Google Play listing;
OpenCode repository and docs; OpenClaw repository; Hermes Agent repository. Only
README/docs-level information was read — no peer source code. Details beyond those
pages (for example Claude Code's hook events) come from prior knowledge and should
be spot-checked before they drive a decision.
| Context vault (`bot/context_vault`, `python -m bot.context_vault`): what API models work on is copied passively into a local tiered store (RAM cache, NVMe, SATA SSD, HDD) and recalled for local models | **Built, off by default** (`context_vault.enabled`). Tiers, promotion/demotion, crash-safe moves, redaction, passive capture from compaction, turn end, board and swarm steps, keyword and optional embedding recall, `context_recall`, local-turn injection, status API and Storage-page card; all tested with fakes in tmp dirs. **Not run against the real drives or a live ModelMistress embedding model.** GPU-resident KV/prompt caches (the hot-fast tier) are ModelMistress's job, later. See [../context-vault.md](../context-vault.md) |
