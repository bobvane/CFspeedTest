from __future__ import annotations

import copy
import json
import logging
import os
import re
import shlex
from pathlib import Path
from typing import Any

from .regions import GROUP_BY_ID

log = logging.getLogger(__name__)

TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

DEFAULTS: dict[str, Any] = {
    "version": 2,
    "schedule": {
        "enabled": True,
        "mode": "daily",
        "times": ["04:15"],
        "interval_hours": 6,
        "timezone": "Asia/Shanghai",
        "run_on_start": False,
    },
    "scan": {
        "ip_version": "ipv4",
        "region_mode": "all",
        "regions": [],
        "per_region_top_n": 10,
        "top_n": 10,
        "url": "https://cf.xiu2.xyz/url",
        "cfcolo": "",
        "candidate_file": "",
        "timeout_minutes": 90,
        "cfst_args": [
            "-n", "100",
            "-t", "4",
            "-dn", "10",
            "-dt", "8",
            "-tl", "300",
            "-tlr", "0.1",
            "-p", "10",
        ],
        "min_speed_mbs": 0,
        "max_latency_ms": None,
        "max_loss_rate": None,
    },
    "storage": {"retain_days": 30, "keep_runs": 0},
    "web": {"enabled": True, "host": "0.0.0.0", "port": 1515, "token": ""},
    "notify": {
        "enabled": False,
        "type": "telegram",
        "telegram": {"bot_token": "", "chat_id": ""},
        "webhook": {"url": ""},
        "pushplus": {"token": ""},
        "serverchan": {"sendkey": ""},
    },
    "dns": {
        "enabled": False,
        "provider": "cloudflare",
        "api_token": "",
        "api_token_env": "CF_API_TOKEN",
        "zone_id": "",
        "zone_name": "",
        "record_name": "",
        "record_type": "",
        "ttl": 60,
        "proxied": False,
        "count": 3,
        "dry_run": False,
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _as_int(value: Any, fallback: int, low: int, high: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, parsed))


def _normalize(cfg: dict[str, Any]) -> dict[str, Any]:
    schedule = cfg["schedule"]
    times = schedule.get("times")
    if isinstance(times, str):
        times = [times]
    if not isinstance(times, list):
        times = list(DEFAULTS["schedule"]["times"])
    cleaned: list[str] = []
    for item in times:
        text = str(item).strip()
        if TIME_RE.match(text):
            hour, minute = text.split(":")
            cleaned.append(f"{int(hour):02d}:{int(minute):02d}")
        elif text:
            log.warning("忽略无效的定时时间 %r（应为 HH:MM）", text)
    schedule["times"] = sorted(set(cleaned)) or list(DEFAULTS["schedule"]["times"])
    schedule["timezone"] = str(schedule.get("timezone") or "Asia/Shanghai")
    schedule["enabled"] = bool(schedule.get("enabled", True))
    schedule["run_on_start"] = bool(schedule.get("run_on_start", False))
    mode = str(schedule.get("mode") or "daily").lower()
    if mode not in ("daily", "interval"):
        log.warning("schedule.mode 只支持 daily / interval，已回退为 daily")
        mode = "daily"
    schedule["mode"] = mode
    schedule["interval_hours"] = _as_int(schedule.get("interval_hours"), 6, 1, 168)

    scan = cfg["scan"]
    version = str(scan.get("ip_version", "ipv4")).lower()
    if version not in ("ipv4", "ipv6", "both"):
        log.warning("ip_version 只支持 ipv4 / ipv6 / both，已回退为 ipv4")
        version = "ipv4"
    scan["ip_version"] = version
    region_mode = str(scan.get("region_mode") or "all").lower()
    if region_mode not in ("all", "selected"):
        log.warning("region_mode 只支持 all / selected，已回退为 all")
        region_mode = "all"
    raw_regions = scan.get("regions", [])
    if isinstance(raw_regions, str):
        raw_regions = [item.strip() for item in raw_regions.split(",") if item.strip()]
    if not isinstance(raw_regions, list):
        raw_regions = []
    valid_regions: list[str] = []
    for item in raw_regions:
        group_id = str(item).strip()
        if not group_id:
            continue
        if group_id in GROUP_BY_ID:
            if group_id not in valid_regions:
                valid_regions.append(group_id)
        else:
            log.warning("忽略未知地区组：%s", group_id)
    scan["regions"] = valid_regions
    scan["per_region_top_n"] = _as_int(scan.get("per_region_top_n"), 10, 1, 50)
    if region_mode == "selected" and not valid_regions:
        log.warning("region_mode=selected 但没有有效地区，已回退为 all")
        region_mode = "all"
    scan["region_mode"] = region_mode
    scan["top_n"] = _as_int(scan.get("top_n"), 10, 1, 50)
    scan["timeout_minutes"] = _as_int(scan.get("timeout_minutes"), 90, 5, 720)
    args = scan.get("cfst_args", [])
    if isinstance(args, str):
        args = shlex.split(args)
    if not isinstance(args, list):
        args = list(DEFAULTS["scan"]["cfst_args"])
    scan["cfst_args"] = [str(item) for item in args]
    scan["url"] = str(scan.get("url") or "")
    cfcolo = scan.get("cfcolo", "")
    if isinstance(cfcolo, list):
        cfcolo = ",".join(str(item) for item in cfcolo)
    codes = [
        part.strip().upper()
        for part in re.split(r"[,\s]+", str(cfcolo or ""))
        if part.strip()
    ]
    scan["cfcolo"] = ",".join(dict.fromkeys(codes))
    scan["candidate_file"] = str(scan.get("candidate_file") or "")
    for key in ("min_speed_mbs", "max_latency_ms", "max_loss_rate"):
        value = scan.get(key)
        if value is None or value == "":
            scan[key] = None
        else:
            try:
                scan[key] = float(value)
            except (TypeError, ValueError):
                scan[key] = None

    storage = cfg["storage"]
    storage["retain_days"] = _as_int(storage.get("retain_days"), 30, 0, 3650)
    storage["keep_runs"] = _as_int(storage.get("keep_runs"), 0, 0, 10000)

    web = cfg["web"]
    web["enabled"] = bool(web.get("enabled", True))
    web["port"] = _as_int(web.get("port"), 1515, 1, 65535)
    web["host"] = str(web.get("host") or "0.0.0.0")
    web["token"] = str(web.get("token") or "")

    dns = cfg["dns"]
    dns["count"] = _as_int(dns.get("count"), 3, 1, 10)
    dns["ttl"] = _as_int(dns.get("ttl"), 60, 1, 86400)
    dns["proxied"] = bool(dns.get("proxied", False))
    dns["dry_run"] = bool(dns.get("dry_run", False))
    record_type = str(dns.get("record_type") or "").upper()
    dns["record_type"] = record_type if record_type in ("A", "AAAA") else ""
    return cfg


def load_config(data_dir: Path, template_path: Path) -> dict[str, Any]:
    data_dir.mkdir(parents=True, exist_ok=True)
    config_path = Path(os.environ.get("CFIP_CONFIG") or (data_dir / "config.json"))
    if not config_path.exists():
        template = template_path.read_text(encoding="utf-8")
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(template, encoding="utf-8")
        log.info("未找到配置文件，已生成默认配置：%s（修改后重启容器生效）", config_path)

    user_cfg: dict[str, Any] = {}
    try:
        user_cfg = json.loads(config_path.read_text(encoding="utf-8-sig"))
        if not isinstance(user_cfg, dict):
            raise ValueError("配置文件顶层必须是 JSON 对象")
    except Exception as exc:  # noqa: BLE001 - 配置文件错误时仍要能启动
        log.error("读取配置文件失败，将使用默认配置：%s（%s）", config_path, exc)

    user_version = _as_int(user_cfg.get("version"), 1, 1, 999)
    cfg = _normalize(_deep_merge(DEFAULTS, user_cfg))
    if user_version < 2:
        # v2 起默认不在容器启动时自动测速，避免打开页面就开始跑。
        cfg["schedule"]["run_on_start"] = False
        log.info("配置版本 %s -> 2：已关闭启动自动测速（run_on_start=false）", user_version)
    cfg["version"] = 2

    # 常用环境变量覆盖，方便 docker compose 快速调整。
    if os.environ.get("CFIP_WEB_TOKEN"):
        cfg["web"]["token"] = os.environ["CFIP_WEB_TOKEN"]
    if os.environ.get("CFIP_PORT"):
        cfg["web"]["port"] = _as_int(os.environ["CFIP_PORT"], cfg["web"]["port"], 1, 65535)
    if os.environ.get("CFIP_SCAN_TIMES"):
        env_times = [x for x in os.environ["CFIP_SCAN_TIMES"].split(",") if x.strip()]
        if env_times:
            cfg["schedule"]["times"] = env_times
            cfg = _normalize(cfg)
    if os.environ.get("CFIP_RUN_ON_START") is not None:
        cfg["schedule"]["run_on_start"] = os.environ["CFIP_RUN_ON_START"].lower() in (
            "1", "true", "yes", "on",
        )
    if os.environ.get("TZ"):
        cfg["schedule"]["timezone"] = os.environ["TZ"]

    cfg["_config_path"] = str(config_path)
    return cfg
