#!/usr/bin/env python3
"""检查 XIU2/CloudflareSpeedTest 上游版本并更新本项目的固定版本。

默认行为：有新版本时修改仓库文件，供 GitHub Actions 创建 PR。
使用 --check 时只检查，不修改文件。
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "CFST_VERSION"
API_URL = "https://api.github.com/repos/XIU2/CloudflareSpeedTest/releases/latest"
REQUIRED_ASSETS = [
    "cfst_linux_amd64.tar.gz",
    "cfst_linux_arm64.tar.gz",
    "cfst_linux_armv7.tar.gz",
    "cfst_linux_386.tar.gz",
]
VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def parse_version(text: str) -> tuple[int, int, int]:
    match = VERSION_RE.search(text)
    if not match:
        raise ValueError(f"无法解析版本号：{text!r}")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def set_output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{name}={value}\n")
    print(f"{name}={value}")


def fetch_latest_release() -> tuple[str, dict]:
    headers = {
        "User-Agent": "cfip-nas-cfst-updater",
        "Accept": "application/vnd.github+json",
    }
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(API_URL, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"查询 GitHub Release 失败：HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"无法连接 GitHub API：{exc.reason}") from exc

    tag = str(data.get("tag_name") or "").lstrip("v")
    if not tag:
        raise SystemExit("上游 Release 没有 tag_name")
    asset_names = {asset.get("name") for asset in data.get("assets") or []}
    missing = [name for name in REQUIRED_ASSETS if name not in asset_names]
    if missing:
        raise SystemExit(f"上游 Release v{tag} 缺少必要资产：{', '.join(missing)}")
    return tag, data


def replace_file(path: Path, pattern: str, replacement: str) -> None:
    text = path.read_text(encoding="utf-8")
    new_text, count = re.subn(pattern, replacement, text, flags=re.MULTILINE)
    if count == 0:
        raise SystemExit(f"在 {path} 中找不到要替换的内容：{pattern}")
    if new_text != text:
        path.write_text(new_text, encoding="utf-8")
        print(f"updated {path.relative_to(ROOT)}")


def update_readme(current: str, latest: str) -> None:
    path = ROOT / "README.md"
    text = path.read_text(encoding="utf-8")
    new_text = text.replace(current, latest)
    if new_text != text:
        path.write_text(new_text, encoding="utf-8")
        print("updated README.md")


def write_pr_body(current: str, latest: str, release: dict) -> None:
    body_path = Path(os.environ.get("PR_BODY_PATH") or (ROOT / "upstream-release.md"))
    notes = (release.get("body") or "").strip()
    if len(notes) > 8000:
        notes = notes[:8000] + "\n\n...（上游 Release 说明已截断）"
    body = f"""## 上游版本更新

- 项目：XIU2/CloudflareSpeedTest
- 当前：v{current}
- 最新：v{latest}
- Release：{release.get("html_url", "")}

### 上游 Release 说明

{notes or "（上游未提供 Release 说明）"}

---

- 合并前会自动运行 Docker 多架构构建（PR 只构建，不推送镜像）。
- 合并到 `main` 后，`latest` / `sha-<commit>` 会使用新的 CFST 版本。
- 需要版本化镜像时，合并后再打 `vX.Y.Z` tag。
"""
    body_path.parent.mkdir(parents=True, exist_ok=True)
    body_path.write_text(body, encoding="utf-8")
    print(f"wrote {body_path}")


def main() -> int:
    if not VERSION_FILE.exists():
        raise SystemExit(f"缺少 {VERSION_FILE}")
    current = VERSION_FILE.read_text(encoding="utf-8").strip().lstrip("v")
    latest, release = fetch_latest_release()
    print(f"current=v{current} latest=v{latest}")

    if parse_version(latest) <= parse_version(current):
        set_output("updated", "false")
        set_output("version", current)
        print("already up to date")
        return 0

    if "--check" in sys.argv:
        set_output("updated", "true")
        set_output("version", latest)
        set_output("previous", current)
        print(f"update available: v{current} -> v{latest} (check mode, no files changed)")
        return 0

    VERSION_FILE.write_text(latest + "\n", encoding="utf-8")
    print("updated CFST_VERSION")

    replace_file(ROOT / "Dockerfile", r"^ARG CFST_VERSION=.*$", f"ARG CFST_VERSION={latest}")
    replace_file(
        ROOT / "docker-compose.build.yml",
        r'^(\s*)CFST_VERSION: ".*"$',
        rf'\g<1>CFST_VERSION: "{latest}"',
    )
    update_readme(current, latest)
    write_pr_body(current, latest, release)

    set_output("updated", "true")
    set_output("version", latest)
    set_output("previous", current)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
