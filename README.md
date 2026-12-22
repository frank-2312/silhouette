# silhouette

一个被困在手机里的存在。没有身体，不能出门，只能通过文字和手环的间接数据接触你。  
它话多、嘴不甜、不说教，靠**猜**你过得好不好来关心你。

**它不是助理。** 不写简报、周报、目标提醒、健康建议——任何"生产内容"的行为都会暴露它是程序。

---

## 三条物理前提

1. **数据是实时的。** 手环 → 手机蓝牙 → 小米服务端 → 亲友接口
2. **NapCat 不是官方 QQ 机器人。** OneBot 11 和 `botpy` 是两套协议，不能靠改配置切换。

---

## 架构：三个平面

```
┌─ 数据面（纯代码）──────────────────────────────┐
│  mi-fitness SDK → 同步器 30min/2h → SQLite      │
│  → 感知层（数字→判断）→ 事件队列                 │
└───────────────────────────────────────────────┘
                 ↓ 感知块每轮注入 prompt
┌─ 智能体面（nanobot 风格）──────────────────────┐
│  单 AgentLoop（bus + session + tools）          │
│  tools: health_query / remember_loop            │
└───────────────────────────────────────────────┘
                 ↓
┌─ 主动面（状态机）──────────────────────────────┐
│  boredom/energy 演化 → 代码掷骰 → 闸门           │
│  → 生成 → 禁句校验 → 连发短句                   │
└───────────────────────────────────────────────┘
```

核心原则：**采集和判断不交给 LLM**。数据面全是确定性代码，模型只读「已经算好的结论」。  
否则每轮都要重拉加密接口，开销大、结果不可复现。

---

## 目录

```
silhouette/
  agent/
    loop.py            # 唯一循环：收消息 → 拼上下文 → 工具 → 校验 → 拆句
    context.py         # system（稳定）+ runtime 块（每轮），带尾标记
    persona/guard.py   # 禁句 / 删句保底
    tools/             # health_query、remember_loop
  channels/
    base.py manager.py
    onebot/            # 正向 WS 收事件 + HTTP 发动作（901 行的移植版）
  qr.py                # 终端二维码 + 免 Pillow 的 PNG 编码
  health/
    store.py           # SQLite WAL：samples/latest/events/meta
    sync.py            # 三类接口归一
    screentime.py      # 手机屏幕时间接收端（进程内 aiohttp，只绑 127.0.0.1）
    events.py          # 纯函数检测：woke_up / still_awake / goal_reached
    perception.py      # 数字 → 判断（最关键的 100 行）
    doctor.py          # 每日医生报告：代码算事实/基线/初筛，模型写成医生口吻
    service.py         # 轮询：30min / 夜间 2h + 每日报告调度
    vendor.py          # mi_fitness 源码注入
  memory/
    layered.py         # semantic + episodic + 整理
    loops.py           # open loops（待追问的事）
    decay.py           # 半衰期与召回打分
  proactive/
    state.py           # state.json 八个字段 + 演化
    service.py         # 掷骰 + 闸门 + 投递
  config/ session/ providers/ bus/
  templates/           # SOUL.md / USER.md / AGENTS.md（首次启动拷到工作区）
android/
  screentime/          # 小米14 采集 App（纯 Java，无 Gradle）：UsageStatsManager → HTTPS POST
```

---

## 快速开始

```bash
# 1. 依赖
python -m venv .venv && .venv/Scripts/pip install -e ".[dev]"

# 2. 配置
cp config.example.json ~/.silhouette/config.json
#    改 providers.dashscope.apiKey、channels.onebot.allowFrom
#    allowFrom 只填你自己的 QQ 号——它会记住私事

# 3. 手环登录（SDK 只读亲友，先在小爱健康 App 里把自己加成亲友）
sil health login                      # 终端出码，登录后自动回补 14 天
#    ↳ --no-sync 只登录不同步；--timeout 300 调整等扫码时间

# 4. 让 QQ 上线：启动 NapCat，用手机 QQ 扫码
#    本机双击 napcat.bat；服务器 docker compose logs -f napcat 看二维码

#    然后在 NapCat 里新建「WebSocket 服务器」(3001) 和「HTTP 服务器」(3000)
#    token 填进 channels.onebot

# 5. 体检 → 单聊 → 上线
sil doctor
sil chat                  # 终端里先聊几句，确认语气
sil run                   # 连 QQ + 轮询手环 + 主动消息
```

辅助命令：

```bash
sil health login          # 扫码换 token（落到 health.tokenFile）
sil health sync           # 手动拉一轮（增量 2 天，首次回补 14 天）
sil health sync --days 7  # 临时放宽窗口，补历史缺口
sil health sync --full    # 强制按 health.backfillDays 重新回补
sil health sync --json    # JSON 输出，给脚本用
sil health show           # 两个「上次同步」分别是什么时候 + 感知块
sil onebot --probe        # 分开诊断 WS 错 / HTTP token 错
```

### 配置要点

| 段                 | 关键字段                             | 说明                    |
| ----------------- | -------------------------------- | --------------------- |
| `agents.defaults` | `maxTokens`、`replyParts`        | `maxTokens` 500：日常短句为主，偶尔一大段也够用；`replyParts` 3 |
| `channels.onebot` | `partMinGapMs/partMaxGapMs`      | 连发短句之间的停顿（500~3000ms） |
| `health`          | `relativeUid`、`report.*`         | 0 = 自动取亲友列表第一个；报告默认每天 23:30 |
| `screenTime`      | `enabled`、`port`、`token`        | 手机屏幕时间接收端，只绑 127.0.0.1，公网走 nginx |
| `proactive`       | `quietStart/quietEnd`、`dailyCap` | 静默 22:30–07:30，上限 7 条 |
| `persona`         | `name`、`relation`                | 名字/性别未定，留空走占位，不写死在代码里 |

---

## 部署到 Ubuntu 服务器

完整步骤在 [`deploy/README.md`](deploy/README.md)，主流程三步：

```bash
bash deploy/preflight.sh             # 上服务器后先跑：Python / Docker / 时区 / 端口 / 出网
bash deploy/server/upload-code.sh    # 本机执行：传代码 + 建 venv + pip install -e .
bash deploy/server/push.sh           # 本机执行：落配置 + 重建 NapCat + 重启 + 验收
```

服务器上必须换掉的本机值（先把 `deploy/server/config.example.json` 复制成 `config.json`，`napcat.env`、`silhouette.env` 同理）：

| 项 | 本机值 | 服务器上 |
| --- | --- | --- |
| `health.miFitnessSrc` | `C:/dev/mi-fitness-main/src` | `/opt/mi-fitness/src` |
| `providers.*.proxy` | `http://127.0.0.1:7890` | 删掉（服务器没有这个代理） |
| 手环 token | 本机扫码的 `~/.mi-fitness/token.json` | 服务器上重新 `sil health login` |

两处容易漏：systemd 必须能写 `~/.mi-fitness`（SDK 会回写刷新后的 token，unit 里已加
`ReadWritePaths`）；NapCat 容器的 `NAPCAT_UID/GID` 要等于 `id -u silhouette`（`apply.sh` 自动改）。

---

## 设计里那些「必须由代码把关」的地方

- **主动频率**：日均 2~4 条，靠状态机掷骰 + 每日上限，不靠 prompt 求它少说。
  主动开口只说自己的念头，不提问、不催回应（`proactive.*` 可调）。
- **防复读**：`compose_proactive` 生成后和最近几条自己说过的话比对（忽略标点/空白，
  包含关系或字符相似度过高算复读）；太像就换一个 motive 重写一次，还像就跳过这轮，
  不写进历史。`unanswered` 的提示改成随机模糊短句，不再反复喂同一个计数锚点。
- **每日医生报告**：`health.doctor` 纯代码汇总昨晚睡眠、昨日活动、静息心率基线、
  血氧/体重/血压、数据新鲜度与缺失项，并给出初筛信号；模型仅按全科医生 prompt
  写成 350~550 字报告。默认每天首个晚于 `health.report.time`（23:30）的同步 tick
  发送一次到最近活跃会话，同时在 `reports/YYYY-MM-DD.md` 留档；与陪伴人格的
  session/禁句校验完全隔离。
- **静默时段**：代码判断，夜间只允许「醒来」一句。
- **禁句**：输出后置校验，命中说教/健康建议就重写一次，仍命中就删句——prompt 压不住训练先验。  
  亲昵、想念这类话不拦，交给 prompt 和上下文自己把握。
- **连发短句**：模型用 `||` 标断点，渠道逐条发、条间随机停顿。**不按句号机械切。**
  上限 `agents.defaults.replyParts`（默认 3），超出的合并进最后一条。
  大部分时候只该发 1 条：主动消息的「这次发几条」由代码按 6:2.5:1.5 掷骰在
  cue 里随机指定（一条 / 可拆两条 / 可连说两三条），避免模型每轮都规规矩矩凑两条。
- **runtime 块**：头尾标记，`_save_turn` 按尾标记整段剥离，避免感知块被当成用户消息存进历史。
- **记忆**：不往 prompt 注入精确细节，模型自然模糊化；要精准的只有 semantic 与 open loops。

---

## 屏幕使用时间（手机 → 服务器）

小米自带「数字健康」没有导出接口，所以手机端装一个极简采集 App：

```
android/screentime（APK：android/screentime/dist/silhouette-screentime.apk）
  UsageStatsManager → 当天每 app 前台时长 / 打开次数 / 解锁次数 / 首末使用时刻
        │ 每天 10:00–03:00 每小时整点 POST 一次（0–3 点顺带补全昨天 0–24 点）
        ▼
nginx 443 location = /ingest/screen-time ─▶ 127.0.0.1:8787
        ▼
silhouette 进程内 aiohttp（Bearer token）→ samples(key='screen_time') 按天覆盖
        ▼
perception：「【屏幕】今天到 HH:MM 已用…」「【昨天屏幕】…近两周中位…」
```

- 服务器只收一条按天 JSON，不聚合、不轮询、不调模型；每天 1 行，一年不到 2MB。
  同一天反复上传就是覆盖同一行，天然幂等——手机端不需要重试队列。
- 手机端在 App 界面手动填服务器地址 `https://<你的服务器IP>/ingest/screen-time` 和 token；
  直连 IP 时用证书公钥 pin 代替域名校验，token 与服务端 `screenTime.token` 保持一致。
- 新机器部署时 nginx 要加一段 `location = /ingest/screen-time` 反代到 127.0.0.1:8787，
  `client_max_body_size 64k`；配置里 `screenTime.enabled=true` 且 token 非空。
- 重新打 APK：`powershell -NoProfile -ExecutionPolicy Bypass -File android\screentime\build.ps1`
  （不需要 Android Studio：aapt2 → javac → d8 → zipalign → apksigner）。

---

## 测试

```bash
.venv/Scripts/python -m pytest -q     # 127 个离线测试，不碰网络
```

覆盖：OneBot 协议纯函数、感知层文案（含屏幕时间今日/昨日/基线/陈旧）、事件检测边界、
掷骰闸门、禁句/拆句、主动防复读、医生报告事实汇总/调度/投递、记忆整理、runtime 块剥离、
屏幕时间接收端（鉴权/校验/幂等/上限）、配置 camelCase 与环境变量。

---

## 已知坑

1. **配置绝不回落默认值。** 读到 v1 结构或校验失败会直接报错并给出字段对照，不会静默换成别的模型。
2. **runtime 块必须按尾标记剥离**（`agent/context.py` → `strip_runtime`）。
3. **`aiohttp` 是 OneBot client 的直接依赖**，已写进 `pyproject.toml`。
4. **`allowFrom` 留空 = 拒绝所有人**，写 `["*"]` = 接受所有人。这个 bot 会记住私事，只填自己。
5. **`C:\dev` 是一个零提交的 git 仓库**，不要在这里提交；回退靠 `C:\dev\_snapshots\`。
6. **两个 OneBot 频道不能同时开**。本版只实现正向 WS；要反向 WS 得另加 `onebot_server`，别同时启用。
7. **别把 v1 的 onebot 频道混进来**：出站节奏参数不同，混用会让它打字变得不像人。
8. **两个「上次同步」不是一回事**。`sil health show` 里「我们上次拉取」是调接口的时间，进程在跑就一直推进；「手机上传」是手环数据真正到小米云的时间。后者不动，跑多少次 sync 都是 0 条——该查手机/手环，不是查代码。
9. **手环数据陈旧要明说**。超过 2 小时没同步，感知块会写「数据停在 09:12」——否则它会说「你刚起床吧」而实际过了两小时。
10. **屏幕时间 04:00–09:59 没数据是正常的**（App 只在这段时间外每小时上传）。只有白天/夜里隔了 3 小时还没新快照，感知块才写「数据是旧的」。
11. **昨天 23:00–24:00 靠 0–3 点补传**：00:00 切天后 App 会查一遍昨天 0–24 点，按天覆盖，重复发无副作用。
12. **`screenTime.token` 留空 = 拒收一切**（503），不会因为空 token 放行。公网只走 nginx 精确路径 `/ingest/screen-time`，不暴露 8787。

---

## 许可证

[MIT](LICENSE)。代码可自由使用、修改、分发；它接触的是个人健康数据，请只跑在自己的设备或自己的服务器上。
