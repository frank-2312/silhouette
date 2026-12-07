#!/usr/bin/env bash
# 在服务器上以 root 执行：把 /tmp/sil-deploy/ 里的配置落到最终位置并重启。
# 不要手动改这里的路径，push.sh 会先把文件传到 STAGE。
set -euo pipefail

STAGE=/tmp/sil-deploy
SIL_HOME=/home/silhouette
NAPCAT=/opt/napcat

say()  { printf '\n\033[36m== %s\033[0m\n' "$*"; }
ok()   { printf '\033[32m  OK  \033[0m %s\n' "$*"; }
warn() { printf '\033[33m  WARN\033[0m %s\n' "$*"; }
die()  { printf '\033[31m  FAIL\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = "0" ] || die "要用 root 跑"

say "0. 预检"
for f in config.json napcat.env silhouette.env docker-compose.yml; do
    [ -f "$STAGE/$f" ] || die "缺少 $STAGE/$f（push.sh 应该先传上来）"
done
ok "四个文件都在 $STAGE"
if grep -q '__OWNER_QQ__' "$STAGE/config.json"; then
    die "config.json 里还有 __OWNER_QQ__ 占位符，别传"
fi
python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$STAGE/config.json" \
    || die "config.json 不是合法 JSON"
python3 -c '
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
src = d["health"]["miFitnessSrc"]
assert not src.startswith(("C:", "c:", "\\\\")), \
    "health.miFitnessSrc 还是 Windows 路径，服务器上应指向 /opt/mi-fitness/src"
assert d["agents"]["defaults"]["model"], "model 不能为空"
' "$STAGE/config.json" || die "config.json 内容不对（见上一行）"
ok "config.json 是合法 JSON，SDK 路径可用"
id silhouette >/dev/null 2>&1 || die "用户 silhouette 不存在"
ok "用户 silhouette 存在（uid=$(id -u silhouette)）"

say "1. 备份现有配置"
TS=$(date +%Y%m%d-%H%M%S)
if [ -f "$SIL_HOME/.silhouette/config.json" ]; then
    cp -a "$SIL_HOME/.silhouette/config.json" "$SIL_HOME/.silhouette/config.json.bak.$TS"
    ok "旧 config → config.json.bak.$TS"
fi
if [ -f "$NAPCAT/.env" ]; then
    cp -a "$NAPCAT/.env" "$NAPCAT/.env.bak.$TS"
    ok "旧 .env → .env.bak.$TS"
fi
if [ -f /etc/silhouette/env ]; then
    cp -a /etc/silhouette/env "/etc/silhouette/env.bak.$TS"
    ok "旧 /etc/silhouette/env → env.bak.$TS"
fi

say "2. 落位配置文件"
install -d -m 755 /etc/silhouette

# NapCat 容器以 NAPCAT_UID/GID 写挂载目录，和宿主用户对不上就会 Permission denied
SIL_UID=$(id -u silhouette)
SIL_GID=$(id -g silhouette)
sed -i -e "s/^NAPCAT_UID=.*/NAPCAT_UID=$SIL_UID/" \
       -e "s/^NAPCAT_GID=.*/NAPCAT_GID=$SIL_GID/" "$STAGE/napcat.env"
ok "NapCat 容器 uid/gid 对齐：$SIL_UID:$SIL_GID"

install -D -o silhouette -g silhouette -m 600 "$STAGE/config.json"   "$SIL_HOME/.silhouette/config.json"
install -D -o silhouette -g silhouette -m 600 "$STAGE/napcat.env"    "$NAPCAT/.env"
install -D -o root       -g root       -m 600 "$STAGE/silhouette.env" /etc/silhouette/env
install -D -o silhouette -g silhouette -m 644 "$STAGE/docker-compose.yml" "$NAPCAT/docker-compose.yml"
# 小米 token 目录：登录时会写 token.json，服务运行时要能回写刷新后的 token
install -d -o silhouette -g silhouette -m 700 "$SIL_HOME/.mi-fitness"
chown -R silhouette:silhouette "$SIL_HOME/.silhouette"
chmod 700 "$SIL_HOME/.silhouette"
ok "config.json / .env / env / compose / .mi-fitness 已就位"

say "3. 清理之前 heredoc 写坏的空壳文件"
for junk in ':' '…' 'EOF' '：'; do
    if [ -f "$NAPCAT/$junk" ]; then
        rm -f -- "$NAPCAT/$junk" && ok "删掉 $NAPCAT/$junk"
    fi
done

say "4. 重建 NapCat 容器（端口绑定变了：6099 只留本机）"
cd "$NAPCAT"
if docker compose version >/dev/null 2>&1; then
    DC="docker compose"
else
    DC="docker-compose"
fi
$DC up -d
ok "容器已启动"

say "5. 等 OneBot 端口就绪"
for i in $(seq 1 30); do
    if ss -ltn 2>/dev/null | grep -q '127.0.0.1:3001'; then
        ok "127.0.0.1:3001 已监听（等了 ${i}s）"
        break
    fi
    [ "$i" = "30" ] && die "30 秒了 3001 还没起来，看 docker logs napcat"
    sleep 1
done

say "6. 用 HTTP token 验登录态"
# token 从 config.json 里读，别和 NapCat 那边对不上——以前的硬编码已经漂过一版
HTTP_TOKEN=$(python3 -c '
import json, sys
ob = json.load(open(sys.argv[1], encoding="utf-8"))["channels"]["onebot"]
print(ob.get("httpAccessToken") or ob.get("accessToken") or "")
' "$SIL_HOME/.silhouette/config.json")
LOGIN=$(curl -s -m 8 -H "Authorization: Bearer $HTTP_TOKEN" http://127.0.0.1:3000/get_login_info || true)
case "$LOGIN" in
    *'"retcode":0'*) ok "QQ 在线：$LOGIN" ;;
    *) warn "拿不到登录信息：$LOGIN"
       warn "多数是 config.json 的 httpAccessToken 和 NapCat「HTTP 服务器」里的 token 不一致" ;;
esac

say "7. 重启 silhouette"
systemctl restart silhouette
sleep 4
if systemctl is-active --quiet silhouette; then
    ok "silhouette is-active"
else
    die "silhouette 没起来，看 journalctl -u silhouette -n 50"
fi

say "8. 看日志里有没有连上 OneBot"
sleep 3
journalctl -u silhouette -n 40 --no-pager | grep -E '已连接|已启用|启动|token verify|失败' | tail -12

say "9. 配置自检（不花 token；v2 没有 ask 命令，用 doctor）"
(
    set -a
    # shellcheck disable=SC1091
    . /etc/silhouette/env
    set +a
    # 必须在 /opt/silhouette 下跑：vendor.py 的 COMMON_PATHS 里有相对路径，
    # 在 root 家目录跑会因无权限 stat 而抛 PermissionError。
    cd /opt/silhouette || exit 1
    sudo -u silhouette -H --preserve-env=DASHSCOPE_API_KEY \
        /opt/silhouette/.venv/bin/python -m silhouette doctor 2>&1 \
        | grep -E "工作区|模型|API Key|API Base|OneBot|小米 token|健康样本" || true
) || warn "自检没跑通，但不一定影响服务；看 journalctl -u silhouette -f"

say "完成"
cat <<TIP
接下来：
  - 用你的 QQ 给机器人发条私聊，几秒内应有回复
  - 看服务日志：journalctl -u silhouette -f
  - 手环还没登录的话（doctor 会显示「小米 token 缺」）：
      sudo -iu silhouette
      cd /opt/silhouette && .venv/bin/sil health login
      .venv/bin/sil health show          # 看它现在怎么描述你
  - 看 WebUI（本机开隧道）：ssh -L 6099:127.0.0.1:6099 root@<这台机器IP> 后访问 http://127.0.0.1:6099/webui
TIP
