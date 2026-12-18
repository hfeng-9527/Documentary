# 版本记录

每个版本写：新增了什么、修了什么、需要你手动做的事。

## v0.2 — 阶段 2：范围收口 + YouTube 接通 + 用户视角界面升级

**新增**
- **收口核心源（3 品牌 + 4 重点栏目 + 4 YouTube 频道）**：启用 `UK-2`（BBC Earth / NHU）、`UK-1`（BBC Two / Four，`[332, 100]`）、`US-5`（National Geographic，`[43]`）；启用 `NOVA`、`Horizon`、`Inside the Factory`、`How It's Made`；启用 `Veritasium`、`Branch Education`、`Mark Rober`、`Practical Engineering`（`≥ 10 分钟` 过滤 Shorts，未命中排除规则自动收录）；移除 `ST-1`（Netflix）噪音源并移除 `PILOT_ONLY` 硬编码开关
- **YouTube Data API v3 采集（`sources/youtube.py`）**：基于 `channels.list`（缓存 `uploads_playlist_id`）+ `playlistItems.list` + `videos.list` 50 条分批拉取，极省配额；支持 `doc discover --source [all|tmdb|youtube]`、`--channel <key>`、`--dry-run`、断点续跑、幂等重跑与 `400/403` 配额/密钥致命错误识别；日志脱敏新增 `key=` 参数掩码
- **长青栏目单集内容主题分类**：Alembic `0003` 原地加列 `title.channel_id`（保住 `title_fts` 触发器）并新增 `channel`、`youtube_video`、`episode_theme` 表；新增 `science.mind`（大脑/心理）主题与扩充单集英文关键词库；新增 `doc reclassify-episodes`（跳过人工已确认单集）
- **受控数据清理命令**：新增 `doc db prune-brand <BRAND_CODE> [--apply]`（默认 dry-run 预览，用于从 v0.1 试点库安全清理 `ST-1`）
- **用户视角界面升级（参照播映单风格）**：
  - 顶栏导航重排为 **作品 / 待下载 / 审核（带待审角标） / 概览**；首页折叠系统状态与运行日志，突出统计与来源直达入口
  - 作品/待下载页升级顶部吸顶多维过滤条（含作品页 `全部` 跟踪状态、品牌/频道彩色圆点、两级主题、年份、片源、排序、页内搜索）与信息优先条目卡片（TV 海报 / YouTube 16:9 缩略图 + 中英文标题 + 简介摘要 + 外链）
  - 审核页支持按品牌/频道、按初筛建议与关键词筛选，默认展示简介摘要
  - 长青栏目详情页默认以**按内容主题分类**为主视图（含单集 htmx 内联改分类、按主题组批量标记），保留**按季浏览**切换

**需要你做的**
- `.env` 里加 `YOUTUBE_API_KEY=你的key`
- 升级前先冷备 `documentary.db` 与 `raw.db`，再运行 `uv sync`、`uv run doc db upgrade`、`uv run doc db prune-brand ST-1 --apply`、`uv run doc reclassify-episodes` 与 `uv run doc discover --source all`

## v0.1 — 迭代 1：TMDB 小范围最小闭环

**新增**
- `doc discover --source tmdb`：按品牌发现纪录片系列（试点 BBC Earth、Netflix），直接跟踪重点栏目（试点 NOVA、Horizon、Inside the Factory，按集）；`--brand`、`--series` 只跑一个，`--dry-run` 只预览不写库
- 初筛（`config/rules.yaml`）：主题、疑似不收的类型、非中英原产，给出建议和理由，由你审核决定
- 网页：首页概览、审核（逐条 / 整组“全部收录”“按建议处理”、收录时改主题）、作品列表、待下载（按 TMDB 评分排序、只看计划中）、详情（季 / 集、评分、状态历史、改状态和主题）、中英文搜索
- 片源状态手动标记：普通系列按季，长青栏目按集（可整季标记），列表页可整部标记
- 数据库：作品、季、集、各来源编号、主题、评分、状态变化、检查进度等表（表结构版本 0002）；TMDB 原始返回另存 `data\raw.db`；SQLite 主库与原始库连接开启 `busy_timeout=5000`
- 网络：境外请求走 `PROXY_URL`（云主机直连时留空即可），自动重试、限速，日志和报错里不显示 key
- 部署：新增 `Dockerfile`、`.dockerignore` 与 `docker-compose.yml`（默认仅绑 `127.0.0.1:8000`，支持通过 `BIND_ADDR` 仅绑私有网络网卡，并内置 CPU/内存限额与健康检查）

**修复与加固**
- 审核单条操作的 htmx 返回对标题做 HTML 转义，防止 HTML 注入 / XSS
- `/review` 审核页预加载 `seasons` 消除 N+1 查询并支持分页，跨页时保留各品牌整组真实计数

**需要你做的**
- `.env` 里加 `TMDB_API_KEY=你的key`
- 运行 `uv sync`、`uv run doc db upgrade`（自动先备份旧库）

## v0.0 — 迭代 0：工程骨架

**新增**
- 项目结构、`pyproject.toml` + `uv.lock`（Python 3.12，uv 管理）
- `doc` 命令：`version`、`check-config`、`db upgrade`、`web`
- 配置检查：`.env` 和 `config/*.yaml` 六个文件，出错时指出文件、条目、字段
- SQLite 数据库 + Alembic 迁移，第一张表 `run`（运行记录）；升级表结构前自动备份
- 网页首页：版本号、配置检查结果、数据库状态、最近运行记录
- 自动化测试（pytest）、代码检查（ruff）；GitHub Actions 在 Ubuntu 和 Windows 上自动跑

**需要你做的**
- 装 uv，复制 `.env.example` 为 `.env`（步骤见 `README.md`）
