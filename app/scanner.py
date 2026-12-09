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

from .regions import resolve_scan_groups
from .storage import parse_result_csv, select_best

log = logging.getLogger(__name__)

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
PROXY_ENV_KEYS = {"http_proxy", "https_proxy", "all_proxy", "socks_proxy"}

Listener = Callable[[dict[str, Any]], None]

CANDIDATE_FILES = {"ipv4": "candidates-ipv4.txt", "ipv6": "candidates-ipv6.txt"}


class Scanner:
    """封装 CFST 二进制的调用、日志采集和结果解析。

    本项目只做入口 IP 扫描：一次运行只跑一轮，按 top_n 保留结果。
    地区列仅作为结果信息展示，不再做地区过滤或每地区多轮扫描。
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
                "mode": scan_cfg.get("mode", "httping"),
                "port": scan_cfg.get("port", 443),
                "region_mode": scan_cfg.get("region_mode", "all"),
                "regions": list(scan_cfg.get("regions") or []),
                "per_region_top_n": scan_cfg.get("per_region_top_n", 10),
                "top_n": scan_cfg["top_n"],
                "groups": [
                    {
                        "id": g["id"],
                        "name": g["name"],
                        "short": g["short"],
                        "flag": g["flag"],
                        "airports": list(g["airports"]),
                        "per_region": g["per_region"],
                        "top_n": g["top_n"],
                    }
                    for g in groups
                ],
                "latency_url": scan_cfg["latency_url"],
                "download_url": scan_cfg["download_url"],
                "latency_threads": scan_cfg.get("latency_threads"),
                "latency_tests": scan_cfg.get("latency_tests"),
                "max_latency_ms": scan_cfg.get("max_latency_ms"),
                "max_loss_rate": scan_cfg.get("max_loss_rate"),
                "download_seconds": scan_cfg.get("download_seconds"),
                "min_speed_mbs": scan_cfg.get("min_speed_mbs"),
                "versions": versions,
            },
            "versions": {},
            "best": {"ipv4": [], "ipv6": []},
        }
        for version in versions:
            try:
                self._prepare_candidates(version, run_dir / CANDIDATE_FILES[version])
            except Exception as exc:  # noqa: BLE001
                log.error("准备候选文件失败 version=%s: %s", version, exc)

        self._emit(listener, {"event": "run_start", "run_id": run_id, "trigger": trigger})
        log.info(
            "开始测速 run=%s trigger=%s versions=%s top_n=%d",
            run_id,
            trigger,
            ",".join(versions),
            scan_cfg["top_n"],
        )

        for version in versions:
            if self._stop_event.is_set():
                break
            info = self._run_version(run_dir, version, groups, listener)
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
        listener: Listener | None,
    ) -> dict[str, Any]:
        scan_cfg = self.cfg["scan"]
        vdir = run_dir / version
        vdir.mkdir(parents=True, exist_ok=True)
        candidate_name = str(run_dir / CANDIDATE_FILES[version])

        info: dict[str, Any] = {
            "ok": False,
            "error": None,
            "warning": None,
            "total_rows": 0,
            "best": [],
            "groups": [],
            "csv": f"{version}/all/latency.csv",
            "log": f"{version}/all/cfst.log",
            "elapsed_seconds": 0,
            "candidates": 0,
        }
        started = time.monotonic()
        self._emit(listener, {"event": "version_start", "version": version})

        try:
            info["candidates"] = sum(
                1
                for line in Path(candidate_name).read_text(encoding="utf-8").splitlines()
                if line.strip()
            )
        except OSError:
            info["candidates"] = 0

        group_infos: list[dict[str, Any]] = []
        for group in groups:
            if self._stop_event.is_set():
                break
            group_info = self._run_group(
                vdir, version, group, candidate_name, listener
            )
            group_infos.append(group_info)

        combined: list[dict[str, Any]] = []
        seen: set[str] = set()
        for group_info in group_infos:
            for row in group_info.get("best") or []:
                if row["ip"] in seen:
                    continue
                seen.add(row["ip"])
                combined.append(row)
        combined.sort(
            key=lambda row: (-row["speed_mbs"], row["latency_ms"], row["loss"], row["ip"])
        )

        info["groups"] = group_infos
        info["best"] = combined
        info["total_rows"] = sum(int(g.get("total_rows") or 0) for g in group_infos)
        info["ok"] = any(g.get("ok") for g in group_infos)
        if self._stop_event.is_set():
            info["error"] = "用户已停止测速"
            info["ok"] = False
        else:
            errors = [g.get("error") for g in group_infos if g.get("error")]
            info["error"] = "; ".join(dict.fromkeys(errors)) if errors else None
            warnings = [g.get("warning") for g in group_infos if g.get("warning")]
            info["warning"] = "; ".join(dict.fromkeys(warnings)) if warnings else None
        info["elapsed_seconds"] = round(time.monotonic() - started, 1)

        self._emit(
            listener,
            {"event": "version_done", "version": version, "ok": info["ok"]},
        )
        return info

    def _run_group(
        self,
        vdir: Path,
        version: str,
        group: dict[str, Any],
        candidate_name: str,
        listener: Listener | None,
    ) -> dict[str, Any]:
        scan_cfg = self.cfg["scan"]
        gid = group["id"]
        gdir = vdir / gid
        gdir.mkdir(parents=True, exist_ok=True)
        top_n = int(group.get("top_n") or scan_cfg["top_n"])

        group_info: dict[str, Any] = {
            "id": gid,
            "name": group["name"],
            "short": group.get("short"),
            "flag": group.get("flag"),
            "airports": list(group.get("airports") or []),
            "per_region": bool(group.get("per_region")),
            "top_n": top_n,
            "ok": False,
            "error": None,
            "warning": None,
            "total_rows": 0,
            "latency_rows": 0,
            "candidates": 0,
            "best": [],
            "csv": f"{version}/{gid}/download.csv",
            "latency_csv": f"{version}/{gid}/latency.csv",
            "log": f"{version}/{gid}/cfst.log",
            "download_log": f"{version}/{gid}/download.log",
        }
        self._emit(
            listener,
            {
                "event": "group_start",
                "version": version,
                "group": gid,
                "name": group["name"],

            },
        )

        latency_csv = gdir / "latency.csv"
        try:
            latency_cmd = self._build_latency_command(
                scan_cfg,
                candidate_name,
                str(latency_csv),
                group.get("airports") or [],
            )
            group_info["command"] = latency_cmd
            log.info(
                "地区=%s 阶段1 延迟扫描 cmd=%s",
                gid,
                shlex_join(latency_cmd),
            )
            returncode, timed_out = self._exec(
                latency_cmd, gdir, gdir / "cfst.log", f"{version}-{gid}", listener
            )
            latency_rows = parse_result_csv(latency_csv)
            group_info["latency_rows"] = len(latency_rows)
            group_info["total_rows"] = len(latency_rows)

            if self._stop_event.is_set():
                group_info["error"] = "用户已停止测速"
            elif timed_out:
                group_info["error"] = f"延迟扫描超时（>{scan_cfg['timeout_minutes']} 分钟）"
            elif returncode != 0:
                group_info["error"] = f"延迟扫描退出码 {returncode}，详见 {version}/{gid}/cfst.log"
            elif not latency_rows:
                if group.get("airports"):
                    group_info["error"] = (
                        f"该地区在当前网络下没有匹配到边缘节点（请求未落到 "
                        f"{', '.join(group['airports'][:4])} 等边缘）"
                    )
                else:
                    group_info["error"] = "延迟扫描没有解析到任何结果（检查测速地址/网络/是否走了代理）"
            else:
                candidates = sorted(
                    latency_rows,
                    key=lambda row: (row["loss"], row["latency_ms"], row["ip"]),
                )[:top_n]
                group_info["candidates"] = len(candidates)
                ip_list = "\n".join(row["ip"] for row in candidates) + "\n"
                (gdir / "download-ip.txt").write_text(ip_list, encoding="utf-8")
                group_cfg = dict(scan_cfg)
                group_cfg["_batch_top_n"] = top_n
                download_cmd = self._build_download_command(group_cfg, gdir)
                group_info["download_command"] = download_cmd
                log.info(
                    "地区=%s 阶段2 下载测速 数量=%d cmd=%s",
                    gid,
                    len(candidates),
                    shlex_join(download_cmd),
                )
                download_code, download_timeout = self._exec(
                    download_cmd, gdir, gdir / "download.log", f"{version}-{gid}-download", listener
                )
                download_rows = parse_result_csv(gdir / "download.csv")
                if self._stop_event.is_set():
                    group_info["error"] = "用户已停止测速"
                elif download_timeout:
                    group_info["error"] = f"下载测速超时（>{scan_cfg['timeout_minutes']} 分钟）"
                elif download_code != 0:
                    group_info["error"] = (
                        f"下载测速退出码 {download_code}，详见 {version}/{gid}/download.log"
                    )
                elif download_rows and not any(r["speed_mbs"] > 0 for r in download_rows):
                    group_info["warning"] = (
                        "下载测速结果全部为 0.00 MB/s；请检查下载测速地址、"
                        "网络连通性或是否走了代理。"
                    )
                if download_rows:
                    sorted_rows = sorted(
                        download_rows,
                        key=lambda row: (
                            -row["speed_mbs"],
                            row["latency_ms"],
                            row["loss"],
                            row["ip"],
                        ),
                    )
                    min_speed = scan_cfg.get("min_speed_mbs")
                    if min_speed:
                        sorted_rows = [
                            row for row in sorted_rows if row["speed_mbs"] >= min_speed
                        ]
                    group_info["best"] = [
                        row for row in sorted_rows if row["speed_mbs"] > 0
                    ][:top_n]
                    if not group_info["best"] and not group_info["error"]:
                        group_info["error"] = "没有满足最低速度的 IP（可降低最低速度）"
                group_info["ok"] = bool(group_info["best"]) and not group_info["error"]
        except Exception as exc:  # noqa: BLE001 - 单个地区失败不影响其他地区
            group_info["error"] = str(exc)
            log.exception("version=%s group=%s 测速失败", version, gid)

        self._emit(
            listener,
            {
                "event": "group_done",
                "version": version,
                "group": gid,
                "name": group["name"],
                "ok": group_info["ok"],
                "count": len(group_info["best"]),
            },
        )
        return group_info

    def _build_latency_command(
        self,
        scan_cfg: dict[str, Any],
        candidate_name: str = "ip.txt",
        output_name: Path | str = "result.csv",
        airports: list[str] | None = None,
    ) -> list[str]:
        """阶段一：延迟扫描。指定地区时用 -cfcolo 限定边缘城市。"""
        cmd = list(self.cfst_cmd)
        if scan_cfg.get("mode") == "httping":
            cmd.append("-httping")
        cmd.extend(["-n", str(scan_cfg["latency_threads"])])
        cmd.extend(["-t", str(scan_cfg["latency_tests"])])
        cmd.extend(["-tp", str(scan_cfg["port"])])
        if scan_cfg.get("max_latency_ms") is not None:
            cmd.extend(["-tl", str(int(scan_cfg["max_latency_ms"]))])
        if scan_cfg.get("max_loss_rate") is not None:
            cmd.extend(["-tlr", f"{float(scan_cfg['max_loss_rate']):g}"])
        if airports:
            # -cfcolo 只在 HTTPing 模式下生效；用户切到 TCPing 时忽略地区限制。
            if scan_cfg.get("mode") == "httping":
                cmd.extend(["-cfcolo", ",".join(airports)])
        cmd.extend(["-dd", "-p", "0"])
        cmd.extend(["-f", candidate_name, "-o", str(output_name)])
        cmd.extend(["-url", scan_cfg["latency_url"]])
        return cmd

    def _build_download_command(self, scan_cfg: dict[str, Any], workdir: Path) -> list[str]:
        """阶段二：对已选 IP 做下载测速。"""
        cmd = list(self.cfst_cmd)
        batch = scan_cfg.get("_batch_top_n")
        if batch is None:
            batch = (
                scan_cfg["per_region_top_n"]
                if scan_cfg.get("region_mode") == "selected"
                else scan_cfg["top_n"]
            )
        cmd.extend(["-dn", str(batch)])
        cmd.extend(["-dt", str(scan_cfg["download_seconds"])])
        cmd.extend(["-tp", str(scan_cfg["port"])])
        if scan_cfg.get("min_speed_mbs"):
            cmd.extend(["-sl", f"{float(scan_cfg['min_speed_mbs']):g}"])
        cmd.extend(["-p", "0"])
        cmd.extend(["-f", str(workdir / "download-ip.txt"), "-o", str(workdir / "download.csv")])
        cmd.extend(["-url", scan_cfg["download_url"]])
        return cmd

    def _build_command(self, scan_cfg: dict[str, Any], candidate_name: str) -> list[str]:
        """兼容旧测试：返回延迟扫描命令。"""
        return self._build_latency_command(scan_cfg, candidate_name)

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
