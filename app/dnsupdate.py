from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

log = logging.getLogger(__name__)

CF_API = "https://api.cloudflare.com/client/v4"


class DnsError(Exception):
    pass


def update_dns(cfg: dict[str, Any], summary: dict[str, Any]) -> dict[str, Any]:
    """把本轮优选 IP 同步到 Cloudflare DNS 记录（可选功能）。"""
    dns_cfg = cfg["dns"]
    provider = str(dns_cfg.get("provider") or "cloudflare").lower()
    if provider != "cloudflare":
        return {"ok": False, "error": f"不支持的 DNS 服务商：{provider}"}

    token = str(dns_cfg.get("api_token") or "").strip()
    if not token:
        env_name = str(dns_cfg.get("api_token_env") or "CF_API_TOKEN")
        token = os.environ.get(env_name, "").strip()
    if not token:
        return {"ok": False, "error": "未配置 Cloudflare API Token（dns.api_token 或 CF_API_TOKEN）"}

    record_name = str(dns_cfg.get("record_name") or "").strip()
    if not record_name or record_name == ".":
        return {"ok": False, "error": "dns.record_name 未配置"}

    best = summary.get("best") or {}
    record_type = str(dns_cfg.get("record_type") or "").upper()
    if record_type not in ("A", "AAAA"):
        record_type = "A" if best.get("ipv4") else ("AAAA" if best.get("ipv6") else "")
    family = "ipv4" if record_type == "A" else "ipv6"
    desired = list(best.get(family) or [])[: int(dns_cfg.get("count") or 3)]
    if not record_type or not desired:
        return {"ok": False, "error": f"没有可写入的 {record_type or 'A/AAAA'} 优选 IP，已跳过 DNS 更新"}

    try:
        zone_id = _resolve_zone(token, dns_cfg)
        records = _list_records(token, zone_id, record_name, record_type)
        plan = _build_plan(records, desired)
        if dns_cfg.get("dry_run"):
            message = (
                f"[dry-run] {record_name} {record_type} 计划更新 {len(plan['update'])}、"
                f"新建 {len(plan['create'])}、删除 {len(plan['delete'])} 条"
            )
            log.info(message)
            return {
                "ok": True,
                "dry_run": True,
                "record_name": record_name,
                "record_type": record_type,
                "desired": desired,
                "message": message,
            }
        _apply_plan(token, zone_id, dns_cfg, record_name, record_type, plan)
    except DnsError as exc:
        log.error("DNS 更新失败：%s", exc)
        return {"ok": False, "error": str(exc), "record_name": record_name, "record_type": record_type}

    message = (
        f"{record_name} {record_type}：更新 {len(plan['update'])}、"
        f"新建 {len(plan['create'])}、删除 {len(plan['delete'])} 条，当前 {len(desired)} 条"
    )
    log.info(message)
    return {
        "ok": True,
        "record_name": record_name,
        "record_type": record_type,
        "desired": desired,
        "message": message,
    }


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "User-Agent": "cfip-nas/0.1",
    }


def _request(method: str, url: str, token: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers=_headers(token))
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        raise DnsError(f"Cloudflare API HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise DnsError(f"无法连接 Cloudflare API: {exc.reason}") from exc
    try:
        payload = json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError as exc:
        raise DnsError(f"Cloudflare API 返回了无法解析的数据：{raw[:200]!r}") from exc
    if isinstance(payload, dict) and payload.get("success") is False:
        errors = payload.get("errors") or []
        text = "; ".join(str(item.get("message", item)) for item in errors) or "未知错误"
        raise DnsError(f"Cloudflare API 返回失败：{text}")
    return payload if isinstance(payload, dict) else {}


def _resolve_zone(token: str, dns_cfg: dict[str, Any]) -> str:
    zone_id = str(dns_cfg.get("zone_id") or "").strip()
    if zone_id:
        return zone_id
    zone_name = str(dns_cfg.get("zone_name") or "").strip()
    if not zone_name:
        raise DnsError("未配置 dns.zone_id 或 dns.zone_name，无法定位 Cloudflare Zone")
    query = urllib.parse.urlencode({"name": zone_name, "per_page": 50})
    payload = _request("GET", f"{CF_API}/zones?{query}", token)
    for zone in payload.get("result") or []:
        if zone.get("name") == zone_name:
            return str(zone["id"])
    raise DnsError(f"Cloudflare 账户中找不到 Zone：{zone_name}")


def _list_records(token: str, zone_id: str, name: str, record_type: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    page = 1
    while True:
        query = urllib.parse.urlencode(
            {"type": record_type, "name": name, "per_page": 100, "page": page}
        )
        payload = _request("GET", f"{CF_API}/zones/{zone_id}/dns_records?{query}", token)
        records.extend(payload.get("result") or [])
        total_pages = int((payload.get("result_info") or {}).get("total_pages") or 1)
        if page >= total_pages:
            break
        page += 1
    records.sort(key=lambda item: item.get("created_on") or "")
    return records


def _build_plan(
    records: list[dict[str, Any]], desired: list[str]
) -> dict[str, list[Any]]:
    update: list[tuple[dict[str, Any], str]] = []
    create: list[str] = []
    delete: list[dict[str, Any]] = []
    for index, ip in enumerate(desired):
        if index < len(records):
            record = records[index]
            if record.get("content") != ip:
                update.append((record, ip))
        else:
            create.append(ip)
    if len(records) > len(desired):
        delete = records[len(desired) :]
    return {"update": update, "create": create, "delete": delete}


def _apply_plan(
    token: str,
    zone_id: str,
    dns_cfg: dict[str, Any],
    name: str,
    record_type: str,
    plan: dict[str, list[Any]],
) -> None:
    proxied = bool(dns_cfg.get("proxied", False))
    ttl = 1 if proxied else max(60, int(dns_cfg.get("ttl") or 60))
    common = {"type": record_type, "name": name, "ttl": ttl, "proxied": proxied}

    for record, ip in plan["update"]:
        body = dict(common, content=ip)
        _request("PATCH", f"{CF_API}/zones/{zone_id}/dns_records/{record['id']}", token, body)
        log.info("DNS 更新：%s %s -> %s", name, record.get("content"), ip)

    for ip in plan["create"]:
        body = dict(common, content=ip)
        _request("POST", f"{CF_API}/zones/{zone_id}/dns_records", token, body)
        log.info("DNS 新建：%s -> %s", name, ip)

    for record in plan["delete"]:
        _request("DELETE", f"{CF_API}/zones/{zone_id}/dns_records/{record['id']}", token)
        log.info("DNS 删除：%s -> %s", name, record.get("content"))
