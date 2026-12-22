"""CLI。

* ``sil run``      完整运行（渠道 + Agent + 主动 + 手环）
* ``sil chat``     只跟它说话，不连 QQ
* ``sil health``   手动同步 / 看感知块
* ``sil cron``     查看/添加/取消定时任务
* ``sil onebot``   通道诊断（``--probe`` 分开报 WS 错和 HTTP 错）
* ``sil doctor``   体检：配置、key、SDK、工作区
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime

# Windows 控制台默认 GBK，中文日志会炸
if sys.platform == "win32":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass

import typer
from rich.console import Console
from rich.table import Table

from silhouette import __logo__, __version__
from silhouette.config.loader import ConfigError, describe_config, load_config
from silhouette.config.paths import ensure_workspace, sync_workspace_templates

app = typer.Typer(
    name="sil",
    help=f"{__logo__} silhouette —— 一个被困在手机里的人",
    no_args_is_help=True,
)
console = Console()


def _load(config_path: str | None):
    try:
        return load_config(config_path)
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2)


# --------------------------------------------------------------------------- #
# run
# --------------------------------------------------------------------------- #


@app.command()
def run(
    config: str | None = typer.Option(None, "--config", "-c", help="配置文件路径"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="打开 DEBUG 日志"),
) -> None:
    """完整运行：连 NapCat、轮询手环、该说话时说话。"""
    from silhouette.runtime import build_runtime

    cfg = _load(config)
    runtime = build_runtime(cfg, verbose=verbose)
    console.print(f"[green]{__logo__} silhouette {__version__}[/green]")
    console.print(runtime.describe())
    if cfg.health.enabled and not cfg.health.token_path().exists():
        console.print("[yellow]手环还没登录：sil health login（现在跑也能跑，只是它看不到你）[/yellow]")
    console.print("[dim]Ctrl+C 退出[/dim]")

    async def _main() -> None:
        try:
            await runtime.run()
        finally:
            await runtime.shutdown()

    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        console.print("\n[dim]收到中断，正在收尾…[/dim]")


# --------------------------------------------------------------------------- #
# chat
# --------------------------------------------------------------------------- #


@app.command()
def chat(
    config: str | None = typer.Option(None, "--config", "-c", help="配置文件路径"),
    session: str = typer.Option("cli:direct", "--session", "-s", help="会话 key"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="打开 DEBUG 日志"),
) -> None:
    """在终端里跟它说话（不连 QQ，也不主动发消息）。"""
    from silhouette.runtime import build_runtime

    cfg = _load(config)
    runtime = build_runtime(cfg, verbose=verbose)
    console.print(f"[green]{__logo__} silhouette {__version__}[/green]（exit 退出）")

    async def _main() -> None:
        try:
            while True:
                try:
                    text = await asyncio.to_thread(input, "\n你 > ")
                except (EOFError, KeyboardInterrupt):
                    console.print("\n[dim]走了。[/dim]")
                    break
                text = text.strip()
                if not text:
                    continue
                if text.lower() in {"exit", "quit", "/exit", "/quit", ":q"}:
                    console.print("[dim]走了。[/dim]")
                    break
                reply = await runtime.agent.process_direct(
                    text,
                    session_key=session,
                    channel="cli",
                    chat_id=session.split(":", 1)[-1],
                )
                if not reply:
                    console.print("[dim]（它没说话）[/dim]")
                    continue
                for part in runtime.agent.split_reply(reply):
                    console.print(f"[cyan]它 >[/cyan] {part}")
        finally:
            await runtime.shutdown()

    asyncio.run(_main())


# --------------------------------------------------------------------------- #
# cron
# --------------------------------------------------------------------------- #


cron_app = typer.Typer(help="定时任务（用户明确说了时间才用）", no_args_is_help=True)
app.add_typer(cron_app, name="cron")


def _cron_service(config_path: str | None):
    from silhouette.cron.service import CronService

    cfg = _load(config_path)
    workspace = ensure_workspace(cfg.workspace_path)
    service = CronService(
        workspace / cfg.tools.cron_store_file,
        max_jobs=cfg.tools.cron_max_jobs,
    )
    return cfg, service


@cron_app.command("list")
def cron_list(
    config: str | None = typer.Option(None, "--config", "-c", help="配置文件路径"),
) -> None:
    """看看记了哪些要等的事。"""
    _, service = _cron_service(config)
    jobs = service.list_jobs(include_disabled=True)
    if not jobs:
        console.print("没记着要等的事。")
        return
    for job in jobs:
        when = datetime.fromtimestamp((job.state.next_run_at_ms or 0) / 1000)
        state = job.state.last_status or "待触发"
        mark = "开" if job.enabled else "停"
        console.print(
            f"[cyan]{job.id}[/cyan]  {job.payload.message}  |  {when:%m-%d %H:%M}  |  {state}  |  {mark}"
        )


@cron_app.command("add")
def cron_add(
    message: str = typer.Argument(..., help="到点要说的话"),
    minutes: int | None = typer.Option(None, "--in", "-i", help="多少分钟后（一次性）"),
    at: str | None = typer.Option(None, "--at", "-a", help="ISO 时刻，如 2026-11-26T09:00"),
    to: str | None = typer.Option(None, "--to", help="chat_id；不填发给最近活跃会话"),
    channel: str | None = typer.Option(None, "--channel", help="渠道；不填自动选"),
    config: str | None = typer.Option(None, "--config", "-c", help="配置文件路径"),
) -> None:
    """手工记一件（一般是给用户自己用的；模型走 cron 工具）。"""
    from silhouette.cron.service import now_ms
    from silhouette.cron.types import CronSchedule
    from silhouette.utils import TZ_CN

    if not minutes and not at:
        console.print("[red]要给 --in 或 --at[/red]")
        raise typer.Exit(code=2)
    _, service = _cron_service(config)
    if at:
        try:
            moment = datetime.fromisoformat(at)
        except ValueError:
            console.print("[red]--at 用 2026-11-26T09:00 这种格式[/red]")
            raise typer.Exit(code=2)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=TZ_CN)
        schedule = CronSchedule(kind="at", at_ms=int(moment.timestamp() * 1000))
    else:
        schedule = CronSchedule(kind="at", at_ms=now_ms() + int(minutes or 1) * 60_000)
    try:
        job = service.add_job(
            name=message[:40],
            schedule=schedule,
            message=message,
            channel=channel or "",
            to=to or "",
        )
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2)
    console.print(f"记下了：{job.id} — {message}")


@cron_app.command("remove")
def cron_remove(
    job_id: str = typer.Argument(...),
    config: str | None = typer.Option(None, "--config", "-c", help="配置文件路径"),
) -> None:
    """取消一件。"""
    _, service = _cron_service(config)
    console.print("取消了。" if service.remove_job(job_id) else "没找到这个。")


@cron_app.command("run")
def cron_run(
    job_id: str = typer.Argument(...),
    config: str | None = typer.Option(None, "--config", "-c", help="配置文件路径"),
) -> None:
    """立刻跑一次（不重置它的下次时间之外的东西）。"""
    _, service = _cron_service(config)
    ok = asyncio.run(service.run_job(job_id, force=True))
    console.print("跑完了。" if ok else "没找到这个。")


# --------------------------------------------------------------------------- #
# health
# --------------------------------------------------------------------------- #


health_app = typer.Typer(help="手环数据面", no_args_is_help=True)
app.add_typer(health_app, name="health")


@health_app.command("login")
def health_login(
    config: str | None = typer.Option(None, "--config", "-c", help="配置文件路径"),
    timeout: int = typer.Option(300, "--timeout", help="等扫码的秒数"),
    sync: bool = typer.Option(True, "--sync/--no-sync", help="登录成功后立刻同步一次"),
) -> None:
    """扫码登录小米账号，token 直接落到配置指定的位置。"""
    from silhouette.health.login import (
        HealthLoginError,
        build_qr,
        login_with_qr,
        render_terminal,
        save_png,
    )

    cfg = _load(config)
    workspace = ensure_workspace(cfg.workspace_path)
    token_path = cfg.health.token_path()
    console.print(f"token 会保存到 [bold]{token_path}[/bold]")

    async def show_qr(image_url: str, login_url: str) -> None:
        console.print("\n[bold]用小米运动健康 App 扫码[/bold]（账号设置 → 扫一扫）\n")
        if login_url:
            qr = build_qr(login_url)
            console.print(render_terminal(qr))
            png = save_png(qr, token_path.parent / "qr-login.png")
            console.print(f"\n二维码图片：{png}")
            console.print(f"链接：{login_url}")
        if image_url:
            console.print(f"官方二维码图：{image_url}")
        console.print(f"\n[dim]等你扫码，最多 {timeout} 秒…[/dim]")

    async def main() -> int:
        try:
            user_id = await login_with_qr(cfg, on_qr=show_qr, max_wait=timeout)
        except HealthLoginError as exc:
            console.print(f"[red]{exc}[/red]")
            return 1
        console.print(f"[green]登录成功[/green] user_id={user_id}")
        console.print(f"token：{token_path}")
        await _show_relatives(token_path)

        from silhouette.health.store import HealthStore
        from silhouette.health.sync import HealthAuthError, HealthSync

        store = HealthStore(workspace / cfg.health.db_file)
        try:
            if sync:
                console.print("[dim]首次同步会回补 14 天，慢一点是正常的…[/dim]")
                try:
                    result = await HealthSync(cfg, store).sync_once()
                except HealthAuthError as exc:
                    console.print(f"[red]同步失败：{exc}[/red]")
                    return 1
                console.print(
                    f"[green]同步完成[/green] uid={result.uid} "
                    f"样本 {result.samples_written} 条，指标 {', '.join(result.latest_keys) or '无'}"
                )
                console.print("[dim]下一步：sil health show 看看它现在怎么描述你。[/dim]")
        finally:
            store.close()
        return 0

    raise typer.Exit(code=asyncio.run(main()))


async def _show_relatives(token_path) -> None:
    """登录后立刻把亲友列表打出来——分享没开是下一步最常见的坑。"""
    try:
        from mi_fitness import MiHealthClient
        from mi_fitness.client.relatives import get_relatives

        members = await get_relatives(MiHealthClient.from_token(token_path))
    except Exception as exc:
        console.print(f"[yellow]亲友列表没拉下来（不影响登录）：{exc}[/yellow]")
        return

    if not members:
        console.print(
            "[yellow]亲友列表是空的[/yellow]。用另一个小米号把自己加为亲友，"
            "并在 App 里授权共享睡眠/步数/心率，否则读不到任何数据。"
        )
        return

    table = Table(title="亲友（SDK 只能读他们共享的数据）")
    table.add_column("uid")
    table.add_column("备注")
    table.add_column("最近同步")
    for member in members:
        table.add_row(
            str(member.relative_uid),
            member.relative_note or "—",
            "有" if member.latest_data_time else "没有",
        )
    console.print(table)
    console.print("[dim]多位亲友时用 health.relativeUid 指定；留 0 取第一个。[/dim]")


@health_app.command("sync")
def health_sync(
    config: str | None = typer.Option(None, "--config", "-c", help="配置文件路径"),
    days: int = typer.Option(0, "--days", "-d", help="拉多少天（0 = 按配置：首次回补，之后 2 天）"),
    full: bool = typer.Option(False, "--full", help="强制重新回补 health.backfillDays"),
    as_json: bool = typer.Option(False, "--json", help="只输出 JSON，给脚本用"),
) -> None:
    """手动拉一轮数据。没新数据时告诉你卡在哪一头。"""
    from silhouette.health.report import hints, read_state, rows
    from silhouette.health.store import HealthStore
    from silhouette.health.sync import HealthAuthError, HealthSync

    cfg = _load(config)
    workspace = ensure_workspace(cfg.workspace_path)
    store = HealthStore(workspace / cfg.health.db_file)

    try:
        try:
            result = asyncio.run(HealthSync(cfg, store).sync_once(days=days or None, full=full))
        except HealthAuthError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1)
        state = read_state(store, window_days=cfg.health.sync_days)
        tips = hints(state, result, cfg.health)
    finally:
        store.close()

    if as_json:
        import json
        from dataclasses import asdict

        typer.echo(
            json.dumps(
                {"result": asdict(result), "state": asdict(state), "hints": tips},
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    table = Table(title="同步")
    table.add_column("项")
    table.add_column("值")
    for key, value in rows(state, result):
        table.add_row(key, value)
    console.print(table)

    if result.samples_written == 0:
        console.print("[yellow]这次没有新数据。[/yellow]")
    for tip in tips:
        console.print(f"[yellow]·[/yellow] {tip}")
    if not tips:
        console.print("[dim]下一步：sil health show 看看它现在怎么描述你。[/dim]")


@health_app.command("show")
def health_show(
    config: str | None = typer.Option(None, "--config", "-c", help="配置文件路径"),
) -> None:
    """看现在感知层会往 prompt 里写什么，以及两个「上次同步」分别是什么时候。"""
    from silhouette.health.perception import Perception
    from silhouette.health.report import read_state, rows
    from silhouette.health.store import HealthStore

    cfg = _load(config)
    workspace = ensure_workspace(cfg.workspace_path)
    store = HealthStore(workspace / cfg.health.db_file)
    perception = Perception(store, cfg.health)
    text = perception.text()
    counts = store.counts()

    state = read_state(store, window_days=cfg.health.sync_days)
    table = Table(title="同步状态")
    table.add_column("项")
    table.add_column("值")
    for key, value in rows(state):
        table.add_row(key, value)
    console.print(table)

    console.print("[bold]感知块：[/bold]")
    console.print(text or "[dim]（空——没有数据，或数据太旧）[/dim]")
    console.print(
        f"\n[dim]样本 {counts['samples']} 条 / 待消费事件 {counts['pending_events']} 个"
        f" / 指标 {counts['latest']} 项 / 指纹 {store.fingerprint() or '—'}[/dim]"
    )
    events = store.pending_events(limit=5)
    if events:
        console.print("[bold]待消费事件：[/bold]")
        for event in events:
            console.print(f"  #{event.id} {event.kind}（{event.priority}）")
    store.close()


@health_app.command("report")
def health_report(
    config: str | None = typer.Option(None, "--config", "-c", help="配置文件路径"),
    save: bool = typer.Option(False, "--save", help="同时写入 工作区/reports/YYYY-MM-DD.md"),
) -> None:
    """预览今天的医生视角健康报告（只打印，不发 QQ）。"""
    from silhouette.health.doctor import DoctorReportService
    from silhouette.health.store import HealthStore
    from silhouette.providers import build_provider
    from silhouette.utils import now_cn

    cfg = _load(config)
    workspace = ensure_workspace(cfg.workspace_path)
    store = HealthStore(workspace / cfg.health.db_file)
    provider = build_provider(cfg)
    moment = now_cn()
    day = moment.strftime("%Y-%m-%d")

    async def _main() -> str:
        try:
            return await DoctorReportService(cfg, store, provider).generate(moment)
        finally:
            await provider.close()

    try:
        text = asyncio.run(_main())
    finally:
        store.close()
    if not text:
        console.print("[yellow]现在没有可用（或足够新）的手环数据，生成不了报告。[/yellow]")
        raise typer.Exit(code=1)
    console.print(text)
    if save:
        reports = workspace / "reports"
        reports.mkdir(parents=True, exist_ok=True)
        target = reports / f"{day}.md"
        target.write_text(text + "\n", encoding="utf-8")
        console.print(f"[dim]已写入 {target}[/dim]")


# --------------------------------------------------------------------------- #
# onebot
# --------------------------------------------------------------------------- #


@app.command()
def onebot(
    config: str | None = typer.Option(None, "--config", "-c", help="配置文件路径"),
    probe: bool = typer.Option(False, "--probe", help="连一次 NapCat，分别诊断 WS / HTTP"),
) -> None:
    """OneBot 通道诊断。"""
    cfg = _load(config)
    ob = cfg.channels.onebot
    table = Table(title="OneBot 配置")
    table.add_column("项")
    table.add_column("值")
    for key, value in (
        ("enabled", str(ob.enabled)),
        ("wsUrl", ob.ws_url),
        ("httpUrl", ob.http_url),
        ("accessToken", "已设置" if ob.access_token else "空"),
        ("httpAccessToken", "已设置" if ob.http_access_token else "（沿用 accessToken）"),
        ("allowFrom", ", ".join(ob.allow_from) or "空（会拒绝所有人）"),
        ("groupPolicy", ob.group_policy),
        ("连发间隔", f"{ob.part_min_gap_ms}~{ob.part_max_gap_ms} ms"),
    ):
        table.add_row(key, value)
    console.print(table)

    if not probe:
        console.print("[dim]加 --probe 实际连一次（会等最多 10 秒）[/dim]")
        return

    from silhouette.channels.onebot.client import (
        OneBotClient,
        OneBotHTTPError,
        OneBotNetworkError,
    )

    async def _main() -> None:
        client = OneBotClient(ob)
        await client.start()
        for _ in range(20):
            if client.connected:
                break
            await asyncio.sleep(0.5)
        if not client.connected:
            console.print("[red]WS 没连上[/red]。常见原因：")
            console.print("  1. NapCat 没开，或端口不是 wsUrl 里那个")
            console.print("  2. accessToken 和 NapCat「WebSocket 服务器」里的 token 不一致")
            console.print("  3. wsUrl 填成了 HTTP 端口")
            await client.stop()
            return
        console.print("[green]WS 已连接[/green]")
        try:
            info = await client.call("get_login_info", {})
            console.print(f"[green]HTTP 动作可用[/green] 登录为 {info}")
        except OneBotHTTPError as exc:
            console.print(f"[red]HTTP 失败（{exc.status}）[/red] {exc}")
            if exc.status == 401:
                console.print("  → httpAccessToken 不对")
            elif exc.status == 426:
                console.print("  → httpUrl 填成了 WS 端口")
        except OneBotNetworkError as exc:
            console.print(f"[red]HTTP 连不上[/red] {exc}")
        await client.stop()

    asyncio.run(_main())


# --------------------------------------------------------------------------- #
# doctor
# --------------------------------------------------------------------------- #


@app.command()
def doctor(
    config: str | None = typer.Option(None, "--config", "-c", help="配置文件路径"),
) -> None:
    """体检：配置、key、SDK、工作区、数据量。"""
    from silhouette.health.store import HealthStore
    from silhouette.health.vendor import ensure_mi_fitness

    cfg = _load(config)
    console.print(f"[bold]{__logo__} silhouette {__version__}[/bold]")
    console.print(describe_config(cfg))
    console.print()

    workspace = ensure_workspace(cfg.workspace_path)
    created = sync_workspace_templates(workspace)
    if created:
        console.print(f"新建模板：{', '.join(created)}")

    problems: list[str] = []
    if not cfg.api_key():
        problems.append("API Key 缺失：providers.dashscope.apiKey 或 DASHSCOPE_API_KEY")
    if not cfg.api_base():
        problems.append("API Base 为空：provider 选了自定义但没填 apiBase")
    onebot_allow = cfg.channels.onebot.allow_from
    if cfg.channels.onebot.enabled and "*" in onebot_allow:
        problems.append(
            "OneBot allowFrom 是 [\"*\"]：谁都能跟它说话，而它会记住私事。"
            "改成你自己的 QQ 号。"
        )

    vendor = ensure_mi_fitness(cfg)
    if cfg.health.enabled and vendor is None:
        problems.append("手环数据面开着，但找不到 mi_fitness 源码")

    store = HealthStore(workspace / cfg.health.db_file)
    counts = store.counts()
    needs_relogin = store.meta("needs_relogin") == "1"
    store.close()

    token_path = cfg.health.token_path()
    if cfg.health.enabled and not token_path.exists():
        problems.append("手环 token 缺失：跑 sil health login")
    elif cfg.health.enabled and needs_relogin:
        problems.append("手环 token 过期：跑 sil health login")
    if not token_path.exists():
        token_state = "缺（跑 sil health login）"
    elif needs_relogin:
        token_state = "已过期（跑 sil health login）"
    else:
        token_state = f"有（{token_path.name}）"

    table = Table(title="工作区")
    table.add_column("项")
    table.add_column("值")
    for key, value in (
        ("workspace", str(workspace)),
        ("SOUL.md", "有" if (workspace / "SOUL.md").exists() else "缺"),
        ("会话数", str(len(list((workspace / "sessions").glob("*.jsonl"))))),
        ("健康样本", str(counts["samples"])),
        ("待消费事件", str(counts["pending_events"])),
        ("mi_fitness", str(vendor.path) if vendor else "未找到"),
        ("小米 token", token_state),
    ):
        table.add_row(key, value)
    console.print(table)

    if problems:
        console.print("\n[red]需要处理：[/red]")
        for problem in problems:
            console.print(f"  - {problem}")
    else:
        console.print("\n[green]没有发现硬伤。[/green]")


def main() -> None:  # pragma: no cover
    app()


if __name__ == "__main__":  # pragma: no cover
    app()
