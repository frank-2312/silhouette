"""silhouette 命令行。"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from pathlib import Path

# Windows 控制台默认不是 UTF-8，中文会花
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.table import Table

from silhouette import LOGO, __version__
from silhouette.config.loader import (
    default_profile_path,
    ensure_workspace,
    get_config_path,
    load_config,
    load_profile,
    save_config,
    save_profile,
)
from silhouette.config.schema import AppConfig
from silhouette.memory.db import Database
from silhouette.memory.store import MemoryStore
from silhouette.runtime import build_runtime

app = typer.Typer(name="silhouette", help=f"{LOGO} silhouette —— 数字室友", no_args_is_help=True)
console = Console()
EXIT_WORDS = {"exit", "quit", "/exit", "/quit", ":q"}


def _version(value: bool) -> None:
    if value:
        console.print(f"{LOGO} silhouette v{__version__}")
        raise typer.Exit()


def _memory_for(cfg: AppConfig) -> MemoryStore:
    """开一个带默认数据的 MemoryStore：习惯和课表按 profile.json 补齐。"""
    workspace = ensure_workspace(cfg.workspace)["root"]
    profile = load_profile(workspace)
    db = Database(workspace / cfg.storage.db_file)
    memory = MemoryStore(db, workspace, summary_file=cfg.storage.summary_file)
    memory.seed(profile)
    return memory


@app.callback()
def main(version: bool = typer.Option(None, "--version", "-v", callback=_version, is_eager=True)):
    """一个像老朋友一样记得你的私人 Agent。"""


@app.command()
def onboard():
    """初始化工作区与配置。"""
    config_path = get_config_path()
    if config_path.exists():
        if not typer.confirm(f"{config_path} 已存在，覆盖？"):
            console.print("[dim]保留原文件，只补全缺失字段[/dim]")
    config = load_config(config_path)
    save_config(config, config_path)
    console.print(f"[green]✓[/green] 配置：{config_path}")

    workspace = ensure_workspace(config.workspace)
    profile = load_profile(workspace["root"])
    save_profile(profile, workspace["root"])
    console.print(f"[green]✓[/green] 人设：{workspace['root'] / 'profile.json'}")
    console.print(f"[green]✓[/green] 工作区：{workspace['root']}")

    console.print("\n下一步：")
    console.print("  1. 在 config.json 填 llm.apiKey，或设环境变量 DASHSCOPE_API_KEY")
    console.print("  2. 改 profile.json 里的课表和习惯")
    console.print("  3. [cyan]silhouette chat[/cyan] 先在本地聊两句")
    console.print("  4. [cyan]silhouette run[/cyan] 接上 NapCat 跑起来")


@app.command()
def run(
    verbose: bool = typer.Option(False, "--verbose", help="打印调试日志"),
    config: Path = typer.Option(None, "--config", "-c", help="配置文件路径"),
):
    """启动完整服务：所有启用的频道 + 主动消息。"""
    cfg = load_config(config)
    runtime = build_runtime(cfg, verbose=verbose)
    console.print(f"{LOGO} silhouette 启动")
    console.print(runtime.describe())
    if not runtime.channels.enabled_channels:
        console.print(
            "[yellow]没有启用任何频道，只能靠 CLI。"
            "检查 gateway 下 onebot / onebotServer 的 enabled[/yellow]"
        )

    async def _main() -> None:
        # systemd stop 发的是 SIGTERM，默认会直接把进程干掉，finally 跑不到，
        # 结果是 SQLite 没 close、WS 没断开。这里显式接住，走正常退出路径。
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, RuntimeError):
                pass  # Windows 的 ProactorEventLoop 不支持，靠 Ctrl+C

        runner = asyncio.create_task(runtime.run(), name="runtime")
        waiter = asyncio.create_task(stop.wait(), name="stop-wait")
        try:
            await asyncio.wait({runner, waiter}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await runtime.shutdown()
            for task in (runner, waiter):
                if not task.done():
                    task.cancel()
            await asyncio.gather(runner, waiter, return_exceptions=True)

    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        console.print("\n[dim]已停止[/dim]")


@app.command("chat")
def chat_cmd(
    session: str = typer.Option("cli:direct", "--session", "-s", help="会话 key"),
    verbose: bool = typer.Option(False, "--verbose"),
    config: Path = typer.Option(None, "--config", "-c"),
):
    """本地交互聊天，不连任何频道。"""
    runtime = build_runtime(load_config(config), verbose=verbose)
    channel, _, chat_id = session.partition(":") if ":" in session else ("cli", "", session)
    chat_id = chat_id or "direct"

    console.print(f"{LOGO} 跟{runtime.profile.persona.name}聊天（exit 退出）\n")

    async def _loop() -> None:
        while True:
            try:
                text = await asyncio.to_thread(input, "你: ")
            except (EOFError, KeyboardInterrupt):
                console.print("\n[dim]拜拜[/dim]")
                break
            text = (text or "").strip()
            if not text:
                continue
            if text.lower() in EXIT_WORDS:
                console.print("[dim]拜拜[/dim]")
                break
            reply = await runtime.orchestrator.process_text(
                text, channel=channel, chat_id=chat_id
            )
            if reply:
                console.print(f"[cyan]{runtime.profile.persona.name}:[/cyan] {reply}")

    try:
        asyncio.run(_loop())
    finally:
        asyncio.run(runtime.shutdown())


@app.command()
def ask(
    message: str = typer.Argument(..., help="一句话"),
    config: Path = typer.Option(None, "--config", "-c"),
):
    """发一句就走（方便脚本调用）。"""
    runtime = build_runtime(load_config(config))

    async def _once() -> str:
        try:
            return await runtime.orchestrator.process_text(message)
        finally:
            await runtime.orchestrator.drain()
            await runtime.llm.close()
            runtime.memory.close()

    console.print(asyncio.run(_once()))


@app.command()
def status(config: Path = typer.Option(None, "--config", "-c")):
    """看看现在是什么状态。"""
    cfg = load_config(config)
    workspace = cfg.workspace
    ensure_workspace(workspace)
    profile = load_profile(workspace)

    console.print(f"{LOGO} silhouette v{__version__}\n")
    config_path = config or get_config_path()
    console.print(
        f"配置：{config_path} {'[green]✓[/green]' if config_path.exists() else '[red]✗[/red]'}"
    )
    console.print(f"工作区：{workspace}")
    console.print(f"模型：{cfg.llm.model} @ {cfg.llm.base_url}")
    console.print(f"密钥：{'[green]已配置[/green]' if cfg.llm.resolved_api_key() else '[red]缺失[/red]'}")
    console.print(f"人设：{profile.persona.name}（{profile.persona.relation}）")
    channels = []
    if cfg.gateway.onebot.enabled:
        channels.append(f"OneBot → {cfg.gateway.onebot.ws_url}")
    if cfg.gateway.onebot_server.enabled:
        channels.append(f"OneBot 服务端 → :{cfg.gateway.onebot_server.port}")
    console.print(f"频道：{', '.join(channels) or '[dim]未启用[/dim]'}")

    memory = _memory_for(cfg)
    table = Table(title="记忆与习惯")
    table.add_column("项目", style="cyan")
    table.add_column("数值")
    table.add_row("事实", str(len(memory.recall_facts("", limit=200))))
    table.add_row("记忆片段", str(memory.memory_total()))
    table.add_row("画像摘要", f"{len(memory.read_summary())} 字")
    table.add_row("习惯", str(len(memory.list_habits())))
    last = memory.last_user_message_at()
    table.add_row("上次说话", last.strftime("%m-%d %H:%M") if last else "—")
    console.print(table)
    memory.close()


habits_app = typer.Typer(help="习惯")
app.add_typer(habits_app, name="habits")


@habits_app.command("list")
def habits_list(config: Path = typer.Option(None, "--config", "-c")):
    """今天的进度。"""
    cfg = load_config(config)
    memory = _memory_for(cfg)
    progress = memory.habit_progress()
    if not progress:
        console.print("[dim]还没有习惯，编辑 profile.json 的 habits 字段[/dim]")
    for item in progress:
        mark = "[green]✓[/green]" if item.done else "[yellow]·[/yellow]"
        console.print(f"{mark} {item.summary()}")
    memory.close()


@habits_app.command("log")
def habits_log(
    name: str = typer.Argument(..., help="习惯名或别名"),
    amount: float = typer.Argument(..., help="数量"),
    config: Path = typer.Option(None, "--config", "-c"),
):
    """手动补一条打卡。"""
    cfg = load_config(config)
    memory = _memory_for(cfg)
    habit = memory.find_habit(name)
    if not habit:
        console.print(f"[red]没有这个习惯：{name}[/red]")
        raise typer.Exit(1)
    total = memory.log_habit(habit.id, memory.clock.today(), amount, raw="cli")
    console.print(f"[green]✓[/green] {habit.name} 今天累计 {total:g}{habit.unit}")
    memory.close()


schedule_app = typer.Typer(help="课表")
app.add_typer(schedule_app, name="schedule")


@schedule_app.command("show")
def schedule_show(
    days: int = typer.Option(3, "--days", "-d", help="看几天"),
    config: Path = typer.Option(None, "--config", "-c"),
):
    """看接下来几天有什么课。"""
    from datetime import timedelta

    from silhouette.utils import friendly_date, weekday_cn

    cfg = load_config(config)
    memory = _memory_for(cfg)
    today = memory.clock.today()
    for offset in range(max(1, days)):
        day = today + timedelta(days=offset)
        courses = memory.courses_on(day)
        agenda = memory.agenda_on(day)
        label = f"{friendly_date(day, today)}（{weekday_cn(day)}）"
        if not courses and not agenda:
            console.print(f"[dim]{label} 空[/dim]")
            continue
        console.print(f"[bold]{label}[/bold]")
        for course in courses:
            console.print(f"  {course['start']}-{course['end']} {course['name']} [dim]{course['location']}[/dim]")
        for item in agenda:
            console.print(f"  [magenta]{item['start']}[/magenta] {item['title']}")
    memory.close()


@schedule_app.command("import")
def schedule_import(
    path: Path = typer.Argument(..., help="课程 JSON 文件"),
    config: Path = typer.Option(None, "--config", "-c"),
):
    """导入课表（数组，字段 weekday/start/end/name/location）。"""
    if not path.exists():
        console.print(f"[red]文件不存在：{path}[/red]")
        raise typer.Exit(1)
    items = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(items, list):
        console.print("[red]文件必须是数组[/red]")
        raise typer.Exit(1)
    cfg = load_config(config)
    memory = _memory_for(cfg)
    count = memory.replace_courses(items)
    console.print(f"[green]✓[/green] 导入 {count} 节课")
    memory.close()


memory_app = typer.Typer(help="记忆")
app.add_typer(memory_app, name="memory")


@memory_app.command("show")
def memory_show(config: Path = typer.Option(None, "--config", "-c")):
    """看画像摘要和最近的事实。"""
    cfg = load_config(config)
    memory = _memory_for(cfg)
    summary = memory.read_summary()
    console.print(Markdown(summary) if summary else "[dim]还没有画像摘要[/dim]")
    facts = memory.recall_facts("", limit=20)
    if facts:
        console.print("\n[bold]事实[/bold]")
        for fact in facts:
            console.print(
                f"  {fact.kind}/{fact.key}: {fact.value} "
                f"[dim](权重 {fact.effective:.2f})[/dim]"
            )
    moments = memory.recent_memories(10)
    if moments:
        console.print("\n[bold]最近片段[/bold]")
        for moment in moments:
            console.print(f"  {moment.created_at:%m-%d} {moment.content}")
    memory.close()


@memory_app.command("reset")
def memory_reset(
    yes: bool = typer.Option(False, "--yes", help="确认清空"),
    config: Path = typer.Option(None, "--config", "-c"),
):
    """清空记忆（不可恢复）。"""
    if not yes:
        console.print("[yellow]会删掉全部事实、片段和摘要。加 --yes 确认。[/yellow]")
        raise typer.Exit(1)
    cfg = load_config(config)
    workspace = ensure_workspace(cfg.workspace)["root"]
    (workspace / cfg.storage.summary_file).unlink(missing_ok=True)
    db_path = workspace / cfg.storage.db_file
    db = Database(db_path)
    for table in ("facts", "memories", "habit_logs", "proactive_state", "keyvalue", "agenda"):
        db.execute(f"DELETE FROM {table}")
    db.close()
    console.print("[green]✓[/green] 记忆已清空（习惯和课表保留）")


@app.command()
def persona(config: Path = typer.Option(None, "--config", "-c")):
    """打印当前人设配置的路径，方便直接编辑。"""
    workspace = load_config(config).workspace
    path = workspace / "profile.json"
    if not path.exists():
        default_profile_path().parent.mkdir(parents=True, exist_ok=True)
        console.print(f"[yellow]{path} 不存在，执行 silhouette onboard 生成[/yellow]")
        return
    console.print(f"人设文件：[cyan]{path}[/cyan]")
    console.print("改完直接重启即可，代码不用动。")


if __name__ == "__main__":
    app()
