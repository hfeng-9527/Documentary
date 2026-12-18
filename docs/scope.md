# 正式收录范围 v1（v0.2 首批收口清单见下方说明）

> **v0.2 当前启用范围（2026-12-18 收口生效）**：以 `config/brands.yaml`、`config/series.yaml`、`config/channels.yaml` 中 `enabled: true` 为准——
> - **电视品牌（3 个，2010 起）**：`UK-2` BBC Earth / NHU（`6852 / 9050`）、`UK-1` BBC Two / Four（`332 / 100`）、`US-5` National Geographic（`43`）；`ST-1` Netflix 已移出首批范围。
> - **重点长青栏目（4 个，2010 起，按集 + 单集内容主题分类）**：NOVA（`3562`）、Horizon（`1966`）、Inside the Factory（`72793`）、How It's Made（`1749`）。
> - **YouTube 科普频道（4 个，≥ 10 分钟，无排除命中自动收录）**：Veritasium、Branch Education、Mark Rober、Practical Engineering。
> - 下文其余品牌、长片与频道保留为阶段 4 稳定后的按需扩展池。
>
> `[x]` = 规划收录，`[ ]` = 默认不收。

---

## 1. 总则

| 项目 | 规则 |
|---|---|
| 时间 | 默认 2010 年起，各品牌起点见第 2 节；2010 年前的高清经典按第 5 节标准例外收录 |
| 语种 | 英文、中文原产；非中英原产的作品**必须有官方英文配音版**（只有字幕不算） |
| 主题 | 科学、工程技术、历史、经济/商业、人文、自然/地理 |
| 形式 | 电视/流媒体纪录片系列、纪录长片（院线 + 流媒体独立长片，按评分收录）、YouTube 视频 |
| 总原则 | **知识类、科普类都收；偏娱乐性的不收** |
| 不收 | 时政/调查新闻、纪实剧/历史重演（以演员表演为主体）、伪科学、真人秀、真实犯罪、体育、音乐/明星传记、央视主旋律政论片 |
| 不收的平台 | B 站 |
| 去重 | 第一步不做。以后合并时的原则：**各自有独立评分的条目不合并**（见第 7 节） |

---

## 2. 电视 / 流媒体品牌

| 收录 | 编号 | 品牌 | 起点 | 备注 |
|---|---|---|---|---|
| [x] | UK-1 | BBC（Two / Four / Studios） | 2010 | 含 *Horizon*；*Storyville* 只收符合主题的 |
| [x] | UK-2 | BBC Natural History Unit / BBC Earth | 2010（经典回补到 2006） | |
| [x] | UK-3 | Channel 4 | 2010 | *Unreported World* 属时政，不收 |
| [x] | UK-4 | Sky Documentaries / Sky Nature | 2010 | |
| — | UK-5 | 独立制作公司（Silverback 等） | — | 只作“出品方”标签，不单独跟踪 |
| [x] | US-1 | PBS / NOVA | 2010 | |
| [x] | US-2 | PBS：*American Experience*、*Secrets of the Dead*、*Nature* | 2010 | |
| [ ] | US-2b | PBS：*Independent Lens*、*POV* | — | 以社会议题为主，默认不收 |
| [x] | US-3 | Ken Burns / Florentine Films | 2009（*The National Parks*） | |
| [x] | US-5 | National Geographic | 2010 | 纪实剧（如 *Mars*）不收 |
| [x] | US-6 | Discovery / Science Channel | 2010 | 真人秀不收 |
| [x] | US-7 | History Channel | 2010 | 伪科学、真人秀、人物纪实剧不收 |
| [x] | US-8 | Smithsonian Channel | 2010 | |
| [x] | US-9 | CNN Original Series / CNN Films | 2013 | 年代史只收历史向，*Parts Unknown* 收 |
| [x] | US-10 | HBO Documentary Films | 2010 | 只收符合主题的（如 *The Inventor*），真实犯罪不收 |
| [x] | ST-1 | Netflix | 2015 | |
| [x] | ST-2 | Apple TV+ | 2019 | |
| [x] | ST-3 | Disney+ | 2019 | 与 National Geographic 内容重叠，暂不去重 |
| [ ] | ST-4 | Amazon Prime Video | — | 原创以体育和真实犯罪为主，默认不收 |
| [ ] | ST-5 | CuriosityStream / MagellanTV | — | 量大，质量参差，默认不收 |
| [x] | EU-2 | ZDF Terra X | 2010 | 只收有英文配音版的 |
| [x] | EU-3 | *Apocalypse* 系列（France 2） | 2009 | 只收英文旁白版 |
| [x] | EU-5 | DW Documentary | 2010 | 通过 YouTube 跟踪（第 4 节） |
| [x] | EU-6 | ORF *Universum* | 2010 | 只收有英文配音版的 |
| [x] | ASIA-1 | CCTV（含 CCTV-9 纪录频道） | 2011 | 主旋律政论片不收 |
| [x] | ASIA-2 | 其他中国电视台（湖南卫视、上海 SMG 等） | 2010 | |
| [x] | ASIA-3 | 中国网络平台（腾讯视频、优酷等，不含 B 站） | 2016 | |
| [x] | ASIA-5 | 韩国 KBS / EBS / MBC | 2010 | 只收有英文配音版的，预计很少 |
| [x] | ASIA-6 | 台湾公视 | 2010 | |
| [x] | OT-1 | CBC（*The Nature of Things*） | 2010 | |
| [x] | OT-2 | ABC Australia（*Catalyst*） | 2010 | *Four Corners* 属时政，不收 |

已移出：FRONTLINE、VICE、Al Jazeera、NHK、ARTE。

### 2.1 重点栏目（直接跟踪）

按品牌发现依赖 TMDB 把节目标成“纪录片”类型、播出方 ID 也要配对。工程、交通、建筑这类节目常常不满足这两个条件，容易漏：有的在 TMDB 上被标成真人秀或其他类型，有的播出方不在品牌表里（如加拿大 Discovery、英国 Yesterday）。它们还可能被“真人秀”排除规则误伤。

所以另设一张**重点栏目清单**：按 TMDB 编号直接跟踪，不经过类型筛选，直接收录，并有预设主题。主要放**长青栏目和多季系列**；单部的系列和长片照常靠品牌发现和主题规则。长青栏目按集跟踪；2010 年前开播的，只收 2010 年起播出的季和集（与第 1 节一致）。

- 播出方、年份、TMDB 编号在迭代 1（试点栏目）和迭代 2a（其余栏目）逐一核实，核实不了的标出来。
- 以后加栏目只需要在 `config/series.yaml` 里加一行，并同步本表。

**科学**

| 收录 | 栏目 | 播出方 | 主题 |
|---|---|---|---|
| [x] | *Horizon* | BBC（UK-1） | 科学 |
| [x] | *NOVA* | PBS（US-1） | 科学 |
| [x] | *The Sky at Night* | BBC Four（UK-1） | 科学 / 宇宙天文 |
| [x] | *How the Universe Works* | Science Channel（US-6） | 科学 / 宇宙天文 |
| [x] | *Through the Wormhole* | Science Channel（US-6） | 科学 / 物理 |
| [x] | *The Nature of Things* | CBC（OT-1） | 科学 |
| [x] | *Catalyst* | ABC Australia（OT-2） | 科学 |

**工程技术：制造、超级工程**

| 收录 | 栏目 | 播出方 | 主题 |
|---|---|---|---|
| [x] | *Inside the Factory* | BBC Two（UK-1） | 制造业 |
| [x] | *How It's Made* | Discovery Canada / Science Channel | 制造业 |
| [x] | *Megafactories* / *Ultimate Factories* | National Geographic（US-5） | 制造业 |
| [x] | *Megastructures* | National Geographic（US-5） | 超级工程/建筑 |
| [x] | *Impossible Engineering* | Science Channel（US-6） | 超级工程/建筑 |
| [x] | *Modern Marvels* | History（US-7） | 工程技术 |
| [x] | *Engineering Connections* | National Geographic（US-5） | 工程技术 |
| [x] | *Extreme Engineering* | Discovery（US-6） | 超级工程/建筑 |
| [x] | *Abandoned Engineering* | Yesterday（英国） | 工程技术 / 近现代 |
| [x] | 《超级工程》 | CCTV（ASIA-1） | 超级工程/建筑 |

**工程技术：交通、航空航天**

| 收录 | 栏目 | 播出方 | 主题 |
|---|---|---|---|
| [x] | *Mighty Ships* | Discovery Canada | 交通/航空航天 |
| [x] | *Mighty Planes* | Discovery Canada / Science Channel | 交通/航空航天 |
| [x] | *Great British Railway Journeys* | BBC Two（UK-1） | 交通 / 地方风土 |
| [x] | *Air Crash Investigation*（美国名 *Mayday*） | National Geographic（US-5） | 工程事故 / 交通/航空航天 |
| [x] | *Seconds from Disaster* | National Geographic（US-5） | 工程事故 |

**建筑**

| 收录 | 栏目 | 播出方 | 主题 |
|---|---|---|---|
| [x] | *The World's Most Extraordinary Homes* | BBC Two（UK-1） | 艺术/设计/建筑 |

**历史、自然**（`scope.md` 第 2 节里已提到的 PBS 长青栏目，统一放进清单按集跟踪）

| 收录 | 栏目 | 播出方 | 主题 |
|---|---|---|---|
| [x] | *American Experience* | PBS（US-2） | 历史 |
| [x] | *Secrets of the Dead* | PBS（US-2） | 历史 |
| [x] | *Nature* | PBS（US-2） | 自然/地理 |

**不收**：《大国重器》（偏主旋律）、*Food Unwrapped*（偏消费者节目）、*Grand Designs*（偏家居装修真人秀）。

**关于情景重现**：第 1 节“不收纪实剧/历史重演”指的是以演员表演为主体的作品（如 *Mars*）。调查类节目（如 *Air Crash Investigation*）的主体是采访、调查报告和技术分析，中间穿插重现镜头，**属于知识类，收**。

---|---|---|---|
| [x] | *Horizon* | BBC（UK-1） | 科学 |
| [x] | *NOVA* | PBS（US-1） | 科学 |
| [x] | *Inside the Factory* | BBC Two（UK-1） | 工程技术 / 制造业 |
| [x] | *How It's Made* | Discovery Canada / Science Channel | 工程技术 / 制造业 |
| [x] | *Megafactories* / *Ultimate Factories* | National Geographic（US-5） | 工程技术 / 制造业 |
| [x] | *Megastructures* | National Geographic（US-5） | 工程技术 / 超级工程 |
| [x] | *Impossible Engineering* | Science Channel（US-6） | 工程技术 |
| [x] | *Modern Marvels* | History（US-7） | 工程技术 |
| [x] | *Mighty Ships* | Discovery Canada | 工程技术 / 交通 |
| [x] | 《超级工程》 | CCTV（ASIA-1） | 工程技术 / 超级工程 |
| [ ] | 《大国重器》 | CCTV（ASIA-1） | 工程技术 / 制造业（需判断是否偏主旋律） |
| [ ] | *Food Unwrapped* | Channel 4（UK-3） | 偏消费者节目，默认不收 |

- 以后加栏目只需要在清单里加一行。
- 迭代 1、2 里会核对这些栏目在 TMDB 上的编号和类型标注，确认按品牌发现会不会漏掉它们。

---

## 3. 纪录长片（院线 + 流媒体独立长片）

> 范围包括院线上映的纪录片，也包括流媒体平台的独立纪录长片（如 Netflix 的 *My Octopus Teacher*），统称“纪录长片”。
> **以评分为主要入库标准**，奖项只作补充。

### 入库规则（满足任一条，且通过主题过滤）

| 规则 | 条件（试运行值） |
|---|---|
| A. 英文片评分 | IMDb 评分 ≥ 7.5 且评分人数 ≥ 500；**或** 评分 ≥ 7.0 且评分人数 ≥ 1,000 |
| B. 中文片评分 | 豆瓣评分 ≥ 8.0 且评价人数 ≥ 500；**或** 评分 ≥ 7.5 且评价人数 ≥ 1,000 |
| C. 奖项 | 奥斯卡最佳纪录长片、金马奖最佳纪录片的提名或获奖作品，不看评分直接入库 |

- **分档**：评分越高，对评分人数的要求越低，避免漏掉冷门但优质的片子。
- **评分人数门槛仍然需要**：评分人数太少时分数容易虚高。混进来的小众片在人工审核时排除。
- 中文片在 IMDb 上评分人数普遍很少，所以单独用豆瓣。
- **试运行**：以上是起始值，还没用真实数据验证。试运行一段时间后，根据每年命中数量、漏掉的名作、混进来的冷门片数量再调整；也可以改用加权评分（IMDb Top 250 的算法）。

### 新片的评分会变化

新片刚上映时评分人数少，达不到门槛。所以：
- 新片先进入 `观察中` 状态，不直接判定；
- 上映后 12 个月内，**每月**重新拉一次评分（刷新规则见第 7 节）；
- 达到门槛转 `待审核`，12 个月仍未达到则转 `已排除`（以后获奖仍可按规则 C 入库）。

## 4. YouTube 频道

### 入库门槛

| 频道类型 | 时长门槛 | 说明 |
|---|---|---|
| 电视台官方频道 | ≥ 20 分钟 | 片段和预告不入库 |
| 聚合频道（重新上传） | ≥ 20 分钟 | 按普通 YouTube 频道管理 |
| 独立创作者 | ≥ 5 分钟 | 主要为了过滤 Shorts |

所有频道的视频都要过主题过滤（第 6 节）。

### 4.1 电视台官方频道

- [x] BBC Earth
- [x] NOVA PBS Official
- [x] American Experience | PBS
- [x] Nature on PBS
- [x] PBS Eons
- [x] PBS Terra
- [x] National Geographic
- [x] Nat Geo Animals
- [x] Discovery
- [x] Science Channel
- [x] HISTORY
- [x] Smithsonian Channel
- [x] Our Planet（Netflix）
- [x] DW Documentary
- [x] CCTV 纪录频道官方频道

### 4.2 聚合频道

- [x] Free Documentary
- [x] Free Documentary - Nature
- [x] Timeline – World History Documentaries
- [x] Real Stories（真实犯罪内容要过滤）
- [x] Spark

### 4.3 独立创作者

科学
- [x] Kurzgesagt – In a Nutshell
- [x] Veritasium
- [x] PBS Space Time
- [x] 3Blue1Brown
- [x] Numberphile
- [x] minutephysics
- [x] SmarterEveryDay
- [x] Steve Mould
- [x] NileRed
- [x] Cool Worlds
- [x] Scott Manley
- [x] Kyle Hill
- [x] LEMMiNO
- [x] Primer

工程技术
- [x] Real Engineering
- [x] Practical Engineering
- [x] The B1M
- [x] Mustard
- [x] Branch Education
- [x] Asianometry
- [x] Everyday Astronaut
- [x] Mentour Pilot
- [x] CuriousMarc
- [x] Plainly Difficult

经济 / 商业
- [x] Wendover Productions
- [x] Economics Explained
- [x] Money & Macro
- [x] Patrick Boyle
- [x] Modern MBA
- [x] Company Man
- [x] PolyMatter（时政内容要过滤）
- [x] Bloomberg Originals
- [x] CNBC（只收纪录片/专题）
- [ ] The Economist（时政比例高，默认不收）

历史
- [x] Fall of Civilizations
- [x] Kings and Generals
- [x] Historia Civilis
- [x] Epic History TV
- [x] The Great War
- [x] World War Two
- [x] OverSimplified
- [x] Extra History
- [x] Invicta
- [x] toldinstone
- [x] History Time
- [x] Tasting History with Max Miller
- [x] Townsends

自然 / 地理
- [x] RealLifeLore（时政内容要过滤）
- [x] Geography Now
- [x] Atlas Pro
- [x] Deep Look
- [x] Journey to the Microcosmos
- [x] Tom Scott

人文 / 艺术 / 建筑
- [x] Great Art Explained
- [x] Smarthistory
- [x] Nerdwriter1
- [x] Stewart Hicks
- [x] The School of Life

默认不收：Vox、Johnny Harris（时政多）；Megaprojects、Biographics 等 Simon Whistler 系频道（质量参差）；老高与小茉（伪科学）。

---

## 5. 2010 年前高清经典

**标准**：原生高清拍摄，且有官方 1080p 发行（蓝光或正版流媒体）。

候选（入库时逐部核实）：*Planet Earth*(2006)、*Galápagos*(2006)、*Earth: The Power of the Planet*(2007)、*The Story of India*(2007)、*The War*(2007)、*Earth*(2007 院线)、*Wild China /《美丽中国》*(2008)、*The Ascent of Money*(2008)、*Life*(2009)、*Nature's Great Events*(2009)、*The National Parks*(2009)、*Home*(2009 院线)、《故宫》(2005，待核实是否高清母版)

---

## 6. 主题标签

每条作品或视频至少打一个主题标签，打不上的不收（主题从哪里来见 6.1）：

- **科学**：宇宙/天文、物理、化学/材料、生命科学/进化、医学/人体、数学、地球科学/气候
- **工程技术**：超级工程/建筑、交通/航空航天、制造业、能源、工程事故、计算机/互联网/AI
- **历史**：古代文明/考古、中国史、世界史、战争/军事史、近现代
- **经济/商业**：金融/货币、企业/商业史、产业/全球化、社会经济
- **人文**：艺术/设计/建筑、哲学/宗教、文学、饮食文化、地方风土、手艺/匠人
- **自然/地理**：野生动物、海洋、地理/风光

### 6.1 主题从哪里来（不用大模型）

各来源自带的分类都太粗，没有“科学 / 工程 / 经济”这一级：

| 来源 | 自带分类 | 能用来做什么 |
|---|---|---|
| TMDB | 只有“纪录片”一个类型；另有关键词，但不全、不统一 | 关键词辅助判断 |
| IMDb | 纪录片可带副类型：History、Biography、War、Crime、Sport、Music、News 等 | **History、War** 可直接映射到历史；**Crime、Sport、Music、News、Biography** 用来标出疑似要排除的 |
| YouTube | 视频分类很粗（科学与技术、教育、新闻与政治、娱乐…） | “新闻与政治”标出疑似时政 |

所以按以下优先级打主题，**主服务不需要大模型**：

1. **频道/品牌默认主题**：大部分独立 YouTube 频道只做一个领域（如 Veritasium = 科学，Fall of Civilizations = 历史），部分品牌和栏目也是（NOVA = 科学，*American Experience* = 历史）。配置表里给它们设默认主题。
2. **来源自带分类**：IMDb 副类型、TMDB 关键词、YouTube 分类，按上表映射。
3. **关键词规则**：标题和简介里的关键词（如 “economy”、“bridge”、“经济”、“工程”）。
4. **大模型标定（可选模块）**：对前三步没判断出来的条目给出主题和排除建议，见 `requirements.md` 第 5 节。
5. **人工审核**：以上都判断不了的，或者大模型建议需要确认的，在审核时手动补。

难点在综合性的品牌和频道（National Geographic、Netflix、DW、History、Real Stories 等）：主题和排除类型都要逐条判断，这正是大模型标定模块主要用武之地。

---

## 7. 评分

### 7.1 评分来源

| 来源 | 覆盖 | 粒度 | 获取方式 |
|---|---|---|---|
| **IMDb** | 英文片、英文系列，覆盖最全 | 长片；系列整体；**单集**（系列整体和单集分开评分，没有“季”的评分） | 官方公开数据包，每日更新，限非商业用途 |
| **豆瓣** | 中文片、中文系列，以及引进的英文片 | 长片；**按季**（每一季是独立条目，如《地球脉动 第二季》） | 没有开放 API，低频抓网页，失败时人工补录 |
| TMDB | 和 IMDb 重叠，评分人数少得多 | 长片；系列整体；单集 | 免费 API，只作补充，不作为入库依据 |
| Rotten Tomatoes / Metacritic | 英文作品的影评人评分 | 长片；按季 | 没有免费 API，暂不使用 |

电视系列的特点：
- **独立系列**（如 *Planet Earth III*）：IMDb 有系列评分，豆瓣有按季评分，评分人数一般足够。
- **长青栏目**（*Horizon*、*NOVA*、*American Experience*）：系列整体评分没有区分意义，单集评分人数通常只有几十到几百，参考价值有限。
- YouTube 视频没有评分，只有播放量和点赞数。

电视系列目前**只记录评分，不用评分决定是否收录**（品牌和主题已经决定了收录）。

### 7.2 评分刷新规则

| 作品 | 刷新方式 |
|---|---|
| 首次入库时 | 拉一次评分，记录拉取日期 |
| 上映/首播后 12 个月内 | **每月**刷新一次 |
| 上映/首播满 12 个月后 | **不再刷新**，评分定格在最后一次刷新的值 |
| 首次回溯入库的历史作品（已超过 12 个月） | 只拉一次，不刷新 |

- 每条评分都带拉取日期，网页上显示为“截至某年某月”的评分。
- 纪录长片的 `观察中` 状态也按这个节奏：每月检查一次是否达到门槛，满 12 个月未达到转 `已排除`。

### 7.3 重复作品的合并原则（以后做去重时使用）

- **各自有独立评分的条目不合并**。例如：IMDb 上的 BBC 原版和豆瓣上的中文条目，如果对应的是两个不同的版本或不同的划分方式（系列整体 vs 按季），各自保留。
- 没有独立评分的条目（如 YouTube 上电视台重新上传的某一集），可以作为观看渠道挂到对应作品下。

