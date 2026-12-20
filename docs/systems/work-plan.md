# 开工计划表

状态：2026-11-16。设计（S0–S4 + 总装）已齐。**本表是实现顺序，不是再发明产品。**  
模型怎么调见 [`s0-models.md`](s0-models.md)。过门见 [`README.md`](README.md)。

原则：

1. 先能在 **没有 API 钥** 的机器上把核和收件做对（mock）。
2. **前期接模型 = 配 API Key。** 本地权重要探索，但排在 W7，不挡第一轮打通。本机不需要显卡也能走完「一句话 → 概念图 → 三视 → 开炉」。
3. 先接通 **用户已给三视 → 开炉**（HUD 已能演示），再接通 **一句话 → 概念图 → 云端图生三维 → 本机渲三视**。
4. 每一刀都有「做完长什么样」。不写一物一规则，不把 carrot 文法接进对话。

---

## 切片总览

可并行的标在「并行组」。同一组里谁先谁后无所谓；组与组之间有依赖。

| 切片 | 并行组 | 要什么 | 做什么 | 做完的样子 |
|------|--------|--------|--------|------------|
| **W0** | A | 否 | S0 骨架：yaml、OpenAI/Recraft/Brave/fal 的 mock、RunLog | 单测假循环零外网 |
| **W1** | A | 否 | S4 P1.5 核债 | 合成盒体回归绿 |
| **W2** | A | 否 | S1 ingest | 三条路由 + 拒建筑 |
| **W3** | B | 否 | HUD 吃 bundle | 纯文字不能开炉 |
| **W4** | C | `OPENAI_API_KEY` + `RECRAFT_API_TOKEN`（Brave 可缺） | S2 真 API：4 张概念图 + Gate B | 磁盘上只有 PNG+sidecar |
| **W5** | C | `FAL_KEY`（**不要 GPU**） | S3：fal 抠图 + TRELLIS-2/Hunyuan → 本机渲三视 + 闸门 | ¾ 胡萝卜出三张 ≤64 |
| **W6** | D | 同 W4+W5 | FSM 串 A–D | 文字走完全程；Gate C 前开炉按钮死 |
| **W7** | E | CUDA + 磁盘 | **本地模型探索**（同一角色换后端） | 无钥也能出三视；闸门分数不差于 API 基线太多 |

W4 与 W5 都是 API，可并行。W6 要两者都齐。**W7 故意后置**：第一轮用云打通，再拿本地 CRM / Orient / BiRefNet（以及以后的本地画师）对照同一套闸门。不是取消本地。

其它后置（仍不排进 W0–W6）：Hunyuan 3.1 Pro、S2 i2i、网格体素、S1 rembg。

---

## W0 — 模型运行时骨架

**依赖：** 无。**改哪些：** `src/svox/runtime/`、`config/models.yaml`、单测。

- 角色枚举与 yaml 加载；未知角色启动即失败。
- `ChatProvider` / `ImageProvider` / `SearchProvider` / `Mesh3DProvider`（fal）四个协议。本地权重加载器后置，不进 W0。
- `mock`：规划器按夹具脚本吐 tool call；画师返回夹具 PNG；搜索空；`ortho_mesh` 返回夹具 GLB 或三张正交图。
- 每次调用写 RunLog 一行（role、model_id、latency、input_hash）。
- 密钥只从环境读。仓库里无 `.env` 样例真值，只有 `config/models.yaml` 和文档里的变量名。

**完成定义：** `HEARTHVOX_MODELS=mock pytest` 全绿；故意不设钥时 prod 模式在第一次 `planner` 调用就清晰报错。

---

## W1 — S4 核债

**依赖：** 无。**改哪些：** `image_p1`、量化、上色、`.qb` writer、单测。

按 [`s4-voxel.md`](s4-voxel.md) MVP 六条，顺序别跳：

1. 去掉 `(rgb//16)*16`，外壳像素 Wu，k=8 + 稀有槽。
2. 三视平均 → 第一命中；内腔邻居众数。
3. 封闭腔泛洪。
4. 孤点删除后剪影锁。
5. 轴一致性；禁止拉伸。
6. `.qb` `visibilityMaskEncoded=0`。

**完成定义：** 现有 `test_image_p1` / `test_pipeline` 仍过；加一条「空心盒被填实」和「qb mask=0」。HUD 开炉仍能出 glb，只是更好看一点。

这一刀 **不** 接对话。

---

## W2 — S1 收件

**依赖：** 无（不必等 W0）。**改哪些：** `src/svox/ingest/`、`InputBundle` schema、单测夹具（含 Orientation=6、文件名带指令的 PNG、`.qb` 拒收）。

- multipart / 对话框附件 → 规范 RGBA PNG。
- 路由：`p1_ortho` / `concept_then_p1` / `research_then_concept` / `rejected` / `mesh_later`。
- Gate A 一次只问一个问题。

**完成定义：** 黄金用例与 [`s1-input.md`](s1-input.md) 风险表一致；`input_bundle.json` 能独立落盘。

---

## W3 — HUD 接到 bundle

**依赖：** W2。W1 可有可无。

- 对话提交走 ingest，不再假装有生成。
- 展示 Gate A 问题。
- `p1_ortho` 仍可填三槽，但「开炉」继续要求 Gate C（现在等于人点确认）。
- `research_then_concept` 显示「下一刀才出概念图」，**不要**调 carrot。

**完成定义：** 纯文字提交得到 `route=research_then_concept` 的 bundle；丢 `.qb` 被拒；三张合成盒仍能开炉。

---

## W4 — S2 概念图（第一条「像 Agent」的刀）

**依赖：** W0 + W2 + W3。**要：** `RECRAFT_API_TOKEN`、`OPENAI_API_KEY`。Brave 可缺。

按 [`s2-concept.md`](s2-concept.md) + [`s0-models.md`](s0-models.md)：

- 八个工具；规划器 16 步；2×4 出图。
- Recraft `/raster`、1024²、洋红底、b64 落盘。
- Gate B：2×2 点选；硬失败不可点。
- 取材字节 TTL 15 min，工单里无检索图文件。

先用 mock 把循环跑通，再换真钥打「带叶胡萝卜」。

**完成定义：** 交互点选后有 `concept_sheet/1`；`refs[].retained=false`；建筑句零张图。

---

## W5 — S3 正交（云 API，不要本机大模型）

**依赖：** W2。**要：** `FAL_KEY`。不要 CUDA、不要 HF 权重。

- 纯函数闸门先用夹具三视测（无钥也能做）。
- `generated`：概念图垫灰底 → fal TRELLIS-2（失败则 Hunyuan v2 textured）→ 下载 GLB → 本机正交渲正/侧/顶 → 缩到 ≤64 → 闸门。
- 需要时 fal BiRefNet 抠图。不接 Orient Anything。
- **禁止**把 ¾ 当正视冻住；**禁止**用 Recraft/GPT Image 直接画三视。
- 缺 `FAL_KEY`：提示配钥，槽位「厚度未定」。

**完成定义：** 一张已接受的 ¾ 胡萝卜，只靠 API Key，出三张 ≤64 且 `ready_for_image_p1`；用户三槽路径不调 fal。

---

## W6 — 总装 FSM

**依赖：** W4 + W5。缺钥时 FSM 仍要停在对应过门，并提示缺哪把钥匙。

- 状态：`ingest → s2? → gate_b → s3? → gate_c → s4 → gate_d`。
- 开炉按钮：`ready_for_image_p1 && 人已确认`。
- 改稿：一次结构化分类，跳 S4 op / 重跑 S3 / 退回 S2。

**完成定义：** 配齐 OpenAI + Recraft + fal 之后，纯文字胡萝卜能走出 `.qb`。缺钥时停在对应过门并写明缺哪把钥匙。绝不静默出 carrot 文法模型。

---

## W7 — 本地模型探索（后置，不取消）

**依赖：** W6 已有 API 黄金集（至少「带叶胡萝卜」的 ConceptSheet + ViewSet + 闸门分数）。**要：** CUDA、磁盘上的权重。

同一套角色换后端，不新写一条产品流水：

| 角色 | 前期 API | 本地探索 |
|------|----------|----------|
| `segment` | fal BiRefNet | HF `ZhengPeng7/BiRefNet` |
| `ortho_mesh` | fal TRELLIS-2 / Hunyuan v2 | 本机 CRM 六正交，或本机 TRELLIS/Hunyuan 出 GLB 再走现有渲染器 |
| `orient` | 不用 | Orient Anything，仅诊断 |
| 画师 | Recraft | 仅当 API 不可用时再评估 FLUX.2 klein/dev，不提前换主画师 |

`HEARTHVOX_S3_BACKEND=local`。闸门、像素契约、禁止把 ¾ 当正视，全部不变。对比的是同一张已接受概念图：本地三视的 IoU / 色差 / 身份余弦相对 API 基线。

**完成定义：** 无 `FAL_KEY` 也能出三视；sidecar 写明 backend=local 与权重 revision；黄金胡萝卜不比 API 差到过不了闸门。差太多就留下记录，不偷偷改闸门迁就本地。

---

## 建议的人手节奏

一个人、本机无显卡（前期就是这个假设）：

1. W0 → W1 → W2 → W3（mock，无钥）
2. 配 `OPENAI_API_KEY`、`RECRAFT_API_TOKEN` → W4
3. 配 `FAL_KEY` → W5（本机渲三视）
4. W6 串完全程
5. 有显卡、API 基线稳定之后，再开 W7 对照本地权重

---

## 现在不要做的事

- 不要在 W3 之前接 Recraft「先看看效果」。没有 bundle 和 mock 循环，效果看了也接不进去。
- 不要给对话窗口接 carrot/crate。
- 不要在 S0 里引入 LangChain。
- 不要把检索图当 IP-Adapter。
- 不要把 ¾ 概念图塞进现在的三视槽当正视。
- 不要为了「先跑通 S3」去装 CUDA 和 CRM。前期用 fal。本地探索等 W7。
