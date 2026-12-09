from __future__ import annotations

import logging
from typing import Any

from .config import REGIONS

log = logging.getLogger(__name__)

REGION_BY_ID = {region["id"]: region for region in REGIONS}
ALL_REGION_ID = "all"


def public_region_groups() -> list[dict[str, Any]]:
    return [
        {
            "id": region["id"],
            "name": region["name"],
            "short": region["short"],
            "flag": region["flag"],
            "airports": list(region["airports"]),
        }
        for region in REGIONS
    ]


def resolve_scan_groups(scan_cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """把配置转成实际要跑的地区组。

    - region_mode=selected：每个选中的国家单独一轮，用该国边缘机场码做 -cfcolo。
    - region_mode=all：不限制地区，单轮，保留 total_top_n 个。
    """
    if str(scan_cfg.get("region_mode") or "all") == "selected":
        groups = [
            REGION_BY_ID[rid]
            for rid in scan_cfg.get("regions") or []
            if rid in REGION_BY_ID
        ]
        if groups:
            return [
                {
                    "id": region["id"],
                    "name": region["name"],
                    "short": region["short"],
                    "flag": region["flag"],
                    "airports": list(region["airports"]),
                    "per_region": True,
                    "top_n": int(scan_cfg.get("per_region_top_n") or 10),
                }
                for region in groups
            ]

    return [
        {
            "id": ALL_REGION_ID,
            "name": "全部地区",
            "short": "ALL",
            "flag": "🌐",
            "airports": [],
            "per_region": False,
            "top_n": int(scan_cfg.get("top_n") or 10),
        }
    ]
