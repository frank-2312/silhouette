# 部署到 Linux 服务器

> **v2 重构提示**：配置结构已改（`llm`/`gateway`/`storage` → `agents`/`providers`/`channels`/`health`）。
> `deploy/server/config.json` 已迁移到新 schema；旧结构的配置会被 `sil` 直接拒绝并给出字段对照，
> 不会静默回落默认值。
>
> **本版只实现正向 WS**（silhouette 主动连 NapCat 的 3001/3000）。原文第 13 节那套
> 「NapCat 跑在 Windows、云上跑 silhouette、用 `onebot_server` 反向连」的方案**尚未实现**，
> 需要时再补 `channels/onebot_server`，且不能与正向通道同时启用。
>
> 心跳/主动消息已从 nanobot 的 `HeartbeatService` 换成状态机，配置项在 `proactive`。

> 第一次上服务器？先看 [`CHECKLIST.md`](CHECKLIST.md)，那是按阶段打勾的版本，比本文更好跟。
> 本文是参考手册，出问题时查细节。
>
> 环境合不合格，一条命令就能验：
> ```bash
> bash deploy/preflight.sh
> ```

目标形态（单机，最简单）：

```
┌─────────────────────────────── Linux 服务器 ───────────────────────────────┐
│  docker: napcat (Xvfb + QQ NT)          systemd: silhouette (Python)       │
│       :3001 WS   :3000 HTTP  ◀──────  ws://127.0.0.1:3001                 │
│       :6099 WebUI（扫码/开接口）                                            │
└────────────────────────────────────────────────────────────────────────────┘
```

两个进程在同一台机器上，OneBot 的两个端口只绑 `127.0.0.1`，不对外暴露任何东西。

> ### ⚠️ 先读这段：NapCat 已经停止维护
>
> 2026-11-12，NapCatQQ 作者把仓库清空、只留一句 "Ending"，此后不再适配新版 QQ；
> 前一天同生态的 SnowLuma 收到腾讯律师函后转为私有。也就是说：
>
> - **你手里能跑的那份（v4.18.x）是最后一版**，能用多久取决于 QQ 客户端什么时候变协议；
> - 部署时**必须把镜像 tag 钉死**（`NAPCAT_TAG=v4.18.42`），别用 `:latest` 飘着；
> - **用离线 tar 导入（第 2.0 节），别依赖在线拉取**；那个 tar 就是备份，多存一份到别处；
> - 如果哪天镜像彻底拿不到了：退回 Windows 本机跑 NapCat（你已验证过的那份），
>   云上只跑 silhouette，用 `onebot_server` 反向 WS 连过去（见第 13 节）。

> **注意**：`C:\dev\NapCat.Shell.Windows.Node` 是 Windows 打包（含 `.exe` / `.dll`），
> **不能直接拷到 Linux 运行**。Linux 上用下面的 Docker 镜像，或者去 NapCat 仓库拿 Linux 的
> Shell 包再自己装 Xvfb。镜像里该有的依赖都齐了，别自己拼。

## 0. 机器规格

| 项 | 建议 |
| --- | --- |
| 系统 | Ubuntu 22.04 / 24.04 或 Debian 12，x86_64 |
| CPU / 内存 | **2C4G 起**（2C2G 能跑但紧，NapCat 容器 idle 就 ~530MB） |
| 磁盘 | 20GB 起（NapCat 镜像 2.12GB + QQ 缓存 + 日志） |
| Python | 3.11 或 3.12（3.13 也行，但别用系统自带的老版本） |

```bash
# 时区先对齐，否则主动消息的时间窗会错位
sudo timedatectl set-timezone Asia/Shanghai
```

## 1. 上传代码

服务器上先建专用用户和目录（只需一次）：

```bash
sudo useradd -m -s /bin/bash silhouette
sudo mkdir -p /opt/silhouette /opt/napcat
sudo chown -R silhouette:silhouette /opt/silhouette /opt/napcat
```

本机（Git Bash）一条命令传代码 + 建 venv + 装依赖：

```bash
bash deploy/server/upload-code.sh --check   # 只检查打包，不联网
bash deploy/server/upload-code.sh           # 真传
```

脚本做的事：tar 管道上传（不依赖 rsync）→ 整包替换 `/opt/silhouette/silhouette`
（删掉的模块不会留在服务器上）→ 建 `.venv` → `pip install -e .`。
默认目标是脚本顶部的 `root@<服务器IP>`，用 `SILHOUETTE_HOST=root@1.2.3.4` 覆盖。
镜像源默认阿里云，可用 `PIP_INDEX_URL=https://pypi.org/simple` 改。

`C://dev//silhouette` **不是独立 git 仓库**（README 里提过 `C://dev` 本身是个仓库），
所以别指望服务器上 `git pull`；更新代码就是再跑一次 `upload-code.sh`。

> 只想手动传也可以（脚本内部就是这个）：
> ```bash
> tar czf - -C /c/dev/silhouette --exclude=.venv --exclude=_legacy \
>     --exclude=__pycache__ --exclude=.workbuddy --exclude='*.db' . \
>   | ssh root@server 'rm -rf /tmp/sil-src && mkdir -p /tmp/sil-src && tar xzf - -C /tmp/sil-src'
> ssh root@server 'rm -rf /opt/silhouette/silhouette && cp -a /tmp/sil-src/. /opt/silhouette/ && chown -R silhouette:silhouette /opt/silhouette'
> ```

## 2. 起 NapCat

```bash
sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2
sudo systemctl enable --now docker

cd /opt/napcat
cp /opt/silhouette/deploy/server/napcat.env .env     # 已填好 token；换机器请改 WEBUI_TOKEN
cp /opt/silhouette/deploy/server/docker-compose.yml .
docker compose up -d
docker compose logs -f napcat
```

> **uid 必须对齐**：容器用 `.env` 里的 `NAPCAT_UID/GID` 写挂载目录，和宿主用户不一致会
> `Permission denied`。`apply.sh` 会自动把它改成 `id -u silhouette` / `id -g silhouette`；
> 手动起容器的话先自己改好。
>
> **6099 只绑 127.0.0.1**，公网扫不到，扫码要走 SSH 隧道（见第 3 步）。

### 2.0 镜像从哪来（优先走离线导入）

NapCat 已停更，Docker Hub 上的镜像随时可能消失，所以**别依赖在线拉取**，用离线包更稳：

```bash
# 本机（Windows）上传到服务器；584MB，走内网/家宽会慢，耐心等
scp "napcat-docker-v4.18.42-amd64.tar" root@<服务器IP>:/opt/napcat/

# 服务器上导入（OCI 格式，docker load 直接认；不需要解压）
cd /opt/napcat
sha256sum napcat-docker-v4.18.42-amd64.tar    # 应为 85e3fd02b58f... 见下方
docker load -i napcat-docker-v4.18.42-amd64.tar
docker images | grep napcat                   # 应看到 mlikiowa/napcat-docker  v4.18.42
```

导入后 `NAPCAT_TAG=v4.18.42` 就对得上，`docker compose up -d` 不会再去远端拉取。

> 这个 tar 是 `docker save` 的产物（内含 amd64 + arm64 两套，所以 ARM 服务器也能用），
> 与项目里 `CHECKLIST.md` 要求的"备份镜像"是同一件事：**文件本身就留着，别删**，
> 最好再存一份到别的地方（网盘 / 另一台机器）。本机那份的 sha256 是
> `85e3fd02b58fd836a0177734b6ff77a896000bcfcf209b3b200d7e8b8452df7c`，传坏了能立刻发现。

如果确实拿不到离线包，才退回在线拉：

```bash
docker pull mlikiowa/napcat-docker:v4.18.42
docker images | grep napcat     # 校验 tag
```

## 3. 扫码登录

三种方式，任选：

1. **WebUI**（推荐）：先开隧道 `ssh -L 6099:127.0.0.1:6099 root@<服务器IP>`，
   再在本地浏览器打开 `http://127.0.0.1:6099/webui`，用 `.env` 里的 `WEBUI_TOKEN` 登录后扫码。
2. **日志**：`docker compose logs napcat` 里有二维码解码 URL，复制到任意二维码工具生成图片再扫。
3. **图片**：二维码已落在 `./napcat-cache/qrcode.png`，`scp` 下来扫。

登进去之后 `docker compose restart` 不需要，NapCat 会自己开始收消息。

## 4. 在 WebUI 里开接口

「网络配置 → 新建」两个，Token 自己定（两个都用同一个最省事）：

| 类型 | 端口 | 备注 |
| --- | --- | --- |
| HTTP 服务器 | `0.0.0.0:3000` | 消息格式选 **Array** |
| WebSocket 服务器 | `3001` | 正向 WS，silhouette 连这个 |

> 容器里映射的是 `3000:3000`，所以宿主机也是 3000。**别照抄网上教程的 `13300:3000`**，
> 那样宿主机就变成 13300，配置也得跟着改。

## 5. 装 silhouette

```bash
sudo apt-get install -y python3.12 python3.12-venv
sudo -iu silhouette
cd /opt/silhouette
python3.12 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -e .
```

> 第 1 步的 `upload-code.sh` 已经做过这三行；这里只是手动重装/换 Python 版本时的对照。

国内机器加镜像：`-i https://mirrors.aliyun.com/pypi/simple/`。

### 5.1 手环 SDK（mi_fitness）

`mi_fitness` 不在 PyPI（原作者已删库），必须把源码放上去，否则手环数据面一启动就报
「找不到 mi_fitness 源码」：

```bash
# 本机（Git Bash）——把 SDK 源码传到服务器
tar czf - -C /c/dev/mi-fitness-main . \
  | ssh root@<服务器IP> 'rm -rf /opt/mi-fitness && mkdir -p /opt/mi-fitness && tar xzf - -C /opt/mi-fitness'

# 服务器——装进 silhouette 的 venv（依赖 httpx/loguru/pydantic/qrcode/tenacity 都已经有了）
cd /opt/mi-fitness
/opt/silhouette/.venv/bin/pip install -e .

# 确认能 import
sudo -u silhouette /opt/silhouette/.venv/bin/python -c 'import mi_fitness; print(mi_fitness.__file__)'
```

`deploy/server/config.json` 里 `health.miFitnessSrc` 已经写成 `/opt/mi-fitness/src`。
不装也可以，只要这个路径下有 `mi_fitness/__init__.py`（`vendor.py` 会把它塞进 `sys.path`）。

## 6. 迁配置

### 6.0 用现成的配置包（推荐）

`deploy/server/` 里是**已经填好**的一份配置，本机改完一次性推上去：

```
deploy/server/
├── config.json          → ~silhouette/.silhouette/config.json  600 silhouette
├── napcat.env           → /opt/napcat/.env                     600 silhouette
├── silhouette.env       → /etc/silhouette/env                  600 root
├── docker-compose.yml   → /opt/napcat/docker-compose.yml       644 silhouette（6099 只绑本机）
├── apply.sh             → 服务器端落位 + 重启（由 push.sh 调）
├── upload-code.sh       → 本机入口：传代码 + 建 venv + pip install -e .
└── push.sh              → 本机入口：传配置 + 重启 + 验收
```

> 代码和配置是两条命令：先 `upload-code.sh`（第 1 步已经跑过），配置有变动再 `push.sh`。

```bash
# 本机 Git Bash
bash deploy/server/push.sh --check   # 只校验，不联网：占位符、JSON、token、脚本语法
bash deploy/server/push.sh           # 真推：scp → apply.sh → 重启 → 验登录态/日志/自测
```

`push.sh` 会拦下这几种坑：`allowFrom` 还留着 `__OWNER_QQ__` 占位符、v1 结构（`llm`/`gateway`/`storage`）、
OneBot token 为空、`health.miFitnessSrc` 还是 Windows 路径（说明拿本机配置改的）。

> `push.sh` 只碰 `config.json` / `.env` / 系统 env，不动 `~/.silhouette/health.db` 和
> `~/.silhouette/{memory,sessions}/`，你现有的记忆和聊天记录不会丢；旧配置会自动存成 `.bak.<时间戳>`。

下面是手工版的步骤，等价，出问题时对照着看。

### 6.1 手工迁（v2 结构）

**不要直接拷本机的 `~/.silhouette/config.json`**：里面有本机的 `providers.*.proxy`
（127.0.0.1:7890）和 `health.miFitnessSrc`（`C:/dev/...`），到服务器上一条都不成立。
以 `config.example.json` 为底，改这五处：

| 字段 | 改成 |
| --- | --- |
| `agents.defaults.model` | 你在本机验证过能用的模型名（例：`qwen3.8-flash`） |
| `agents.defaults.maxTokens` | `500`（给大了它会写小作文） |
| `channels.onebot.allowFrom` | `["你的QQ号"]`，**别留 `["*"]`** |
| `channels.onebot.accessToken` / `httpAccessToken` | 第 4 步 NapCat 里设的两个 Token |
| `health.miFitnessSrc` | `/opt/mi-fitness/src` |

```bash
# 服务器
sudo -iu silhouette
mkdir -p ~/.silhouette
cp /opt/silhouette/config.example.json ~/.silhouette/config.json
vim ~/.silhouette/config.json
chmod 600 ~/.silhouette/config.json
```

v2 没有 `onboard` 命令；工作区模板（SOUL/USER/AGENTS）在第一次 `sil run` / `sil doctor`
时自动拷进 `~/.silhouette/`。

手环 token 在服务器上登录拿（别拷本机的，跨 IP 可能直接失效）：

```bash
sudo -iu silhouette
cd /opt/silhouette && .venv/bin/sil health login     # 终端出码，手机扫
# SSH 终端显示不全就把图拉下来扫：
scp root@<服务器IP>:/home/silhouette/.mi-fitness/qr-login.png .
```

## 7. 放密钥

```bash
sudo mkdir -p /etc/silhouette
sudo tee /etc/silhouette/env >/dev/null <<'EOF'
DASHSCOPE_API_KEY=sk-你的密钥
EOF
sudo chmod 600 /etc/silhouette/env
```

`config.json` 里 `providers.dashscope.apiKey` 留空即可——`DASHSCOPE_API_KEY` 会自动读到
（`sil doctor` 会显示「API Key 有」）。**不要在服务器配置里留 `proxy`**：那是给本机 7890 用的，
服务器上填了会连不通。

## 8. 装成服务

```bash
sudo cp /opt/silhouette/deploy/silhouette.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now silhouette
journalctl -u silhouette -f
```

正常日志长这样（loguru 格式，带时间戳）：

```
OneBot 启动中（ws=ws://127.0.0.1:3001, http=http://127.0.0.1:3000）
出站分发已启动
OneBot WS 已连接：ws://127.0.0.1:3001
手环数据面已启动（白天 30 分钟 / 夜间 120 分钟）
主动消息已启动（20~60 分钟掷一次，上限 7 条/天）
```

只有 `WS 断开 / 重连` 没有 `已连接`，回去确认第 3、4 步（QQ 是否登录、WS 服务器是否启用、
Token 是否一致）。手环那行如果是「找不到 mi_fitness 源码」，回第 5.1 步。

## 9. 验收

```bash
# 整体体检：配置、密钥、SDK、token、数据量
sudo -iu silhouette /opt/silhouette/.venv/bin/python -m silhouette doctor

# 模型链路（跑一轮对话就退出）
printf '在吗\nexit\n' | sudo -iu silhouette /opt/silhouette/.venv/bin/python -m silhouette chat

# 手环感知块（没 token 会是空的，先做 6.1 的登录）
sudo -iu silhouette /opt/silhouette/.venv/bin/python -m silhouette health show

# 端到端：用你自己的 QQ 给机器人发条私聊，几秒内应收到回复
journalctl -u silhouette -f
```

v2 没有 `ask` / `status` 子命令；命令行只有 `run` / `chat` / `onebot` / `health` / `doctor`。

## 10. 安全

- **6099 别裸暴露公网**。最省事：`ssh -L 6099:127.0.0.1:6099 user@server`，本地开 `http://127.0.0.1:6099/webui`。
- 一定要公网访问，就前面挂 Nginx + Basic Auth + HTTPS，别只靠 `WEBUI_TOKEN`。
- `3000/3001` 已经绑在 `127.0.0.1`，服务器自带的防火墙不用再为它们开口。
- 云厂商安全组只放 22（和 80/443，如果你挂了反代）。

## 11. 日常运维

```bash
# 备份 NapCat 镜像（停更项目，镜像随时可能消失）
# 用离线 tar 导入的话这步可跳过——那个 tar 本身就是备份
docker save mlikiowa/napcat-docker:${NAPCAT_TAG:-v4.18.42} | gzip > ~/napcat-image-$(date +%F).tar.gz

# 更新 silhouette（本机执行：传代码 + 重装依赖）
bash deploy/server/upload-code.sh
# 如果这次也改了配置/密钥：
bash deploy/server/push.sh          # 落配置 → 重启 → 验收

# NapCat 不要跟着更新：改 tag 前先确认新版本真能登录（项目已停更）
# cd /opt/napcat && docker compose pull && docker compose up -d

# 备份（这几样丢了就得重来：记忆、会话、手环库、token、QQ 登录态）
tar czf ~/silhouette-backup-$(date +%F).tgz \
    -C /home/silhouette .silhouette/health.db .silhouette/memory .silhouette/sessions \
       .silhouette/SOUL.md .silhouette/USER.md .mi-fitness \
    -C /opt/napcat napcat-qq napcat-config
```

## 12. 排障速查

| 现象 | 原因 / 处理 |
| --- | --- |
| `OneBot WS 连不上` | NapCat 没登录；或 WebUI 里 WS 服务器没启用；或 Token 不一致 |
| 日志刷 `WS 断开：ServerDisconnectedError`，但 `get_login_info` 正常 | **QQ 还没登录完成**。NapCat 的 WS/HTTP 端口在 QQ 上线前就已监听，此时握手会被直接掐断，sil 只能每 30s 重试。等扫码完成，通道会自己连上（日志出现 `OneBot 登录为 xxx(QQ号)`），不用重启 sil |
| 改完 compose 重建容器后又要重新扫码 | `docker compose up -d` 会 **recreate** 容器（不是 restart），QQ 的快速登录账号列表不跟着卷走，只能重新扫。**改 silhouette 配置只需 `systemctl restart silhouette`，别动容器** |
| 能连上但收不到消息 | QQ 被挤下线（手机端登录同一个号）；或 `allowFrom` 把你挡了 |
| 回复发不出去，日志报 retcode | 看 NapCat WebUI 的日志页，通常是协议被风控或消息含敏感内容 |
| 主动消息时间不对 | 服务器时区没设，`timedatectl set-timezone Asia/Shanghai` |
| 容器起来就退出 | `docker compose logs napcat`；常见是 `WEBUI_TOKEN` 没设或卷权限不对 |
| 二维码扫了没反应 | 二维码有有效期，重新 `docker compose restart napcat` 再取 |
| `sil health sync` 样本 0 条 | 看输出里「手机上传」那行：它不动就是手机/手环没同步，不是服务的问题；缺口大于窗口用 `--days N` |
| 手环同步报 `token 文件不存在` | 服务器上还没登录：`sil health login`（见 6.1） |
| 手环同步报 `登录态失效` | token 过期，重新 `sil health login`；服务会自动重试，不用重启 |

## 13. 反向 WS：暂不支持

v2 只实现了正向 WS（sil 主动连 NapCat 的 3001）。要让 NapCat 反过来连 sil，得在
`channels/` 下补一个 WebSocket server 渠道——现在没有，`config.json` 里写 `onebotServer`
会被忽略。

NapCat 必须跑在另一台机器上时，先用 SSH 隧道顶一下：

```bash
ssh -L 3000:127.0.0.1:3000 -L 3001:127.0.0.1:3001 user@napcat机器
```

silhouette 这边的 `wsUrl` / `httpUrl` 保持 `127.0.0.1` 不用改。
