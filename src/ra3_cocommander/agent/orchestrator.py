"""Strategic orchestrator with on-demand Skill routing, non-blocking async LLM, guardrails, and automatic 5-stage ledger closure."""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field, ValidationError

from ra3_cocommander.ipc.models import StateSnapshot
from ra3_cocommander.knowledge.loader import KnowledgeBase
from ra3_cocommander.runtime.async_loop import AsyncRuntimeLoop
from ra3_cocommander.runtime.tactical import BuildAction, SquadSelector, TacticalRunner, TacticalTask
from ra3_cocommander.skills.router import LoadedSkill, SkillRouter
from ra3_cocommander.state.world_state import BattleEvent, WorldStateStore

from .ledger import CommandLedger


class StrategicDecision(BaseModel):
    action: Literal[
        "create_tactical_task",
        "execute_build_action",
        "update_task_params",
        "cancel_task",
        "update_delegation",
        "set_macro_policy",
        "query_unit_counter",
        "report_to_player",
        "estop",
        "reject_order",
    ]
    rationale: str = ""
    task: TacticalTask | None = None
    build_action: BuildAction | None = None
    target_task_id: str | None = None
    param_updates: dict[str, Any] = Field(default_factory=dict)
    cancel_task_id: str | None = None
    ai_paused: bool | None = None
    macro_gate: Literal["advance", "hold"] | None = None
    attach_native_ai: bool = False
    query_unit_type: str | None = None
    report_message: str | None = None
    pause_native_ai_on_estop: bool = False
    reject_reason: str | None = None


class DecisionProvider(Protocol):
    def decide(
        self,
        player_order: str,
        state_summary: dict[str, Any],
        skills: list[LoadedSkill],
        recent_feedback: list[dict[str, Any]],
    ) -> StrategicDecision: ...


class RuleBasedFallbackProvider:
    """Deterministic offline parser for Chinese/English tactical orders and LLM-timeout fallback."""

    ZONE_KEYWORDS: tuple[tuple[str, str], ...] = (
        ("北矿", "north_ore"),
        ("north_ore", "north_ore"),
        ("north", "north_ore"),
        ("南矿", "south_ore"),
        ("south_ore", "south_ore"),
        ("south", "south_ore"),
        ("中路", "center_choke"),
        ("center", "center_choke"),
        ("敌方基地", "enemy_base"),
        ("enemy_base", "enemy_base"),
        ("主基地", "main_base"),
        ("main_base", "main_base"),
        ("集合点", "main_rally"),
        ("main_rally", "main_rally"),
    )

    UNIT_KEYWORDS: tuple[tuple[str, str], ...] = (
        ("维和", "allied_vindicator"),
        ("vindicator", "allied_vindicator"),
        ("冰冻", "allied_cryocopter"),
        ("cryocopter", "allied_cryocopter"),
        ("守护者", "allied_guardian_tank"),
        ("guardian", "allied_guardian_tank"),
        ("铁锤", "soviet_hammer_tank"),
        ("hammer", "soviet_hammer_tank"),
        ("双刃", "soviet_twinblade"),
        ("twinblade", "soviet_twinblade"),
        ("牛蛙", "soviet_bullfrog"),
        ("bullfrog", "soviet_bullfrog"),
        ("天狗", "empire_mecha_tengu"),
        ("tengu", "empire_mecha_tengu"),
        ("海啸", "empire_tsunami_tank"),
        ("tsunami", "empire_tsunami_tank"),
        ("矿车", "harvester"),
        ("harvester", "harvester"),
    )

    def decide(
        self,
        player_order: str,
        state_summary: dict[str, Any],
        skills: list[LoadedSkill],
        recent_feedback: list[dict[str, Any]],
    ) -> StrategicDecision:
        text = player_order.strip()
        lower = text.lower()
        if not text:
            return StrategicDecision(action="reject_order", reject_reason="empty_order")

        if any(k in lower for k in ("急停", "estop", "emergency stop")):
            return StrategicDecision(
                action="estop",
                pause_native_ai_on_estop=("暂停" in text or "pause" in lower),
                rationale="Player requested immediate E-Stop",
            )

        if any(k in lower for k in ("克制", "怎么打", "counter")):
            unit = self._extract_unit(text, lower)
            if unit:
                return StrategicDecision(
                    action="query_unit_counter",
                    query_unit_type=unit,
                    rationale=f"Querying counter facts for {unit}",
                )

        if any(k in lower for k in ("取消任务", "cancel task")):
            m = re.search(r"(task_[0-9a-fA-F]+)", text)
            return StrategicDecision(
                action="cancel_task",
                cancel_task_id=m.group(1) if m else "__latest__",
                rationale="Cancel active tactical task per player order",
            )

        if any(k in lower for k in ("调到", "调整血线", "修改参数", "tune ", "set hp")):
            m = re.search(r"(\d{1,2})\s*%", text)
            if m:
                pct = int(m.group(1))
                if 10 <= pct <= 60:
                    return StrategicDecision(
                        action="update_task_params",
                        target_task_id="__latest__",
                        param_updates={"retreat_hp_ratio": pct / 100.0},
                        rationale=f"Updating active task retreat_hp_ratio to {pct}%",
                    )
            return StrategicDecision(
                action="reject_order",
                reject_reason="invalid_param_range",
                rationale="HP threshold must be between 10% and 60%",
            )

        if any(k in lower for k in ("状态", "汇报", "战况", "怎么样", "status", "report")):
            return StrategicDecision(
                action="report_to_player",
                report_message=f"当前态势: {json.dumps(state_summary, ensure_ascii=False)}",
                rationale="Reported current battlefield summary",
            )

        if any(k in lower for k in ("暂停ai", "暂停原生", "停止运营", "暂停运营", "别管", "pause ai", "stop macro")):
            return StrategicDecision(
                action="set_macro_policy",
                ai_paused=True,
                rationale="Paused native AI per player command",
            )
        if any(
            k in lower
            for k in (
                "开始运营",
                "自动运营",
                "托管运营",
                "接管运营",
                "帮我运营",
                "开启运营",
                "开始发展",
                "发展经济",
                "自动发展",
                "开启ai",
                "启动ai",
                "挂载ai",
                "恢复ai",
                "恢复原生",
                "恢复运营",
                "交还运营",
                "爆兵",
                "自动造兵",
                "开始造兵",
                "帮我造兵",
                "发育",
                "start macro",
                "start ai",
                "resume ai",
                "auto eco",
            )
        ):
            return StrategicDecision(
                action="set_macro_policy",
                attach_native_ai=True,
                ai_paused=False,
                macro_gate="advance",
                rationale="Attached & enabled native skirmish AI for base macro and production",
            )
        if any(k in lower for k in ("暂缓生产", "停止造兵", "别造兵", "存钱", "省钱", "hold production", "macro hold")):
            return StrategicDecision(
                action="set_macro_policy",
                macro_gate="hold",
                rationale="Held native AI macro production gate",
            )
        if any(k in lower for k in ("继续生产", "恢复生产", "继续造兵", "advance production")):
            return StrategicDecision(
                action="set_macro_policy",
                attach_native_ai=True,
                ai_paused=False,
                macro_gate="advance",
                rationale="Resumed native AI production gate",
            )

        # Low-level Agent build primitives (e.g., placing Refinery directly on an unoccupied OreNode).
        if any(k in lower for k in ("矿场", "拍矿", "补矿", "开矿", "refinery")):
            z = self._extract_zone(text, lower)
            prefer_water = any(k in lower for k in ("海矿", "水矿", "海上", "水面", "water", "sea"))
            return StrategicDecision(
                action="execute_build_action",
                rationale=f"Direct low-level primitive: build Refinery on unoccupied OreNode (water={prefer_water}, zone={z})",
                build_action=BuildAction(
                    op="build_refinery_at_ore",
                    structure="refinery",
                    zone=z,
                    prefer_water=prefer_water,
                ),
            )
        if any(k in lower for k in ("取消建造", "取消建筑", "cancel build")):
            return StrategicDecision(
                action="execute_build_action",
                rationale="Direct low-level primitive: cancel structure queue",
                build_action=BuildAction(op="cancel_structure"),
            )
        if any(k in lower for k in ("卖建筑", "卖掉建筑", "sell structure")):
            return StrategicDecision(
                action="execute_build_action",
                rationale="Direct low-level primitive: sell structure",
                build_action=BuildAction(op="sell_structure"),
            )
        for kws, struct_name in (
            (("造电厂", "建电厂", "补电厂", "造大电", "build power"), "power_plant"),
            (("造兵营", "建兵营", "build barracks"), "barracks"),
            (("造重工", "建重工", "造车厂", "建车厂", "build war factory"), "war_factory"),
            (("造机场", "建机场", "build airfield"), "airfield"),
            (("造船厂", "建船厂", "build naval"), "naval_yard"),
        ):
            if any(k in lower for k in kws):
                return StrategicDecision(
                    action="execute_build_action",
                    rationale=f"Direct low-level primitive: queue {struct_name}",
                    build_action=BuildAction(op="queue_structure", structure=struct_name),
                )

        # Recon / scouting while avoiding enemy fire.
        if any(k in lower for k in ("侦察", "侦查", "探查", "探图", "开视野", "看对面", "scout", "recon")):
            z = self._extract_zone(text, lower) or "center_choke"
            return StrategicDecision(
                action="create_tactical_task",
                rationale=f"Dispatch fast scout squad toward {z} while avoiding enemy fire",
                task=TacticalTask(
                    task_type="scout_recon",
                    squad_selector=SquadSelector(
                        roles=["scout", "air", "amphibious", "vehicle", "infantry"],
                        min_count=1,
                        max_count=2,
                    ),
                    zone=z,
                    retreat_zone="main_rally",
                    micro_skill="micro-pull-low-hp",
                    micro_params={"retreat_hp_ratio": 0.60, "evade_radius": 340.0, "evade_step": 320.0},
                    allow_chase=False,
                ),
            )

        if any(k in lower for k in ("撤退", "回防集合点", "回来", "拉回来", "别送", "retreat", "fall back")):
            return StrategicDecision(
                action="create_tactical_task",
                rationale="Retreat leased squad to rally point",
                task=TacticalTask(
                    task_type="retreat_regroup",
                    squad_selector=SquadSelector(roles=["armor", "vehicle", "anti_air", "air"], min_count=1, max_count=8),
                    zone="main_rally",
                    retreat_zone="main_rally",
                    micro_skill="micro-pull-low-hp",
                ),
            )

        zone = self._extract_zone(text, lower)
        is_flank = any(k in lower for k in ("绕后", "骚扰", "侧翼", "偷矿", "切矿车", "偷家", "flank", "harass", "raid"))
        is_assault = any(k in lower for k in ("进攻", "突袭", "强攻", "集结", "出击", "推过去", "打过去", "总攻", "冲", "attack", "assault", "push"))
        is_defend = any(k in lower for k in ("守", "防", "保护", "回防", "守家", "顶住", "护矿", "defend", "guard", "protect"))
        is_aa = any(k in lower for k in ("防空", "反制空军", "转防空", "打飞机", "反空", "anti-air", "air"))

        # Infer sensible default zone when player speaks naturally without naming an exact zone.
        if zone is None:
            if is_flank:
                zone = "south_ore"
            elif is_assault:
                zone = "enemy_base"
            elif is_defend or is_aa:
                zone = "main_base"
            else:
                return StrategicDecision(
                    action="reject_order",
                    reject_reason="ambiguous_or_missing_zone",
                    rationale="No recognized intent or map zone in order; refusing to guess",
                )

        hp_ratio = 0.30
        m = re.search(r"(\d{1,2})\s*%", text)
        if m:
            pct = int(m.group(1))
            if 10 <= pct <= 60:
                hp_ratio = pct / 100.0

        allow_chase = not any(k in lower for k in ("不要追", "别追", "不追", "no chase", "do not chase"))
        roles: list[str] = ["anti_air", "air", "armor"] if is_aa else ["armor", "anti_air", "vehicle", "infantry"]

        if is_flank:
            task_type: Literal["defend_area", "rally_and_assault", "flank_harass"] = "flank_harass"
        elif is_assault:
            task_type = "rally_and_assault"
        else:
            task_type = "defend_area"

        return StrategicDecision(
            action="create_tactical_task",
            rationale=f"Mapped player order to {task_type} at {zone} (skills={[s.meta.id for s in skills]})",
            task=TacticalTask(
                task_type=task_type,
                squad_selector=SquadSelector(roles=roles, min_count=1, max_count=8),
                zone=zone,
                retreat_zone="main_rally",
                micro_skill="combined",
                micro_params={"retreat_hp_ratio": hp_ratio},
                allow_chase=allow_chase,
            ),
        )

    def _extract_zone(self, text: str, lower: str) -> str | None:
        for kw, zname in self.ZONE_KEYWORDS:
            if kw in text or kw in lower:
                return zname
        return None

    def _extract_unit(self, text: str, lower: str) -> str | None:
        for kw, uname in self.UNIT_KEYWORDS:
            if kw in text or kw in lower:
                return uname
        return None


class OpenAICompatibleProvider:
    """Bounded-timeout OpenAI-compatible JSON decision provider with automatic fallback."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float = 8.0,
        max_prompt_bytes: int = 12288,
        fallback: DecisionProvider | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s
        self.max_prompt_bytes = max_prompt_bytes
        self.fallback = fallback or RuleBasedFallbackProvider()

    def build_prompt(
        self,
        player_order: str,
        state_summary: dict[str, Any],
        skills: list[LoadedSkill],
        recent_feedback: list[dict[str, Any]],
    ) -> str:
        skill_block = "\n\n".join(f"### Skill: {s.meta.id}\n{s.body}" for s in skills)
        payload = (
            f"Player Order: {player_order}\n"
            f"Battlefield Summary: {json.dumps(state_summary, ensure_ascii=False)}\n"
            f"Recent Feedback: {json.dumps(recent_feedback[-3:], ensure_ascii=False)}\n"
            f"Loaded Skills:\n{skill_block}\n"
            "Whitelisted actions: create_tactical_task, update_task_params, cancel_task, "
            "set_macro_policy, query_unit_counter, report_to_player, estop, reject_order.\n"
            "Respond ONLY with JSON matching StrategicDecision schema."
        )
        encoded = payload.encode("utf-8")
        if len(encoded) > self.max_prompt_bytes:
            payload = encoded[: self.max_prompt_bytes].decode("utf-8", errors="ignore")
        return payload

    def decide(
        self,
        player_order: str,
        state_summary: dict[str, Any],
        skills: list[LoadedSkill],
        recent_feedback: list[dict[str, Any]],
    ) -> StrategicDecision:
        prompt = self.build_prompt(player_order, state_summary, skills, recent_feedback)
        body = json.dumps(
            {
                "model": self.model,
                "temperature": 0.1,
                "response_format": {"type": "json_object"},
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are RA3 Co-Commander (Vanilla 1.12). Never touch PLAYER units. "
                            "Return valid JSON for StrategicDecision."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"]
            return StrategicDecision.model_validate_json(content)
        except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError, ValidationError):
            return self.fallback.decide(player_order, state_summary, skills, recent_feedback)


@dataclass
class _PendingEffectWatch:
    decision_id: str
    action: str
    accepted_frame: int
    due_frame: int
    unit_ids: list[int]
    initial_positions: dict[int, tuple[float, float]] = field(default_factory=dict)
    initial_enemy_hp: dict[int, float] = field(default_factory=dict)


class EffectObserver:
    """Automatically closes Stage 4 (observed_effect) and Stage 5 (feedback) in CommandLedger."""

    def __init__(self, ledger: CommandLedger, *, observe_after_frames: int = 4) -> None:
        self.ledger = ledger
        self.observe_after_frames = max(1, observe_after_frames)
        self._watches: list[_PendingEffectWatch] = []

    def watch(
        self,
        decision_id: str,
        action: str,
        snapshot: StateSnapshot,
        *,
        unit_ids: list[int] | None = None,
    ) -> None:
        tracked = list(unit_ids or [])
        pos = {u.id: (u.x, u.y) for u in snapshot.friendly_units if u.id in tracked}
        enemy_hp = {e.id: e.hp for e in snapshot.visible_enemies}
        self._watches.append(
            _PendingEffectWatch(
                decision_id=decision_id,
                action=action,
                accepted_frame=snapshot.frame,
                due_frame=snapshot.frame + self.observe_after_frames,
                unit_ids=tracked,
                initial_positions=pos,
                initial_enemy_hp=enemy_hp,
            )
        )

    def poll(self, snapshot: StateSnapshot) -> list[str]:
        completed: list[str] = []
        remaining: list[_PendingEffectWatch] = []
        by_id = {u.id: u for u in snapshot.friendly_units}
        enemy_by_id = {e.id: e for e in snapshot.visible_enemies}

        for w in self._watches:
            if snapshot.frame < w.due_frame:
                remaining.append(w)
                continue

            moved_units = 0
            total_disp = 0.0
            surviving = 0
            for uid, (x0, y0) in w.initial_positions.items():
                if uid in by_id:
                    surviving += 1
                    d = math.hypot(by_id[uid].x - x0, by_id[uid].y - y0)
                    total_disp += d
                    if d > 1.0:
                        moved_units += 1

            enemy_dmg = 0.0
            enemy_kills = 0
            for eid, hp0 in w.initial_enemy_hp.items():
                if eid not in enemy_by_id:
                    enemy_kills += 1
                    enemy_dmg += hp0
                else:
                    enemy_dmg += max(0.0, hp0 - enemy_by_id[eid].hp)

            losses = max(0, len(w.initial_positions) - surviving)
            summary = (
                f"action={w.action}: moved={moved_units}/{len(w.initial_positions)} "
                f"(avg_disp={total_disp / max(1, len(w.initial_positions)):.1f}), "
                f"losses={losses}, enemy_dmg={enemy_dmg:.1f}, kills={enemy_kills}"
            )
            lesson = (
                f"Action {w.action} produced observable displacement/combat effect."
                if (moved_units > 0 or enemy_dmg > 0 or w.action != "create_tactical_task")
                else f"Action {w.action} showed zero displacement within {self.observe_after_frames} frames; verify squad pathing or lease."
            )
            self.ledger.record(
                w.decision_id,
                "observed_effect",
                snapshot.frame,
                {
                    "summary": summary,
                    "metrics": {
                        "moved_units": moved_units,
                        "losses": losses,
                        "enemy_damage": round(enemy_dmg, 1),
                        "enemy_kills": enemy_kills,
                    },
                },
            )
            self.ledger.record(w.decision_id, "feedback", snapshot.frame, {"lesson": lesson})
            completed.append(w.decision_id)

        self._watches = remaining
        return completed


def _infer_query_tags(kb: KnowledgeBase, player_order: str, snapshot: StateSnapshot) -> set[str]:
    tags: set[str] = set()
    low = player_order.lower()
    if any(k in low for k in ("守", "矿", "defend", "ore")):
        tags.update({"defend", "ore", "survival", "retreat"})
    if any(k in low for k in ("空", "防空", "air", "vindicator", "cryo")):
        tags.update({"air", "anti_air", "counter", "focus_fire"})
    if any(k in low for k in ("血", "撤", "retreat", "hp", "%")):
        tags.update({"survival", "retreat", "low_hp"})
    if any(k in low for k in ("绕后", "骚扰", "侧翼", "flank", "harass", "raid")):
        tags.update({"flank", "harass", "raid", "harvester"})
    if any(k in low for k in ("技能", "光束", "护盾", "ability", "f")):
        tags.update({"ability", "f_key", "leech_beam"})
    if any(k in low for k in ("侦察", "侦查", "探查", "探图", "scout", "recon")):
        tags.update({"scout", "recon", "evade", "survival"})
    if any(k in low for k in ("电", "经济", "生产", "矿场", "power", "economy", "refinery")):
        tags.update({"economy", "power", "macro_gate"})
    if (
        snapshot.power_produced is not None
        and snapshot.power_consumed is not None
        and snapshot.power_consumed > snapshot.power_produced
    ):
        tags.update({"economy", "power", "low_power"})
    for e in snapshot.visible_enemies:
        tags.add(e.unit_type)
        if "air" in kb.unit_roles(e.unit_type):
            tags.update({"air", "anti_air", "counter", "focus_fire"})
    return tags


class StrategicOrchestrator:
    """Synchronous strategic orchestrator: player orders -> Skill routing -> guardrailed execution -> 5-stage ledger."""

    def __init__(
        self,
        *,
        runner: TacticalRunner,
        world_state: WorldStateStore,
        kb: KnowledgeBase,
        skill_router: SkillRouter,
        ledger: CommandLedger,
        provider: DecisionProvider | None = None,
        faction: str = "soviet",
    ) -> None:
        self.runner = runner
        self.world_state = world_state
        self.kb = kb
        self.skill_router = skill_router
        self.ledger = ledger
        self.provider = provider or RuleBasedFallbackProvider()
        self.faction = faction
        self.effect_observer = EffectObserver(ledger)

    def handle_order(self, player_order: str, snapshot: StateSnapshot) -> tuple[str, bool, str]:
        decision_id = f"dec_{uuid.uuid4().hex[:8]}"
        tags = _infer_query_tags(self.kb, player_order, snapshot)
        skills = self.skill_router.route(tags, faction=self.faction, max_skills=3, max_bytes=12288)
        summary = self.world_state.summary_dict()
        decision = self.provider.decide(
            player_order, summary, skills, self.ledger.recent_feedback(limit=5)
        )

        # Stage 1: proposed
        self.ledger.record(
            decision_id,
            "proposed",
            snapshot.frame,
            {
                "player_order": player_order,
                "loaded_skills": [s.meta.id for s in skills],
                "decision": decision.model_dump(),
            },
        )

        # Stage 2: validated
        if decision.action == "reject_order":
            reason = decision.reject_reason or "rejected_by_planner"
            self.ledger.record(decision_id, "validated", snapshot.frame, {"valid": False, "reason": reason})
            return decision_id, False, reason

        if decision.action == "create_tactical_task":
            if decision.task is None or self.kb.resolve_zone(decision.task.zone, self.runner.map_id) is None:
                reason = "invalid_or_unknown_zone"
                self.ledger.record(decision_id, "validated", snapshot.frame, {"valid": False, "reason": reason})
                return decision_id, False, reason

        self.ledger.record(decision_id, "validated", snapshot.frame, {"valid": True})

        # Stage 3: accepted
        if decision.action == "query_unit_counter" and decision.query_unit_type:
            info = self.kb.counter_summary(decision.query_unit_type)
            self.ledger.record(decision_id, "accepted", snapshot.frame, {"accepted": True, "counter": info})
            return decision_id, True, json.dumps(info, ensure_ascii=False)

        if decision.action == "report_to_player":
            msg = decision.report_message or decision.rationale
            self.ledger.record(decision_id, "accepted", snapshot.frame, {"accepted": True, "message": msg})
            return decision_id, True, msg

        if decision.action == "estop":
            released = self.runner.estop(pause_native_ai=decision.pause_native_ai_on_estop)
            self.ledger.record(
                decision_id,
                "accepted",
                snapshot.frame,
                {"accepted": True, "released_leases": released},
            )
            return decision_id, True, f"estop_released_{released}_leases"

        if decision.action in ("update_delegation", "set_macro_policy"):
            assert self.runner.client is not None
            if decision.attach_native_ai:
                self.runner.client.attach_native_ai()
            ack = self.runner.client.delegation_update(
                ai_paused=decision.ai_paused, macro_gate=decision.macro_gate
            )
            self.ledger.record(
                decision_id,
                "accepted",
                snapshot.frame,
                {
                    "accepted": ack.accepted,
                    "attach_native_ai": decision.attach_native_ai,
                    "ai_paused": decision.ai_paused,
                    "macro_gate": decision.macro_gate,
                },
            )
            detail = (
                "native_ai_attached_and_macro_started"
                if (ack.accepted and decision.attach_native_ai)
                else ("delegation_updated" if ack.accepted else ack.reason)
            )
            return decision_id, ack.accepted, detail

        if decision.action == "update_task_params":
            tid = decision.target_task_id
            if tid == "__latest__" and self.runner.active_tasks:
                tid = next(reversed(self.runner.active_tasks.keys()))
            ok = bool(tid and self.runner.update_task_params(tid, decision.param_updates))
            self.ledger.record(
                decision_id,
                "accepted",
                snapshot.frame,
                {"accepted": ok, "task_id": tid or "", "params": decision.param_updates},
            )
            return decision_id, ok, f"updated_{tid}" if ok else "task_not_found"

        if decision.action == "cancel_task" and decision.cancel_task_id:
            tid = decision.cancel_task_id
            if tid == "__latest__" and self.runner.active_tasks:
                tid = next(reversed(self.runner.active_tasks.keys()))
            ok = self.runner.cancel_task(tid)
            self.ledger.record(
                decision_id, "accepted", snapshot.frame, {"accepted": ok, "task_id": tid}
            )
            return decision_id, ok, "cancelled" if ok else "task_not_found"

        if decision.action == "execute_build_action" and decision.build_action is not None:
            ok, detail = self.runner.execute_build_action(decision.build_action, snapshot)
            self.ledger.record(
                decision_id,
                "accepted",
                snapshot.frame,
                {
                    "accepted": ok,
                    "detail": detail,
                    "build_action": decision.build_action.model_dump(),
                },
            )
            if ok:
                self.effect_observer.watch(decision_id, decision.action, snapshot)
            return decision_id, ok, detail

        if decision.action == "create_tactical_task" and decision.task is not None:
            ok, reason, active = self.runner.start_task(decision.task, snapshot)
            self.ledger.record(
                decision_id,
                "accepted",
                snapshot.frame,
                {
                    "accepted": ok,
                    "reason": reason,
                    "task_id": decision.task.task_id,
                    "lease_id": active.lease_id if active else "",
                    "unit_ids": active.unit_ids if active else [],
                },
            )
            if ok and active:
                self.effect_observer.watch(
                    decision_id, decision.action, snapshot, unit_ids=active.unit_ids
                )
            return decision_id, ok, active.lease_id if (ok and active) else reason

        return decision_id, False, "unsupported_action"

    def record_effect_and_feedback(
        self, decision_id: str, frame: int, *, effect_summary: str, metrics: dict[str, Any], lesson: str
    ) -> None:
        self.ledger.record(
            decision_id,
            "observed_effect",
            frame,
            {"summary": effect_summary, "metrics": metrics},
        )
        self.ledger.record(
            decision_id,
            "feedback",
            frame,
            {"lesson": lesson},
        )


class AsyncStrategicOrchestrator:
    """Non-blocking asyncio L4 orchestrator: event-driven triggers, stale-plan discard, auto ledger closure."""

    def __init__(
        self,
        *,
        runtime: AsyncRuntimeLoop,
        kb: KnowledgeBase,
        skill_router: SkillRouter,
        ledger: CommandLedger,
        provider: DecisionProvider | None = None,
        faction: str = "soviet",
        llm_timeout_s: float = 8.0,
        max_plan_age_frames: int = 120,
        event_cooldown_s: float = 6.0,
        periodic_review_s: float = 35.0,
        observe_after_frames: int = 4,
    ) -> None:
        self.runtime = runtime
        self.kb = kb
        self.skill_router = skill_router
        self.ledger = ledger
        self.provider = provider or RuleBasedFallbackProvider()
        self.faction = faction
        self.llm_timeout_s = llm_timeout_s
        self.max_plan_age_frames = max_plan_age_frames
        self.event_cooldown_s = event_cooldown_s
        self.periodic_review_s = periodic_review_s
        self.effect_observer = EffectObserver(ledger, observe_after_frames=observe_after_frames)
        self._last_event_trigger: dict[str, float] = {}
        self._last_review_ts: float = time.monotonic()
        self._in_flight_tasks: set[asyncio.Task[Any]] = set()
        self.reports: list[str] = []

    async def handle_order(self, player_order: str) -> tuple[str, bool, str]:
        """Executes LLM/fallback decision off the event loop so L3 10 Hz micro NEVER stalls."""
        snap = self.runtime.world_state.latest or await self.runtime.client.get_snapshot()
        decision_id = f"dec_{uuid.uuid4().hex[:8]}"
        proposed_frame = snap.frame
        tags = _infer_query_tags(self.kb, player_order, snap)
        skills = self.skill_router.route(tags, faction=self.faction, max_skills=3, max_bytes=12288)
        summary = self.runtime.world_state.summary_dict()
        feedback = self.ledger.recent_feedback(limit=5)

        try:
            decision = await asyncio.wait_for(
                asyncio.to_thread(self.provider.decide, player_order, summary, skills, feedback),
                timeout=self.llm_timeout_s,
            )
        except TimeoutError:
            decision = RuleBasedFallbackProvider().decide(player_order, summary, skills, feedback)

        # Refresh latest snapshot after async LLM wait and guard against stale plans.
        now_snap = self.runtime.world_state.latest or snap
        self.ledger.record(
            decision_id,
            "proposed",
            now_snap.frame,
            {
                "player_order": player_order,
                "loaded_skills": [s.meta.id for s in skills],
                "decision": decision.model_dump(),
            },
        )
        if now_snap.frame - proposed_frame > self.max_plan_age_frames:
            self.ledger.record(
                decision_id, "validated", now_snap.frame, {"valid": False, "reason": "stale_plan_expired"}
            )
            return decision_id, False, "stale_plan_expired"

        return await self._validate_and_apply(decision_id, decision, now_snap)

    async def on_battle_event(self, ev: BattleEvent, snap: StateSnapshot) -> None:
        """Hook connected to AsyncRuntimeLoop.on_event for automatic ledger polling & event-driven triggers."""
        self.effect_observer.poll(snap)

        now = time.monotonic()
        trigger_order: str | None = None
        if ev.event_type == "base_attacked":
            zone = ev.zone or "main_base"
            if not any(t.task.zone == zone for t in self.runtime.runner.active_tasks.values()):
                trigger_order = f"守住{zone}，血量低于30%撤到集合点，不要追击"
        elif ev.event_type == "new_enemy_type_spotted" and ev.unit_type:
            if "air" in self.kb.unit_roles(ev.unit_type):
                self.reports.append(
                    f"[Intel] Spotted enemy air {ev.unit_type}; counter={self.kb.counter_summary(ev.unit_type).get('weak_against')}"
                )
        elif ev.event_type == "task_finished":
            self.reports.append(f"[Runtime] {ev.detail}")
        elif (now - self._last_review_ts) >= self.periodic_review_s and snap.visible_enemies:
            self._last_review_ts = now

        if trigger_order is None:
            return
        last_t = self._last_event_trigger.get(ev.event_type, -1e9)
        if now - last_t < self.event_cooldown_s:
            return
        self._last_event_trigger[ev.event_type] = now

        t = asyncio.create_task(self.handle_order(trigger_order))
        self._in_flight_tasks.add(t)
        t.add_done_callback(self._in_flight_tasks.discard)

    async def _validate_and_apply(
        self, decision_id: str, decision: StrategicDecision, snapshot: StateSnapshot
    ) -> tuple[str, bool, str]:
        if decision.action == "reject_order":
            reason = decision.reject_reason or "rejected_by_planner"
            self.ledger.record(decision_id, "validated", snapshot.frame, {"valid": False, "reason": reason})
            return decision_id, False, reason

        if decision.action == "create_tactical_task":
            if (
                decision.task is None
                or self.kb.resolve_zone(decision.task.zone, self.runtime.runner.map_id) is None
            ):
                reason = "invalid_or_unknown_zone"
                self.ledger.record(decision_id, "validated", snapshot.frame, {"valid": False, "reason": reason})
                return decision_id, False, reason

        self.ledger.record(decision_id, "validated", snapshot.frame, {"valid": True})

        if decision.action == "query_unit_counter" and decision.query_unit_type:
            info = self.kb.counter_summary(decision.query_unit_type)
            self.ledger.record(decision_id, "accepted", snapshot.frame, {"accepted": True, "counter": info})
            msg = json.dumps(info, ensure_ascii=False)
            self.reports.append(msg)
            return decision_id, True, msg

        if decision.action == "report_to_player":
            msg = decision.report_message or decision.rationale
            self.ledger.record(decision_id, "accepted", snapshot.frame, {"accepted": True, "message": msg})
            self.reports.append(msg)
            return decision_id, True, msg

        if decision.action == "estop":
            released = await self.runtime.estop(pause_native_ai=decision.pause_native_ai_on_estop)
            self.ledger.record(
                decision_id, "accepted", snapshot.frame, {"accepted": True, "released_leases": released}
            )
            return decision_id, True, f"estop_released_{released}_leases"

        if decision.action in ("update_delegation", "set_macro_policy"):
            if decision.attach_native_ai:
                await self.runtime.client.attach_native_ai()
            ack = await self.runtime.client.delegation_update(
                ai_paused=decision.ai_paused, macro_gate=decision.macro_gate
            )
            self.ledger.record(
                decision_id,
                "accepted",
                snapshot.frame,
                {
                    "accepted": ack.accepted,
                    "attach_native_ai": decision.attach_native_ai,
                    "ai_paused": decision.ai_paused,
                    "macro_gate": decision.macro_gate,
                },
            )
            if ack.accepted:
                self.effect_observer.watch(decision_id, decision.action, snapshot)
            detail = (
                "native_ai_attached_and_macro_started"
                if (ack.accepted and decision.attach_native_ai)
                else ("delegation_updated" if ack.accepted else ack.reason)
            )
            return decision_id, ack.accepted, detail

        if decision.action == "update_task_params":
            tid = decision.target_task_id
            if tid == "__latest__" and self.runtime.runner.active_tasks:
                tid = next(reversed(self.runtime.runner.active_tasks.keys()))
            ok = bool(tid and await self.runtime.update_task_params(tid, decision.param_updates))
            self.ledger.record(
                decision_id,
                "accepted",
                snapshot.frame,
                {"accepted": ok, "task_id": tid or "", "params": decision.param_updates},
            )
            return decision_id, ok, f"updated_{tid}" if ok else "task_not_found"

        if decision.action == "cancel_task" and decision.cancel_task_id:
            tid = decision.cancel_task_id
            if tid == "__latest__" and self.runtime.runner.active_tasks:
                tid = next(reversed(self.runtime.runner.active_tasks.keys()))
            ok = await self.runtime.cancel_task(tid)
            self.ledger.record(decision_id, "accepted", snapshot.frame, {"accepted": ok, "task_id": tid})
            return decision_id, ok, "cancelled" if ok else "task_not_found"

        if decision.action == "execute_build_action" and decision.build_action is not None:
            ok, detail = await self.runtime.execute_build_action(decision.build_action, snapshot)
            self.ledger.record(
                decision_id,
                "accepted",
                snapshot.frame,
                {
                    "accepted": ok,
                    "detail": detail,
                    "build_action": decision.build_action.model_dump(),
                },
            )
            if ok:
                self.effect_observer.watch(decision_id, decision.action, snapshot)
            return decision_id, ok, detail

        if decision.action == "create_tactical_task" and decision.task is not None:
            ok, reason, active = await self.runtime.start_task(decision.task, snapshot)
            self.ledger.record(
                decision_id,
                "accepted",
                snapshot.frame,
                {
                    "accepted": ok,
                    "reason": reason,
                    "task_id": decision.task.task_id,
                    "lease_id": active.lease_id if active else "",
                    "unit_ids": active.unit_ids if active else [],
                },
            )
            if ok and active:
                self.effect_observer.watch(
                    decision_id, decision.action, snapshot, unit_ids=active.unit_ids
                )
            return decision_id, ok, active.lease_id if (ok and active) else reason

        return decision_id, False, "unsupported_action"
