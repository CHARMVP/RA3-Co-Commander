"""Fog-of-war-compliant WorldState store, last-seen memory, and event extractor."""

from __future__ import annotations

from dataclasses import dataclass

from ra3_cocommander.ipc.models import ControlOwner, FriendlyUnit, StateSnapshot, VisibleEnemy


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


class WorldStateStore:
    """Tracks live legal snapshots and separates live visible enemies from stale fog memory."""

    def __init__(self, memory_ttl_frames: int = 300) -> None:
        self.memory_ttl_frames = memory_ttl_frames
        self.latest: StateSnapshot | None = None
        self._prev_friendly: dict[int, FriendlyUnit] = {}
        self._spotted_enemy_types: set[str] = set()
        self._last_seen: dict[int, LastSeenEnemy] = {}

    def update(self, snapshot: StateSnapshot) -> list[BattleEvent]:
        events: list[BattleEvent] = []
        curr_friendly = {u.id: u for u in snapshot.friendly_units}

        if self.latest is not None:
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
                    if old.owner == ControlOwner.AGENT_LEASE and new.owner == ControlOwner.PLAYER:
                        events.append(
                            BattleEvent(
                                event_type="unit_reclaimed",
                                frame=snapshot.frame,
                                detail=f"Player reclaimed {new.unit_type} #{uid} from lease {old.lease_id}",
                                unit_id=uid,
                                unit_type=new.unit_type,
                            )
                        )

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
                    )
                )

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
            "credits": s.credits,
            "power": (s.power_produced, s.power_consumed),
            "ai_paused": s.ai_paused,
            "macro_gate": s.macro_gate,
            "ownership_counts": by_owner,
            "friendly_composition": friendly_counts,
            "visible_enemy_composition": enemy_counts,
            "stale_enemy_memory_count": len(self.stale_last_seen_enemies()),
        }
