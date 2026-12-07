# syntax=docker/dockerfile:1.7

# ---------------------------------------------------------------------------
# 阶段 1：下载并解压官方 CloudflareSpeedTest 二进制（固定版本，可复现）
# ---------------------------------------------------------------------------
FROM alpine:3.20 AS cfst

ARG TARGETARCH
ARG TARGETVARIANT
ARG CFST_VERSION=2.3.5
# 国内 NAS 构建时可以换成 GitHub 加速地址，例如：
#   https://ghfast.top/https://github.com/XIU2/CloudflareSpeedTest/releases/download/v2.3.5/cfst_linux_amd64.tar.gz
ARG CFST_TARBALL_URL=""

RUN apk add --no-cache ca-certificates curl tar \
    && set -eux; \
    arch="${TARGETARCH:-amd64}"; \
    case "$arch" in \
      amd64) cfst_arch="amd64" ;; \
      arm64) cfst_arch="arm64" ;; \
      386)   cfst_arch="386" ;; \
      arm)   case "${TARGETVARIANT:-v7}" in \
               v5) cfst_arch="armv5" ;; \
               v6) cfst_arch="armv6" ;; \
               *)  cfst_arch="armv7" ;; \
             esac ;; \
      *) echo "不支持的架构：$arch"; exit 1 ;; \
    esac; \
    url="${CFST_TARBALL_URL:-https://github.com/XIU2/CloudflareSpeedTest/releases/download/v${CFST_VERSION}/cfst_linux_${cfst_arch}.tar.gz}"; \
    echo "下载 CFST v${CFST_VERSION}: $url"; \
    curl -fsSL --retry 3 --retry-delay 2 -o /tmp/cfst.tar.gz "$url"; \
    mkdir -p /tmp/cfst /out; \
    tar -xzf /tmp/cfst.tar.gz -C /tmp/cfst; \
    src_dir="/tmp/cfst/cfst_linux_${cfst_arch}"; \
    test -f "$src_dir/cfst"; \
    cp "$src_dir/cfst" /out/cfst; \
    cp "$src_dir/ip.txt" /out/ip.txt; \
    cp "$src_dir/ipv6.txt" /out/ipv6.txt; \
    chmod 0755 /out/cfst; \
    echo "CFST 文件已准备："; ls -l /out

# ---------------------------------------------------------------------------
# 阶段 2：运行镜像（Python 标准库，无第三方依赖）
# ---------------------------------------------------------------------------
FROM python:3.12-alpine

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Shanghai \
    CFIP_DATA_DIR=/data \
    PATH="/app/bin:$PATH"

RUN apk add --no-cache ca-certificates tzdata su-exec \
    && mkdir -p /app/bin /app/cfst /data

WORKDIR /app
COPY app/ /app/app/
COPY config.default.json /app/config.default.json
COPY LICENSE /app/LICENSE
COPY --from=cfst /out/cfst /app/bin/cfst
COPY --from=cfst /out/ip.txt /out/ipv6.txt /app/cfst/
COPY entrypoint.sh /entrypoint.sh
RUN chmod 0755 /entrypoint.sh /app/bin/cfst \
    && python -m compileall -q /app/app

EXPOSE 1515

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
  CMD sh -c 'wget -qO- "http://127.0.0.1:${CFIP_PORT:-1515}/api/health" >/dev/null || exit 1'

ENTRYPOINT ["/entrypoint.sh"]
