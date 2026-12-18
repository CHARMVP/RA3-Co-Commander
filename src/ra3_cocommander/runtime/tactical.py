"""Multi-squad LeaseManager and deterministic tactical state machine runner."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field

from ra3_cocommander.ipc.models import ControlOwner, FriendlyUnit, StateSnapshot
from ra3_cocommander.ipc.pipe_client import Win32PipeClient
from ra3_cocommander.knowledge.loader import KnowledgeBase, MapZone
from ra3_cocommander.micro.controllers import (
    FocusFireController,
    MicroCommand,
    PullLowHpController,
)


class SquadSelector(BaseModel):
    roles: list[str] = Field(default_factory=list)
    unit_types: list[str] = Field(default_factory=list)
    min_count: int = Field(default=1, ge=1)
    max_count: int = Field(default=8, ge=1, le=64)


class TacticalTask(BaseModel):
    task_id: str = Field(default_factory=lambda: f"task_{uuid.uuid4().hex[:8]}")
    task_type: Literal["defend_area", "rally_and_assault", "retreat_regroup"]
    squad_selector: SquadSelector = Field(default_factory=SquadSelector)
    zone: str
    retreat_zone: str = "main_rally"
    micro_skill: Literal["micro-pull-low-hp", "micro-focus-fire-priority", "combined"] = "combined"
    micro_params: dict[str, Any] = Field(default_factory=dict)
    allow_chase: bool = False
    ttl_frames: int = Field(default=450, ge=30, le=3600)


@dataclass
class ActiveTask:
    task: TacticalTask
    lease_id: str
    zone: MapZone
    retreat_zone: MapZone
    unit_ids: list[int]
    pull_ctrl: PullLowHpController | None = None
    focus_ctrl: FocusFireController | None = None
    initial_order_sent: bool = False
    orders_dispatched: int = 0
    status: str = "active"
    notes: list[str] = field(default_factory=list)


class TacticalRunner:
    """Manages multi-squad leases and drives tactical + micro loops over Named Pipe IPC."""

    def __init__(
        self,
        client: Win32PipeClient,
        kb: KnowledgeBase,
        *,
        map_id: str = "skirmish_template",
    ) -> None:
        self.client = client
        self.kb = kb
        self.map_id = map_id
        self.active_tasks: dict[str, ActiveTask] = {}

    def _select_native_ai_units(
        self, snapshot: StateSnapshot, selector: SquadSelector, target_zone: MapZone
    ) -> list[int]:
        candidates: list[tuple[float, FriendlyUnit]] = []
        for u in snapshot.friendly_units:
            # Strict invariant: NEVER select PLAYER or already-leased units.
            if u.owner != ControlOwner.NATIVE_AI:
                continue
            roles = self.kb.unit_roles(u.unit_type)
            if "economy" in roles or "harvester" in roles:
                continue
            if selector.unit_types and u.unit_type not in selector.unit_types:
                continue
            if selector.roles and not any(r in roles for r in selector.roles):
                continue
            dist = math.hypot(u.x - target_zone.x, u.y - target_zone.y)
            candidates.append((dist, u))

        candidates.sort(key=lambda item: item[0])
        return [u.id for _, u in candidates[: selector.max_count]]

    def start_task(self, task: TacticalTask, snapshot: StateSnapshot) -> tuple[bool, str, ActiveTask | None]:
        zone = self.kb.resolve_zone(task.zone, self.map_id)
        if zone is None:
            return False, f"unknown_zone:{task.zone}", None
        retreat = self.kb.resolve_zone(task.retreat_zone, self.map_id) or zone

        selected = self._select_native_ai_units(snapshot, task.squad_selector, zone)
        if len(selected) < task.squad_selector.min_count:
            return (
                False,
                f"insufficient_native_ai_units(found={len(selected)}, need={task.squad_selector.min_count})",
                None,
            )

        lease_id = f"lease_{task.task_id}"
        ack = self.client.lease_acquire(lease_id, task.task_id, selected, ttl_frames=task.ttl_frames)
        if not ack.accepted or not ack.leased_units:
            return False, f"bridge_rejected_lease:{ack.reason}", None

        pull_ctrl = None
        focus_ctrl = None
        if task.micro_skill in ("micro-pull-low-hp", "combined"):
            pull_ctrl = PullLowHpController(
                retreat,
                retreat_hp_ratio=float(task.micro_params.get("retreat_hp_ratio", 0.30)),
                reengage_hp_ratio=float(task.micro_params.get("reengage_hp_ratio", 0.55)),
                min_order_interval_s=float(task.micro_params.get("min_order_interval_s", 0.30)),
            )
        if task.micro_skill in ("micro-focus-fire-priority", "combined"):
            focus_ctrl = FocusFireController(
                self.kb,
                low_hp_bonus=float(task.micro_params.get("low_hp_bonus", 30.0)),
                max_engage_distance=float(task.micro_params.get("max_engage_distance", 420.0)),
                min_order_interval_s=float(task.micro_params.get("min_order_interval_s", 0.35)),
            )

        active = ActiveTask(
            task=task,
            lease_id=lease_id,
            zone=zone,
            retreat_zone=retreat,
            unit_ids=list(ack.leased_units),
            pull_ctrl=pull_ctrl,
            focus_ctrl=focus_ctrl,
        )
        self.active_tasks[task.task_id] = active
        return True, "ok", active

    def step(self, snapshot: StateSnapshot, *, now: float | None = None) -> list[tuple[str, MicroCommand, int]]:
        """Evaluate all active tactical tasks and micro controllers against the latest snapshot."""
        dispatched: list[tuple[str, MicroCommand, int]] = []
        by_id = {u.id: u for u in snapshot.friendly_units}
        finished_ids: list[str] = []

        for tid, active in list(self.active_tasks.items()):
            # Keep only alive units still leased to this task (respecting player reclaim!).
            still_ours = [
                by_id[uid]
                for uid in active.unit_ids
                if uid in by_id
                and by_id[uid].owner == ControlOwner.AGENT_LEASE
                and by_id[uid].lease_id == active.lease_id
            ]
            active.unit_ids = [u.id for u in still_ours]
            if not still_ours:
                active.status = "empty_or_reclaimed"
                finished_ids.append(tid)
                continue

            cmds: list[MicroCommand] = []
            if not active.initial_order_sent:
                if active.task.task_type == "defend_area":
                    cmds.append(
                        MicroCommand(
                            unit_ids=list(active.unit_ids),
                            action="guard",
                            x=active.zone.x,
                            y=active.zone.y,
                            reason=f"defend_area({active.zone.name})",
                        )
                    )
                elif active.task.task_type == "rally_and_assault":
                    cmds.append(
                        MicroCommand(
                            unit_ids=list(active.unit_ids),
                            action="attack_move",
                            x=active.zone.x,
                            y=active.zone.y,
                            reason=f"rally_and_assault({active.zone.name})",
                        )
                    )
                elif active.task.task_type == "retreat_regroup":
                    cmds.append(
                        MicroCommand(
                            unit_ids=list(active.unit_ids),
                            action="move",
                            x=active.retreat_zone.x,
                            y=active.retreat_zone.y,
                            reason=f"retreat_regroup({active.retreat_zone.name})",
                        )
                    )
                active.initial_order_sent = True

            retreating: set[int] = set()
            if active.pull_ctrl is not None:
                cmds.extend(active.pull_ctrl.evaluate(still_ours, now=now))
                retreating = set(active.pull_ctrl.retreating_units)

            if active.focus_ctrl is not None and active.task.task_type != "retreat_regroup":
                eligible_enemies = snapshot.visible_enemies
                if not active.task.allow_chase:
                    eligible_enemies = [
                        e
                        for e in snapshot.visible_enemies
                        if math.hypot(e.x - active.zone.x, e.y - active.zone.y) <= active.zone.radius * 1.4
                    ]
                cmds.extend(
                    active.focus_ctrl.evaluate(
                        still_ours, eligible_enemies, excluded_unit_ids=retreating, now=now
                    )
                )

            for cmd in cmds:
                ack = self.client.squad_order(
                    active.lease_id,
                    cmd.action,
                    cmd.unit_ids,
                    x=cmd.x,
                    y=cmd.y,
                    target_id=cmd.target_id,
                )
                if ack.accepted:
                    active.orders_dispatched += 1
                    dispatched.append((tid, cmd, ack.applied_unit_count))

        for tid in finished_ids:
            self.active_tasks.pop(tid, None)
        return dispatched

    def cancel_task(self, task_id: str) -> bool:
        active = self.active_tasks.pop(task_id, None)
        if active is None:
            return False
        self.client.lease_release(active.lease_id)
        active.status = "cancelled"
        return True

    def estop(self, *, pause_native_ai: bool = False) -> int:
        ack = self.client.estop(pause_native_ai=pause_native_ai)
        self.active_tasks.clear()
        return ack.released_leases
