from __future__ import annotations

import logging
import os
import re
import signal
import subprocess
import threading
import time
from collections import deque
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any, Callable

from .storage import parse_result_csv, select_best

log = logging.getLogger(__name__)

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
PROXY_ENV_KEYS = {"http_proxy", "https_proxy", "all_proxy", "socks_proxy"}

Listener = Callable[[dict[str, Any]], None]


class Scanner:
    """封装 CFST 二进制的调用、日志采集和结果解析。"""

    def __init__(
        self,
        cfg: dict[str, Any],
        data_dir: Path,
        cfst_cmd: list[str],
        candidates_dir: Path,
        tz: tzinfo,
    ) -> None:
        self.cfg = cfg
        self.data_dir = Path(data_dir)
        self.cfst_cmd = list(cfst_cmd)
        self.candidates_dir = Path(candidates_dir)
        self.tz = tz
        self.history_dir = self.data_dir / "history"
        self.history_dir.mkdir(parents=True, exist_ok=True)
        self._process_lock = threading.Lock()
        self._process: subprocess.Popen | None = None

    # ------------------------------------------------------------------ 运行

    def run(self, trigger: str = "manual", listener: Listener | None = None) -> dict[str, Any]:
        scan_cfg = self.cfg["scan"]
        versions = ["ipv4", "ipv6"] if scan_cfg["ip_version"] == "both" else [scan_cfg["ip_version"]]

        started = datetime.now(self.tz)
        run_id = self._make_run_id(started)
        run_dir = self.history_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=False)

        summary: dict[str, Any] = {
            "run_id": run_id,
            "trigger": trigger,
            "started_at": started.isoformat(timespec="seconds"),
            "finished_at": None,
            "duration_seconds": None,
            "ok": False,
            "error": None,
            "config": {
                "ip_version": scan_cfg["ip_version"],
                "top_n": scan_cfg["top_n"],
                "url": scan_cfg["url"],
                "cfst_args": scan_cfg["cfst_args"],
                "versions": versions,
            },
            "versions": {},
            "best": {"ipv4": [], "ipv6": []},
        }
        self._emit(listener, {"event": "run_start", "run_id": run_id, "trigger": trigger})
        log.info("开始测速 run=%s trigger=%s versions=%s", run_id, trigger, ",".join(versions))

        for version in versions:
            info = self._run_version(run_dir, version, listener)
            summary["versions"][version] = info
            summary["best"][version] = (
                [row["ip"] for row in info.get("best", [])] if info.get("ok") else []
            )

        finished = datetime.now(self.tz)
        summary["finished_at"] = finished.isoformat(timespec="seconds")
        summary["duration_seconds"] = round((finished - started).total_seconds(), 1)
        summary["ok"] = any(info.get("ok") for info in summary["versions"].values())
        errors = [info.get("error") for info in summary["versions"].values() if info.get("error")]
        summary["error"] = "; ".join(errors) if errors else None

        self._emit(
            listener,
            {
                "event": "run_done",
                "run_id": run_id,
                "ok": summary["ok"],
                "duration_seconds": summary["duration_seconds"],
            },
        )
        log.info(
            "测速结束 run=%s ok=%s 用时=%.1fs best=%s",
            run_id,
            summary["ok"],
            summary["duration_seconds"],
            {k: v for k, v in summary["best"].items() if v},
        )
        return summary

    def _run_version(
        self, run_dir: Path, version: str, listener: Listener | None
    ) -> dict[str, Any]:
        scan_cfg = self.cfg["scan"]
        vdir = run_dir / version
        vdir.mkdir(parents=True, exist_ok=True)
        candidate_name = "ipv6.txt" if version == "ipv6" else "ip.txt"
        log_path = vdir / "cfst.log"
        result_path = vdir / "result.csv"

        info: dict[str, Any] = {
            "ok": False,
            "error": None,
            "warning": None,
            "total_rows": 0,
            "best": [],
            "csv": f"{version}/result.csv",
            "log": f"{version}/cfst.log",
            "elapsed_seconds": 0,
            "command": [],
            "candidates": 0,
        }
        started = time.monotonic()
        self._emit(listener, {"event": "version_start", "version": version})

        try:
            info["candidates"] = self._prepare_candidates(version, vdir / candidate_name)
            cmd = self._build_command(scan_cfg, candidate_name)
            info["command"] = cmd
            log.info(
                "启动 CFST version=%s 候选段=%d cmd=%s",
                version,
                info["candidates"],
                shlex_join(cmd),
            )
            returncode, timed_out = self._exec(cmd, vdir, log_path, version, listener)
            rows = parse_result_csv(result_path)
            info["total_rows"] = len(rows)
            info["best"] = select_best(
                rows,
                scan_cfg["top_n"],
                min_speed_mbs=scan_cfg.get("min_speed_mbs"),
                max_latency_ms=scan_cfg.get("max_latency_ms"),
                max_loss_rate=scan_cfg.get("max_loss_rate"),
            )
            download_enabled = "-dd" not in scan_cfg["cfst_args"]
            if rows and download_enabled and not any(row["speed_mbs"] > 0 for row in rows):
                info["warning"] = (
                    "下载测速结果全部为 0.00 MB/s，当前列表仅按延迟排序；"
                    "请检查测速地址、网络连通性或是否走了代理。"
                )
            if timed_out:
                info["error"] = f"测速超时（>{scan_cfg['timeout_minutes']} 分钟）"
            elif returncode != 0:
                info["error"] = f"CFST 退出码 {returncode}，详见 {version}/cfst.log"
            elif not rows:
                info["error"] = "没有解析到任何测速结果（检查测速地址/网络/是否走了代理）"
            elif not info["best"]:
                info["error"] = "测速完成但没有满足过滤条件的 IP（可放宽 -tl/-tlr/-sl）"
            info["ok"] = bool(info["best"]) and not timed_out and returncode == 0
        except Exception as exc:  # noqa: BLE001 - 单一家族失败不影响另一家族
            info["error"] = str(exc)
            log.exception("version=%s 测速失败", version)
            self._write_text(log_path, f"[app] {exc}\n", append=True)

        info["elapsed_seconds"] = round(time.monotonic() - started, 1)
        self._emit(listener, {"event": "version_done", "version": version, "info": info})
        return info

    def _build_command(self, scan_cfg: dict[str, Any], candidate_name: str) -> list[str]:
        cmd = list(self.cfst_cmd)
        cmd.extend(scan_cfg["cfst_args"])
        cfcolo = str(scan_cfg.get("cfcolo") or "").strip()
        # -cfcolo 只在 HTTPing 模式下生效；用户配置了地区时自动切换。
        if "-httping" not in cmd and ("-cfcolo" in cmd or cfcolo):
            cmd.append("-httping")
        if cfcolo:
            cmd.extend(["-cfcolo", cfcolo])
        # 放在最后，确保容器自己控制输入输出文件，避免用户参数写错位置。
        cmd.extend(["-f", candidate_name, "-o", "result.csv"])
        if scan_cfg.get("url"):
            cmd.extend(["-url", scan_cfg["url"]])
        return cmd

    def _prepare_candidates(self, version: str, target: Path) -> int:
        custom = self.cfg["scan"].get("candidate_file") or ""
        if custom:
            source = Path(custom)
            if not source.is_absolute():
                source = self.data_dir / source
            if not source.exists():
                raise FileNotFoundError(f"候选文件不存在：{source}")
        else:
            name = "ipv6.txt" if version == "ipv6" else "ip.txt"
            source = self.candidates_dir / name
            if not source.exists():
                raise FileNotFoundError(
                    f"缺少内置候选段文件：{source}（Docker 镜像应包含 /app/cfst/{name}）"
                )

        wanted_v6 = version == "ipv6"
        lines: list[str] = []
        for raw in source.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or line.startswith("//"):
                continue
            is_v6 = ":" in line
            if is_v6 == wanted_v6:
                lines.append(line)
        if not lines:
            raise ValueError(f"候选文件中没有 {version} 网段：{source}")
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return len(lines)

    # -------------------------------------------------------------- 进程执行

    def _exec(
        self,
        cmd: list[str],
        cwd: Path,
        log_path: Path,
        version: str,
        listener: Listener | None,
    ) -> tuple[int, bool]:
        env = self._clean_env()
        timeout = self.cfg["scan"]["timeout_minutes"] * 60
        recent: deque[str] = deque(maxlen=200)

        with log_path.open("w", encoding="utf-8", errors="replace", newline="\n") as log_file:
            process = subprocess.Popen(
                cmd,
                cwd=str(cwd),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                env=env,
                start_new_session=(os.name == "posix"),
            )
            with self._process_lock:
                self._process = process
            try:
                reader = threading.Thread(
                    target=self._read_output,
                    args=(process, log_file, recent, listener, version),
                    name=f"cfst-reader-{version}",
                    daemon=True,
                )
                reader.start()
                timed_out = False
                try:
                    returncode = process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    log.warning("CFST 超时，正在终止 version=%s", version)
                    self._terminate(process)
                    returncode = process.poll()
                    if returncode is None:
                        returncode = -1
                reader.join(timeout=10)
                log_file.flush()
            finally:
                with self._process_lock:
                    if self._process is process:
                        self._process = None
                if process.stdout is not None:
                    process.stdout.close()

        return returncode, timed_out

    def terminate_current(self) -> None:
        """容器停止时尽快结束正在运行的 CFST。"""
        with self._process_lock:
            process = self._process
        if process is not None and process.poll() is None:
            log.warning("服务停止，正在终止当前 CFST 进程")
            self._terminate(process)

    def _read_output(
        self,
        process: subprocess.Popen,
        log_file: Any,
        recent: deque[str],
        listener: Listener | None,
        version: str,
    ) -> None:
        stream = process.stdout
        if stream is None:
            return
        buffer = b""
        try:
            while True:
                try:
                    chunk = os.read(stream.fileno(), 4096)
                except OSError:
                    break
                if not chunk:
                    break
                buffer += chunk
                while True:
                    positions = [
                        pos for pos in (buffer.find(b"\n"), buffer.find(b"\r")) if pos >= 0
                    ]
                    if not positions:
                        break
                    cut = min(positions)
                    raw_line, buffer = buffer[:cut], buffer[cut + 1 :]
                    self._handle_line(raw_line, log_file, recent, listener, version)
            if buffer:
                self._handle_line(buffer, log_file, recent, listener, version)
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def _handle_line(
        self,
        raw_line: bytes,
        log_file: Any,
        recent: deque[str],
        listener: Listener | None,
        version: str,
    ) -> None:
        text = ANSI_RE.sub("", raw_line.decode("utf-8", "replace")).strip()
        if not text:
            return
        log_file.write(text + "\n")
        log_file.flush()
        recent.append(text)
        self._emit(listener, {"event": "log", "version": version, "line": text})

    def _clean_env(self) -> dict[str, str]:
        env = dict(os.environ)
        removed = [key for key in env if key.lower() in PROXY_ENV_KEYS]
        for key in removed:
            env.pop(key, None)
        env.pop("NO_PROXY", None)
        env.pop("no_proxy", None)
        env["NO_PROXY"] = "*"
        env["PYTHONIOENCODING"] = "utf-8"
        if removed:
            log.warning("已为 CFST 移除代理环境变量，避免测速走代理：%s", ", ".join(removed))
        return env

    @staticmethod
    def _terminate(process: subprocess.Popen) -> None:
        if process.poll() is not None:
            return
        if os.name == "posix":
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                process.wait(timeout=5)
                return
            except subprocess.TimeoutExpired:
                pass
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        else:
            process.terminate()
            try:
                process.wait(timeout=5)
                return
            except subprocess.TimeoutExpired:
                process.kill()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    # ------------------------------------------------------------------ 工具

    def _make_run_id(self, started: datetime) -> str:
        base = started.strftime("%Y%m%d-%H%M%S")
        candidate = base
        counter = 1
        while (self.history_dir / candidate).exists():
            counter += 1
            candidate = f"{base}-{counter}"
        return candidate

    @staticmethod
    def _write_text(path: Path, text: str, append: bool = False) -> None:
        with path.open("a" if append else "w", encoding="utf-8") as handle:
            handle.write(text)

    @staticmethod
    def _emit(listener: Listener | None, event: dict[str, Any]) -> None:
        if listener is None:
            return
        try:
            listener(event)
        except Exception:  # noqa: BLE001 - 前端监听失败不能影响测速
            log.debug("listener 处理事件失败", exc_info=True)


def shlex_join(parts: list[str]) -> str:
    def quote(value: str) -> str:
        if not value:
            return '""'
        if re.search(r"[\s\"'\\$&|;<>()*?]", value):
            return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
        return value

    return " ".join(quote(part) for part in parts)
