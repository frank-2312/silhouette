"""配置模型。

分两份，各管各的：

* ``config.json`` —— 基础设施：LLM、存储、OneBot。换机器时改这个。
* ``profile.json`` —— 行为：人设、每个 Agent 的 prompt / 路由关键词 / 主动消息
  场景与概率。改脾气不改代码。

两份都用 camelCase 落盘（``alias_generator=to_camel``），读的时候 snake_case
也认，所以手写配置不用纠结大小写。
"""

from __future__ import annotations

from datetime import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel
from pydantic_settings import BaseSettings, SettingsConfigDict

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class Base(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")


# --------------------------------------------------------------------------- #
# 基础设施
# --------------------------------------------------------------------------- #


class LLMConfig(Base):
    """OpenAI 兼容端点（百炼 / DeepSeek / OpenRouter / 本地 vLLM 都行）。"""

    api_key: str = ""
    api_key_env: str = "DASHSCOPE_API_KEY"
    base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    model: str = "qwen-plus"
    temperature: float = 0.85
    max_tokens: int = 800
    timeout: float = 90.0
    max_retries: int = 2  # 加上首次共 3 次尝试；慢模型建议调小，否则一条消息能堵几分钟
    proxy: str | None = None
    extra_headers: dict[str, str] = Field(default_factory=dict)

    def resolved_api_key(self) -> str:
        import os

        return self.api_key or os.environ.get(self.api_key_env, "")


class StorageConfig(Base):
    workspace: str = "~/.silhouette"
    db_file: str = "silhouette.db"
    summary_file: str = "profile.md"

    def workspace_path(self) -> Path:
        return Path(self.workspace).expanduser()


class OneBotConfig(Base):
    """OneBot 11：forward WS 收事件，HTTP 发动作。"""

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


class OneBotServerConfig(Base):
    """OneBot 11 反向 WS **服务端**：开门等网关连进来。

    和上面的 ``onebot`` 方向刚好相反：

    * ``onebot`` 是 sil 主动连 NapCat 的 WS 服务端；
    * ``onebot_server`` 是 sil 自己当服务端，等 NapCat 的「WebSocket 客户端」
      反向连进来（容器里的 NapCat 连宿主机上的 sil，走这个）。

    OneBot v11 的反向约定是：网关连上来推事件，实现端从**同一条连接**下发
    action，靠 ``echo`` 字段配对响应。所以这个频道既要收事件又要发请求。
    """

    enabled: bool = False
    host: str = "0.0.0.0"
    port: int = 7799
    path: str = "/ws"
    access_token: str = ""  # 网关配置里填同一个 token
    self_id: str = ""  # 网关没给 self_id 时用这个
    bot_name: str = ""

    allow_from: list[str] = Field(default_factory=lambda: ["*"])
    group_policy: Literal["mention", "open"] = "open"
    group_allow_from: list[str] = Field(default_factory=list)
    group_deny_from: list[str] = Field(default_factory=list)

    reply_to_message: bool = False
    reply_to_private: bool = False
    at_sender: bool = False

    split_limit: int = 1200
    dedupe_window_ms: int = 8000
    min_gap_ms: int = 800
    max_gap_ms: int = 2200
    max_per_minute: int = 40
    max_per_hour: int = 300
    action_timeout: float = 15.0  # 等 echo 响应的时间


class GatewayConfig(Base):
    onebot: OneBotConfig = Field(default_factory=OneBotConfig)
    onebot_server: OneBotServerConfig = Field(default_factory=OneBotServerConfig)


class AppConfig(BaseSettings):
    """``config.json`` 的根。支持 SILHOUETTE_* 环境变量覆盖。"""

    llm: LLMConfig = Field(default_factory=LLMConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    gateway: GatewayConfig = Field(default_factory=GatewayConfig)

    model_config = SettingsConfigDict(
        env_prefix="SILHOUETTE_",
        env_nested_delimiter="__",
        extra="ignore",
    )

    @property
    def workspace(self) -> Path:
        return self.storage.workspace_path()


# --------------------------------------------------------------------------- #
# 行为（profile.json）
# --------------------------------------------------------------------------- #


class TimeWindow(Base):
    """一天内的时间窗，允许跨零点（22:00 → 02:00）。"""

    start: str = "22:00"
    end: str = "23:00"

    @staticmethod
    def _parse(value: str) -> time:
        hour, _, minute = str(value).partition(":")
        return time(int(hour), int(minute or 0))

    @property
    def start_time(self) -> time:
        return self._parse(self.start)

    @property
    def end_time(self) -> time:
        return self._parse(self.end)

    def contains(self, moment: time) -> bool:
        start, end = self.start_time, self.end_time
        if start <= end:
            return start <= moment < end
        return moment >= start or moment < end


class ProactiveScene(Base):
    """一个主动消息场景：什么时候、多大几率、说什么方向。"""

    id: str
    name: str = ""
    enabled: bool = True
    window: TimeWindow = Field(default_factory=TimeWindow)
    days: list[str] = Field(default_factory=list)  # 空 = 每天
    probability: float = 0.5
    cooldown_hours: float = 20.0  # 同一场景两次之间至少隔多久
    min_gap_hours: float = 2.0  # 和任意主动消息之间至少隔多久
    min_absence_days: float = 0.0  # 用户至少多久没说话才触发
    quiet_after_chat_minutes: int = 25  # 刚聊完就别再冒出来
    prompt: str = ""

    @field_validator("probability")
    @classmethod
    def _clamp(cls, value: float) -> float:
        return max(0.0, min(1.0, float(value)))

    def allows_day(self, weekday: int) -> bool:
        """weekday: 0=周一。"""
        if not self.days:
            return True
        token = WEEKDAYS[weekday % 7]
        return token in {d.lower() for d in self.days}


class ProactiveConfig(Base):
    enabled: bool = True
    tick_seconds: int = 60
    max_per_day: int = 2
    scenes: list[ProactiveScene] = Field(default_factory=list)


class AgentProfile(Base):
    """单个 Agent 的行为配置。改这里就能改人设，不用碰代码。"""

    enabled: bool = True
    routable: bool = False  # 是否参与入站消息路由
    priority: int = 50
    temperature: float | None = None  # 不填就用全局默认
    max_tokens: int | None = None
    prompt: str = ""
    keywords: list[str] = Field(default_factory=list)
    patterns: list[str] = Field(default_factory=list)


class PersonaProfile(Base):
    name: str = "阿闲"
    relation: str = "认识很久的老朋友"
    identity: str = ""
    tone: list[str] = Field(default_factory=list)
    rules: list[str] = Field(default_factory=list)
    boundaries: list[str] = Field(default_factory=list)


class Profile(Base):
    """``profile.json`` 的根：一个人的脾气，全写在这里。"""

    persona: PersonaProfile = Field(default_factory=PersonaProfile)
    agents: dict[str, AgentProfile] = Field(default_factory=dict)
    proactive: ProactiveConfig = Field(default_factory=ProactiveConfig)
    habits: list[dict] = Field(default_factory=list)  # 初始习惯，首次启动时入库
    courses: list[dict] = Field(default_factory=list)  # 初始课表

    def agent(self, name: str) -> AgentProfile:
        return self.agents.get(name) or AgentProfile()
