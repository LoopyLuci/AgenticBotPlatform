# pstack, security-audit and beads in ABP

These three outside projects reach ABP through the mechanisms it already has. ABP's code is unchanged.

| Project | What it is | How ABP uses it |
|---|---|---|
| [pstack](https://github.com/backnotprop/pstack) | A folder of Agent Skills (`skills/<name>/SKILL.md`) for deep-first engineering: `tdd`, `unslop`, `how`, `why`, `architect`, `principle-*`… | **Skill packs** in `data/skill_packs/` (see `bot/skill_packs.py`) |
| [security-audit-skill](https://github.com/cloudflare/security-audit-skill) | Cloudflare's security-review skill, with checklists and finding validators | **Skill pack** `security-audit` in `data/skill_packs/` |
| [beads](https://github.com/gastownhall/beads) | `bd`, a dependency-aware issue tracker that lives in the repo | **External MCP server** `beads` (`uvx beads-mcp==1.3.4`, beads' own MCP server). It has 18 tools: `ready`, `list`, `show`, `create`, `claim`, `update`, `close`, `dep`, `stats`… |

## How they were installed

- **Skills:** every pack went through `bot/skill_install.py` (`install_from_dir`): the scan, then quarantine,
  then a person approved it. The scanner blocked three packs, which are still blocked:
  - `make-bot-ui` (pstack): its SKILL.md pipes a download into a shell;
  - `statechart` (pstack): more than 200 files;
  - the beads Claude skill: two of its docs pipe a download into a shell. ABP uses beads' MCP server instead.
- **To update** a pack, fetch it again with `abp skills fetch <repo url> --subdir skills/<name>` (or
  `install_from_dir` on a fresh clone). It goes through the same scan and quarantine.
- **beads:** the server is a row in `external_mcp_servers` (on the dashboard: MCP → External). It needs `bd`
  on PATH (`npm i -g @beads/bd`) and a repo where `bd init` was run. Each tool takes a `workspace_root`.
  Running `bd init` writes `AGENTS.md`, `CLAUDE.md` and agent folders into the repo, so run it only where
  that is wanted.

CacheIt is not listed here: ABP already runs it as a module (`registry.BUILTIN`, the external MCP server
`abp-cacheit`).

## Co-Mind

[Co-Mind](file:///X:/Projects/Co-Mind) is the owner's second brain: an Obsidian-markdown vault with an always-load
L1 layer and a linked wiki, built from llm-wiki, second-brain-os, obsidian-second-brain and ai-second-brain.

- **External MCP server** `comind`: stdio, `node X:/Projects/Co-Mind/bin/comind.mjs mcp --vault C:/Users/limpi/Co-Mind`
  (Node 23.6+). Tools are `comind_<op>`; add `--read-only` to the args to expose only the read ops.
  It is a row in `external_mcp_servers` (added while the dashboard was down, so it connects on the next dashboard start).
- **Skill pack** `co-mind` (from `X:/Projects/Co-Mind/skills/co-mind`): installed with `install_from_dir`; the scan
  found nothing and the owner approved it into `data/skill_packs/co-mind`.
