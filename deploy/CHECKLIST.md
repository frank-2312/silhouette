# 部署清单（照顺序打勾就行）

给第一次上服务器的人写的。每一步都写清「做什么 → 看到什么算成功 → 卡住了查哪」。

**预计耗时**：第一次 1.5 – 2 小时，其中大头是等镜像下载和扫码登录。

---

> ### 先接受一个前提
>
> NapCat 在 **2026-11-12 停止维护**（仓库清空、只留 "Ending"），SnowLuma 前一天因律师函转私有。
> 你手里这份 v4.18.x 还能用，但**不会再适配新版 QQ**，随时可能因协议变更失效。
> 接受这一点再往下走；要长期稳定只有两条：官方 QQ Bot，或换别的协议端重新踩坑。
> 所以本清单里会要求你：钉死镜像版本、`docker save` 备份、不升级容器里的 QQ。

## 阶段 0：先把机器准备好（10 分钟）

- [ ] **买 / 找一台 Linux 服务器**
  - 云厂商：阿里云 / 腾讯云，**2 核 4G**，Ubuntu 22.04 LTS 或 24.04 LTS，系统盘 40G
  - 预算参考：轻量应用服务器 2C4G 通常几十块一个月；2C2G 能跑但很紧
  - 不想花钱：家里闲置的旧笔记本装 Ubuntu 也行，但要能内网访问 / 有公网 IP
- [ ] **记下三样东西**：公网 IP、root 密码（或 SSH 密钥）、控制台登录地址
- [ ] **安全组 / 防火墙只开 22 端口**（SSH）。3000 / 3001 / 6099 现在一个都别开，后面用隧道

✅ 成功标志：能用 `ssh root@你的IP` 登进去。

---

## 阶段 1：连上去，把基础环境弄好（15 分钟）

- [ ] 本机 Git Bash 里 SSH 登录（第一次会问 `yes`，然后输密码）

```bash
ssh root@你的IP
```

- [ ] 先认清这台机器是什么系统（把输出记一下，后面每条命令都靠它）

```bash
cat /etc/os-release | head -3    # 看 NAME / VERSION，Ubuntu 22.04 就对了
uname -m                         # x86_64 = amd64 镜像可用；aarch64 = arm64 也行
nproc && free -h && df -h /
```

> 判断口径：`ID=ubuntu` + `VERSION_ID="22.04"` → 本手册命令可直接粘。
> `ID=centos` / `alibaba cloud linux` → `apt` 要换成 `yum`/`dnf`，先跟我说，我给你换一套。

- [ ] 更新系统、装基础工具

```bash
apt-get update && apt-get upgrade -y
apt-get install -y curl vim rsync tar
```

- [ ] **开 2GB swap**（2C2G 必做，否则 NapCat 起容器时容易 OOM）

```bash
free -h                                  # 先看 Swap 是不是 0
fallocate -l 2G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=2048
chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab
echo 'vm.swappiness=10' > /etc/sysctl.d/99-swap.conf && sysctl -p /etc/sysctl.d/99-swap.conf
free -h                                  # Swap 那一行应显示 2.0Gi
```

- [ ] 设时区（**这步别跳**，否则晚上十点的主动消息会在别的时间发）

```bash
timedatectl set-timezone Asia/Shanghai
date        # 应该显示 CST +0800
```

- [ ] 建专用用户（别用 root 跑业务）

```bash
useradd -m -s /bin/bash silhouette
mkdir -p /opt/silhouette /opt/napcat
chown -R silhouette:silhouette /opt/silhouette /opt/napcat
```

✅ 成功标志：`date` 显示北京时间。

---

## 阶段 2：把代码传上去（10 分钟）

在你**本机** Git Bash 里（不是服务器上）：

- [ ] 传源码（选一种）

```bash
# 方式 A：有 rsync
rsync -avz --exclude='.venv' --exclude='__pycache__' --exclude='.pytest_cache' \
      --exclude='.ruff_cache' --exclude='.workbuddy' \
      /c/dev/silhouette/ root@你的IP:~/silhouette-src/

# 方式 B：没有 rsync 就用 tar 管道
cd /c/dev/silhouette
tar czf - --exclude=.venv --exclude=__pycache__ --exclude=.pytest_cache \
         --exclude=.ruff_cache --exclude=.workbuddy . \
  | ssh root@你的IP 'mkdir -p ~/silhouette-src && tar xzf - -C ~/silhouette-src'
```

- [ ] 回服务器上归位

```bash
rsync -a ~/silhouette-src/ /opt/silhouette/
chown -R silhouette:silhouette /opt/silhouette
rm -rf ~/silhouette-src
ls /opt/silhouette      # 应该看到 pyproject.toml / silhouette/ / deploy/
```

- [ ] 跑一次环境自检

```bash
bash /opt/silhouette/deploy/preflight.sh
```

✅ 成功标志：最后一行是「没有 FAIL」。

---

## 阶段 3：起 NapCat 并登录 QQ（30 分钟）

- [ ] 装 Docker

```bash
apt-get install -y docker.io docker-compose-v2
systemctl enable --now docker
docker run --rm hello-world       # 能看到 welcome 字样就对了
```

- [ ] 导入镜像（用离线包，不要在线拉——项目已停更，镜像随时会消失）

```bash
# 文件先传到 /opt/napcat（本机执行）
# scp "napcat-docker-v4.18.42-amd64.tar" root@<服务器IP>:/opt/napcat/

cd /opt/napcat
sha256sum napcat-docker-v4.18.42-amd64.tar   # 应为 85e3fd02... 开头
docker load -i napcat-docker-v4.18.42-amd64.tar
docker images | grep napcat                  # 期待：mlikiowa/napcat-docker  v4.18.42
```

- [ ] 起 NapCat

```bash
cd /opt/napcat
cp /opt/silhouette/deploy/docker-compose.yml .
cp /opt/silhouette/deploy/.env.example .env
sed -i "s/replace-me-with-a-long-random-token/$(openssl rand -hex 16)/" .env
grep -E "WEBUI_TOKEN|NAPCAT_TAG" .env    # Token 记下来；TAG 应是 v4.18.42
docker compose up -d
docker compose logs -f napcat
```

- [ ] **扫码登录**（三选一）
  - 浏览器开 `http://你的IP:6099/webui`，token 就是上面那串 → 扫码
  - 或从日志里复制「二维码解码 URL」，丢到任意二维码工具生成图再扫
  - 或把 `napcat-cache/qrcode.png` 下下来扫

- [ ] **离线包存档**（这个 tar 就是唯一的救命备份，别只放在服务器上）

```bash
# 确认本地那份还在，并复制一份到别的介质/网盘
ls -lh /opt/napcat/napcat-docker-v4.18.42-amd64.tar
```

- [ ] 在 WebUI 的「网络配置」里建两个服务，**Token 自己定，两个用同一个**：
  - HTTP 服务器：`0.0.0.0:3000`，消息格式 **Array**
  - WebSocket 服务器：`3001`

✅ 成功标志：WebUI 里账号显示在线；`cd /opt/napcat && docker compose ps` 显示 running。

> 用**小号**。这一步之后，机器人就是这个号的身份在说话了。

---

## 阶段 4：装 silhouette（20 分钟）

- [ ] 装 Python 3.12

```bash
apt-get install -y python3.12 python3.12-venv
```

- [ ] 装项目

```bash
su - silhouette
cd /opt/silhouette
python3.12 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -e . -i https://mirrors.aliyun.com/pypi/simple/
```

- [ ] 迁配置（推荐：本机一条命令）

```bash
bash deploy/server/push.sh --check     # 只校验，不联网
bash deploy/server/push.sh             # 推配置 → 重启 → 验收
```

手写的话以 `config.example.json` 为底，只改这几处：
`agents.defaults.model`、`agents.defaults.maxTokens=500`、
`channels.onebot.{accessToken,httpAccessToken,allowFrom}`、`health.miFitnessSrc=/opt/mi-fitness/src`。
**别直接拷本机的 config**：里面的 `proxy`（127.0.0.1:7890）和 `C:/dev/...` 路径在服务器上都不成立。

- [ ] 放密钥

```bash
exit                    # 回到 root
mkdir -p /etc/silhouette
cat > /etc/silhouette/env <<'EOF'
DASHSCOPE_API_KEY=sk-你的密钥
EOF
chmod 600 /etc/silhouette/env
```

- [ ] 装成服务

```bash
cp /opt/silhouette/deploy/silhouette.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now silhouette
journalctl -u silhouette -f
```

✅ 成功标志：日志里有 `OneBot WS 已连接：ws://127.0.0.1:3001`。

---

## 阶段 5：验收（10 分钟）

- [ ] 体检 + 模型 + 手环

```bash
su - silhouette -c "cd /opt/silhouette && .venv/bin/python -m silhouette doctor"
printf '在吗\nexit\n' | su - silhouette -c "cd /opt/silhouette && .venv/bin/python -m silhouette chat"
su - silhouette -c "cd /opt/silhouette && .venv/bin/python -m silhouette health show"
```

- [ ] 端到端：**用你自己的 QQ** 给机器人发一条私聊，几秒内应该有回复

✅ 成功标志：手机 QQ 里收到回复；`health show` 的感知块里能看到睡眠 / 步数。

---

## 阶段 6：收尾（10 分钟）

- [ ] 安全组仍然只开 22。要看 WebUI 就建隧道（本机执行）：

```bash
ssh -L 6099:127.0.0.1:6099 root@你的IP
# 然后本机浏览器开 http://127.0.0.1:6099/webui
```

- [ ] 重启一次验证自启

```bash
reboot
# 等一分钟重新登录
systemctl status silhouette --no-pager
docker compose -f /opt/napcat/docker-compose.yml ps
```

- [ ] 做一份备份

```bash
tar czf ~/silhouette-$(date +%F).tgz \
    -C /home/silhouette .silhouette/health.db .silhouette/memory .silhouette/sessions \
       .silhouette/SOUL.md .silhouette/USER.md .mi-fitness \
    -C /opt/napcat napcat-qq napcat-config
```

✅ 全部完成。

---

## 卡住了看这里

| 现象 | 先查什么 |
| --- | --- |
| `ssh` 连不上 | 安全组有没有开 22；密码对不对；是不是要密钥登录 |
| `docker compose up` 报错 | `docker compose logs napcat`；多半是 `.env` 的 `WEBUI_TOKEN` 没设 |
| 扫码后一直「等待网络连接」 | 服务器出网被限；检查云厂商的出方向规则 |
| silhouette 日志刷 `WS 连不上` | NapCat 的 WS 服务器没启用、端口不对、Token 不一致 |
| 能连上但发消息不回复 | `allowFrom` 把你挡了；或 QQ 被手机端挤下线 |
| 回复报错 retcode | 看 NapCat WebUI 的日志页，通常是风控或内容拦截 |
| 主动消息时间不对 | `timedatectl` 是不是 Asia/Shanghai |

**备选**：如果云服务器登录 QQ 总被风控，把 NapCat 放到家里的机器（Windows 也能跑，
你现在本机这套就是），silhouette 留在云上，用 `onebotServer` 反向 WS 连过去。
详见 `deploy/README.md` 第 13 节。
