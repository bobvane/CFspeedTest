from __future__ import annotations

from typing import Any

# 国家/地区 -> Cloudflare 边缘 IATA 代码。
# 代码来自 Cloudflare 常见 colo；如果某个代码在当前网络不可达，CFST 会自然过滤掉。
REGION_GROUPS: list[dict[str, Any]] = [
    {"id": "hongkong", "name": "香港", "short": "HK", "flag": "🇭🇰", "colos": ["HKG"]},
    {"id": "taiwan", "name": "台湾", "short": "TW", "flag": "🇹🇼", "colos": ["TPE", "KHH"]},
    {"id": "japan", "name": "日本", "short": "JP", "flag": "🇯🇵", "colos": ["NRT", "KIX"]},
    {"id": "korea", "name": "韩国", "short": "KR", "flag": "🇰🇷", "colos": ["ICN"]},
    {"id": "singapore", "name": "新加坡", "short": "SG", "flag": "🇸🇬", "colos": ["SIN"]},
    {"id": "malaysia", "name": "马来西亚", "short": "MY", "flag": "🇲🇾", "colos": ["KUL"]},
    {"id": "thailand", "name": "泰国", "short": "TH", "flag": "🇹🇭", "colos": ["BKK"]},
    {"id": "vietnam", "name": "越南", "short": "VN", "flag": "🇻🇳", "colos": ["SGN", "HAN"]},
    {"id": "india", "name": "印度", "short": "IN", "flag": "🇮🇳", "colos": ["BOM", "DEL", "BLR", "MAA"]},
    {
        "id": "australia",
        "name": "澳大利亚",
        "short": "AU",
        "flag": "🇦🇺",
        "colos": ["SYD", "MEL", "BNE", "PER"],
    },
    {
        "id": "united_states",
        "name": "美国",
        "short": "US",
        "flag": "🇺🇸",
        "colos": [
            "LAX", "SJC", "SEA", "SFO", "DFW", "ORD",
            "IAD", "EWR", "ATL", "MIA", "DEN", "BOS",
        ],
    },
    {"id": "canada", "name": "加拿大", "short": "CA", "flag": "🇨🇦", "colos": ["YYZ", "YVR"]},
    {"id": "united_kingdom", "name": "英国", "short": "UK", "flag": "🇬🇧", "colos": ["LHR", "MAN"]},
    {"id": "germany", "name": "德国", "short": "DE", "flag": "🇩🇪", "colos": ["FRA", "DUS"]},
    {"id": "france", "name": "法国", "short": "FR", "flag": "🇫🇷", "colos": ["CDG", "MRS"]},
    {"id": "netherlands", "name": "荷兰", "short": "NL", "flag": "🇳🇱", "colos": ["AMS"]},
    {"id": "spain", "name": "西班牙", "short": "ES", "flag": "🇪🇸", "colos": ["MAD"]},
    {"id": "italy", "name": "意大利", "short": "IT", "flag": "🇮🇹", "colos": ["MXP", "FCO"]},
    {"id": "sweden", "name": "瑞典", "short": "SE", "flag": "🇸🇪", "colos": ["ARN"]},
    {"id": "switzerland", "name": "瑞士", "short": "CH", "flag": "🇨🇭", "colos": ["ZRH"]},
    {"id": "poland", "name": "波兰", "short": "PL", "flag": "🇵🇱", "colos": ["WAW"]},
    {"id": "uae", "name": "阿联酋", "short": "AE", "flag": "🇦🇪", "colos": ["DXB"]},
    {"id": "turkey", "name": "土耳其", "short": "TR", "flag": "🇹🇷", "colos": ["IST"]},
    {"id": "brazil", "name": "巴西", "short": "BR", "flag": "🇧🇷", "colos": ["GRU"]},
    {"id": "south_africa", "name": "南非", "short": "ZA", "flag": "🇿🇦", "colos": ["JNB"]},
]

GROUP_BY_ID = {group["id"]: group for group in REGION_GROUPS}
FLAG_CODES = {"united_kingdom": "gb"}


def _flag_code(group: dict[str, Any]) -> str:
    return FLAG_CODES.get(group["id"]) or group["short"].lower()


def public_region_groups() -> list[dict[str, Any]]:
    return [
        {
            "id": group["id"],
            "name": group["name"],
            "short": group["short"],
            "flag": group["flag"],
            "flag_code": _flag_code(group),
            "colos": list(group["colos"]),
        }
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
                    "short": group["short"],
                    "flag": group["flag"],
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
                "short": "CUSTOM",
                "flag": "🌐",
                "colos": [code for code in cfcolo.split(",") if code],
            }
        ]

    return [{"id": "all", "name": "全部地区", "short": "ALL", "flag": "🌐", "colos": []}]
