"""Background worker tasks for OverFast API.

Tasks are executed by the taskiq worker process::

    taskiq worker app.worker:broker

Cron tasks are scheduled by the taskiq scheduler::

    taskiq scheduler app.worker:scheduler

A composition root next to ``app.main``, not an adapter: the tasks take their
services from the same providers as the API (``app.api.dependencies``), and an
adapter may not import the API layer. The broker itself stays an adapter in
``app.adapters.tasks.broker``, so the API's lifespan can reach it without
importing this module.

:func:`taskiq_fastapi.init` wires FastAPI's dependency injection so each task
function receives its service dependencies from the same DI container used by
the API server (including any overrides set in ``app.main``).
"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Annotated

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

from taskiq import TaskiqDepends
from taskiq.schedule_sources import LabelScheduleSource
from taskiq.scheduler.scheduler import TaskiqScheduler
from taskiq_fastapi import init as taskiq_init

from app.adapters.push.senders import build_push_sender
from app.adapters.tasks.broker import broker
from app.adapters.tasks.task_registry import TASK_MAP
from app.api.dependencies import (
    get_blizzard_client,
    get_gamemode_service,
    get_hero_service,
    get_map_service,
    get_patch_notes_service,
    get_player_service,
    get_role_service,
    get_storage,
    get_task_queue,
)
from app.config import settings
from app.domain.enums import Locale
from app.domain.ports import BlizzardClientPort, StoragePort, TaskQueuePort
from app.domain.services import (
    GamemodeService,
    HeroService,
    MapService,
    PatchNotesService,
    PlayerService,
    PushService,
    RoleService,
)
from app.infrastructure.logger import logger

# ─── Broker ───────────────────────────────────────────────────────────────────

# Wire FastAPI DI into taskiq tasks.
# In worker mode this also triggers the FastAPI lifespan (DB init, cache eviction…).
taskiq_init(broker, "app.main:app")


# ─── Scheduler (cron) ────────────────────────────────────────────────────────

scheduler = TaskiqScheduler(
    broker=broker,
    sources=[LabelScheduleSource(broker)],
)

# ─── Dependency type aliases ─────────────────────────────────────────────────

HeroServiceDep = Annotated[HeroService, TaskiqDepends(get_hero_service)]
RoleServiceDep = Annotated[RoleService, TaskiqDepends(get_role_service)]
MapServiceDep = Annotated[MapService, TaskiqDepends(get_map_service)]
GamemodeServiceDep = Annotated[GamemodeService, TaskiqDepends(get_gamemode_service)]
PatchNotesServiceDep = Annotated[
    PatchNotesService, TaskiqDepends(get_patch_notes_service)
]
PlayerServiceDep = Annotated[PlayerService, TaskiqDepends(get_player_service)]
BlizzardClientDep = Annotated[BlizzardClientPort, TaskiqDepends(get_blizzard_client)]
StorageDep = Annotated[StoragePort, TaskiqDepends(get_storage)]
TaskQueueDep = Annotated[TaskQueuePort, TaskiqDepends(get_task_queue)]


# ─── Refresh helper ──────────────────────────────────────────────────────────


@asynccontextmanager
async def _run_refresh_task(
    entity_id: str,
    task_queue: TaskQueuePort,
) -> AsyncGenerator[None]:
    """Run a refresh task end-to-end: log the outcome and duration, then
    release the dedup key so the job can be re-enqueued immediately.
    """
    start = time.monotonic()
    duration = 0.0
    try:
        yield
        duration = time.monotonic() - start
        logger.info("[Worker] Refresh completed: {} in {:.3f}s", entity_id, duration)
    except Exception as exc:
        duration = time.monotonic() - start
        logger.warning(
            "[Worker] Refresh failed: {} — {} ({:.3f}s)", entity_id, exc, duration
        )
        raise
    finally:
        await task_queue.release_job(entity_id)


# ─── Refresh tasks ────────────────────────────────────────────────────────────


@broker.task
async def refresh_heroes(
    entity_id: str, service: HeroServiceDep, task_queue: TaskQueueDep
) -> None:
    """Refresh the heroes list for one locale.

    ``entity_id`` format: ``heroes:{locale}``  e.g. ``heroes:en-us``
    """
    _, locale_str = entity_id.split(":", 1)
    async with _run_refresh_task(entity_id, task_queue):
        await service.refresh_list(Locale(locale_str))


@broker.task
async def refresh_hero(
    entity_id: str, service: HeroServiceDep, task_queue: TaskQueueDep
) -> None:
    """Refresh a single hero for one locale.

    ``entity_id`` format: ``hero:{hero_key}:{locale}``  e.g. ``hero:ana:en-us``
    """
    _, hero_key, locale_str = entity_id.split(":", 2)
    async with _run_refresh_task(entity_id, task_queue):
        await service.refresh_single(hero_key, Locale(locale_str))


@broker.task
async def refresh_roles(
    entity_id: str, service: RoleServiceDep, task_queue: TaskQueueDep
) -> None:
    """Refresh roles for one locale.

    ``entity_id`` format: ``roles:{locale}``  e.g. ``roles:en-us``
    """
    _, locale_str = entity_id.split(":", 1)
    async with _run_refresh_task(entity_id, task_queue):
        await service.refresh_list(Locale(locale_str))


@broker.task
async def refresh_maps(
    entity_id: str,
    service: MapServiceDep,
    task_queue: TaskQueueDep,
) -> None:
    """Refresh all maps. ``entity_id`` is always ``maps:all``."""
    async with _run_refresh_task(entity_id, task_queue):
        await service.refresh_list()


@broker.task
async def refresh_gamemodes(
    entity_id: str,
    service: GamemodeServiceDep,
    task_queue: TaskQueueDep,
) -> None:
    """Refresh all game modes. ``entity_id`` is always ``gamemodes:all``."""
    async with _run_refresh_task(entity_id, task_queue):
        await service.refresh_list()


@broker.task
async def refresh_patch_notes(
    entity_id: str,
    service: PatchNotesServiceDep,
    task_queue: TaskQueueDep,
) -> None:
    """Refresh the patch notes for one locale.

    ``entity_id`` format: ``patch_notes:{locale}``  e.g. ``patch_notes:en-us``
    """
    _, locale_str = entity_id.split(":", 1)
    async with _run_refresh_task(entity_id, task_queue):
        await service.refresh_list(Locale(locale_str))


@broker.task
async def refresh_player_profile(
    entity_id: str, service: PlayerServiceDep, task_queue: TaskQueueDep
) -> None:
    """Refresh a player career profile.

    ``entity_id`` is the raw ``player_id`` string.
    Calls :meth:`~app.domain.services.PlayerService.refresh_player_profile`
    which bypasses the persistent-storage fast-path to guarantee a live
    Blizzard fetch regardless of how recently the profile was stored.
    """
    async with _run_refresh_task(entity_id, task_queue):
        await service.refresh_player_profile(entity_id)


# ─── Cron tasks ───────────────────────────────────────────────────────────────


@broker.task(schedule=[{"cron": "0 3 * * *"}])
async def cleanup_stale_players(storage: StorageDep) -> None:
    """Apply every retention window (runs daily at 03:00 UTC).

    Profiles, player snapshots and hero stats snapshots age out on separate
    clocks — a profile is a cache of something Blizzard will hand back, the
    snapshots are not — but they are pruned in one job so the cleanup stays one
    schedule and one log line. Any window can be disabled on its own with
    ``<= 0``. (The name predates the hero stats table; the cron identity is not
    worth churning to widen it.)
    """
    prune_profiles = settings.player_profile_max_age > 0
    prune_snapshots = settings.player_snapshot_max_age > 0
    prune_hero_stats = settings.hero_stats_snapshot_max_age > 0
    if not prune_profiles and not prune_snapshots and not prune_hero_stats:
        logger.debug(
            "[Worker] cleanup_stale_players: disabled (max_age <= 0), skipping."
        )
        return

    logger.info("[Worker] cleanup_stale_players: Deleting stale player data...")
    try:
        if prune_profiles:
            await storage.delete_old_player_profiles(settings.player_profile_max_age)
        if prune_snapshots:
            await storage.delete_old_player_snapshots(settings.player_snapshot_max_age)
        if prune_hero_stats:
            await storage.delete_old_hero_stats_snapshots(
                settings.hero_stats_snapshot_max_age
            )
    except Exception:  # noqa: BLE001
        logger.exception("[Worker] cleanup_stale_players: Failed.")
        return

    logger.info("[Worker] cleanup_stale_players: Done.")


@broker.task(schedule=[{"cron": "0 */4 * * *"}])
async def notify_rank_changes(
    storage: StorageDep, player_service: PlayerServiceDep
) -> None:
    """Poll watched players and push their rank moves (every four hours).

    Four-hourly rather than daily because a rank move is only interesting while
    the player still remembers the game that caused it. The cost is bounded by
    the number of *subscribed* players, not by the user base.

    Pruning runs even when nothing can be delivered: a host without credentials
    still collects registrations, and letting dead rows accumulate there would
    hand the poller a work list of devices that left months ago.
    """
    sender = build_push_sender()
    if sender is None:
        logger.debug("[Worker] notify_rank_changes: push disabled, skipping.")
        return

    push_service = PushService(storage, player_service, sender)
    try:
        await push_service.prune_stale_subscriptions()
        await push_service.notify_rank_changes()
    except Exception:  # noqa: BLE001
        logger.exception("[Worker] notify_rank_changes: Failed.")


@broker.task(schedule=[{"cron": "0 7 * * *"}])
async def notify_hero_changes(
    storage: StorageDep,
    player_service: PlayerServiceDep,
    service: PatchNotesServiceDep,
) -> None:
    """Announce the newest patch to the devices whose heroes it changed.

    Daily rather than four-hourly: a patch is news for a day, and one run a day
    bounds the blast radius to one push per patch per device on top of the
    per-device dedup. 07:00 sits after ``snapshot_hero_stats`` at 05:00 and
    lands mid-morning in Europe. There is no globally civil hour for a fixed
    UTC send; a timezone column on the subscription is the upgrade path if it
    ever matters.

    English only. ``entry.hero`` resolves most reliably there and the hero
    *keys* are locale-independent — only the message text is localised, per
    device.
    """
    sender = build_push_sender()
    if sender is None:
        logger.debug("[Worker] notify_hero_changes: push disabled, skipping.")
        return

    try:
        patch_notes, _, _ = await service.list_patch_notes(
            # The key must name the limit: "/patch-notes" is the full public list.
            Locale.ENGLISH_US,
            cache_key="/patch-notes?limit=1",
            limit=1,
        )
        if not patch_notes:
            logger.warning("[Worker] notify_hero_changes: no patch notes.")
            return

        await PushService(storage, player_service, sender).notify_hero_changes(
            patch_notes[0]
        )
    except Exception:  # noqa: BLE001
        logger.exception("[Worker] notify_hero_changes: Failed.")


@broker.task(schedule=[{"cron": "0 * * * *"}])
async def notify_weekly_recaps(
    storage: StorageDep, player_service: PlayerServiceDep
) -> None:
    """Send each opted-in device its weekly recap (checked hourly).

    Hourly rather than weekly because the trigger is a *local* Sunday 18:00,
    and each device's own timezone puts that in a different UTC hour. The
    job stays cheap anyway: ``PushService.notify_weekly_recaps`` filters each
    subscription on local time before it loads a single snapshot, so 23 of
    every 24 runs touch no player at all for a given device.
    """
    sender = build_push_sender()
    if sender is None:
        logger.debug("[Worker] notify_weekly_recaps: push disabled, skipping.")
        return

    try:
        await PushService(storage, player_service, sender).notify_weekly_recaps()
    except Exception:  # noqa: BLE001
        logger.exception("[Worker] notify_weekly_recaps: Failed.")


@broker.task(schedule=[{"cron": "0 5 * * *"}])
async def snapshot_hero_stats(service: HeroServiceDep) -> None:
    """Record the daily hero stats reading (runs daily at 05:00 UTC).

    05:00 rather than 03:00 so it never overlaps ``cleanup_stale_players``:
    both are cheap, but this one holds the Blizzard throttle for the length of
    27 sequential requests and there is no reason to run it beside a job
    hammering the same database.

    Failures of individual regions are handled inside the service — this task
    only exists to put it on a schedule.
    """
    await service.record_hero_stats_snapshots()


# ─── Task registry (used by ValkeyTaskQueue for dispatch) ────────────────────

TASK_MAP.update(
    {
        "refresh_heroes": refresh_heroes,
        "refresh_hero": refresh_hero,
        "refresh_roles": refresh_roles,
        "refresh_maps": refresh_maps,
        "refresh_gamemodes": refresh_gamemodes,
        "refresh_patch_notes": refresh_patch_notes,
        "refresh_player_profile": refresh_player_profile,
    }
)
