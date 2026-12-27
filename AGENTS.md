# Documentary 应用代码仓规则

> 适用：Antigravity / Codex / Claude Code（单 `AGENTS.md`）。语言：中文为主，命令、路径、专有名词留英文。
> 个人使用的纪录片与科普视频整理、跟踪与家庭 NAS 下载决策网页应用（FastAPI + Jinja2 + htmx + SQLite WAL/FTS5 + Alembic）。

## 1. 事实来源顺序（冲突时按顺序为准）
1. **当前源码与配置**：`src/documentary/`、`config/*.yaml`、`alembic/versions/` 与 `tests/`。
2. [CHANGELOG.md](./CHANGELOG.md) 与 [README.md](./README.md)：已发布版本的实际能力、配置要求与升级动作。
3. `docs/`：设计文档与迭代记录（优先读 `docs/scope.md`、`docs/data-model.md`、`docs/source-mapping.md`、`docs/architecture.md`、`docs/process.md`）。
   - *注意*：`docs/01`–`03` 开头文件为早期讨论稿；`docs/plan.md`、`docs/requirements.md`、`docs/sessions.md` 中 2026-10 早期假设（如树莓派直跑、全量 27 品牌等）如与 [CHANGELOG.md](./CHANGELOG.md) 及当前 `config/*.yaml` 冲突，一律以当前实现和 `CHANGELOG.md` 为准。

## 2. 当前版本与路线概览
- **已发布**：
  - `v0.0`：工程骨架、`pyproject.toml` / `uv`、配置校验、SQLite + Alembic、双平台 CI；
  - `v0.1`：TMDB 发现与初筛、审核/作品/待下载/搜索网页、XSS/分页/`busy_timeout` 加固与 Docker 容器化；
  - `v0.2` / `v0.2.5` / `v0.2.6`：收口为 3 电视品牌 + 重点系列 + 4 YouTube 科普频道，接通 YouTube Data API v3、按季/集图文呈现、侧滑预览抽屉、顺手审核与中文化预留字段（`0004`）；
  - `v0.3.0`–`v0.3.3`：家庭 Jellyfin 只读编号对齐（含未匹配手工绑定页、`--import-missing-docs`、半残季识别）、译名优先级对齐（`manual > jellyfin > tmdb > llm`）、单集抽屉/独立页、IMDb 官方离线评分与贝叶斯加权排序、BBC 合并扩容与经典回补；
  - `v0.3.4`：取消独立「长青栏目」分类并引入 `episode.tracking_status`（`0006`），统一按集精选收录、全局按主题聚合单集与桌面/首页界面精修。
- **后续方向**：`v0.3.5` Gemini 离线批量中文化与 YouTube 去广告摘要 → `v1.0` 定时自动化、SQLite 备份与 `ntfy` 告警闭环 → 按需扩展更多品牌、长片评分门槛与频道。

## 3. 开发、安全与部署红线
- **运行与测试工具链**：Python 3.12 + `uv`。提交前必须在本地运行：
  - `uv run ruff check`
  - `uv run ruff format --check`
  - `uv run pytest`
  - 涉及 YAML 配置改动时额外执行 `uv run doc check-config`。
- **配置驱动与离线可测**：
  - 品牌、栏目、频道、主题与初筛规则全部声明在 `config/*.yaml`（由 Pydantic 校验），不在源码中硬编码外部 ID 或试点开关；
  - 新增外部数据源采集或同步模块必须补充离线 fixtures 单元测试与幂等校验，且遵循 `HttpClient`、`raw.db` 留存、断点续跑与 `--dry-run` 预演约定。
- **数据库与迁移铁律**：
  - 主库与 `raw.db` 连接保持 WAL 模式与 `PRAGMA busy_timeout=5000`；
  - Alembic 迁移改动 `title` 表时优先使用原地 `ALTER TABLE ADD COLUMN`，避免 `batch_alter_table` 重建表意外丢失 SQLite `title_fts` 触发器（并用迁移测试验证 FTS5 触发器存活）；
  - 破坏性数据清理命令（如 `doc db prune-brand`）必须默认 `dry-run`，显式 `--apply` 才写库。
- **安全与隐私红线（公开仓严禁泄密）**：
  - **绝不提交** `.env`、真实 API Key（TMDB / YouTube / Jellyfin）、`ntfy` topic、私人内网/Tailscale IP、宿主机路径或个人片单数据；
  - 日志与错误输出必须对 `api_key=`、`key=` 等敏感查询参数脱敏；
  - Web 端所有 htmx 动态拼装 HTML 片段必须经 `html.escape()` 或 Jinja2 自动转义，防止 XSS；
  - `docker-compose.yml` 公开参考版默认仅绑定 `127.0.0.1:8000`（生产通过 `BIND_ADDR` 仅绑私有网络网卡），保持资源限额与 `healthcheck`。
- **网络与外部依赖约定**：
  - 境外请求通过 `.env` 的 `PROXY_URL` 控制（直连环境留空即可）；**不接入 B 站**；
  - 主服务不强依赖大模型（大模型标定保留为独立可选离线环节）。

## 4. 分支、发版与协作约定
- **分支与门禁**：新功能或文档改动从 `main` 切分支开发 → 本地 `ruff` + `pytest` 全绿 → 推送触发 GitHub Actions（`ubuntu-latest` + `windows-latest`）双平台 CI → PR 评审合入 `main` → 版本 tag（`v0.x`）由用户在本地打标并推送。
- **分阶段推进**：每次迭代或功能变更前先给出改动清单、测试项与回滚方案，经用户确认再实施；不在迭代中途插入下一阶段需求；变更完成后同步更新 [CHANGELOG.md](./CHANGELOG.md)（如涉及用户可见变化或配置变更）。
