"""Pydantic models for L2 Named Pipe IPC protocol."""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class ControlOwner(str, Enum):
    PLAYER = "PLAYER"
    NATIVE_AI = "NATIVE_AI"
    AGENT_LEASE = "AGENT_LEASE"


class FriendlyUnit(BaseModel):
    id: int
    unit_type: str
    x: float
    y: float
    z: float = 0.0
    hp: float
    hp_max: float = Field(gt=0)
    owner: ControlOwner
    lease_id: str = ""
    last_order: str = "idle"

    @property
    def hp_ratio(self) -> float:
        return max(0.0, min(1.0, self.hp / self.hp_max))


class VisibleEnemy(BaseModel):
    id: int
    unit_type: str
    x: float
    y: float
    z: float = 0.0
    hp: float
    hp_max: float = Field(gt=0)

    @property
    def hp_ratio(self) -> float:
        return max(0.0, min(1.0, self.hp / self.hp_max))


class OreNode(BaseModel):
    id: int
    zone_name: str = ""
    is_water: bool = False
    occupied: bool = False
    x: float
    y: float
    z: float = 0.0
    angle: float = 0.0


class StateSnapshot(BaseModel):
    type: Literal["state_snapshot"] = "state_snapshot"
    frame: int
    seq: int = 0
    match_state: str = "skirmish"
    credits: int | None = None
    power_produced: int | None = None
    power_consumed: int | None = None
    ai_paused: bool = False
    macro_gate: Literal["advance", "hold"] = "advance"
    friendly_units: list[FriendlyUnit] = Field(default_factory=list)
    visible_enemies: list[VisibleEnemy] = Field(default_factory=list)
    ore_nodes: list[OreNode] = Field(default_factory=list)
    producers: list[int] = Field(default_factory=list)


class GameEvent(BaseModel):
    type: Literal["game_event"] = "game_event"
    event: str
    frame: int = 0
    unit_id: int | None = None
    producer_id: int | None = None
    lease_id: str | None = None
    owner: str | None = None
    x: float | None = None
    y: float | None = None
    msg_kind: int | None = None


class HelloAck(BaseModel):
    type: Literal["hello_ack"] = "hello_ack"
    protocol_version: int
    pid: int
    build_tag: str
    verified: bool
    mode: str
    singleplayer_allowed: bool = True
    active_leases: int = 0


class CmdAck(BaseModel):
    type: Literal["cmd_ack"] = "cmd_ack"
    op: str = ""
    accepted: bool
    reason: str = ""
    applied_unit_count: int = 0
    leased_units: list[int] = Field(default_factory=list)
    rejected_units: list[int] = Field(default_factory=list)
    released_leases: int = 0
    ai_paused: bool | None = None
    owner: str | None = None
    from_lease_id: str | None = None
