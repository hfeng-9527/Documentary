# 版本记录

每个版本写：新增了什么、修了什么、需要你手动做的事。

## v0.3.4.2 — 热修：修复移动端筛选栏 CSS Grid 横向撑宽溢出

**修复**
- 为 `.rail-in` 与 `.rail-collapsible` 显式设置 `grid-template-columns: minmax(0, 1fr)` 并为 `.rail-row` / `.rail-lab` / 移动端 `<select>` 补充 `min-width: 0` 约束，确保 `/titles`（收起与展开态）及 `/review` 在 iPhone 窄屏下 0 横向溢出，芯片条仅在内部流畅横滑

## v0.3.4.1 — 筛选栏与移动端导航瘦身精修 + 新增「按集精选」筛选胶囊

**优化与新增**
- **筛选区去重与瘦身**：移除 `/titles` 筛选栏里与顶栏重复的「频道（电视/长片 | YouTube | 全部形态）」行，移除底部重复的第二个搜索框（统一使用顶栏「搜作品或单集」），桌面端把状态与排序/片源合并至首行
- **移动端首屏体验大幅升级**：
  - 收紧手机端顶栏导航间距并启用横向防折行，5 个导航入口稳放单行（不再把「概览」挤到第 2 行）
  - 筛选栏默认收起时仅占 2 行紧凑工具栏（第 1 行状态横滑、第 2 行排序/片源直达 + 带生效条件数的 `筛选 ▼` 按钮），来源/主题芯片条在手机端改为单行横滑不换行，选完条件后自动收起不遮挡卡片
- **新增「按集精选」形态筛选项**：在来源行 `纪录长片` 旁新增 1 个 `按集精选` 胶囊（`per_episode=1`），一键集中查看 NOVA / 地平线 / 造物工厂 / 制造的原理 / 空中浩劫 5 部按集系列，同时不影响各部归属真实品牌
- **视觉去噪**：将「全部」类芯片选中态改为低调中性灰（`.chip.chip-all.on`），仅对真实生效的筛选条件亮品牌酒红；`/review` 审核页同步采用相同移动端横滑与高频外露布局

## v0.3.4 — 架构收口：去长青独立分类、单集精选收录与桌面/首页精修

**新增与调整**
- **单集精选收录状态（Alembic `0006`、`episode.tracking_status`）**：
  - 原位为 `episode` 表增加 `tracking_status`（`pending / included / excluded`），不触碰 `title` 表与 `title_fts` 触发器；升级自动将按集系列中已入库/计划中单集迁为 `included`，其余迁为 `pending`
  - 新发现单集默认 `pending`；Jellyfin 同步命中、手工绑定或人工标为 `planned`/`have` 时自动升为 `included`；排除单集同步清除未入库的 `planned`
  - `LibrarySummary` 与 `/to-download` 对按集系列仅统计已收录单集：无待下精选单集时自动退出待下载列表，彻底取消 `/to-download` 的「排除长青」补丁
- **取消独立「长青栏目」分类，统一归入纪录片体系**：
  - 顶栏精简为 `纪录片 | YouTube | 待下载 | 审核 | 概览`，`/evergreen` 改为 `302` 重定向至 `/titles?tab=tv`
  - 首页「快速按来源浏览」收口为「电视纪录片」与「YouTube 科普频道」两列，Horizon / Inside the Factory 归入 BBC，空中浩劫归入 National Geographic，NOVA / How It's Made 归入跨品牌剧集
  - 来源徽章统一显示真实品牌；列表与抽屉卡片去掉“整部标记几百集”，改为展示精选汇总与「去挑单集 / 查看待下精选集」直链
- **单集审核与跨库按主题融通**：
  - 按集系列详情页、单集抽屉与单集独立页均支持 `已收录 / 待审核 / 全部 / 已排除` 状态切换、一键 `✓ 收录 / ✗ 排除 / 退回待审` 及按主题批量收录/排除
  - `/titles` 与 `/to-download` 按主题筛选电视纪录片时，下方顺带聚合展示匹配的按集系列单集并支持直接开抽屉与快捷收录
  - `/review` 顶部补充按集精选系列待挑选快捷入口条（不将几百集混入作品审核主队列）

**修复与优化**
- 修复 `.chip.rail-mobile-toggle` CSS 优先级导致桌面端仍显示「展开筛选 ▼」按钮的问题
- 首页统计 Bento 卡调整为桌面 4 列对称 8 卡（2×4），`Jellyfin 未匹配 > 0` 时以醒目横幅提示并在来源区头常驻 `Jellyfin 对齐 →` 链接
- 独立单集详情页状态历史表区分展示「收录」与「片源」两类状态变更

**需要你做的**
- 升级前冷备并保留 `v0.3.3` 回滚镜像，启动 `v0.3.4` 后执行 `uv run doc db upgrade`（升至 `0006`）并可复跑幂等 `uv run doc sync-jellyfin` 核验

## v0.3.3 — 体验与数据质量全面精修：IMDb 离线评分、BBC 合并扩容、经典回补与界面优化

**新增**
- **IMDb 官方离线评分同步（`sources/imdb.py`、`pipeline/imdb.py`、`doc sync-imdb`）**：流式读取官方免费 `title.ratings.tsv.gz`（支持 `--from-file` 与 `--dry-run`），按本库已有 `imdb_id` 精确写入 `rating(source="imdb")`，零 API Key、零反爬、低内存占用
- **贝叶斯加权高分排序 + 豆瓣一键搜索直达**：列表/待下载/审核页 `sort=rating` 优先采用 IMDb 评分并按票数加权，彻底解决 1 票 10 分冷门片霸屏问题；非 YouTube 作品详情页与预览抽屉自动附带 `豆瓣 ↗` 搜索链接
- **经典回补与片源补齐（`doc sync-includes`、`doc discover --full`）**：
  - `config/brands.yaml` 将 `BBC One (4)` 并入 `UK-1` 并统一显示为 **`BBC`**，`UK-2` 简称为 **`BBC Earth`**；`doc discover --full` 支持忽略检查点从起始年份全量回扫
  - 填齐 `config/includes.yaml` 13 部 2010 年前经典 TMDB 编号并实现 `doc sync-includes` 幂等导入
  - `config/series.yaml` 启用 4 部 2010 年前开播的老牌工程续播剧（《超级工厂》《伟大工程巡礼》《工程大关联》《空中浩劫》）
- **交互与检索增强**：
  - 全局搜索 `/search` 新增**单集搜索**（作品/单集分栏），作品结果卡片补齐评分、片源状态与快捷操作
  - `/titles` 来源栏补齐「纪录长片（`kind=film`）」与「跨品牌（`brand=none`）」，状态计数联动当前筛选，年份过滤按系列播出跨度匹配
  - `/to-download` 新增「排除长青」过滤与「复制搜片词」快捷按钮
  - `/jellyfin/unmatched?show=matched` 升级为**按作品分组折叠 + 关键词筛选 + 分页**

**修复与优化**
- **修复普通剧“半残季”误标已入库**：当 TMDB 已知季总集数且 Jellyfin 仅入库部分分集时不再自动标整季 `have`（已由 Jellyfin 误标的自动回退，人工标 `have` 永不回退），卡片与详情页明确标出 `部分入库（如 S01 仅 3/6 集）` 并留在 `/to-download`
- **抽屉状态同步与独立单集页清爽化**：抽屉内修改后通过 `HX-Trigger: doc-drawer-mutated` 在关抽屉时自动保留滚动位置刷新底页；抽屉顶栏动态区分「作品快速预览 / 单集详情」；独立单集页默认折叠中文编辑表单
- **筛选栏瘦身与长青二级主题**：收紧吸顶 `.rail` 高度并在手机端提供折叠开关；长青栏目详情页题材区升级为「6 大类 → 展开子类」二级结构
- **审核页批量作用域安全**：有筛选条件时 `/review-group` 仅作用于当前筛选子集并在全部批量按钮上标明准确条数
- **视觉与准确度细节**：修复首页 `已收录` 链接跳转、补齐首页长片/跨品牌入口、消除中英标题叠写（如 `银行卡 (Bank Card)`）、清理 `rules.yaml` 高歧义误标词、修复移动端首页 `.source-list` 横向溢出与表格横向滚动容器、优化无海报作品借用单集剧照兜底

**需要你做的**
- ARM-2 升级前冷备并保留 `v0.3.2` 回滚镜像，启动 `v0.3.3` 后依次运行 `doc sync-imdb`、`doc sync-includes`、`doc discover --source tmdb --brand UK-1 --full`、`doc discover --source tmdb`（拉取新启用的 4 部工程剧）与 `doc sync-jellyfin`

## v0.3.2 — 增强：支持从 Jellyfin 已有纪录长片与跨品牌剧集反向 TMDB 建档入库

**新增**
- `sources/tmdb.py` 新增 `Tmdb.movie()` / `parse_movie()`，补齐纪录长片元数据、中文译名/简介、海报、横幅、评分与关键词解析
- `sources/jellyfin.py` 拉取 `Genres` 字段并识别“纪录 / Documentary”类型
- `doc sync-jellyfin --import-missing-docs`：对 Jellyfin 库内带“纪录 / Documentary”分类且有 TMDB 编号、但本库尚无记录的长片（`kind = film`）与跨品牌/2010 年前剧集自动从 TMDB 建档（`discovered_via = jellyfin`），同步标为 `included` + `have` 并对齐 Jellyfin 中文，自动避开普通商业电影

## v0.3.1 — 热修：Jellyfin 展开合集（`CollapseBoxSetItems=false`）并支持 YouTube 编号精确匹配

**修复与增强**
- `sources/jellyfin.py` 请求 `/Items` 显式传 `CollapseBoxSetItems=false` 并过滤 `BoxSet` 合集对象，修复放入 Jellyfin 合集的剧集与电影被折叠隐藏的问题
- 新增 `ProviderIds.youtube` 精确编号匹配：已跟踪频道的 YouTube 科普视频可自动匹配入库并对齐中文片名/简介；未跟踪频道的 YouTube 视频自动记为库外影片静默跳过，不再污染 `/jellyfin/unmatched`

## v0.3.0 — 阶段 3：Jellyfin 只读对齐、译名同步与单集详情

**新增**
- **Jellyfin 只读精准对齐（`sources/jellyfin.py`、`pipeline/jellyfin.py`、`doc sync-jellyfin`）**：
  - 局域网 / 私有专网直连（`abroad=False`，不走境外代理），通过 `Authorization: MediaBrowser Token="..."` 认证且日志全程脱敏
  - 严格按 TMDB / IMDb 编号精确匹配作品、季与集（`movie/` 与 `tv/` 独立隔离，库外普通电影静默跳过）；支持 `--dry-run` 预演、`--save-snapshot` 与 `--from-snapshot` 离线回放
  - 遵循“以 Jellyfin 库内已有为最优先”：凡精确命中，自动将作品转为「已收录（`included`）」并将对应作品/季/集标为「已入库（`have`）」（`status_event.actor = jellyfin`）；人工标记的 `have` 永不被自动回退，且空库返回自动触发安全熔断
  - 按 `manual > jellyfin > tmdb > llm` 逐字段对齐 Jellyfin 已有中文片名/单集名与简介，不拿英文或空串覆盖已有 TMDB 中文
- **未匹配手工绑定与记忆页（`/jellyfin/unmatched`）**：
  - 新增 Alembic `0005` 迁移与 `jellyfin_item` 表（不重建 `title` 表，完整保留 `title_fts` 触发器）
  - 仅收纳无编号条目并按父剧折叠子季/集；支持站内搜索候选作品手工绑定（级联对齐子季/集）或标记忽略，后续同步自动记忆复用
  - 在 `概览` 页展示同步摘要与未匹配入口，有待处理未匹配时在顶栏与 `待下载` 展示角标链接
- **单集详情抽屉与独立详情页（`/episode/{id}/drawer`、`/episode/{id}`、`POST /episode/{id}/zh`）**：
  - 长青栏目与普通剧全部 4 种分集视图均支持点击剧照或单集标题弹出右侧单集详情抽屉（不丢滚动位置）及进入独立单集详情页
  - 展示高清剧照、无截断中英文简介、TMDB / IMDb 直链、上一集/下一集切换、人工编辑中文（锁定 `zh_origin = manual`）、改主题标签、片源状态标记及 Jellyfin 匹配与变更历史

**需要你做的**
- 在主机 `.env`（权限 `600`）配置 `JELLYFIN_URL` 与只读 `JELLYFIN_API_KEY`
- 升级前冷备 `documentary.db` 与 `raw.db`，运行 `uv sync`、`uv run doc db upgrade`、`uv run doc sync-jellyfin --dry-run` 人工核对后再正式同步

## v0.2.6 — 热修：修复侧滑预览抽屉默认显示且无法关闭的 CSS 缺陷

**修复**
- 在 `style.css` 增加 `[hidden] { display: none !important; }`，修复 `.drawer { display: flex; }` 覆盖原生 `hidden` 属性导致空抽屉常驻屏幕右侧且无法关闭的问题
- 为 `style.css` 链接增加 `?v={{ version }}` 版本查询参数，避免浏览器升级后命中旧样式缓存

## v0.2.5 — 界面美学、按季/集图文呈现与顺手审核升级

**新增**
- **频道分流与长青专页**：顶栏升级为 **纪录片 / 长青栏目（`/evergreen`）/ YouTube / 待下载 / 审核 / 概览**；默认 `/titles` 聚焦电视纪录片不再被 YouTube 淹没，多季/长青系列按最新季播出时间排序，`全部` 视图自动将未开播空壳降权移出首屏
- **按季 / 按集图文重构与方案 A 按需加载**：
  - Alembic `0004` 原地新增 `title.backdrop_path` / `zh_origin`、`season.poster_path` / `name_zh` / `overview_en` / `overview_zh`、`episode.still_path` / `overview_zh` / `zh_origin`（保住 `title_fts` 触发器，同步为后续中文化铺好底座）
  - 新增 `doc db backfill-media [--apply]`，从现有 `raw.db` 零 API 请求回填作品横幅、季海报/简介、长青栏目单集 16:9 剧照与被丢弃的中文简介
  - 新增 `doc sync-episodes` 与详情页一键「加载本季分集与剧照」（`POST /season/{id}/sync-episodes`），按需拉取并缓存普通系列分集与 16:9 剧照
  - 无论待审核或已收录均完整展示分季信息：单季迷你剧直接展分集剧照卡，多季系列升级为**横向季海报条 + 选中季面板**；长青栏目默认按主题去重分页流（每集仅现 1 次）配 16:9 剧照卡片，按季浏览升级为横向季选择器单季呈现
- **浏览中顺手审核与侧滑预览抽屉**：
  - 详情页第一屏置顶「顺手审核」决策条（支持一键收录原地解锁片源区、常用排除理由快捷胶囊、`收录/排除并看下一部 →` 连审、修改主题与人工编辑中文片名/简介）
  - 列表/审核/搜索页新增「快速预览」右侧抽屉（手机端全屏弹层）与卡片内联快审，关抽屉不丢滚动位置
  - `/review` 新增按主题、年份、高分优先排序与「只排建议排除」批量操作
- **现代视觉升级**：磨砂玻璃顶栏与吸顶筛选条、详情页模糊剧照头图、按品牌色系生成的排版兜底封面（彻底消除灰色“无封面”方框）、卡片层次阴影与深浅色/移动端适配

**修复**
- 修复 `sources/tmdb.py` `_zh_translation()` 在 TMDB 仅有中文简介而无中文译名时整条丢弃中文简介的缺陷

**需要你做的**
- 升级前冷备 `documentary.db` 与 `raw.db`，运行 `uv sync`、`uv run doc db upgrade`、`uv run doc db backfill-media --apply`、`uv run doc sync-episodes`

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
