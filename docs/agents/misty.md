# Misty (ModelMistress's own agent)

Misty is an agent that lives in the ModelMistress hub: a router that picks the smallest local model that can answer, her
own document index, tools under a policy, sessions and pipelines. ABP does not reimplement any of it. It is a thin client
of the hub's `misty.*` operations, so everything she needs (models, index, memory, her policy) stays in ModelMistress.
Her user guide is `docs/misty/USER_GUIDE.md` in the ModelMistress repository.

You need a hub that has Misty (a ModelMistress build from the `misty` work). A hub without it answers "no operation
misty.status", and the tools below report that.

## From ABP

| Surface | What it does |
| --- | --- |
| `abp misty status` | is she ready, who fills which role, what is indexed, what to install next |
| `abp misty ask <question...>` | one answer, with the sources she cited; `--session ID`, `--new-session`, `--role fast\|main\|deep`, `--docs` / `--no-docs`, `--collection`, `--no-tools` |
| `abp misty search <words...>` | her document index (no model runs); `-k`, `--collection` |
| `abp misty ingest <path>` | add a file or folder on the ModelMistress machine to her index |
| `abp misty setup [--install default\|prism,cactus,bonsai-4b,...]` | what can be installed (sizes first); `--install` starts the downloads, checked by size and SHA-256 |
| `abp misty doctor` | checks what she relies on and says how to fix what fails (exit 1 if a check fails) |
| Agent tools | `misty_status`, `misty_ask`, `misty_search` (read, no approval) and `misty_ingest` (asks first) |
| Dashboard API | `GET /api/modelmistress/misty/status`, `.../search?q=`, `.../setup`; `POST .../ask`, `.../ingest`, `.../setup`, `.../doctor` (the desktop token for the POSTs) |
| Any OpenAI client through ABP's relay | the model `misty` (and `misty-fast`, `misty-main`, `misty-deep`) at `/api/modelmistress/v1` |

`--json` works on every `abp misty` command.

## What `ask` does not do

An ABP agent's request to Misty is **read-only**. She may read her indexed documents and files inside her allowed folders;
a tool of hers that needs the owner's approval (writing a file, running a command, fetching a web page, loading a model)
is refused on this path, because ABP has its own approvals for what an ABP agent may do. To let her write, talk to her on
her own surfaces (`model-mistress misty chat`, the ModelMistress dashboard or Qt window), where you answer the question
yourself.

A linked peer's hub is not reachable for these operations: a peer key reaches the OpenAI routes only, and her operations
belong to the owner.

## Not covered

- ABP's Local Chat model picker does not list her: it builds its list from the hub's `model.list`, which has real models
  only. Use the OpenAI model id `misty` directly, or the tools.
- There is no `/misty` chat command: the agent tools reach her in every chat platform already.
- Tested against a stand-in hub (`tests/test_misty.py`: the client, the tools, the routes, the CLI). The pieces that need
  her models running have not been exercised from ABP.
