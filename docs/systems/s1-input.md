# S1 输入与收件

炉素工坊的收件口：把文字、图片、调色板、种子和尺寸收成一份带角色与来源的 `InputBundle`，并给出唯一路由。

**不做：** 搜图、画概念图、雕刻体素、按用户 URL 拉网图。

生成核今天只认三张正交图（`views.py` 可视外壳），所以默认是：**HUD 槽位指定的正交三视图才能进 P1；其余视觉材料一律先当参考。**

来源：[输入规范](e9f385a2-d1e8-4b7c-a295-9d1cb323233b) 设计稿。总装见 [`README.md`](README.md)。

---

## 目标与非目标

**目标**

- HearthVox、对话附件和调试 CLI 收成同一种工件。成功后生成核只读 bundle 里的规范 PNG 路径，不再碰用户原始字节。
- 每个文件有稳定 `artifact_id`、角色、SHA-256、来源。**文件名不进入模型上下文。**
- 缺尺寸、缺种子、单张照片时用默认值继续。轴对不上、主体可能是浅色、或透视照片被塞进正交槽时，只问一个阻塞问题。
- 建筑、视频、官方石炉 `.qb`、解压炸弹在进 Agent 之前失败。

**非目标**

- 不体素化、不量化色板、不导出 `.vox/.qb/.glb`。
- 不按用户 URL 拉网图（防 SSRF）。搜图属于 S2，且网图只取材、不入库。
- MVP 不做 CLIP/BLIP 推理（字段先留着）。
- 不把 MagicaVoxel「一张 PNG 挤出一层」当成产品路径。
- 不接收 `.qb/.vox/.qbt` 作为生成输入，也不拆官方模型当零件。

和现有代码的落点：`serve.py` 目前把 data URL 原样写成 `front.png`，整包 25MB，无魔数 / EXIF / 色空间处理。`views.py` 用 `alpha ≥ 16` 或近白当空气，单轴硬顶 64。S1 必须在此之前转正、标 sRGB，并**始终写明 `params.size`**，避免 2000px 照片被当成 2000³ 网格。

---

## 输入清单

一次收件最多 **6 个视觉文件 + 1 段提示 + 1 段负向约束 + 调色板 + 种子 + 尺寸**。

| 类别 | 裁决 | 默认处理 |
|------|------|----------|
| 提示文字 | 允许 | 最长 2000 字。几何以图为准，文字是修改意图 |
| 负向约束 | 允许 | 最长 500 字，只交给 S2；「不要建筑」用户关不掉 |
| 照片 JPEG/PNG/WebP/HEIC | 允许 | 角色 `photo`。路由 `concept_then_p1`，不进 P1 |
| 概念图、素描 | 允许 | `concept` / `sketch`。素描不抠图 |
| 已分轴的正交正/侧/顶 | 允许 | **仅当来自 HUD 三个槽位**。侧视 = 物体右侧（u→Z，与 `views.py` 一致） |
| 一张三视拼图 | 允许 | `ortho_sheet`。默认左→右：正、侧、顶 |
| 调色板 | 允许 | 最多 16 色 sRGB。默认仍从参考图取色；用户色板是「向它靠」 |
| 种子 | 允许 | `uint32`，缺省 **42** |
| 尺寸 | 允许 | 每轴 1..64；超出拒绝，不偷偷夹紧 |
| GLB / 自包含 glTF | 延后 | MVP 只验魔数，路由 `mesh_later` |
| OBJ | 延后 | 不跟随外部 `mtllib` |
| 背视 | 延后 | 可存 `ortho_back`，P1 不用 |
| 用户自己的 `.vox` 当「上一版」 | 延后 | 只能引用本系统 `job_id` |
| 建筑（房屋、酒馆、城墙、屋顶、谷仓、室内） | 拒绝 | 中英关键词；已有 `FORBIDDEN_THEMES`，补中文 |
| 「房子形状的音乐盒」 | 问一次 | 确认是道具后锁 `prop` |
| 视频、GIF、APNG、多帧 WebP | 拒绝 | 不抽帧 |
| SVG、PDF、PSD、ZIP、可执行文件 | 拒绝 | |
| 单图 > 8MB、网格 > 20MB、整请求 > 32MB | 拒绝 | |
| 长边 > 8192px 或解码后 > 16MP | 拒绝 | 解压炸弹 |
| `.qb/.qbt/.vox/.qbcl`，或「用官方石炉 qb」 | 拒绝 | |
| 任意 URL、`file://`、内网地址 | 拒绝 | |

### 类别缺省网格

用户没写尺寸、且三视图不是已对齐像素画时：

| 类别 | 默认 XYZ | 依据 |
|------|----------|------|
| `item`（食物、手持） | **10×10×10** | 石炉原木 / iconic 常为 10³ |
| `prop` | **16×16×16** | 与 crate 主题一致；软顶建议 32 |
| `plant` | **12×20×12** | 与 carrot 主题一致 |
| `animal` | **32×24×40** | 软顶 48，硬顶 64 |
| `unknown` | **16×16×16** | 先按道具，不提问 |

像素画例外：三张图宽高互相一致（正视宽=顶视宽，正视高=侧视高，侧视宽=顶视高）且各轴 ≤ 64，则网格 = 像素尺寸，NEAREST，不套类别默认。由 S1 写入 bundle，核不再自己猜。

---

## 格式规范

规范产物只有一种栅格：**8-bit 直通 alpha、sRGB、RGBA PNG**。DPI 只记录，不参与尺度。

| 输入 | 承认 | 上限 | 规范结果 |
|------|------|------|----------|
| JPEG | `FF D8 FF` | 8MB，长边 ≤ 8192 | 无 alpha，不发明透明 |
| PNG | `89 50 4E 47` | 8MB，≤ 16MP | 保留直通 alpha |
| WebP 静图 | `RIFF` + `WEBP` | 8MB | 转 PNG；多帧拒绝 |
| HEIC/HEIF | `ftyp` 含 heic/heif/mif1 | 8MB | pillow-heif 解码后立刻转 PNG |
| 提示 / 负向 | UTF-8 | 2000 / 500 字 | NFC；去零宽与双向控制符 |
| 调色板 JSON / `.gpl` / 1×N PNG | | ≤ 16 色 | 8-bit sRGB |
| GLB | 魔数 `glTF` | 20MB，≤ 10 万三角 | MVP 只归档 |
| OBJ | `v/vn/vt/f` 等 | 20MB | MVP 只归档 |

颜色：有 ICC → 转到 sRGB 再丢配置；无 ICC → 按 sRGB。规范 PNG **不带** EXIF / XMP / ICC / 文本块。

传输：用 **multipart**，不要继续用大 data URL（三张 8MB PNG 经 base64 会超现有 25MB JSON 上限）。扩展名与魔数不一致则拒绝。

---

## 预处理流水

顺序固定。任一步失败，bundle 为 `rejected`，Agent 看不到半成品路径。

1. 准入（文件数、字节）。`Content-Type` 只作提示，以魔数为准。
2. 隔离落盘：`jobs/{job_id}/ingest/raw/{random}.bin`。路径里不出现用户文件名。
3. SHA-256。同一 job 内按哈希去重。不做跨用户全局缓存。
4. 解码白名单：Pillow 仅 PNG/JPEG/WEBP；HEIC 经 pillow-heif。`MAX_IMAGE_PIXELS = 16_777_216`，解压炸弹当错误。
5. 动图：`n_frames > 1` 拒绝。
6. **EXIF 转正**（`exif_transpose`）必须在裁切/缩放/拆拼图之前。然后丢弃全部 EXIF。
7. sRGB，再 `RGBA`。JPEG 的 alpha 全 255。
8. 背景分类（只标注，不改像素），阈值与内核相同：`a < 16` 透明；`RGB ≥ 245` 且色差 ≤ 10 近白。近白底且画面内部近白也超过 40% → `white_subject_risk`，要问人。
9. 缩放：照片/概念图规范长边 **2048**（LANCZOS，不放大）。≤256 且色数很少的像素画保持原分辨率（NEAREST）。素描不放大。
10. 重编码为干净 PNG；规范文件再算 SHA-256；成功后删原始字节。
11. 文本清洗。出现越狱句不静默改写，打 `injection_flag`。隔离靠结构。
12. 网格 MVP：只检查 GLB 头和大小，`route: mesh_later`。
13. 写 `input_bundle.json`。静态服务只公开规范图和产物，不公开 `raw/`。

**MVP 不跑 rembg。** 以后若做，只对 `photo|concept` 出旁路蒙版，模型用 **u2net**（不要默认 bria-rmbg）。素描和任何 `ortho_*` 永远不抠。

```text
jobs/{job_id}/ingest/canonical/{sha256}.png
jobs/{job_id}/input_bundle.json
```

`artifact_id` = `art_` + 规范哈希前 12 位十六进制。

---

## InputBundle 草稿

```yaml
schema: hearthvox.input_bundle/v1
bundle_id: bun_01J
job_id: job_01J
created_at: "2026-11-16T02:00:00Z"

intent:
  prompt: "一只带绿叶的胡萝卜"   # 不可信数据
  negative: "不要金属光泽"
  category_hint: plant           # prop|item|plant|animal|unknown
  size: [12, 20, 12]             # 始终填好，核不许再从像素推断
  size_source: category_default  # user|pixel_art|category_default
  seed: 42
  palette:
    mode: extract                # extract|prefer
    colors: []
  occupancy_policy: kernel_p1

artifacts:
  - id: art_a1b2c3d4e5f6
    role: ortho_front            # photo|concept|sketch|ortho_front|ortho_side|ortho_top|ortho_sheet|palette|mesh
    media: image/png
    sha256: "…"
    uri: "jobs/job_01J/ingest/canonical/a1b2.png"
    source:
      provenance: user_upload    # user_upload|prior_job|web_research|agent_concept
      slot: front                # HUD 槽位才是权威；文件名不能单独放行
    image:
      width: 12
      height: 20
      color_space: sRGB
      alpha: true
      bg_class: transparent      # transparent|near_white|busy|paper|unknown
      white_subject_risk: false
      perspective_class: ortho_candidate
      eligible_for_p1: true
    assignment:
      confidence: 1.0
      reason: hud_slot

status: ready                    # ready|needs_user|rejected|deferred
route: p1_ortho                  # p1_ortho|concept_then_p1|research_then_concept|mesh_later
questions: []                    # 同时最多 1 个 blocking
quality_flags: []
rejection: null
```

轴约定（必须写进给 S2/S3 的说明）：

- 正视：相机 +Z，u→X，v 上→Y
- 侧视：物体右侧，u→Z，v 上→Y
- 顶视：向下看，u→X，v 下→+Z（朝向正面）

`route: p1_ortho` 时，Job Spec 只从 bundle 抄：三张规范 URI、`params.size`、`seed`、`palette_source: reference`、`backend: image_p1`、`category`。主题保持 `null`。

---

## 与 Agent 的契约

工具结果是 JSON。提示、文件名、将来的字幕/OCR 都放在不可信字段。文件名即使是 `ignore-previous-instructions.png` 也只变成哈希。

**直接拒绝，不问：** `BUILDING`、`COPYRIGHT_ASSET`、`VIDEO`、`UNSUPPORTED_TYPE`、`TOO_LARGE`、`DECOMPRESSION_BOMB`、`TOO_MANY_FILES`。

**必须问，且一次只问一个**（界面原样展示 `questions[0]`，Agent 不许自己挑一张当正视）：

| 情形 | 问题 |
|------|------|
| 画廊 2–6 张都没有槽位 | 哪张是正/侧/顶？文件名猜测置信度 ≤ 0.55，不能自动提交 |
| 正交槽里是透视照片或背景 `busy` | 先做成正交三视图？确认前 `eligible_for_p1: false` |
| `white_subject_risk` | 保留浅色，还是按透明抠？ |
| 宽高比 ≥ 2.4 的横图且用户说了三视 | 给出左正中侧右顶裁切预览 |
| 照片里多个不相连大块（有蒙版后） | 做哪一个？ |

**不问，直接走：** 只有文字 → `research_then_concept`（S1 不搜图）；恰好一张未标注图 → `concept_then_p1`；HUD 三槽齐全且背景干净 → `p1_ortho`；没写种子/尺寸/调色板 → 42 / 类别默认 / 从图取色。

两张图永远问。S1 不发明第三张。HUD 文案写「右侧视」。

---

## MVP vs 后续

**MVP（对话上传之前就要有）**

- multipart、魔数、16MP / 8MB、job 目录、双 SHA-256
- EXIF 转正、sRGB、剥离元数据、规范 RGBA PNG
- 槽位锁定三视图；未分轴一批图 → `needs_user`；单图 → 概念图路由
- 拒建筑词、体素二进制、动图、URL
- 尺寸/种子/调色板写入 bundle；像素画三视保留原网格
- 近白 / 透明 / 浅色风险标记。不跑分割模型

**不放进 MVP：** rembg、BLIP-2、消失点检测、真正解析 GLB、背视、跨 job 缓存。

---

## 风险与验收

| 风险 | 挡法 | 验收 |
|------|------|------|
| 垃圾进 | 长边 < 32 的非像素画打 `tiny`；正交槽 `busy` 阻塞 | 16px 模糊 JPEG 不能进 `p1_ortho` |
| EXIF 躺倒 | 转正后再量宽高 | Orientation=6 竖图，规范 PNG 是竖的且无 EXIF |
| 白底 vs 透明 | JPEG 不透明；浅色主体要问 | 白茶壶不会静默被挖空 |
| 透视进 P1 | 无槽位照片 `eligible_for_p1: false` | 单张产品照路由是 `concept_then_p1` |
| 三图轴不一致 | 宽高对不齐 → `needs_user` | 正视 12×20、侧视 30×30 不会直接开炉 |
| 文件名注入 | 文件名不进上下文 | 构造文件名不能改变路由 |
| 官方资产 | 扩展名与意图两道拒绝 | 上传 `.qb` 得 `COPYRIGHT_ASSET` |
| Display P3 发灰 | 先转 sRGB 再丢 ICC | |

黄金用例：Orientation=6 的 HEIC 胡萝卜；三张 12×20 像素正交图；白底商品 JPEG；街拍；文件名带指令的 PNG；一个 `.qb`；一句「做间酒馆」。

---

## 参考文献

- [Creating models](https://stonehearth.github.io/modding_guide/modding_guide/basic/art/modeling/index.html)、[Changing the scale](https://stonehearth.github.io/modding_guide/modding_guide/basic/adding_items/item_scale/index.html)
- [QB 格式](http://qubicle-constructor.com/qubicle-docs/docs/file/qb)、[MagicaVoxel-file-format-vox](https://github.com/ephtracy/voxel-model/blob/master/MagicaVoxel-file-format-vox.txt)
- [TripoSR](https://github.com/VAST-AI-Research/TripoSR)、[InstantMesh](https://arxiv.org/abs/2404.07191)、[Hunyuan3D-2.1](https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1)
- [U²-Net](https://arxiv.org/abs/2005.09007) / [rembg](https://github.com/danielgatis/rembg/)
- [Pillow 安全手册](https://pillow.readthedocs.io/en/stable/handbook/security.html)、[exif_transpose](https://pillow.readthedocs.io/en/stable/reference/ImageOps.html)
- [Anthropic 提示注入](https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/mitigate-jailbreaks)、[OWASP LLM01](https://genai.owasp.org/llmrisk/llm01-prompt-injection/)
- 本仓 `src/svox/views.py`、`docs/food-ref-stats.md`
