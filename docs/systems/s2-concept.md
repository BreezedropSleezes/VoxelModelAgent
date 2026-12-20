# S2 概念图 Agent

状态：设计（2026-11-16）。不写实现。  
上游契约名见 [`README.md`](README.md)：`InputBundle` 进，`ConceptSheet` 出。正交正/侧/顶是 **S3**。体素是 **S4**。

旧总览把「概念图」写成三视图。本篇改口：S2 的第一张视觉产物是 **一张可确认的单体概念图**。用户（或显式打开的自动门槛）接受之后，S3 才做正交三视。

---

## 1. 目标与非目标

### 1.1 目标

S2 收到已过 Gate A 的 `InputBundle` 之后，做完这些事才算结束：

1. 判断这是不是允许的独立物体（道具 / 物品 / 植物 / 动物）。
2. 需要时检索外形与配色，把网页图收成 **文字描述和色值**。
3. 先写出体积块简报，再生成 **1 轮 4 张** 候选概念图。
4. 用确定性检查滤掉不能体素化的图。
5. 交互模式下让用户点选一张；自动模式下只放行硬指标全过的最高分一张。
6. 落盘 `ConceptSheet`：被选中的 PNG、sidecar、取材 URL 与哈希。像素级网页原图不进入工单。

一句话：S2 回答「做的是这个东西吗」。S3 回答「三个正交面是否同一件东西」。S4 回答「方块像不像这组三视」。

### 1.2 非目标

- 不输出 `.vox` / `.qb` / `.glb`，不调用 `image_p1`。
- 不生产 S3 的 `ViewSet`。候选图里出现的正/侧/顶拼图视为失败，而不是提前完成 S3。
- 不把检索图、缩略图、IP-Adapter / 参考图条件送进画师。
- 不保存检索图字节，不把它们写进资产目录，不用它们做贴图。
- 不抓取、不解析、不入库任何石炉官方 `.qb` / `.vox`，不用官方模型当部件。
- 不做居民、持物的手、建筑外壳、墙、屋顶。动物允许，骑手不允许。
- 不在本阶段决定体素分辨率。色数目标只为了让下游好雕刻。
- 不把「同一 seed 再跑一遍画师」当成可复现。可复现的是 **已保存的 PNG + sidecar**。供应商 seed 只作最佳努力，禁止覆盖已接受文件。

### 1.3 输入与输出

**消费 `InputBundle`（S1 已填，本篇不改其字段所有权）：**

| 字段 | S2 怎么用 |
|------|-----------|
| `id` | 写进 `ConceptSheet.bundle_id` |
| `text` | 主体、状态、数量的唯一意图来源 |
| `artifacts[]` | 只读。`role=ortho_*` 时走跳过证明；`role=concept` 时只做规范检查；`role=reference` 时只做描述与取色；`image` 字节留在 S1 的工件里 |
| `constraints` | 读 `auto_accept_concept`、类别、是否允许追问。缺省：交互模式必须人工点选 |
| `seed` | 候选 seed 的基数。缺省 `42` |

**发出 `ConceptSheet`：**

```text
schema: concept_sheet/1
bundle_id
pick_id
image_path              # 1024×1024 PNG RGBA
sidecar_path
layout                  # MVP 恒为 single
palette_hint[]          # 3–8 个 RGB，不含键控底
viewpoint               # yaw 40°, pitch 15°
category                # prop | item | plant | animal
subject
assumption              # 展示给用户的一句假定，例如「整根、带叶」
gate                    # mode, hard_pass, metrics, codes
candidates[]            # 含落选 id，便于退回
refs[]                  # url + sha256 + retained:false
skip                    # 仅在正交三视跳过时非空
```

S3 的合法输入只有这一份对象。S3 读不到检索缓存，也读不到落选图以外的「顺便参考」。

**总装钉死：** 本张 ¾ PNG 是 Gate B 的外观锁，**不是** `ortho_front`。S3 的 `generated` 路径必须自己生成正交正视，再用 DINOv2 对照本张。禁止把 `image_path` 缩小后塞进 `JobImages.front`。详见 [`README.md` §4.2](README.md)。

---

## 2. Agent 循环（规划 → 工具 → 观察 → 问人 → 出图）

编排器是 **会工具调用的 LLM**（角色 `planner`，snapshot 见 [`s0-models.md`](s0-models.md)）。循环消息里 **不附带像素**，只产 JSON 工具调用和短句。看图是独立的 `vision` 请求。画师是另一个被钉死版本的图像模型。两角色分开，避免「会想的模型」和「会画的模型」绑死（混元 Image 3.0 把两段做进一个权重，见 §8；MVP 不这么部署）。

循环是 ReAct：每步先写一段内部 `thought`，再调用一个工具，把工具 JSON 当 `observation`。步数上限 **16**。出图最多 **2 轮 × 4 张**。追问最多 **2 次**（出图前 1 次，全军覆没后 1 次）。超限则停，失败码 `BUDGET_EXCEEDED`，不进 S3。

```text
InputBundle
  │
  ├─ 规划 ─────────────────────────────────────────────
  │    读 text + 工件角色
  │    建筑外壳 / 官方资产复刻 / 居民 → reject_* ，结束
  │    已有合格正交三视 → 写 skip 证明，结束（不画）
  │    用户自带概念图 → 只跑检查；不过则追问，禁止把照片直接送进 S3
  │
  ├─ 要不要问（出图前，最多 1 次）─────────────────────
  │    两种读法会得到不同的「主要体积块」或不同的色块角色
  │    → ask_user，带封闭选项
  │    否则把更简单的读法写进 assumption，继续
  │
  ├─ 取材（可失败，失败不阻断）──────────────────────
  │    无用户图，或用户图没有把主体说清：
  │      web_search → fetch_image（≤3）→ vision_describe → palette_extract
  │    有用户图：对用户工件做 vision_describe + palette_extract
  │    检索零结果或网络失败：refs=[] ，用语言知识继续
  │
  ├─ 想清楚再画 ──────────────────────────────────────
  │    style_brief：主体、3–6 个体积块、4–8 色、固定机位、负面词
  │    这一步是视觉思维链的文字部分，必须先于像素
  │
  ├─ 出图 ────────────────────────────────────────────
  │    generate_concept(mode=t2i, n=4, seeds=seed..seed+3)
  │    工具内部完成洋红键控、存 PNG、算硬指标
  │
  ├─ 观察 ────────────────────────────────────────────
  │    对 4 张自己的 PNG 再调用 vision_describe
  │    对照 StyleBrief：是不是该物体、是不是一张、是不是插画
  │
  ├─ 过门 ────────────────────────────────────────────
  │    硬指标失败的候选不可选
  │    4 张全灭 → 把失败原因写进负面词，换 seed+10..+13 再画 1 轮
  │    仍全灭 → ask_user 一次；仍无解则停
  │    有合格候选：
  │      交互：把合格图按分数排好，等用户点选
  │      auto_accept_concept=true：取硬指标全过的最高分
  │
  └─ 落盘 ConceptSheet，删除取材字节
```

### 2.1 规划时的分流

| 用户意图 | 动作 | 失败码 |
|----------|------|--------|
| 房屋、酒馆、谷仓、墙段、屋顶 | `reject_building` | `BUILDING_REJECTED` |
| 「按官方 `.qb` 复刻」「拆游戏模型」 | `reject_building` 同级的拒绝工具 | `OFFICIAL_ASSET_REJECTED` |
| 居民、手、在持物 | `ask_user`：「只做这件物品本身？」用户坚持要人 | `CHARACTER_OUT_OF_SCOPE` |
| 井、路牌、灯、箱、车、锅、篮 | 当道具，继续 | — |
| 动物 | 继续。站立、无鞍、无骑手 | — |
| S1 已给齐 `ortho_front/side/top` 且 S1 标记可用 | 不搜索、不画。`skip.reason=ortho_views_present` | — |
| 用户上传的图 `role=concept` | 跑与候选相同的硬检查 | 不过则 `USER_CONCEPT_FAILED` |
| 只给文字，或只给一张透视/照片 | 完整循环 | — |

「只做物品」被确认后，主体名词改成物品，手上的人不进入 prompt。

### 2.2 什么时候必须问

问的标准只有一条：**两个合理解释的主要体积块不同，或色块角色不同，而且猜错后用户不能靠「换一张」挽回。**

必须问的例子：

- 物种或状态改剪影：空篮 / 装满浆果的篮；整饼 / 切片；合盖箱子 / 打开的箱子。
- 材料改色块：木镐 / 石镐 / 铁镐。
- 句子里有人在拿东西：确认交付物是那件东西。
- 名词可能是建筑：门牌、干草捆，还是整栋谷仓。整栋直接拒绝，不必问。

不问的例子：机位（锁死 3/4）、体素尺寸、「要不要更可爱」、色相的细微深浅。数量缺省是 **一个完整物体**，写进 `assumption`，不问。

检索结果互相矛盾时，不把矛盾丢给用户看图片。把冲突写进简报的 `omit`，按用户原文的体积块画。

### 2.3 观察不是再写一段形容词

出图之后的观察必须调用 `vision_describe` 看 **自己生成的 PNG**。规划模型凭记忆宣称「画对了」不算观察。描述里的 `object` 对不上 `StyleBrief.subject`，该张记 `WRONG_OBJECT`。

---

## 3. 工具表

LLM 可见的工具只有下表。键控、哈希、硬指标在 `generate_concept` 内部，模型不能跳过。

### 3.1 `web_search`

| | |
|--|--|
| 作用 | 为外形、部件、常见配色找公开网页。结果是取材，不是参考图 |
| 输入 | `query: string`（≤120 字）、`k: 1..8`（缺省 6） |
| 输出 | `{results: [{title, url, snippet, domain}]}`。可以有缩略图 URL，调用方丢弃，不返回给模型，不展示在工坊里 |
| 侧效果 | RunLog 记查询词与 URL。不落图片字节 |
| 限制 | 每轮最多 1 次。查询词由模型写「孤立物体 + 白底/产品照片」这类外形检索。拒绝包含 `stonehearth`、`.qb`、`qubicle`、`asset rip` 的查询并改写；改写仍命中则返回空结果。不翻墙抓登录页 |

### 3.2 `fetch_image`

| | |
|--|--|
| 作用 | 把 **本轮 search 结果里的 URL** 拉下来，供描述和取色。看完即毁 |
| 输入 | `url: string`，`max_bytes: ≤4_000_000` |
| 输出 | `{ephemeral_id, sha256, width, height, mime, expires_at}`。无像素、无 data URL |
| 侧效果 | 字节只在进程临时区，TTL 15 分钟。描述与取色结束、或循环退出时删除。sidecar 只留 URL 与 sha256，`retained: false` |
| 限制 | 每轮最多 3 张。URL 必须与本轮 `web_search` 返回值字节级相同。仅 HTTPS。超时 8 秒。拒私网、拒重定向到私网、拒非图像 Content-Type、拒 `.qb/.vox/.zip`。长边缩到 768 再送视觉模型，并去掉 EXIF。拒绝表：游戏安装与资产站域名（配置文件，不写死在提示词里） |

用户自己的上传不走这个工具，用 S1 的 `artifact_id`。

### 3.3 `vision_describe`

| | |
|--|--|
| 作用 | 把一张图收成结构化说明。用于取材图，也用于自己生成的候选 |
| 输入 | `source: {ephemeral_id \| artifact_id \| candidate_id}` |
| 输出 | `{object, parts[], materials[], silhouette, viewpoint, held_item, background, palette_words[], flags[], confidence}`。`flags` 子集：`building, multi_object, photo, screenshot, text, cropped, empty` |
| 侧效果 | 无。文本可进 RunLog |
| 限制 | 不返回像素，不写「请临摹此图」。`confidence < 0.4` 时规划器不得把部件写死，改为 `ask_user` 或采用用户原文 |

### 3.4 `palette_extract`

| | |
|--|--|
| 作用 | 从前景估计少量 RGB，作为简报的色板事实 |
| 输入 | `source` 同上，`k: 4..8` |
| 输出 | `{colors: [{rgb, ratio}], background_rgb}` |
| 侧效果 | 无 |
| 限制 | 纯函数。先去掉近纯白/纯黑背景再计数。ΔE76 < 12 的颜色合并。输出最多 8 色。检索图与用户图都只贡献色值，不贡献纹理 |

无图且无检索时不调用。色板改由 `style_brief` 按物体类别给出（胡萝卜橙、叶绿），禁止全局暖土黄。

### 3.5 `style_brief`

| | |
|--|--|
| 作用 | 把意图、描述、色值收成画师唯一允许阅读的简报。这是风格 RAG 的汇合点 |
| 输入 | `text`，`captions[]`，`palettes[]`，`assumption`，`category` |
| 输出 | `StyleBrief`：`subject`，`category`，`masses[]`（3–6 个，各含形状与 1–2 色），`palette`（4–8 个 RGB），`viewpoint`（固定），`omit[]`，`prompt`，`negative`，`forks[]` |
| 侧效果 | 简报全文进入 sidecar |
| 限制 | 输入里没有图像张量。`prompt` 必须套 §4.3 的固定骨架，模型只能填主体、体积块和色值。禁止出现任何 URL。`forks.length ≥ 2` 且尚未问过用户时，工具返回 `needs_question`，规划器改为 `ask_user`，不得接着画 |

本地风格卡片（仓库里人写的短文，不是官方像素）作为固定检索文档拼进本工具的系统说明：块面、剪影可读、食物类参考统计约 4–11 色、小道具尺度。卡片来源是 `docs/food-ref-stats.md` 的数字，不是 `.qb`。

### 3.6 `generate_concept`

| | |
|--|--|
| 作用 | 文生图或（后续）按用户自己的图改风格。内部键控并打分 |
| 输入 | `mode: t2i \| i2i`，`prompt`，`negative`，`palette`，`seeds[]`，`n: 1..4`，`model_id`（必须在允许列表），`user_artifact_ids[]`（仅 i2i） |
| 输出 | `{candidates: [{id, path, sha256, seed, model, metrics, codes, hard_pass}]}` |
| 侧效果 | 写入 `concepts/<bundle_id>/<id>.png` 与同名 sidecar。不写体素 |
| 限制 | `n ≤ 4`。关闭供应商的 prompt 自动扩写。`mode=i2i` 的 `user_artifact_ids` 必须是本包用户工件；传入 `ephemeral_id` 直接 400。MVP 实现只打开 `t2i`；`i2i` 调用返回 `NOT_IN_MVP`。允许的 `model_id` 见 §4.1 |

### 3.7 `ask_user`

| | |
|--|--|
| 作用 | 挂起循环，等下一回合的选择 |
| 输入 | `question: string`，`options: string[]`（2–4 个）, `why: string` |
| 输出 | 本回合无 `ConceptSheet`。下一回合答案写回 bundle 的补充文本 |
| 侧效果 | 工坊上一张单选题。不展示检索原图 |
| 限制 | 每条问题一个决定。不允许开放式「请上传官方模型」。出图前最多 1 次，全灭后最多 1 次 |

### 3.8 `reject_building`

| | |
|--|--|
| 作用 | 终止本回合。建筑、官方资产复刻、以及确认后仍要居民时共用终止语义（码不同） |
| 输入 | `code`，`reason`，`evidence`（引用用户原文，不引用网页像素） |
| 输出 | `{ok: false, code}`。无 `ConceptSheet` |
| 侧效果 | RunLog。工坊显示原因和下一步（「改成独立道具再试」） |
| 限制 | 对本回合不可逆。不提供「先出个房子看看」 |

### 3.9 模型允许列表（配置钉死，sidecar 记录实际调用）

| 角色 | 模型 | 何时用 |
|------|------|--------|
| 主画师 | Recraft `recraftv4_1` 光栅 | 默认。`controls.colors` 锁 4–8 色，`controls.background_color` 锁洋红 |
| 快回退 | `gpt-image-2.6-flare` | Recraft 超时、5xx、或连续两轮 `PHOTOREAL`。`quality=medium`，`background=opaque` |
| 精修回退 | `gpt-image-2.6-sunburst` | 仅后续 i2i，用户要保留自己上传图的剪影 |
| 离线回退 | FLUX.2 `[klein]`，不够再 `[dev]` | 无外网密钥时。`disable_pup=true`，1024²，不传 `input_image` |

2026-11 的判断：

- **主画师用 Recraft，不用 FLUX / GPT Image 当默认。** 本阶段的失败主因是照片感和碎纹理。Recraft 是设计模型，API 能直接锁首选色和底色。FLUX.2 与 GPT Image 2.6 更强的是照片、排版和指令服从，那些能力在这里是负担。
- **不要 SVG。** Recraft 的矢量模式会留下细线和叠色，S4 会刻成碎渣。概念图一律是光栅 PNG。
- **不要 Imagen / Gemini 图像模型当主画师。** 它们偏产品摄影和图内文字。
- **不要 SDXL + ControlNet / IP-Adapter 当 2026 的画师。** 基底旧了。IP-Adapter 吃检索图等于把「只取材」破掉。ControlNet 的边缘/姿态锁留给 S3 的正交一致性，而且只有在 FLUX.2 多参考编辑不可用时才考虑。
- **不要 Midjourney。** 没有可钉死的工单级 API。
- **混元 Image 3.0**（约 80B MoE，13B 激活，原生先想再画）证明「先写思维链再扩散」有效。MVP 把思维链放在 `style_brief`，不自托管该模型。
- GPT Image 1.5 与 `gpt-image-2` 在官方文档中已是前代。新接入走 2.6 的快慢两档，sidecar 写完整模型 id，不写浮动别名。

键控在我们这边做。不依赖 GPT Image 的 `background=transparent`（边缘脏）。Recraft 也先画实色洋红，再由工具去底。

---

## 4. 概念图规范（像素 / 色板 / 背景 / 构图）

### 4.1 文件

| 项 | 规定 |
|----|------|
| 容器 | PNG，8-bit RGBA，sRGB，无隔行扫描，无自定义 ICC |
| 尺寸 | **1024 × 1024**。不为 S3 上采样到 2K：多出来的是毛孔和噪声，32³–64³ 用不上。不降到 512：用户无法判断物种与部件 |
| 布局 | `single`。一个物体，一张图。不做设定集拼图，不做精灵表 |
| 主体占比 | 不透明像素占全图 **0.18–0.62**，完整入画，四周留白 |
| 机位 | 四分之三：偏航约 40°，俯角约 15°。物体立在隐含地面上，接触关系看得出，但不画投影块 |
| 色数 | 前景目标 **6–8**。硬上限 16（ΔE76 < 12 合并之后）。食物道具下游常见 4–11 色，概念图略宽，把合并留给 S4 |
| 色相 | 跟物体走。简报里的色是唯一色相来源 |
| 背景 | 生成时平涂 `#FF00FF`。工具把与洋红距离 ≤ 8（RGB 各通道）的像素 alpha 置 0，并做 1 px 去洋红边。用户预览再垫在 `#E7E2D6` 上。主体确实需要洋红时（罕见），改键控色 `#00FF00`，并在简报色板里禁用该色 |
| 边缘 | 色块之间硬边。允许一档明暗（每个体积块最多 2 色）。不允许渐变皮肤、孔隙、污渍、水珠、细毛、金属拉丝 |
| 文字 | 无字母、无水印、无标尺、无色卡图例（色值只活在 JSON 里） |

落选候选可以留在同一 `concepts/<bundle_id>/` 下，直到用户点选后 7 天清理。`ConceptSheet.image_path` 只指向入选图。入选图一经写入，重跑画师不得覆盖。

### 4.2 构图：借设定集的纪律，不交设定集

游戏模型表（model sheet / turnaround）的传统是：同一设计、正交、平光、中性姿势、全身入画、色标注在旁边。扩散模型两次调用之间没有记忆，所以业界流程是先锁一张主设计，再用它去约束其他角度。

S2 只生产那张 **主设计**。角度用 3/4，因为用户认物种靠体积，不靠顶视。正交、同尺度、无透视的正/侧/顶是 S3，在 Gate B 之后，用入选图当唯一外观锁。

S2 从设定集传统里拿走的是约束，不是版式：一个物体、完整入画、平涂色、部件少、没有场景。提示词的负面词包含 `orthographic model sheet` 与 `sprite sheet`，防止画师抢做 S3。

### 4.3 提示词骨架

`style_brief` 只能替换花括号。其余文字逐字进入画师。

正向：

```text
A single {subject} as one game-prop concept for a stylized voxel village.
Three-quarter view, yaw 40 degrees, pitch 15 degrees, entire object in frame, centered, resting so the ground contact is clear.
Major volumes only: {masses_sentence}.
Chunky readable volumes, big simple parts, flat local color, hard edges between color regions, one shade step per volume at most.
Palette, use these and no others: {hex_list}.
Background: flat solid magenta #FF00FF, no floor texture, no cast shadow, no scenery.
Stylized illustration with clay-like chunky forms.
```

负向（固定）：

```text
photorealistic, photograph, octane render, subsurface scattering, pores, filigree,
particles, thin wires, hair strands, dirt specks, water drops, text, watermark, logo,
multiple objects, hands, people, scenery, table, grass, room, isometric town,
building, house, cutaway, blueprint, orthographic model sheet, sprite sheet,
official game screenshot
```

`masses_sentence` 由体积块生成，例如：`tapered orange root; three chunky green fronds on top`。不要形容词堆砌（「精致」「史诗」「8k」）。

多样性只来自 seed（`seed` 到 `seed+3`）。四张用同一简报，用户比的是抽卡，不是四套互相矛盾的设计。第二轮才允许把失败码翻译成额外负向句，例如 `no photographic texture`。

### 4.4 出图后的键控顺序

1. 画师返回的字节若不是 PNG，先解码成 RGBA。
2. 缩放到正好 1024²（封面居中，缺边填洋红）。不允许非均匀拉伸。
3. 洋红键控与去边。
4. 算 §6 的硬指标。
5. 与 sidecar 一起原子写入（先临时文件再改名）。

---

## 5. sidecar 元数据 schema

路径：`concepts/<bundle_id>/<candidate_id>.json`，与 PNG 并列。入选者的路径写入 `ConceptSheet.sidecar_path`。

```json
{
  "schema": "concept_sidecar/1",
  "id": "cnd_01HXYZ",
  "bundle_id": "bun_01HABC",
  "created_at": "2026-11-16T02:10:00Z",
  "layout": "single",
  "image": {
    "path": "concepts/bun_01HABC/cnd_01HXYZ.png",
    "mime": "image/png",
    "width": 1024,
    "height": 1024,
    "color_type": "rgba8",
    "sha256": "<png bytes>",
    "background_policy": "magenta_key",
    "key_rgb": [255, 0, 255],
    "key_tolerance": 8
  },
  "prompt": "<sent to the painter, no URLs>",
  "negative": "<fixed plus round-2 additions>",
  "reasoning": {
    "subject": "carrot with leafy top",
    "category": "plant",
    "assumption": "整根，带叶，不是切片",
    "masses": [
      {"name": "root", "shape": "tapered cone", "colors": ["#E07A2F", "#C45C1A"]},
      {"name": "leaves", "shape": "three chunky fronds", "colors": ["#3E7A3A", "#2F5A28"]}
    ],
    "viewpoint": {"name": "three_quarter", "yaw_deg": 40, "pitch_deg": 15}
  },
  "palette": [
    {"rgb": [224, 122, 47], "role": "root"},
    {"rgb": [196, 92, 26], "role": "root_shade"},
    {"rgb": [62, 122, 58], "role": "leaf"},
    {"rgb": [47, 90, 40], "role": "leaf_shade"}
  ],
  "seed": 42,
  "model": {
    "provider": "recraft",
    "id": "recraftv4_1",
    "snapshot": "recraftv4_1",
    "upsampling": false,
    "quality": null
  },
  "planner": {"id": "<pinned llm snapshot>", "brief_sha256": "<style brief canonical json>"},
  "refs": [
    {
      "role": "material",
      "url": "https://example.com/carrot.jpg",
      "sha256": "<fetched bytes, then deleted>",
      "retained": false
    }
  ],
  "user_images": [
    {"artifact_id": "art_1", "sha256": "<s1 bytes>", "used_as": "caption_and_palette"}
  ],
  "round": 1,
  "gate": {
    "hard_pass": true,
    "codes": [],
    "metrics": {
      "fg_coverage": 0.41,
      "border_transparent": 0.995,
      "palette_count": 6,
      "speckle_count": 0,
      "largest_component_ratio": 0.97,
      "hf_variance": 40.0
    }
  }
}
```

约束：

- `refs[].retained` 必须是 `false`。出现图像字节、data URL、本地缓存路径即 schema 非法。
- `prompt` 与 `negative` 不得含 `http`。
- `user_images[].used_as` 在 MVP 只允许 `caption_and_palette`。后续 i2i 才允许 `edit_source`。
- 跳过概念图时不伪造本 schema。`ConceptSheet.skip = {reason: "ortho_views_present", checked_at}`，`pick_id` 为空。

---

## 6. 过门与人工确认

Gate B 放行的充要条件：

1. 有 `pick_id`，且该候选 `hard_pass=true`。
2. 交互模式：`pick_id` 来自用户点击。自动模式：`constraints.auto_accept_concept=true`，且该张是合格候选里分数最高者（分数见下；平分取更小 seed）。
3. 取材字节已删除。
4. 不是建筑、不是官方资产任务、不是居民。

用户不能把硬失败覆盖进 S3。软失败只在用户点名「就用这张」时放行，并在 `gate.codes` 里保留软码，让 S3 知道风险。

### 6.1 硬失败（不可点选，不可自动放行）

指标在键控之后的 RGBA 上计算。

| 码 | 判定 |
|----|------|
| `EMPTY` | 不透明像素 < 1% |
| `SUBJECT_TOO_SMALL` / `SUBJECT_TOO_LARGE` | 前景占比不在 0.18–0.62 |
| `CROPPED` | 前景外接框贴到距边缘 < 8 px |
| `BUSY_BG` | 最外 8 px 的透明比例 < 0.98 |
| `MULTI_OBJECT` | 最大连通域 < 前景的 0.85 |
| `TINY_NOISE` | 面积 < 前景 0.2% 的连通域超过 6 个 |
| `PALETTE_OVERFLOW` | 前景颜色按 ΔE76 < 12 合并后仍 > 16 |
| `HIGH_FREQ` | 前景亮度的拉普拉斯方差 > 120（0–255 图）。初值，用 10 张黄金概念图标定后再冻住 |
| `PHOTO_OR_SCREENSHOT` | `vision_describe.flags` 含 `photo` 或 `screenshot` |
| `TEXT` | 描述或 OCR 读出长度 ≥ 2 的字符串 |
| `WRONG_OBJECT` | 描述的物体名词对不上 `subject` |
| `IS_SHEET` | 描述判断为多视图拼图、蓝图或精灵表 |
| `BUILDING` | 描述含建筑外壳（规划阶段就应已经拒绝） |

`HIGH_FREQ` 的 120 是起点，不是物理常数。标定方法写在测试计划里：同一简报的「明显照片」必须失败，「平涂胡萝卜」必须通过。

软失败：合并后色数 9–16（`PALETTE_WIDE`）、描述为 `render` 而不是 `photo`（`RENDER_LIKE`）。可以展示，默认不预选。

分数（只用于排序）：`100 - 8*(palette_count-6) - hf_variance/10`，硬失败者不参与。

### 6.2 本阶段怎么失败

| 现象 | 原因 | 闸门 |
|------|------|------|
| 物种错、多画一件东西 | 检索描述污染了简报，或提示词堆了场景 | `WRONG_OBJECT` / `MULTI_OBJECT`；第二轮删掉冲突部件 |
| 背景是桌子、草地、房间 | 画师补景；键控只去洋红 | `BUSY_BG`。不要把「去掉背景」留给 S3 |
| 照片、毛孔、油亮高光 | 模型默认写实；扩写把简报改坏了 | `PHOTO_OR_SCREENSHOT` / `HIGH_FREQ`。确认 `upsampling=false`，再换 Recraft → flare |
| 细碎高光、脏边 | 色数爆炸，S4 会变成胡椒面 | `PALETTE_OVERFLOW` / `TINY_NOISE` |
| 画成三视图拼图 | 提示词误用了「model sheet」 | `IS_SHEET`。这张不能当成 S3 已完成 |
| 检索图被看成必须临摹的构图 | 违规把 ephemeral 送进了 i2i | 工具层 400。测试要覆盖这个拒绝 |
| 用户照片直接过门 | 照片剪影经不住正交化 | `PHOTO_OR_SCREENSHOT`。后续只允许「按描述重画」，不允许照片原图进入 S3 |
| 搜索挂了就不出图 | 把取材误当成开关 | 不设此失败码。无 refs 仍可画，用户在 Gate B 纠错 |
| 四张都不像 | 简报歧义，或两轮预算用尽 | 问一次；再失败则 `CONCEPT_NOT_ACCEPTED`，停在 S2 |

停在 S2 时工坊没有三视槽、没有体素按钮。

### 6.3 人工确认的界面语义

合格候选以 2×2 展示，垫色 `#E7E2D6`，不展示检索图。每张图下只放短句：`assumption` 与色数。用户三选一：点选一张、选「都不是」并给一句修改、或改封闭选项（若本回合问过）。

「都不是」消耗第二轮画图预算。修改句只能改体积块与色，不能把任务改成建筑；改成建筑则 `reject_building`。

自动门槛默认关闭。批处理和回归可以打开。打开后仍过硬指标，并在 `gate.mode="auto"` 留下证据。

---

## 7. MVP 工具最小集 vs 后续

### 7.1 MVP 就这些

- 工具：`web_search`、`fetch_image`、`vision_describe`、`palette_extract`、`style_brief`、`generate_concept(t2i)`、`ask_user`、`reject_building`。
- 画师：Recraft `recraftv4_1`，失败再 `gpt-image-2.6-flare`。
- 布局：只有 1024² 单图，3/4。
- 候选：4 张，同一简报，两轮上限。
- 确认：工坊点选；自动门槛默认关。
- 跳过：正交三视齐全则只写 skip 证明。用户自带概念图只检查，不重画。
- 规划器 / 画师 / 搜索的具体 id、HTTP、回退链见 [`s0-models.md`](s0-models.md)。sidecar 钉 snapshot。规划器与画师分账号、分超时（规划 30 s，单张出图 60 s）。

MVP 完成的定义：纯文字「带叶胡萝卜」能出 4 张、用户点一张、磁盘上只有 PNG 与 sidecar、没有检索图文件、S3 能只靠 `ConceptSheet` 开工。建筑请求零张图。

### 7.2 明确后置

| 项 | 为什么现在不做 |
|----|----------------|
| `generate_concept(i2i)` | 只服务用户自己的上传。FLUX.2 多参考（最多 8 张）或 GPT Image 2.6 Sunburst 编辑。权重调低，提示词写「保留剪影、改成块面」，避免复刻照片纹理 |
| 用户概念图不合格时的「按描述重画」 | MVP 先停下来问。后置用 i2i/t2i 产一张新插画，仍走同一硬指标 |
| 转面条（3/4 + 侧 + 正 横条） | 容易被误当成 S3。真要做，`layout=strip` 且 S3 必须拒绝把它当正交图 |
| 跨任务风格记忆 | 只用本用户已接受的 `ConceptSheet` 色板与体积块文本。仍不存网页图。对应智能体等级 L4，MVP 停在 L3（看见这一张再决定重画或追问） |
| ControlNet / IP-Adapter | S3 正交锁形的备胎。禁止指向检索 URL |
| 混元 Image 3.0 自托管 | 思维链已经在 `style_brief`。等离线画师质量不够再评估 |
| 把检索缩略图显示在工坊 | 增加传播面。用户只看我们生成的图 |

---

## 8. 风险与参考链接

### 8.1 风险

| 风险 | 设计上的处理 |
|------|----------------|
| 画师把简报扩写成照片 | 主画师选有色板/底色旋钮的模型；强制 `upsampling=false`；`PHOTO` 与 `HIGH_FREQ` 硬拒 |
| 检索图经图像条件泄漏进作品 | `fetch_image` 的 id 不能进入 `generate_concept`；测试锁死 |
| 缩略图公平使用被误读成「可以入库、可以当参考图」 | 搜索判例允许的是搜索引擎的检索展示。我们不展示、不保存、不训练、不图像条件。sidecar 只有 URL 与哈希 |
| 官方模型被搜进部件库 | 查询词拒绝表 + 拒绝码 `OFFICIAL_ASSET_REJECTED` + 仓库继续禁止 `.qb` 二进制 |
| 用户在 Gate B 放行一张脏图 | 硬失败不可覆盖。软失败留码给 S3 |
| seed 复现不了像素 | 接受。复现物是已存 PNG 的 sha256。S4 才要求同输入同体积 |
| 规划器偷看失败候选后无限改提示词 | 两轮、16 步、2 次追问，然后 `CONCEPT_NOT_ACCEPTED` |
| S2 顺手画了三视图 | `IS_SHEET` 硬拒，提示词负面词写明 |
| 色数阈值拍脑袋 | `HIGH_FREQ` 与色数用黄金集冻住；食物统计 4–11 色只约束目标区间 |

### 8.2 经典与近期工作（本设计采纳的点）

编排：

- ReAct（Yao 等，ICLR 2023）：思考、行动、观察交替。S2 用有限工具和步数预算实现，不让模型写任意代码。[arXiv:2210.03629](https://arxiv.org/abs/2210.03629)
- MM-ReAct（Yang 等，2023）：多模态 ReAct。观察必须是工具返回，包含看图。[arXiv:2303.11381](https://arxiv.org/abs/2303.11381)
- GenArtist（2024）：MLLM 拆任务、调画图/编辑工具、再验证纠错。我们只保留「生成 → 看图 → 最多重画一轮」，不引进开放式修补树。[arXiv:2407.05600](https://arxiv.org/abs/2407.05600)
- Generation Chain-of-Thought / GoT（NeurIPS 2025）：扩散之前先写语义与空间关系。对应 `StyleBrief.masses` 与固定机位，先于 `generate_concept`。[NeurIPS 论文](https://papers.nips.cc/paper_files/paper/2025/hash/61960fdfda4d4e95fa1c1f6e64bfe8bc-Abstract-Conference.html)
- Visual Sketchpad（Hu 等，NeurIPS 2024）：用草图当视觉思维链。S2 **不**让规划器画草图像素；视觉思维链是体积块文本，加上对成图的再描述。[arXiv:2406.09403](https://arxiv.org/abs/2406.09403)
- ToolArtist（2026）：同一策略里交错推理、搜索和出图。用来提醒步数会膨胀；我们用预算截断。[arXiv:2608.04436](https://arxiv.org/abs/2608.04436)
- Agentic Visual Generation（2026）：按控制器能决定什么分级。MVP 目标是 L3（看见本张结果再改下一步）。跨工单记忆是 L4，后置。[arXiv:2609.06758](https://arxiv.org/abs/2609.06758)

风格与控制：

- RAG（Lewis 等，2020）：检索增强的是 **描述和色值**，不是像素。[arXiv:2005.11401](https://arxiv.org/abs/2005.11401)
- ControlNet（Zhang、Rao、Agrawala，2023）：空间条件。对单张 3/4 概念图过剩，留给 S3 备胎。[arXiv:2302.05543](https://arxiv.org/abs/2302.05543)
- IP-Adapter（Ye 等，2023）：图像提示。禁止套在检索图上。[arXiv:2308.06721](https://arxiv.org/abs/2308.06721)
- 设定集流程：先锁主设计，再以高参考强度出其他角度。主设计即 Gate B 的入选图；其他角度属 S3。实践说明见 [Floniks turnaround 笔记](https://floniks.com/learn/workflows/character-turnaround-workflow)。

画师（2025–2026，以各厂商文档为准）：

- Recraft V4.1 光栅与 `controls.colors` / `controls.background_color`：[Recraft API](https://www.recraft.ai/docs/llms-full.txt)
- FLUX.2 多参考编辑与 `disable` prompt upsampling：[BFL FLUX.2](https://bfl.ai/blog/flux-2)，[编辑文档](https://docs.bfl.ai/flux_2/flux2_image_editing)
- GPT Image 2.6 Flare / Sunburst；1.5 与 gpt-image-2 为前代：[OpenAI 图像指南](https://developers.openai.com/api/docs/guides/image-generation)，[更新日志](https://developers.openai.com/api/docs/changelog)
- HunyuanImage 3.0 技术报告（原生 CoT 再生成）：[arXiv:2509.23951](https://arxiv.org/abs/2509.23951)

版权与范围：

- 检索缩略图：Kelly v. Arriba Soft, 336 F.3d 811 (9th Cir. 2003)；Perfect 10 v. Amazon.com, 508 F.3d 1146 (9th Cir. 2007)。索引是一回事，保存为资产或当作图像提示是另一回事。
- 生成式训练与输出的版权仍未定论，本系统不训练：[U.S. Copyright Office, AI](https://www.copyright.gov/ai/)
- 石炉可模组，不等于可以拆官方模型：[建模约定](https://stonehearth.github.io/modding_guide/modding_guide/basic/art/modeling/index.html)，[模组范围](https://stonehearth.github.io/modding_guide/modding_guide/essentials/modding_scope/index.html)

仓库内对照：食物样例只有色数与尺寸统计（约 4–11 色，网格约 10³–12³），见 [`../food-ref-stats.md`](../food-ref-stats.md)。总装过门见 [`README.md`](README.md)。
