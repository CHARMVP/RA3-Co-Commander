"""Lightweight tkinter status & E-Stop desktop panel for RA3 Co-Commander."""

from __future__ import annotations

import asyncio
import threading
import tkinter as tk
from pathlib import Path
from tkinter import scrolledtext

from ra3_cocommander.agent import AsyncStrategicOrchestrator, CommandLedger
from ra3_cocommander.ipc import AsyncPipeClient
from ra3_cocommander.knowledge import KnowledgeBase
from ra3_cocommander.runtime import AsyncRuntimeLoop
from ra3_cocommander.skills import SkillRouter
from ra3_cocommander.state import WorldStateStore

from .hotkey import GlobalEstopHotkey

ESTOP_INERTIA_NOTICE = (
    "E-Stop 已清空待发送队列并释放全部 AGENT_LEASE。"
    "注意：已进入游戏引擎执行的移动/攻击命令可能惯性继续，直到新命令覆盖或显式 stop。"
)


class CoCommanderPanel:
    """Always-on-top lightweight tactical status, command input, and E-Stop panel."""

    def __init__(
        self,
        *,
        repo_root: Path,
        pipe_name: str,
        faction: str = "soviet",
        tick_hz: float = 10.0,
        session_id: str = "panel",
        provider: object | None = None,
    ) -> None:
        self.repo_root = Path(repo_root)
        self.pipe_name = pipe_name
        self.faction = faction
        self.tick_hz = tick_hz
        self.session_id = session_id
        self.provider = provider

        self._loop: asyncio.AbstractEventLoop | None = None
        self._bg_thread: threading.Thread | None = None
        self._client: AsyncPipeClient | None = None
        self._runtime: AsyncRuntimeLoop | None = None
        self._orch: AsyncStrategicOrchestrator | None = None
        self._hotkey: GlobalEstopHotkey | None = None
        self._stop_event: asyncio.Event | None = None

    def run(self) -> None:
        root = tk.Tk()
        root.title("RA3 Co-Commander (v1.12)")
        root.geometry("540x430")
        root.attributes("-topmost", True)

        status_var = tk.StringVar(value=f"Connecting to {self.pipe_name} ...")
        owner_var = tk.StringVar(value="PLAYER: - | AGENT_LEASE: - | NATIVE_AI: -")
        tasks_var = tk.StringVar(value="Active tasks: none")

        tk.Label(root, textvariable=status_var, font=("Segoe UI", 10, "bold"), anchor="w").pack(
            fill="x", padx=10, pady=(8, 2)
        )
        tk.Label(root, textvariable=owner_var, anchor="w").pack(fill="x", padx=10, pady=2)
        tk.Label(root, textvariable=tasks_var, anchor="w").pack(fill="x", padx=10, pady=2)

        log_box = scrolledtext.ScrolledText(root, height=12, state="disabled", font=("Consolas", 9))
        log_box.pack(fill="both", expand=True, padx=10, pady=6)

        def append_log(msg: str) -> None:
            def _do() -> None:
                log_box.configure(state="normal")
                log_box.insert("end", msg + "\n")
                log_box.see("end")
                log_box.configure(state="disabled")

            root.after(0, _do)

        def send_text(text: str) -> None:
            if not text or self._loop is None or self._orch is None:
                return
            append_log(f"> {text}")

            async def _send() -> None:
                assert self._orch is not None
                dec_id, ok, detail = await self._orch.handle_order(text)
                append_log(f"  [{dec_id}] ok={ok} {detail}")

            asyncio.run_coroutine_threadsafe(_send(), self._loop)

        quick_frame = tk.Frame(root)
        quick_frame.pack(fill="x", padx=10, pady=(2, 2))
        for label, order_text in (
            ("开始运营(挂载AI)", "开始运营"),
            ("建矿场", "在矿位建造矿场"),
            ("侦察(避火)", "派侦察避开火力探查"),
        ):
            tk.Button(
                quick_frame,
                text=label,
                command=lambda o=order_text: send_text(o),
            ).pack(side="left", padx=(0, 4))

        quick_frame2 = tk.Frame(root)
        quick_frame2.pack(fill="x", padx=10, pady=(2, 4))
        for label, order_text in (
            ("守家", "防守主基地"),
            ("进攻", "进攻"),
            ("骚扰", "骚扰"),
            ("撤退", "撤退"),
            ("暂停AI", "暂停AI"),
        ):
            tk.Button(
                quick_frame2,
                text=label,
                command=lambda o=order_text: send_text(o),
            ).pack(side="left", padx=(0, 4))

        cmd_frame = tk.Frame(root)
        cmd_frame.pack(fill="x", padx=10, pady=4)
        entry = tk.Entry(cmd_frame, font=("Segoe UI", 10))
        entry.pack(side="left", fill="x", expand=True, padx=(0, 6))

        def submit_order(_event: object = None) -> None:
            text = entry.get().strip()
            if not text:
                return
            entry.delete(0, "end")
            send_text(text)

        tk.Button(cmd_frame, text="发送指令", command=submit_order).pack(side="right")
        entry.bind("<Return>", submit_order)

        def trigger_estop() -> None:
            if self._loop is None or self._runtime is None:
                return

            async def _do_estop() -> None:
                assert self._runtime is not None
                released = await self._runtime.estop(pause_native_ai=False)
                ms = self._runtime.last_estop_latency_ms or 0.0
                append_log(f"[E-STOP] released={released} ({ms:.1f} ms). {ESTOP_INERTIA_NOTICE}")

            asyncio.run_coroutine_threadsafe(_do_estop(), self._loop)

        tk.Button(
            root,
            text="E-STOP  (Ctrl+Shift+Backspace)",
            command=trigger_estop,
            bg="#C62828",
            fg="white",
            font=("Segoe UI", 11, "bold"),
            height=2,
        ).pack(fill="x", padx=10, pady=(4, 10))

        self._hotkey = GlobalEstopHotkey(trigger_estop)
        if self._hotkey.start():
            append_log("[Hotkey] Global Ctrl+Shift+Backspace registered.")

        def bg_runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            loop.run_until_complete(self._async_main(append_log))
            loop.close()

        self._bg_thread = threading.Thread(target=bg_runner, name="ra3cc-panel-async", daemon=True)
        self._bg_thread.start()

        def poll_ui() -> None:
            if self._runtime and self._runtime.world_state.latest:
                s = self._runtime.world_state.summary_dict()
                ow = s.get("ownership_counts", {})
                status_var.set(
                    f"Connected | Frame {s.get('frame')} | Credits {s.get('credits')} | Ticks {self._runtime.tick_count}"
                )
                owner_var.set(
                    f"PLAYER: {ow.get('PLAYER', 0)} | AGENT_LEASE: {ow.get('AGENT_LEASE', 0)} | NATIVE_AI: {ow.get('NATIVE_AI', 0)}"
                )
                active_desc = [
                    f"{tid}({t.task.task_type}:{t.phase}, n={len(t.unit_ids)})"
                    for tid, t in self._runtime.runner.active_tasks.items()
                ]
                tasks_var.set("Active tasks: " + (", ".join(active_desc) if active_desc else "none"))
            root.after(250, poll_ui)

        def on_close() -> None:
            if self._hotkey:
                self._hotkey.stop()
            if self._loop and self._stop_event:
                self._loop.call_soon_threadsafe(self._stop_event.set)
            root.destroy()

        root.protocol("WM_DELETE_WINDOW", on_close)
        root.after(250, poll_ui)
        root.mainloop()

    async def _async_main(self, append_log: object) -> None:
        log = append_log if callable(append_log) else lambda _: None
        kb = KnowledgeBase(self.repo_root)
        skills = SkillRouter(self.repo_root)
        store = WorldStateStore()
        ledger = CommandLedger(self.repo_root / "memory" / "match_lessons" / f"session_{self.session_id}.jsonl")
        self._stop_event = asyncio.Event()

        try:
            async with AsyncPipeClient(self.pipe_name) as client:
                self._client = client
                hello = await client.hello()
                log(f"[Connected] build={hello.build_tag} mode={hello.mode} verified={hello.verified}")
                runtime = AsyncRuntimeLoop(client, kb, store, tick_hz=self.tick_hz)
                orch = AsyncStrategicOrchestrator(
                    runtime=runtime,
                    kb=kb,
                    skill_router=skills,
                    ledger=ledger,
                    provider=self.provider,  # type: ignore[arg-type]
                    faction=self.faction,
                )
                runtime.on_event = orch.on_battle_event
                self._runtime = runtime
                self._orch = orch
                await runtime.start()
                await self._stop_event.wait()
                await runtime.estop()
                await runtime.stop()
        except Exception as exc:
            log(f"[Error] {exc}")
