from __future__ import annotations

from typing import Any

# 国家/地区 -> Cloudflare 边缘 IATA 代码。
# 代码来自 Cloudflare 常见 colo；如果某个代码在当前网络不可达，CFST 会自然过滤掉。
REGION_GROUPS: list[dict[str, Any]] = [
    {"id": "hongkong", "name": "香港", "colos": ["HKG"]},
    {"id": "taiwan", "name": "台湾", "colos": ["TPE", "KHH"]},
    {"id": "japan", "name": "日本", "colos": ["NRT", "KIX"]},
    {"id": "korea", "name": "韩国", "colos": ["ICN"]},
    {"id": "singapore", "name": "新加坡", "colos": ["SIN"]},
    {"id": "malaysia", "name": "马来西亚", "colos": ["KUL"]},
    {"id": "thailand", "name": "泰国", "colos": ["BKK"]},
    {"id": "vietnam", "name": "越南", "colos": ["SGN", "HAN"]},
    {"id": "india", "name": "印度", "colos": ["BOM", "DEL", "BLR", "MAA"]},
    {"id": "australia", "name": "澳大利亚", "colos": ["SYD", "MEL", "BNE", "PER"]},
    {
        "id": "united_states",
        "name": "美国",
        "colos": [
            "LAX", "SJC", "SEA", "SFO", "DFW", "ORD",
            "IAD", "EWR", "ATL", "MIA", "DEN", "BOS",
        ],
    },
    {"id": "canada", "name": "加拿大", "colos": ["YYZ", "YVR"]},
    {"id": "united_kingdom", "name": "英国", "colos": ["LHR", "MAN"]},
    {"id": "germany", "name": "德国", "colos": ["FRA", "DUS"]},
    {"id": "france", "name": "法国", "colos": ["CDG", "MRS"]},
    {"id": "netherlands", "name": "荷兰", "colos": ["AMS"]},
    {"id": "spain", "name": "西班牙", "colos": ["MAD"]},
    {"id": "italy", "name": "意大利", "colos": ["MXP", "FCO"]},
    {"id": "sweden", "name": "瑞典", "colos": ["ARN"]},
    {"id": "switzerland", "name": "瑞士", "colos": ["ZRH"]},
    {"id": "poland", "name": "波兰", "colos": ["WAW"]},
    {"id": "uae", "name": "阿联酋", "colos": ["DXB"]},
    {"id": "turkey", "name": "土耳其", "colos": ["IST"]},
    {"id": "brazil", "name": "巴西", "colos": ["GRU"]},
    {"id": "south_africa", "name": "南非", "colos": ["JNB"]},
]

GROUP_BY_ID = {group["id"]: group for group in REGION_GROUPS}


def public_region_groups() -> list[dict[str, Any]]:
    return [
        {"id": group["id"], "name": group["name"], "colos": list(group["colos"])}
        for group in REGION_GROUPS
    ]


def resolve_scan_groups(scan_cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """把配置转成实际要跑的扫描组。

    - selected：每个选中的国家/地区单独一轮，结果按组聚合。
    - all + cfcolo：兼容高级用户的自定义 IATA 过滤，单轮。
    - all：不限制地区，单轮。
    """
    if str(scan_cfg.get("region_mode") or "all").lower() == "selected":
        groups = [
            GROUP_BY_ID[group_id]
            for group_id in scan_cfg.get("regions") or []
            if group_id in GROUP_BY_ID
        ]
        if groups:
            return [
                {
                    "id": group["id"],
                    "name": group["name"],
                    "colos": list(group["colos"]),
                }
                for group in groups
            ]

    cfcolo = str(scan_cfg.get("cfcolo") or "").strip()
    if cfcolo:
        return [
            {
                "id": "custom",
                "name": "自定义地区",
                "colos": [code for code in cfcolo.split(",") if code],
            }
        ]

    return [{"id": "all", "name": "全部地区", "colos": []}]
