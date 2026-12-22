#!/usr/bin/env bash
# 本机执行（Git Bash）：把 deploy/server/ 里的配置整体推上服务器并重启。
#   bash deploy/server/push.sh          # 真推
#   bash deploy/server/push.sh --check  # 只做本地校验，不联网
set -euo pipefail

HOST="${SILHOUETTE_HOST:?请先设置 SILHOUETTE_HOST=root@<服务器IP>}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STAGE=/tmp/sil-deploy
FILES=(config.json napcat.env silhouette.env docker-compose.yml apply.sh)

say()  { printf '\n\033[36m== %s\033[0m\n' "$*"; }
ok()   { printf '\033[32m  OK  \033[0m %s\n' "$*"; }
die()  { printf '\033[31m  FAIL\033[0m %s\n' "$*" >&2; exit 1; }

CHECK_ONLY=0
[ "${1:-}" = "--check" ] && CHECK_ONLY=1

say "1. 本地校验"
for f in "${FILES[@]}"; do
    [ -f "$HERE/$f" ] || die "缺文件：$HERE/$f"
done
ok "五个文件齐了"

if grep -q '__OWNER_QQ__' "$HERE/config.json"; then
    die "config.json 里 allowFrom 还是 __OWNER_QQ__，先换成你的 QQ 号"
fi
ok "没有残留占位符"

python -c 'import json,sys;d=json.load(open(sys.argv[1],encoding="utf-8"));
legacy={"llm","storage","gateway"}&set(d)
assert not legacy, "这是 v1 配置（含 %s 段），新代码会直接拒绝；按 config.example.json 重写" % ", ".join(sorted(legacy))
ag=d["agents"]["defaults"];ob=d["channels"]["onebot"];he=d["health"]
assert ob["enabled"], "channels.onebot.enabled 必须为 true（v2 只有正向 WS）"
assert ob["accessToken"] and ob["httpAccessToken"], "OneBot token 不能为空（NapCat 那边是设了的）"
assert ob["allowFrom"] and all(ob["allowFrom"]), "allowFrom 不能为空/空串"
assert ob["groupPolicy"] in ("mention","open"), "groupPolicy 只能是 mention / open"
assert not str(he.get("miFitnessSrc","")).startswith(("C:","c:")), "health.miFitnessSrc 还是 Windows 路径，服务器上要写 /opt/mi-fitness/src"
assert str(he.get("tokenFile","")), "health.tokenFile 不能为空"
print("  模型:", ag["model"], "| maxTokens:", ag["maxTokens"], "| provider:", ag["provider"])
print("  selfId:", ob["selfId"], "| 白名单:", ob["allowFrom"], "| 群:", ob["groupPolicy"])
print("  手环:", "开" if he["enabled"] else "关", "| SDK:", he.get("miFitnessSrc") or "自动找", "| token:", he.get("tokenFile"))
print("  主动消息:", "开" if d["proactive"]["enabled"] else "关")' \
    "$HERE/config.json" || die "config.json 自检没过"
ok "config.json 内容合规"

bash -n "$HERE/apply.sh" || die "apply.sh 有语法错误"
ok "apply.sh 语法通过"

[ "$CHECK_ONLY" = "1" ] && { say "只校验，不推送"; exit 0; }

say "2. 连通性"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" 'echo "  主机 $(hostname) / $(id -un)"' \
    || die "SSH 连不上 $HOST（检查密钥 / 安全组 22）"
ok "SSH 通"

say "3. 传文件到 $HOST:$STAGE"
ssh -o BatchMode=yes "$HOST" "rm -rf $STAGE && mkdir -p $STAGE"
for f in "${FILES[@]}"; do
    scp -q "$HERE/$f" "$HOST:$STAGE/$f" || die "传 $f 失败"
    ok "$f"
done

say "4. 在服务器上执行 apply.sh"
ssh -o BatchMode=yes -t "$HOST" "bash $STAGE/apply.sh" || die "apply.sh 执行失败，看上面的输出"

say "5. 清理 staging"
ssh -o BatchMode=yes "$HOST" "rm -rf $STAGE" && ok "已清理 $STAGE"
say "全部完成"
