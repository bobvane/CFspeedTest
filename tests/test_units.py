from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.config import DEFAULTS, _deep_merge, _normalize, load_config
from app.dnsupdate import _build_plan, update_dns
from app.notify import build_message
from app.regions import resolve_scan_groups

ROOT = Path(__file__).resolve().parents[1]


class ConfigTests(unittest.TestCase):
    def test_normalize(self):
        cfg = _normalize(
            _deep_merge(
                DEFAULTS,
                {
                    "schedule": {
                        "times": ["4:15", "25:00", "bad"],
                        "mode": "interval",
                        "interval_hours": 12,
                    },
                    "scan": {
                        "ip_version": "v6",
                        "cfst_args": "-n 10 -t 2",
                        "cfcolo": ["hkg", "nrt"],
                        "region_mode": "selected",
                        "regions": ["hongkong", "japan", "bad"],
                        "per_region_top_n": 20,
                    },
                    "web": {"port": "70000"},
                },
            )
        )
        self.assertEqual(cfg["schedule"]["times"], ["04:15"])
        self.assertEqual(cfg["schedule"]["mode"], "interval")
        self.assertEqual(cfg["schedule"]["interval_hours"], 12)
        self.assertEqual(cfg["scan"]["ip_version"], "ipv4")
        self.assertEqual(cfg["scan"]["cfst_args"], ["-n", "10", "-t", "2"])
        self.assertEqual(cfg["scan"]["cfcolo"], "HKG,NRT")
        self.assertEqual(cfg["scan"]["region_mode"], "selected")
        self.assertEqual(cfg["scan"]["regions"], ["hongkong", "japan"])
        self.assertEqual(cfg["scan"]["per_region_top_n"], 20)
        self.assertEqual(cfg["web"]["port"], 65535)

    def test_selected_without_regions_falls_back_to_all(self):
        cfg = _normalize(
            _deep_merge(
                DEFAULTS,
                {"scan": {"region_mode": "selected", "regions": []}},
            )
        )
        self.assertEqual(cfg["scan"]["region_mode"], "all")

    def test_v1_config_disables_run_on_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            (data_dir / "config.json").write_text(
                json.dumps({"version": 1, "schedule": {"run_on_start": True}}),
                encoding="utf-8",
            )
            cfg = load_config(data_dir, ROOT / "config.default.json")
        self.assertEqual(cfg["version"], 2)
        self.assertFalse(cfg["schedule"]["run_on_start"])

    def test_invalid_numbers_fall_back(self):
        cfg = _normalize(
            _deep_merge(DEFAULTS, {"scan": {"top_n": "abc"}, "dns": {"count": 99}})
        )
        self.assertEqual(cfg["scan"]["top_n"], 10)
        self.assertEqual(cfg["dns"]["count"], 10)


class RegionTests(unittest.TestCase):
    def test_all_mode(self):
        groups = resolve_scan_groups({"region_mode": "all", "regions": [], "cfcolo": ""})
        self.assertEqual([group["id"] for group in groups], ["all"])

    def test_selected_mode(self):
        groups = resolve_scan_groups(
            {"region_mode": "selected", "regions": ["hongkong", "japan"], "cfcolo": ""}
        )
        self.assertEqual([group["id"] for group in groups], ["hongkong", "japan"])
        self.assertEqual(groups[1]["colos"], ["NRT", "KIX"])

    def test_legacy_cfcolo(self):
        groups = resolve_scan_groups(
            {"region_mode": "all", "regions": [], "cfcolo": "HKG,LAX"}
        )
        self.assertEqual(groups[0]["id"], "custom")
        self.assertEqual(groups[0]["colos"], ["HKG", "LAX"])


class DnsTests(unittest.TestCase):
    def test_build_plan(self):
        records = [
            {"id": "1", "content": "1.1.1.1", "created_on": "a"},
            {"id": "2", "content": "9.9.9.9", "created_on": "b"},
        ]
        plan = _build_plan(records, ["1.1.1.1", "2.2.2.2", "3.3.3.3"])
        self.assertEqual(plan["update"], [(records[1], "2.2.2.2")])
        self.assertEqual(plan["create"], ["3.3.3.3"])
        self.assertEqual(plan["delete"], [])

        plan = _build_plan(records + [{"id": "3", "content": "8.8.8.8"}], ["1.1.1.1"])
        self.assertEqual(plan["delete"], [records[1], {"id": "3", "content": "8.8.8.8"}])

    def test_dry_run(self):
        cfg = copy.deepcopy(DEFAULTS)
        cfg["dns"].update(
            {
                "enabled": True,
                "record_name": "cf.example.com",
                "record_type": "A",
                "api_token": "dummy",
                "zone_id": "zone",
                "count": 3,
                "dry_run": True,
            }
        )
        summary = {"best": {"ipv4": ["1.1.1.1", "2.2.2.2", "3.3.3.3"], "ipv6": []}}
        with mock.patch("app.dnsupdate._resolve_zone", return_value="zone"), mock.patch(
            "app.dnsupdate._list_records", return_value=[]
        ):
            result = update_dns(cfg, summary)
        self.assertTrue(result["ok"])
        self.assertTrue(result["dry_run"])
        self.assertIn("新建 3", result["message"])

    def test_missing_token_is_reported(self):
        cfg = copy.deepcopy(DEFAULTS)
        cfg["dns"].update({"enabled": True, "record_name": "cf.example.com"})
        with mock.patch.dict("os.environ", {"CF_API_TOKEN": ""}):
            result = update_dns(cfg, {"best": {"ipv4": ["1.1.1.1"]}})
        self.assertFalse(result["ok"])
        self.assertIn("Token", result["error"])


class NotifyTests(unittest.TestCase):
    def test_build_message(self):
        summary = {
            "ok": True,
            "started_at": "2026-12-07T04:15:00+08:00",
            "duration_seconds": 372,
            "versions": {
                "ipv4": {
                    "best": [
                        {
                            "ip": "1.1.1.1",
                            "speed_mbs": 42.5,
                            "latency_ms": 25,
                            "colo": "HKG",
                        }
                    ]
                }
            },
            "best": {"ipv4": ["1.1.1.1"]},
            "dns": {"message": "更新 3 条"},
        }
        title, text = build_message(summary)
        self.assertIn("12-07 04:15", title)
        self.assertIn("1.1.1.1", text)
        self.assertIn("42.50 MB/s", text)
        self.assertIn("更新 3 条", text)


if __name__ == "__main__":
    unittest.main()
