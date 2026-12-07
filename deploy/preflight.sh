#!/usr/bin/env bash
# 服务器环境自检：上服务器后第一件事就跑它
#   bash preflight.sh
# 只读，不改任何东西。每项给 OK / WARN / FAIL，最后给结论。

set -uo pipefail

ok=0; warn=0; fail=0
c_g=$'\033[32m'; c_y=$'\033[33m'; c_r=$'\033[31m'; c_d=$'\033[2m'; c_0=$'\033[0m'

pass() { printf '%s  OK  %s %s\n' "$c_g" "$c_0" "$1"; ok=$((ok+1)); }
note() { printf '%s WARN %s %s\n' "$c_y" "$c_0" "$1"; warn=$((warn+1)); }
bad()  { printf '%s FAIL %s %s\n' "$c_r" "$c_0" "$1"; fail=$((fail+1)); }
dim()  { printf '%s       %s%s\n' "$c_d" "$1" "$c_0"; }

echo "========== silhouette / NapCat 部署自检 =========="

# 1. 系统
if [ -r /etc/os-release ]; then
  . /etc/os-release
  case "${ID:-}" in
    ubuntu|debian) pass "系统：${PRETTY_NAME:-$ID}" ;;
    *) note "系统：${PRETTY_NAME:-$ID}（脚本以 Ubuntu/Debian 为准，其它发行版要自己换包名）" ;;
  esac
else
  note "读不到 /etc/os-release，确认是 Linux"
fi
[ "$(uname -m)" = "x86_64" ] && pass "架构：x86_64" || note "架构：$(uname -m)（NapCat 镜像对 arm64 支持，但本文档按 x86_64 写）"

# 2. 内存
mem_mb=$(awk '/MemTotal/ {printf "%d", $2/1024}' /proc/meminfo)
if [ "$mem_mb" -ge 3800 ]; then pass "内存：${mem_mb} MB"
elif [ "$mem_mb" -ge 1900 ]; then note "内存：${mem_mb} MB —— 能跑但很紧，建议加到 4GB 或至少开 2GB swap"
else bad "内存：${mem_mb} MB —— 不够，NapCat 容器 idle 就要 ~530MB"; fi

swap_mb=$(awk '/SwapTotal/ {printf "%d", $2/1024}' /proc/meminfo)
[ "$swap_mb" -gt 0 ] && dim "swap：${swap_mb} MB" || note "没有 swap，2C2G 机器强烈建议开 2GB"

# 3. 磁盘
disk_gb=$(df -BG --output=avail / 2>/dev/null | tail -1 | tr -dc '0-9')
if [ -n "$disk_gb" ] && [ "$disk_gb" -ge 15 ]; then pass "根分区可用：${disk_gb} GB"
elif [ -n "$disk_gb" ]; then note "根分区可用：${disk_gb} GB —— 建议 ≥20GB（镜像 2.12GB + QQ 缓存）"
else note "读不到磁盘剩余空间"; fi

# 4. CPU
cpu=$(nproc)
[ "$cpu" -ge 2 ] && pass "CPU：${cpu} 核" || note "CPU：${cpu} 核，勉强"

# 5. Python
if command -v python3 >/dev/null 2>&1; then
  pyv=$(python3 -V 2>&1 | awk '{print $2}')
  case "$pyv" in
    3.1[1-9]*|3.[2-9][0-9]*) pass "python3：$pyv" ;;
    *) bad "python3：$pyv —— 需要 3.11+，装 python3.12" ;;
  esac
else
  bad "没有 python3"
fi
if python3 -c "import venv" >/dev/null 2>&1; then pass "venv 模块可用"; else bad "缺 venv：apt install python3-venv（或 python3.12-venv）"; fi

# 6. Docker
if command -v docker >/dev/null 2>&1; then
  pass "docker：$(docker --version 2>&1 | cut -d, -f1)"
  if docker info >/dev/null 2>&1; then pass "docker daemon 在跑"
  else bad "docker 装上了但 daemon 没起：systemctl enable --now docker（或当前用户不在 docker 组）"; fi
  if docker compose version >/dev/null 2>&1; then pass "docker compose v2 可用"
  else bad "缺 compose v2：apt install docker-compose-v2"; fi
else
  note "没装 docker（按文档第 2 步装）"
fi

# 7. 时区
tz=$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null)
if [ "$tz" = "Asia/Shanghai" ]; then pass "时区：Asia/Shanghai"
else note "时区：${tz:-未知} —— 代码内部按东八区算，但日志时间会对不上，建议 timedatectl set-timezone Asia/Shanghai"; fi

# 8. 端口占用
for p in 3000 3001 6099; do
  if ss -ltn 2>/dev/null | awk '{print $4}' | grep -q ":$p\$"; then
    note "端口 $p 已被占用（是不是已经起过服务了？）"
  else
    dim "端口 $p 空闲"
  fi
done

# 9. 网络出口（拉镜像、调模型都要）
if curl -s -m 8 -o /dev/null -w '' https://dashscope.aliyuncs.com 2>/dev/null; then
  pass "能访问 dashscope.aliyuncs.com"
else
  note "访问 dashscope 失败 —— 检查网络/代理，或换 baseUrl"
fi

echo "--------------------------------------------------"
printf '结果：%sOK %d%s / %sWARN %d%s / %sFAIL %d%s\n' \
  "$c_g" "$ok" "$c_0" "$c_y" "$warn" "$c_0" "$c_r" "$fail" "$c_0"
if [ "$fail" -gt 0 ]; then
  echo "先把 FAIL 项解决，再往下走。"
  exit 1
fi
echo "没有 FAIL，可以按 deploy/README.md 往下做了（WARN 项自己权衡）。"
