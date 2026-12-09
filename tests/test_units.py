from __future__ import annotations

import copy
import unittest
from unittest import mock

from app.config import DEFAULTS, _deep_merge, _normalize
from app.dnsupdate import _build_plan, update_dns
from app.notify import build_message


class ConfigTests(unittest.TestCase):
    def test_normalize(self):
        cfg = _normalize(
            _deep_merge(
                DEFAULTS,
                {
                    "schedule": {"times": ["4:15", "25:00", "bad"]},
                    "scan": {
                        "ip_version": "v6",
                        "cfst_args": "-n 10 -t 2",
                        "cfcolo": ["hkg", "nrt"],
                    },
                    "web": {"port": "70000"},
                },
            )
        )
        self.assertEqual(cfg["schedule"]["times"], ["04:15"])
        self.assertEqual(cfg["scan"]["ip_version"], "ipv4")
        self.assertEqual(cfg["scan"]["cfst_args"], ["-n", "10", "-t", "2"])
        self.assertEqual(cfg["scan"]["cfcolo"], "HKG,NRT")
        self.assertEqual(cfg["web"]["port"], 65535)

    def test_invalid_numbers_fall_back(self):
        cfg = _normalize(
            _deep_merge(DEFAULTS, {"scan": {"top_n": "abc"}, "dns": {"count": 99}})
        )
        self.assertEqual(cfg["scan"]["top_n"], 10)
        self.assertEqual(cfg["dns"]["count"], 10)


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
