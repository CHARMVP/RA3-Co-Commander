"""End-to-end Win32 Named Pipe integration tests against compiled x86 ra3_bridge_sim.exe."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from ra3_cocommander.agent import (
    CommandLedger,
    OpenAICompatibleProvider,
    PostMatchReflector,
    StrategicOrchestrator,
)
from ra3_cocommander.ipc import ControlOwner, Win32PipeClient
from ra3_cocommander.knowledge import KnowledgeBase
from ra3_cocommander.runtime import TacticalRunner
from ra3_cocommander.skills import SkillRouter
from ra3_cocommander.state import WorldStateStore

REPO_ROOT = Path(__file__).resolve().parents[1]
SIM_EXE = REPO_ROOT / "native" / "build" / "ra3_bridge_sim.exe"


@pytest.fixture()
def sim_pipe():
    if not SIM_EXE.is_file():
        pytest.skip(f"Compiled x86 bridge simulator missing: {SIM_EXE}")
    pipe_name = rf"\\.\pipe\RA3CoCommander.pytest.{os.getpid()}.{time.time_ns()}"
    proc = subprocess.Popen(
        [str(SIM_EXE), "--pipe", pipe_name, "--heartbeat-ms", "600"],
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


def test_full_e2e_natural_language_micro_reclaim_estop_and_reflection(
    sim_pipe: str, tmp_path: Path
) -> None:
    kb = KnowledgeBase(REPO_ROOT)
    router = SkillRouter(REPO_ROOT)
    store = WorldStateStore()
    ledger_path = tmp_path / "session_e2e.jsonl"
    ledger = CommandLedger(ledger_path)

    with Win32PipeClient(sim_pipe) as client:
        hello = client.hello()
        assert hello.verified and hello.build_tag == "retail-2009"

        snap = client.get_snapshot()
        store.update(snap)
        # Fog-of-war: hidden enemy #299 must never leak.
        assert all(e.id != 299 for e in snap.visible_enemies)

        runner = TacticalRunner(client, kb)
        # Use OpenAICompatibleProvider pointed at an unreachable local port to verify
        # non-blocking fallback degradation when LLM endpoint fails.
        provider = OpenAICompatibleProvider(
            base_url="http://127.0.0.1:1",
            api_key="dummy",
            model="test-model",
            timeout_s=0.3,
        )
        orch = StrategicOrchestrator(
            runner=runner,
            world_state=store,
            kb=kb,
            skill_router=router,
            ledger=ledger,
            provider=provider,
            faction="soviet",
        )

        # 1. Ambiguous order must be rejected cleanly without acquiring leases.
        bad_id, bad_ok, bad_reason = orch.handle_order("随便打打", snap)
        assert not bad_ok and bad_reason == "ambiguous_or_missing_zone"
        assert len(runner.active_tasks) == 0

        # 2. Valid Chinese strategic order with HP threshold and no-chase rule.
        dec_id, ok, lease_id = orch.handle_order(
            "守住北矿，血量低于30%撤到集合点，不要追击", snap
        )
        assert ok, f"Expected task accepted, got {lease_id}"
        active = next(iter(runner.active_tasks.values()))
        # PLAYER-owned Apocalypse Tank #109 must never be touched.
        assert 109 not in active.unit_ids

        snap2 = client.get_snapshot()
        store.update(snap2)
        dispatched = runner.step(snap2)
        assert any(c.action == "move" and 102 in c.unit_ids for _, c, _ in dispatched)
        assert any(c.action == "attack" and c.target_id == 202 for _, c, _ in dispatched)

        # Wait 2 ticks (~250ms) and verify observable battlefield effects.
        time.sleep(0.25)
        snap3 = client.get_snapshot()
        store.update(snap3)
        u102_0 = next(u for u in snap.friendly_units if u.id == 102)
        u102_1 = next(u for u in snap3.friendly_units if u.id == 102)
        assert u102_1.x < u102_0.x and u102_1.y < u102_0.y
        e202_after = next((e for e in snap3.visible_enemies if e.id == 202), None)
        assert e202_after is None or e202_after.hp < 180.0

        orch.record_effect_and_feedback(
            dec_id,
            snap3.frame,
            effect_summary="Low-HP Hammer #102 retreated toward main_rally; squad focus-fired Vindicator #202",
            metrics={"retreated_unit": 102, "vindicator_remaining_hp": 0.0 if e202_after is None else e202_after.hp},
            lesson="Keep Bullfrogs grouped with Hammers when defending north_ore against Allied air.",
        )

        # 3. Player reclaim preemption immediately removes #101 from active lease.
        rec = client.request({"type": "sim_player_reclaim", "unit_id": 101})
        assert rec["from_lease_id"] == lease_id
        snap4 = client.get_snapshot()
        evs = store.update(snap4)
        assert any(ev.event_type == "unit_reclaimed" and ev.unit_id == 101 for ev in evs)
        runner.step(snap4)
        assert 101 not in active.unit_ids

        # 4. Production ownership inheritance over live bridge.
        born_ai = client.request({"type": "sim_unit_born", "unit_id": 701, "producer_id": 801})
        born_player = client.request({"type": "sim_unit_born", "unit_id": 702, "producer_id": 802})
        assert born_ai["owner"] == "NATIVE_AI"
        assert born_player["owner"] == "PLAYER"

        # 5. E-Stop releases all remaining leases.
        _, estop_ok, _ = orch.handle_order("急停", snap4)
        assert estop_ok
        snap5 = client.get_snapshot()
        assert all(u.owner != ControlOwner.AGENT_LEASE for u in snap5.friendly_units)

    # 6. Post-match reflection writes ONLY to skills/_candidates/ inside tmp_path.
    reflector = PostMatchReflector(tmp_path)
    cand = reflector.reflect(ledger_path, session_id="e2e_test", faction="soviet")
    assert cand.is_file() and cand.parent.name == "_candidates"
    text = cand.read_text(encoding="utf-8")
    assert "status: candidate_unverified" in text
    assert "提出决策数：3" in text
    assert "校验拒绝数：1" in text
    assert "观测到效果记录：1" in text


def test_watchdog_releases_leases_on_heartbeat_timeout(sim_pipe: str) -> None:
    with Win32PipeClient(sim_pipe) as client:
        ack = client.lease_acquire("L_wd", "wd_task", [101, 102], ttl_frames=900)
        assert ack.accepted and len(ack.leased_units) == 2

        # Stay silent past the 600ms simulator heartbeat timeout.
        time.sleep(0.85)
        hb = client.heartbeat()
        assert hb["active_leases"] == 0
        assert hb["watchdog_releases"] >= 1
