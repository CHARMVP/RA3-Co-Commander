"""CLI entry point for RA3 Co-Commander (Vanilla v1.12)."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid
from pathlib import Path

from ra3_cocommander.agent import (
    AsyncStrategicOrchestrator,
    CommandLedger,
    OpenAICompatibleProvider,
    PostMatchReflector,
    RuleBasedFallbackProvider,
)
from ra3_cocommander.ipc import AsyncPipeClient
from ra3_cocommander.knowledge import KnowledgeBase
from ra3_cocommander.runtime import AsyncRuntimeLoop
from ra3_cocommander.skills import SkillRouter
from ra3_cocommander.state import WorldStateStore
from ra3_cocommander.ui import CoCommanderPanel, GlobalEstopHotkey
from ra3_cocommander.ui.panel import ESTOP_INERTIA_NOTICE


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _build_provider() -> OpenAICompatibleProvider | RuleBasedFallbackProvider:
    api_key = os.environ.get("OPENAI_API_KEY", "")
    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    model = os.environ.get("RA3_LLM_MODEL", "gpt-4o-mini")
    if api_key:
        return OpenAICompatibleProvider(base_url=base_url, api_key=api_key, model=model)
    return RuleBasedFallbackProvider()


async def _run_console_async(pipe_name: str, faction: str, tick_hz: float) -> int:
    root = _repo_root()
    session_id = uuid.uuid4().hex[:8]
    ledger_path = root / "memory" / "match_lessons" / f"session_{session_id}.jsonl"

    kb = KnowledgeBase(root)
    skills = SkillRouter(root)
    store = WorldStateStore()
    ledger = CommandLedger(ledger_path)
    provider = _build_provider()

    print(
        f"Connecting to {pipe_name} (provider={type(provider).__name__}, "
        f"skills={len(skills.index)}, tick_hz={tick_hz:.0f} Hz)..."
    )
    loop = asyncio.get_running_loop()
    async with AsyncPipeClient(pipe_name) as client:
        hello = await client.hello()
        print(
            f"Connected: build={hello.build_tag} mode={hello.mode} "
            f"verified={hello.verified} sp_allowed={hello.singleplayer_allowed}"
        )
        runtime = AsyncRuntimeLoop(client, kb, store, tick_hz=tick_hz)
        orch = AsyncStrategicOrchestrator(
            runtime=runtime,
            kb=kb,
            skill_router=skills,
            ledger=ledger,
            provider=provider,
            faction=faction,
        )
        runtime.on_event = orch.on_battle_event
        await runtime.start()

        def _on_global_estop() -> None:
            async def _fire() -> None:
                released = await runtime.estop(pause_native_ai=False)
                ms = runtime.last_estop_latency_ms or 0.0
                print(f"\n[GLOBAL E-STOP] released={released} ({ms:.1f} ms). {ESTOP_INERTIA_NOTICE}")

            asyncio.run_coroutine_threadsafe(_fire(), loop)

        hotkey = GlobalEstopHotkey(_on_global_estop)
        if hotkey.start():
            print("Global E-Stop hotkey active: Ctrl+Shift+Backspace")

        print("Commands: natural language order | status | estop | reflect | reload-skills | quit")
        try:
            while True:
                try:
                    line = (await asyncio.to_thread(input, "co-commander> ")).strip()
                except (EOFError, KeyboardInterrupt):
                    await runtime.estop()
                    break
                if not line:
                    continue
                if line in ("quit", "exit"):
                    await runtime.estop()
                    break
                if line == "status":
                    print(" ", store.summary_dict())
                    print(
                        "  active_tasks:",
                        {
                            tid: f"{a.task.task_type}:{a.phase}(n={len(a.unit_ids)})"
                            for tid, a in runtime.runner.active_tasks.items()
                        },
                    )
                    print(f"  ticks={runtime.tick_count} orders={runtime.total_orders_dispatched} renewals={runtime.leases_renewed}")
                elif line == "estop":
                    released = await runtime.estop()
                    ms = runtime.last_estop_latency_ms or 0.0
                    print(f"  estop released={released} ({ms:.1f} ms). {ESTOP_INERTIA_NOTICE}")
                elif line == "reload-skills":
                    skills.reload()
                    print(f"  reloaded {len(skills.index)} verified skills")
                elif line == "reflect":
                    out = PostMatchReflector(root).reflect(ledger_path, session_id=session_id, faction=faction)
                    print(f"  candidate skill written to: {out}")
                else:
                    dec_id, ok, detail = await orch.handle_order(line)
                    print(f"  decision={dec_id} ok={ok} detail={detail}")
        finally:
            hotkey.stop()
            await runtime.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ra3-cocommander", description="RA3 v1.12 AI Co-Commander CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run_p = sub.add_parser("run", help="Run continuous 5-15 Hz async Co-Commander console")
    run_p.add_argument("--pipe", default=r"\\.\pipe\RA3CoCommander.sim", help="Named Pipe path")
    run_p.add_argument("--faction", default="soviet", choices=["soviet", "allied", "empire"])
    run_p.add_argument("--hz", type=float, default=10.0, help="L3 deterministic loop frequency (5-15 Hz)")

    panel_p = sub.add_parser("panel", help="Launch lightweight desktop status & E-Stop panel")
    panel_p.add_argument("--pipe", default=r"\\.\pipe\RA3CoCommander.sim", help="Named Pipe path")
    panel_p.add_argument("--faction", default="soviet", choices=["soviet", "allied", "empire"])
    panel_p.add_argument("--hz", type=float, default=10.0, help="L3 deterministic loop frequency (5-15 Hz)")

    ref_p = sub.add_parser("reflect", help="Generate post-match candidate skill from a ledger JSONL")
    ref_p.add_argument("--ledger", required=True, help="Path to session_*.jsonl ledger file")
    ref_p.add_argument("--session", default="manual", help="Session identifier")
    ref_p.add_argument("--faction", default="soviet", choices=["soviet", "allied", "empire"])

    prom_p = sub.add_parser("promote", help="Promote a human-reviewed candidate skill into verified skills/")
    prom_p.add_argument("--candidate", required=True, help="Path to candidate markdown in skills/_candidates/")
    prom_p.add_argument("--layer", default="tactics", choices=["macro", "tactics", "micro"])
    prom_p.add_argument("--approve", action="store_true", help="Explicit human approval required to promote")

    args = parser.parse_args(argv)
    root = _repo_root()
    if args.cmd == "run":
        return asyncio.run(_run_console_async(args.pipe, args.faction, args.hz))
    if args.cmd == "panel":
        CoCommanderPanel(
            repo_root=root,
            pipe_name=args.pipe,
            faction=args.faction,
            tick_hz=args.hz,
            provider=_build_provider(),
        ).run()
        return 0
    if args.cmd == "reflect":
        out = PostMatchReflector(root).reflect(
            Path(args.ledger), session_id=args.session, faction=args.faction
        )
        print(f"Candidate skill written to: {out}")
        return 0
    if args.cmd == "promote":
        dest = PostMatchReflector(root).promote_candidate(
            Path(args.candidate), approved_by_human=args.approve, target_layer=args.layer
        )
        print(f"Promoted verified skill to: {dest}")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
