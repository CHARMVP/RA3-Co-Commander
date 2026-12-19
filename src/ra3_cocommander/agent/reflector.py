"""Post-match offline reflector & human-gated candidate Skill promotion."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .ledger import CommandLedger, LedgerEntry


class PostMatchReflector:
    """Writes unverified post-match lessons ONLY into skills/_candidates/ and promotes only with human approval."""

    VALID_LAYERS = ("macro", "tactics", "micro")

    def __init__(self, repo_root: Path) -> None:
        self.repo_root = Path(repo_root)
        self.candidates_dir = self.repo_root / "skills" / "_candidates"
        self.candidates_dir.mkdir(parents=True, exist_ok=True)

    def reflect(self, ledger_path: Path, *, session_id: str, faction: str = "soviet") -> Path:
        entries = CommandLedger.load_jsonl(ledger_path)
        proposed = [e for e in entries if e.stage == "proposed"]
        accepted = [e for e in entries if e.stage == "accepted" and e.payload.get("accepted")]
        rejected = [e for e in entries if e.stage == "validated" and not e.payload.get("valid")]
        effects = [e for e in entries if e.stage == "observed_effect"]
        feedbacks = [e for e in entries if e.stage == "feedback"]

        chains: dict[str, list[LedgerEntry]] = defaultdict(list)
        for e in entries:
            chains[e.decision_id].append(e)

        used_skills: set[str] = set()
        for e in proposed:
            for sid in e.payload.get("loaded_skills") or ():
                used_skills.add(str(sid))

        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_path = self.candidates_dir / f"candidate_{session_id}_{ts}.md"

        lines = [
            "---",
            f"id: candidate-{session_id}",
            "layer: tactics",
            "profile: vanilla_1.12",
            f"faction: {faction}",
            "status: candidate_unverified",
            f"source_ledger: {ledger_path.name}",
            f"tags: [{', '.join(sorted(used_skills)) if used_skills else 'post_match'}]",
            "---",
            "",
            f"# 战后候选复盘（{session_id}）",
            "",
            "> 本文件由战后复盘器自动生成，位于 `skills/_candidates/`，**不会自动生效**；请人工审核或固定测试局验收后再合入 `skills/`。",
            "",
            "## 统计摘要",
            f"- 提出决策数：{len(proposed)}",
            f"- 校验拒绝数：{len(rejected)}",
            f"- 桥接接受数：{len(accepted)}",
            f"- 观测到效果记录：{len(effects)}",
            "",
            "## 因果时间线",
        ]
        for dec_id, dec_entries in chains.items():
            stages = " -> ".join(e.stage for e in dec_entries)
            order = next(
                (str(e.payload.get("player_order", "")) for e in dec_entries if e.stage == "proposed"),
                "",
            )
            lines.append(f"- `{dec_id}` (`{stages}`): {order}")

        lines.extend(["", "## 观测效果与经验建议"])
        if effects:
            for ef in effects:
                lines.append(f"- [frame {ef.frame}] {ef.payload.get('summary', '')}")
        else:
            lines.append("- 本局暂无显式效果记录。")
        if feedbacks:
            lines.append("")
            lines.append("## 后续修订建议")
            for fb in feedbacks:
                lines.append(f"- {fb.payload.get('lesson', '')}")

        out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return out_path

    def promote_candidate(
        self,
        candidate_path: Path,
        *,
        approved_by_human: bool,
        target_layer: str = "tactics",
    ) -> Path:
        """Promotes an audited candidate into verified skills/{layer}/; refuses without human approval."""
        if not approved_by_human:
            raise PermissionError("Refusing to promote candidate skill without explicit human approval")
        if target_layer not in self.VALID_LAYERS:
            raise ValueError(f"Invalid target layer: {target_layer}")
        src = Path(candidate_path)
        if not src.is_file():
            raise FileNotFoundError(f"Candidate skill not found: {src}")

        text = src.read_text(encoding="utf-8")
        promoted_text = text.replace("status: candidate_unverified", "status: verified")
        dest_dir = self.repo_root / "skills" / target_layer
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / src.name
        dest.write_text(promoted_text, encoding="utf-8")
        return dest
