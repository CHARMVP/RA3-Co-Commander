"""CLI entry point for RA3 Co-Commander (Vanilla v1.12)."""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from pathlib import Path

from ra3_cocommander.agent import (
    CommandLedger,
    OpenAICompatibleProvider,
    PostMatchReflector,
    RuleBasedFallbackProvider,
    StrategicOrchestrator,
)
from ra3_cocommander.ipc import Win32PipeClient
from ra3_cocommander.knowledge import KnowledgeBase
from ra3_cocommander.runtime import TacticalRunner
from ra3_cocommander.skills import SkillRouter
from ra3_cocommander.state import WorldStateStore


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _run_console(pipe_name: str, faction: str) -> int:
    root = _repo_root()
    session_id = uuid.uuid4().hex[:8]
    ledger_path = root / "memory" / "match_lessons" / f"session_{session_id}.jsonl"

    kb = KnowledgeBase(root)
    skills = SkillRouter(root)
    store = WorldStateStore()
    ledger = CommandLedger(ledger_path)

    api_key = os.environ.get("OPENAI_API_KEY", "")
    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    model = os.environ.get("RA3_LLM_MODEL", "gpt-4o-mini")
    provider = (
        OpenAICompatibleProvider(base_url=base_url, api_key=api_key, model=model)
        if api_key
        else RuleBasedFallbackProvider()
    )

    print(f"Connecting to {pipe_name} (provider={type(provider).__name__}, skills={len(skills.index)})...")
    with Win32PipeClient(pipe_name) as client:
        hello = client.hello()
        print(f"Connected: build={hello.build_tag} mode={hello.mode} verified={hello.verified}")
        runner = TacticalRunner(client, kb)
        orch = StrategicOrchestrator(
            runner=runner,
            world_state=store,
            kb=kb,
            skill_router=skills,
            ledger=ledger,
            provider=provider,
            faction=faction,
        )
        print("Commands: natural language order | status | step | estop | reflect | quit")
        while True:
            try:
                line = input("co-commander> ").strip()
            except (EOFError, KeyboardInterrupt):
                runner.estop()
                break
            if not line:
                continue
            if line in ("quit", "exit"):
                runner.estop()
                break
            snap = client.get_snapshot()
            events = store.update(snap)
            for ev in events:
                print(f"  [event] {ev.event_type}: {ev.detail}")
            if line == "status":
                print(" ", store.summary_dict())
                print("  active_tasks:", list(runner.active_tasks.keys()))
            elif line == "step":
                dispatched = runner.step(snap)
                print(f"  dispatched {len(dispatched)} micro orders:", [(a.action, a.unit_ids, a.reason) for _, a, _ in dispatched])
            elif line == "reflect":
                out = PostMatchReflector(root).reflect(ledger_path, session_id=session_id, faction=faction)
                print(f"  candidate skill written to: {out}")
            else:
                dec_id, ok, detail = orch.handle_order(line, snap)
                print(f"  decision={dec_id} ok={ok} detail={detail}")
                if ok:
                    snap2 = client.get_snapshot()
                    store.update(snap2)
                    dispatched = runner.step(snap2)
                    print(f"  immediate micro orders: {len(dispatched)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ra3-cocommander", description="RA3 v1.12 AI Co-Commander CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run_p = sub.add_parser("run", help="Connect to native bridge Named Pipe")
    run_p.add_argument("--pipe", default=r"\\.\pipe\RA3CoCommander.sim", help="Named Pipe path")
    run_p.add_argument("--faction", default="soviet", choices=["soviet", "allied", "empire"])

    args = parser.parse_args(argv)
    if args.cmd == "run":
        return _run_console(args.pipe, args.faction)
    return 0


if __name__ == "__main__":
    sys.exit(main())
