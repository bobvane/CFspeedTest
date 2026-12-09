"""测试用的假 CFST：模拟两阶段（延迟扫描 / 下载测速）。"""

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
    download_only = False
    cfcolo = ""
    for index, value in enumerate(args):
        if value == "-f" and index + 1 < len(args):
            ip_file = args[index + 1]
        elif value == "-o" and index + 1 < len(args):
            output = args[index + 1]
        elif value == "-cfcolo" and index + 1 < len(args):
            cfcolo = args[index + 1]
        elif value == "-dd":
            download_only = True
        elif value == "-dn":
            download_only = True

    print("CloudflareSpeedTest v2.3.5（假二进制）")
    print(f"读取候选文件：{ip_file} 下载阶段={download_only}")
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

    is_v6 = "6" in Path(ip_file).name
    header = ["IP 地址", "已发送", "已接收", "丢包率", "平均延迟", "下载速度(MB/s)", "地区码"]

    if download_only:
        # 阶段二：只有被选中的 IP，带有下载速度
        if os.environ.get("FAKE_CFST_PRESERVE_IP") == "1":
            # 阶段一会随机生成 IP，这里模拟真实 CFST 行为：
            # 阶段二按下载 IP 文件里的地址返回结果，索引映射到固定速度。
            selected = []
            try:
                for line in Path(ip_file).read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        selected.append(line.strip())
            except OSError:
                selected = []
            speeds = ["8.00", "3.00", "0.20"]
            rows = [
                [ip, "0", "0", "0.00", "20.00", speeds[i % len(speeds)], "HKG"]
                for i, ip in enumerate(selected)
            ] or [["1.1.1.1", "0", "0", "0.00", "20.00", "8.00", "HKG"]]
            if os.environ.get("FAKE_CFST_EMPTY") == "1":
                rows = []
            with open(output, "w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(header)
                writer.writerows(rows)
            print("完整测速结果已写入 " + output)
            return 0
        rows = [
            ["1.1.1.1", "0", "0", "0.00", "20.00", "8.00", "HKG"],
            ["1.1.1.2", "0", "0", "0.00", "21.00", "3.00", "HKG"],
            ["1.1.1.3", "0", "0", "0.00", "22.00", "0.20", "HKG"],
        ]
        if is_v6:
            rows = [["::1", "0", "0", "0.00", "21.00", "5.00", "SJC"]]
        if os.environ.get("FAKE_CFST_EMPTY") == "1":
            rows = []
    else:
        # 阶段一：延迟结果，速度全为 0
        rows = [
            ["1.1.1.1", "4", "4", "0.00", "20.00", "0.00", "HKG"],
            ["1.1.1.2", "4", "4", "0.00", "21.00", "0.00", "HKG"],
            ["1.1.1.3", "4", "3", "0.25", "22.00", "0.00", "HKG"],
        ]
        if is_v6:
            rows = [["::1", "4", "4", "0.00", "21.00", "0.00", "SJC"]]
        if os.environ.get("FAKE_CFST_EMPTY") == "1":
            rows = []
        if cfcolo:
            rows = [r for r in rows if cfcolo.split(",")[0] in (r[6],)]

    if os.environ.get("FAKE_CFST_ZERO_SPEED") == "1":
        for row in rows:
            row[5] = "0.00"

    with open(output, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)

    print("完整测速结果已写入 " + output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
