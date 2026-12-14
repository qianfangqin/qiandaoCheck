#!/usr/bin/env bash
# 通过 mihomo 拉取订阅、启动本地代理并开启外部控制 API，供 monitor.py 按节点轮换访问目标站点。
# 环境变量:
#   PROXY_SUBSCRIPTION_URL  订阅链接（未设置则跳过代理）；多条用换行或 | 分隔
#   PROXY_TEST_URL          代理自身健康检查地址，默认 https://www.google.com/generate_204
#   PROXY_REQUIRED          true 时代理启动失败直接退出 1
#   PROXY_PORT              本地 mixed-port，默认 7890
#   PROXY_API_PORT          外部控制 API 端口，默认 9090
#   PROXY_API_SECRET        外部控制 API 密钥，默认每次随机生成
#   PROXY_GROUP             供脚本切换节点的 select 组名（ASCII），默认 MONITOR
#   MIHOMO_VERSION          mihomo 版本，默认 v1.19.27
# 写入 GITHUB_ENV:
#   MONITOR_PROXY_URL, MONITOR_PROXY_API_URL, MONITOR_PROXY_API_SECRET, MONITOR_PROXY_GROUP

set -euo pipefail

if [[ -z "${PROXY_SUBSCRIPTION_URL:-}" ]]; then
	echo "[INFO] PROXY_SUBSCRIPTION_URL not set, skip proxy setup (will use direct connection)"
	exit 0
fi

PROXY_DIR="${RUNNER_TEMP:-/tmp}/site-monitor-proxy"
PROXY_PORT="${PROXY_PORT:-7890}"
PROXY_API_PORT="${PROXY_API_PORT:-9090}"
PROXY_GROUP="${PROXY_GROUP:-MONITOR}"
PROXY_TEST_URL="${PROXY_TEST_URL:-https://www.google.com/generate_204}"
MIHOMO_VERSION="${MIHOMO_VERSION:-v1.19.27}"
PROXY_REQUIRED="${PROXY_REQUIRED:-false}"

if [[ -z "${PROXY_API_SECRET:-}" ]]; then
	PROXY_API_SECRET="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
fi
if [[ -n "${GITHUB_ACTIONS:-}" ]]; then
	echo "::add-mask::${PROXY_API_SECRET}"
fi

fail_or_skip() {
	if [[ "${PROXY_REQUIRED}" == "true" ]]; then
		exit 1
	fi
	exit 0
}

stop_mihomo() {
	if [[ -f mihomo.pid ]]; then
		kill "$(cat mihomo.pid)" 2>/dev/null || true
	fi
}

mkdir -p "${PROXY_DIR}"
cd "${PROXY_DIR}"

# 支持多条订阅：按换行或 | 拆分，每条生成一个 provider
PROVIDER_BLOCK=""
PROVIDER_NAMES=""
index=0
while IFS= read -r url; do
	url="$(printf '%s' "${url}" | tr -d '\r' | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
	[[ -z "${url}" ]] && continue
	index=$((index + 1))
	name="subscription${index}"
	PROVIDER_NAMES+="      - ${name}"$'\n'
	PROVIDER_BLOCK+="  ${name}:"$'\n'
	PROVIDER_BLOCK+="    type: http"$'\n'
	PROVIDER_BLOCK+="    url: \"${url}\""$'\n'
	PROVIDER_BLOCK+="    interval: 3600"$'\n'
	PROVIDER_BLOCK+="    path: ./${name}.yaml"$'\n'
	PROVIDER_BLOCK+="    health-check:"$'\n'
	PROVIDER_BLOCK+="      enable: true"$'\n'
	PROVIDER_BLOCK+="      interval: 300"$'\n'
	PROVIDER_BLOCK+="      lazy: false"$'\n'
	PROVIDER_BLOCK+="      url: https://www.gstatic.com/generate_204"$'\n'
done <<< "$(printf '%s' "${PROXY_SUBSCRIPTION_URL}" | tr '|' '\n')"

if [[ "${index}" -eq 0 ]]; then
	echo "[WARN] PROXY_SUBSCRIPTION_URL contains no usable URL, skip proxy setup"
	fail_or_skip
fi
echo "[INFO] ${index} subscription(s) configured"

cat > config.yaml <<EOF
mixed-port: ${PROXY_PORT}
allow-lan: false
ipv6: false
mode: rule
log-level: warning
unified-delay: true
external-controller: 127.0.0.1:${PROXY_API_PORT}
secret: "${PROXY_API_SECRET}"

proxy-providers:
${PROVIDER_BLOCK}
proxy-groups:
  - name: AUTO
    type: url-test
    url: "${PROXY_TEST_URL}"
    interval: 300
    tolerance: 150
    lazy: false
    use:
${PROVIDER_NAMES}
  - name: ${PROXY_GROUP}
    type: select
    proxies:
      - AUTO
    use:
${PROVIDER_NAMES}
rules:
  - MATCH,${PROXY_GROUP}
EOF

echo "[INFO] Downloading mihomo ${MIHOMO_VERSION}..."
ARCHIVE="mihomo-linux-amd64-${MIHOMO_VERSION}.gz"
if ! curl --retry 3 --retry-delay 5 --retry-all-errors -fsSL -o "${ARCHIVE}" \
	"https://github.com/MetaCubeX/mihomo/releases/download/${MIHOMO_VERSION}/${ARCHIVE}"; then
	echo "[WARN] Failed to download mihomo ${MIHOMO_VERSION}"
	fail_or_skip
fi
gunzip -f "${ARCHIVE}"
chmod +x "mihomo-linux-amd64-${MIHOMO_VERSION}"
MIHOMO_BIN="${PROXY_DIR}/mihomo-linux-amd64-${MIHOMO_VERSION}"

echo "[INFO] Starting mihomo on 127.0.0.1:${PROXY_PORT} (API 127.0.0.1:${PROXY_API_PORT})..."
nohup "${MIHOMO_BIN}" -d "${PROXY_DIR}" -f config.yaml > mihomo.log 2>&1 &
echo $! > mihomo.pid

PROXY_URL="http://127.0.0.1:${PROXY_PORT}"
API_URL="http://127.0.0.1:${PROXY_API_PORT}"
READY=false
for attempt in $(seq 1 45); do
	if curl -fsS -x "${PROXY_URL}" --max-time 20 "${PROXY_TEST_URL}" -o /dev/null 2>/dev/null; then
		READY=true
		break
	fi
	echo "[INFO] Waiting for proxy health check (${attempt}/45)..."
	sleep 2
done

if [[ "${READY}" != "true" ]]; then
	echo "[FAILED] Proxy health check failed for ${PROXY_TEST_URL}"
	tail -n 30 mihomo.log || true
	stop_mihomo
	fail_or_skip
fi

GROUP_JSON="$(curl -fsS --max-time 10 -H "Authorization: Bearer ${PROXY_API_SECRET}" \
	"${API_URL}/proxies/${PROXY_GROUP}" 2>/dev/null || true)"
if [[ -z "${GROUP_JSON}" ]]; then
	echo "[FAILED] mihomo API is not reachable at ${API_URL} or group ${PROXY_GROUP} is missing"
	tail -n 30 mihomo.log || true
	stop_mihomo
	fail_or_skip
fi
NODE_COUNT="$(printf '%s' "${GROUP_JSON}" \
	| python3 -c 'import json, sys; print(len(json.load(sys.stdin).get("all", [])))' 2>/dev/null || echo "?")"

echo "[SUCCESS] Proxy is ready: ${PROXY_URL}, API: ${API_URL}, group ${PROXY_GROUP} has ${NODE_COUNT} member(s)"
if [[ -n "${GITHUB_ENV:-}" ]]; then
	{
		echo "MONITOR_PROXY_URL=${PROXY_URL}"
		echo "MONITOR_PROXY_API_URL=${API_URL}"
		echo "MONITOR_PROXY_API_SECRET=${PROXY_API_SECRET}"
		echo "MONITOR_PROXY_GROUP=${PROXY_GROUP}"
	} >> "${GITHUB_ENV}"
fi
