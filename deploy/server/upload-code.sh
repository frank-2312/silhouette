#!/usr/bin/env bash
# 本机执行（Git Bash）：把代码同步到服务器 /opt/silhouette 并重装依赖。
#   bash deploy/server/upload-code.sh           # 真传
#   bash deploy/server/upload-code.sh --check   # 只做本地检查，不联网
#
# 和 push.sh 的分工：
#   upload-code.sh  传代码 + pip install -e .
#   push.sh         传配置 + 重启服务 + 验收
# 第一次部署先 upload-code，再 push；以后改代码只需 upload-code。
set -euo pipefail

HOST="${SILHOUETTE_HOST:?请先设置 SILHOUETTE_HOST=root@<服务器IP>}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
STAGE=/tmp/sil-src
INDEX="${PIP_INDEX_URL:-https://mirrors.aliyun.com/pypi/simple/}"

say() { printf '\n\033[36m== %s\033[0m\n' "$*"; }
ok()  { printf '\033[32m  OK  \033[0m %s\n' "$*"; }
die() { printf '\033[31m  FAIL\033[0m %s\n' "$*" >&2; exit 1; }

CHECK_ONLY=0
[ "${1:-}" = "--check" ] && CHECK_ONLY=1

say "1. 本地检查"
[ -f "$ROOT/pyproject.toml" ] || die "找不到 $ROOT/pyproject.toml"
[ -f "$ROOT/silhouette/__main__.py" ] || die "找不到 silhouette/__main__.py"
[ -f "$ROOT/silhouette/templates/SOUL.md" ] || die "模板文件缺失（打包会漏 SOUL.md）"
grep -q "packages = \[\"silhouette\"\]" "$ROOT/pyproject.toml" || die "pyproject 里没有 hatch 打包配置"
ok "源码完整"

# 模板必须在包内，否则服务器上第一次启动会没有 SOUL/USER/AGENTS
MISSING=$(cd "$ROOT" && ls silhouette/templates/*.md 2>/dev/null | wc -l)
[ "$MISSING" -ge 3 ] || die "silhouette/templates 下模板不足 3 个"
ok "模板 $MISSING 个"

if [ "$CHECK_ONLY" = "1" ]; then
    say "只检查，不上传"
    tar czf /dev/null -C "$ROOT" \
        --exclude='.venv' --exclude='__pycache__' --exclude='.pytest_cache' \
        --exclude='.ruff_cache' --exclude='.workbuddy' --exclude='_legacy' \
        --exclude='.tmp' --exclude='*.db' --exclude='*.pyc' . \
        && ok "本地打包通过"
    exit 0
fi

say "2. 上传到 $HOST:$STAGE"
tar czf - -C "$ROOT" \
    --exclude='.venv' --exclude='__pycache__' --exclude='.pytest_cache' \
    --exclude='.ruff_cache' --exclude='.workbuddy' --exclude='_legacy' \
    --exclude='.tmp' --exclude='*.db' --exclude='*.db-wal' --exclude='*.db-shm' \
    --exclude='*.pyc' . \
  | ssh -o BatchMode=yes "$HOST" "rm -rf $STAGE && mkdir -p $STAGE && tar xzf - -C $STAGE" \
  || die "上传失败（检查 SSH 密钥 / 磁盘空间）"
ok "已解包到 $STAGE"

say "3. 服务器上落位并重装"
ssh -o BatchMode=yes "$HOST" bash -s -- "$STAGE" "$INDEX" <<'REMOTE' || die "服务器端安装失败"
set -euo pipefail
STAGE="$1"
INDEX="$2"

id silhouette >/dev/null 2>&1 || { echo "用户 silhouette 不存在：先 sudo useradd -m -s /bin/bash silhouette"; exit 1; }

PY=""
for cand in python3.12 python3.11 python3; do
    if command -v "$cand" >/dev/null 2>&1; then
        ver=$("$cand" -c 'import sys; print("%d.%d" % sys.version_info[:2])')
        case "$ver" in
            3.1[1-9]|3.[2-9]*) PY="$cand"; break ;;
        esac
    fi
done
[ -n "$PY" ] || { echo "没有 3.11+ 的 python3：apt install -y python3.12 python3.12-venv"; exit 1; }
echo "  使用 $PY ($($PY -V 2>&1))"

# 整个包目录换掉，避免删掉的文件（比如已废弃的模块）留在服务器上
rm -rf /opt/silhouette/silhouette /opt/silhouette/tests /opt/silhouette/_legacy
cp -a "$STAGE/." /opt/silhouette/
chown -R silhouette:silhouette /opt/silhouette

if [ ! -x /opt/silhouette/.venv/bin/python ]; then
    sudo -u silhouette "$PY" -m venv /opt/silhouette/.venv
    echo "  建了 .venv"
fi

PIP_ARGS=(-q)
[ -n "$INDEX" ] && PIP_ARGS+=(-i "$INDEX")
sudo -u silhouette /opt/silhouette/.venv/bin/pip install "${PIP_ARGS[@]}" -U pip
sudo -u silhouette /opt/silhouette/.venv/bin/pip install "${PIP_ARGS[@]}" -e /opt/silhouette
sudo -u silhouette /opt/silhouette/.venv/bin/python -c 'import silhouette; print("  silhouette", silhouette.__version__)'

rm -rf "$STAGE"
REMOTE
ok "代码已就位，依赖已安装"

printf '\n下一步：bash deploy/server/push.sh（配置 + 重启 + 验收）\n'
