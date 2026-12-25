"""Controlled, user-approved Self-Evolution engine for Stellaris Council.

Allows the connected LLM (or external MCP agent) to:
  1. Inspect/search source code strictly inside this repository.
  2. Pause the live game if requested and submit a structured code patch
     proposal (`EvolutionProposal`) with a full unified diff preview.
  3. Only AFTER explicit human approval: back up originals, apply the edits,
     run `py_compile` + unit tests automatically, **auto-rollback immediately**
     if any check fails, optionally rebuild native components (`bridge`,
     `fastparse`, `app`), and keep 1-click manual rollback available.

Hard security invariants:
  - Strictly sandboxed to ``REPO_ROOT`` (rejects path traversal & symlink escape).
  - Never modifies `.git/`, `.env`, `LICENSE`, `runtime/`, or `Stellaris Council.app/`.
  - Never touches game bundle, mods, or player `.sav` files.
"""

from __future__ import annotations

import difflib
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_FORBIDDEN_PREFIXES = (".git", ".env", "LICENSE", "runtime", "Stellaris Council.app")
_ALLOWED_SEARCH_DIRS = ("src", "native", "tests", "tools", "scripts", "docs")
_ALLOWED_REBUILD_TARGETS = {
    "none": None,
    "fastparse": "native/fast_parser/build_fastparse.sh",
    "bridge": "native/macos_bridge/build_macos.sh",
    "app": "native/macos_app/build_app.sh",
}


def resolve_repo_file(repo_root: Path, rel_path: str) -> Path:
    """Resolve ``rel_path`` strictly inside ``repo_root`` or raise ValueError."""
    root = Path(repo_root).resolve()
    clean = str(rel_path or "").strip().lstrip("/")
    if not clean:
        raise ValueError("empty file path")
    parts = Path(clean).parts
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"path traversal refused: {rel_path!r}")
    for pref in _FORBIDDEN_PREFIXES:
        if clean == pref or clean.startswith(pref + "/"):
            raise ValueError(f"protected path refused: {rel_path!r}")

    candidate = (root / clean).resolve()
    if os.path.commonpath([str(root), str(candidate)]) != str(root):
        raise ValueError(f"path escapes repository root: {rel_path!r}")
    return candidate


def inspect_console_code(
    rel_path: str,
    start_line: int = 1,
    end_line: int = 160,
    repo_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Read-only numbered excerpt of a file inside this repository."""
    root = Path(repo_root or DEFAULT_REPO_ROOT).resolve()
    target = resolve_repo_file(root, rel_path)
    if not target.is_file():
        return {"ok": False, "error": f"file not found: {rel_path}"}
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    s = max(1, int(start_line))
    e = min(len(lines), max(s, int(end_line)))
    # Cap excerpt length to keep prompts compact
    if e - s > 300:
        e = s + 300
    numbered = "\n".join(f"{i}: {lines[i - 1]}" for i in range(s, e + 1))
    return {
        "ok": True,
        "path": str(target.relative_to(root)),
        "total_lines": len(lines),
        "start_line": s,
        "end_line": e,
        "content": numbered,
    }


def search_console_code(
    query: str,
    subdir: str = "src",
    limit: int = 40,
    repo_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Read-only substring search across an allowed repository directory."""
    q = str(query or "").strip()
    if not q:
        return {"ok": False, "error": "empty query"}
    root = Path(repo_root or DEFAULT_REPO_ROOT).resolve()
    sub = str(subdir or "src").strip().strip("/")
    if sub not in _ALLOWED_SEARCH_DIRS:
        sub = "src"
    base = root / sub
    if not base.is_dir():
        return {"ok": True, "matches": []}

    q_low = q.lower()
    matches: List[Dict[str, Any]] = []
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix in (".dylib", ".icns", ".png", ".pyc", ".sav", ".so"):
            continue
        if "/build/" in str(path):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if q_low in line.lower():
                matches.append(
                    {
                        "path": str(path.relative_to(root)),
                        "line": lineno,
                        "text": line[:200],
                    }
                )
                if len(matches) >= limit:
                    return {"ok": True, "matches": matches, "truncated": True}
    return {"ok": True, "matches": matches, "truncated": False}


@dataclass
class EvolutionProposal:
    id: str
    title: str
    diagnosis: str
    rationale: str
    edits: List[Dict[str, Any]]
    diff: str
    rebuild_target: str = "none"
    status: str = "pending_approval"  # pending_approval | applied | rejected | failed_rolled_back | rolled_back
    created_at: float = field(default_factory=time.time)
    test_output: str = ""
    rebuild_output: str = ""
    backup_dir: str = ""
    paused_game: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "diagnosis": self.diagnosis,
            "rationale": self.rationale,
            "files": sorted({str(e.get("path") or "") for e in self.edits if e.get("path")}),
            "edit_count": len(self.edits),
            "diff": self.diff,
            "rebuild_target": self.rebuild_target,
            "status": self.status,
            "created_at": self.created_at,
            "test_output": self.test_output,
            "rebuild_output": self.rebuild_output,
            "can_rollback": bool(self.backup_dir and self.status == "applied"),
            "paused_game": self.paused_game,
        }


class SelfEvolutionManager:
    """Manages proposed patches, backups, automated test gates, and rollbacks."""

    def __init__(
        self,
        repo_root: Optional[Path] = None,
        run_tests: bool = True,
    ) -> None:
        self.repo_root = Path(repo_root or DEFAULT_REPO_ROOT).resolve()
        self.backup_root = self.repo_root / "runtime" / "evolve_backups"
        self.run_tests = run_tests
        self.proposals: Dict[str, EvolutionProposal] = {}

    def propose(
        self,
        title: str,
        diagnosis: str,
        edits: List[Dict[str, Any]],
        rationale: str = "",
        pause_game: bool = True,
        rebuild_target: str = "none",
        bridge: Any = None,
    ) -> Dict[str, Any]:
        if not edits:
            return {"ok": False, "error": "edits list cannot be empty"}
        if rebuild_target not in _ALLOWED_REBUILD_TARGETS:
            return {"ok": False, "error": f"invalid rebuild_target: {rebuild_target!r}"}

        # Validate every edit and simulate resulting contents to build a clean unified diff
        simulated: Dict[Path, str] = {}
        originals: Dict[Path, Optional[str]] = {}
        for idx, edit in enumerate(edits):
            rel = str(edit.get("path") or "").strip()
            abs_path = resolve_repo_file(self.repo_root, rel)
            if abs_path not in originals:
                originals[abs_path] = (
                    abs_path.read_text(encoding="utf-8") if abs_path.is_file() else None
                )
                simulated[abs_path] = originals[abs_path] or ""

            if "new_content" in edit and edit["new_content"] is not None:
                # Only allow creating new files under src/ or tests/
                rel_norm = str(abs_path.relative_to(self.repo_root))
                if not (rel_norm.startswith("src/") or rel_norm.startswith("tests/")):
                    return {"ok": False, "error": f"new file creation only allowed under src/ or tests/: {rel_norm}"}
                simulated[abs_path] = str(edit["new_content"])
            else:
                tgt = str(edit.get("target") or "")
                rep = str(edit.get("replacement") if edit.get("replacement") is not None else "")
                if not tgt:
                    return {"ok": False, "error": f"edit #{idx} missing target"}
                cur_text = simulated[abs_path]
                if originals[abs_path] is None:
                    return {"ok": False, "error": f"target file does not exist: {rel}"}
                if tgt not in cur_text:
                    return {"ok": False, "error": f"edit #{idx} target text not found in {rel}"}
                simulated[abs_path] = cur_text.replace(tgt, rep, 1)

        diff_parts: List[str] = []
        for abs_path in sorted(simulated):
            rel_norm = str(abs_path.relative_to(self.repo_root))
            old_lines = (originals[abs_path] or "").splitlines(keepends=True)
            new_lines = simulated[abs_path].splitlines(keepends=True)
            diff_parts.extend(
                difflib.unified_diff(
                    old_lines,
                    new_lines,
                    fromfile=f"a/{rel_norm}",
                    tofile=f"b/{rel_norm}",
                )
            )
        diff_text = "".join(diff_parts)

        # Pause live game safely if requested & bridge active
        did_pause = False
        if pause_game and bridge is not None:
            try:
                bi = bridge.bridge_info()
                if bi.get("connected") and bi.get("mode") == "active":
                    from .models import Action

                    res = bridge.execute(
                        Action(
                            turn=0,
                            empire_id=str(getattr(bridge.observe_shared(), "player_id", "0") or "0"),
                            kind="set_paused",
                            payload={"paused": True},
                            rationale=f"自我进化提议待审批：{title}",
                            actor="self_evolution",
                        )
                    )
                    did_pause = bool(res.ok)
            except Exception:
                did_pause = False

        pid = f"evo_{uuid.uuid4().hex[:8]}"
        prop = EvolutionProposal(
            id=pid,
            title=str(title or "Console Evolution"),
            diagnosis=str(diagnosis or ""),
            rationale=str(rationale or ""),
            edits=[dict(e) for e in edits],
            diff=diff_text,
            rebuild_target=rebuild_target,
            paused_game=did_pause,
        )
        self.proposals[pid] = prop
        return {"ok": True, "status": "pending_approval", "proposal": prop.as_dict()}

    def _restore_from_backup(self, backup_dir: Path) -> None:
        manifest_path = backup_dir / "manifest.json"
        if not manifest_path.is_file():
            return
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for entry in manifest.get("files") or []:
            rel = str(entry["path"])
            abs_path = resolve_repo_file(self.repo_root, rel)
            if entry.get("existed"):
                src = backup_dir / entry["backup_name"]
                if src.is_file():
                    abs_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, abs_path)
            else:
                if abs_path.is_file():
                    abs_path.unlink()

    def _verify_changes(self, touched_files: List[Path]) -> tuple[bool, str]:
        logs: List[str] = []
        py_files = [str(p) for p in touched_files if p.suffix == ".py" and p.is_file()]
        if py_files:
            proc = subprocess.run(
                [sys.executable, "-m", "py_compile", *py_files],
                cwd=str(self.repo_root),
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode != 0:
                return False, f"py_compile failed:\n{proc.stdout}\n{proc.stderr}"
            logs.append(f"py_compile OK ({len(py_files)} files)")

        if self.run_tests:
            env = dict(os.environ)
            env["PYTHONPATH"] = str(self.repo_root / "src")
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
                cwd=str(self.repo_root),
                env=env,
                capture_output=True,
                text=True,
                timeout=45,
                check=False,
            )
            out = (proc.stdout + "\n" + proc.stderr).strip()
            logs.append(out[-1600:])
            if proc.returncode != 0:
                return False, "\n".join(logs)
        return True, "\n".join(logs)

    def approve(self, proposal_id: str) -> Dict[str, Any]:
        prop = self.proposals.get(proposal_id)
        if prop is None:
            return {"ok": False, "error": f"unknown proposal {proposal_id}"}
        if prop.status != "pending_approval":
            return {"ok": False, "error": f"proposal {proposal_id} is {prop.status}"}

        # Create backup snapshot first
        backup_dir = self.backup_root / proposal_id
        backup_dir.mkdir(parents=True, exist_ok=True)
        manifest_files: List[Dict[str, Any]] = []
        seen: Dict[Path, str] = {}
        new_contents: Dict[Path, str] = {}

        try:
            for edit in prop.edits:
                abs_path = resolve_repo_file(self.repo_root, str(edit.get("path") or ""))
                if abs_path not in seen:
                    existed = abs_path.is_file()
                    rel = str(abs_path.relative_to(self.repo_root))
                    bname = rel.replace("/", "__")
                    if existed:
                        shutil.copy2(abs_path, backup_dir / bname)
                    seen[abs_path] = bname
                    manifest_files.append({"path": rel, "existed": existed, "backup_name": bname})
                    new_contents[abs_path] = (
                        abs_path.read_text(encoding="utf-8") if existed else ""
                    )

                if "new_content" in edit and edit["new_content"] is not None:
                    new_contents[abs_path] = str(edit["new_content"])
                else:
                    tgt = str(edit.get("target") or "")
                    rep = str(edit.get("replacement") if edit.get("replacement") is not None else "")
                    if tgt not in new_contents[abs_path]:
                        raise ValueError(f"target no longer matches in {abs_path.name}")
                    new_contents[abs_path] = new_contents[abs_path].replace(tgt, rep, 1)

            (backup_dir / "manifest.json").write_text(
                json.dumps({"id": proposal_id, "files": manifest_files}, indent=2),
                encoding="utf-8",
            )
            prop.backup_dir = str(backup_dir)

            # Write modified files
            touched = sorted(new_contents.keys())
            for abs_path in touched:
                abs_path.parent.mkdir(parents=True, exist_ok=True)
                abs_path.write_text(new_contents[abs_path], encoding="utf-8")

            # Verify automatically
            ok, verify_out = self._verify_changes(touched)
            prop.test_output = verify_out
            if not ok:
                self._restore_from_backup(backup_dir)
                prop.status = "failed_rolled_back"
                return {
                    "ok": False,
                    "status": prop.status,
                    "error": "验证测试未通过，已自动回滚所有文件。",
                    "proposal": prop.as_dict(),
                }

            # Optional native rebuild
            script_rel = _ALLOWED_REBUILD_TARGETS.get(prop.rebuild_target)
            if script_rel:
                script_path = self.repo_root / script_rel
                if script_path.is_file():
                    proc = subprocess.run(
                        ["bash", str(script_path)],
                        cwd=str(self.repo_root),
                        capture_output=True,
                        text=True,
                        timeout=60,
                        check=False,
                    )
                    prop.rebuild_output = (proc.stdout + "\n" + proc.stderr).strip()[-1000:]
                    if proc.returncode != 0:
                        self._restore_from_backup(backup_dir)
                        prop.status = "failed_rolled_back"
                        return {
                            "ok": False,
                            "status": prop.status,
                            "error": "原生组件重编失败，已自动回滚。",
                            "proposal": prop.as_dict(),
                        }

            prop.status = "applied"
            return {"ok": True, "status": prop.status, "proposal": prop.as_dict()}
        except Exception as exc:
            if (backup_dir / "manifest.json").is_file():
                self._restore_from_backup(backup_dir)
            prop.status = "failed_rolled_back"
            prop.test_output = str(exc)
            return {"ok": False, "status": prop.status, "error": str(exc), "proposal": prop.as_dict()}

    def reject(self, proposal_id: str) -> Dict[str, Any]:
        prop = self.proposals.get(proposal_id)
        if prop is None:
            return {"ok": False, "error": f"unknown proposal {proposal_id}"}
        prop.status = "rejected"
        return {"ok": True, "proposal": prop.as_dict()}

    def rollback(self, proposal_id: str) -> Dict[str, Any]:
        prop = self.proposals.get(proposal_id)
        if prop is None:
            return {"ok": False, "error": f"unknown proposal {proposal_id}"}
        if not prop.backup_dir or not Path(prop.backup_dir).is_dir():
            return {"ok": False, "error": "no backup snapshot available"}
        self._restore_from_backup(Path(prop.backup_dir))
        prop.status = "rolled_back"
        return {"ok": True, "proposal": prop.as_dict()}

    def list_proposals(self) -> List[Dict[str, Any]]:
        items = sorted(self.proposals.values(), key=lambda p: p.created_at, reverse=True)
        return [p.as_dict() for p in items]
