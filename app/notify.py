from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

log = logging.getLogger(__name__)


def build_message(summary: dict[str, Any]) -> tuple[str, str]:
    started = str(summary.get("started_at") or "").replace("T", " ")
    title = f"Cloudflare 优选 · {started[5:16]}" if started else "Cloudflare 优选"
    lines: list[str] = []
    if summary.get("ok"):
        lines.append(f"测速完成，用时 {summary.get('duration_seconds', '?')} 秒")
    else:
        lines.append(f"测速完成但没有可用结果：{summary.get('error') or '未知原因'}")

    for version, label in (("ipv4", "IPv4"), ("ipv6", "IPv6")):
        info = (summary.get("versions") or {}).get(version) or {}
        best = info.get("best") if info.get("ok", True) else []
        if not best:
            continue
        lines.append("")
        lines.append(f"{label} Top{min(3, len(best))}（速度 / 延迟 / 地区）：")
        for index, row in enumerate(best[:3], start=1):
            lines.append(
                f"{index}. {row['ip']}  "
                f"{row['speed_mbs']:.2f} MB/s  "
                f"{row['latency_ms']:.0f} ms  "
                f"{row['colo']}"
            )
    dns = summary.get("dns") or {}
    if dns.get("message"):
        lines.append("")
        lines.append(f"DNS：{dns['message']}")
    elif dns.get("error"):
        lines.append("")
        lines.append(f"DNS 失败：{dns['error']}")
    warnings = [
        info.get("warning")
        for info in (summary.get("versions") or {}).values()
        if info.get("warning")
    ]
    if warnings:
        lines.append("")
        lines.append("提示：" + "；".join(dict.fromkeys(warnings)))
    return title, "\n".join(lines).strip()


def send(cfg: dict[str, Any], summary: dict[str, Any]) -> dict[str, Any]:
    notify_cfg = cfg["notify"]
    title, text = build_message(summary)
    kind = str(notify_cfg.get("type") or "telegram").lower()
    try:
        if kind == "telegram":
            _telegram(notify_cfg.get("telegram") or {}, title, text)
        elif kind == "webhook":
            _webhook(notify_cfg.get("webhook") or {}, title, text)
        elif kind == "pushplus":
            _pushplus(notify_cfg.get("pushplus") or {}, title, text)
        elif kind == "serverchan":
            _serverchan(notify_cfg.get("serverchan") or {}, title, text)
        else:
            raise ValueError(f"不支持的推送类型：{kind}")
    except Exception as exc:  # noqa: BLE001 - 推送失败不影响测速结果
        log.warning("推送失败：%s", exc)
        return {"ok": False, "type": kind, "error": str(exc)}
    log.info("推送成功：type=%s", kind)
    return {"ok": True, "type": kind}


def _post_json(
    url: str, body: dict[str, Any], timeout: int = 20, validate: bool = True
) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "cfip-nas/0.1"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"网络错误：{exc.reason}") from exc
    try:
        payload = json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        payload = {}
    if validate and isinstance(payload, dict):
        if payload.get("ok") is False or payload.get("code") not in (None, 0, 200):
            raise RuntimeError(f"接口返回失败：{str(payload)[:300]}")
    return payload if isinstance(payload, dict) else {}


def _telegram(conf: dict[str, Any], title: str, text: str) -> None:
    token = str(conf.get("bot_token") or "").strip()
    chat_id = str(conf.get("chat_id") or "").strip()
    if not token or not chat_id:
        raise ValueError("notify.telegram.bot_token / chat_id 未配置")
    message = f"{title}\n\n{text}"[:3900]
    _post_json(
        f"https://api.telegram.org/bot{token}/sendMessage",
        {"chat_id": chat_id, "text": message, "disable_web_page_preview": True},
    )


def _webhook(conf: dict[str, Any], title: str, text: str) -> None:
    url = str(conf.get("url") or "").strip()
    if not url:
        raise ValueError("notify.webhook.url 未配置")
    _post_json(url, {"title": title, "text": text}, validate=False)


def _pushplus(conf: dict[str, Any], title: str, text: str) -> None:
    token = str(conf.get("token") or "").strip()
    if not token:
        raise ValueError("notify.pushplus.token 未配置")
    _post_json(
        "https://www.pushplus.plus/send",
        {"token": token, "title": title, "content": text, "template": "txt"},
    )


def _serverchan(conf: dict[str, Any], title: str, text: str) -> None:
    sendkey = str(conf.get("sendkey") or "").strip()
    if not sendkey:
        raise ValueError("notify.serverchan.sendkey 未配置")
    data = urllib.parse.urlencode({"title": title, "desp": text}).encode("utf-8")
    request = urllib.request.Request(
        f"https://sctapi.ftqq.com/{sendkey}.send",
        data=data,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"网络错误：{exc.reason}") from exc
    if isinstance(payload, dict) and payload.get("code") not in (None, 0):
        raise RuntimeError(f"接口返回失败：{str(payload)[:300]}")
