"""Fog-of-war-compliant WorldState store, last-seen memory, HP-rate & event extractor."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ra3_cocommander.ipc.models import (
    ControlOwner,
    FriendlyUnit,
    GameEvent,
    StateSnapshot,
    VisibleEnemy,
)
from ra3_cocommander.knowledge.loader import MapZone


@dataclass(frozen=True)
class LastSeenEnemy:
    unit: VisibleEnemy
    last_seen_frame: int


@dataclass(frozen=True)
class BattleEvent:
    event_type: str
    frame: int
    detail: str
    unit_id: int | None = None
    unit_type: str | None = None
    zone: str | None = None
    priority: str = "normal"  # "normal" | "high"


class WorldStateStore:
    """Tracks live legal snapshots, HP change rates, base-under-attack detection, and fog memory."""

    def __init__(
        self,
        memory_ttl_frames: int = 300,
        *,
        protected_zones: dict[str, MapZone] | None = None,
        base_attack_cooldown_frames: int = 45,
    ) -> None:
        self.memory_ttl_frames = memory_ttl_frames
        self.protected_zones: dict[str, MapZone] = protected_zones or {}
        self.base_attack_cooldown_frames = base_attack_cooldown_frames
        self.latest: StateSnapshot | None = None
        self._prev_friendly: dict[int, FriendlyUnit] = {}
        self._spotted_enemy_types: set[str] = set()
        self._last_seen: dict[int, LastSeenEnemy] = {}
        self._hp_rate: dict[int, float] = {}  # HP delta per frame (negative = taking damage)
        self._last_base_alert_frame: dict[str, int] = {}

    def set_protected_zones(self, zones: dict[str, MapZone]) -> None:
        self.protected_zones = dict(zones)

    def ingest_bridge_event(self, ev: GameEvent) -> BattleEvent:
        prio = "high" if ev.event in ("base_attacked", "unit_reclaimed", "lease_expired") else "normal"
        detail = f"Bridge event {ev.event}"
        if ev.unit_id is not None:
            detail += f" unit#{ev.unit_id}"
        if ev.lease_id:
            detail += f" lease={ev.lease_id}"
        return BattleEvent(
            event_type=ev.event,
            frame=ev.frame,
            detail=detail,
            unit_id=ev.unit_id,
            priority=prio,
        )

    def hp_rate(self, unit_id: int) -> float:
        return self._hp_rate.get(unit_id, 0.0)

    def units_under_fire(self) -> list[int]:
        return [uid for uid, rate in self._hp_rate.items() if rate < -0.1]

    def update(self, snapshot: StateSnapshot) -> list[BattleEvent]:
        events: list[BattleEvent] = []
        curr_friendly = {u.id: u for u in snapshot.friendly_units}
        df = max(1, snapshot.frame - self.latest.frame) if self.latest is not None else 1

        new_rates: dict[int, float] = {}
        if self.latest is not None:
            for uid, u in curr_friendly.items():
                if uid not in self._prev_friendly:
                    events.append(
                        BattleEvent(
                            event_type="unit_born",
                            frame=snapshot.frame,
                            detail=f"Friendly {u.unit_type} #{uid} entered field ({u.owner.value})",
                            unit_id=uid,
                            unit_type=u.unit_type,
                        )
                    )

            for uid, old in self._prev_friendly.items():
                if uid not in curr_friendly:
                    events.append(
                        BattleEvent(
                            event_type="unit_lost",
                            frame=snapshot.frame,
                            detail=f"Friendly {old.unit_type} #{uid} destroyed",
                            unit_id=uid,
                            unit_type=old.unit_type,
                        )
                    )
                else:
                    new = curr_friendly[uid]
                    delta = (new.hp - old.hp) / df
                    new_rates[uid] = delta
                    if old.owner == ControlOwner.AGENT_LEASE and new.owner == ControlOwner.PLAYER:
                        events.append(
                            BattleEvent(
                                event_type="unit_reclaimed",
                                frame=snapshot.frame,
                                detail=f"Player reclaimed {new.unit_type} #{uid} from lease {old.lease_id}",
                                unit_id=uid,
                                unit_type=new.unit_type,
                                priority="high",
                            )
                        )
                    if delta < -0.1:
                        self._check_zone_under_attack(snapshot.frame, new.x, new.y, new.id, events)

        self._hp_rate = new_rates

        live_enemy_ids: set[int] = set()
        for enemy in snapshot.visible_enemies:
            live_enemy_ids.add(enemy.id)
            self._last_seen[enemy.id] = LastSeenEnemy(unit=enemy, last_seen_frame=snapshot.frame)
            if enemy.unit_type not in self._spotted_enemy_types:
                self._spotted_enemy_types.add(enemy.unit_type)
                events.append(
                    BattleEvent(
                        event_type="new_enemy_type_spotted",
                        frame=snapshot.frame,
                        detail=f"Spotted enemy {enemy.unit_type} #{enemy.id}",
                        unit_id=enemy.id,
                        unit_type=enemy.unit_type,
                        priority="high",
                    )
                )
            self._check_zone_under_attack(snapshot.frame, enemy.x, enemy.y, enemy.id, events)

        # Prune expired last-seen memory (strictly non-live).
        expired_ids = [
            eid
            for eid, rec in self._last_seen.items()
            if eid not in live_enemy_ids and (snapshot.frame - rec.last_seen_frame) > self.memory_ttl_frames
        ]
        for eid in expired_ids:
            del self._last_seen[eid]

        self.latest = snapshot
        self._prev_friendly = curr_friendly
        return events

    def _check_zone_under_attack(
        self, frame: int, x: float, y: float, unit_id: int, out_events: list[BattleEvent]
    ) -> None:
        for zname, zone in self.protected_zones.items():
            if zname not in ("main_base", "north_ore", "south_ore"):
                continue
            if math.hypot(x - zone.x, y - zone.y) <= zone.radius:
                last = self._last_base_alert_frame.get(zname, -10_000)
                if frame - last >= self.base_attack_cooldown_frames:
                    self._last_base_alert_frame[zname] = frame
                    out_events.append(
                        BattleEvent(
                            event_type="base_attacked",
                            frame=frame,
                            detail=f"Zone {zname} under attack (trigger unit #{unit_id})",
                            unit_id=unit_id,
                            zone=zname,
                            priority="high",
                        )
                    )

    def live_enemies(self) -> list[VisibleEnemy]:
        return list(self.latest.visible_enemies) if self.latest else []

    def stale_last_seen_enemies(self) -> list[LastSeenEnemy]:
        if not self.latest:
            return []
        live_ids = {e.id for e in self.latest.visible_enemies}
        return [rec for eid, rec in self._last_seen.items() if eid not in live_ids]

    def summary_dict(self) -> dict[str, object]:
        if not self.latest:
            return {"status": "no_snapshot"}
        s = self.latest
        by_owner = {"PLAYER": 0, "NATIVE_AI": 0, "AGENT_LEASE": 0}
        friendly_counts: dict[str, int] = {}
        for u in s.friendly_units:
            by_owner[u.owner.value] += 1
            friendly_counts[u.unit_type] = friendly_counts.get(u.unit_type, 0) + 1
        enemy_counts: dict[str, int] = {}
        for e in s.visible_enemies:
            enemy_counts[e.unit_type] = enemy_counts.get(e.unit_type, 0) + 1
        return {
            "frame": s.frame,
            "seq": s.seq,
            "credits": s.credits,
            "power": (s.power_produced, s.power_consumed),
            "ai_paused": s.ai_paused,
            "macro_gate": s.macro_gate,
            "ownership_counts": by_owner,
            "friendly_composition": friendly_counts,
            "visible_enemy_composition": enemy_counts,
            "units_under_fire": len(self.units_under_fire()),
            "stale_enemy_memory_count": len(self.stale_last_seen_enemies()),
        }
