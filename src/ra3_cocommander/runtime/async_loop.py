"""Continuous 5-15 Hz asyncio L3 tactical/micro runtime with auto-heartbeat and lease renewal."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from ra3_cocommander.ipc.models import StateSnapshot
from ra3_cocommander.ipc.pipe_client import AsyncPipeClient
from ra3_cocommander.knowledge.loader import KnowledgeBase
from ra3_cocommander.micro.controllers import MicroCommand
from ra3_cocommander.state.world_state import BattleEvent, WorldStateStore

from .tactical import ActiveTask, BuildAction, TacticalRunner, TacticalTask

EventHandler = Callable[[BattleEvent, StateSnapshot], Awaitable[None] | None]


class AsyncRuntimeLoop:
    """Drives L3 at 5-15 Hz without ever blocking on L4 LLM calls."""

    def __init__(
        self,
        client: AsyncPipeClient,
        kb: KnowledgeBase,
        world_state: WorldStateStore,
        *,
        map_id: str = "skirmish_template",
        tick_hz: float = 10.0,
        heartbeat_interval_s: float = 0.40,
        use_push: bool = True,
        on_event: EventHandler | None = None,
    ) -> None:
        self.client = client
        self.kb = kb
        self.world_state = world_state
        self.runner = TacticalRunner(None, kb, map_id=map_id)
        self.tick_hz = max(5.0, min(15.0, tick_hz))
        self.heartbeat_interval_s = heartbeat_interval_s
        self.use_push = use_push
        self.on_event = on_event

        zones = kb.maps.get(map_id)
        if zones:
            self.world_state.set_protected_zones(zones)

        self._running = False
        self._tick_task: asyncio.Task[None] | None = None
        self._hb_task: asyncio.Task[None] | None = None
        self.tick_count = 0
        self.total_orders_dispatched = 0
        self.leases_renewed = 0
        self.last_estop_latency_ms: float | None = None
        self.recent_orders: list[tuple[str, MicroCommand]] = []

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        if self.use_push:
            await self.client.subscribe_push(True)
        # Ensure we have an initial snapshot immediately.
        snap = await self.client.get_snapshot()
        self.world_state.update(snap)
        self._tick_task = asyncio.create_task(self._tick_loop(), name="ra3cc-l3-tick")
        self._hb_task = asyncio.create_task(self._heartbeat_loop(), name="ra3cc-l3-hb")

    async def stop(self) -> None:
        self._running = False
        for t in (self._tick_task, self._hb_task):
            if t is not None:
                t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass
        self._tick_task = None
        self._hb_task = None

    async def start_task(
        self, task: TacticalTask, snapshot: StateSnapshot | None = None
    ) -> tuple[bool, str, ActiveTask | None]:
        snap = snapshot or self.world_state.latest or await self.client.get_snapshot()
        ok, reason, zone, retreat, selected = self.runner.prepare_task_lease(task, snap)
        if not ok or zone is None or retreat is None:
            return False, reason, None
        lease_id = f"lease_{task.task_id}"
        ack = await self.client.lease_acquire(lease_id, task.task_id, selected, ttl_frames=task.ttl_frames)
        if not ack.accepted or not ack.leased_units:
            return False, f"bridge_rejected_lease:{ack.reason}", None
        active = self.runner.register_leased_task(task, lease_id, zone, retreat, list(ack.leased_units), snap)
        return True, "ok", active

    async def update_task_params(self, task_id: str, params: dict[str, Any]) -> bool:
        return self.runner.update_task_params(task_id, params)

    async def execute_build_action(
        self, action: BuildAction, snapshot: StateSnapshot | None = None
    ) -> tuple[bool, str]:
        snap = snapshot or self.world_state.latest or await self.client.get_snapshot()
        ok, note, params = self.runner.resolve_build_action(action, snap)
        if not ok:
            return False, note
        ack = await self.client.build_order(
            params["op"],
            structure=params["structure"],
            producer_id=params["producer_id"],
            template_id=params["template_id"],
            slot_or_count=params["slot_or_count"],
            x=params["x"],
            y=params["y"],
            z=params["z"],
            angle=params["angle"],
        )
        return ack.accepted, (ack.reason or note)

    async def cancel_task(self, task_id: str) -> bool:
        active = self.runner.active_tasks.pop(task_id, None)
        if active is None:
            return False
        await self.client.lease_release(active.lease_id)
        active.status = "cancelled"
        return True

    async def estop(self, *, pause_native_ai: bool = False) -> int:
        t0 = time.perf_counter()
        ack = await self.client.estop(pause_native_ai=pause_native_ai)
        self.runner.active_tasks.clear()
        self.last_estop_latency_ms = (time.perf_counter() - t0) * 1000.0
        return ack.released_leases

    async def _dispatch_event(self, ev: BattleEvent, snap: StateSnapshot) -> None:
        if self.on_event is None:
            return
        res = self.on_event(ev, snap)
        if asyncio.iscoroutine(res):
            await res

    async def _heartbeat_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(self.heartbeat_interval_s)
                if not self._running:
                    break
                await self.client.heartbeat()
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(0.1)

    async def _tick_loop(self) -> None:
        period = 1.0 / self.tick_hz
        while self._running:
            t0 = time.monotonic()
            try:
                # Drain any pushed bridge game events first.
                bridge_events: list[BattleEvent] = []
                while not self.client.events.empty():
                    gev = self.client.events.get_nowait()
                    bridge_events.append(self.world_state.ingest_bridge_event(gev))

                # Consume freshest pushed snapshot, or poll if none arrived yet.
                snap: StateSnapshot | None = None
                while not self.client.snapshots.empty():
                    snap = self.client.snapshots.get_nowait()
                if snap is None:
                    snap = await self.client.get_snapshot()

                derived_events = self.world_state.update(snap)

                # Automatic lease renewal before TTL expiry.
                for active in self.runner.leases_needing_renewal(snap.frame):
                    ack = await self.client.lease_renew(active.lease_id, ttl_frames=active.task.ttl_frames)
                    if ack.accepted:
                        active.last_renewed_frame = snap.frame
                        self.leases_renewed += 1

                # Evaluate tactical state machines and deterministic micro controllers.
                planned, to_release = self.runner.plan_step(snap)
                for active, cmd in planned:
                    ack = await self.client.squad_order(
                        active.lease_id,
                        cmd.action,
                        cmd.unit_ids,
                        x=cmd.x,
                        y=cmd.y,
                        target_id=cmd.target_id,
                        ability_msg_kind=cmd.ability_msg_kind,
                    )
                    if ack.accepted:
                        active.orders_dispatched += 1
                        self.total_orders_dispatched += 1
                        self.recent_orders.append((active.task.task_id, cmd))
                        if len(self.recent_orders) > 50:
                            self.recent_orders = self.recent_orders[-50:]

                for active in to_release:
                    await self.client.lease_release(active.lease_id)

                # Emit task completion / empty-reclaim events to L4.
                while self.runner.completed_task_events:
                    tid, st = self.runner.completed_task_events.pop(0)
                    derived_events.append(
                        BattleEvent(
                            event_type="task_finished",
                            frame=snap.frame,
                            detail=f"Task {tid} ended with status={st}",
                            priority="high",
                        )
                    )

                for ev in bridge_events + derived_events:
                    await self._dispatch_event(ev, snap)

                self.tick_count += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(0.05)

            elapsed = time.monotonic() - t0
            if elapsed < period:
                await asyncio.sleep(period - elapsed)
