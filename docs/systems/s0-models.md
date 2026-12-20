# S0 模型运行时

状态：设计（2026-11-16）。不写实现。  
S1–S4 说「做什么」。本篇说 **谁在哪一步调模型、怎么调、调哪一个、调几次**。总装见 [`README.md`](README.md)。开工切片见 [`work-plan.md`](work-plan.md)。

产品不是「一个永远在转的超级 Agent」。过门已经把流程钉成流水线。模型只出现在流水线里标出来的节点。节点以外禁止私自再调。

**前期默认全部走 API Key。** 规划、看图、出概念图、搜网页、抠图、图生三维，都不在本机加载大权重、不要求 CUDA。本机只做：纯函数闸门、把云端 GLB **正交渲染成三张 PNG**、体素雕刻。

本地模型 **要探索，但后置**。角色（`segment` / `ortho_mesh` / 以后的本地画师）保持同一套接口，换 `HEARTHVOX_S3_BACKEND=local` 即可，不改 S1–S4 业务规则。W0–W6 不把它当开工条件。

---

## 1. 目标与非目标

### 1.1 目标

1. 把所有模型调用收成 **角色（role）**：规划、看图、画概念、搜网页、抠图、估姿态、抬正交、比身份。角色写在 `config/models.yaml`，工单 sidecar 记实际 id。
2. 外层是 **有限状态机**（过门 A–D）。只有 S2 概念图是 ReAct **内循环**。
3. 规划器对话里 **不附带像素**。看图走 `vision_describe` 的独立请求。检索图因此进不了画师，也进不了规划器上下文。
4. 密钥只在环境变量。模型 id 不写死在 prompt 里。测试用 `mock` 供应商，不打外网。

### 1.2 非目标

- 不引入 LangChain / LlamaIndex 当运行时。循环就几十行：调模型 → 执行工具 → 写回 observation。
- 不打开供应商托管的 `web_search` / `image_generation` 工具。搜和画必须走我们的函数，否则预算、拒词、不存网图全失效。
- 不让同一个权重既想又画（混元 Image 3.0 那种）。规划器出 JSON，画师出 PNG。
- S4 不调任何生成模型。S1 MVP 不调 LLM（建筑词用词表）。
- 不把「latest」别名写进工单。浮动名只允许出现在配置的 `alias` 注释里，运行必须解析成 snapshot。

### 1.3 经典依据

| 做法 | 来源 | 我们怎么用 |
|------|------|------------|
| 工作流为主、Agent 为辅 | Anthropic *Building effective agents*（工作流 vs 自主 Agent） | 外层 FSM；只在「还缺哪块外形信息」时开 S2 循环 |
| ReAct | Yao 等，ICLR 2023 | 仅 S2：thought → 一个工具（或一组无依赖并行工具）→ observation |
| 工具调用 | OpenAI Responses / 各家 function calling | 规划器只出 tool call，禁止自由文本当像素 |
| 供应商门面 | 12-factor config；LiteLLM 一类路由的教训 | 自己写薄适配器。不把 LiteLLM 当运行时依赖 |
| 钉 snapshot | 工单可复放 | sidecar 写完整 model id，不写 `gpt-5.5` 这种会漂的别名 |

---

## 2. 两层运行时

```
用户回合
   │
   ▼
┌──────────────────────────────────────────┐
│  外层 FSM（不是 LLM loop）                 │
│  ingest → Gate A → (S2) → Gate B          │
│         → (S3) → Gate C → S4 → Gate D     │
│  改稿：一次结构化分类，跳回对应状态         │
└──────────────────────────────────────────┘
         │                    │
         │ 仅 research_then_   │ 确定性管线
         │ concept 等          │ 云 API 抠图 + 图生三维
         ▼                    │ 本机正交渲染 + 闸门 + P1
┌─────────────────┐           │
│ S2 ReAct 内循环  │           │
│ 步数 ≤16         │           │
│ 出图 ≤2×4        │           │
│ 追问 ≤2          │           │
└─────────────────┘
```

**原则：** 已经知道下一步是什么（抠图、抬正交、雕刻）→ 单次或固定管线。还不知道缺描述、缺色、要不要问人 → 才 loop。

改稿分类是 **一次** 结构化输出，不是再开一个 Agent：「叶子再长」→ `s4_op`；「缺了一瓣叶子」→ `s3_retry`；「这根本不是胡萝卜」→ `s2_retry`。

---

## 3. 角色表（MVP 钉死的 id）

配置文件 `config/models.yaml` 是权威。下面是 2026-11-16 的缺省。换模型只改配置和本表，不改 S1–S4 的业务规则。

| 角色 | 调用方 | 供应商 | 钉死的 id | 形态 |
|------|--------|--------|-----------|------|
| `planner` | S2 循环、改稿分类 | OpenAI Responses | `gpt-5.2-2025-12-11` | 文本 + 工具。`reasoning.effort=none`，`text.verbosity=low` |
| `vision` | `vision_describe`、`style_brief` 内部 | 同上，另一套系统提示 | 同 snapshot | **单次** 结构化输出 + 图 |
| `painter` | `generate_concept` | Recraft | `recraftv4_1` 光栅 | **4 路并行**，各 `n=1` |
| `painter_flat` | 主画师连续 `PHOTOREAL` | Recraft | `recraftv4_1_utility` | 同价；平光、场面简单。仍要 ¾ 提示词，不改机位 |
| `painter_fast` | Recraft 超时/5xx 或两轮仍照片 | OpenAI Images | `gpt-image-2.6-flare` | `quality=medium`，`background=opaque`，`output_format=png` |
| `search` | `web_search` | Brave | Web + Image 两个 REST | **每 S2 回合最多 1 次** |
| `segment` | S3 主体 | **fal API** | `fal-ai/birefnet`（Light） | **单次**。概念图已有合格 alpha 时可跳过 |
| `ortho_mesh` | S3 `generated` | **fal API** | `fal-ai/trellis-2` | **单次** 图→GLB（带纹理） |
| `ortho_mesh_fb` | TRELLIS 失败 | **fal API** | `fal-ai/hunyuan3d/v2`（`textured_mesh=true`） | **单次** |
| `identity` | S3 闸门 | 可选本机 CPU | `facebook/dinov2-base` | **单次** 余弦。无权重则警告，不挡人工 Gate C |

`orient`（Orient Anything）**不进前期**。`generated` 路径用网格包围盒站立假设 + 人可翻轴；`uploaded` 路径用灭点纯函数，不调姿态网络。

**明确不用（前期）**

| 东西 | 原因 |
|------|------|
| Recraft `_vector` / SVG | S4 会刻成碎线 |
| Recraft `style_reference_urls` | 等于把参考图送进画师 |
| OpenAI 托管 `web_search`、`image_generation` | 绕开我们的拒词和预算 |
| 用 GPT Image / Recraft **直接画**正侧顶 | 三次调用无记忆，一致性过不了闸门。三视必须从同一份网格渲 |
| 本机 CRM / Orient Anything / 自托管 BiRefNet | 要 CUDA 和权重，前期不作为开工条件 |
| 把云端 GLB 直接体素化当完成 | 网格是 S3 中间件。雕刻仍走三视 + `image_p1` |
| Hunyuan 3.1 Pro 当缺省 | 约 $0.375/次，对 32³ 过重；作后置质量档 |
| `gpt-5.5` / GPT-6 当规划器缺省 | 16 步循环太贵 |
| Midjourney | 无工单级 API |
| S1 的 CLIP/BLIP、rembg | 已后置 |

V4.1 **没有** `negative_prompt`。适配器把 S2 负向骨架 **写进正向 prompt 末尾**（`Avoid: ...`），不要对 Recraft 传该字段。

---

## 4. 调用矩阵（每一步）

「几次」指一个成功的文字→模型工单。跳级会少整段。

### 4.1 S1 输入 — 零次模型

纯函数：魔数、EXIF、sRGB、词表拒建筑。文件名不进任何模型上下文。

### 4.2 S2 概念图 — 唯一的 LLM loop

| 步骤 | 角色 | 单次还是 loop | 上限 | 怎么调 |
|------|------|----------------|------|--------|
| 规划一步 | `planner` | **loop** | 16 步 | Responses API，`previous_response_id` 只在本循环内用。工具白名单 = S2 八个函数。禁止并行里夹带 `generate_concept` 与 `ask_user` |
| `web_search` | `search` | 每回合最多 1 | 查询 ≤120 字 | Brave `GET /res/v1/web/search` 与 `GET /res/v1/images/search` 同词各一发，合并后只把 `title,url,snippet,domain,image_url?` 回给模型。缩略图字节丢掉 |
| `fetch_image` | HTTP GET | ≤3 | TTL 15 min | 仅 HTTPS、仅本轮返回过的 URL。长边 768、去 EXIF。**不**进规划器消息 |
| `vision_describe` | `vision` | 每张图 1 次 | 取材 ≤3 + 候选 ≤4 + 用户图 | 独立请求：系统提示要 JSON schema，图用 `image_detail=low`。规划器只看到 JSON |
| `palette_extract` | 无模型 | 纯函数 | — | k-means / 直方图，ΔE76 合并 |
| `style_brief` | `vision`（无图） | **1 次** | 15 s | 结构化输出填 `subject,masses,palette,omit,forks`。Python 套 S2 正向骨架。模型不许交原始 painter prompt |
| `generate_concept` | `painter` | 每轮 4 张 | 2 轮 | 见 §5.2 |
| `ask_user` / `reject_*` | 无模型 | 挂起或终止 | 问 ≤2 | 不打供应商 |

并行规则：同一步可以并行多个 `vision_describe`（看 4 张候选）。`generate_concept` 内部 4 路并行，对规划器仍是一次工具调用。

超限：`BUDGET_EXCEEDED`，不进 S3。

### 4.3 S3 三视图 — 无 LLM loop，前期全是 API + 本机渲染

`generated`（¾ 概念图）：

| 步骤 | 角色 | 次数 | 怎么调 |
|------|------|------|--------|
| 需要时抠前景 | `segment`（fal BiRefNet） | 0 或 1 | 概念图 alpha 已合格则跳过。否则 `POST fal.run/fal-ai/birefnet`，`output_mask=true`，`sync_mode=true` |
| 垫灰底 | 纯函数 | 1 | 透明像素填 `#808080`。图生三维接口要简单底，不要洋红 |
| 图→带纹理 GLB | `ortho_mesh` | **1** | fal TRELLIS-2；失败一次改 Hunyuan3D v2 textured |
| 正交渲三张 | 本机，无云、无 CUDA | 3 相机 | 平光、无投影、透明底、512²，再最近邻 ≤64。网格对齐 S3 像素契约 |
| 身份 / 色板 / IoU | `identity` 可选 + 纯函数 | — | 与总装闸门相同 |

`uploaded`：不调 TRELLIS。可调一次 BiRefNet 清脏底。仍禁止把 ¾ 缩小当正视。

云端 GLB **只活到三张 PNG 落盘**，不进 `JobImages`，不进 P1。P1 吃的永远是正交小图。

### 4.4 S4 体素 — 零次模型

`image_p1`、Wu、第一命中、封闭腔、导出。LLM 若输出 `.vox` 字节，该轮拒绝。

### 4.5 改稿 — 一次 LLM，不是 loop

用户在 Gate D 之后说话。`planner` 带结构化 schema：`{target: s4_op|s3_retry|s2_retry|reject, op?, reason}`。`reasoning.effort=none`。然后 FSM 跳状态。禁止在这一步直接调画师。

### 4.6 一单大概多少钱（数量级）

| 项 | 次数 | 约价 |
|----|------|------|
| Recraft 4–8 张 | $0.035 / 张 | $0.14–0.28 |
| 规划 + 看图 | ≤20 次小请求 | 几分钱量级 |
| fal BiRefNet | 0–1 | 很低 |
| fal TRELLIS-2（或 Hunyuan v2 textured） | 1 | 美元量级，是前期 S3 主成本 |
| 快回退 Flare | 仅 Recraft 挂时 | 高于 Recraft，故不默认 |

---

## 5. 怎么调用

### 5.1 规划器 / 看图（OpenAI Responses）

```text
POST https://api.openai.com/v1/responses
Authorization: Bearer $OPENAI_API_KEY
```

可配 `OPENAI_BASE_URL`（兼容网关）。

约束：

- `model` = 配置里的 snapshot，不是 `gpt-5.2`。
- `tools` = 我们注册的 function，**不含** hosted `web_search` / `image_generation` / `code_interpreter`。
- S2 循环消息：系统提示 + 用户意图（S1 的 `intent.prompt`）+ 工具 JSON。不附 image part。
- `vision_describe`：另开请求，input 含压缩后的图。返回必须过 JSON schema。
- 超时 30 s。429 指数退避最多 2 次。第三次算本步失败，不吞掉预算上限。
- 禁止把文件名、检索 URL、data URL 放进 painter 相关字段。

### 5.2 画师（Recraft）

```text
POST https://external.api.recraft.ai/v1/images/generations/raster
Authorization: Bearer $RECRAFT_API_TOKEN
```

走 `/raster` 以免误开 SVG。

每张一张请求（不要 `n=4` 共用一个 seed）：

```json
{
  "prompt": "<S2 骨架，负向已拼在末尾 Avoid: ...>",
  "model": "recraftv4_1",
  "size": "1024x1024",
  "n": 1,
  "random_seed": 42,
  "image_format": "png",
  "response_format": "b64_json",
  "controls": {
    "colors": [{"rgb": [230, 110, 40]}, {"rgb": [40, 130, 50]}],
    "background_color": {"rgb": [255, 0, 255]}
  }
}
```

- 禁止 `style_id` / `style_reference_urls`。
- 超时 60 s / 张。4 路并行。
- 先落盘再把 b64 丢掉。Recraft 的 url 只有约 24 小时，所以 MVP 直接要 `b64_json`。
- 回退链：`recraftv4_1` → 连续两张 `PHOTOREAL` 则本轮改 `recraftv4_1_utility` → 仍照片或 5xx 则 `gpt-image-2.6-flare`（`background=opaque`，洋红靠我们键控，不靠供应商透明底）。

### 5.3 搜索（Brave）

```text
GET https://api.search.brave.com/res/v1/web/search
GET https://api.search.brave.com/res/v1/images/search
Header: X-Subscription-Token: $BRAVE_API_KEY
```

`safesearch=strict`。查询命中拒词（`stonehearth`、`.qb`、`qubicle`、`asset rip`）则改写；改写仍命中则空结果。`fetch_image` 的 URL 必须与本轮返回值字节级相同。

无钥或网络失败：`refs=[]`，S2 继续用语言知识画。**搜索不是开关。**

### 5.4 S3 云 API（前期）

**抠图**

```text
POST https://fal.run/fal-ai/birefnet
Authorization: Key $FAL_KEY
```

`model=General Use (Light)`，`operating_resolution=1024x1024`，`output_mask=true`，`output_format=png`。图先传到 fal 文件接口或 data URI（以当时 fal 文档为准），不要把检索图 URL 转给 fal。

**图生三维**

```text
POST https://fal.run/fal-ai/trellis-2
Authorization: Key $FAL_KEY
{ "image_url": "<已垫灰底的概念图>", "seed": <job seed> }
```

超时 180 s（队列）。失败一次：

```text
POST https://fal.run/fal-ai/hunyuan3d/v2
{ "input_image_url": "...", "seed": <job seed>, "textured_mesh": true }
```

禁止把概念图当 `style_reference` 再画三张透视。

**本机正交渲染（不是模型）**

下载 GLB → 三台相机（正 −Z、右 +X、顶 −Y）→ 平光、无投影、透明底 → 512² PNG → 最近邻到 `voxel_size`。实现可用 trimesh / pyrender；Windows 上 EGL 不可用时改 pyglet 或无界面 Blender。渲染失败 = `RENDER_FAILED`，不是 `MODEL_MISSING`，不要改用文生图补三视。

网格朝向不对：给人翻转开关，不自动瞎转。

### 5.5 密钥与配置

环境变量（不入库）：

```
OPENAI_API_KEY
OPENAI_BASE_URL          # 可选
RECRAFT_API_TOKEN
BRAVE_API_KEY            # 可选；缺则搜索空
FAL_KEY                  # S3 抠图 + 图生三维
HEARTHVOX_MODELS         # prod | mock
HEARTHVOX_S3_BACKEND     # api（缺省）| local（后置）
```

`config/models.yaml` 入库，只含 id、超时、回退链。`HEARTHVOX_MODELS=mock` 时：规划器按脚本吐 tool call；画师读夹具 PNG；搜索空；`ortho_mesh` 读夹具 GLB 或直接吐三张夹具正交图。单测默认 mock，不打外网。

---

## 6. 规划器循环协议

伪代码（实现时照这个写，不要「再智能一点」）：

```text
state = {bundle, step: 0, paints: 0, asks: 0}
messages = [system_s2, user_intent]
while step < 16:
    step += 1
    resp = planner.complete(messages, tools=S2_TOOLS, timeout=30)
    if resp.asks_user: 挂起；asks += 1；break
    if resp.reject: 结束
    exec tools  # 可并行 describe；generate 内部再并行 4 张
    if generate: paints += 1；paints==2 且全灭则只允许 ask 或停
    messages += tool_results   # JSON only
    if concept_sheet_ready: return
fail BUDGET_EXCEEDED
```

系统提示只讲：八个工具、预算、建筑拒绝、不要输出像素、不要引用 URL。体积块和色值来自 `style_brief` 的返回，不来自模型临场作文。

观察：规划器说「画对了」不算数。必须有 `vision_describe` 的 JSON。

---

## 7. RunLog 里必须出现的字段

每次真实供应商调用追加一条，mock 也记（`provider=mock`）：

```text
at, role, provider, model_id, latency_ms, ok, http_status?,
input_hash,          # 提示词或图像 sha256，不含密钥
cost_units?,         # Recraft credits 或 token 用量
seed?, n?
```

`ConceptSheet.sidecar` 抄：实际 painter id、所有候选 seed、规划器 snapshot。S3 `views.json` 抄：fal 的 endpoint id、request id、seed、以及渲染器名字（trimesh/blender）。后置本地后端才记 HF revision。

复现 S2 = 重放已存 PNG。复现 S4 = 重放 ViewSet + Job Spec。不要指望 Recraft 的 `random_seed` 像素级稳定。

---

## 8. 失败与降级

| 现象 | 行为 |
|------|------|
| 缺 `OPENAI_API_KEY` 且非 mock | S2 不能开工，工坊提示配钥。S1/S4 仍可走用户三视 |
| 缺 Recraft，有 OpenAI | 直接 `painter_fast`，sidecar 标明 |
| 缺 Brave | 搜索空，仍可画 |
| 缺 `FAL_KEY` | `generated` 的 S3 不能开工，提示配钥。用户已上传三视不受影响 |
| TRELLIS 失败 | 换 Hunyuan v2 textured 一次。仍失败 → 停，侧顶「厚度未定」。**不许**文生图补三视，**不许**把 ¾ 当正视 |
| `RENDER_FAILED` | 网格在、渲不出。记日志，给人「下载 GLB 自己看」不是交差。不调用 P1 |
| 规划器胡言（非 JSON / 未知工具） | 记一步失败，把 schema 错误当 observation 回灌；连续 2 次则停 |

---

## 9. MVP vs 后置

**MVP（全 API）：** `planner`、`vision`、`painter`（+ flat + fast）、`search`、`segment`（fal）、`ortho_mesh`（fal TRELLIS-2 / Hunyuan v2）。本机只有渲染器和闸门。

**后置（要做，不挡第一轮）：** 见开工表 **W7 本地探索轨**。同一角色接 CRM / Orient Anything / 自托管 BiRefNet（以及以后的本地画师），用闸门和黄金胡萝卜对比 API 基线。另外：Hunyuan 3.1 Pro 质量档、规划器升 `gpt-5.5`、S2 i2i、把 GLB 走 mesh 体素、跨工单记忆。

---

## 10. 参考链接

- Recraft V4.1 / `controls.colors`：https://www.recraft.ai/docs/api-reference/models/recraft-v4-1
- Recraft Agent 约束（无 V4.1 negative_prompt）：https://www.recraft.ai/docs/api-reference/agents
- GPT-5.2 snapshot：https://developers.openai.com/api/docs/models/gpt-5.2
- GPT Image 2.6 Flare：https://developers.openai.com/api/docs/models/gpt-image-2.6-flare
- Brave Image Search：https://api-dashboard.search.brave.com/api-reference/images/image-search
- fal TRELLIS-2：https://fal.ai/docs/model-api-reference/3d-api/trellis-2
- fal Hunyuan3D v2：https://fal.ai/models/fal-ai/hunyuan3d/v2/api
- fal BiRefNet：https://fal.ai/docs/model-api-reference/image-generation-api/birefnet
- 本地后置：CRM https://github.com/thu-ml/CRM ；Orient Anything；HF BiRefNet
- ReAct：https://arxiv.org/abs/2210.03629
- Anthropic, *Building effective agents*：https://www.anthropic.com/engineering/building-effective-agents
