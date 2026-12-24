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
| Agentic Workspace (Local Chat) | a "Misty" group at the top of the model picker, and `/misty`; see below |
| Agent tools | `misty_status`, `misty_ask`, `misty_search` (read, no approval) and `misty_ingest` (asks first) |
| Dashboard API | `GET /api/modelmistress/misty/status`, `.../search?q=`, `.../setup`; `POST .../ask`, `.../ingest`, `.../setup`, `.../doctor` (the desktop token for the POSTs) |
| Any OpenAI client through ABP's relay | the model `misty` (and `misty-fast`, `misty-main`, `misty-deep`) at `/api/modelmistress/v1` |

`--json` works on every `abp misty` command.

## In the Agentic Workspace

- **Pick her** in the model picker: "Misty" lets her router choose the size, "Misty (fast)" and so on hold her to one of her
  roles that has a model. She is never the default. Loading and benchmarking belong to model files, so her rows have neither.
- **`/misty <question>`** asks her once and leaves the session's model as it is; `/misty` alone switches the session to her.
- Her words stream in, her sources are listed under the answer, and Stop ends her run in the hub.
- She and ABP's own agent each keep their own history. When the other one answered in between, the next turn starts with what
  was said (the last 6,000 characters), so the conversation reads as one.
- She reads and answers only, in every mode: a tool that needs an approval is refused, and if her own settings let her write,
  run or fetch without asking, a turn here offers her only a few tools that read. She may read the session's workspace.
- A Factory run does not use her as its model. While one works on the GPU, a role of hers that would load a model there is
  refused, and "Misty" uses her fast role when that runs on the CPU.

## What `ask` does not do

An ABP agent's request to Misty is **read-only**. She may read her indexed documents and files inside her allowed folders;
a tool of hers that needs the owner's approval (writing a file, running a command, fetching a web page, loading a model)
is refused on this path, because ABP has its own approvals for what an ABP agent may do. To let her write, talk to her on
her own surfaces (`model-mistress misty chat`, the ModelMistress dashboard or Qt window), where you answer the question
yourself.

A linked peer's hub is not reachable for these operations: a peer key reaches the OpenAI routes only, and her operations
belong to the owner.

## Not covered

- `/misty` is a command of the Agentic Workspace only: on the chat platforms the agent tools reach her already.
- She cannot be steered while she answers: a message sent meanwhile waits for her answer.
- Deleting a Local Chat session deletes her side of it too, unless another session (a fork) still uses it. If the hub is off at
  that moment, her copy stays there and the page says so.
- The tests use a stand-in hub (`tests/test_misty.py`, `tests/test_localchat_misty.py`). A turn in the Agentic Workspace (an
  answer, a file read, a stop) was also tried once against a real hub with her fast role, on the CPU.
