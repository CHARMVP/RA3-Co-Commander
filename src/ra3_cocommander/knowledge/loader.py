"""Structured knowledge base loader for Vanilla RA3 v1.12 facts & control maps."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class UnitSpec:
    unit_id: str
    template: str
    faction: str
    roles: tuple[str, ...]
    cost: int
    tier: int
    secondary_ability: str


@dataclass(frozen=True)
class CounterSpec:
    unit_id: str
    strong_against: tuple[str, ...]
    weak_against: tuple[str, ...]
    base_target_priority: float


@dataclass(frozen=True)
class MapZone:
    name: str
    x: float
    y: float
    radius: float


class KnowledgeBase:
    """Single source of truth for unit stats, counter weights, map zones, and order IDs."""

    def __init__(self, repo_root: Path, profile: str = "vanilla_1.12") -> None:
        self.repo_root = Path(repo_root)
        self.profile = profile
        self.units: dict[str, UnitSpec] = {}
        self.counters: dict[str, CounterSpec] = {}
        self.maps: dict[str, dict[str, MapZone]] = {}
        self.native_orders: dict[str, int] = {}
        self.hotkeys: dict[str, str] = {}
        self.slang_to_unit: dict[str, str] = {}
        self.slang_terms: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        base = self.repo_root / "knowledge" / self.profile
        units_data = yaml.safe_load((base / "units.yaml").read_text(encoding="utf-8")) or {}
        for uid, raw in (units_data.get("units") or {}).items():
            self.units[uid] = UnitSpec(
                unit_id=uid,
                template=raw["template"],
                faction=raw["faction"],
                roles=tuple(raw.get("roles") or ()),
                cost=int(raw.get("cost", 0)),
                tier=int(raw.get("tier", 1)),
                secondary_ability=str(raw.get("secondary_ability", "")),
            )

        counters_data = yaml.safe_load((base / "counters.yaml").read_text(encoding="utf-8")) or {}
        for uid, raw in (counters_data.get("counters") or {}).items():
            self.counters[uid] = CounterSpec(
                unit_id=uid,
                strong_against=tuple(raw.get("strong_against") or ()),
                weak_against=tuple(raw.get("weak_against") or ()),
                base_target_priority=float(raw.get("base_target_priority", 50.0)),
            )

        maps_dir = base / "maps"
        if maps_dir.is_dir():
            for mf in maps_dir.glob("*.yaml"):
                mdata = yaml.safe_load(mf.read_text(encoding="utf-8")) or {}
                mid = str(mdata.get("map_id") or mf.stem)
                zones: dict[str, MapZone] = {}
                for zname, zraw in (mdata.get("zones") or {}).items():
                    zones[zname] = MapZone(
                        name=zname,
                        x=float(zraw["x"]),
                        y=float(zraw["y"]),
                        radius=float(zraw.get("radius", 250.0)),
                    )
                self.maps[mid] = zones

        ctrl_dir = self.repo_root / "config" / "controls"
        orders_file = ctrl_dir / "native_orders_1.12.yaml"
        if orders_file.is_file():
            odata = yaml.safe_load(orders_file.read_text(encoding="utf-8")) or {}
            self.native_orders = {k: int(v) for k, v in (odata.get("orders") or {}).items()}
        hk_file = ctrl_dir / "hotkeys_default.yaml"
        if hk_file.is_file():
            hdata = yaml.safe_load(hk_file.read_text(encoding="utf-8")) or {}
            self.hotkeys = {k: str(v) for k, v in (hdata.get("hotkeys") or {}).items()}

        slang_file = base / "slang.yaml"
        if slang_file.is_file():
            sdata = yaml.safe_load(slang_file.read_text(encoding="utf-8")) or {}
            for uid, raw in (sdata.get("units") or {}).items():
                for alias in (
                    [uid, raw.get("zh_official", ""), raw.get("en_official", ""), raw.get("template", "")]
                    + list(raw.get("slang") or ())
                ):
                    key = str(alias).strip().lower()
                    if key:
                        self.slang_to_unit[key] = uid
            self.slang_terms = {
                str(k): str(v) for k, v in (sdata.get("buildings_and_terms") or {}).items()
            }

    def resolve_unit_slang(self, query: str) -> str | None:
        """Resolves a Chinese/English RA3 slang term (e.g. 'PK', '冷冻', '牛蛙') to canonical unit_id."""
        q = query.strip().lower()
        if not q:
            return None
        if q in self.slang_to_unit:
            return self.slang_to_unit[q]
        # Prefer longest matching alias inside natural-language text.
        for alias in sorted(self.slang_to_unit.keys(), key=len, reverse=True):
            if len(alias) >= 2 and alias in q:
                return self.slang_to_unit[alias]
        return None

    def unit_roles(self, unit_type: str) -> tuple[str, ...]:
        spec = self.units.get(unit_type)
        return spec.roles if spec else ()

    def resolve_zone(self, zone_name: str, map_id: str = "skirmish_template") -> MapZone | None:
        return self.maps.get(map_id, {}).get(zone_name)

    def counter_summary(self, enemy_type: str) -> dict[str, Any]:
        c = self.counters.get(enemy_type)
        if not c:
            return {"unit": enemy_type, "known": False}
        return {
            "unit": enemy_type,
            "known": True,
            "strong_against": list(c.strong_against),
            "weak_against": list(c.weak_against),
            "base_target_priority": c.base_target_priority,
        }

    def target_score(
        self,
        friendly_types: list[str],
        enemy_type: str,
        enemy_hp_ratio: float,
        distance: float,
        *,
        low_hp_bonus: float = 30.0,
    ) -> float:
        """Deterministic target priority score used by focus-fire micro."""
        c = self.counters.get(enemy_type)
        score = c.base_target_priority if c else 50.0
        if c:
            if any(ft in c.weak_against for ft in friendly_types):
                score += 25.0  # our squad directly counters this enemy
            if any(ft in c.strong_against for ft in friendly_types):
                score += 15.0  # high threat to our squad
        score += (1.0 - max(0.0, min(1.0, enemy_hp_ratio))) * low_hp_bonus
        score -= distance * 0.04
        return score
