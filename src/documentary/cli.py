"""命令行入口 `doc`。定时任务和手动运行用的是同一条命令（architecture.md 第 1 节）。"""

from __future__ import annotations

import sys
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from documentary import __version__
from documentary.core.config import (
    ConfigError,
    Settings,
    check_config,
    load_catalog,
    load_settings,
)
from documentary.core.db import db_status, make_engine, record_run, upgrade
from documentary.core.logging import setup_logging

app = typer.Typer(help="纪录片跟踪", no_args_is_help=True, add_completion=False)
db_app = typer.Typer(help="数据库", no_args_is_help=True)
app.add_typer(db_app, name="db")


@app.callback()
def _main() -> None:
    # Windows 上把输出重定向到文件时默认是 GBK，中文以外的符号（✓ 等）会报错，统一用 UTF-8
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and (stream.encoding or "").lower() != "utf-8":
            stream.reconfigure(encoding="utf-8")


def _settings() -> Settings:
    try:
        settings = load_settings()
    except ConfigError as e:
        for line in e.lines:
            typer.secho(f"✗ {line}", fg="red", err=True)
        raise typer.Exit(1) from None
    setup_logging(settings)
    return settings


@app.command()
def version() -> None:
    """显示版本号。"""
    typer.echo(__version__)


@app.command("check-config")
def check_config_cmd() -> None:
    """检查 .env 和 config/*.yaml，并记一条运行记录。"""
    settings = _settings()
    typer.echo(f"数据目录：{settings.data_dir}")
    typer.echo(f"配置目录：{settings.config_dir}")
    typer.echo(f"代理：{settings.proxy_url or '未设置（本地直连或云主机直连）'}")
    typer.echo(f"TMDB key：{'已设置' if settings.tmdb_api_key else '未设置（采集 TMDB 时需要）'}")
    typer.echo(
        f"YouTube key：{'已设置' if settings.youtube_api_key else '未设置（采集 YouTube 时需要）'}"
    )
    typer.echo(
        f"Jellyfin 地址：{'已设置' if settings.jellyfin_url else '未设置（同步 Jellyfin 时需要）'}"
    )
    typer.echo(
        "Jellyfin key："
        + ("已设置" if settings.jellyfin_api_key else "未设置（同步 Jellyfin 时需要）")
    )
    typer.echo("")

    result = check_config(settings.config_dir)
    for name, st in result.stats.items():
        missing = "" if st.missing_ids is None else f"，还没查编号 {st.missing_ids}"
        typer.echo(f"  {name:<15} {st.count:>3} 条{missing}")
    if result.warnings:
        typer.echo(f"\n提醒（{len(result.warnings)} 条，现在不用处理）：")
        for w in result.warnings:
            typer.secho(f"  · {w}", fg="yellow")
    if result.errors:
        typer.echo(f"\n错误（{len(result.errors)} 条）：")
        for e in result.errors:
            typer.secho(f"  ✗ {e}", fg="red")

    _save_run(settings, result)

    if result.ok:
        typer.secho("\n✓ 配置检查通过", fg="green")
    else:
        typer.secho("\n✗ 配置检查未通过", fg="red")
        raise typer.Exit(1)


def _save_run(settings: Settings, result) -> None:
    if not db_status(settings).up_to_date:
        typer.secho(
            "\n（数据库未初始化或需要升级，这次没有记运行记录。先运行 doc db upgrade）", fg="yellow"
        )
        return
    engine = make_engine(settings)
    try:
        with record_run(engine, "check-config") as run:
            run.stats = {
                "errors": len(result.errors),
                "warnings": len(result.warnings),
                "files": {n: st.count for n, st in result.stats.items()},
            }
            if not result.ok:
                run.status = "failed"
    finally:
        engine.dispose()


class Source(StrEnum):
    all = "all"
    tmdb = "tmdb"
    youtube = "youtube"


@app.command()
def discover(
    source: Annotated[
        Source | None, typer.Option(help="采集来源：all / tmdb / youtube（默认按参数自动选择）")
    ] = None,
    brand: Annotated[str | None, typer.Option(help="只跑某个品牌，写编号，如 UK-2")] = None,
    series: Annotated[str | None, typer.Option(help="只跑某个重点栏目，写简称，如 nova")] = None,
    channel: Annotated[
        str | None, typer.Option(help="只跑某个 YouTube 频道，写简称，如 veritasium")
    ] = None,
    full: Annotated[
        bool,
        typer.Option("--full", help="忽略品牌上次检查点，从起始年份全量回扫（已入库编号自动跳过）"),
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="只抓取和初筛，列出会新增什么，不写数据库")
    ] = False,
) -> None:
    """发现新内容（TMDB 品牌/重点栏目 + YouTube 科普频道）。"""
    from documentary.core.http import SourceError
    from documentary.pipeline import discover as discover_mod
    from documentary.pipeline.discover import DiscoverResult, TargetNotFound

    selected = sum(bool(x) for x in (brand, series, channel))
    if selected > 1:
        typer.secho("✗ --brand、--series、--channel 只能选一个", fg="red", err=True)
        raise typer.Exit(2)

    if source is None:
        if channel:
            eff_source = Source.youtube
        elif brand or series:
            eff_source = Source.tmdb
        else:
            eff_source = Source.all
    else:
        eff_source = source

    if eff_source == Source.tmdb and channel:
        typer.secho("✗ --channel 只能搭配 --source youtube", fg="red", err=True)
        raise typer.Exit(2)
    if eff_source == Source.youtube and (brand or series):
        typer.secho("✗ --brand / --series 只能搭配 --source tmdb", fg="red", err=True)
        raise typer.Exit(2)

    settings = _settings()
    try:
        catalog = load_catalog(settings.config_dir)
    except ConfigError as e:
        for line in e.lines:
            typer.secho(f"✗ {line}", fg="red", err=True)
        raise typer.Exit(1) from None
    if not db_status(settings).up_to_date:
        typer.secho("✗ 数据库未初始化或需要升级，先运行 uv run doc db upgrade", fg="red", err=True)
        raise typer.Exit(1)

    params = {
        "source": eff_source.value,
        "brand": brand,
        "series": series,
        "channel": channel,
        "full": full,
        "dry_run": dry_run,
    }
    engine = make_engine(settings)

    def go(run_id: int | None) -> DiscoverResult:
        combined = DiscoverResult(dry_run=dry_run)
        if eff_source in (Source.tmdb, Source.all):
            r_tmdb = discover_mod.discover_tmdb(
                engine,
                settings,
                catalog,
                brand=brand,
                series=series,
                full=full,
                dry_run=dry_run,
                run_id=run_id,
                progress=typer.echo,
            )
            combined.targets.extend(r_tmdb.targets)
            combined.requests += r_tmdb.requests
            if r_tmdb.fatal:
                combined.fatal = r_tmdb.fatal
        if eff_source in (Source.youtube, Source.all):
            r_yt = discover_mod.discover_youtube(
                engine,
                settings,
                catalog,
                channel=channel,
                dry_run=dry_run,
                run_id=run_id,
                progress=typer.echo,
            )
            combined.targets.extend(r_yt.targets)
            combined.requests += r_yt.requests
            if r_yt.fatal and not combined.fatal:
                combined.fatal = r_yt.fatal
        return combined

    try:
        if dry_run:
            result = go(None)
        else:
            with record_run(engine, "discover", params=params) as run:
                try:
                    result = go(run.id)
                except SourceError as e:
                    run.stats = {"fatal": str(e)}
                    raise
                run.stats = result.stats()
                run.status = result.status
    except TargetNotFound as e:
        typer.secho(f"✗ {e}", fg="red", err=True)
        raise typer.Exit(2) from None
    except SourceError as e:
        typer.secho(f"✗ {e}", fg="red", err=True)
        raise typer.Exit(1) from None
    finally:
        engine.dispose()
    _print_discover(result)
    if result.status != "success":
        raise typer.Exit(1)


def _print_discover(result) -> None:
    from documentary.pipeline.prescreen import EXCLUDE, INCLUDE
    from documentary.pipeline.states import TRACKING_ZH

    sugg_zh = {INCLUDE: "建议收录", EXCLUDE: "建议排除", None: "需人工"}
    if result.dry_run:
        for t in result.targets:
            if not t.new:
                continue
            typer.echo(f"\n—— {t.label}：会新增 {len(t.new)} 条 ——")
            for it in t.new:
                year = it.year or "    "
                ref = it.external_id or (f"TMDB {it.tmdb_id}" if it.tmdb_id else "")
                typer.echo(
                    f"  {year}  {it.title}  [{TRACKING_ZH.get(it.status, it.status)}"
                    f"，{sugg_zh[it.suggestion]}]  {ref}"
                )
    verb = "会新增" if result.dry_run else "新增"
    typer.echo(f"\n汇总（API 请求 {result.requests} 次）：")
    total = 0
    for t in result.targets:
        n_inc = sum(1 for i in t.new if i.suggestion == INCLUDE)
        n_exc = sum(1 for i in t.new if i.suggestion == EXCLUDE)
        n_man = len(t.new) - n_inc - n_exc
        total += len(t.new)
        if t.skipped:
            line = "没有运行（前面出错已停止）"
        elif t.error:
            line = f"失败：{t.error}"
        else:
            since = f"{t.since} 起" if t.since else ""
            line = f"{since}找到 {t.found}，{verb} {len(t.new)}"
            if t.filtered:
                line += f"（过滤 {t.filtered}）"
            if t.new:
                line += f"（建议收录 {n_inc}、建议排除 {n_exc}、需人工 {n_man}）"
            if t.seasons_added or t.episodes_added:
                line += f"，新季 {t.seasons_added}、新集 {t.episodes_added}"
        color = "red" if (t.error or t.skipped) else None
        typer.secho(f"  {t.label:<40} {line}", fg=color)
    typer.echo(f"  合计{verb} {total} 条")
    if result.dry_run:
        typer.secho("dry-run：没有写数据库", fg="yellow")
    elif result.status == "success":
        typer.secho("✓ 完成", fg="green")
    elif result.status == "partial":
        typer.secho("⚠ 部分失败：失败的品牌/栏目/频道下次从各自上次成功的时间继续", fg="yellow")
    else:
        typer.secho("✗ 失败", fg="red")


@app.command("sync-includes")
def sync_includes_cmd(
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="只抓取预览预计新增的经典作品，不写数据库")
    ] = False,
) -> None:
    """导入 config/includes.yaml 中填好 TMDB 编号的经典纪录片并直接标为已收录。"""
    from documentary.core.http import SourceError
    from documentary.pipeline.discover import sync_includes

    settings = _settings()
    try:
        catalog = load_catalog(settings.config_dir)
    except ConfigError as e:
        for line in e.lines:
            typer.secho(f"✗ {line}", fg="red", err=True)
        raise typer.Exit(1) from None
    if not db_status(settings).up_to_date:
        typer.secho("✗ 数据库未初始化或需要升级，先运行 uv run doc db upgrade", fg="red", err=True)
        raise typer.Exit(1)

    engine = make_engine(settings)
    try:
        if dry_run:
            result = sync_includes(engine, settings, catalog, dry_run=True, progress=typer.echo)
        else:
            with record_run(engine, "sync-includes", params={"dry_run": False}) as run:
                try:
                    result = sync_includes(
                        engine,
                        settings,
                        catalog,
                        dry_run=False,
                        run_id=run.id,
                        progress=typer.echo,
                    )
                except SourceError as e:
                    run.stats = {"fatal": str(e)}
                    raise
                run.stats = result.stats()
                run.status = result.status
    except SourceError as e:
        typer.secho(f"✗ {e}", fg="red", err=True)
        raise typer.Exit(1) from None
    finally:
        engine.dispose()
    _print_discover(result)
    if result.status != "success":
        raise typer.Exit(1)


@app.command("sync-imdb")
def sync_imdb_cmd(
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="只解析并统计命中数量，不写数据库")
    ] = False,
    from_file: Annotated[
        Path | None, typer.Option("--from-file", help="从本地 title.ratings.tsv(.gz) 离线读取")
    ] = None,
) -> None:
    """同步 IMDb 官方免费评分包（title.ratings.tsv.gz），为本库作品写入权威评分与票数。"""
    from documentary.core.http import SourceError
    from documentary.pipeline.imdb import sync_imdb_ratings

    settings = _settings()
    if not db_status(settings).up_to_date:
        typer.secho("✗ 数据库未初始化或需要升级，先运行 uv run doc db upgrade", fg="red", err=True)
        raise typer.Exit(1)

    engine = make_engine(settings)
    params = {"dry_run": dry_run, "from_file": str(from_file) if from_file else None}
    try:
        if dry_run:
            res = sync_imdb_ratings(
                engine, settings, dry_run=True, from_file=from_file, progress=typer.echo
            )
        else:
            with record_run(engine, "sync-imdb", params=params) as run:
                try:
                    res = sync_imdb_ratings(
                        engine,
                        settings,
                        dry_run=False,
                        from_file=from_file,
                        progress=typer.echo,
                    )
                except SourceError as e:
                    run.stats = {"fatal": str(e)}
                    raise
                run.stats = res.stats()
    except SourceError as e:
        typer.secho(f"✗ {e}", fg="red", err=True)
        raise typer.Exit(1) from None
    finally:
        engine.dispose()

    typer.echo(
        f"扫描 IMDb 数据包 {res.rows_scanned:,} 行；本库带 IMDb 编号 {res.titles_with_imdb} 部，"
        f"命中 {res.matched} 部（新增 {res.created} / 更新 {res.updated} / 未变 {res.unchanged} / "
        f"未命中 {res.unmatched}）。"
    )
    if dry_run:
        typer.secho("dry-run：没有写数据库", fg="yellow")
    else:
        typer.secho("✓ IMDb 评分同步完成", fg="green")


@app.command("reclassify-episodes")
def reclassify_episodes_cmd(
    series: Annotated[str | None, typer.Option(help="只重分类某个长青栏目，如 horizon")] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="仅统计预计命中数，不写数据库")
    ] = False,
) -> None:
    """重新对长青栏目单集执行内容主题自动分类（跳过人工已确认单集）。"""
    from documentary.pipeline.discover import TargetNotFound, reclassify_episodes

    settings = _settings()
    try:
        catalog = load_catalog(settings.config_dir)
    except ConfigError as e:
        for line in e.lines:
            typer.secho(f"✗ {line}", fg="red", err=True)
        raise typer.Exit(1) from None
    if not db_status(settings).up_to_date:
        typer.secho("✗ 数据库未初始化或需要升级，先运行 uv run doc db upgrade", fg="red", err=True)
        raise typer.Exit(1)

    engine = make_engine(settings)
    try:
        stats = reclassify_episodes(engine, catalog, series_key=series, dry_run=dry_run)
    except TargetNotFound as e:
        typer.secho(f"✗ {e}", fg="red", err=True)
        raise typer.Exit(2) from None
    finally:
        engine.dispose()

    typer.echo(
        f"扫描 {stats['series']} 个长青栏目、共 {stats['episodes_scanned']} 集："
        f"命中主题 {stats['episodes_classified']} 集，"
        f"未分类 {stats['episodes_unclassified']} 集，"
        f"跳过人工已确认 {stats['skipped_confirmed']} 集。"
    )
    if dry_run:
        typer.secho("dry-run：没有写数据库", fg="yellow")
    else:
        typer.secho("✓ 单集主题重分类完成", fg="green")


@db_app.command("upgrade")
def db_upgrade() -> None:
    """建库，或升级到最新表结构（升级前自动备份）。"""
    settings = _settings()
    status, backup = upgrade(settings)
    if backup:
        typer.echo(f"已备份：{backup}")
    typer.secho(f"✓ 数据库已是最新（表结构版本 {status.current}）：{settings.db_path}", fg="green")


@db_app.command("prune-brand")
def db_prune_brand(
    brand_code: Annotated[str, typer.Argument(help="要定向清理的品牌编号，如 ST-1")],
    apply: Annotated[
        bool, typer.Option("--apply", help="真正执行删除（不加此参数仅预览）")
    ] = False,
) -> None:
    """定向清理某个已停用品牌下的非重点栏目作品与关联记录（默认仅预览）。"""
    from documentary.pipeline.maintenance import prune_brand

    settings = _settings()
    if not db_status(settings).exists:
        typer.secho("✗ 数据库不存在", fg="red", err=True)
        raise typer.Exit(1)
    engine = make_engine(settings)
    try:
        rep = prune_brand(engine, brand_code, dry_run=not apply)
    finally:
        engine.dispose()

    if not rep.found:
        typer.secho(f"✗ 数据库里找不到品牌 {rep.brand_code}", fg="red", err=True)
        raise typer.Exit(2)
    verb = "已清理" if apply else "预计清理"
    typer.echo(
        f"品牌 {rep.brand_code}（{rep.brand_name}）{verb}："
        f"作品 {rep.titles}、季 {rep.seasons}、集 {rep.episodes}、"
        f"外部编号 {rep.external_refs}、评分 {rep.ratings}、"
        f"状态记录 {rep.status_events}（含人工 {rep.manual_events}）、"
        f"检查点 {rep.checkpoints}；保留关联重点栏目 {rep.kept_series_watch}。"
    )
    if not apply:
        typer.secho("dry-run：未写入数据库，确认无误后加 --apply 执行", fg="yellow")
    else:
        typer.secho("✓ 定向清理完成", fg="green")


@db_app.command("backfill-media")
def db_backfill_media(
    apply: Annotated[
        bool, typer.Option("--apply", help="真正写入数据库（不加此参数仅预览统计）")
    ] = False,
) -> None:
    """从现有 raw.db 零 API 请求回填作品横幅、季海报/简介、分集剧照与缺失中文简介。"""
    from documentary.pipeline.maintenance import backfill_media_from_raw

    settings = _settings()
    if not db_status(settings).up_to_date:
        typer.secho("✗ 数据库未初始化或需要升级，先运行 uv run doc db upgrade", fg="red", err=True)
        raise typer.Exit(1)
    engine = make_engine(settings)
    try:
        rep = backfill_media_from_raw(engine, settings.raw_db_path, dry_run=not apply)
    finally:
        engine.dispose()

    if not rep.raw_exists:
        typer.secho(f"✗ 找不到原始库 {settings.raw_db_path}", fg="red", err=True)
        raise typer.Exit(1)
    verb = "已回填" if apply else "预计回填"
    typer.echo(
        f"扫描 {rep.titles_scanned} 部 TMDB 作品，{verb}："
        f"横幅 {rep.titles_backdrop}、中文简介救回 {rep.titles_zh_rescued}、"
        f"季海报 {rep.seasons_poster}、季简介 {rep.seasons_overview}、"
        f"单集剧照 {rep.episodes_still}。"
    )
    if not apply:
        typer.secho("dry-run：未写入数据库，确认无误后加 --apply 执行", fg="yellow")
    else:
        typer.secho("✓ 媒体与译文回填完成", fg="green")


@app.command("sync-episodes")
def sync_episodes_cmd(
    title_id: Annotated[int | None, typer.Option(help="只同步指定作品 ID 的分集")] = None,
    force: Annotated[bool, typer.Option("--force", help="即使已有分集也强制刷新")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="只拉取预览数量，不写数据库")] = False,
) -> None:
    """方案 A：为已收录普通系列（或指定作品）补拉各季分集与剧照。"""
    from documentary.core.http import SourceError
    from documentary.pipeline.discover import sync_included_episodes

    settings = _settings()
    if not db_status(settings).up_to_date:
        typer.secho("✗ 数据库未初始化或需要升级，先运行 uv run doc db upgrade", fg="red", err=True)
        raise typer.Exit(1)
    engine = make_engine(settings)
    try:
        stats = sync_included_episodes(
            engine,
            settings,
            title_id=title_id,
            force=force,
            dry_run=dry_run,
            progress=typer.echo,
        )
    except SourceError as e:
        typer.secho(f"✗ {e}", fg="red", err=True)
        raise typer.Exit(1) from None
    finally:
        engine.dispose()

    typer.echo(
        f"处理 {stats['titles']} 部作品、{stats['seasons']} 季、"
        f"共 {stats['episodes']} 集（TMDB 请求 {stats['requests']} 次）。"
    )
    if dry_run:
        typer.secho("dry-run：没有写数据库", fg="yellow")
    else:
        typer.secho("✓ 分集与剧照同步完成", fg="green")


@app.command("sync-jellyfin")
def sync_jellyfin_cmd(
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="只读拉取并演练匹配，列出变更明细，不写数据库")
    ] = False,
    import_missing_docs: Annotated[
        bool,
        typer.Option(
            "--import-missing-docs",
            help="把 Jellyfin 内带“纪录”标签且有 TMDB ID 的库外长片/剧集从 TMDB 自动建档入库",
        ),
    ] = False,
    save_snapshot: Annotated[
        Path | None, typer.Option("--save-snapshot", help="将拉取到的原始条目另存为离线快照 JSON")
    ] = None,
    from_snapshot: Annotated[
        Path | None, typer.Option("--from-snapshot", help="从本地快照 JSON 离线回放（不连网）")
    ] = None,
) -> None:
    """只读同步家庭 Jellyfin 媒体库：按 TMDB/IMDb/YouTube 精确编号对齐入库状态与中文译名。"""
    from documentary.core.http import SourceError
    from documentary.pipeline.jellyfin import sync_jellyfin

    settings = _settings()
    catalog = None
    if import_missing_docs:
        try:
            catalog = load_catalog(settings.config_dir)
        except ConfigError as e:
            for line in e.lines:
                typer.secho(f"✗ {line}", fg="red", err=True)
            raise typer.Exit(1) from None
    if not db_status(settings).up_to_date:
        typer.secho("✗ 数据库未初始化或需要升级，先运行 uv run doc db upgrade", fg="red", err=True)
        raise typer.Exit(1)

    engine = make_engine(settings)
    params = {
        "dry_run": dry_run,
        "import_missing_docs": import_missing_docs,
        "from_snapshot": str(from_snapshot) if from_snapshot else None,
        "save_snapshot": str(save_snapshot) if save_snapshot else None,
    }
    try:
        if dry_run:
            res = sync_jellyfin(
                engine,
                settings,
                dry_run=True,
                import_missing_docs=import_missing_docs,
                catalog=catalog,
                save_snapshot_path=save_snapshot,
                from_snapshot_path=from_snapshot,
                progress=typer.echo,
            )
        else:
            with record_run(engine, "sync-jellyfin", params=params) as run:
                try:
                    res = sync_jellyfin(
                        engine,
                        settings,
                        dry_run=False,
                        import_missing_docs=import_missing_docs,
                        catalog=catalog,
                        run_id=run.id,
                        save_snapshot_path=save_snapshot,
                        from_snapshot_path=from_snapshot,
                        progress=typer.echo,
                    )
                except SourceError as e:
                    run.stats = {"fatal": str(e)}
                    raise
                run.stats = res.stats()
    except SourceError as e:
        typer.secho(f"✗ {e}", fg="red", err=True)
        raise typer.Exit(1) from None
    finally:
        engine.dispose()

    _print_jellyfin(res)


def _print_jellyfin(res) -> None:
    if res.empty_library:
        typer.secho("⚠ Jellyfin 返回 0 条媒体记录，为保护已有标记未执行任何回退。", fg="yellow")
        return

    if res.dry_run and res.previews:
        typer.echo(f"\n—— 精确匹配明细（共 {len(res.previews)} 条，展示前 40 条）——")
        for pv in res.previews[:40]:
            flags = [f"方式:{pv.method}"]
            if pv.promoted_from:
                flags.append(f"自动收录(原:{pv.promoted_from})")
            if pv.marked_have:
                flags.append("标已入库")
            if pv.zh_updated:
                flags.append("同步中文")
            typer.echo(f"  [{pv.jf_type}] {pv.jf_name} → {pv.target_label}  ({', '.join(flags)})")
        if len(res.previews) > 40:
            typer.echo(f"  … 其余 {len(res.previews) - 40} 条省略")

    if res.imported_labels:
        verb = "预计建档" if res.dry_run else "已建档"
        typer.echo(f"\n—— Jellyfin 已有纪录片自动建档（{verb} {len(res.imported_labels)} 部）——")
        for lab in res.imported_labels:
            typer.echo(f"  + {lab}")

    if res.unmatched_names:
        typer.echo(f"\n—— 无编号待处理条目（顶层 {len(res.unmatched_names)} 条，展示前 20 条）——")
        for name in res.unmatched_names[:20]:
            typer.echo(f"  · {name}")

    if res.reverted_labels:
        typer.echo(f"\n—— 已从 Jellyfin 移除并回退未入库（{len(res.reverted_labels)} 条）——")
        for lab in res.reverted_labels[:20]:
            typer.echo(f"  · {lab}")

    import_note = (
        f"  自动建档：长片 {res.imported_films} / 剧集 {res.imported_series}"
        f"（TMDB 请求 {res.tmdb_requests} 次）\n"
        if (res.imported_films or res.imported_series)
        else ""
    )
    partial_note = f" / 残缺季 {res.partial_seasons}" if res.partial_seasons else ""
    typer.echo(
        f"\n汇总（请求 {res.requests} 次，拉取 {res.fetched} 条）：\n"
        f"{import_note}"
        f"  精确命中：作品 {res.matched_titles} / 季 {res.matched_seasons}"
        f" / 集 {res.matched_episodes}（复用手工绑定 {res.manual_reused}）\n"
        f"  状态变更：自动收录 {res.promoted_included} / 新增已入库 {res.library_marked_have}"
        f" / 移除回退 {res.library_reverted_missing}{partial_note}\n"
        f"  中文对齐：作品 {res.zh_titles_updated} / 单集 {res.zh_episodes_updated}\n"
        f"  未匹配待处理 {res.unmatched_items} / 已忽略 {res.ignored_items}"
        f" / 库外影片跳过 {res.skipped_outside}"
    )
    if res.dry_run:
        typer.secho("dry-run：没有写数据库", fg="yellow")
    else:
        typer.secho("✓ Jellyfin 只读对齐完成", fg="green")


@app.command()
def web() -> None:
    """启动网页。"""
    import uvicorn

    from documentary.web.app import create_app

    settings = _settings()
    typer.echo(f"网页地址：http://{settings.web_host}:{settings.web_port}  （Ctrl+C 停止）")
    uvicorn.run(create_app(settings), host=settings.web_host, port=settings.web_port)
