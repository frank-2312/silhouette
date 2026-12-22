"""配置模型。

骨架沿用 nanobot（camelCase 落盘、``SILHOUETTE_*`` 环境变量覆盖），新增了三个
本项目特有的配置块：

* ``health``    —— 手环数据面（轮询节奏、SQLite、SDK 源码路径）
* ``proactive`` —— 主动消息的闸门（静默时段、每日上限、掷骰区间）
* ``persona``   —— 名字/性别/关系，未定项都留空占位，不在代码里写死

``extra="ignore"`` 且字段都有默认值，所以旧配置文件不会把程序炸掉；但
``sil doctor`` 会把「配了但没生效」的东西打出来。
"""

from __future__ import annotations

from datetime import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel
from pydantic_settings import BaseSettings, SettingsConfigDict


class Base(BaseModel):
    """同时接受 camelCase 与 snake_case。"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")


# --------------------------------------------------------------------------- #
# 智能体 / 模型
# --------------------------------------------------------------------------- #


class AgentDefaults(Base):
    """单 AgentLoop 的默认参数。

    ``max_tokens`` 压到 500 左右：回复以短句为主，给多了模型就容易写小作文。
    但长度不固定：偶尔一大段也放得下，节奏靠 prompt 管，不靠砍上限。

    ``reply_parts`` 是连发短句上限，3 条封顶。大部分时候模型应该只发 1 条；
    给到 3 是为了偶发的两三条，不是让它每轮凑满。
    """

    workspace: str = "~/.silhouette"
    model: str = "qwen-plus"
    provider: str = "auto"  # auto / custom / dashscope / deepseek / openrouter
    temperature: float = 0.9
    max_tokens: int = 500
    max_tool_iterations: int = 4
    memory_window: int = 60
    consolidate_after: int = 40  # 未整理的消息攒到多少条就整理一次
    reply_parts: int = 3  # 连发短句上限；偶尔两三条可以，每轮凑满就假了
    part_max_chars: int = 30  # 单条软上限，超了让模型自己收敛


class AgentsConfig(Base):
    defaults: AgentDefaults = Field(default_factory=AgentDefaults)


class ProviderConfig(Base):
    api_key: str = ""
    api_base: str | None = None
    proxy: str | None = None  # 本机代理（仅当请求必须走代理时填）
    extra_headers: dict[str, str] = Field(default_factory=dict)


class ProvidersConfig(Base):
    custom: ProviderConfig = Field(default_factory=ProviderConfig)
    dashscope: ProviderConfig = Field(default_factory=ProviderConfig)
    deepseek: ProviderConfig = Field(default_factory=ProviderConfig)
    openrouter: ProviderConfig = Field(default_factory=ProviderConfig)


# --------------------------------------------------------------------------- #
# 渠道
# --------------------------------------------------------------------------- #


class OneBotConfig(Base):
    """OneBot 11 正向 WS：我们连 NapCat，WS 收事件、HTTP 发动作。

    出站参数是按「连发短句」调过的，别随手改：``min_gap_ms``/``max_gap_ms``
    决定同一轮多条之间的呼吸感，``max_per_minute`` 是本地防撞墙。
    """

    enabled: bool = False
    ws_url: str = "ws://127.0.0.1:3001"
    http_url: str = "http://127.0.0.1:3000"
    access_token: str = ""
    http_access_token: str = ""
    self_id: str = ""
    bot_name: str = ""

    allow_from: list[str] = Field(default_factory=lambda: ["*"])
    group_policy: Literal["mention", "open"] = "open"
    group_allow_from: list[str] = Field(default_factory=list)
    group_deny_from: list[str] = Field(default_factory=list)

    reply_to_message: bool = False
    reply_to_private: bool = False
    at_sender: bool = False
    send_progress: bool = False

    split_limit: int = 1200
    dedupe_window_ms: int = 8000
    min_gap_ms: int = 800
    max_gap_ms: int = 2200
    max_per_minute: int = 40
    max_per_hour: int = 300
    heartbeat: int = 30

    # 连发短句：两条之间的真实停顿（人打字不是匀速的）
    part_min_gap_ms: int = 500
    part_max_gap_ms: int = 3000


class ChannelsConfig(Base):
    send_progress: bool = False  # 工具进度不外发，露馅
    send_tool_hints: bool = False
    onebot: OneBotConfig = Field(default_factory=OneBotConfig)


# --------------------------------------------------------------------------- #
# 数据面
# --------------------------------------------------------------------------- #


class DoctorReportConfig(Base):
    """每日医生报告。陪伴人格和医生是两套 prompt，别混。"""

    enabled: bool = True
    time: str = "23:30"  # 当天第一次同步 tick 晚于这个点就生成并发送
    lookback_days: int = 7
    temperature: float = 0.35
    max_tokens: int = 1200

    @staticmethod
    def _parse(value: str) -> time:
        hour, _, minute = str(value).partition(":")
        return time(int(hour), int(minute or 0))

    @property
    def report_time(self) -> time:
        return self._parse(self.time)


class HealthConfig(Base):
    enabled: bool = False
    relative_uid: int = 0  # 0 = 取亲友列表里的第一个
    token_file: str = "~/.mi-fitness/token.json"
    db_file: str = "health.db"
    mi_fitness_src: str = ""  # 留空则自动找

    day_interval_minutes: int = 30
    night_interval_minutes: int = 120
    backfill_days: int = 14
    sync_days: int = 2

    stale_hours: float = 2.0  # 超过这个时间没更新，感知块要明说陈旧
    report: DoctorReportConfig = Field(default_factory=DoctorReportConfig)

    def token_path(self) -> Path:
        return Path(self.token_file).expanduser()


class ScreenTimeConfig(Base):
    """手机屏幕使用时间上传（最小版）：手机每小时 POST 一次当天累计快照。

    监听只绑 127.0.0.1，公网由 nginx 反代；token 为空一律拒绝。
    """

    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 8787
    token: str = ""
    max_body_bytes: int = 65536


# --------------------------------------------------------------------------- #
# 人格 / 主动
# --------------------------------------------------------------------------- #


class PersonaConfig(Base):
    """未定项全部留空，由 SOUL.md 承接占位。"""

    name: str = ""
    gender: str = ""  # "" / "female" / "male"
    relation: str = "接近恋人"
    user_alias: str = "他"


class ProactiveConfig(Base):
    enabled: bool = True

    quiet_start: str = "22:30"
    quiet_end: str = "07:30"
    allow_wake_quote: bool = True  # 夜间只允许「醒来」这一句，不发闲聊

    daily_cap: int = 7  # 目标 4~6，留余量
    tick_min_minutes: int = 20
    tick_max_minutes: int = 60

    min_gap_minutes: int = 50  # 两条主动消息之间
    quiet_after_chat_minutes: int = 20  # 刚聊完别立刻冒出来

    base_probability: float = 0.22
    boredom_gain: float = 0.45  # 无聊对概率的贡献上限
    night_probability_cap: float = 0.0

    @staticmethod
    def _parse(value: str) -> time:
        hour, _, minute = str(value).partition(":")
        return time(int(hour), int(minute or 0))

    @property
    def quiet_start_time(self) -> time:
        return self._parse(self.quiet_start)

    @property
    def quiet_end_time(self) -> time:
        return self._parse(self.quiet_end)

    def in_quiet_hours(self, moment: time) -> bool:
        start, end = self.quiet_start_time, self.quiet_end_time
        if start <= end:
            return start <= moment < end
        return moment >= start or moment < end


class MemoryConfig(Base):
    semantic_file: str = "memory/MEMORY.md"
    episodic_file: str = "memory/HISTORY.md"
    loops_file: str = "memory/open_loops.json"
    semantic_max_chars: int = 3000
    loops_in_prompt: int = 6


class ToolsConfig(Base):
    """只提供健康查询、「记住这件事」和可选的定时任务；不做文件/shell。"""

    enable_health_tool: bool = True
    enable_memory_tool: bool = True
    # 默认关：定时任务会开第二个主动消息源，只有明确需要时才打开
    enable_cron_tool: bool = False
    cron_max_jobs: int = 20
    cron_store_file: str = "cron/jobs.json"  # 相对 workspace


# --------------------------------------------------------------------------- #
# 根
# --------------------------------------------------------------------------- #

_DEFAULT_BASES = {
    "dashscope": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "custom": "",
}

_ENV_KEYS = {
    "dashscope": "DASHSCOPE_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "custom": "OPENAI_API_KEY",
}


class Config(BaseSettings):
    """``config.json`` 的根。"""

    agents: AgentsConfig = Field(default_factory=AgentsConfig)
    channels: ChannelsConfig = Field(default_factory=ChannelsConfig)
    providers: ProvidersConfig = Field(default_factory=ProvidersConfig)
    health: HealthConfig = Field(default_factory=HealthConfig)
    screen_time: ScreenTimeConfig = Field(default_factory=ScreenTimeConfig, alias="screenTime")
    proactive: ProactiveConfig = Field(default_factory=ProactiveConfig)
    persona: PersonaConfig = Field(default_factory=PersonaConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)

    model_config = SettingsConfigDict(
        env_prefix="SILHOUETTE_",
        env_nested_delimiter="__",
        extra="ignore",
        populate_by_name=True,
    )

    @property
    def workspace_path(self) -> Path:
        return Path(self.agents.defaults.workspace).expanduser()

    # ------------------------------------------------------------------ #

    def pick_provider(self) -> tuple[str, ProviderConfig]:
        """选出真正要用的 provider。

        ``provider="auto"`` 时按固定顺序找第一个有 key 的；环境变量也算，
        否则「config 里没写 key 但 shell 里 export 了」会莫名其妙回落默认模型。
        """
        name = (self.agents.defaults.provider or "auto").strip().lower()
        if name != "auto":
            return name, getattr(self.providers, name, ProviderConfig())
        import os

        for candidate in ("custom", "dashscope", "deepseek", "openrouter"):
            provider = getattr(self.providers, candidate)
            if provider.api_key or os.environ.get(_ENV_KEYS[candidate]):
                return candidate, provider
        return "custom", self.providers.custom

    def api_key(self) -> str:
        import os

        name, provider = self.pick_provider()
        return provider.api_key or os.environ.get(_ENV_KEYS[name], "")

    def api_base(self) -> str:
        name, provider = self.pick_provider()
        return (provider.api_base or _DEFAULT_BASES.get(name) or "").rstrip("/")

    def requires_relogin_hint(self) -> bool:
        return not self.api_key()

    @field_validator("persona")
    @classmethod
    def _strip_persona(cls, value: PersonaConfig) -> PersonaConfig:
        if value.name:
            value.name = value.name.strip()
        return value
