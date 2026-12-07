# silhouette 🌙

数字室友（Digital Roommate）——一个像老朋友一样了解你、记得你、会主动找你聊天的私人 Agent。

不产出文件，不做教练式说教，不打卡式督促。只做两件事：**陪你说两句**，和**记住你**。

架构沿用旧项目 `sil`（已清理，只留下设计）的四层解耦与事件总线，但把「一个全能 Agent + 一堆工具」换成了
「五个各管一件事的 Agent + 观察者协作」。

---

## 1. 四层结构

```
                 QQ（NapCat）
                     │  OneBot 11
┌────────────▼─────────────┐
│  Gateway                 │  gateway/   只做协议转换，不认识 Agent
│  ChannelManager + 2 频道  │
└────────────┬─────────────┘
             │ InboundMessage  ──┐
        ┌────▼────┐              │  bus/  两个 asyncio.Queue
        │ Message │              │  唯一的跨层契约
        │   Bus   │              │
        └────┬────┘              │
             │                    │
┌────────────▼─────────────┐      │
│  Orchestrator            │      │  orchestrator/
│  Router + 调度 + 落库     │      │  唯一知道"谁该说话"的地方
└────────────┬─────────────┘      │
             │ TurnContext         │
┌────────────▼─────────────┐      │
│  Agents                  │      │  agents/
│  chat / habit / schedule │      │  每人只做一件事，互不调用
│  memory / proactive      │      │
└────────────┬─────────────┘      │
             │                      │
┌────────────▼─────────────┐      │
│  Memory                  │      │  memory/
│  SQLite + profile.md     │      │  结构化 / 片段 / 摘要 三层
└──────────────────────────┘      │
             │ OutboundMessage ◄──┘
             ▼
          发回 QQ
```

依赖方向是单向的：Gateway 不知道 Agent，Agent 不知道 Gateway，谁都不直接持有
MessageBus 以外的对方引用。换掉 QQ 换 Telegram，只动 `gateway/`；换掉 SQLite 换
Postgres，只动 `memory/`。

### 一轮对话发生了什么

以「今天引体做了15个，累死」为例：

1. `OneBotChannel._on_message` 把事件转成 `InboundMessage` 丢进 bus
2. `Orchestrator.handle` 取出会话历史（最近 12 条）
3. **所有 Agent 并发 `observe()`**
   - `HabitAgent` 认出打卡 → 写 `habit_logs` → 返回一条 Observation：
     「他刚打卡「引体向上」15 个，今天累计 15/20，还差 5 个；这周第一次」
   - `ScheduleAgent` 没听到课/日程关键词 → 返回 None
4. `Router` 用 `profile.json` 里的关键词打分：没有 Agent 抢，落到 `chat`
5. `ChatAgent` 把「人设 + 画像摘要 + 相关记忆 + 今天的习惯/课表 + Observation」
   拼成 prompt，生成一句人话
6. Orchestrator 落会话、记活跃时间，投 `OutboundMessage` 回 bus
7. **后台** `MemoryAgent.ingest_turn` 从这轮对话里抽事实和片段；每 12 条新记忆
   或每 3 天做一次摘要压缩，写进 `profile.md`

关键点在第 3 步和第 5 步之间：HabitAgent 记了账，但**不说话**；说话的是 ChatAgent，
它只是"顺手知道"了这件事。这就是多 Agent 协作——通过共享 Observation，而不是互相调用。

---

## 2. 五个 Agent

| Agent | 何时出面 | 职责 |
| --- | --- | --- |
| `chat` | 兜底，默认所有消息 | 用阿闲的口吻接住这一轮 |
| `habit` | 用户明确问进度时 | `observe`：识别打卡并入库；`handle`：报数 |
| `schedule` | 问课/日程时 | `observe`：把今天的课塞进上下文；`handle`：查表回答 |
| `memory` | 永不直接回复 | `observe` 之外的后台：抽取事实、压缩摘要、衰减清理 |
| `proactive` | 由调度器叫醒 | 按场景生成主动消息 |

路由规则、人设、场景全部在 `profile.json`，不在代码里。

---

## 3. 主动消息：不是闹钟，是"想起来才找你"

`ProactiveScheduler` 每 60 秒 tick 一次，每个场景走这条链：

```
时间窗内？
  → 今天还没掷过骰子？ → 掷一次（结果写库，否则每分钟重掷必然变成必发）
    → 掷中了？ → 在窗口剩余时间里随机挑一个时刻
      → 到点了？ → 过闸门：
          今天总条数 < maxPerDay
          距上次任意主动消息 > minGapHours
          距本场景上次 > cooldownHours
          距他上次说话 > quietAfterChatMinutes（刚聊完就别冒出来）
          好久不见场景：确实超过 minAbsenceDays 没说话
        → 全过 → ProactiveAgent 拿着"未完成的习惯 / 今天的课 / 最近聊过什么"
                 生成一句话 → 投到最近活跃的会话
```

四个默认场景：`evening`（22:00–23:00 晚间查岗）、`afternoon`（15:00–16:30 午后闲聊）、
`weekend`（周末下午闲扯）、`long_absence`（两天没说话）。

刻意的不确定性：**掷骰 + 窗内随机时刻 + 场景随机**，所以不会是每天 22:00 准时一句
"今天习惯完成了吗"。

---

## 4. 记忆分三层

| 层 | 存在哪 | 干什么 | 怎么衰落 |
| --- | --- | --- | --- |
| 画像摘要 | `profile.md` | 直接拼进 system prompt，决定"他怎么看你" | 定期重写 |
| 结构化事实 | `facts` 表 | 精确查询：在学什么、卡在哪、偏好 | 按 kind 半衰期衰减 |
| 记忆片段 | `memories` 表 | 模糊召回：具体发生过的事 | 衰减 + 重要度 + 关键词重合 |

- 半衰期：情绪 3 天、事件 14 天、学习 30 天、偏好 180 天、稳定事实 365 天
- 召回打分：`衰减 × (0.4 + 0.6×重要度) × (0.3 + 0.7×关键词重合)`，无向量库也能用
- 同一 `(kind, key)` 再提一次会覆盖值并加权，不会堆成十条重复
- 低于阈值的记忆由 `prune_memories` 清掉，避免无限膨胀

想换向量检索：只改 `MemoryStore.recall_memories`，上层无感。

---

## 5. 快速开始

```bash
cd silhouette
pip install -e .

# 1. 初始化（生成 ~/.silhouette/config.json 和 profile.json）
sil onboard

# 2. 填密钥（也可以用环境变量）
#    config.json → llm.apiKey
export DASHSCOPE_API_KEY=sk-...

# 3. 本地先聊两句
sil chat

# 4. 看看它怎么看你
sil memory show
sil schedule show --days 3
```

### 装不上？先看这里

`pip install -e .` 要在隔离环境里先装构建后端（hatchling）。如果机器上挂着已失效的
代理，会看到 `SSL: UNEXPECTED_EOF_WHILE_READING` / `Could not fetch URL ... /simple/hatchling/`，
这不关项目的事，绕开代理即可：

```bash
# Git Bash / macOS / Linux
env -u HTTP_PROXY -u HTTPS_PROXY -u http_proxy -u https_proxy -u ALL_PROXY \
  .venv/Scripts/python.exe -m pip install -e . -i https://mirrors.aliyun.com/pypi/simple/
```

```powershell
# PowerShell
$env:HTTP_PROXY = $null; $env:HTTPS_PROXY = $null
.venv\Scripts\python.exe -m pip install -e . -i https://mirrors.aliyun.com/pypi/simple/
```

已经装过一次构建后端的话，加 `--no-build-isolation` 更快，也不再联网。

也可以完全不安装——在项目目录里 `python -m silhouette` 效果一样。

### 接 QQ（OneBot 11 / NapCat）

这是**唯一**的接入路径：NapCat 把 QQ 包成 OneBot 11，`sil` 连它。
公众号、企业微信、个人号 hook 那些渠道的代码已经从仓库里删掉了。

NapCat 不需要图形界面，Linux 上靠 Docker + Xvfb 无头跑，所以它比任何"桌面客户端"方案
都适合常驻服务器。

#### 1. 起 NapCat

三种形态，选一种：

- **Windows / 桌面调试**：NapCat.Shell 直接跑，WebUI 里扫码登录。
- **Linux 服务器（推荐）**：`docker compose`，镜像 `mlikiowa/napcat-docker`，自带 Xvfb。
- **反向 WS**：NapCat 的「WebSocket 客户端」连到 `sil` 的 `onebotServer`（7799），
  适合 NapCat 在容器里、sil 在宿主机的场景（配置见本节末尾）。

最小 compose：

```yaml
services:
  napcat:
    image: mlikiowa/napcat-docker:latest
    container_name: napcat
    restart: unless-stopped
    environment:
      - NAPCAT_UID=1000
      - NAPCAT_GID=1000
      - WEBUI_TOKEN=换成你自己的强口令
      - TZ=Asia/Shanghai
    ports:
      - "3001:3001"   # OneBot WS
      - "3000:3000"   # OneBot HTTP —— 注意下面那个端口坑
      - "6099:6099"   # WebUI
    volumes:
      - ./config:/app/napcat/config
      - ./QQ:/app/.config/QQ
```

> **端口坑**：网上教程多写 `"13300:3000"`，那宿主机上 HTTP 就是 13300，
> `onebot.httpUrl` 得跟着改成 `http://127.0.0.1:13300`。别照抄 3000 又对不上。

扫码登录：`docker compose logs -f napcat`，日志里有二维码解码 URL，也会把图存到
`/app/napcat/cache/qrcode.png`（`docker cp` 出来扫）。

#### 2. 在 NapCat WebUI 里开接口

网络配置 → 新建：

- **HTTP 服务器**：`0.0.0.0:3000`，消息格式选 Array，设 Token
- **WebSocket 服务器**：端口 3001，同一个 Token

#### 3. 配 sil

```json
{
  "gateway": {
    "onebot": {
      "enabled": true,
      "wsUrl": "ws://127.0.0.1:3001",
      "httpUrl": "http://127.0.0.1:3000",
      "accessToken": "和 NapCat 里填的一致",
      "httpAccessToken": "和 NapCat 里填的一致",
      "allowFrom": ["你的QQ号"],
      "groupPolicy": "open"
    }
  }
}
```

然后 `sil run`。

> `allowFrom` 千万别留空——空列表会拒绝所有人。这个 bot 会记住你的私事，
> 建议只放自己，别图省事写 `["*"]`。

#### 4. 群聊

群策略都在 `gateway.onebot` 里：

| 字段 | 作用 |
| --- | --- |
| `groupPolicy` | `open` 全接 / `mention` 只在 @ 它时接 / `disabled` 不接 |
| `groupAllowFrom` | 只接这些群号 |
| `groupDenyFrom` | 这些群号一律不接 |
| `atSender` | 回复时 @ 一下对方 |

#### 5. 资源参考（实测，不是官方口径）

| 项 | 占用 |
| --- | --- |
| NapCat 容器 idle（Xvfb + 8 个 NTQQ 子进程） | ≈ 530 MB |
| 镜像磁盘 | 2.12 GB |
| silhouette（常驻 + LLM 调用） | 150 – 250 MB |

**2C2G 能跑但很紧，建议 2C4G、磁盘 20GB 起。** 官方文档写的"50~100MB"是旧 Shell 模式的
数字，Docker 镜像里实测 500MB 起步，QQ 缓存还会慢慢涨。

> 账号务必用小号。第三方协议登录有风控风险，主号一旦被限制，好友和群全跟着遭殃。

#### 5.1 部署到 Linux 服务器

`deploy/` 目录里有可直接用的东西：

- `deploy/docker-compose.yml` —— NapCat 容器（3000/3001 只绑 `127.0.0.1`，6099 给 WebUI）
- `deploy/silhouette.service` —— systemd 单元（专用用户、journald 日志、`Restart=always`）
- `deploy/README.md` —— 从开机器到验收的完整步骤，含扫码、端口坑、备份和排障表

一句话流程：`docker compose up -d` 起 NapCat → WebUI 扫码并开 HTTP/WS → `pip install -e .`
→ 迁 `config.json`/`profile.json` → `systemctl enable --now silhouette`。

> ⚠️ **NapCatQQ 已于 2026-11-12 停止维护**（仓库清空、只留 "Ending"），v4.18.x 是最后一版。
> 部署时把镜像 tag 钉死并 `docker save` 备份，别用 `:latest`；长期稳定只能转官方 Bot 或换协议端。

注意 `C:\dev\NapCat.Shell.Windows.Node` 是 Windows 打包，**不能**直接拷到 Linux；
服务器上用镜像。

#### 6. 备选：反向 WS（NapCat 当客户端）

NapCat 的网络配置里选「WebSocket 客户端」，URL 填 `ws://<sil 所在主机>:7799/ws`，
`sil` 这边开 `onebotServer` 频道等它连进来：

```json
{
  "gateway": {
    "onebotServer": {
      "enabled": true,
      "host": "0.0.0.0",
      "port": 7799,
      "path": "/ws",
      "accessToken": "",
      "allowFrom": ["*"]
    }
  }
}
```

两个频道**别同时开**：同一条消息会走两遍，模型也会答两遍。

## 6. 配置

### `config.json`（基础设施）

模型、密钥、存储路径、两个频道（OneBot / OneBot 服务端）。换机器时改这份。

### `profile.json`（行为）

```jsonc
{
  "persona": { "name": "阿闲", "tone": [...], "rules": [...], "boundaries": [...] },
  "agents": {
    "habit": {
      "routable": true,
      "priority": 80,
      "keywords": ["打卡", "进度"],     // 路由用
      "patterns": ["第\\s*\\d+\\s*节"],   // 正则，命中权重更高
      "prompt": "..."                  // 这个 Agent 的行为说明
    }
  },
  "proactive": { "scenes": [{ "window": {...}, "probability": 0.45 }] },
  "habits": [{ "name": "引体向上", "target": 20, "aliases": ["引体"] }],
  "courses": [{ "weekday": 5, "start": "10:00", "name": "英语" }]
}
```

改完重启即可，不用碰代码。**这就是"改行为不改代码"的落点。**

---

## 7. MVP 边界

已实现：

- 闲聊（人设稳定、长度/口吻约束、反幻觉约束）
- 自然语言打卡（别名匹配 → 正则抽数 → LLM 兜底），同日累加、连续天数、趋势
- 课表/日程查询（`/today`、自然语言问课）
- 主动消息（四场景、概率触发、全套闸门、防重复开场）
- 画像维护（增量抽取、合并、半衰期衰减、摘要压缩、清理）
- OneBot 频道（NapCat 正向连接，限速、去重、分段、群/私聊策略）
- OneBot 服务端频道（反向 WS，等 NapCat 的 WS 客户端连入）
- CLI（chat / ask / status / habits / schedule / memory）

**没做**（按你的要求先留白）：

- 向量检索（现在是关键词 + 衰减，接口已隔离）
- 多用户（当前假设只有一个主人；`chat_id` 已隔离会话，但画像不分人）
- 图片/语音理解（OneBot 收到只记成 `[图片]` 占位）
- WebUI（旧项目的前端没搬，CLI + QQ 够用）
- 文件产出、代码执行（明确不做）

---

## 8. 加一个 Agent（比如 FinanceAgent）

1. 在 `agents/` 写一个类，继承 `BaseAgent`，实现 `handle()`（想偷听就再实现 `observe()`）
2. 在 `agents/registry.py` 的 `AGENT_CLASSES` 加一行
3. 在 `profile.json` 的 `agents` 里写它的 `prompt` / `keywords`

Orchestrator 会自动带上它。现有代码一行都不用改。

---

## 9. 测试

```bash
cd silhouette
python -m pytest -q      # 90 个用例，全部离线跑
ruff check silhouette tests
```

覆盖：路由、记忆衰减/合并、打卡解析（中文数字与未来时态排除）、
调度闸门（概率=0、冷却、静默期、每日上限、跨零点时间窗）、prompt 注入、
OneBot 协议纯函数、反向 WS 服务端的收发与 echo 配对、切分与出站纪律。

---

## 10. 架构来源

设计上沿用了旧项目的：`MessageBus` 事件模型、`Session` JSONL 存储、`ChannelManager` 的收发分离、
`OneBot` 的 WS/HTTP 拆分与出站纪律、pydantic camelCase 配置读取方式。

换掉了：单一 `AgentLoop` → 多 Agent + Router；工具调用式记忆 → 观察者 + 后台抽取；
cron 定时 → 概率窗口调度。

一句话：骨架留着，灵魂换了。
