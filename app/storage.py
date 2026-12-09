from __future__ import annotations

import csv
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

LATEST_FILE_PREFIXES = ("result-", "cfst-", "best-")


def parse_result_csv(path: Path) -> list[dict[str, Any]]:
    """解析 CFST 的 result.csv（列顺序固定，表头可能带 BOM）。"""
    rows: list[dict[str, Any]] = []
    try:
        handle = path.open("r", encoding="utf-8-sig", newline="")
    except FileNotFoundError:
        return rows
    with handle:
        reader = csv.reader(handle)
        try:
            next(reader)  # 表头：IP 地址,已发送,已接收,丢包率,平均延迟,下载速度(MB/s),地区码
        except StopIteration:
            return rows
        for raw in reader:
            if len(raw) < 5 or not raw[0].strip():
                continue
            try:
                ip = raw[0].strip()
                sent = int(float(raw[1]))
                received = int(float(raw[2]))
                loss = float(raw[3])
                latency = float(raw[4])
                speed = float(raw[5]) if len(raw) > 5 and raw[5].strip() else 0.0
            except (TypeError, ValueError):
                continue
            colo = raw[6].strip() if len(raw) > 6 else "N/A"
            rows.append(
                {
                    "ip": ip,
                    "sent": sent,
                    "received": received,
                    "loss": loss,
                    "latency_ms": latency,
                    "speed_mbs": speed,
                    "colo": colo or "N/A",
                }
            )
    return rows


def select_best(
    rows: list[dict[str, Any]],
    top_n: int,
    *,
    min_speed_mbs: float | None = 0,
    max_latency_ms: float | None = None,
    max_loss_rate: float | None = None,
) -> list[dict[str, Any]]:
    """按「有下载速度优先、速度降序、延迟升序、丢包升序」挑选可用 IP。"""
    filtered: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        ip = row.get("ip", "")
        if not ip or ip in seen:
            continue
        if max_latency_ms is not None and row["latency_ms"] > max_latency_ms:
            continue
        if max_loss_rate is not None and row["loss"] > max_loss_rate:
            continue
        if min_speed_mbs and row["speed_mbs"] < min_speed_mbs:
            continue
        seen.add(ip)
        filtered.append(row)

    with_speed = [row for row in filtered if row["speed_mbs"] > 0]
    if with_speed:
        with_speed.sort(
            key=lambda row: (-row["speed_mbs"], row["latency_ms"], row["loss"], row["ip"])
        )
        return with_speed[:top_n]

    # 没有下载测速结果（例如 -dd 或全部 0.00）时，退回按延迟排序。
    filtered.sort(key=lambda row: (row["latency_ms"], row["loss"], row["ip"]))
    return filtered[:top_n]


def write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_json_atomic(path: Path, value: Any) -> None:
    write_text_atomic(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def _copy_atomic(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    shutil.copyfile(source, tmp)
    os.replace(tmp, target)


def publish_latest(data_dir: Path, run_dir: Path, summary: dict[str, Any]) -> None:
    """把本轮结果发布到 /data/latest，供 Web 和宿主机直接读取。"""
    latest = data_dir / "latest"
    latest.mkdir(parents=True, exist_ok=True)
    published: set[str] = set()
    combined_ips: list[str] = []
    seen_ips: set[str] = set()

    def add_ips(rows: list[dict[str, Any]]) -> None:
        for row in rows:
            ip = row.get("ip")
            if ip and ip not in seen_ips:
                seen_ips.add(ip)
                combined_ips.append(ip)

    for version in ("ipv4", "ipv6"):
        info = summary.get("versions", {}).get(version)
        if not info:
            continue

        # 兼容旧版单组结构；新版 groups 里包含了每个地区的明细。
        groups = info.get("groups") or [
            {
                "id": "all",
                "name": "全部地区",
                "best": info.get("best") or [],
                "csv": info.get("csv"),
                "log": info.get("log"),
            }
        ]
        for group in groups:
            group_id = group.get("id") or "all"
            csv_rel = group.get("csv")
            if csv_rel:
                source = run_dir / csv_rel
                if source.exists():
                    name = f"result-{version}-{group_id}.csv"
                    _copy_atomic(source, latest / name)
                    published.add(name)
            log_rel = group.get("log")
            if log_rel:
                source = run_dir / log_rel
                if source.exists():
                    name = f"cfst-{version}-{group_id}.log"
                    _copy_atomic(source, latest / name)
                    published.add(name)
            best = group.get("best") or []
            if best:
                name = f"best-{version}-{group_id}.txt"
                write_text_atomic(
                    latest / name, "\n".join(row["ip"] for row in best) + "\n"
                )
                published.add(name)

        csv_rel = info.get("csv")
        if csv_rel:
            source = run_dir / csv_rel
            if source.exists():
                name = f"result-{version}.csv"
                _copy_atomic(source, latest / name)
                published.add(name)
        log_rel = info.get("log")
        if log_rel:
            source = run_dir / log_rel
            if source.exists():
                name = f"cfst-{version}.log"
                _copy_atomic(source, latest / name)
                published.add(name)

        best = info.get("best") or []
        if best:
            name = f"best-{version}.txt"
            write_text_atomic(latest / name, "\n".join(row["ip"] for row in best) + "\n")
            published.add(name)
        add_ips(best)

    if combined_ips:
        write_text_atomic(latest / "best.txt", "\n".join(combined_ips) + "\n")
        published.add("best.txt")

    write_json_atomic(latest / "latest.json", {k: v for k, v in summary.items() if k != "_published"})
    published.add("latest.json")

    # 清理上一轮存在、本轮不再生成的地区文件。
    for path in latest.iterdir():
        if not path.is_file():
            continue
        if path.name in published:
            continue
        if path.name.startswith(LATEST_FILE_PREFIXES) or path.name == "best.txt":
            path.unlink(missing_ok=True)

    summary["_published"] = {name: True for name in published}


def publish_run_summary(run_dir: Path, summary: dict[str, Any]) -> None:
    write_json_atomic(run_dir / "summary.json", {k: v for k, v in summary.items() if k != "_published"})


def load_latest(data_dir: Path) -> dict[str, Any] | None:
    path = data_dir / "latest" / "latest.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def list_history(data_dir: Path, limit: int = 30) -> list[dict[str, Any]]:
    history = data_dir / "history"
    if not history.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for run_dir in sorted((p for p in history.iterdir() if p.is_dir()), reverse=True):
        summary_path = run_dir / "summary.json"
        try:
            data = json.loads(summary_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            continue
        versions = data.get("versions") or {}
        top = {}
        for version, info in versions.items():
            best = info.get("best") or []
            if best:
                top[version] = best[0]
        items.append(
            {
                "run_id": data.get("run_id", run_dir.name),
                "started_at": data.get("started_at"),
                "finished_at": data.get("finished_at"),
                "duration_seconds": data.get("duration_seconds"),
                "trigger": data.get("trigger"),
                "ok": data.get("ok"),
                "best": top,
            }
        )
        if len(items) >= limit:
            break
    return items


def delete_history_run(data_dir: Path, run_id: str) -> bool:
    if not run_id or run_id in (".", "..") or Path(run_id).name != run_id:
        return False
    path = data_dir / "history" / run_id
    if not path.is_dir():
        return False
    shutil.rmtree(path)
    return True


def clear_history(data_dir: Path) -> int:
    history = data_dir / "history"
    if not history.is_dir():
        return 0
    removed = 0
    for path in history.iterdir():
        if path.is_dir():
            shutil.rmtree(path)
            removed += 1
        elif path.is_file():
            path.unlink()
            removed += 1
    return removed


def prune_history(data_dir: Path, retain_days: int, keep_runs: int) -> None:
    history = data_dir / "history"
    if not history.is_dir():
        return
    run_dirs = sorted((p for p in history.iterdir() if p.is_dir()), reverse=True)
    cutoff = time.time() - retain_days * 86400 if retain_days > 0 else None
    for index, run_dir in enumerate(run_dirs):
        if keep_runs > 0 and index < keep_runs:
            continue
        try:
            mtime = run_dir.stat().st_mtime
        except OSError:
            continue
        if cutoff is not None and mtime < cutoff:
            shutil.rmtree(run_dir, ignore_errors=True)
