# Changelog

## v0.2.0 — 2026-12-09

- 恢复「按国家/地区多选」：每个选中地区单独扫描一轮，各保留 10/20/30 个。
- 地区映射使用 Cloudflare 边缘机场码（IATA），例如美国 `LAX,SJC,SEA,SFO...`、日本 `NRT,KIX`。
- 某地区不足 N 个时直接输出实际数量；全部地区模式按速度+延迟综合取前 N 个。
- 结果按地区分组展示，并生成 `best-<版本>-<地区>.txt`。
- 页面右上角版本号新增更新检测：打开/刷新页面时查询 GitHub Release，有新版本显示红点，悬停显示版本号。
- 新增 `/api/version` 接口。

## v0.1.9 — 2026-12-09

- 延迟/下载测速地址改为默认 `https://cf.xiu2.xyz/url`，实测可用。
- Web 设置中重新显示两个地址输入框，旁边配「默认」按钮，改错可一键恢复。
- 延迟上限默认值从 300ms 放宽到 1000ms，避免高延迟地址全部被过滤。
- 地址留空或格式非法时自动回退默认值。

## v0.1.8 — 2026-12-09

- 测速拆成两阶段：先用 `generate_204` 做延迟扫描，再对选出的 IP 用 Cloudflare 测速接口做下载测速。
- 延迟/下载地址固定，不再在 Web 显示，避免误改。
- 端口改为下拉选择，仅支持 CF 常用 HTTPS 端口：443 / 2053 / 2083 / 2087 / 2096 / 8443。
- 延迟上限、丢包上限、最低速度留空时自动回落默认值（300ms / 10% / 0.5 MB/s）。
- 新增 `latency_url` / `download_url` 配置项，旧 `url` 自动清理。
- 阶段一候选文件改为按运行目录生成，避免两阶段互相覆盖。

## v0.1.7 — 2026-12-09

- 默认延迟模式改为 HTTPing，能获取地区码，更接近真实访问体验。
- Web 设置新增：延迟模式（HTTPing/TCPing）、端口、延迟上限、丢包上限、延迟线程、延迟次数。
- Web 设置新增下载参数：最低速度（默认 0.5 MB/s）、下载测速时长、测速地址。
- 移除 `cfst_args`，改为由设置项自动生成 CFST 参数。
- 最低速度作为最终 IP 筛选条件，低于该值的 IP 不进入结果。
- 旧配置自动迁移：保留 top_n/ip_version，补全新字段默认值。

## v0.1.6 — 2026-12-09

- 精简为「入口 IP 优选」：移除按国家/地区多选和「每地区 Top N」。
- 设置里只保留「保留数量 10/20/30」，应用自动把 `-dn` 设为同样数量。
- 结果表保留「地区」列仅作信息展示，不再做地区过滤。
- 旧配置中的 `region_mode` / `regions` / `per_region_top_n` / `cfcolo` 自动清理。
- 移除 `app/regions.py` 和国旗图片资源。

## v0.1.5 — 2026-12-09

- 容器启动默认不再自动测速；旧配置自动迁移为 `run_on_start=false`。
- Web 新增「停止测速」按钮和 `POST /api/scan/stop`，可终止当前 CFST 并清理本轮临时目录。
- 设置面板标题改为「设置」。
- 新增 IP 协议设置：IPv4（默认）/ IPv4+IPv6 / 仅 IPv6。
- 运行日志移到页面末尾，点击「显示日志」展开并滚动到日志。
- 移除顶部 `latest.json` 按钮；文件和 `/api/latest` 接口仍保留。
- 修复无结果时的红色提示。

## v0.1.4 — 2026-12-09

- Web 页面新增定时扫描设置：启用/关闭、每天固定时间、固定间隔（1~168 小时）。
- 修改定时设置后调度器立即重新计算下次运行时间，不需要重启容器。
- 地区选择改为国旗图标 + 英文缩写，区域列表高度明显缩小。
- 历史记录新增单条删除按钮和全部删除按钮；删除时同步删除 `data/history/` 下对应目录。
- 新增 `/api/history/delete`、`/api/history/clear` 接口。
- 修复无测速结果时出现红色「暂无测速结果」提示的问题。

## v0.1.3 — 2026-12-09

- Web 页面新增「测速地区」设置：全部地区 / 指定地区多选。
- 指定地区模式下，每个选中的国家/地区单独扫描一轮，各保留 10/20/30 个 IP。
- 新增国家/地区到 Cloudflare IATA colo 的映射（香港、日本、新加坡、美国等）。
- 结果按地区分组展示，支持按地区下载/复制。
- 新增 `/api/settings`，Web 设置会写回 `data/config.json`。
- 全部地区模式仍是一次扫描，保留总数 N 个 IP。

## v0.1.2 — 2026-12-09

- 新增 `scan.cfcolo` 配置，可按 Cloudflare 边缘地区（如 HKG、NRT、SIN、LAX）筛选 IP。
- 设置 `cfcolo` 后自动启用 HTTPing 和 `-cfcolo` 参数。
- Web 状态区显示当前地区过滤配置。
- README 增加地区码说明和调参建议。

## v0.1.1 — 2026-12-09

- 新增每周上游 CFST 版本检查工作流，发现新版本时自动创建 PR。
- 新增 `CFST_VERSION` 文件作为 CI 构建的版本来源。
- Docker 工作流支持 `pull_request` 构建验证（不推送镜像）。
- Release 附件增加 `CFST_VERSION`，发布说明显示对应 CFST 引擎版本。
- Docker Hub 仓库就绪后，版本标签会自动同步；Docker Hub 发布失败不再阻塞 GHCR 和 Release。

## v0.1.0 — 2026-12-09

首个可用版本。

### 新增

- Docker 多架构镜像：`linux/amd64`、`linux/arm64`、`linux/arm/v7`。
- 基于 CloudflareSpeedTest v2.3.5 的每日定时测速，默认 `04:15`（`Asia/Shanghai`）。
- 支持 IPv4 / IPv6 / 双栈，结果按下载速度、延迟、丢包率排序。
- 结果持久化：`data/latest/`、`data/history/<run_id>/`、`best.txt`、`best-ipv4.txt`、`best-ipv6.txt`、`latest.json`。
- 轻量 Web 控制台：运行状态、下次倒计时、最新 Top IP、历史记录、实时日志、复制/下载。
- 可选 Cloudflare DNS 自动更新（A/AAAA，支持 dry-run）。
- 可选 Telegram / Webhook / PushPlus / ServerChan 通知。
- 任务串行执行、超时终止、自动清理历史、代理环境变量隔离。
- GitHub Actions 自动构建 GHCR / Docker Hub 带版本号镜像，并创建 GitHub Release。

### 镜像标签

以本版本为例：

- `ghcr.io/bobvane/cfspeedtest:v0.1.0`
- `ghcr.io/bobvane/cfspeedtest:0.1.0`
- `ghcr.io/bobvane/cfspeedtest:0.1`
- `ghcr.io/bobvane/cfspeedtest:latest`
- `ghcr.io/bobvane/cfspeedtest:stable`
- `ghcr.io/bobvane/cfspeedtest:sha-<commit>`

配置 Docker Hub Secrets 后，`<DOCKERHUB_USERNAME>/cfspeedtest` 会同步相同标签。

### 默认端口

- Web 控制台默认端口：`1515`。
