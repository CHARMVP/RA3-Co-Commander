"""Focused tests for L2 async duplex IPC, L3 10Hz runtime + 4 state machines + F-ability micro, and L4 non-blocking LLM + auto ledger + human-gated skill promotion."""

from __future__ import annotations

import asyncio
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from ra3_cocommander.agent import (
    AsyncStrategicOrchestrator,
    CommandLedger,
    PostMatchReflector,
    RuleBasedFallbackProvider,
    StrategicDecision,
)
from ra3_cocommander.ipc import (
    AsyncPipeClient,
    ControlOwner,
    FriendlyUnit,
    StateSnapshot,
    VisibleEnemy,
)
from ra3_cocommander.knowledge import KnowledgeBase
from ra3_cocommander.micro import SecondaryAbilityController
from ra3_cocommander.runtime import AsyncRuntimeLoop, SquadSelector, TacticalRunner, TacticalTask
from ra3_cocommander.skills import LoadedSkill, SkillRouter
from ra3_cocommander.state import WorldStateStore
from ra3_cocommander.ui import GlobalEstopHotkey

REPO_ROOT = Path(__file__).resolve().parents[1]
SIM_EXE = REPO_ROOT / "native" / "build" / "ra3_bridge_sim.exe"


@pytest.fixture()
def sim_pipe():
    if not SIM_EXE.is_file():
        pytest.skip(f"Compiled x86 bridge simulator missing: {SIM_EXE}")
    pipe_name = rf"\\.\pipe\RA3CoCommander.async.{os.getpid()}.{time.time_ns()}"
    proc = subprocess.Popen(
        [str(SIM_EXE), "--pipe", pipe_name, "--heartbeat-ms", "1200"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    ready = proc.stdout.readline().strip()
    assert ready.startswith("READY"), f"Simulator failed to start: {ready}"
    try:
        yield pipe_name
    finally:
        proc.terminate()
        proc.wait(timeout=3)


class _SlowProvider:
    """Simulates a slow LLM request to verify L3 10Hz micro never blocks."""

    def __init__(self, delay_s: float = 0.45) -> None:
        self.delay_s = delay_s
        self.fallback = RuleBasedFallbackProvider()

    def decide(
        self,
        player_order: str,
        state_summary: dict[str, Any],
        skills: list[LoadedSkill],
        recent_feedback: list[dict[str, Any]],
    ) -> StrategicDecision:
        time.sleep(self.delay_s)
        return self.fallback.decide(player_order, state_summary, skills, recent_feedback)


def test_async_duplex_nonblocking_llm_auto_ledger_and_fast_estop(
    sim_pipe: str, tmp_path: Path
) -> None:
    async def _run() -> None:
        kb = KnowledgeBase(REPO_ROOT)
        router = SkillRouter(REPO_ROOT)
        assert len(router.index) >= 8
        store = WorldStateStore()
        ledger_path = tmp_path / "async_session.jsonl"
        ledger = CommandLedger(ledger_path)

        async with AsyncPipeClient(sim_pipe) as client:
            hello = await client.hello()
            assert hello.verified

            runtime = AsyncRuntimeLoop(
                client, kb, store, tick_hz=10.0, heartbeat_interval_s=0.35, use_push=True
            )
            orch = AsyncStrategicOrchestrator(
                runtime=runtime,
                kb=kb,
                skill_router=router,
                ledger=ledger,
                provider=_SlowProvider(delay_s=0.45),
                faction="soviet",
                observe_after_frames=3,
            )
            runtime.on_event = orch.on_battle_event
            await runtime.start()

            # Unrestricted natural Chinese commands (no rigid zone syntax required).
            _, macro_ok, macro_detail = await orch.handle_order("开始运营")
            assert macro_ok and macro_detail == "native_ai_attached_and_macro_started"

            _, status_ok, status_detail = await orch.handle_order("战况怎么样")
            assert status_ok and "frame" in status_detail

            # Launch slow LLM decision concurrently and confirm L3 ticks keep running uninterrupted.
            ticks_before = runtime.tick_count
            dec_id, ok, detail = await orch.handle_order(
                "守住北矿，血量低于30%撤到集合点，不要追击"
            )
            assert ok, f"Order failed: {detail}"
            assert runtime.tick_count - ticks_before >= 3, "L3 loop stalled while LLM was running!"

            # Live parameter tuning & counter query via whitelisted tools.
            _, tune_ok, _ = await orch.handle_order("把撤退血线调到40%")
            assert tune_ok
            active = next(iter(runtime.runner.active_tasks.values()))
            assert active.pull_ctrl is not None and abs(active.pull_ctrl.retreat_hp_ratio - 0.40) < 1e-6

            _, q_ok, q_detail = await orch.handle_order("怎么克制维和轰炸机")
            assert q_ok and "soviet_bullfrog" in q_detail

            # Wait ~0.6s for 10Hz micro + automatic Stage 4/5 ledger observation.
            await asyncio.sleep(0.65)
            assert runtime.total_orders_dispatched >= 2

            # Verify automatic 5-stage CommandLedger closure for dec_id without manual recording.
            stages = [e.stage for e in ledger.entries if e.decision_id == dec_id]
            assert stages == ["proposed", "validated", "accepted", "observed_effect", "feedback"]

            # Verify E-Stop completes well under 200ms and clears all leases.
            released = await runtime.estop()
            assert released >= 1
            assert runtime.last_estop_latency_ms is not None and runtime.last_estop_latency_ms < 200.0
            await runtime.stop()

    asyncio.run(_run())


def test_event_driven_base_attacked_triggers_defense(sim_pipe: str, tmp_path: Path) -> None:
    async def _run() -> None:
        kb = KnowledgeBase(REPO_ROOT)
        router = SkillRouter(REPO_ROOT)
        store = WorldStateStore()
        ledger = CommandLedger(tmp_path / "event_session.jsonl")

        async with AsyncPipeClient(sim_pipe) as client:
            runtime = AsyncRuntimeLoop(client, kb, store, tick_hz=10.0, use_push=True)
            orch = AsyncStrategicOrchestrator(
                runtime=runtime,
                kb=kb,
                skill_router=router,
                ledger=ledger,
                faction="soviet",
                event_cooldown_s=1.0,
            )
            runtime.on_event = orch.on_battle_event
            await runtime.start()

            # Trigger pushed base_attacked event from simulator.
            ack = await client.request({"type": "sim_base_attacked", "x": 400.0, "y": 400.0})
            assert ack["accepted"]
            await asyncio.sleep(0.45)

            assert any(t.task.task_type == "defend_area" for t in runtime.runner.active_tasks.values())
            await runtime.estop()
            await runtime.stop()

    asyncio.run(_run())


def test_tactical_state_machines_and_secondary_ability_controller() -> None:
    kb = KnowledgeBase(REPO_ROOT)
    runner = TacticalRunner(None, kb)

    # 1. Two-phase rally_and_assault: scattered squad rallies first, then assaults on timeout/assembly.
    scattered_snap = StateSnapshot(
        frame=10,
        friendly_units=[
            FriendlyUnit(id=1, unit_type="soviet_hammer_tank", x=100, y=100, hp=400, hp_max=400, owner=ControlOwner.AGENT_LEASE, lease_id="L_ra"),
            FriendlyUnit(id=2, unit_type="soviet_hammer_tank", x=700, y=700, hp=400, hp_max=400, owner=ControlOwner.AGENT_LEASE, lease_id="L_ra"),
            FriendlyUnit(id=3, unit_type="soviet_hammer_tank", x=1300, y=100, hp=400, hp_max=400, owner=ControlOwner.AGENT_LEASE, lease_id="L_ra"),
        ],
    )
    ra_task = TacticalTask(
        task_id="t_ra",
        task_type="rally_and_assault",
        zone="enemy_base",
        micro_params={"rally_timeout_frames": 20},
    )
    active_ra = runner.register_leased_task(
        ra_task, "L_ra", kb.resolve_zone("enemy_base"), kb.resolve_zone("main_rally"), [1, 2, 3], scattered_snap  # type: ignore[arg-type]
    )
    cmds1, _ = runner.plan_step(scattered_snap, now=1.0)
    assert active_ra.phase == "rallying"
    assert any(c.action == "move" for _, c in cmds1)

    # After rally timeout, transitions cleanly to assaulting with attack_move.
    later_snap = scattered_snap.model_copy(update={"frame": 35})
    cmds2, _ = runner.plan_step(later_snap, now=2.0)
    assert active_ra.phase == "assaulting"
    assert any(c.action == "attack_move" for _, c in cmds2)

    # 2. flank_harass routes via lateral waypoint and aborts under overwhelming interception.
    runner2 = TacticalRunner(None, kb)
    flank_snap = StateSnapshot(
        frame=50,
        friendly_units=[
            FriendlyUnit(id=11, unit_type="soviet_hammer_tank", x=600, y=600, hp=400, hp_max=400, owner=ControlOwner.AGENT_LEASE, lease_id="L_fl"),
            FriendlyUnit(id=12, unit_type="soviet_hammer_tank", x=620, y=610, hp=400, hp_max=400, owner=ControlOwner.AGENT_LEASE, lease_id="L_fl"),
        ],
        visible_enemies=[],
    )
    fl_task = TacticalTask(task_id="t_fl", task_type="flank_harass", zone="south_ore")
    active_fl = runner2.register_leased_task(
        fl_task, "L_fl", kb.resolve_zone("south_ore"), kb.resolve_zone("main_rally"), [11, 12], flank_snap  # type: ignore[arg-type]
    )
    fcmds1, _ = runner2.plan_step(flank_snap, now=1.0)
    assert active_fl.phase == "flanking" and active_fl.flank_waypoint is not None
    assert any(c.action == "move" for _, c in fcmds1)

    # Overwhelming enemy interceptor force near squad triggers abort retreat!
    ambush_snap = flank_snap.model_copy(
        update={
            "frame": 55,
            "visible_enemies": [
                VisibleEnemy(id=301 + i, unit_type="allied_guardian_tank", x=650 + i * 10, y=620, hp=360, hp_max=360)
                for i in range(4)
            ],
        }
    )
    fcmds2, _ = runner2.plan_step(ambush_snap, now=2.0)
    assert active_fl.phase == "retreating"
    assert any("abort" in c.reason for _, c in fcmds2)

    # 3. SecondaryAbilityController triggers offensive & defensive F-abilities with cooldown.
    ab = SecondaryAbilityController(kb, cooldown_s=10.0)
    units = [
        FriendlyUnit(id=21, unit_type="soviet_hammer_tank", x=500, y=500, hp=380, hp_max=400, owner=ControlOwner.AGENT_LEASE, lease_id="L"),
        FriendlyUnit(id=22, unit_type="empire_tsunami_tank", x=510, y=500, hp=120, hp_max=350, owner=ControlOwner.AGENT_LEASE, lease_id="L"),
    ]
    enemies = [VisibleEnemy(id=401, unit_type="allied_guardian_tank", x=620, y=500, hp=180, hp_max=360)]
    ab_cmds = ab.evaluate(units, enemies, now=100.0)
    assert len(ab_cmds) == 2 and all(c.action == "ability" for c in ab_cmds)
    # Cooldown prevents immediate re-trigger.
    assert ab.evaluate(units, enemies, now=103.0) == []
    assert len(ab.evaluate(units, enemies, now=111.0)) == 2


def test_human_gated_candidate_promotion_and_hot_reload(tmp_path: Path) -> None:
    for layer in ("macro", "tactics", "micro", "_candidates"):
        (tmp_path / "skills" / layer).mkdir(parents=True)
    ledger_path = tmp_path / "session.jsonl"
    ledger = CommandLedger(ledger_path)
    ledger.record("dec_1", "proposed", 10, {"player_order": "守住北矿", "loaded_skills": ["tactics-defend-ore-harass"]})
    ledger.record("dec_1", "validated", 10, {"valid": True})
    ledger.record("dec_1", "accepted", 10, {"accepted": True})
    ledger.record("dec_1", "observed_effect", 15, {"summary": "moved=4/4"})
    ledger.record("dec_1", "feedback", 15, {"lesson": "Keep anti-air close to harvesters"})

    reflector = PostMatchReflector(tmp_path)
    cand = reflector.reflect(ledger_path, session_id="promo1", faction="soviet")
    router = SkillRouter(tmp_path)
    assert "candidate-promo1" not in router.index

    with pytest.raises(PermissionError):
        reflector.promote_candidate(cand, approved_by_human=False, target_layer="tactics")

    promoted = reflector.promote_candidate(cand, approved_by_human=True, target_layer="tactics")
    assert promoted.is_file() and promoted.parent.name == "tactics"
    assert "status: verified" in promoted.read_text(encoding="utf-8")

    router.reload()
    assert "candidate-promo1" in router.index


def test_build_refinery_primitive_and_scout_avoid_fire(sim_pipe: str, tmp_path: Path) -> None:
    async def _run() -> None:
        kb = KnowledgeBase(REPO_ROOT)
        router = SkillRouter(REPO_ROOT)
        store = WorldStateStore()
        ledger = CommandLedger(tmp_path / "build_scout.jsonl")

        async with AsyncPipeClient(sim_pipe) as client:
            runtime = AsyncRuntimeLoop(client, kb, store, tick_hz=10.0, use_push=True)
            orch = AsyncStrategicOrchestrator(
                runtime=runtime,
                kb=kb,
                skill_router=router,
                ledger=ledger,
                faction="soviet",
            )
            runtime.on_event = orch.on_battle_event
            await runtime.start()

            # 1. Low-level Agent primitive: build Refinery on unoccupied water OreNode (south_ore).
            _, build_ok, build_detail = await orch.handle_order("海矿建矿场")
            assert build_ok and "south_ore" in build_detail
            snap_after = await client.get_snapshot()
            south = next(n for n in snap_after.ore_nodes if n.zone_name == "south_ore")
            assert south.occupied
            assert any(u.unit_type == "soviet_refinery" for u in snap_after.friendly_units)

            # 2. Dispatch fire-avoiding recon scout via natural command.
            _, scout_ok, _ = await orch.handle_order("派侦察避开火力探查")
            assert scout_ok
            scout_task = next(
                t for t in runtime.runner.active_tasks.values() if t.task.task_type == "scout_recon"
            )
            assert 1 <= len(scout_task.unit_ids) <= 2

            await runtime.estop()
            await runtime.stop()

    asyncio.run(_run())

    # 3. Deterministic unit test for scout_recon enemy-fire evasion vector (never shoots back!).
    kb = KnowledgeBase(REPO_ROOT)
    runner = TacticalRunner(None, kb)
    safe_snap = StateSnapshot(
        frame=10,
        friendly_units=[
            FriendlyUnit(id=51, unit_type="soviet_war_bear", x=1000, y=1000, hp=100, hp_max=100, owner=ControlOwner.AGENT_LEASE, lease_id="L_sc")
        ],
        visible_enemies=[],
    )
    sc_task = TacticalTask(
        task_id="t_sc",
        task_type="scout_recon",
        zone="enemy_base",
        micro_params={"evade_radius": 340.0, "evade_step": 300.0},
    )
    active_sc = runner.register_leased_task(
        sc_task, "L_sc", kb.resolve_zone("enemy_base"), kb.resolve_zone("main_rally"), [51], safe_snap  # type: ignore[arg-type]
    )
    cmds_patrol, _ = runner.plan_step(safe_snap, now=1.0)
    assert active_sc.phase == "scouting"
    assert any(c.action == "stance_hold_position" for _, c in cmds_patrol)
    assert any(c.action == "move" for _, c in cmds_patrol)

    # Enemy appears ahead at (1150, 1150) within evade_radius -> scout must evade AWAY (x < 1000, y < 1000)!
    hot_snap = safe_snap.model_copy(
        update={
            "frame": 12,
            "visible_enemies": [
                VisibleEnemy(id=601, unit_type="allied_guardian_tank", x=1150, y=1150, hp=360, hp_max=360)
            ],
        }
    )
    cmds_evade, _ = runner.plan_step(hot_snap, now=2.0)
    assert active_sc.phase == "evading"
    assert all(c.action != "attack" for _, c in cmds_evade)
    evade_cmd = next(c for _, c in cmds_evade if "evade_enemy_fire" in c.reason)
    assert evade_cmd.x < 1000.0 and evade_cmd.y < 1000.0


def test_global_estop_hotkey_lifecycle() -> None:
    hk = GlobalEstopHotkey(lambda: None)
    hk.start()
    hk.stop()
    assert not hk.registered
