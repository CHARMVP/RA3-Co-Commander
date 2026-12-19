"""Multi-squad LeaseManager and deterministic tactical state machine runner."""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field

from ra3_cocommander.ipc.models import ControlOwner, FriendlyUnit, OreNode, StateSnapshot
from ra3_cocommander.ipc.pipe_client import Win32PipeClient
from ra3_cocommander.knowledge.loader import KnowledgeBase, MapZone
from ra3_cocommander.micro.controllers import (
    FocusFireController,
    MicroCommand,
    PullLowHpController,
    SecondaryAbilityController,
)


class SquadSelector(BaseModel):
    roles: list[str] = Field(default_factory=list)
    unit_types: list[str] = Field(default_factory=list)
    min_count: int = Field(default=1, ge=1)
    max_count: int = Field(default=8, ge=1, le=64)


class TacticalTask(BaseModel):
    task_id: str = Field(default_factory=lambda: f"task_{uuid.uuid4().hex[:8]}")
    task_type: Literal["defend_area", "rally_and_assault", "flank_harass", "retreat_regroup", "scout_recon"]
    squad_selector: SquadSelector = Field(default_factory=SquadSelector)
    zone: str
    retreat_zone: str = "main_rally"
    micro_skill: Literal[
        "micro-pull-low-hp",
        "micro-focus-fire-priority",
        "micro-secondary-ability",
        "combined",
    ] = "combined"
    micro_params: dict[str, Any] = Field(default_factory=dict)
    allow_chase: bool = False
    ttl_frames: int = Field(default=450, ge=30, le=3600)


class BuildAction(BaseModel):
    """Low-level Agent primitive for direct building & OreNode Refinery placement."""

    op: Literal[
        "build_refinery_at_ore",
        "queue_structure",
        "place_structure",
        "cancel_structure",
        "sell_structure",
        "queue_unit",
    ]
    structure: str = ""  # refinery | power_plant | barracks | war_factory | airfield | naval_yard
    zone: str | None = None
    prefer_water: bool = False
    producer_id: int = 0
    template_id: int = 0
    slot_or_count: int = 1
    x: float | None = None
    y: float | None = None
    z: float = 0.0
    angle: float = 0.0


@dataclass
class ActiveTask:
    task: TacticalTask
    lease_id: str
    zone: MapZone
    retreat_zone: MapZone
    unit_ids: list[int]
    pull_ctrl: PullLowHpController | None = None
    focus_ctrl: FocusFireController | None = None
    ability_ctrl: SecondaryAbilityController | None = None
    phase: str = "init"  # init | defending | rallying | assaulting | flanking | harassing | scouting | evading | retreating | completed
    started_frame: int = 0
    last_renewed_frame: int = 0
    flank_waypoint: tuple[float, float] | None = None
    recon_waypoints: list[tuple[str, float, float]] = field(default_factory=list)
    recon_index: int = 0
    last_recon_order_s: float = -1e9
    orders_dispatched: int = 0
    status: str = "active"
    notes: list[str] = field(default_factory=list)


class TacticalRunner:
    """Manages multi-squad leases and drives tactical + micro state machines over IPC."""

    def __init__(
        self,
        client: Win32PipeClient | None,
        kb: KnowledgeBase,
        *,
        map_id: str = "skirmish_template",
    ) -> None:
        self.client = client
        self.kb = kb
        self.map_id = map_id
        self.active_tasks: dict[str, ActiveTask] = {}
        self.completed_task_events: list[tuple[str, str]] = []  # (task_id, terminal_status)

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

    def prepare_task_lease(
        self, task: TacticalTask, snapshot: StateSnapshot
    ) -> tuple[bool, str, MapZone | None, MapZone | None, list[int]]:
        zone = self.kb.resolve_zone(task.zone, self.map_id)
        if zone is None:
            return False, f"unknown_zone:{task.zone}", None, None, []
        retreat = self.kb.resolve_zone(task.retreat_zone, self.map_id) or zone
        selected = self._select_native_ai_units(snapshot, task.squad_selector, zone)
        if len(selected) < task.squad_selector.min_count:
            return (
                False,
                f"insufficient_native_ai_units(found={len(selected)}, need={task.squad_selector.min_count})",
                None,
                None,
                [],
            )
        return True, "ok", zone, retreat, selected

    def register_leased_task(
        self,
        task: TacticalTask,
        lease_id: str,
        zone: MapZone,
        retreat: MapZone,
        leased_units: list[int],
        snapshot: StateSnapshot,
    ) -> ActiveTask:
        pull_ctrl = None
        focus_ctrl = None
        ability_ctrl = None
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
        if task.micro_skill in ("micro-secondary-ability", "combined"):
            ability_ctrl = SecondaryAbilityController(
                self.kb,
                defensive_hp_ratio=float(task.micro_params.get("defensive_hp_ratio", 0.45)),
                offensive_target_hp_ratio=float(task.micro_params.get("offensive_target_hp_ratio", 0.65)),
                ability_range=float(task.micro_params.get("ability_range", 280.0)),
                cooldown_s=float(task.micro_params.get("ability_cooldown_s", 10.0)),
            )

        flank_wp: tuple[float, float] | None = None
        if task.task_type == "flank_harass":
            by_id = {u.id: u for u in snapshot.friendly_units}
            squad = [by_id[uid] for uid in leased_units if uid in by_id]
            if squad:
                sx = sum(u.x for u in squad) / len(squad)
                sy = sum(u.y for u in squad) / len(squad)
                mx = (sx + zone.x) * 0.5
                my = (sy + zone.y) * 0.5
                dx = zone.x - sx
                dy = zone.y - sy
                norm = max(1.0, math.hypot(dx, dy))
                offset = float(task.micro_params.get("flank_offset", 350.0))
                flank_wp = (mx - (dy / norm) * offset, my + (dx / norm) * offset)

        recon_wps: list[tuple[str, float, float]] = []
        if task.task_type == "scout_recon":
            recon_wps.append((zone.name, zone.x, zone.y))
            for zname in ("center_choke", "north_ore", "south_ore", "enemy_base"):
                if zname == zone.name:
                    continue
                zobj = self.kb.resolve_zone(zname, self.map_id)
                if zobj is not None:
                    recon_wps.append((zobj.name, zobj.x, zobj.y))

        active = ActiveTask(
            task=task,
            lease_id=lease_id,
            zone=zone,
            retreat_zone=retreat,
            unit_ids=list(leased_units),
            pull_ctrl=pull_ctrl,
            focus_ctrl=focus_ctrl,
            ability_ctrl=ability_ctrl,
            started_frame=snapshot.frame,
            last_renewed_frame=snapshot.frame,
            flank_waypoint=flank_wp,
            recon_waypoints=recon_wps,
        )
        self.active_tasks[task.task_id] = active
        return active

    def resolve_build_action(
        self, action: BuildAction, snapshot: StateSnapshot
    ) -> tuple[bool, str, dict[str, Any]]:
        """Resolves producer_id & exact OreNode placement coordinates for low-level build primitives."""
        producer_id = action.producer_id
        if producer_id == 0 and snapshot.producers:
            producer_id = snapshot.producers[0]

        x = action.x
        y = action.y
        z = action.z
        angle = action.angle
        chosen_node: OreNode | None = None

        if action.op == "build_refinery_at_ore" and (x is None or y is None):
            free_nodes = [n for n in snapshot.ore_nodes if not n.occupied]
            if snapshot.ore_nodes and not free_nodes:
                return False, "no_free_ore_node", {}
            if free_nodes:
                candidates = free_nodes
                if action.zone:
                    by_zone = [n for n in candidates if n.zone_name == action.zone]
                    if by_zone:
                        candidates = by_zone
                if action.prefer_water:
                    water_only = [n for n in candidates if n.is_water]
                    if water_only:
                        candidates = water_only
                ref_zone = self.kb.resolve_zone(action.zone, self.map_id) if action.zone else None
                if ref_zone is not None:
                    candidates.sort(key=lambda n: math.hypot(n.x - ref_zone.x, n.y - ref_zone.y))
                chosen_node = candidates[0]
                x, y, z, angle = chosen_node.x, chosen_node.y, chosen_node.z, chosen_node.angle
            elif action.zone:
                zobj = self.kb.resolve_zone(action.zone, self.map_id)
                if zobj is not None:
                    x, y = zobj.x, zobj.y

        return True, (f"ore_node:{chosen_node.zone_name}" if chosen_node else "ok"), {
            "op": action.op,
            "structure": action.structure or ("refinery" if action.op == "build_refinery_at_ore" else ""),
            "producer_id": producer_id,
            "template_id": action.template_id,
            "slot_or_count": action.slot_or_count,
            "x": x,
            "y": y,
            "z": z,
            "angle": angle,
        }

    def execute_build_action(self, action: BuildAction, snapshot: StateSnapshot) -> tuple[bool, str]:
        assert self.client is not None, "Sync client required for execute_build_action()"
        ok, note, params = self.resolve_build_action(action, snapshot)
        if not ok:
            return False, note
        ack = self.client.build_order(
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

    def start_task(self, task: TacticalTask, snapshot: StateSnapshot) -> tuple[bool, str, ActiveTask | None]:
        assert self.client is not None, "Sync client required for start_task()"
        ok, reason, zone, retreat, selected = self.prepare_task_lease(task, snapshot)
        if not ok or zone is None or retreat is None:
            return False, reason, None

        lease_id = f"lease_{task.task_id}"
        ack = self.client.lease_acquire(lease_id, task.task_id, selected, ttl_frames=task.ttl_frames)
        if not ack.accepted or not ack.leased_units:
            return False, f"bridge_rejected_lease:{ack.reason}", None

        active = self.register_leased_task(task, lease_id, zone, retreat, list(ack.leased_units), snapshot)
        return True, "ok", active

    def update_task_params(self, task_id: str, params: dict[str, Any]) -> bool:
        active = self.active_tasks.get(task_id)
        if active is None:
            return False
        if "allow_chase" in params:
            active.task.allow_chase = bool(params["allow_chase"])
        active.task.micro_params.update(params)
        if active.pull_ctrl is not None:
            if "retreat_hp_ratio" in params:
                active.pull_ctrl.retreat_hp_ratio = max(0.10, min(0.60, float(params["retreat_hp_ratio"])))
            if "reengage_hp_ratio" in params:
                active.pull_ctrl.reengage_hp_ratio = max(0.30, min(0.90, float(params["reengage_hp_ratio"])))
        if active.focus_ctrl is not None:
            if "low_hp_bonus" in params:
                active.focus_ctrl.low_hp_bonus = float(params["low_hp_bonus"])
            if "max_engage_distance" in params:
                active.focus_ctrl.max_engage_distance = float(params["max_engage_distance"])
        if active.ability_ctrl is not None:
            if "defensive_hp_ratio" in params:
                active.ability_ctrl.defensive_hp_ratio = float(params["defensive_hp_ratio"])
            if "ability_cooldown_s" in params:
                active.ability_ctrl.cooldown_s = float(params["ability_cooldown_s"])
        return True

    def plan_step(
        self, snapshot: StateSnapshot, *, now: float | None = None
    ) -> tuple[list[tuple[ActiveTask, MicroCommand]], list[ActiveTask]]:
        """Pure deterministic evaluation returning (commands_to_send, tasks_to_release)."""
        planned: list[tuple[ActiveTask, MicroCommand]] = []
        to_release: list[ActiveTask] = []
        by_id = {u.id: u for u in snapshot.friendly_units}
        finished_ids: list[str] = []

        for tid, active in list(self.active_tasks.items()):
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
                self.completed_task_events.append((tid, active.status))
                finished_ids.append(tid)
                continue

            cmds: list[MicroCommand] = []
            ttype = active.task.task_type

            # --- Tactical state machines ---
            if ttype == "defend_area":
                if active.phase == "init":
                    cmds.append(
                        MicroCommand(
                            unit_ids=list(active.unit_ids),
                            action="guard",
                            x=active.zone.x,
                            y=active.zone.y,
                            reason=f"defend_area({active.zone.name})",
                        )
                    )
                    active.phase = "defending"

            elif ttype == "rally_and_assault":
                cx = sum(u.x for u in still_ours) / len(still_ours)
                cy = sum(u.y for u in still_ours) / len(still_ours)
                rally_radius = float(active.task.micro_params.get("rally_radius", 180.0))
                rally_timeout = int(active.task.micro_params.get("rally_timeout_frames", 45))
                assembled = sum(1 for u in still_ours if math.hypot(u.x - cx, u.y - cy) <= rally_radius)
                ready = (assembled * 3 >= len(still_ours) * 2) or (
                    (snapshot.frame - active.started_frame) >= rally_timeout
                )
                if active.phase == "init":
                    if ready:
                        cmds.append(
                            MicroCommand(
                                unit_ids=list(active.unit_ids),
                                action="attack_move",
                                x=active.zone.x,
                                y=active.zone.y,
                                reason=f"rally_and_assault:assault({active.zone.name})",
                            )
                        )
                        active.phase = "assaulting"
                    else:
                        cmds.append(
                            MicroCommand(
                                unit_ids=list(active.unit_ids),
                                action="move",
                                x=cx,
                                y=cy,
                                reason="rally_and_assault:rally",
                            )
                        )
                        active.phase = "rallying"
                elif active.phase == "rallying" and ready:
                    cmds.append(
                        MicroCommand(
                            unit_ids=list(active.unit_ids),
                            action="attack_move",
                            x=active.zone.x,
                            y=active.zone.y,
                            reason=f"rally_and_assault:assault({active.zone.name})",
                        )
                    )
                    active.phase = "assaulting"

            elif ttype == "flank_harass":
                cx = sum(u.x for u in still_ours) / len(still_ours)
                cy = sum(u.y for u in still_ours) / len(still_ours)
                nearby_enemies = [
                    e for e in snapshot.visible_enemies if math.hypot(e.x - cx, e.y - cy) <= 360.0
                ]
                abort_ratio = float(active.task.micro_params.get("abort_threat_ratio", 1.5))
                if active.phase in ("flanking", "harassing") and len(nearby_enemies) > len(still_ours) * abort_ratio:
                    cmds.append(
                        MicroCommand(
                            unit_ids=list(active.unit_ids),
                            action="move",
                            x=active.retreat_zone.x,
                            y=active.retreat_zone.y,
                            reason="flank_harass:abort_heavy_interception",
                        )
                    )
                    active.phase = "retreating"
                elif active.phase == "init":
                    if active.flank_waypoint is not None:
                        cmds.append(
                            MicroCommand(
                                unit_ids=list(active.unit_ids),
                                action="move",
                                x=active.flank_waypoint[0],
                                y=active.flank_waypoint[1],
                                reason="flank_harass:flank_waypoint",
                            )
                        )
                        active.phase = "flanking"
                    else:
                        cmds.append(
                            MicroCommand(
                                unit_ids=list(active.unit_ids),
                                action="attack_move",
                                x=active.zone.x,
                                y=active.zone.y,
                                reason=f"flank_harass:strike({active.zone.name})",
                            )
                        )
                        active.phase = "harassing"
                elif active.phase == "flanking" and active.flank_waypoint is not None:
                    if math.hypot(cx - active.flank_waypoint[0], cy - active.flank_waypoint[1]) <= 160.0:
                        cmds.append(
                            MicroCommand(
                                unit_ids=list(active.unit_ids),
                                action="attack_move",
                                x=active.zone.x,
                                y=active.zone.y,
                                reason=f"flank_harass:strike({active.zone.name})",
                            )
                        )
                        active.phase = "harassing"

            elif ttype == "scout_recon":
                t_now = time.monotonic() if now is None else now
                # For infantry scouts, enable Hold-Position stance (固守模式) once so they
                # can still fight back in range without chasing into enemy defenses.
                if active.phase == "init":
                    infantry_scouts = [
                        u.id for u in still_ours if "infantry" in self.kb.unit_roles(u.unit_type)
                    ]
                    if infantry_scouts:
                        cmds.append(
                            MicroCommand(
                                unit_ids=infantry_scouts,
                                action="stance_hold_position",
                                reason="scout_recon:hold_position_stance",
                            )
                        )
                evade_radius = float(active.task.micro_params.get("evade_radius", 340.0))
                evade_step = float(active.task.micro_params.get("evade_step", 320.0))
                min_interval = float(active.task.micro_params.get("min_order_interval_s", 0.30))
                cx = sum(u.x for u in still_ours) / len(still_ours)
                cy = sum(u.y for u in still_ours) / len(still_ours)
                threats = [
                    e for e in snapshot.visible_enemies if math.hypot(e.x - cx, e.y - cy) <= evade_radius
                ]
                low_hp_scout = any(u.hp_ratio < 0.70 for u in still_ours)
                if threats or low_hp_scout:
                    if t_now - active.last_recon_order_s >= min_interval:
                        if threats:
                            ex = sum(e.x for e in threats) / len(threats)
                            ey = sum(e.y for e in threats) / len(threats)
                            dx = cx - ex
                            dy = cy - ey
                            norm = math.hypot(dx, dy)
                            if norm < 1.0:
                                dx = active.retreat_zone.x - cx
                                dy = active.retreat_zone.y - cy
                                norm = max(1.0, math.hypot(dx, dy))
                            # Blend 75% pure away-from-fire vector + 25% toward safe retreat zone
                            rx = active.retreat_zone.x - cx
                            ry = active.retreat_zone.y - cy
                            rnorm = max(1.0, math.hypot(rx, ry))
                            vx = 0.75 * (dx / norm) + 0.25 * (rx / rnorm)
                            vy = 0.75 * (dy / norm) + 0.25 * (ry / rnorm)
                            vnorm = max(1.0, math.hypot(vx, vy))
                            tx = max(50.0, cx + (vx / vnorm) * evade_step)
                            ty = max(50.0, cy + (vy / vnorm) * evade_step)
                        else:
                            tx, ty = active.retreat_zone.x, active.retreat_zone.y
                        cmds.append(
                            MicroCommand(
                                unit_ids=list(active.unit_ids),
                                action="move",
                                x=tx,
                                y=ty,
                                reason="scout_recon:evade_enemy_fire",
                            )
                        )
                        active.phase = "evading"
                        active.last_recon_order_s = t_now
                        # Advance past hot waypoint so the scout curves around fire next tick
                        if active.recon_waypoints:
                            active.recon_index = (active.recon_index + 1) % len(active.recon_waypoints)
                else:
                    if active.recon_waypoints:
                        wp_name, wx, wy = active.recon_waypoints[active.recon_index]
                        if math.hypot(cx - wx, cy - wy) <= 180.0:
                            active.recon_index = (active.recon_index + 1) % len(active.recon_waypoints)
                            wp_name, wx, wy = active.recon_waypoints[active.recon_index]
                            active.phase = "init"  # force issuing next waypoint immediately
                        if active.phase != "scouting" and (t_now - active.last_recon_order_s >= min_interval):
                            cmds.append(
                                MicroCommand(
                                    unit_ids=list(active.unit_ids),
                                    action="move",
                                    x=wx,
                                    y=wy,
                                    reason=f"scout_recon:patrol({wp_name})",
                                )
                            )
                            active.phase = "scouting"
                            active.last_recon_order_s = t_now

            elif ttype == "retreat_regroup":
                if active.phase == "init":
                    cmds.append(
                        MicroCommand(
                            unit_ids=list(active.unit_ids),
                            action="move",
                            x=active.retreat_zone.x,
                            y=active.retreat_zone.y,
                            reason=f"retreat_regroup({active.retreat_zone.name})",
                        )
                    )
                    active.phase = "retreating"
                elif active.phase == "retreating":
                    if all(
                        math.hypot(u.x - active.retreat_zone.x, u.y - active.retreat_zone.y)
                        <= active.retreat_zone.radius
                        for u in still_ours
                    ):
                        active.phase = "completed"
                        active.status = "completed"
                        self.completed_task_events.append((tid, "completed"))
                        to_release.append(active)
                        finished_ids.append(tid)
                        continue

            # --- Deterministic micro controllers ---
            retreating: set[int] = set()
            if active.pull_ctrl is not None:
                cmds.extend(active.pull_ctrl.evaluate(still_ours, now=now))
                retreating = set(active.pull_ctrl.retreating_units)

            if active.ability_ctrl is not None:
                cmds.extend(active.ability_ctrl.evaluate(still_ours, snapshot.visible_enemies, now=now))

            if active.focus_ctrl is not None and ttype != "scout_recon" and active.phase not in ("retreating", "rallying", "evading"):
                eligible_enemies = snapshot.visible_enemies
                if ttype == "defend_area" and not active.task.allow_chase:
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
                planned.append((active, cmd))

        for tid in finished_ids:
            self.active_tasks.pop(tid, None)
        return planned, to_release

    def step(self, snapshot: StateSnapshot, *, now: float | None = None) -> list[tuple[str, MicroCommand, int]]:
        """Synchronous step: evaluates all active tasks and dispatches via Win32PipeClient."""
        assert self.client is not None, "Sync client required for step()"
        planned, to_release = self.plan_step(snapshot, now=now)
        dispatched: list[tuple[str, MicroCommand, int]] = []
        for active, cmd in planned:
            ack = self.client.squad_order(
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
                dispatched.append((active.task.task_id, cmd, ack.applied_unit_count))
        for active in to_release:
            self.client.lease_release(active.lease_id)
        return dispatched

    def leases_needing_renewal(self, current_frame: int) -> list[ActiveTask]:
        due: list[ActiveTask] = []
        for active in self.active_tasks.values():
            threshold = max(30, active.task.ttl_frames // 2)
            if (current_frame - active.last_renewed_frame) >= threshold:
                due.append(active)
        return due

    def cancel_task(self, task_id: str) -> bool:
        active = self.active_tasks.pop(task_id, None)
        if active is None:
            return False
        if self.client is not None:
            self.client.lease_release(active.lease_id)
        active.status = "cancelled"
        return True

    def estop(self, *, pause_native_ai: bool = False) -> int:
        assert self.client is not None, "Sync client required for estop()"
        ack = self.client.estop(pause_native_ai=pause_native_ai)
        self.active_tasks.clear()
        return ack.released_leases
