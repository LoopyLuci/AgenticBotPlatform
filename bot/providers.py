"""Named custom model-provider registry (config/providers.yaml).

Lets a bot instance point at any OpenAI-compatible endpoint — a locally
running Ollama/LM Studio/vLLM/llama.cpp server, OpenRouter, or real
OpenAI — via a short provider name instead of wiring a raw base_url/api
key straight into bot_instances. A bot instance's existing `model`
column becomes "<provider_name>/<model_id>" when its backend is
"custom_model" (see parse_model_ref()).

Reuses bot/config.py's ConfigManager for the READ side (hot reload,
`.current`, `on_reload()` — this module never needed a second watcher
implementation), but writes go through ruamel.yaml's round-trip loader
instead, same pattern bot/hermes_config.py uses for Hermes's own
config.yaml: a plain yaml.safe_load()/safe_dump() round trip silently
strips comments (confirmed live — the schema-explaining header comment
in config/providers.yaml was wiped by a single add-then-delete through
the dashboard before this fix), which matters here because this file
ships with real documentation comments, not just data.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from bot import fsutil
from bot.config import ConfigManager
from bot.envfile import PROJECT_ROOT

logger = logging.getLogger("bot.providers")

PROVIDERS_PATH = PROJECT_ROOT / "config" / "providers.yaml"

# providers.yaml is per-user (it holds API keys) and gitignored, so it is
# deliberately NOT shipped in the installer — a fresh install has none.
_manager = ConfigManager(path=PROVIDERS_PATH, missing_ok=True)


def _reject_cloud_metadata_target(base_url: str) -> None:
    """A custom provider's base_url is later used verbatim as a real
    outbound HTTP target (bot/backends/custom_model_backend.py), with
    whatever api_key/headers this same call configures sent along with
    it — a full SSRF-with-credential-injection primitive for whoever can
    reach this route (any paired mobile device, not just the desktop
    dashboard token holder). Deliberately does NOT block loopback/private-
    LAN targets in general: a self-hosted Ollama/LM Studio/vLLM server on
    127.0.0.1 or the local network is this feature's whole documented
    purpose, not something to break. What it does block is the one class
    of target with no legitimate reason to ever be an LLM endpoint: the
    link-local range (169.254.0.0/16 / fe80::/10) that every major cloud
    provider (AWS/Azure/GCP) uses for its instance-metadata service —
    169.254.169.254 specifically hands out IAM/service-account
    credentials to anything on the host that can reach it. Only checks a
    LITERAL IP in the URL — a hostname that resolves to that range via
    DNS rebinding isn't caught here, a narrower guarantee than a full
    SSRF fix but one that closes the actual exploitable case (someone
    just typing the well-known metadata IP) without adding a live DNS
    resolution + revalidation step to a synchronous config-save call."""
    host = urlparse(base_url).hostname
    if not host:
        return
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return  # a real hostname, not a literal IP — nothing to check here
    if ip.is_link_local:
        raise ValueError(
            f"base_url resolves to a link-local address ({host}) — this range is used by "
            "cloud instance-metadata services (e.g. 169.254.169.254) and is refused for any "
            "custom provider, since its api_key/headers would be sent to whatever's actually there"
        )


def _yaml():
    from ruamel.yaml import YAML

    y = YAML(typ="rt")  # round-trip: preserves comments, key order, quoting style
    y.preserve_quotes = True
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def _load_yaml_or_empty(path, yaml) -> dict[str, Any]:
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        return {}
    with path.open(encoding="utf-8") as f:
        return yaml.load(f) or {}


def _atomic_write_yaml(path, data: dict, yaml) -> None:
    tmp_path = path.with_suffix(".yaml.tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        yaml.dump(data, f)
    fsutil.replace(tmp_path, path)  # atomic on the same filesystem


def on_reload(callback) -> None:
    _manager.on_reload(callback)


def reload(actor: str = "file-watch") -> tuple[bool, str]:
    """Re-reads config/providers.yaml from disk — used after
    bot/snapshots.py restores a previous copy of the file, same as
    bot.config.config.reload() is used for backends.yaml."""
    return _manager.reload(actor=actor)


def list_providers() -> dict[str, dict]:
    """name -> {base_url, protocol, api_key_env?} — never includes a raw
    inline api_key's value beyond what's already in the file verbatim,
    same "no extra redaction on read" stance the rest of config.py takes
    (GET /api/config already serves backends.yaml back unredacted).

    A providers.yaml entry with a running module hub's name wins (it may point at another hub on purpose) - unless it
    does not answer while the module hub does: a hub's port and token change on every start, so a written-down copy goes
    stale (2026-10-19: a "modelmistress" entry pointing at a 10-17 hub's port sent every Local Chat turn to a dead address)."""
    files, modules = file_providers(), module_providers()
    out = {**modules, **files}
    for name, live in modules.items():
        if name in files and not _answers(str(files[name].get("base_url") or "")):
            out[name] = live
    return out


_answer_cache: dict[str, tuple[float, bool]] = {}
_ANSWER_TTL_S = 30.0


def _answers(base_url: str) -> bool:
    """Whether an OpenAI-compatible server answers at `base_url` (GET <base>/models, 1.5 s), cached for 30 s."""
    if not base_url:
        return False
    now = time.monotonic()
    hit = _answer_cache.get(base_url)
    if hit and now - hit[0] < _ANSWER_TTL_S:
        return hit[1]
    try:
        import httpx

        ok = httpx.get(base_url.rstrip("/") + "/models", timeout=1.5).status_code < 500
    except Exception:  # noqa: BLE001 - refused, timed out, bad URL: it does not answer
        ok = False
    _answer_cache[base_url] = (now, ok)
    return ok


def file_providers() -> dict[str, dict]:
    """Only the providers written in config/providers.yaml (not the ones module hubs serve)."""
    return dict(_manager.current.get("providers") or {})


# Module hubs that serve an OpenAI API become providers while they run. Their token changes on every start, so they
# are read from the hub's control file (never written to providers.yaml or the provider store). Cached briefly
# because list_providers() is called on every model lookup.
MODULE_PROVIDERS = {"modelmistress": "ModelMistress: local models served through llama.cpp (and Ollama pass-through)"}
_module_cache: tuple[float, dict[str, dict]] = (0.0, {})
_MODULE_TTL_S = 5.0


def _module_secret(data_dir: Path, name: str) -> str:
    """$NAME, else what the module's hub stored as NAME (service.set_secret: a user, or the module itself)."""
    if os.environ.get(name):
        return os.environ[name]
    try:
        return str(json.loads((data_dir / "secrets.json").read_text(encoding="utf-8")).get(name) or "")
    except (OSError, ValueError, AttributeError):
        return ""


def module_providers() -> dict[str, dict]:
    global _module_cache
    if os.environ.get("ABP_NO_MODULE_PROVIDERS"):   # tests: never pick up a hub that happens to run on this machine
        return {}
    now = time.monotonic()
    if now - _module_cache[0] < _MODULE_TTL_S:
        return dict(_module_cache[1])
    out: dict[str, dict] = {}
    for mid, description in MODULE_PROVIDERS.items():
        try:
            from bot.modules import client, registry

            d = None
            # ModelMistress's supervisor writes its control file in the MM home, not the module's {data} (2026-10-19:
            # the "modelmistress" provider was missing on live, so no agent turn could use the hub's models)
            for path in client._control_files(registry.get(mid)):
                if not path.is_file():
                    continue
                cand = json.loads(path.read_text(encoding="utf-8"))
                pid = int(cand.get("pid") or 0)
                if pid and _pid_alive(pid):
                    d = cand
                    break
            if d is None:
                continue
            out[mid] = {"base_url": str(d["url"]).rstrip("/") + "/v1", "protocol": "openai", "api_key": str(d["token"]),
                        "module": mid, "description": description}
        except Exception as e:  # noqa: BLE001 - a broken module never breaks provider lookups
            logger.debug("module provider %s: %s", mid, e)
    try:   # any module whose manifest has [provider] openai (an adopted project's own OpenAI-compatible server)
        from bot.modules import harness, registry

        for m in registry.modules().values():
            if not m.openai or m.id in out:
                continue
            base = harness.service_urls(m).get("openai")
            if base:
                key = _module_secret(registry.data_dir(m), m.openai_key_env) if m.openai_key_env else ""
                out[m.id] = {"base_url": base.rstrip("/"), "protocol": "openai", "api_key": key or "unused",
                             "module": m.id, "description": f"{m.name} (module): {m.description}"[:200]}
    except Exception as e:  # noqa: BLE001
        logger.debug("module providers from manifests: %s", e)
    from bot import extensions

    for source in extensions.loaded().provider_sources:   # providers an extension offers while they are up
        try:
            for name, entry in (source() or {}).items():
                if entry and name not in out:
                    out[str(name)] = dict(entry)
        except Exception as e:  # noqa: BLE001 - a broken extension never breaks provider lookups
            logger.debug("extension provider source %s: %s", getattr(source, "__qualname__", source), e)
    _module_cache = (now, out)
    return dict(out)


def _pid_alive(pid: int) -> bool:
    try:
        import psutil

        return psutil.pid_exists(pid)
    except ImportError:
        return True


def get_provider(name: str) -> Optional[dict]:
    return list_providers().get(name)


def get_api_key(name: str) -> Optional[str]:
    """The real key value for `name`, resolved from an env var
    (api_key_env, preferred) or an inline api_key field, or None if
    neither is configured — some local servers (Ollama, LM Studio) don't
    require one at all."""
    provider = get_provider(name)
    if not provider:
        return None
    env_name = provider.get("api_key_env")
    if env_name:
        return os.environ.get(env_name)
    return provider.get("api_key")


def set_provider(
    name: str,
    base_url: str,
    *,
    protocol: str = "openai",
    # "openai" (chat-completions, default) or "responses" (OpenAI's
    # /v1/responses API — see bot/agent_runtime/transports/responses_api.py
    # and transports/__init__.py::build_openai_transport, the one place
    # that picks a transport class from this field).
    api_key_env: Optional[str] = None,
    api_key: Optional[str] = None,
    catalog_id: Optional[str] = None,
    actor: str = "dashboard",
) -> None:
    if not name or not name.strip():
        raise ValueError("provider name is required")
    if "/" in name:
        raise ValueError("provider name may not contain '/' — it's used as the <provider>/<model_id> separator")
    if not base_url or not base_url.strip():
        raise ValueError("base_url is required")
    _reject_cloud_metadata_target(base_url)

    entry: dict = {"base_url": base_url.strip(), "protocol": protocol}
    if api_key_env:
        entry["api_key_env"] = api_key_env.strip()
    elif api_key:
        entry["api_key"] = api_key
    # Which models.dev catalog provider (if any) this entry corresponds
    # to — set when added via the catalog-assisted picker, None for a
    # fully custom/local endpoint models.dev doesn't know about. Lets
    # bot.models.browse_provider_models() look up that provider's full
    # model list without having to guess it from the user-chosen `name`.
    if catalog_id:
        entry["catalog_id"] = catalog_id.strip()

    yaml = _yaml()
    data = _load_yaml_or_empty(_manager.path, yaml)
    providers = data.get("providers")
    if providers is None:
        providers = {}
        data["providers"] = providers
    providers[name] = entry
    _write(data, yaml, actor)
    _remember(lambda store: store.record_saved(name, entry, actor=actor))


def delete_provider(name: str, actor: str = "dashboard") -> bool:
    """Remove a provider from the live registry. It is kept in the provider store (bot/provider_store.py) with its
    settings and its key, so restore_provider() can bring it back."""
    yaml = _yaml()
    data = _load_yaml_or_empty(_manager.path, yaml)
    providers = data.get("providers") or {}
    if name not in providers:
        return False
    kept = dict(providers[name])
    del providers[name]
    _write(data, yaml, actor)
    _remember(lambda store: store.record_deleted(name, kept, actor=actor))
    return True


def restore_provider(name: str, *, api_key: Optional[str] = None, actor: str = "dashboard") -> None:
    """Put a removed provider back, exactly as it was (its own stored key unless `api_key` replaces it).
    Raises ValueError if there is no such removed provider, or a provider of that name is configured now."""
    from bot import provider_store

    if get_provider(name) is not None:
        raise ValueError(f"a provider named {name!r} is already configured; remove or rename it first")
    try:
        stored = provider_store.stored_entry(name)
    except KeyError:
        raise ValueError(f"no removed provider named {name!r}") from None
    key = api_key or stored["api_key"]
    set_provider(
        name, stored["base_url"], protocol=stored["protocol"] or "openai",
        api_key_env=stored["api_key_env"] or None, api_key=None if stored["api_key_env"] else (key or None),
        catalog_id=stored["catalog_id"] or None, actor=actor,
    )


def store_listing(status: Optional[str] = None) -> list[dict]:
    """Every provider the store knows (active and removed), after reconciling it with the file."""
    from bot import provider_store

    provider_store.sync(file_providers())
    return provider_store.list_all(status)


def _remember(action) -> None:
    """Record a change in the provider store. The store is a safety net, so a failure in it must never undo or
    block the config change that has already been written."""
    try:
        from bot import provider_store

        action(provider_store)
    except Exception:
        logger.warning("provider store could not record a change", exc_info=True)


def _write(data: dict, yaml, actor: str) -> None:
    from bot import config_backups

    config_backups.before_write(_manager.path, actor)  # the version about to be replaced is kept
    _atomic_write_yaml(_manager.path, data, yaml)
    _manager.reload(actor=actor)


def parse_model_ref(model_ref: str) -> tuple[str, str]:
    """"<provider>/<model_id>" -> (provider, model_id). Raises ValueError
    if `model_ref` isn't in that shape."""
    if not model_ref or "/" not in model_ref:
        raise ValueError(f"expected a model of the form '<provider>/<model_id>', got {model_ref!r}")
    provider, _, model_id = model_ref.partition("/")
    if not provider or not model_id:
        raise ValueError(f"expected a model of the form '<provider>/<model_id>', got {model_ref!r}")
    return provider, model_id
