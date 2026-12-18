"""Strategic orchestrator with on-demand Skill routing, strict guardrails, and LLM/fallback providers."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
import uuid
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field, ValidationError

from ra3_cocommander.ipc.models import StateSnapshot
from ra3_cocommander.knowledge.loader import KnowledgeBase
from ra3_cocommander.runtime.tactical import SquadSelector, TacticalRunner, TacticalTask
from ra3_cocommander.skills.router import LoadedSkill, SkillRouter
from ra3_cocommander.state.world_state import WorldStateStore

from .ledger import CommandLedger


class StrategicDecision(BaseModel):
    action: Literal[
        "create_tactical_task",
        "cancel_task",
        "update_delegation",
        "estop",
        "reject_order",
    ]
    rationale: str = ""
    task: TacticalTask | None = None
    cancel_task_id: str | None = None
    ai_paused: bool | None = None
    macro_gate: Literal["advance", "hold"] | None = None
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

        if any(k in lower for k in ("暂停ai", "暂停原生", "pause ai")):
            return StrategicDecision(
                action="update_delegation",
                ai_paused=True,
                rationale="Paused native AI per player command",
            )
        if any(k in lower for k in ("恢复ai", "恢复原生", "resume ai")):
            return StrategicDecision(
                action="update_delegation",
                ai_paused=False,
                macro_gate="advance",
                rationale="Resumed native AI and macro production",
            )
        if any(k in lower for k in ("暂缓生产", "停止造兵", "hold production", "macro hold")):
            return StrategicDecision(
                action="update_delegation",
                macro_gate="hold",
                rationale="Held native AI macro production gate",
            )

        if any(k in lower for k in ("撤退", "回防集合点", "retreat")):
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
        if zone is None:
            return StrategicDecision(
                action="reject_order",
                reject_reason="ambiguous_or_missing_zone",
                rationale="No recognized map zone in order; refusing to guess coordinates",
            )

        hp_ratio = 0.30
        m = re.search(r"(\d{1,2})\s*%", text)
        if m:
            pct = int(m.group(1))
            if 10 <= pct <= 60:
                hp_ratio = pct / 100.0

        allow_chase = not any(k in lower for k in ("不要追", "别追", "不追", "no chase", "do not chase"))
        roles: list[str] = ["armor", "anti_air"]
        if any(k in lower for k in ("防空", "反制空军", "anti-air", "air")):
            roles = ["anti_air", "air", "armor"]

        is_assault = any(k in lower for k in ("进攻", "突袭", "强攻", "attack", "assault"))
        task_type: Literal["defend_area", "rally_and_assault"] = (
            "rally_and_assault" if is_assault else "defend_area"
        )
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


class StrategicOrchestrator:
    """Connects player orders -> Skill routing -> guardrailed execution -> 5-stage ledger."""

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

    def _infer_query_tags(self, player_order: str, snapshot: StateSnapshot) -> set[str]:
        tags: set[str] = set()
        low = player_order.lower()
        if any(k in low for k in ("守", "矿", "defend", "ore")):
            tags.update({"defend", "ore", "survival", "retreat"})
        if any(k in low for k in ("空", "防空", "air", "vindicator", "cryo")):
            tags.update({"air", "anti_air", "counter", "focus_fire"})
        if any(k in low for k in ("血", "撤", "retreat", "hp", "%")):
            tags.update({"survival", "retreat", "low_hp"})
        for e in snapshot.visible_enemies:
            tags.add(e.unit_type)
            if "air" in self.kb.unit_roles(e.unit_type):
                tags.update({"air", "anti_air", "counter", "focus_fire"})
        return tags

    def handle_order(self, player_order: str, snapshot: StateSnapshot) -> tuple[str, bool, str]:
        decision_id = f"dec_{uuid.uuid4().hex[:8]}"
        tags = self._infer_query_tags(player_order, snapshot)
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

        # Stage 3: accepted (dispatch to native bridge)
        if decision.action == "estop":
            released = self.runner.estop(pause_native_ai=decision.pause_native_ai_on_estop)
            self.ledger.record(
                decision_id,
                "accepted",
                snapshot.frame,
                {"accepted": True, "released_leases": released},
            )
            return decision_id, True, f"estop_released_{released}_leases"

        if decision.action == "update_delegation":
            ack = self.runner.client.delegation_update(
                ai_paused=decision.ai_paused, macro_gate=decision.macro_gate
            )
            self.ledger.record(
                decision_id,
                "accepted",
                snapshot.frame,
                {"accepted": ack.accepted, "ai_paused": decision.ai_paused, "macro_gate": decision.macro_gate},
            )
            return decision_id, ack.accepted, "delegation_updated" if ack.accepted else ack.reason

        if decision.action == "cancel_task" and decision.cancel_task_id:
            ok = self.runner.cancel_task(decision.cancel_task_id)
            self.ledger.record(
                decision_id, "accepted", snapshot.frame, {"accepted": ok, "task_id": decision.cancel_task_id}
            )
            return decision_id, ok, "cancelled" if ok else "task_not_found"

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
