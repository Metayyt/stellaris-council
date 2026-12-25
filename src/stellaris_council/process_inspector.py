"""Read-only live Stellaris process & Paradox Launcher diagnostics."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .native_bridge import MacSocketClient

USER_DATA_DIR = Path.home() / "Documents" / "Paradox Interactive" / "Stellaris"
_PROC_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_PROC_CACHE_TTL = 2.5


def _run(cmd: List[str], timeout: float = 3.0) -> str:
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
        return res.stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _read_tail(path: Path, lines: int = 12) -> List[str]:
    if not path.is_file():
        return []
    try:
        data = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return data[-lines:]
    except OSError:
        return []


def inspect_live_processes(
    sock_path: Optional[Path] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """Inspect running Stellaris/Launcher processes, loaded dylibs, and IPC status."""
    cache_key = str(sock_path or "")
    now = time.monotonic()
    if not force and cache_key in _PROC_CACHE:
        ts, cached = _PROC_CACHE[cache_key]
        if (now - ts) < _PROC_CACHE_TTL:
            return dict(cached)

    ps_out = _run(["ps", "-axo", "pid,ppid,etime,rss,command"], timeout=4.0)
    stellaris_procs: List[Dict[str, Any]] = []
    launcher_procs: List[Dict[str, Any]] = []

    for line in ps_out.splitlines()[1:]:
        parts = line.strip().split(None, 4)
        if len(parts) < 5:
            continue
        pid_s, ppid_s, etime, rss_s, command = parts
        if not pid_s.isdigit():
            continue
        low = command.lower()
        if "stellaris_council" in low or "stellaris council" in low or "grep" in low:
            continue

        if "paradox launcher" in low or "/dowser" in low:
            launcher_procs.append(
                {
                    "pid": int(pid_s),
                    "ppid": int(ppid_s),
                    "elapsed": etime,
                    "rss_mb": round(int(rss_s) / 1024.0, 1) if rss_s.isdigit() else 0.0,
                    "command": command[:260],
                }
            )
            continue

        if "/stellaris" in low or command.startswith("./stellaris") or command.startswith("stellaris "):
            pid = int(pid_s)
            lsof_out = _run(["lsof", "-p", str(pid)], timeout=3.0)
            bridge_loaded = "libstellaris_bridge.dylib" in lsof_out
            mt_loaded = "libstellaris_mt.dylib" in lsof_out
            steam_overlay = "gameoverlayrenderer.dylib" in lsof_out
            steam_arg_bug = ("/bin/bash" in command and ".command" in command)
            stellaris_procs.append(
                {
                    "pid": pid,
                    "ppid": int(ppid_s),
                    "elapsed": etime,
                    "rss_mb": round(int(rss_s) / 1024.0, 1) if rss_s.isdigit() else 0.0,
                    "command": command[:300],
                    "bridge_dylib_loaded": bridge_loaded,
                    "mt_dylib_loaded": mt_loaded,
                    "steam_overlay_loaded": steam_overlay,
                    "steam_launch_arg_bug": steam_arg_bug,
                }
            )

    client = MacSocketClient(sock_path)
    ping = client.ping()

    continue_info: Dict[str, Any] = {}
    cg_path = USER_DATA_DIR / "continue_game.json"
    if cg_path.is_file():
        try:
            continue_info = json.loads(cg_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue_info = {}

    game_log_tail = _read_tail(USER_DATA_DIR / "logs" / "game.log", 12)
    time_log_tail = _read_tail(USER_DATA_DIR / "logs" / "time.log", 10)

    # Human-readable diagnosis & recommended next step
    if ping and ping.get("mode") == "active":
        state_code = "injected_active"
        diagnosis = (
            f"已成功连接原生注入桥（PID {ping.get('pid')}，mode=active，"
            f"支持 {ping.get('supported_commands')} 条原生命令）。"
        )
        recommended = "可以直接通过控制台或 MCP 工具进行暂停/调速、内政、法令与多帝国调控。"
    elif stellaris_procs:
        sp = stellaris_procs[0]
        if sp["steam_launch_arg_bug"]:
            state_code = "running_uninjected_steam_arg"
            diagnosis = (
                f"检测到群星进程 (PID {sp['pid']}) 正在运行，但未加载 libstellaris_bridge.dylib"
                f"{' 和 libstellaris_mt.dylib' if not sp['mt_dylib_loaded'] else ''}。"
                "原因：Steam 启动项里的 /bin/bash ... .command 被 Paradox 启动器当作普通参数直接传给了 ./stellaris，未实际执行注入脚本。"
            )
        else:
            state_code = "running_uninjected"
            diagnosis = (
                f"检测到群星进程 (PID {sp['pid']}) 正在运行，但未加载 libstellaris_bridge.dylib。"
                "因 macOS 开发者模式未开启且 SIP 保护，无法对已启动进程事后强行注入 dylib。"
            )
        recommended = (
            "请先退出当前未注入的群星进程，然后点击「打开 Paradox 启动器（挂载注入桥）」重新进入游戏，"
            "即可保留完整 Mod / 播放集 / DLC 并自动挂载注入桥。"
        )
    elif launcher_procs:
        state_code = "launcher_running"
        diagnosis = f"Paradox 启动器正在运行（PID {launcher_procs[0]['pid']}），等待启动游戏。"
        recommended = "请在启动器中选择播放集并点击「开始游戏 / 继续游戏」，游戏启动后会自动连接本控制台。"
    else:
        state_code = "not_running"
        diagnosis = "当前未检测到运行中的群星或 Paradox 启动器进程。"
        recommended = "点击「打开 Paradox 启动器（挂载注入桥）」即可通过官方启动器进入游戏并自动挂载注入桥。"

    result = {
        "state": state_code,
        "bridge_connected": bool(ping and ping.get("mode") == "active"),
        "bridge_ping": ping,
        "socket_path": str(client.sock_path),
        "stellaris_processes": stellaris_procs,
        "launcher_processes": launcher_procs,
        "continue_game": continue_info,
        "game_log_tail": game_log_tail,
        "time_log_tail": time_log_tail,
        "diagnosis": diagnosis,
        "recommended_action": recommended,
    }
    _PROC_CACHE[cache_key] = (now, result)
    return dict(result)


def export_console_commands(
    commands: List[str],
    user_data_dir: Optional[Path] = None,
) -> Path:
    """Write a semi-auto console command list to ``ai_commands.txt``."""
    target_dir = Path(user_data_dir) if user_data_dir else USER_DATA_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    out = target_dir / "ai_commands.txt"
    lines = [c.strip() for c in commands if c.strip()]
    out.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return out
