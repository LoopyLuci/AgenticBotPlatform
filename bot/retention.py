"""Daily background pruning of the highest-volume, lowest-long-term-value
tables (jobs, telemetry_events, connections_log,
support_bot_classifications) — see config/backends.yaml's `retention`
block and bot/db.py's prune_old_data() for exactly what's touched and why.

Without this, a long-running server's database only ever grows: every
request appends a job/telemetry/connection-log row, nothing ever removes
one, and the only way to reclaim space today is a human finding the
dashboard's manual Vacuum button — which reclaims disk space after a
delete, but doesn't decide what to delete in the first place. This task
is the "what to delete" half.

VACUUM itself (reclaiming the disk space those deletes free up) stays
opt-in via `retention.auto_vacuum_every_days` (0/unset = never, matching
prior behavior) — it briefly locks writes, so defaulting it to "on" isn't
a clear win, only a tradeoff a specific deployment can choose to make.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from bot.config import config
from bot import db

logger = logging.getLogger("bot.retention")

RUN_INTERVAL_S = 24 * 3600


async def run_once() -> None:
    retention_cfg = (config.current.get("retention") or {})
    if not retention_cfg.get("enabled", True):
        return
    days = int(retention_cfg.get("days", 90))
    if days <= 0:
        logger.warning("retention.days=%s is not positive — skipping this pass", days)
        return
    removed = db.prune_old_data(days)
    total = sum(removed.values())
    if total:
        logger.info("pruned %d row(s) older than %d days: %s", total, days, removed)

    checkpoint_days = int(retention_cfg.get("checkpoints_days", 30))
    if checkpoint_days > 0:
        from bot.agent_runtime import checkpoints

        removed_stores = await asyncio.to_thread(checkpoints.gc_old_checkpoints, checkpoint_days)
        if removed_stores:
            logger.info("removed %d checkpoint store(s) untouched for %d+ days", removed_stores, checkpoint_days)

    vacuum_every = int(retention_cfg.get("auto_vacuum_every_days", 0))
    if vacuum_every > 0:
        since = db.days_since_last_vacuum()
        if since is None or since >= vacuum_every:
            logger.info("running automatic VACUUM (last one was %s)", "never" if since is None else f"{since:.1f}d ago")
            db.vacuum(actor="retention", detail=f"automatic VACUUM (every {vacuum_every}d)")


async def run_state_backup_once() -> None:
    """The daily plain state copy, when the owner has turned it on (bot/state_backup.py schedule). It runs in a
    thread: it reads and copies databases. A failed copy is logged; it never stops the loop. After a copy that
    succeeds, the copies in the schedule's folder are pruned to the owner's keep counts."""
    from bot import state_backup

    sched = state_backup.schedule()
    if not sched["enabled"]:
        return
    try:
        summary = await asyncio.to_thread(state_backup.run_scheduled)
        logger.info("daily plain state copy written to %s (%d database(s))", summary["copy"], summary["databases"])
    except state_backup.StateBackupError as exc:
        logger.warning("daily plain state copy refused: %s", exc)
        return
    except Exception:
        logger.exception("daily plain state copy failed")
        return
    try:
        pruned = await asyncio.to_thread(state_backup.prune_plain_copies, Path(sched["dest"]), daily=sched["keep_daily"],
                                         weekly=sched["keep_weekly"], monthly=sched["keep_monthly"])
        logger.info("plain state copies pruned: %d kept, %d removed, %d failed", len(pruned["kept"]),
                    len(pruned["removed"]), len(pruned["failed"]))
    except state_backup.StateBackupError as exc:
        logger.warning("plain state copies not pruned: %s", exc)
    except Exception:
        logger.exception("pruning the plain state copies failed")


async def run_encrypted_backup_once() -> None:
    """The daily encrypted state backup, when the owner has turned it on (bot/state_backup.py set_encrypted)."""
    from bot import state_backup

    try:
        summary = await asyncio.to_thread(state_backup.run_encrypted_scheduled)
        if summary:
            logger.info("daily encrypted state backup: snapshot %s, %d file(s)", summary["snapshot"], summary["files"])
    except state_backup.StateBackupError as exc:
        logger.warning("daily encrypted state backup refused: %s", exc)
    except Exception:
        logger.exception("daily encrypted state backup failed")


async def run_forever(stop_event: asyncio.Event) -> None:
    logger.info("retention pruning started (every %ds, config-driven)", RUN_INTERVAL_S)
    while not stop_event.is_set():
        try:
            await run_once()
        except Exception:
            logger.exception("retention pruning pass failed")
        await run_state_backup_once()
        await run_encrypted_backup_once()
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=RUN_INTERVAL_S)
        except asyncio.TimeoutError:
            pass
    logger.info("retention pruning stopped")
