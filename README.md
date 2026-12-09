# CF 优选 · NAS

在 NAS 上通过 Docker 每天定时运行 [XIU2/CloudflareSpeedTest](https://github.com/XIU2/CloudflareSpeedTest)（下称 CFST），自动挑选适合你当前宽带（例如中国移动）的 Cloudflare 优选 IP，保存结果、提供网页查看，并可选地同步到 Cloudflare DNS 或发送通知。

> 本项目是 CFST 的**调度与结果管理外壳**，不重新实现测速算法。镜像内固定使用 CFST **v2.3.5** 官方 Linux 二进制，测速逻辑与上游完全一致。

[![docker](https://github.com/bobvane/CFspeedTest/actions/workflows/docker.yml/badge.svg)](https://github.com/bobvane/CFspeedTest/actions/workflows/docker.yml)
[![release](https://img.shields.io/github/v/release/bobvane/CFspeedTest)](https://github.com/bobvane/CFspeedTest/releases)

---

## 1. 为什么做这个项目

CFST 本身是一次性运行的命令行工具：跑完在 `result.csv` 里给出结果，但不会定时、不会保留历史、也没有网页。NAS 用户真正需要的是：

- `docker compose up -d` 后长期运行；
- 每天固定时间或固定间隔自动测速；
- 结果持久化，随时查看/下载；
- 可选：把最快的几个 IP 自动写进 Cloudflare DNS，或推送到 Telegram；
- 尽量轻量，不给 NAS 增加额外依赖和负担。

因此这里的定位是「**CFST + 定时器 + 结果存储 + 轻量 Web/可选 DNS 通知**」，而不是再造一个测速器。

---

## 2. 相关项目调研

GitHub 上围绕 Cloudflare 优选已经形成了一整条生态。本项目在调研后选择了最小、最稳的一组能力：

| 项目 | Star 量级 | 特点 | 对本项目的参考 |
| --- | --- | --- | --- |
| [XIU2/CloudflareSpeedTest](https://github.com/XIU2/CloudflareSpeedTest) | 30k+ | 事实标准。TCPing/HTTPing 延迟测速 + 下载测速，支持 IPv4/IPv6、地区码、过滤条件 | 直接复用其 v2.3.5 二进制和 `result.csv` |
| [badafans/better-cloudflare-ip](https://github.com/badafans/better-cloudflare-ip) | 3k+ | Go 实现，面向不同运营商网段的任播 IP 筛选 | 说明「按家庭网络实测」比抄别人 IP 更可靠 |
| [ZhiXuanWang/cf-speed-dns](https://github.com/ZhiXuanWang/cf-speed-dns) | 1.6k+ | GitHub Actions 每 5 分钟跑 CFST，推 DNSPod/Cloudflare、PushPlus | 参考 DNS 推送与通知模型 |
| [lee1080/CloudflareSpeedTestDDNS](https://github.com/lee1080/CloudflareSpeedTestDDNS) | 500+ | Shell 脚本，测速后 DDNS 到 Cloudflare/DNSPod，含 Docker 镜像 | 参考 DDNS、多域名与推送的实用细节 |
| [niyouqianma/cf-local-sub](https://github.com/niyouqianma/cf-local-sub) | 新项目 | CFST 定时测速 + Worker 在线聚合 + WebUI + 订阅生成 | 功能很全，适合需要「订阅」而不是「IP 列表」的用户 |
| [mwyou/cloudflare-ip-tester](https://github.com/mwyou/cloudflare-ip-tester) | 新项目 | Docker + WebUI，定时检测现有 DNS IP，必要时用 CFST 重新优选并写回 DNS | 与本项目最接近，参考了状态页、历史和健康检查思路 |
| [IonRh/Cloudflare-BestIP](https://github.com/IonRh/Cloudflare-BestIP) | 500+ | Go 重写，多 DNS 服务商、健康监控、Workers KV 展示页 | 参考多服务商与监控设计 |
| [xinyitang3/cfnb](https://github.com/xinyitang3/cfnb) | 900+ | 多数据源聚合、TCP + 反代验证 + 带宽测速 + 加权排序 + DNS | 适合追求「综合评分」的进阶用户，但依赖和配置更重 |
| [xingpingcn/enhanced-FaaS-in-China](https://github.com/xingpingcn/enhanced-FaaS-in-China) | 3k+ | 为 FaaS 域名选 CF 优选 IP，偏应用层 | 说明优选结果的典型用途 |
| [eternalcurse/PT-Accelerator](https://github.com/eternalcurse/PT-Accelerator) | 300+ | PT 用户的一体化加速平台，含 CF 优选、Web 配置、Docker | 参考一体化平台的取舍 |

**结论：**

- 测速核心不要重写，复用 CFST 最省心，也不容易因为算法差异产生无效 IP；
- 现有项目的共同短板是「重」：有的依赖 GitHub Actions，有的依赖 Worker/在线面板，有的要 Python 第三方包；
- NAS 场景更适合「一个容器 + 一个数据目录 + 一个网页」，需要时再加 DNS/通知。

---

## 3. 功能

- **定时测速**：Web 上可设置每天固定时间或固定间隔，按 `Asia/Shanghai` 时区调度；
- **启动不自动测速**：容器启动后默认空闲，用户设置好后再点「立即测速」；
- **停止测速**：运行中可点击停止，终止 CFST 并清理本轮临时目录；
- **立即测速**：网页按钮或 `POST /api/scan` 触发，任务串行执行；
- **IPv4 / IPv6 / 双栈**：通过配置切换；
- **地区选择**：Web 上可选全部地区，或按国家/地区多选；指定地区时每个地区各保留 10/20/30 个 IP；
- **结果持久化**：`data/latest/` 保存最新结果，`data/history/` 保留历史轮次；
- **历史清理**：历史记录支持单条删除和全部清空，会同步删除 `history/` 下的目录；
- **轻量 Web 控制台**：状态、倒计时、最新 Top IP、历史记录、运行日志、下载链接；
- **可选 DNS 自动更新**：把 Top N 写入 Cloudflare 的 A/AAAA 记录（默认关闭）；
- **可选通知**：Telegram、通用 Webhook、PushPlus、ServerChan；
- **零 Python 第三方依赖**：仅使用标准库，镜像小、升级风险低；
- **多架构**：`amd64` / `arm64` / `armv7` / `386` 构建参数已处理，适配群晖、威联通、Unraid、树莓派等。

---

## 4. 工作流程

```
定时器/网页按钮
      │
      ▼
任务队列（串行，避免并发测速）
      │
      ▼
CFST v2.3.5（读取内置 ip.txt / ipv6.txt）
      │  -n 100 -t 4 -dn 10 -dt 8 -tl 300 -tlr 0.1
      ▼
result.csv
      │  解析、过滤、按「速度优先 → 延迟 → 丢包」排序
      ▼
data/latest/  +  data/history/<run_id>/
      │
      ├──▶ Web 控制台 / JSON API / 下载
      ├──▶ Cloudflare DNS（可选）
      └──▶ Telegram / Webhook / PushPlus / ServerChan（可选）
```

---

## 5. 快速开始

### 5.1 通用 Linux / NAS（SSH）

在 NAS 上直接克隆仓库（目录可以自定义，例如群晖 `/volume1/docker/cfip`）：

```bash
git clone https://github.com/bobvane/CFspeedTest.git /volume1/docker/cfip
cd /volume1/docker/cfip
```

如果 NAS 没有 `git`，也可以在 GitHub 页面下载 ZIP 后通过 File Station 上传解压，效果一样。

然后：

```bash
sudo docker compose pull
sudo docker compose up -d
sudo docker compose logs -f
```

`docker-compose.yml` 默认使用 GitHub Actions 构建好的 `ghcr.io/bobvane/cfspeedtest:latest`（多架构、public），NAS 不需要本地编译，也不需要访问 GitHub Releases。想本地构建见 5.3。

> 旧版群晖如果只提供 `docker-compose`，把命令里的 `docker compose` 换成 `docker-compose` 即可。使用 GHCR 镜像不依赖 BuildKit；只有本地构建时才需要 Docker Engine 23+ / buildx。

首次启动会自动生成 `./data/config.json`。默认**不会自动测速**，打开页面后先设置地区/数量/定时，再点击「立即测速」或等待定时任务。

```
http://NAS_IP:1515
```

默认使用 `network_mode: host`，更接近 NAS 的真实出口，也更容易让 IPv6 直连生效。如果 1515 被占用，修改 `data/config.json` 中的 `web.port` 后重启容器。

### 5.2 群晖 / 威联通权限

推荐在 `docker-compose.yml` 中填写宿主用户：

```yaml
environment:
  PUID: "1026"
  PGID: "100"
```

具体 UID/GID 可在 NAS 的 SSH 中用 `id 你的用户名` 查看。容器会先 `chown` 数据目录，再以该用户运行。

### 5.3 本地构建镜像（可选）

只有想改代码或不想用预构建镜像时才需要本地构建：

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

Docker 构建阶段需要从 GitHub Releases 下载 CFST。如果 NAS 访问 GitHub 不稳定，可在 `docker-compose.build.yml` 的 `build.args` 中启用镜像加速地址：

```yaml
build:
  context: .
  args:
    CFST_VERSION: "2.3.5"
    CFST_TARBALL_URL: "https://ghfast.top/https://github.com/XIU2/CloudflareSpeedTest/releases/download/v2.3.5/cfst_linux_amd64.tar.gz"
```

注意把 `amd64` 换成你的架构（`arm64`、`armv7` 等）。也可以在一台能访问 GitHub 的电脑上构建好后 `docker save` / `docker load` 到 NAS。

### 5.4 使用 GitHub Actions 构建的镜像（默认）

仓库自带 `.github/workflows/docker.yml`。推送代码后会自动构建 `linux/amd64`、`linux/arm64`、`linux/arm/v7` 多架构镜像，并：

- 推送到 **GitHub Packages（GHCR）**：`ghcr.io/bobvane/cfspeedtest`
- 如果配置了 Docker Hub 的两个 Secrets，同时同步到：`<DOCKERHUB_USERNAME>/cfspeedtest`

**第一次使用前：**

1. 在 GitHub 仓库 `Settings → Secrets and variables → Actions` 添加：
   - `DOCKERHUB_USERNAME`：你的 Docker Hub 用户名
   - `DOCKERHUB_TOKEN`：Docker Hub → Account settings → Security → New Access Token，权限至少 **Read & Write**
2. 在 Docker Hub 创建仓库 `cfspeedtest`（建议 public，NAS 拉取最方便；私有仓库则需在 NAS 上 `docker login`）。工作流也会尝试验证 Token 并自动创建这个 public 仓库；如果自动创建失败，请手动创建。
3. 打开仓库的 `Actions` 页面运行 `docker` 工作流，或直接 push 到 `main` 触发。

> 如果 Docker Hub 步骤报 `401 Unauthorized`，通常是以下原因：
>
> - `DOCKERHUB_USERNAME` 填的是邮箱或别的账号，不是 Docker Hub 用户名；
> - `DOCKERHUB_TOKEN` 只有 Read 权限，或已过期、复制时带了空格/换行；
> - Docker Hub 仓库 `cfspeedtest` 还没有创建，且自动创建被 Token 权限拒绝；
> - Token 属于另一个账号，和 `DOCKERHUB_USERNAME` 不匹配。
>
> 如果日志出现 `自动创建 Docker Hub 仓库失败（HTTP 403）`，说明认证成功但 Token 没有写权限，或 Docker Hub 不允许用 PAT 建仓。请手动创建 `cfspeedtest` 仓库，并把 Token 换成 **Read & Write** 后再运行。Docker Hub 未就绪时工作流会先跳过它，不会阻塞 GHCR 和 GitHub Release。

> 添加 Secrets 不会自动补跑之前的构建。填好两个 Secret 后，请到 `Actions → docker → Run workflow` 手动触发一次，才会把镜像同步到 Docker Hub。
>
> Docker Hub 仓库名固定为 `cfspeedtest`。想换名字，同时修改工作流里的 `DOCKERHUB_IMAGE` 和 `docker-compose.yml` 的 `image:` 即可。

标签规则：

- push 到默认分支：`latest`、`sha-<commit>`
- push `v0.1.0` 标签：`latest`、`stable`、`v0.1.0`、`0.1.0`、`0.1`、`sha-<commit>`

拉取镜像：

```bash
docker pull ghcr.io/bobvane/cfspeedtest:latest
# 配置好 Secrets 并运行 Actions 后：
docker pull <DOCKERHUB_USERNAME>/cfspeedtest:latest
```

`docker-compose.yml` 默认已经使用 GHCR 镜像。如果要用 Docker Hub 镜像，只改 `image:` 一行：

```yaml
services:
  cfip:
    image: <DOCKERHUB_USERNAME>/cfspeedtest:latest
    container_name: cfip-nas
    restart: unless-stopped
    network_mode: host
    environment:
      TZ: Asia/Shanghai
    volumes:
      - ./data:/data
```

然后：

```bash
docker compose pull
docker compose up -d
```

> 本仓库的 GHCR 镜像已确认可以匿名拉取。如果你 fork 后重新发布，新包默认可能是 private，需要到 `Packages` → 包设置 → `Change visibility` 改为 public，或者在 NAS 上 `docker login ghcr.io`。
>
> 如果 Actions 无法推送 GHCR，检查 `Settings → Actions → General → Workflow permissions` 是否允许 Read and write permissions。

**不配置 Docker Hub 也可以**：工作流会只发布 GHCR，自动跳过 Docker Hub 步骤；配置了两个 Secret 后才会同步到 Docker Hub。

### 5.5 版本发布与 Release 留存

项目使用语义化版本 tag 触发版本发布：

```bash
git tag -a v0.1.0 -m "v0.1.0"
git push origin v0.1.0
```

tag 推送后，`docker` 工作流会：

1. 构建并推送带版本号的镜像（GHCR + 配置了 Secrets 的 Docker Hub）：
   `v0.1.0`、`0.1.0`、`0.1`、`stable`、`latest`、`sha-<commit>`；
2. 在 GitHub Releases 创建正式版本，自动生成变更说明，并附带：
   `docker-compose.yml`、`docker-compose.build.yml`、`config.default.json`、`CFST_VERSION`、`README.md`、`CHANGELOG.md`、`LICENSE`、`image-tags.txt`。

版本规则建议：

- `vX.Y.Z`：正式版本，同时更新 `latest` / `stable`；
- `vX.Y.Z-rc.1`：预发布，GitHub Release 会自动标记为 pre-release；
- 日常 `main` 提交：只更新 `latest`、`sha-<commit>`。

当前版本：`v0.1.5`。历史版本和对应镜像标签都会保留在 Releases / Packages 中。

### 5.6 上游 CFST 版本自动检查

当前锁定的测速引擎版本记录在仓库根目录的 `CFST_VERSION` 文件中（当前 `2.3.5`）。

`.github/workflows/cfst-update.yml` 会在**每周一 03:00 UTC（北京时间 11:00）**检查上游 [XIU2/CloudflareSpeedTest](https://github.com/XIU2/CloudflareSpeedTest) 的最新 Release：

- 如果版本没有变化，工作流直接结束；
- 如果发现新版本，并且 `amd64 / arm64 / armv7 / 386` 所需资产齐全：
  - 更新 `CFST_VERSION`、`Dockerfile`、`docker-compose.build.yml` 和 README 中的版本引用；
  - 自动创建/更新 `chore/cfst-update` PR，附带上游 Release 说明；
  - PR 会触发 Docker 多架构构建（**只构建验证，不推送镜像**）；
- 合并到 `main` 后，`latest` / `sha-<commit>` 会使用新的 CFST；
- 需要版本化镜像时，合并后再打 `vX.Y.Z` tag。

为什么不直接自动合并：上游二进制更新涉及测速行为和供应链安全，建议至少看一眼上游 Release 说明和这次 PR 的构建结果。自动更新只负责把改动整理成 PR，不替你做最终发布决定。

手动触发检查：`Actions → cfst-update → Run workflow`。

---

## 6. 配置

配置文件是 **JSON**，首次启动生成在 `data/config.json`，修改后重启容器生效。仓库根目录的 `config.default.json` 是模板。

### 6.1 调度

```json
"schedule": {
  "enabled": true,
  "mode": "daily",
  "times": ["04:15"],
  "interval_hours": 6,
  "timezone": "Asia/Shanghai",
  "run_on_start": false
}
```

| 字段 | 说明 |
| --- | --- |
| `enabled` | 是否启用定时任务 |
| `mode` | `daily`：每天固定时间；`interval`：按固定间隔 |
| `times` | `daily` 模式的触发时间，支持多个，如 `["04:15", "16:30"]` |
| `interval_hours` | `interval` 模式的间隔小时数（1~168） |
| `timezone` | IANA 时区名，容器已安装 `tzdata` |
| `run_on_start` | 容器启动时是否立即测一次；默认 `false`，避免打开页面就自动跑 |

Web 页面可以直接修改这些定时设置，修改后不需要手动编辑配置文件。`interval` 模式的间隔从上次扫描完成/触发时间开始计算，不会因为页面刷新而重置。

### 6.2 测速

```json
"scan": {
  "ip_version": "ipv4",
  "region_mode": "all",
  "regions": [],
  "per_region_top_n": 10,
  "top_n": 10,
  "url": "https://cf.xiu2.xyz/url",
  "cfcolo": "",
  "candidate_file": "",
  "timeout_minutes": 90,
  "cfst_args": ["-n", "100", "-t", "4", "-dn", "10", "-dt", "8",
                "-tl", "300", "-tlr", "0.1", "-p", "10"],
  "min_speed_mbs": 0,
  "max_latency_ms": null,
  "max_loss_rate": null
}
```

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `ip_version` | `ipv4` | `ipv4` / `ipv6` / `both`；`both` 会顺序跑两轮 |
| `region_mode` | `all` | `all`：不限制地区，总共保留 `top_n` 个；`selected`：每个选中的国家/地区各保留 `per_region_top_n` 个 |
| `regions` | `[]` | `selected` 模式下选择的国家/地区组 ID，例如 `["hongkong", "japan"]`；Web 页面会维护这个字段 |
| `per_region_top_n` | `10` | `selected` 模式下每个地区保留的 IP 数（1~50，Web 提供 10/20/30） |
| `top_n` | `10` | `all` 模式最终保留的 IP 数量（1~50） |
| `url` | `https://cf.xiu2.xyz/url` | CFST 的 `-url`。**建议换成自建地址**，见第 9 节 |
| `cfcolo` | 空 | 高级自定义：只保留指定 Cloudflare 边缘地区，例如 `HKG,NRT,SIN`；设置后自动使用 HTTPing。Web 页面使用 `region_mode/regions`，不需要手填这个字段 |
| `candidate_file` | 空 | 自定义 IP 段文件；为空时用镜像内置的 `ip.txt` / `ipv6.txt`。相对路径以 `data/` 为基准，会自动筛出 IPv4 或 IPv6 行 |
| `timeout_minutes` | `90` | 单轮超时，超时会终止 CFST；`selected` 模式下每个地区各有一轮 |
| `cfst_args` | 见上 | 原样传给 CFST，常用参数见 [CFST 文档](https://github.com/XIU2/CloudflareSpeedTest#-%E8%BF%9B%E9%98%B6%E4%BD%BF%E7%94%A8) |
| `min_speed_mbs` | `0` | 二次过滤：低于该速度的 IP 不进入最终列表（0 表示不额外过滤） |
| `max_latency_ms` | `null` | 二次过滤：平均延迟上限 |
| `max_loss_rate` | `null` | 二次过滤：丢包率上限，0~1 |

`cfst_args` 默认值解释：

- `-n 100`：100 个延迟测速线程，NAS 上较稳妥；
- `-t 4`：每个 IP 测 4 次延迟；
- `-dn 10`：对延迟最低的 10 个候选做下载测速；
- `-dt 8`：单个 IP 最多测 8 秒下载；
- `-tl 300`：平均延迟超过 300ms 的不要；
- `-tlr 0.1`：丢包率超过 10% 的不要；
- `-p 10`：日志里打印前 10 行，最终结果仍以 CSV 为准。

默认**不设置** `-sl`（下载速度下限）：这样 CFST 只会对延迟最低的 `-dn` 个候选做下载测速，单轮耗时有上界。若设置 `-sl 1`，当测速地址异常、所有候选都低于 1 MB/s 时，CFST 会继续测更多候选，可能把一轮拖到很久；需要这个过滤时请同时保留 `-tl` 并关注 `timeout_minutes`。

> `selected` 模式下，应用会为每个地区自动使用 `-dn = per_region_top_n`，覆盖 `cfst_args` 里的 `-dn`，保证每个地区都有对应数量的下载测速候选。

### 6.3 存储

```json
"storage": { "retain_days": 30, "keep_runs": 0 }
```

- `retain_days`：历史目录按修改时间保留天数，`0` 表示不按时间删除；
- `keep_runs`：额外保证保留最近 N 轮，`0` 表示不限制。

### 6.4 Web

```json
"web": { "enabled": true, "host": "0.0.0.0", "port": 1515, "token": "" }
```

`token` 非空时，调用 `POST /api/scan` 必须带 `X-Token` 或 `?token=`。查看结果和下载文件不鉴权，建议只在内网使用，不要直接暴露公网。

也可用环境变量覆盖：`CFIP_WEB_TOKEN`、`CFIP_PORT`、`CFIP_SCAN_TIMES`（逗号分隔）、`CFIP_RUN_ON_START`。

### 6.5 通知（可选）

先把 `notify.enabled` 改为 `true`，再选择一种 `type`：

```json
"notify": {
  "enabled": true,
  "type": "telegram",
  "telegram": { "bot_token": "123456:ABC...", "chat_id": "123456789" },
  "webhook": { "url": "https://example.com/hook" },
  "pushplus": { "token": "xxxx" },
  "serverchan": { "sendkey": "SCTxxxx" }
}
```

- `telegram`：Bot Token + chat_id；
- `webhook`：向 URL POST `{"title": ..., "text": ...}`；
- `pushplus`：PushPlus Token；
- `serverchan`：Server 酱 SendKey。

推送内容是本轮 Top3、耗时和 DNS 结果；推送失败只写日志，不影响测速结果。

### 6.6 Cloudflare DNS 自动更新（可选）

```json
"dns": {
  "enabled": true,
  "provider": "cloudflare",
  "api_token": "",
  "api_token_env": "CF_API_TOKEN",
  "zone_id": "",
  "zone_name": "example.com",
  "record_name": "cf.example.com",
  "record_type": "A",
  "ttl": 60,
  "proxied": false,
  "count": 3,
  "dry_run": false
}
```

| 字段 | 说明 |
| --- | --- |
| `api_token` / `api_token_env` | 推荐留空 `api_token`，在 compose 中传 `CF_API_TOKEN`，避免把 Token 写进文件 |
| `zone_id` / `zone_name` | 二选一；填 `zone_name` 时会自动查询 Zone ID |
| `record_name` | 完整记录名，如 `cf.example.com` |
| `record_type` | `A` 或 `AAAA`；留空时按可用结果自动选择（双栈同时有结果时优先 `A`，需要写 IPv6 请显式填 `AAAA`） |
| `proxied` | **必须为 `false`（灰云）**，否则客户端连的是 Cloudflare 边缘，而非你优选的 IP，且 TTL 会被强制为自动 |
| `count` | 写入 Top N 条记录（1~10） |
| `dry_run` | 只打印计划，不真正修改 |

Token 权限：目标 Zone 的 **DNS:Edit**；如果需要用 `zone_name` 自动找 Zone，再加 **Zone:Read**。

DNS 更新发生在测速成功之后；如果本轮没有可用 IP，会跳过而不是清空现有记录。

---

## 7. 输出文件

所有内容都在 `data/`：

```
data/
├── config.json
├── latest/
│   ├── best.txt              # IPv4+IPv6 全部优选 IP，每行一个
│   ├── best-ipv4.txt
│   ├── best-ipv6.txt
│   ├── result-ipv4.csv       # CFST 原始 CSV（含候选 IP、延迟、丢包、速度）
│   ├── result-ipv6.csv
│   ├── cfst-ipv4.log         # 原始测速日志
│   ├── cfst-ipv6.log
│   └── latest.json           # 结构化结果，供脚本/接口读取
├── history/
│   └── 20261207-041500/
│       ├── ipv4/{ip.txt,result.csv,cfst.log}
│       ├── ipv6/{ipv6.txt,result.csv,cfst.log}
│       └── summary.json
└── logs/app.log
```

`best.txt` 每行一个 IP，适合：

- 手动填进代理客户端/路由器；
- 作为 hosts 或 DNS 的上游数据；
- 被你自己的脚本继续处理。

> CFST 的 CSV 里会保留所有通过延迟/丢包过滤的候选，其中未参与下载测速的行速度是 `0.00`。本项目在生成 `best-*.txt` 时会优先选择**有下载速度**的 IP，并按速度降序排列；没有下载结果时才退回按延迟排序。

---

## 8. Web 控制台与 API

打开 `http://NAS_IP:1515`：

- 顶部显示运行状态、下次定时时间、上次结果；
- 「立即测速」把任务加入串行队列；「停止测速」终止当前扫描；
- 「设置」里可以选全部/指定地区、保留 10/20/30 个、IPv4/IPv6，以及定时扫描；
- 页面末尾有「运行日志」面板，点击「显示日志」后展开并滚动到日志，实时显示 CFST 输出；
- 每轮 IPv4/IPv6 分开展示，多地区时按地区分组，支持复制/下载；
- 历史表保留最近 30 轮，每条记录可单独删除，标题右侧可全部删除。

> UI 不再提供 `latest.json` 按钮；文件仍在 `data/latest/latest.json`，API 仍可通过 `/api/latest` 获取，供脚本/集成使用。

> 删除历史记录会同时删除 `data/history/<run_id>/` 目录；「全部删除」会清空 `history/` 下的所有记录目录。当前 `data/latest/` 的最新结果不会自动清空，下一次测速会覆盖它。

API：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查 |
| GET | `/api/status` | 服务状态、下次运行时间、队列长度 |
| GET | `/api/latest` | 最新一轮结构化结果 |
| GET | `/api/history` | 最近历史 |
| GET | `/api/log` | 当前/最近一轮日志 |
| GET | `/api/settings` | 当前地区、数量、定时模式和时间 |
| POST | `/api/settings` | 保存地区/定时/IP 协议设置；有 Token 时需鉴权 |
| POST | `/api/scan` | 触发手动测速；有 Token 时需鉴权 |
| POST | `/api/scan/stop` | 停止当前测速；有 Token 时需鉴权 |
| POST | `/api/history/delete` | 删除一条历史（同时删目录）；有 Token 时需鉴权 |
| POST | `/api/history/clear` | 清空全部历史目录；有 Token 时需鉴权 |
| GET | `/files/<name>` | 下载 `latest/` 下的文件，加 `?download=1` 强制附件 |

示例：

```bash
curl -X POST http://NAS_IP:1515/api/scan -H "X-Token: change-me"
cat /volume1/docker/cfip/data/latest/best.txt
```

---

## 9. 关于测速地址（很重要）

CFST 默认地址是 `https://cf.xiu2.xyz/url`，作者也说明**不保证长期可用**。下载测速依赖这个地址返回足够大的响应体，因此：

- 如果结果大量 `0.00 MB/s`，先检查该 URL 是否可用、是否被运营商阻断、是否返回 403/重定向；
- 最稳妥是**自建测速地址**：把一个大文件放在你自己已接入 Cloudflare 的域名下（橙云），例如 `https://speed.example.com/100mb.bin`，然后把 `scan.url` 改成它；
- 文件大小按你的带宽估算：`带宽(Mbps) / 8 × -dt 秒`，再留 2~3 倍余量。例如 500Mbps、8 秒，建议 300MB 以上；
- 测速地址必须经过 Cloudflare 代理，否则测到的是源站/CDN，不是 CF 边缘 IP；
- 可以先用浏览器或 `curl -I` 确认返回 200/206。

对家庭宽带来说，测速会消耗真实流量。请按套餐余量调整 `-dn`、`-dt` 和运行频率。

---

## 10. 中国移动等家用宽带的调参建议

默认参数偏保守，适合先在 NAS 上跑通。实际使用可参考：

1. **先跑 2~3 天**，观察 `best-ipv4.txt` 是否稳定，再决定是否每天跑。
2. 结果为空或很少：
   - 放宽延迟：`-tl 500`；
   - 放宽丢包：`-tlr 0.2`；
   - 去掉下载下限：确保 `cfst_args` 里没有 `-sl`；
   - 增加下载候选：`-dn 20`。
3. 结果波动大：保留 Top 5~10，而不是只用一个 IP；在客户端里配置多个，或让 DNS 写入 3~5 条。
4. NAS 性能弱/网络忙：降低 `-n` 到 `50`；把 `-dt` 降到 `5`。
5. 家宽有原生 IPv6：尝试 `ip_version: "both"`。IPv6 下载测速地址同样要可访问。
6. 443 端口被 QoS：可以试 `-tp 2053`，同时确保 `url` 支持对应端口；否则保持 443。
7. **不要在代理环境里测速**。容器会移除 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY` 环境变量，但如果 NAS 上有 TUN/透明代理或路由器级代理，仍会影响结果。请给 NAS/Docker 测速流量安排直连。
8. 定时时间建议放在凌晨或低峰，例如 `04:15`；避免与 NAS 备份、下载任务重叠。

> 同一运营商不同省份、不同小区、甚至不同时段的出口路由都可能不同，所以「别人测出来的神 IP」不一定适合你。每天在本机实测才是这个项目的核心价值。

### 10.1 按国家/地区筛选与每地区数量

Web 页面顶部有「设置」区域：

- **全部地区**：不限制 Cloudflare 边缘地区，只保留总数 N 个 IP；
- **指定地区**：勾选一个或多个国家/地区，每个选中的地区单独扫描一轮，各保留 N 个 IP；
- **每个地区保留**：可选 10 / 20 / 30 个。

例如选择香港、日本、新加坡，N=10：

```text
香港 HKG      扫描一轮 → 保留 10 个
日本 NRT/KIX  扫描一轮 → 保留 10 个
新加坡 SIN    扫描一轮 → 保留 10 个
最终展示 30 个
```

结果区会按地区分组显示，每组有独立的表格、下载链接和复制按钮，同时也会生成：

- `best-ipv4-hongkong.txt`
- `best-ipv4-japan.txt`
- `best-ipv4-singapore.txt`
- 合并后的 `best-ipv4.txt` / `best.txt`

注意：`selected` 模式下耗时约等于「地区数量 × 单轮测速时间」。以单轮约 4 分钟估算：

| 地区数 | 每地区 10 个 | 每地区 30 个 |
| --- | --- | --- |
| 2 个 | 约 8~10 分钟 | 约 12~16 分钟 |
| 3 个 | 约 12~15 分钟 | 约 20~25 分钟 |
| 5 个 | 约 20~25 分钟 | 约 35~45 分钟 |

地区码是 **Cloudflare 边缘机房**（IATA），不是 IP 注册地。你看到 HKG，说明当前网络访问这些 IP 时被调度到了香港边缘，这是正常结果。`selected` 模式下每个国家/地区会映射到一组常见 Cloudflare colo，例如：

| 地区 | 代码 | 地区 | 代码 |
| --- | --- | --- | --- |
| 香港 | `HKG` | 台湾 | `TPE`, `KHH` |
| 日本 | `NRT`, `KIX` | 韩国 | `ICN` |
| 新加坡 | `SIN` | 美国 | `LAX`, `SJC`, `SEA`, `SFO` 等 |
| 英国 | `LHR`, `MAN` | 德国 | `FRA`, `DUS` |
| 法国 | `CDG`, `MRS` | 荷兰 | `AMS` |

注意事项：

- 地区过滤是**限制候选**，不是保证更快；HKG 对中国移动通常延迟较低，但带宽不一定最高，建议 2~3 个地区实测对比。
- `selected` 模式使用 HTTPing，更接近网络扫描；建议把 `cfst_args` 里的 `-n` 降到 `30~50`，不要缩短定时周期。
- `selected` 模式会为每个地区自动设置 `-dn = per_region_top_n`，覆盖 `cfst_args` 里的 `-dn`。
- 如果你的地区不在预设列表里，仍可在 `data/config.json` 里使用高级字段 `cfcolo` 手动指定 IATA 代码；Web 保存地区设置时会清空 `cfcolo`，避免和界面配置冲突。

### 10.2 高级：直接配置 cfcolo

如果不想用 Web 的国家/地区分组，也可以直接写：

```json
"scan": {
  "cfcolo": "HKG,NRT,SIN",
  ...
}
```

设置后项目会自动加上 `-httping` 和 `-cfcolo HKG,NRT,SIN`，只保留匹配的边缘 IP。这个模式是单轮扫描，不会按地区分组，也不会做到每个地区 N 个；需要分组数量时请使用 Web 的「指定地区」。

---

## 11. 开发与测试

本地不依赖 Docker 也可以跑逻辑测试（使用假 CFST）：

```bash
python -m unittest discover -s tests -v
python -m compileall -q app
```

本地直接用真 CFST 调试（Linux/macOS）：

```bash
export CFIP_DATA_DIR=./data
export CFST_BIN=/path/to/cfst
export CFIP_CFST_DIR=/path/to/cfst-dir   # 含 ip.txt / ipv6.txt
python -m app.main
```

目录结构：

```
app/
├── main.py       # 服务、任务队列、调度器
├── config.py     # 配置加载/校验/环境变量覆盖
├── regions.py    # 国家/地区 -> Cloudflare IATA colo 映射
├── scanner.py    # 调用 CFST、采集日志、解析结果
├── storage.py    # CSV 解析、TopN 排序、latest/history 发布
├── web.py        # 标准库 HTTP 服务与 API
├── notify.py     # Telegram / Webhook / PushPlus / ServerChan
├── dnsupdate.py  # Cloudflare DNS 同步
└── static/index.html
tests/
├── fake_cfst.py
└── test_scanner.py
```

设计约束：

- 同一时刻只跑一个测速任务，避免 CPU/带宽争抢；
- 子进程输出实时写入历史目录，同时喂给网页日志；
- `latest/` 使用临时文件 + `os.replace` 原子替换，避免读到半个文件；
- 失败轮次也保留历史，方便排查；
- 所有网络请求均有超时。

---

## 12. 常见问题

**Q：测速结果全是 `0.00 MB/s`？**
A：优先换自建测速地址；用 `-debug` 参数加进 `cfst_args` 看具体原因；检查 URL 是否 403/重定向/被阻断；确认没有走代理。也可以先把 `-sl` 设为 `0` 排除过滤因素。

**Q：一轮跑了很久还没结束？**
A：CFST 需要遍历约 6000 个 `/24` 候选。默认 `-n 100 -t 4` 在多数 NAS 上几分钟完成；若网络丢包严重，连接超时会让耗时长。可降低 `-t` 或放宽 `-tl`，并关注 `timeout_minutes`。

**Q：Web 打不开？**
A：确认容器在运行：`docker compose ps`；`network_mode: host` 时直接访问 `NAS_IP:1515`；使用端口映射时确认 `ports` 和 `web.port` 一致；NAS 防火墙放行。

**Q：DNS 更新后客户端还是连到别的 IP？**
A：检查记录是否为灰云（`proxied: false`）、TTL 是否生效、本地 DNS 缓存；也要确认客户端没有使用自己的 DoH/代理。

**Q：能用 Cloudflare 代理（橙云）吗？**
A：不建议。橙云时客户端连接的是 Cloudflare 边缘，A 记录内容不会作为优选入口；而且本项目的目的就是直接使用优选 IP。`dns.proxied` 请保持 `false`。

**Q：IPv6 测不到？**
A：需要 NAS 和 Docker 都有原生 IPv6 出口。`network_mode: host` 通常比 bridge 更可靠；也可以先用宿主机 `curl -6 https://ifconfig.co` 验证。

**Q：构建失败 / 下载 CFST 超时？**
A：见 5.3 节，配置 `CFST_TARBALL_URL` 镜像地址，或在其他机器构建后导入镜像。

**Q：改了配置没生效？**
A：修改的是 `data/config.json`，改完执行 `docker compose restart`。Web Token 等环境变量在 compose 中修改后需 `docker compose up -d`。

**Q：NAS 休眠/关机时会执行吗？**
A：不会。定时任务依赖容器持续运行；NAS 休眠或关机期间错过的时间点不会补跑，恢复后会从下一次计划时间继续。

**Q：可以用 Windows Docker Desktop 吗？**
A：可以调试，但 `network_mode: host` 在 Docker Desktop 上不可用，请改用 `ports: ["1515:1515"]`，且测速结果不代表 NAS/路由器的真实出口。

---

## 13. 安全、合规与许可

- Web 控制台默认无鉴权，建议只在内网使用；需要远程访问时设置 `web.token` 并放在反向代理/VPN 后面。
- Cloudflare API Token 建议只给目标 Zone 的最小权限（DNS:Edit，必要时 Zone:Read），不要使用全局 Key。
- 测速是正常网络请求，但高频、大并发的 HTTPing 可能被运营商/CDN 视为扫描。保持默认保守参数，不要设置过高的 `-n`，也不要无节制地缩短周期。
- 请遵守 Cloudflare 服务条款及当地法律法规；本项目仅用于个人网络质量测试与自用解析优化，不提供任何代理/翻墙能力。
- 本项目以 **GPL-3.0** 发布（与上游 CFST 保持一致）。镜像内包含 CFST 二进制，其版权归 XIU2 及贡献者所有；源码见 <https://github.com/XIU2/CloudflareSpeedTest>。
- 感谢 XIU2 及所有 CFST 贡献者，也感谢上文列出的衍生项目提供的思路。

---

## 14. Roadmap

- [ ] 两阶段测速：每天快速复测上一轮 Top IP + 每周全量扫描（减少流量与耗时）
- [ ] 历史结果趋势图（延迟/速度变化）
- [ ] 按地区码筛选（HTTPing + `-cfcolo`）与多地区 Top N
- [ ] DNS 多记录/多域名目标
- [ ] 订阅格式输出（Clash/Mihomo/Surge）
- [ ] 测速前自动检测测速 URL 可用性并告警
