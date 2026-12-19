"""Deterministic local micro controllers (5-15 Hz evaluation with command throttling)."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

from ra3_cocommander.ipc.models import FriendlyUnit, VisibleEnemy
from ra3_cocommander.knowledge.loader import KnowledgeBase, MapZone


@dataclass(frozen=True)
class MicroCommand:
    unit_ids: list[int]
    action: str  # "move" | "attack_move" | "attack" | "guard" | "stop" | "ability"
    x: float = 0.0
    y: float = 0.0
    target_id: int = 0
    ability_msg_kind: int = 0
    reason: str = ""


def _dist(ax: float, ay: float, bx: float, by: float) -> float:
    return math.hypot(ax - bx, ay - by)


class PullLowHpController:
    """Deterministic survival micro: pulls damaged units back to a safe rally zone."""

    def __init__(
        self,
        retreat_zone: MapZone,
        *,
        retreat_hp_ratio: float = 0.30,
        reengage_hp_ratio: float = 0.55,
        min_order_interval_s: float = 0.30,
    ) -> None:
        self.retreat_zone = retreat_zone
        self.retreat_hp_ratio = retreat_hp_ratio
        self.reengage_hp_ratio = reengage_hp_ratio
        self.min_order_interval_s = min_order_interval_s
        self.retreating_units: set[int] = set()
        self._last_sent: dict[int, float] = {}

    def evaluate(
        self, units: list[FriendlyUnit], *, now: float | None = None
    ) -> list[MicroCommand]:
        t = time.monotonic() if now is None else now
        commands: list[MicroCommand] = []
        to_pull: list[int] = []

        alive_ids = {u.id for u in units}
        self.retreating_units.intersection_update(alive_ids)

        for u in units:
            ratio = u.hp_ratio
            if ratio < self.retreat_hp_ratio:
                self.retreating_units.add(u.id)
            elif u.id in self.retreating_units and ratio >= self.reengage_hp_ratio:
                self.retreating_units.discard(u.id)

            if u.id not in self.retreating_units:
                continue
            if _dist(u.x, u.y, self.retreat_zone.x, self.retreat_zone.y) <= self.retreat_zone.radius * 0.5:
                continue
            if t - self._last_sent.get(u.id, -1e9) < self.min_order_interval_s:
                continue
            to_pull.append(u.id)
            self._last_sent[u.id] = t

        if to_pull:
            commands.append(
                MicroCommand(
                    unit_ids=to_pull,
                    action="move",
                    x=self.retreat_zone.x,
                    y=self.retreat_zone.y,
                    reason=f"pull_low_hp(<{self.retreat_hp_ratio:.0%})",
                )
            )
        return commands


class FocusFireController:
    """Deterministic target-priority micro using counters.yaml and live visible enemies only."""

    def __init__(
        self,
        kb: KnowledgeBase,
        *,
        low_hp_bonus: float = 30.0,
        max_engage_distance: float = 420.0,
        min_order_interval_s: float = 0.35,
    ) -> None:
        self.kb = kb
        self.low_hp_bonus = low_hp_bonus
        self.max_engage_distance = max_engage_distance
        self.min_order_interval_s = min_order_interval_s
        self._last_target: dict[int, int] = {}
        self._last_sent: dict[int, float] = {}

    def evaluate(
        self,
        units: list[FriendlyUnit],
        visible_enemies: list[VisibleEnemy],
        *,
        excluded_unit_ids: set[int] | None = None,
        now: float | None = None,
    ) -> list[MicroCommand]:
        if not units or not visible_enemies:
            return []
        t = time.monotonic() if now is None else now
        excluded = excluded_unit_ids or set()
        shooters = [u for u in units if u.id not in excluded]
        if not shooters:
            return []

        cx = sum(u.x for u in shooters) / len(shooters)
        cy = sum(u.y for u in shooters) / len(shooters)
        friendly_types = [u.unit_type for u in shooters]

        best_enemy: VisibleEnemy | None = None
        best_score = -1e9
        for enemy in visible_enemies:
            d = _dist(cx, cy, enemy.x, enemy.y)
            if d > self.max_engage_distance:
                continue
            sc = self.kb.target_score(
                friendly_types,
                enemy.unit_type,
                enemy.hp_ratio,
                d,
                low_hp_bonus=self.low_hp_bonus,
            )
            if sc > best_score:
                best_score = sc
                best_enemy = enemy

        if best_enemy is None:
            return []

        ready_ids: list[int] = []
        for u in shooters:
            same_target = self._last_target.get(u.id) == best_enemy.id
            if same_target and (t - self._last_sent.get(u.id, -1e9) < self.min_order_interval_s * 3):
                continue
            if t - self._last_sent.get(u.id, -1e9) < self.min_order_interval_s:
                continue
            ready_ids.append(u.id)
            self._last_target[u.id] = best_enemy.id
            self._last_sent[u.id] = t

        if not ready_ids:
            return []
        return [
            MicroCommand(
                unit_ids=ready_ids,
                action="attack",
                target_id=best_enemy.id,
                reason=f"focus_fire({best_enemy.unit_type}#{best_enemy.id}, score={best_score:.1f})",
            )
        ]


class SecondaryAbilityController:
    """Deterministic unit secondary-ability (F-key) trigger with per-unit cooldowns."""

    DEFENSIVE_ABILITIES = frozenset(
        {"nano_deflector", "riot_shield", "evacuate_passengers", "flea_jump", "reactive_armor"}
    )
    OFFENSIVE_ABILITIES = frozenset(
        {"leech_beam", "target_painter", "shrink_ray", "magnetic_harpoon", "molotov_cocktail", "magnetic_mine"}
    )

    def __init__(
        self,
        kb: KnowledgeBase,
        *,
        defensive_hp_ratio: float = 0.45,
        offensive_target_hp_ratio: float = 0.65,
        ability_range: float = 280.0,
        cooldown_s: float = 10.0,
    ) -> None:
        self.kb = kb
        self.defensive_hp_ratio = defensive_hp_ratio
        self.offensive_target_hp_ratio = offensive_target_hp_ratio
        self.ability_range = ability_range
        self.cooldown_s = cooldown_s
        self._last_used: dict[int, float] = {}

    def evaluate(
        self,
        units: list[FriendlyUnit],
        visible_enemies: list[VisibleEnemy],
        *,
        now: float | None = None,
    ) -> list[MicroCommand]:
        if not units or not visible_enemies:
            return []
        t = time.monotonic() if now is None else now
        ability_msg = self.kb.native_orders.get("use_secondary_ability", 0)
        commands: list[MicroCommand] = []

        for u in units:
            if t - self._last_used.get(u.id, -1e9) < self.cooldown_s:
                continue
            spec = self.kb.units.get(u.unit_type)
            if not spec or not spec.secondary_ability:
                continue
            ability = spec.secondary_ability

            nearest: VisibleEnemy | None = None
            nearest_d = 1e9
            for e in visible_enemies:
                d = _dist(u.x, u.y, e.x, e.y)
                if d < nearest_d:
                    nearest_d = d
                    nearest = e
            if nearest is None or nearest_d > self.ability_range:
                continue

            if ability in self.DEFENSIVE_ABILITIES and u.hp_ratio <= self.defensive_hp_ratio:
                self._last_used[u.id] = t
                commands.append(
                    MicroCommand(
                        unit_ids=[u.id],
                        action="ability",
                        ability_msg_kind=ability_msg,
                        reason=f"ability({ability}, hp={u.hp_ratio:.0%})",
                    )
                )
            elif ability in self.OFFENSIVE_ABILITIES and (
                nearest.hp_ratio <= self.offensive_target_hp_ratio
                or "armor" in self.kb.unit_roles(nearest.unit_type)
            ):
                self._last_used[u.id] = t
                commands.append(
                    MicroCommand(
                        unit_ids=[u.id],
                        action="ability",
                        target_id=nearest.id,
                        ability_msg_kind=ability_msg,
                        reason=f"ability({ability}->{nearest.unit_type}#{nearest.id})",
                    )
                )
        return commands
