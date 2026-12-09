from __future__ import annotations

import copy
import logging
import logging.handlers
import os
import queue
import re
import shutil
import signal
import sys
import threading
from collections import deque
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import __version__
from .config import DEFAULTS, DOWNLOAD_URL, LATENCY_URL, PORT_OPTIONS, TIME_RE, load_config
from .regions import public_region_groups
from .dnsupdate import update_dns
from .notify import send as send_notify
from .scanner import Scanner
from .storage import (
    clear_history as clear_history_files,
    delete_history_run,
    list_history,
    load_latest,
    prune_history,
    publish_latest,
    publish_run_summary,
    write_json_atomic,
)
from .web import create_server

log = logging.getLogger(__name__)


class Service:
    def __init__(
        self,
        cfg: dict[str, Any],
        data_dir: Path,
        cfst_cmd: list[str],
        candidates_dir: Path,
    ) -> None:
        self.cfg = cfg
        self.data_dir = Path(data_dir)
        self.tz = _resolve_timezone(cfg["schedule"]["timezone"])
        self.scanner = Scanner(cfg, self.data_dir, cfst_cmd, candidates_dir, self.tz)

        self.queue: queue.Queue[str | None] = queue.Queue()
        self.stop_event = threading.Event()
        self._schedule_wakeup = threading.Event()
        self._interval_anchor: datetime | None = None
        self.state_lock = threading.Lock()
        self.log_lines: deque[str] = deque(maxlen=120)
        self.latest: dict[str, Any] | None = None
        self.history: list[dict[str, Any]] = []
        self._active = False
        self._cancel_queued = False
        self.state: dict[str, Any] = {
            "status": "starting",
            "run_id": None,
            "trigger": None,
            "started_at": None,
            "current_version": None,
            "next_run": None,
            "last_error": None,
            "last_duration": None,
        }

        self._runner_thread: threading.Thread | None = None
        self._scheduler_thread: threading.Thread | None = None
        self._httpd: Any = None
        self._http_thread: threading.Thread | None = None

    # ------------------------------------------------------------- 生命周期

    def start(self) -> None:
        self.latest = load_latest(self.data_dir)
        self.history = list_history(self.data_dir)
        self._set_state(status="idle")

        self._runner_thread = threading.Thread(
            target=self._runner_loop, name="scan-runner", daemon=True
        )
        self._runner_thread.start()

        self._start_web()
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop, name="scheduler", daemon=True
        )
        self._scheduler_thread.start()

        if self.cfg["schedule"]["run_on_start"]:
            if self.request_scan("startup"):
                log.info("run_on_start 已开启，启动后将立即执行一次测速")
            else:
                log.info("启动测速未入队（已有任务在运行）")

    def wait(self) -> None:
        self.stop_event.wait()

    def stop(self) -> None:
        self.stop_event.set()
        self.scanner.request_stop()
        self.queue.put(None)

        if self._httpd is not None:
            try:
                self._httpd.shutdown()
            except Exception:  # noqa: BLE001
                log.debug("关闭 Web 服务失败", exc_info=True)
            try:
                self._httpd.server_close()
            except Exception:  # noqa: BLE001
                log.debug("关闭 Web socket 失败", exc_info=True)

        for thread in (self._scheduler_thread, self._http_thread, self._runner_thread):
            if thread is not None and thread.is_alive():
                thread.join(timeout=8)
        log.info("服务已停止")

    # ----------------------------------------------------------------- 扫描

    def request_scan(self, trigger: str) -> bool:
        with self.state_lock:
            if self._active or not self.queue.empty():
                return False
            self._active = True
            self.queue.put(trigger)
        return True

    def stop_scan(self) -> tuple[bool, str | None]:
        with self.state_lock:
            active = self._active
            scanning = self.state.get("status") == "scanning"
            if not active and not scanning:
                return False, "当前没有运行中的测速任务"
            if not scanning:
                self._cancel_queued = True
        if scanning:
            self.scanner.request_stop()
        log.info("用户请求停止测速")
        return True, None

    def _runner_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                trigger = self.queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if trigger is None:
                self.queue.task_done()
                break
            if self.stop_event.is_set():
                self.queue.task_done()
                break
            try:
                self._execute_scan(trigger)
            except Exception as exc:  # noqa: BLE001 - runner 必须继续存活
                log.exception("测速任务异常")
                with self.state_lock:
                    self.state["status"] = "idle"
                    self.state["last_error"] = str(exc)
            finally:
                with self.state_lock:
                    self._active = False
                self.queue.task_done()

    def _execute_scan(self, trigger: str) -> None:
        started = datetime.now(self.tz)
        with self.state_lock:
            if self._cancel_queued:
                self._cancel_queued = False
                self.state.update(status="idle", current_version=None)
                log.info("排队中的测速任务已被用户取消")
                return
            self.state.update(
                status="scanning",
                run_id=None,
                trigger=trigger,
                started_at=started.isoformat(timespec="seconds"),
                current_version=None,
                last_error=None,
            )
            self.log_lines.clear()

        def listener(event: dict[str, Any]) -> None:
            kind = event.get("event")
            with self.state_lock:
                if kind == "run_start":
                    self.state["run_id"] = event.get("run_id")
                elif kind == "version_start":
                    self.state["current_version"] = event.get("version")
                elif kind == "log":
                    line = (event.get("line") or "").strip()
                    if line:
                        self.log_lines.append(line)

        log.info("开始执行测速任务 trigger=%s", trigger)
        self.scanner.reset_stop()
        summary = self.scanner.run(trigger, listener)

        if summary.get("cancelled"):
            run_dir = self.data_dir / "history" / summary["run_id"]
            shutil.rmtree(run_dir, ignore_errors=True)
            with self.state_lock:
                self._cancel_queued = False
                self.state.update(
                    status="idle",
                    current_version=None,
                    last_error=None,
                )
            log.info("测速已被用户停止，已清理本轮临时目录：%s", summary["run_id"])
            return

        if self.cfg["dns"]["enabled"] and summary.get("ok"):
            summary["dns"] = update_dns(self.cfg, summary)
        elif self.cfg["dns"]["enabled"]:
            summary["dns"] = {"ok": False, "error": "本轮无可用结果，跳过 DNS 更新"}

        if self.cfg["notify"]["enabled"]:
            summary["notify"] = send_notify(self.cfg, summary)

        run_dir = self.data_dir / "history" / summary["run_id"]
        publish_run_summary(run_dir, summary)
        publish_latest(self.data_dir, run_dir, summary)
        prune_history(
            self.data_dir,
            int(self.cfg["storage"]["retain_days"]),
            int(self.cfg["storage"]["keep_runs"]),
        )

        with self.state_lock:
            self.latest = summary
            self.history = list_history(self.data_dir)
            self.state.update(
                status="idle",
                run_id=summary["run_id"],
                started_at=summary["started_at"],
                last_duration=summary.get("duration_seconds"),
                last_error=summary.get("error") if not summary["ok"] else None,
            )

    # ----------------------------------------------------------------- 定时

    def _scheduler_loop(self) -> None:
        while not self.stop_event.is_set():
            schedule = self.cfg["schedule"]
            if not schedule["enabled"]:
                self._set_next_run(None)
                if self._schedule_wakeup.wait(60):
                    self._schedule_wakeup.clear()
                continue

            now = datetime.now(self.tz)
            next_run = self._compute_next_run(schedule, now)
            if next_run is None:
                self._set_next_run(None)
                if self._schedule_wakeup.wait(60):
                    self._schedule_wakeup.clear()
                continue
            self._set_next_run(next_run.isoformat(timespec="seconds"))
            log.info(
                "下次定时测速：%s（%s）",
                next_run.strftime("%Y-%m-%d %H:%M:%S %Z"),
                schedule.get("mode", "daily"),
            )

            woken = False
            while not self.stop_event.is_set():
                remaining = (next_run - datetime.now(self.tz)).total_seconds()
                if remaining <= 0:
                    break
                if self._schedule_wakeup.wait(min(remaining, 30)):
                    self._schedule_wakeup.clear()
                    woken = True
                    break

            if self.stop_event.is_set():
                break
            if woken:
                # 设置变更，重新计算下一次时间，不触发扫描。
                continue
            if schedule.get("mode") == "interval":
                self._interval_anchor = datetime.now(self.tz)
            if self.request_scan("schedule"):
                log.info("定时任务已入队")
            else:
                log.warning("定时任务触发时已有测速在运行或排队，已跳过本轮")
            self.stop_event.wait(2)

    def _compute_next_run(
        self, schedule: dict[str, Any], now: datetime
    ) -> datetime | None:
        if schedule.get("mode") == "interval":
            if self._interval_anchor is None:
                self._interval_anchor = self._latest_finished_at() or now
            interval = int(schedule.get("interval_hours") or 6)
            candidate = self._interval_anchor + timedelta(hours=interval)
            if candidate <= now:
                candidate = now + timedelta(seconds=5)
            return candidate
        return next_run_after(now, schedule["times"], self.tz)

    def _latest_finished_at(self) -> datetime | None:
        if not self.latest:
            return None
        value = self.latest.get("finished_at")
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=self.tz)
        return parsed.astimezone(self.tz)

    def _set_next_run(self, value: str | None) -> None:
        with self.state_lock:
            if self.state.get("next_run") != value:
                self.state["next_run"] = value

    # ----------------------------------------------------------------- Web

    def _start_web(self) -> None:
        if not self.cfg["web"]["enabled"]:
            log.info("Web 控制台已禁用")
            return
        try:
            self._httpd = create_server(self)
        except OSError as exc:
            log.error("Web 控制台启动失败：%s", exc)
            self._httpd = None
            return
        self._http_thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.5},
            name="web-server",
            daemon=True,
        )
        self._http_thread.start()

    # ------------------------------------------------------------- 状态查询

    def get_status(self) -> dict[str, Any]:
        with self.state_lock:
            status = dict(self.state)
            status["queue_size"] = self.queue.qsize()
            status["version"] = __version__
            status["config_path"] = self.cfg.get("_config_path")
            status["timezone"] = str(self.tz)
            status["schedule_enabled"] = self.cfg["schedule"]["enabled"]
            status["schedule_mode"] = self.cfg["schedule"].get("mode", "daily")
            status["schedule_times"] = list(self.cfg["schedule"]["times"])
            status["interval_hours"] = self.cfg["schedule"].get("interval_hours", 6)
            status["ip_version"] = self.cfg["scan"]["ip_version"]
            status["top_n"] = self.cfg["scan"].get("top_n", 10)
            status["region_mode"] = self.cfg["scan"].get("region_mode", "all")
            status["regions"] = list(self.cfg["scan"].get("regions") or [])
            status["per_region_top_n"] = self.cfg["scan"].get("per_region_top_n", 10)
            status["web_token_required"] = bool(self.cfg["web"]["token"])
        return status

    def get_settings(self) -> dict[str, Any]:
        with self.state_lock:
            scan = self.cfg["scan"]
            schedule = self.cfg["schedule"]
            return {
                "top_n": scan.get("top_n", 10),
                "ip_version": scan.get("ip_version", "ipv4"),
                "mode": scan.get("mode", "httping"),
                "port": scan.get("port", 443),
                "port_options": list(PORT_OPTIONS),
                "region_mode": scan.get("region_mode", "all"),
                "regions": list(scan.get("regions") or []),
                "per_region_top_n": scan.get("per_region_top_n", 10),
                "region_groups": public_region_groups(),
                "latency_url": scan.get("latency_url", LATENCY_URL),
                "download_url": scan.get("download_url", DOWNLOAD_URL),
                "default_urls": {"latency_url": LATENCY_URL, "download_url": DOWNLOAD_URL},
                "latency_threads": scan.get("latency_threads", 50),
                "latency_tests": scan.get("latency_tests", 3),
                "max_latency_ms": scan.get("max_latency_ms"),
                "max_loss_rate": scan.get("max_loss_rate"),
                "download_seconds": scan.get("download_seconds", 8),
                "min_speed_mbs": scan.get("min_speed_mbs"),
                "schedule_enabled": bool(schedule.get("enabled", True)),
                "schedule_mode": schedule.get("mode", "daily"),
                "schedule_times": list(schedule.get("times") or []),
                "interval_hours": schedule.get("interval_hours", 6),
            }

    def update_settings(self, payload: dict[str, Any]) -> tuple[bool, str | None]:
        if not isinstance(payload, dict):
            return False, "请求体必须是 JSON 对象"
        with self.state_lock:
            if self._active or self.state.get("status") == "scanning":
                return False, "测速任务运行中，请等待完成后再保存设置"

        ip_version = str(payload.get("ip_version", self.cfg["scan"].get("ip_version", "ipv4"))).lower()
        if ip_version not in ("ipv4", "ipv6", "both"):
            return False, "ip_version 只支持 ipv4 / ipv6 / both"

        try:
            count = int(payload.get("top_n", 10))
        except (TypeError, ValueError):
            return False, "保留数量必须是整数"
        if not 1 <= count <= 50:
            return False, "保留数量必须在 1~50 之间"

        def number(name: str, value: float | None, low: float, high: float) -> float:
            if value is None or value == "" or value == "null":
                value = DEFAULTS["scan"][name]
            try:
                parsed = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"{name} 必须是数字") from None
            if not low <= parsed <= high:
                raise ValueError(f"{name} 必须在 {low:g}~{high:g} 之间")
            return parsed

        try:
            scan_mode = str(payload.get("mode", "httping")).lower()
            if scan_mode not in ("httping", "tcping"):
                return False, "模式只支持 httping / tcping"
            port = int(payload.get("port", 443))
            if port not in PORT_OPTIONS:
                return False, "端口只能从常用 HTTPS 端口中选择"

            def url_value(name: str, default: str) -> str:
                value = str(payload.get(name) or "").strip()
                if not value:
                    return default
                if not re.match(r"^https?://", value):
                    raise ValueError(f"{name} 必须以 http:// 或 https:// 开头")
                return value

            latency_url = url_value("latency_url", LATENCY_URL)
            download_url = url_value("download_url", DOWNLOAD_URL)

            region_mode = str(payload.get("region_mode") or "all")
            if region_mode not in ("all", "selected"):
                return False, "region_mode 只支持 all / selected"
            raw_regions = payload.get("regions", self.cfg["scan"].get("regions") or [])
            if not isinstance(raw_regions, list):
                return False, "regions 必须是数组"
            valid_ids = {g["id"] for g in public_region_groups()}
            selected_regions = []
            for item in raw_regions:
                rid = str(item).strip()
                if rid in valid_ids and rid not in selected_regions:
                    selected_regions.append(rid)
            if region_mode == "selected" and not selected_regions:
                return False, "指定地区模式至少选择一个地区"
            per_region_top_n = int(
                payload.get("per_region_top_n", self.cfg["scan"].get("per_region_top_n", 10))
            )
            if not 1 <= per_region_top_n <= 50:
                return False, "每个地区保留数量必须在 1~50 之间"
            latency_threads = int(payload.get("latency_threads", 50))
            if not 1 <= latency_threads <= 1000:
                return False, "延迟线程必须在 1~1000 之间"
            latency_tests = int(payload.get("latency_tests", 3))
            if not 1 <= latency_tests <= 20:
                return False, "延迟测速次数必须在 1~20 之间"
            raw_max_latency = payload.get("max_latency_ms")
            max_latency_ms = number("max_latency_ms", raw_max_latency, 1, 9999)
            raw_loss = payload.get("max_loss_rate")
            max_loss_rate = number("max_loss_rate", raw_loss, 0, 1)
            download_seconds = int(payload.get("download_seconds", 8))
            if not 1 <= download_seconds <= 120:
                return False, "下载测速时长必须在 1~120 秒之间"
            raw_speed = payload.get("min_speed_mbs")
            min_speed_mbs = number("min_speed_mbs", raw_speed, 0, 10000)
        except ValueError as exc:
            return False, str(exc)

        schedule = self.cfg["schedule"]
        raw_enabled = payload.get("schedule_enabled", schedule.get("enabled", True))
        if isinstance(raw_enabled, str):
            schedule_enabled = raw_enabled.lower() in ("1", "true", "yes", "on")
        else:
            schedule_enabled = bool(raw_enabled)
        schedule_mode = str(payload.get("schedule_mode", schedule.get("mode", "daily"))).lower()
        if schedule_mode not in ("daily", "interval"):
            return False, "schedule_mode 只支持 daily / interval"
        raw_times = payload.get("schedule_times", schedule.get("times") or [])
        if isinstance(raw_times, str):
            raw_times = [item for item in re.split(r"[,\s]+", raw_times) if item]
        if not isinstance(raw_times, list):
            return False, "schedule_times 必须是数组"
        times: list[str] = []
        for item in raw_times:
            text = str(item).strip()
            match = TIME_RE.fullmatch(text)
            if not match:
                return False, f"时间格式错误：{text}，应为 HH:MM"
            times.append(f"{int(match.group(1)):02d}:{int(match.group(2)):02d}")
        times = sorted(set(times))
        if schedule_mode == "daily" and not times:
            return False, "每天固定时间模式至少需要一个扫描时间"
        try:
            interval_hours = int(payload.get("interval_hours", schedule.get("interval_hours", 6)))
        except (TypeError, ValueError):
            return False, "间隔小时数必须是整数"
        if not 1 <= interval_hours <= 168:
            return False, "间隔小时数必须在 1~168 之间"
        schedule_changed = (
            bool(schedule.get("enabled", True)) != schedule_enabled
            or str(schedule.get("mode", "daily")) != schedule_mode
            or list(schedule.get("times") or []) != times
            or int(schedule.get("interval_hours") or 6) != interval_hours
        )

        new_cfg = copy.deepcopy(self.cfg)
        new_cfg["scan"].pop("cfcolo", None)
        new_cfg["scan"]["ip_version"] = ip_version
        new_cfg["scan"]["top_n"] = count
        new_cfg["scan"]["mode"] = scan_mode
        new_cfg["scan"]["port"] = port
        new_cfg["scan"]["latency_url"] = latency_url
        new_cfg["scan"]["download_url"] = download_url
        new_cfg["scan"]["region_mode"] = region_mode
        new_cfg["scan"]["regions"] = selected_regions
        new_cfg["scan"]["per_region_top_n"] = per_region_top_n
        new_cfg["scan"].pop("url", None)
        new_cfg["scan"]["latency_threads"] = latency_threads
        new_cfg["scan"]["latency_tests"] = latency_tests
        new_cfg["scan"]["max_latency_ms"] = max_latency_ms
        new_cfg["scan"]["max_loss_rate"] = max_loss_rate
        new_cfg["scan"]["download_seconds"] = download_seconds
        new_cfg["scan"]["min_speed_mbs"] = min_speed_mbs
        new_cfg["schedule"]["enabled"] = schedule_enabled
        new_cfg["schedule"]["mode"] = schedule_mode
        new_cfg["schedule"]["times"] = times
        new_cfg["schedule"]["interval_hours"] = interval_hours

        config_path = Path(new_cfg.get("_config_path") or (self.data_dir / "config.json"))
        serializable = {key: value for key, value in new_cfg.items() if not key.startswith("_")}
        try:
            write_json_atomic(config_path, serializable)
        except OSError as exc:
            return False, f"写入配置文件失败：{exc}"

        with self.state_lock:
            self.cfg = new_cfg
            self.scanner.cfg = new_cfg
        if schedule_changed:
            if schedule_mode == "interval":
                self._interval_anchor = datetime.now(self.tz)
            self._schedule_wakeup.set()
        log.info(
            "测速设置已更新：ip_version=%s mode=%s top_n=%d port=%d schedule=%s/%s",
            ip_version,
            scan_mode,
            count,
            port,
            "enabled" if schedule_enabled else "disabled",
            schedule_mode,
        )
        return True, None

    def get_latest(self) -> dict[str, Any] | None:
        with self.state_lock:
            return self.latest

    def get_history(self) -> list[dict[str, Any]]:
        with self.state_lock:
            return list(self.history)

    def delete_history(self, run_id: str) -> tuple[bool, str | None]:
        with self.state_lock:
            if self._active or self.state.get("status") == "scanning":
                return False, "测速任务运行中，请等待完成后再删除历史"
        try:
            removed = delete_history_run(self.data_dir, run_id)
        except OSError as exc:
            return False, f"删除历史目录失败：{exc}"
        if not removed:
            return False, "历史记录不存在或已被删除"
        with self.state_lock:
            self.history = list_history(self.data_dir)
        log.info("已删除历史记录：%s", run_id)
        return True, None

    def clear_history(self) -> tuple[bool, int | str]:
        with self.state_lock:
            if self._active or self.state.get("status") == "scanning":
                return False, "测速任务运行中，请等待完成后再清空历史"
        try:
            removed = clear_history_files(self.data_dir)
        except OSError as exc:
            return False, f"清空历史目录失败：{exc}"
        with self.state_lock:
            self.history = []
        log.info("已清空历史记录：%s 个目录/文件", removed)
        return True, removed

    def get_log_lines(self) -> list[str]:
        with self.state_lock:
            return list(self.log_lines)

    def _set_state(self, **values: Any) -> None:
        with self.state_lock:
            self.state.update(values)


def next_run_after(now: datetime, times: list[str], tz: tzinfo) -> datetime | None:
    best: datetime | None = None
    for value in times:
        try:
            hour, minute = (int(part) for part in value.split(":", 1))
        except (TypeError, ValueError):
            continue
        for offset in (0, 1):
            day = (now + timedelta(days=offset)).date()
            candidate = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)
            if candidate > now + timedelta(seconds=1) and (best is None or candidate < best):
                best = candidate
    return best


def _resolve_timezone(name: str) -> tzinfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        fallback = datetime.now().astimezone().tzinfo
        log.warning("时区 %r 不可用，回退为系统时区 %s", name, fallback)
        if fallback is None:
            from datetime import timezone

            return timezone.utc
        return fallback


def setup_logging(data_dir: Path) -> None:
    Path(data_dir, "logs").mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if root.handlers:
        return
    formatter = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(formatter)
    file_handler = logging.handlers.RotatingFileHandler(
        Path(data_dir, "logs", "app.log"),
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    root.addHandler(stream)
    root.addHandler(file_handler)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def main() -> None:
    app_dir = Path(__file__).resolve().parent
    project_dir = app_dir.parent
    data_dir = Path(os.environ.get("CFIP_DATA_DIR") or (project_dir / "data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    setup_logging(data_dir)

    template = Path(os.environ.get("CFIP_DEFAULT_CONFIG") or (project_dir / "config.default.json"))
    cfg = load_config(data_dir, template)
    cfst_cmd = [os.environ.get("CFST_BIN") or "/app/bin/cfst"]
    candidates_dir = Path(os.environ.get("CFIP_CFST_DIR") or (project_dir / "cfst"))

    service = Service(cfg, data_dir, cfst_cmd, candidates_dir)

    def handle_signal(signum: int, _frame: Any) -> None:
        log.info("收到信号 %s，准备退出", signum)
        service.stop_event.set()

    signal.signal(signal.SIGTERM, handle_signal)
    if hasattr(signal, "SIGINT"):
        signal.signal(signal.SIGINT, handle_signal)

    log.info("cfip-nas v%s 启动", __version__)
    log.info("配置文件：%s", cfg.get("_config_path"))
    log.info(
        "定时：%s，时区：%s，IP 类型：%s",
        ", ".join(cfg["schedule"]["times"]) if cfg["schedule"]["enabled"] else "已禁用",
        cfg["schedule"]["timezone"],
        cfg["scan"]["ip_version"],
    )
    log.info("数据目录：%s", data_dir)

    service.start()
    try:
        service.wait()
    finally:
        service.stop()


if __name__ == "__main__":
    main()
