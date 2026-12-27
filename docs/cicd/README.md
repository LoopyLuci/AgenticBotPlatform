# ABP CI/CD platform — design

> **Status: build steps 1-2 are done; the rest is design.** This page is the agreed
> plan. The table below and each section say what exists today and what does not,
> so nothing here should be read as a description of current behaviour unless it
> is marked **Built**. Settings for the planned features
> are specified in [configuration.md](configuration.md).

## What exists today

| Piece | State |
|---|---|
| Local pipeline (`scripts/local_pipeline.py`): pytest, Rust, Android, Docker checks; change-aware skipping; one-at-a-time lock; **self-healing flake recovery** (serial, settled, multi-attempt — see below); step timeouts | **Built** |
| Transactional release (`scripts/publish_release.py`, `scripts/release_guard.py`): pre-flight, lock healing, journal, rollback, `--resume`, gate before tagging, bundle smoke test, signed updates verified after upload | **Built** |
| Update signing, HTTPS-only pinned download URL | **Built** (`updater.rs`) |
| Diagnostics, crash reports, support bundle, Prometheus counters | **Built** (`bot/diagnostics.py`) |
| Process supervision with backoff, config/code hot reload with a denylist | **Built** |
| Telemetry event store (`abp_cicd`): append-only SQLite, hash chain, allow-listed schema with redaction, export, retention | **Built** (build step 1) |
| Release and pipeline runs recorded as traces (steps, timings, decisions, rollbacks, flaky re-runs) | **Built** (build step 1) |
| Control-plane API `/api/cicd/*` (summary, runs, run detail, explain, step stats, decisions, workers, events, SSE stream, chain check) | **Built** (build step 1) |
| CLI `python -m abp_cicd` (local or over HTTP, `--json` identical to the API) and the parity test between service, API and CLI | **Built** (build step 1) |
| Terminal dashboard (`python -m abp_cicd tui`, Textual) and the native desktop dashboard `ABP_CI-CD_GUI` (`python -m abp_cicd gui`, or double-click `scripts/ABP_CI-CD_GUI.pyw`; Tkinter), both built from the same panel definitions, with a parity test | **Built** (build step 2) |
| ML workers, update policy engine, A/B slots, standby instance | **Not built** — this document |

## Principles

1. **ML is advisory and never in the trust path.** A model may reorder work,
   predict durations, tune timeouts inside bounded ranges, classify failures
   and skip *optional* work. It can never skip a mandatory check, weaken a
   security gate, or approve an update. Deterministic rules sit underneath and
   take over whenever a model is missing, wrong or low-confidence.
2. **Rules first, statistics second, ML third.** Most of the available speed-up
   is deterministic (see *Speed* below); ML is layered on top once data exists.
3. **The data outlives everything.** Models are retrained, code is replaced;
   the event log, in open formats, is the durable asset.
4. **One API, many clients.** The GUI, TUI, CLI, MCP tools and a host's own
   tooling are all clients of the same control-plane API. None has private access.
5. **Measure guarantees, don't assert them.** Recovery time, data-loss window
   and model recall are numbers produced by tests and audit sampling.

No system can honestly promise "any bug or crash" or a 100-year lifespan. The
goal is bounded, detected, automatically-recovered failure, and components that
can be replaced without losing the data.

## Decisions (accepted, not yet shipped)

Recorded here rather than as ADRs, because the ADR convention in
[docs/adr](../adr/README.md) is for decisions that have shipped. Each becomes an
ADR when its feature lands.

| Decision | Choice | Why |
|---|---|---|
| Desktop client | **Native Python GUI**, named `ABP_CI-CD_GUI`, built on **Tkinter/ttk** (standard library) behind a thin drawing interface so the toolkit can be swapped | No install step, no large dependency, nothing to break on a server that only ever needs the TUI. Qt would give richer charts but adds a heavy, separately-licensed dependency; the interface boundary keeps that option open |
| Standby instance | **`warm` for sidecar installs, `off` for desktop installs** | A warm standby doubles resource use, which suits an unattended server and not a laptop. Both are operator-selectable |
| Update and standby policy for embedded installs | **Host-owned and locked by default** when ABP runs as a submodule or sidecar | The host application owns its own upgrade lifecycle; ABP must never change its own version or topology unless the host says so |

## Architecture

```
            ┌──────────────── control-plane API  /api/cicd/*  (OpenAPI, SSE) ────────────────┐
 clients:   │  ABP_CI-CD_GUI (Tkinter)   abp-cicd CLI   TUI (Textual)   MCP tools   host      │
            └───────────────┬───────────────────────────────────────────────────────────────┘
                            │
   pipeline engine ──► event store (SQLite WAL, append-only, versioned schema, JSONL/Parquet export)
   (steps, journal,        ▲                                  ▲
    rollback, resume)      │ heartbeats/decisions             │ metrics/traces (OpenTelemetry-shaped)
                    ML workers (supervised subprocesses, no network, resource-limited)
```

### Telemetry and data

- **Event-sourced, append-only.** Runs, steps, decisions, worker heartbeats,
  updates and failovers are events carrying a `schema_version`.
- **OpenTelemetry-shaped**: a trace per pipeline run, a span per step.
- **Allow-list schema**: a field is only recorded if the schema declares it, so
  a new field cannot leak a secret by accident. Existing redaction stays as a
  second layer. Local-only by default; export is opt-in.
- **Tamper-evident audit log** (each record includes the previous record's hash).
- **Every ML decision is recorded** with its inputs, output, confidence and the
  rule that would otherwise have applied.
- **Readers accept old schema versions indefinitely**; migrations are additive
  and covered by golden fixtures.

### Control-plane API and parity

Routes under `/api/cicd/`: `runs`, `runs/{id}`, `runs/{id}/explain`, `workers`,
`models`, `decisions`, `policy`, `snapshots`, `updates`, plus an SSE stream.
Auth reuses the existing dashboard token and device tiers (read-only, control,
admin). The OpenAPI document is the source of truth: the CLI is generated from
it, and a parity test enumerates every capability and **fails if the GUI or TUI
lacks one**. MCP tools wrap the same API so agents can answer "why did the
pipeline do that?" from data.

### ABP_CI-CD_GUI, CLI and TUI

- **GUI**: native Python (Tkinter), launched as `python -m abp_cicd gui`, `python -m abp_cicd.gui`
  or by double-clicking `scripts/ABP_CI-CD_GUI.pyw`. It reads through a transport (local store or HTTP),
  so it also works against a remote server. It is DPI-aware and fetches on a background thread.
- **CLI**: `abp-cicd status | runs | run <id> | workers | models | decisions |
  policy | snapshot | update`, with `--json` on every command.
- **TUI**: Textual, same panels, live via SSE.
- **Views (all three)**: pipeline Gantt with critical path; build-time trends
  with anomaly bands; cache hit rate; test-selection savings *and measured
  recall*; flake heatmap; failure classes over time; ML worker board (state,
  model version, confidence distribution, shadow vs champion); decision audit
  log; update and rollout timeline; snapshot gallery.
- **Screenshots and state snapshots** are captured at pipeline milestones (the
  app's own window via the debug port) and stored with the run, next to a state
  snapshot: code version, config, DB schema version, model versions.

## Speed: do this before any ML

| Measured bottleneck | Deterministic fix | ML layer, later |
|---|---|---|
| pytest ≈ 5 min for ~1600 tests | Coverage-based impact analysis (test-to-file map), then `pytest-xdist` after fixing shared ports and temp DB | Rank tests by predicted failure for a diff |
| Repeated `cargo tauri build` | Content-addressed step cache keyed by input hashes; `sccache`; Gradle build cache | Predict which steps a diff invalidates |
| Static timeouts | Set from measured P95/P99 per step | Duration and memory prediction |
| Hand-written lock/network error markers | Keep as fallback | Learned log classifier mapped to healing actions |

## ML workers

Each is a supervised subprocess with a heartbeat and a state machine
(`idle → training → serving → degraded → failed`), no network access and
resource limits.

| Worker | Job | Method | Guard |
|---|---|---|---|
| Failure classifier | Log → error class → healing action | TF-IDF + centroid (same stack as the Support Bot), Drain-style log templating | Low confidence → rule markers decide |
| Flake detector | Tests that fail then pass | Beta-Bernoulli posterior per test | Labels only; never hides a failure |
| Test selector | Order/propose a subset | Coverage map, then gradient-boosted ranking | Advisory; full run at a sampled rate and before every release |
| Duration/resource predictor | ETAs, adaptive timeouts | Quantile regression | Bounded to 0.5×–3× the static value |
| Anomaly detector | Drift in time, size, memory, failure rate | Robust z-score, EWMA, change-point | Alerts only |
| Release risk scorer | Rate a candidate release | Logistic regression / GBDT with contributions | May add checks, never remove one |
| Update health analyst | Judge a canary against a baseline | Statistical comparison | May trigger rollback; cannot approve alone |

**Lifecycle:** models are versioned, hashed, signed and registered with their
training range and metrics. New models run in **shadow mode**, then
champion/challenger, after replay against historical runs. Drift detection
watches live behaviour and a bad model rolls back automatically. Formats are
JSON/ONNX/safetensors — **never pickle**. A single setting turns all ML off and
the pipeline keeps working.

**Audit sampling** is what keeps the models honest: a random percentage of runs
ignore the model and run everything, which measures what it would have missed.

## Updates

Modes, channels, schedules and pinning are specified in
[configuration.md](configuration.md). The mechanism:

1. **A/B slots.** The new version installs into the inactive slot, migrations
   run against a *copy* of the data, a smoke test boots it, and only then is it
   swapped in atomically. The previous slot is kept.
2. **Expand-then-contract migrations**, so the previous version can still read
   the data and rollback is always possible.
3. **Automatic rollback** if the post-update health check fails.
4. **Security**: signature required (as today), HTTPS-only pinned URLs and size
   caps (as today); to add — provenance, an SBOM, dependency hash-pinning
   (`--require-hashes`), reproducible builds.
5. **Host control** for embedded installs: see *Embedded installs* below.

## Failover and self-healing

- **Guardian**: a tiny, dependency-free process owns the public port and
  supervises two instances; it health-probes both, drains connections and swaps
  the upstream atomically. It is deliberately small so it almost never changes.
- **Last-known-good (LKG)** = code version + config + DB snapshot + model
  versions that passed the health SLO for a soak period.
- **Crash loop**: more than *k* restarts in *t* seconds swaps to LKG,
  quarantines the bad version and reports it.
- **State**: SQLite has one writer, so the standby holds a read-only copy kept
  fresh by WAL shipping or the SQLite backup API. On failover it takes a lease
  with a fencing token, which prevents split-brain. **Recovery-point objective is
  seconds, not zero.**
- **Standby level**: `off`, `warm` (started, idle), `hot` (replicating).
- **Atomic writes everywhere** (temp file → fsync → rename), audited across the
  codebase. Config, skills, models and UI assets hot-reload with validation and
  fall back to the last good version. Core code changes go through a blue/green
  swap, not in-process reload (the existing hot-reload denylist exists for a reason).
- **Fault injection** (kill -9 at random points, disk full, corrupt DB, clock
  jump, partition, OOM) runs as a regular test and reports recovery time and
  data-loss window.

### Local pipeline: self-healing flake recovery (`scripts/local_pipeline.py`)

A push runs the full pipeline, which **stops the running instance, rebuilds and restarts it** — so the box
is heavily loaded exactly while pytest runs. Timing/concurrency tests can lose under that load. The pipeline
distinguishes a flake from a real failure instead of aborting the deploy on the first lost race:

- The first `pytest` run is parallel (xdist). If ≤ `FLAKY_RERUN_LIMIT` (10) tests fail/error, the failing
  **subset** is re-run **serially** (no xdist load), up to `FLAKY_RERUN_ATTEMPTS` (default **3**) times, with
  the machine **settled between attempts**: `_settle()` waits out high CPU (bounded) then a growing backoff.
- A test that passes on **any** attempt is reported as **flaky** (journalled, never silently hidden); only
  tests that fail **every** attempt are a real failure and block the push.
- Tunable without code changes: `ABP_PIPELINE_FLAKY_ATTEMPTS`, `ABP_PIPELINE_FLAKY_SETTLE_S`,
  `ABP_PIPELINE_PYTEST_TIMEOUT_MIN`. More than `FLAKY_RERUN_LIMIT` failures, or any collection error, is a
  regression and is never re-run.

The tests run **under one lock for the whole machine** (`shards.machine_lock`), the same one the local conductor's integrator
takes, so two suites never compete for the CPU. The pipeline waits up to 30 minutes for another run and says which one it is
waiting for; then the `python` gate fails with "the machine is busy". `ABP_PIPELINE_SUITE_LOCK_WAIT_S` changes the wait (seconds), `0`
runs without the lock. A lock left by a run that died is replaced.

Diagnostics written to `logs/local_pipeline/`:

- `*-startup diagnostics` (journalled + printed): git HEAD + dirty flag, interpreter, platform, free disk,
  CPU/mem, which inference ports (11434/32301/8888) are up — so a run that behaves differently is explainable.
- `<ts>-flaky.json`: attempt-by-attempt resolution of every re-run test, with a machine snapshot per attempt.
- `<ts>-crash-*.txt`: an unexpected exception **in a check itself** (not a test it ran) is caught by `_timed`,
  dumped with its traceback + snapshot, and reported as a clean failure; a top-level handler in
  `_run_pipeline` does the same for the whole body. The pipeline never aborts with a bare stack dump.

> **Handover note:** if a push fails the `python` gate on a test that passes when you run it alone, it is a
> flake the settle/backoff should absorb — widen `ABP_PIPELINE_FLAKY_ATTEMPTS`/`_SETTLE_S` or quiet the box;
> do **not** weaken a real assertion to get a green push. Environment-coupled tests (a test that assumes a
> local server is **off**) should be made backend-agnostic instead — see `test_ai_run_reaches_the_real_inference_route`.

### Test selection and capped workers (Local Factory LF6)

The pipeline no longer runs the whole suite on every push. `bot/conductor/testselect.py` picks the tests a change
can affect, and the pipeline runs only those, unless the selector is unsure or a deploy follows.

How tests are picked for the changed files (the push range):

- **Import graph.** Every `.py` file under `bot/`, `scripts/`, `tests/`, `abp_*/` and the repo root is parsed with
  `ast`. No import is executed. A test is selected when it imports a changed module, at most `MAX_DEPTH` (3) imports
  away, parent packages included. String literals that name a module (`"bot.x.y"`) or a script (`"release_guard.py"`)
  count as imports. The walk does not pass through an aggregator, meaning a file that imports more than `HUB_DEPS`
  (20) others, such as `bot/hotreload.py` or the dashboard app. ABP's full import closure reaches nearly every
  test, so this cut-off is deliberate.
- **Coverage.** When `.coverage` has per-test contexts (`pytest --cov-context=test`), the tests that executed a
  changed file are added. Coverage only adds tests and never removes one.
- **Non-Python files** select the tests that name their path or (distinctive) file name, plus the direct importers
  of the modules that name it. Docs, images and Rust/Kotlin sources that no test names select nothing, because the
  Rust, Android and native gates own those files.

**The whole suite runs instead when:**

- this run deploys (`push == deploy`): every deploy is preceded by the full suite with the coverage floor. When
  the selection is small, the selected tests run first as a quick gate that fails fast
  (`ABP_PIPELINE_QUICK_GATE=0` turns that off);
- test infrastructure changed: any `conftest.py`, `pytest.ini`, `pyproject.toml`, `setup.cfg`, `requirements*`,
  `tests/fixtures/`, `tests/data/` or `config/`;
- a file type the selector does not understand changed and no test names it, or a Python file outside the indexed
  roots, or a root-level file;
- the change set is unknown, or the selection would be more than 60% of the test files anyway;
- the selector itself crashes (the gate never shrinks because of a bug);
- it is due on the schedule: after `ABP_TESTSELECT_FULL_EVERY_RUNS` selected runs (default 10) or
  `ABP_TESTSELECT_FULL_EVERY_HOURS` (default 24), or when there is no passing full run on record yet. The state is
  kept in `logs/local_pipeline/testselect_state.json`, and only a full run that passed resets it;
- `ABP_PIPELINE_TEST_SELECT=0` is set.

**Reporting.** The run prints the selection (`N of M test files selected`), lists each test with the changed file
that selected it, and gives the reason for any full run. It journals a `test_selection` decision and writes
`logs/local_pipeline/<ts>-testselect.json`. A selected run skips the coverage floor, because a subset can never
meet it.

**Workers.** `-n auto` (every core) is gone. The CPU has had machine-check crashes under long all-core load. The
suite gets at most half the logical CPUs, capped at 4 (the Factory's `conductor.max_workers` and default suite
command too); `ABP_PYTEST_MAX_WORKERS` overrides this, and 0 means serial.
A selection of 3 files or fewer runs serially, and a larger one gets about one worker per 3 files.

Factory workers use the same selector. The conductor's integrator runs codeintel's `impact` tests together with
`testselect`'s selection before its full suite, and `python -m bot.conductor.testselect [--run]` prints (or runs)
the selection for the working tree against `origin/main`.

### Build and test caches (Local Factory LF8)

`bot/conductor/buildcache.py` lets the pipeline and Factory workers reuse results instead of redoing them. It is
backed by CacheIt (the `cacheit` module's hub, through `bot/conductor/cache.py`). When the hub is not running,
every lookup is a miss and the work simply runs.

- **Test results, per test file.** A file's key hashes the file and every Python file it reaches through
  `testselect`'s import graph, walked to the end with no depth limit. It also hashes an environment part: the
  interpreter, its platform and every installed distribution with its version; every other file git sees in the
  checkout (tracked or untracked, not ignored) that is not an indexed `.py` file, so `conftest.py`, the lock files,
  `config/`, data, and Python outside the indexed roots all count; and the `ABP_*`, `PYTEST*` and `PYTHON*`
  environment. A file whose exact key already passed is not run again. Only passes are stored. A failing run
  stores nothing, and a file with a flaky test is never recorded. A command that deselects tests (`-k`, `-m`,
  `--lf`, a `::` id) is never cached per file.
- **Wheels.** `wheelhouse(lock)` builds wheels for a lock file once per (lock content, interpreter). It keeps
  each wheel content-addressed in CacheIt, plus a manifest, so an empty folder refills without pip.
- **Worker venvs** (off by default). A target repository without its own `.venv` gets one venv per (requirements,
  interpreter), installed offline from the wheelhouse and shared by its workers' tests and proofs. Turning this on
  installs that repository's requirements on the host.
- **cargo/maturin.** `cargo_env(crate)` gives a `CARGO_TARGET_DIR` per exact crate content and `rustc -vV`.
  Content, not mtimes: cargo's own freshness check uses mtimes, so a target folder shared between worktrees with
  different sources could be reused wrongly. The 6 most recently used folders are kept.

**A cache never hides a failure.**

- Every deploy runs the whole suite with **no lookups at all**. Lookups happen only on a selected, non-deploy
  pipeline run and in the conductor's integrator. A clean full run still records its passes, which is what makes
  the next selected or Factory run fast.
- The one blind spot is a test that depends on code the import graph cannot see, such as a module imported by a
  computed name. The full suite before every deploy is the guarantee for that case.

Tests: `tests/test_conductor_buildcache.py` covers key changes, failure and flaky handling, the deploy run doing no
lookup, and a second Factory run that reuses passes while a real failure still fails. On ABP itself, a run of 5
test files took 34 s cold and 5 s on the second run, all of it key computation.

Switches: `conductor.buildcache.{tests,wheels,venvs,cargo}`, each with a toggle on the Agentic Workspace's
"Factory caches" card (`GET /api/conductor/buildcache`, `PUT /api/conductor/buildcache/settings`, audited). The
card also shows hits, runs and seconds saved. `ABP_PIPELINE_TEST_CACHE=0` turns the pipeline's lookups off.

### Pushing without GitHub dropping the connection (verified-commit stamp)

git opens the SSH connection to GitHub **before** the pre-push hook runs, and the ~25-minute pipeline leaves
it idle long enough for GitHub to close it: the run goes green and deploys, then the push fails with
`Connection to github.com closed by remote host` and nothing reaches origin. To handle this, a full pipeline
run that goes green **and deploys** records the exact HEAD it verified in `.git/abp-pipeline-passed` (in the
git dir, never tracked). The pre-push hook already skips the run when `release_guard.pipeline_already_passed()`
matches HEAD, and it now honours that stamp as well as the release gate's `ABP_PIPELINE_PASSED_SHA`. So:

- **Preferred:** `python scripts/local_pipeline.py`, then `git push`. The push finds the stamp and uploads in
  seconds.
- **If a hooked `git push` drops after a green run:** just `git push` again. Never `--no-verify`.
- The stamp is written only when HEAD didn't move during the run and there are no uncommitted tracked
  changes outside the local-only `config/`. It is never written for `--no-deploy` (push == deploy). Every full
  run clears it first, so a failed re-run never leaves an earlier pass behind. Any new commit gets the full
  pipeline again.
- After pulling hook changes, re-run `scripts/install_git_hooks.ps1`/`.sh`. `.git/hooks` is a copy, and a
  stale one won't export `AGENTICBOTPLATFORM_LOCAL_PIPELINE_HOOK`, which scopes the run to the pushed range.

### Audit exceptions

`pip-audit` checks every pinned package on each run and blocks on any known vulnerability. When a flaw has no fixed release
yet and ABP cannot reach the affected code, the owner may approve an exception in `AUDIT_EXCEPTIONS`
(`scripts/local_pipeline.py`). It names one advisory, the exact pinned version and an end date. From that date, or as soon
as the pin changes, the audit blocks again, and until then every run prints the exception and its plan.

| Package | Advisory | Why it is safe here | Ends | Plan |
|---|---|---|---|---|
| `pillow==13.0.0` | GHSA-rr9w-vmjp-9cg9 (CVE-2026-137940) | A crash in `ImageMath` division by -1. ABP never uses `ImageMath`. | 2027-01-16 | Update to 13.1.0, planned for 2027-01-02 |

To close the Pillow exception once 13.1.0 is on PyPI:

1. Check that the advisory lists 13.1.0 (or later) as patched.
2. Pin that version and its hashes in `requirements.lock`, raise the floor in `requirements.txt`, and install it in the venv.
3. Delete the entry from `AUDIT_EXCEPTIONS` and its row above.
4. Run `python scripts/local_pipeline.py`, then push.

If 13.1.0 is late, the owner decides again before the end date. Do not extend an exception without asking.

### ML diff-lint (advisory, verified fixes only)

`bot/conductor/difflint.py` reviews the pushed range (the same `base..head` change detection uses) with the
local coder on the ModelMistress hub, **in a thread next to the pytest step**: pytest keeps the CPU busy, the model
uses the GPU, so it adds roughly no wall-clock time. It looks for what ruff cannot see: logic slips, wrong API
use, missing or weak tests, flaky test patterns (leaked event loops, fixtures without cleanup), and the AGENTS.md
rules. The rules a static check decides (no feature removed, hot-reload classification, leak guard, tests) come
from the conductor's reviewer and are passed to the model as already found; a codeintel impact + context pack for
the touched symbols gives it context.

- **Only when it can:** the hub answers (with enough context per request, `conductor.min_context`) and the GPU
  lock `custom:gpu0` on the coordination board is free; the lock is held for the model call only. Otherwise one
  `[--] ML diff-lint skipped: <why>` line. Local only: `llm.transport_for_ref` refuses a cloud ref.
- **Its own hub:** the pipeline stops live ABP before its gates, and the hub live ABP's supervisor keeps up goes
  with it, so on a real push no hub answers. The stage then starts one for the model call alone
  (`supervisor.start_transient`, the module's built `modules.modelmistress.target`) with the GPU lock taken first,
  and stops it right after the call (graceful `/service/stop`, then its cell): the verification, the redeploy and
  live ABP's own supervisor never see it. The cell is kill-on-close, so a pipeline that dies takes the hub with it,
  and an overrun stage has its hub stopped before the redeploy. Every `guard.py` rule holds: never a second hub for
  the home (a hub process that runs but does not answer is a skip, not a second start), never from a virtualized
  view of the home (a shell started from a packaged desktop app), never with `modelmistress.autostart` off or in a
  sandbox, and a hub without its inference engine is stopped and reported. The start counts against the stage's
  budget (at most a quarter of it, 45 s by default). A hub that already answers is used and left running.
  `ABP_PIPELINE_DIFFLINT_HUB=0` turns the own hub off (the stage then skips without one); the summary line says
  `(own hub)` when it ran on one, and `scripts/difflint.py --run --start-hub` does the same by hand.
- **Budget:** `ABP_PIPELINE_DIFFLINT_BUDGET_S` (default 180 s) bounds the whole stage. `ABP_PIPELINE_DIFFLINT=0`
  turns it off; `ABP_PIPELINE_DIFFLINT_MODEL` picks the hub model (default: the first one named `*coder*`).
- **Verified fixes only:** each suggested patch is applied alone in a throwaway `git worktree` of HEAD, then ruff
  on the touched files and the affected tests (the branch's changed tests plus codeintel's) run through the
  conductor's proof sandbox. A fix that fails is dropped (kept in the JSON with the reason). The commit being
  pushed and the checkout are never modified.
- **Cache:** a result is keyed by the diff's hash (`data/agent/difflint/cache/`); a re-run of the same diff needs
  neither the hub nor the GPU.
- **Output:** `logs/local_pipeline/<run>-difflint.json` (every finding: id, file, line, category, severity,
  explanation, patch, verification) and `<run>-difflint.patch` (the verified fixes), and one summary line:
  `ML diff-lint: N finding(s), M verified fix(es) ... - <path>`.
- **Advisory:** it never fails the pipeline in this version: a crash, a timeout or an overrun is one `[!]` line.

The owner's side, `scripts/difflint.py`: `--list` (the newest run), `--apply <id>` (applies that verified fix to
the working tree and marks it accepted; you review and commit), `--dismiss <id>`, `--stats`, `--run [--base REF]`.
Per-category counts (found / verified / accepted / dismissed) live in `data/agent/difflint/stats.json`;
`precision = accepted / (accepted + dismissed)` is what decides when a category is accurate enough to be
promoted to blocking — a later, owner-approved change.

## Embedded installs (submodule / sidecar)

When ABP runs with `ABP_HOME` set or `ABP_PROFILE=sidecar`:

- The **host owns update and standby policy** via a policy file the host writes
  (`ABP_POLICY_FILE`). Keys it sets are **locked**: the dashboard, API, CLI and
  agents can read but not change them.
- Without a policy file the sidecar defaults are the safe ones: **no self-update,
  `standby: warm`**. ABP never updates itself inside a host's tree unless the
  host says so.
- The host can drive updates itself: `abp update --check --json` reports what is
  available without changing anything, so the host's own tooling decides.
- Everything is customisable through the same file; see
  [configuration.md](configuration.md) and [../embedding.md](../embedding.md).

## Security

Loopback or a unix socket only; scoped tokens; rate-limited API; signed,
hash-pinned model artifacts in safe formats; ML workers sandboxed with no
network; training data has provenance and no model can lower a mandatory check,
so poisoned data has a small blast radius; tamper-evident audit log.

## Built to be replaced

Narrow versioned interfaces (ports and adapters); API v1 stays additive and
deprecations have dates; open data formats with a plain-text export of
everything; minimal dependencies; tests as the executable specification
(golden fixtures); architecture decision records. Models are disposable; the
rules underneath keep working if a model or a tool disappears.

## Build order

| # | Step | Depends on |
|---|---|---|
| 1 | Event store, instrument `release_guard`/`local_pipeline`, read API, `abp-cicd status` | — |
| 2 | CLI, TUI, `ABP_CI-CD_GUI`, and the parity test | 1 |
| 3 | Deterministic speed-ups: coverage-based selection, `pytest-xdist`, step cache | 1 (to measure) |
| 4 | Update policy engine (modes, schedules, locked host policy), then A/B slots | — |
| 5 | Guardian, LKG snapshots, standby, fault-injection suite | 4 |
| 6 | Statistical ML: durations, anomalies, flakes | 1 with enough runs |
| 7 | Learned models: failure classifier, test selector, risk scorer; shadow mode + audit sampling first | 6 |

Steps 1–5 deliver most of the value with no ML. Steps 6–7 can only be evaluated
honestly once step 1 has been producing data.
