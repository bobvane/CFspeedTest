from __future__ import annotations

import csv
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

from .regions import resolve_scan_groups
from .storage import parse_result_csv, select_best

log = logging.getLogger(__name__)

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
PROXY_ENV_KEYS = {"http_proxy", "https_proxy", "all_proxy", "socks_proxy"}

Listener = Callable[[dict[str, Any]], None]


class Scanner:
    """封装 CFST 二进制的调用、日志采集和结果解析。

    指定地区模式下，每个国家/地区会单独跑一轮 CFST，因此可以做到
    "每个地区各保留 N 个"；全部地区模式仍然只跑一轮。
    """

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
        self._stop_event = threading.Event()

    # ------------------------------------------------------------------ 运行

    def run(self, trigger: str = "manual", listener: Listener | None = None) -> dict[str, Any]:
        scan_cfg = self.cfg["scan"]
        versions = ["ipv4", "ipv6"] if scan_cfg["ip_version"] == "both" else [scan_cfg["ip_version"]]
        groups = resolve_scan_groups(scan_cfg)
        selected_mode = scan_cfg.get("region_mode") == "selected"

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
                "region_mode": scan_cfg.get("region_mode", "all"),
                "regions": list(scan_cfg.get("regions") or []),
                "per_region_top_n": scan_cfg.get("per_region_top_n", 10),
                "top_n": scan_cfg["top_n"],
                "url": scan_cfg["url"],
                "cfst_args": scan_cfg["cfst_args"],
                "versions": versions,
                "groups": [
                    {"id": group["id"], "name": group["name"], "colos": group["colos"]}
                    for group in groups
                ],
            },
            "versions": {},
            "best": {"ipv4": [], "ipv6": []},
        }
        self._emit(listener, {"event": "run_start", "run_id": run_id, "trigger": trigger})
        log.info(
            "开始测速 run=%s trigger=%s versions=%s groups=%s selected=%s",
            run_id,
            trigger,
            ",".join(versions),
            ",".join(group["id"] for group in groups),
            selected_mode,
        )

        for version in versions:
            if self._stop_event.is_set():
                break
            info = self._run_version(run_dir, version, groups, selected_mode, listener)
            summary["versions"][version] = info
            summary["best"][version] = (
                [row["ip"] for row in info.get("best", [])] if info.get("ok") else []
            )

        finished = datetime.now(self.tz)
        summary["finished_at"] = finished.isoformat(timespec="seconds")
        summary["duration_seconds"] = round((finished - started).total_seconds(), 1)
        summary["ok"] = any(info.get("ok") for info in summary["versions"].values())
        if self._stop_event.is_set():
            summary["cancelled"] = True
            summary["ok"] = False
            summary["error"] = "用户已停止测速"
        else:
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
        self,
        run_dir: Path,
        version: str,
        groups: list[dict[str, Any]],
        selected_mode: bool,
        listener: Listener | None,
    ) -> dict[str, Any]:
        vroot = run_dir / version
        vroot.mkdir(parents=True, exist_ok=True)
        self._emit(listener, {"event": "version_start", "version": version})

        group_infos = [
            self._run_group(vroot, version, group, selected_mode, listener)
            for group in groups
            if not self._stop_event.is_set()
        ]

        combined: list[dict[str, Any]] = []
        seen: set[str] = set()
        for info in group_infos:
            for row in info.get("best") or []:
                if row["ip"] in seen:
                    continue
                seen.add(row["ip"])
                combined.append(row)
        combined.sort(
            key=lambda row: (-row["speed_mbs"], row["latency_ms"], row["loss"], row["ip"])
        )

        csv_sources = [vroot / group["id"] / "result.csv" for group in groups]
        combined_csv = vroot / "result.csv"
        self._combine_csv(csv_sources, combined_csv)
        combined_log = vroot / "cfst.log"
        self._combine_logs(vroot, group_infos, combined_log)

        errors = [info.get("error") for info in group_infos if info.get("error")]
        result: dict[str, Any] = {
            "ok": any(info.get("ok") for info in group_infos),
            "error": "; ".join(errors) if errors else None,
            "total_rows": sum(int(info.get("total_rows") or 0) for info in group_infos),
            "best": combined,
            "groups": group_infos,
            "csv": f"{version}/result.csv",
            "log": f"{version}/cfst.log",
            "elapsed_seconds": round(
                sum(float(info.get("elapsed_seconds") or 0) for info in group_infos), 1
            ),
            "candidates": group_infos[0].get("candidates", 0) if group_infos else 0,
            "command": group_infos[0].get("command", []) if len(group_infos) == 1 else [],
        }
        self._emit(
            listener,
            {"event": "version_done", "version": version, "ok": result["ok"]},
        )
        return result

    def _run_group(
        self,
        vroot: Path,
        version: str,
        group: dict[str, Any],
        selected_mode: bool,
        listener: Listener | None,
    ) -> dict[str, Any]:
        scan_cfg = self.cfg["scan"]
        gdir = vroot / group["id"]
        gdir.mkdir(parents=True, exist_ok=True)
        candidate_name = "ipv6.txt" if version == "ipv6" else "ip.txt"
        log_path = gdir / "cfst.log"
        result_path = gdir / "result.csv"

        info: dict[str, Any] = {
            "id": group["id"],
            "name": group["name"],
            "colos": list(group.get("colos") or []),
            "ok": False,
            "error": None,
            "warning": None,
            "total_rows": 0,
            "best": [],
            "csv": f"{version}/{group['id']}/result.csv",
            "log": f"{version}/{group['id']}/cfst.log",
            "elapsed_seconds": 0,
            "command": [],
            "candidates": 0,
        }
        started = time.monotonic()
        self._emit(
            listener,
            {
                "event": "group_start",
                "version": version,
                "group": group["id"],
                "name": group["name"],
            },
        )

        try:
            info["candidates"] = self._prepare_candidates(version, gdir / candidate_name)
            cmd = self._build_command(scan_cfg, candidate_name, group, selected_mode)
            info["command"] = cmd
            log.info(
                "启动 CFST version=%s group=%s colos=%s 候选段=%d cmd=%s",
                version,
                group["id"],
                ",".join(group.get("colos") or []) or "all",
                info["candidates"],
                shlex_join(cmd),
            )
            returncode, timed_out = self._exec(cmd, gdir, log_path, f"{version}/{group['id']}", listener)
            if self._stop_event.is_set():
                info["error"] = "用户已停止测速"
                info["ok"] = False
            else:
                rows = parse_result_csv(result_path)
                info["total_rows"] = len(rows)
                top_n = scan_cfg["per_region_top_n"] if selected_mode else scan_cfg["top_n"]
                info["best"] = select_best(
                    rows,
                    top_n,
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
                    info["error"] = f"CFST 退出码 {returncode}，详见 {version}/{group['id']}/cfst.log"
                elif not rows:
                    info["error"] = "没有解析到任何测速结果（检查测速地址/网络/是否走了代理）"
                elif not info["best"]:
                    info["error"] = "测速完成但没有满足过滤条件的 IP（可放宽 -tl/-tlr/-sl）"
                info["ok"] = bool(info["best"]) and not timed_out and returncode == 0
        except Exception as exc:  # noqa: BLE001 - 单个地区失败不影响其他地区
            info["error"] = str(exc)
            log.exception("version=%s group=%s 测速失败", version, group["id"])
            self._write_text(log_path, f"[app] {exc}\n", append=True)

        info["elapsed_seconds"] = round(time.monotonic() - started, 1)
        self._emit(
            listener,
            {
                "event": "group_done",
                "version": version,
                "group": group["id"],
                "name": group["name"],
                "ok": info["ok"],
            },
        )
        return info

    def _build_command(
        self,
        scan_cfg: dict[str, Any],
        candidate_name: str,
        group: dict[str, Any],
        selected_mode: bool,
    ) -> list[str]:
        cmd = list(self.cfst_cmd)
        cmd.extend(scan_cfg["cfst_args"])
        colos = [code for code in (group.get("colos") or []) if code]
        if colos or "-cfcolo" in cmd:
            if "-httping" not in cmd:
                cmd.append("-httping")
        if colos:
            cmd.extend(["-cfcolo", ",".join(colos)])
        if selected_mode:
            # 每个地区都保证下载测速数量等于该地区目标保留数量。
            cmd = self._remove_flag(cmd, "-dn")
            cmd.extend(["-dn", str(scan_cfg["per_region_top_n"])])
        # 放在最后，确保容器自己控制输入输出文件，避免用户参数写错位置。
        cmd.extend(["-f", candidate_name, "-o", "result.csv"])
        if scan_cfg.get("url"):
            cmd.extend(["-url", scan_cfg["url"]])
        return cmd

    @staticmethod
    def _remove_flag(cmd: list[str], flag: str) -> list[str]:
        result: list[str] = []
        skip_next = False
        for item in cmd:
            if skip_next:
                skip_next = False
                continue
            if item == flag:
                skip_next = True
                continue
            result.append(item)
        return result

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
        label: str,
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
                    args=(process, log_file, recent, listener, label),
                    name=f"cfst-reader-{label}",
                    daemon=True,
                )
                reader.start()
                timed_out = False
                try:
                    returncode = process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    log.warning("CFST 超时，正在终止 %s", label)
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

    def request_stop(self) -> None:
        """用户点击停止：设置停止标记并终止当前 CFST。"""
        self._stop_event.set()
        with self._process_lock:
            process = self._process
        if process is not None and process.poll() is None:
            log.warning("用户停止测速，正在终止当前 CFST 进程")
            self._terminate(process)

    def reset_stop(self) -> None:
        self._stop_event.clear()

    def _read_output(
        self,
        process: subprocess.Popen,
        log_file: Any,
        recent: deque[str],
        listener: Listener | None,
        label: str,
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
                    self._handle_line(raw_line, log_file, recent, listener, label)
            if buffer:
                self._handle_line(buffer, log_file, recent, listener, label)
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
        label: str,
    ) -> None:
        text = ANSI_RE.sub("", raw_line.decode("utf-8", "replace")).strip()
        if not text:
            return
        log_file.write(text + "\n")
        log_file.flush()
        recent.append(text)
        self._emit(listener, {"event": "log", "version": label, "line": text})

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
    def _combine_csv(sources: list[Path], target: Path) -> None:
        with target.open("w", encoding="utf-8", newline="") as out:
            writer = csv.writer(out)
            wrote_header = False
            for source in sources:
                if not source.exists():
                    continue
                with source.open("r", encoding="utf-8-sig", newline="") as handle:
                    rows = list(csv.reader(handle))
                if not rows:
                    continue
                if not wrote_header:
                    writer.writerow(rows[0])
                    wrote_header = True
                writer.writerows(rows[1:])

    @staticmethod
    def _combine_logs(
        vroot: Path, group_infos: list[dict[str, Any]], target: Path
    ) -> None:
        with target.open("w", encoding="utf-8") as out:
            for info in group_infos:
                label = ",".join(info.get("colos") or []) or "all"
                out.write(f"===== {info.get('name')} ({label}) =====\n")
                source = vroot / info["id"] / "cfst.log"
                if source.exists():
                    out.write(source.read_text(encoding="utf-8", errors="replace"))
                out.write("\n")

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
