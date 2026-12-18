"""Five-stage authoritative Command Ledger persisted as JSONL."""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

Stage = Literal["proposed", "validated", "accepted", "observed_effect", "feedback"]


@dataclass
class LedgerEntry:
    decision_id: str
    stage: Stage
    timestamp: float
    frame: int
    payload: dict[str, Any] = field(default_factory=dict)


class CommandLedger:
    """Append-only causal log: proposed -> validated -> accepted -> observed_effect -> feedback."""

    def __init__(self, log_path: Path) -> None:
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.entries: list[LedgerEntry] = []

    def record(self, decision_id: str, stage: Stage, frame: int, payload: dict[str, Any]) -> LedgerEntry:
        entry = LedgerEntry(
            decision_id=decision_id,
            stage=stage,
            timestamp=time.time(),
            frame=frame,
            payload=payload,
        )
        self.entries.append(entry)
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(entry), ensure_ascii=False) + "\n")
        return entry

    def recent_feedback(self, limit: int = 5) -> list[dict[str, Any]]:
        fb = [e for e in self.entries if e.stage in ("observed_effect", "feedback")]
        return [asdict(e) for e in fb[-limit:]]

    @classmethod
    def load_jsonl(cls, log_path: Path) -> list[LedgerEntry]:
        entries: list[LedgerEntry] = []
        p = Path(log_path)
        if not p.is_file():
            return entries
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            raw = json.loads(line)
            entries.append(
                LedgerEntry(
                    decision_id=raw["decision_id"],
                    stage=raw["stage"],
                    timestamp=float(raw["timestamp"]),
                    frame=int(raw["frame"]),
                    payload=dict(raw.get("payload") or {}),
                )
            )
        return entries
