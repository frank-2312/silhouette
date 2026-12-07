from silhouette.config.schema import AgentProfile, Profile
from silhouette.orchestrator.router import Router


def test_routes_schedule_by_keyword(profile):
    router = Router(profile)
    assert router.route("今天有课吗").agent == "schedule"
    assert router.route("明天第3-4节啥课来着").agent == "schedule"


def test_routes_habit_query_but_not_checkin(profile):
    router = Router(profile)
    assert router.route("习惯进度怎么样了").agent == "habit"
    # 正常打卡交给 ChatAgent 接话，HabitAgent 只在 observe 里记录
    assert router.route("今天引体做了15个").agent == "chat"


def test_falls_back_to_chat(profile):
    router = Router(profile)
    result = router.route("今天好累啊")
    assert result.agent == "chat"
    assert result.confident is False


def test_priority_breaks_ties():
    profile = Profile.model_validate(
        {
            "agents": {
                "chat": {"enabled": True, "priority": 10},
                "habit": {
                    "enabled": True,
                    "routable": True,
                    "priority": 80,
                    "keywords": ["进度"],
                },
                "schedule": {
                    "enabled": True,
                    "routable": True,
                    "priority": 70,
                    "keywords": ["进度"],
                },
            }
        }
    )
    assert Router(profile).route("进度").agent == "habit"


def test_disabled_or_non_routable_agent_is_ignored():
    profile = Profile.model_validate(
        {
            "agents": {
                "chat": {"enabled": True},
                "habit": {
                    "enabled": True,
                    "routable": False,
                    "keywords": ["进度"],
                },
            }
        }
    )
    assert Router(profile).route("进度").agent == "chat"


def test_bad_regex_does_not_crash():
    profile = Profile.model_validate(
        {"agents": {"chat": {"enabled": True, "routable": True, "patterns": ["(["]}}}
    )
    assert Router(profile).route("随便").agent == "chat"


def test_agent_settings_default():
    assert AgentProfile().enabled is True
    assert AgentProfile().routable is False
