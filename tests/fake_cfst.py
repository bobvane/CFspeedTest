"""测试用的假 CFST：模拟输出进度、result.csv / 失败场景。"""

from __future__ import annotations

import csv
import os
import sys
import time
from pathlib import Path


def main() -> int:
    args = sys.argv[1:]
    ip_file = "ip.txt"
    output = "result.csv"
    cfcolo = ""
    for index, value in enumerate(args):
        if value == "-f" and index + 1 < len(args):
            ip_file = args[index + 1]
        elif value == "-o" and index + 1 < len(args):
            output = args[index + 1]
        elif value == "-cfcolo" and index + 1 < len(args):
            cfcolo = args[index + 1]

    print("CloudflareSpeedTest v2.3.5（假二进制）")
    print(f"读取候选文件：{ip_file}")
    sys.stdout.write("开始延迟测速 10%\r")
    sys.stdout.flush()
    time.sleep(0.05)
    sys.stdout.write("开始延迟测速 60%\r")
    sys.stdout.flush()
    time.sleep(0.05)

    extra_sleep = float(os.environ.get("FAKE_CFST_SLEEP", "0") or "0")
    if extra_sleep > 0:
        time.sleep(extra_sleep)

    if os.environ.get("FAKE_CFST_FAIL") == "1":
        print("模拟测速失败：网络不可达", file=sys.stderr)
        return 2

    version = "ipv6" if "6" in Path(ip_file).name else "ipv4"
    if cfcolo:
        code = cfcolo.split(",")[0]
        base = {"HKG": 10, "NRT": 20, "KIX": 21, "SIN": 30, "LAX": 40}.get(code, 50)
        rows = [
            [f"104.16.{base}.1", "4", "4", "0.00", "30.00", "40.00", code],
            [f"104.16.{base}.2", "4", "4", "0.00", "35.00", "20.00", code],
            [f"104.16.{base}.3", "4", "4", "0.00", "40.00", "10.00", code],
        ]
    elif version == "ipv4":
        rows = [
            ["104.16.1.1", "4", "4", "0.00", "25.00", "30.50", "HKG"],
            ["104.16.1.2", "4", "4", "0.00", "30.00", "50.00", "HKG"],
            ["104.16.1.3", "4", "3", "0.25", "40.00", "10.00", "NRT"],
        ]
    else:
        rows = [
            ["2606:4700::1", "4", "4", "0.00", "35.00", "20.00", "SJC"],
            ["2606:4700::2", "4", "4", "0.00", "45.00", "60.00", "LAX"],
        ]

    if os.environ.get("FAKE_CFST_ZERO_SPEED") == "1":
        for row in rows:
            row[5] = "0.00"

    if os.environ.get("FAKE_CFST_EMPTY") != "1":
        with open(output, "w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["IP 地址", "已发送", "已接收", "丢包率", "平均延迟", "下载速度(MB/s)", "地区码"])
            writer.writerows(rows)

    print("完整测速结果已写入 result.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
