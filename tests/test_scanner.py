from __future__ import annotations

import copy
import csv
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from app.config import DEFAULTS
from app.main import next_run_after
from app.scanner import Scanner
from app.storage import (
    clear_history,
    delete_history_run,
    load_latest,
    parse_result_csv,
    publish_latest,
    publish_run_summary,
    select_best,
)

HERE = Path(__file__).resolve().parent
FAKE_CFST = HERE / "fake_cfst.py"


def make_config(**scan_overrides):
    cfg = copy.deepcopy(DEFAULTS)
    cfg["scan"].update(scan_overrides)
    cfg["schedule"]["times"] = ["04:15"]
    return cfg


class StorageTests(unittest.TestCase):
    def test_parse_and_select(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "result.csv"
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["IP 地址", "已发送", "已接收", "丢包率", "平均延迟", "下载速度(MB/s)", "地区码"])
                writer.writerow(["1.1.1.1", "4", "4", "0.00", "100", "5.0", "HKG"])
                writer.writerow(["1.1.1.2", "4", "3", "0.25", "50", "20.0", "NRT"])
                writer.writerow(["1.1.1.3", "4", "4", "0.00", "30", "0.0", "N/A"])
                writer.writerow(["1.1.1.2", "4", "3", "0.25", "50", "20.0", "NRT"])

            rows = parse_result_csv(path)
            self.assertEqual(len(rows), 4)
            best = select_best(rows, 2)
            self.assertEqual([row["ip"] for row in best], ["1.1.1.2", "1.1.1.1"])

            no_speed = select_best(rows, 2, min_speed_mbs=1000)
            self.assertEqual(no_speed, [])

            latency_rows = select_best(
                [row for row in rows if row["speed_mbs"] == 0], 1
            )
            self.assertEqual(latency_rows[0]["ip"], "1.1.1.3")

    def test_publish_latest(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            run_dir = data_dir / "history" / "20260101-000000"
            (run_dir / "ipv4").mkdir(parents=True)
            (run_dir / "ipv4" / "result.csv").write_text("IP\n1.1.1.1\n", encoding="utf-8")
            summary = {
                "run_id": "20260101-000000",
                "versions": {
                    "ipv4": {
                        "best": [{"ip": "1.1.1.1"}],
                        "csv": "ipv4/result.csv",
                        "log": "ipv4/cfst.log",
                    }
                },
                "best": {"ipv4": ["1.1.1.1"], "ipv6": []},
            }
            publish_run_summary(run_dir, summary)
            publish_latest(data_dir, run_dir, summary)
            latest = load_latest(data_dir)
            self.assertEqual(latest["best"]["ipv4"], ["1.1.1.1"])
            self.assertEqual((data_dir / "latest" / "best.txt").read_text(encoding="utf-8"), "1.1.1.1\n")

    def test_delete_and_clear_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            first = data_dir / "history" / "20260101-000000"
            second = data_dir / "history" / "20260102-000000"
            first.mkdir(parents=True)
            second.mkdir(parents=True)
            (first / "summary.json").write_text("{}", encoding="utf-8")
            self.assertTrue(delete_history_run(data_dir, "20260101-000000"))
            self.assertFalse(first.exists())
            self.assertTrue(second.exists())
            self.assertFalse(delete_history_run(data_dir, "../etc"))
            self.assertEqual(clear_history(data_dir), 1)
            self.assertEqual([p for p in (data_dir / "history").iterdir()], [])


class ScannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "data"
        self.candidates = self.root / "cfst"
        self.candidates.mkdir()
        (self.candidates / "ip.txt").write_text("104.16.0.0/12\n", encoding="utf-8")
        (self.candidates / "ipv6.txt").write_text("2606:4700::/32\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def scanner(self, cfg):
        return Scanner(
            cfg,
            self.data_dir,
            [sys.executable, str(FAKE_CFST)],
            self.candidates,
            timezone.utc,
        )

    def test_ipv4_scan_and_publish(self):
        cfg = make_config(ip_version="ipv4", top_n=2)
        with mock.patch.dict(os.environ, {"FAKE_CFST_PRESERVE_IP": "1"}):
            summary = self.scanner(cfg).run("manual")
        self.assertTrue(summary["ok"])
        group = summary["versions"]["ipv4"]["groups"][0]
        self.assertEqual([row["ip"] for row in group["best"]], ["104.16.0.0/12"])

        run_dir = self.data_dir / "history" / summary["run_id"]
        publish_run_summary(run_dir, summary)
        publish_latest(self.data_dir, run_dir, summary)
        latest = load_latest(self.data_dir)
        self.assertTrue(latest["ok"])
        self.assertEqual(
            (self.data_dir / "latest" / "best-ipv4-all.txt").read_text(encoding="utf-8"),
            "104.16.0.0/12\n",
        )
        self.assertTrue((run_dir / "ipv4" / "all" / "cfst.log").exists())

    def test_both_versions(self):
        cfg = make_config(ip_version="both", top_n=3)
        with mock.patch.dict(os.environ, {"FAKE_CFST_PRESERVE_IP": "1"}):
            summary = self.scanner(cfg).run("test")
        self.assertTrue(summary["ok"])
        self.assertIn("ipv4", summary["versions"])
        self.assertIn("ipv6", summary["versions"])
        self.assertEqual(
            summary["versions"]["ipv6"]["groups"][0]["best"][0]["ip"], "2606:4700::/32"
        )

    def test_custom_candidate_filters_family(self):
        custom = self.root / "custom.txt"
        custom.write_text("# comment\n104.16.0.0/24\n2606:4700::/32\n", encoding="utf-8")
        cfg = make_config(ip_version="ipv6", candidate_file=str(custom), top_n=3)
        summary = self.scanner(cfg).run("manual")
        self.assertTrue(summary["ok"])
        generated = (
            self.data_dir / "history" / summary["run_id"] / "candidates-ipv6.txt"
        ).read_text(encoding="utf-8")
        self.assertEqual(generated, "2606:4700::/32\n")

    def test_top_n_sets_download_count(self):
        cfg = make_config(ip_version="ipv4", top_n=2, mode="tcping")
        scanner = self.scanner(cfg)
        latency_cmd = scanner._build_latency_command(cfg["scan"], "ip.txt")
        self.assertNotIn("-cfcolo", latency_cmd)
        self.assertNotIn("-httping", latency_cmd)
        download_cmd = scanner._build_download_command(cfg["scan"], self.root / "work")
        self.assertEqual(download_cmd[download_cmd.index("-dn") + 1], "2")

    def test_command_uses_settings(self):
        cfg = make_config(
            ip_version="ipv4",
            top_n=2,
            mode="httping",
            port=8443,
            latency_threads=40,
            latency_tests=2,
            max_latency_ms=250,
            max_loss_rate=0.05,
            min_speed_mbs=2,
            download_seconds=5,
        )
        scanner = self.scanner(cfg)
        latency_cmd = scanner._build_latency_command(cfg["scan"], "ip.txt")
        self.assertIn("-httping", latency_cmd)
        self.assertEqual(latency_cmd[latency_cmd.index("-tp") + 1], "8443")
        self.assertEqual(latency_cmd[latency_cmd.index("-n") + 1], "40")
        self.assertEqual(latency_cmd[latency_cmd.index("-t") + 1], "2")
        self.assertEqual(latency_cmd[latency_cmd.index("-tl") + 1], "250")
        self.assertEqual(latency_cmd[latency_cmd.index("-tlr") + 1], "0.05")
        self.assertIn("-dd", latency_cmd)
        self.assertEqual(
            latency_cmd[latency_cmd.index("-url") + 1],
            "https://cf.xiu2.xyz/url",
        )

        download_cmd = scanner._build_download_command(cfg["scan"], self.root / "work")
        self.assertEqual(download_cmd[download_cmd.index("-dn") + 1], "2")
        self.assertEqual(download_cmd[download_cmd.index("-dt") + 1], "5")
        self.assertEqual(download_cmd[download_cmd.index("-sl") + 1], "2")
        self.assertEqual(Path(download_cmd[download_cmd.index("-f") + 1]).name, "download-ip.txt")
        self.assertEqual(Path(download_cmd[download_cmd.index("-o") + 1]).name, "download.csv")
        self.assertEqual(
            download_cmd[download_cmd.index("-url") + 1],
            "https://cf.xiu2.xyz/url",
        )

    def test_tcping_omits_httping(self):
        cfg = make_config(ip_version="ipv4", mode="tcping", min_speed_mbs=None)
        scanner = self.scanner(cfg)
        latency_cmd = scanner._build_latency_command(cfg["scan"], "ip.txt")
        self.assertNotIn("-httping", latency_cmd)
        download_cmd = scanner._build_download_command(cfg["scan"], self.root / "work")
        self.assertNotIn("-sl", download_cmd)

    def test_two_stage_scan_and_publish(self):
        cfg = make_config(ip_version="ipv4", top_n=2, min_speed_mbs=1)
        summary = self.scanner(cfg).run("manual")
        self.assertTrue(summary["ok"])
        info = summary["versions"]["ipv4"]
        group = info["groups"][0]
        self.assertEqual(group["latency_rows"], 3)
        # 阶段二：最低速度 1 MB/s，0.2 MB/s 的 1.1.1.3 被过滤
        self.assertEqual([row["ip"] for row in group["best"]], ["1.1.1.1", "1.1.1.2"])
        run_dir = self.data_dir / "history" / summary["run_id"]
        self.assertTrue((run_dir / "ipv4" / "all" / "download.csv").exists())
        self.assertTrue((run_dir / "ipv4" / "all" / "download-ip.txt").exists())
        publish_run_summary(run_dir, summary)
        publish_latest(self.data_dir, run_dir, summary)
        latest = load_latest(self.data_dir)
        self.assertEqual(latest["versions"]["ipv4"]["best"][0]["ip"], "1.1.1.1")
        self.assertEqual(
            (self.data_dir / "latest" / "best-ipv4.txt").read_text(encoding="utf-8"),
            "1.1.1.1\n1.1.1.2\n",
        )

    def test_download_none_meet_min_speed(self):
        cfg = make_config(ip_version="ipv4", top_n=3, min_speed_mbs=100)
        summary = self.scanner(cfg).run("manual")
        info = summary["versions"]["ipv4"]
        self.assertFalse(info["ok"])
        self.assertIn("最低速度", info["groups"][0]["error"])

    def test_stop_scan(self):
        cfg = make_config(ip_version="ipv4")
        scanner = self.scanner(cfg)
        result: dict = {}
        with mock.patch.dict(os.environ, {"FAKE_CFST_SLEEP": "5"}):
            thread = threading.Thread(target=lambda: result.setdefault("summary", scanner.run("manual")))
            thread.start()
            time.sleep(0.7)
            scanner.request_stop()
            thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertTrue(result["summary"].get("cancelled"))
        self.assertFalse(result["summary"].get("ok"))

    def test_failure_is_reported(self):
        cfg = make_config(ip_version="ipv4")
        with mock.patch.dict(os.environ, {"FAKE_CFST_FAIL": "1"}):
            summary = self.scanner(cfg).run("manual")
        self.assertFalse(summary["ok"])
        self.assertIn("退出码 2", summary["versions"]["ipv4"]["error"])

    def test_empty_csv_is_reported(self):
        cfg = make_config(ip_version="ipv4")
        with mock.patch.dict(os.environ, {"FAKE_CFST_EMPTY": "1"}):
            summary = self.scanner(cfg).run("manual")
        self.assertFalse(summary["ok"])
        self.assertIn("没有解析到", summary["versions"]["ipv4"]["groups"][0]["error"])

    def test_zero_speed_warns(self):
        cfg = make_config(ip_version="ipv4", top_n=3, min_speed_mbs=None)
        with mock.patch.dict(os.environ, {"FAKE_CFST_ZERO_SPEED": "1"}):
            summary = self.scanner(cfg).run("manual")
        info = summary["versions"]["ipv4"]
        self.assertIn("0.00 MB/s", info["groups"][0].get("warning") or "")


class SchedulerTests(unittest.TestCase):
    def test_next_run_today_and_tomorrow(self):
        tz = timezone.utc
        now = datetime(2026, 12, 7, 3, 0, tzinfo=tz)
        nxt = next_run_after(now, ["04:15"], tz)
        self.assertEqual(nxt, datetime(2026, 12, 7, 4, 15, tzinfo=tz))

        after = datetime(2026, 12, 7, 5, 0, tzinfo=tz)
        nxt = next_run_after(after, ["04:15"], tz)
        self.assertEqual(nxt, datetime(2026, 12, 8, 4, 15, tzinfo=tz))

    def test_multiple_times(self):
        tz = timezone.utc
        now = datetime(2026, 12, 7, 10, 0, tzinfo=tz)
        nxt = next_run_after(now, ["04:15", "22:30"], tz)
        self.assertEqual(nxt, datetime(2026, 12, 7, 22, 30, tzinfo=tz))


if __name__ == "__main__":
    unittest.main()