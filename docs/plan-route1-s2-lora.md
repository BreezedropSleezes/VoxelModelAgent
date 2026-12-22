# 路线一实施方案：S2 概念图 2D 风格 LoRA 微调与本地画师接入

> 本文档为路线一的**权威统一设计规范与可执行交接方案**，约定双机部署架构、数据集标准、Prompt 拆分策略、配置命名与代码接入清单。

---

## 1. 目标与背景

当前 HearthVox (`svox`) 全链路已跑通：
- **S1**：`qwen3.7-plus` 收件与分类
- **S2**：`qwen3.7-plus` 规划体块与色板 + 云端 `wan2.7-image` 生成 3/4 概念图
- **S3**：腾讯云 TokenHub `hy-3d-3.1` 生成彩色 3D 网格 + `trimesh` 软件渲染正交三视图
- **S4**：`src/svox/generate/mesh_voxelize.py` 直接 3D 网格体素化（默认 `24³`，可选 `16³–64³`）+ Wu 色彩量化 + 导出 `.qb/.vox/.glb`

**核心痛点**：S3 与 S4 忠实还原 S2 概念图，但云端通用画师（`wan2.7-image`）画出的体素感仍偏随机（偶尔偏写实、画白边框、块面比例不统一）。  
**本路线目标**：利用局域网内的 **RTX 4080 Super (16GB VRAM) 主机**，训练一个轻量级 **Stonehearth 风格体素道具 2D 概念图 LoRA**，并将其作为可选的本地/局域网 `local_painter` provider 接入 `svox` 的 S2 阶段，实现：
1. 固定 3/4 等轴视角、大块面、平涂低饱和色彩、纯洋红 `#FF00FF` 全出血背景；
2. 零单张生图 API 费用、风格高度统一、S2 Gate B 过门率显著提升。

---

## 2. 版权与工程红线（必须遵守）

1. **禁止将官方 `.qb` / `.vox` 二进制文件与训练图片提交进 Git 仓库**：`case_library/`、`out/lora-dataset/`、`out/lora-weights/` 均处于 `.gitignore` 中，仅在本机留存。
2. **仅学习「体素块面风格、配色气质与 3/4 构图」**：训练 caption 严禁出现任何游戏名或官方专有词（如 `stonehearth`、`amberstone`、`rayya`、`ascendancy`、`poyo`、`hearthling` 等），全部使用通用英文视觉描述，并支持轻微色彩/缩放扰动增强，避免 1:1 复刻原物体。
3. **测试隔离**：仓库内所有 `tests/unit` 必须继续在 `HEARTHVOX_MODELS=mock` 下 0 网络、0 GPU 运行通过。
4. **保持现有云端 profile 零破坏**：不修改 `configs/models.yaml` 与 `configs/models.cn.yaml` 的现有行为，通过新增独立 profile `cn_local_painter` 可选启用。

---

## 3. 双机部署架构与硬件选型

本项目实际具备两台局域网主机，职责解耦如下：

| 机器 | 硬件 | 职责 |
|------|------|------|
| **笔记本（总控台）** | RTX 4060 Laptop (8GB) | 运行 `svox` 网页工坊、S1/S2 规划调用、S3/S4 组装、数据集准备与单元测试；**不加载扩散模型，不占显存**。 |
| **台式机（画师主机）** | **RTX 4080 Super (16GB)** | ① 执行 SDXL LoRA 训练（约 20–35 分钟）；② 常驻运行 `scripts/local_painter_server.py`（监听 `0.0.0.0:8788`），通过局域网向笔记本提供 HTTP 画图服务。 |

| 选型项 | 推荐方案 | 说明 |
|--------|----------|------|
| 基座模型（MVP 首选） | **SDXL 1.0 Base** | 16GB 显存下训练最稳、生态成熟；4080 Super 单张 24 步推理约 2–4 秒，4 张串行约 10–15 秒，常驻显存 ~8–10GB。跑通闭环后再评估是否升级 FLUX.1-dev (FP8)。 |
| 训练框架 | `diffusers` (`train_text_to_image_lora_sdxl.py`) + `peft` + `accelerate` | Windows + Python 3.12 下最易脚本化复现；PyTorch 2.x 原生 SDPA 即可，无需强行编译 `xformers`。 |
| 触发词 | `svox_prop` | 固定前置触发词，绑定「体素块面 + 平涂 3 面光 + 3/4 等轴视角 + 纯 `#FF00FF` 背景」分布。 |

---

## 4. 数据集准备流水线（复用 `case_library/`）

目标规模：**64 张**（40–80 张区间）干净的 `1024×1024` PNG + 同名 `.txt` caption，落盘到 gitignored 的 `out/lora-dataset/train/`，并输出 8×8 缩略图拼版 `out/lora-dataset/preview_grid.png` 供肉眼抽检。

### 4.1 资产筛选与渲染脚本（`scripts/render_lora_dataset.py`）
- **数据源**：直接复用本机已建好的 `case_library/index.jsonl`（已有 1200 个解析好的 `.qb` 资产，其中 312 个已具备高质量 `vlm:gemini-helium` 英文视觉描述）。
- **品类配额（默认 64 张）**：
  - 植物与作物（`plants` / `crops`）：~16 张
  - 食物与餐具（`food`）：~14 张
  - 木箱与容器（`containers`）：~12 张
  - 家具（`furniture`）：~12 张
  - 工具与武器（`tools` / `weapons`）：~6 张
  - 小动物（`critters` / `pets`）：~4 张
- **严格过滤规则**：
  - 排除建筑/地形/树木/角色身体与头发/怪物/护甲空壳/调试物品；
  - 排除极薄/极小/极端长宽比（`filled_voxels < 80` 或最短边 ≤ 1 或长宽比 > 5.5）的模型；
  - **排除洋红/亮紫色主色道具**：防止 `key_magenta` 泛洪抠图误伤前景边缘。
- **渲染规范（直接复用 `build_case_library._read_qb` + 1024² 等轴 flat-shading 渲染）**：
  1. **背景**：严格纯洋红 `#FF00FF` 全出血，无白边、无相框、无地面、无阴影、无抗锯齿半透明边缘；
  2. **构图**：3/4 等轴视角，物体居中，自动缩放使前景占比落在 **`35%–65%`** 黄金区间，四边留白 ≥ 12%（绝不裁切）；
  3. **光照**：与 Stonehearth 一致的 3 面平直光照（顶面 1.00、左侧面 0.84、右侧面 0.70），无镜面高光、无 PBR 噪点；
  4. **防记忆扰动**：可选 `--augment-color` 对色相/明度做极轻微扰动（保持低饱和木/石/植物气质）。

### 4.2 自动 Caption 规范（严格控制在 SDXL 77-token 上限内）
每张图配同名 `.txt`，格式精简、与推理时 `local_painter` 的正向 Prompt 严格同构（总词数 ≤ 60 words，确保不被 SDXL CLIP 77 tokens 截断）：
```text
svox_prop, a single <concise English object description> as one game-prop concept for a stylized voxel village, three-quarter view, chunky readable voxel volumes, flat local color, hard edges between color regions, flat solid magenta #FF00FF background, no shadow, no pedestal, no border
```

### 4.3 数据集 Gate B 强制质检
渲染脚本对每张图实时执行 `svox.concept.paint.key_magenta` + `svox.concept.gate.score_candidate`：
- **100% 样本必须满足 `hard_pass == True`**（`border_transparent >= 0.98`、`0.18 <= fg_coverage <= 0.80`、无 `CROPPED` / `MULTI_OBJECT` / `TINY_NOISE` / `PALETTE_OVERFLOW` / `HIGH_FREQ`）；
- 未过检的候选自动跳过并顺延补齐，直到凑满目标数量。

---

## 5. RTX 4080 Super (16GB) 训练参数建议

在 4080 Super 主机上执行 **SDXL 1.0 Base + LoRA (`diffusers`)**：
- **分辨率**：`1024x1024`（开启 `--gradient_checkpointing` + PyTorch 2.x 原生 SDPA）
- **精度**：`bf16`
- **LoRA Rank / Alpha**：`rank = 16`, `alpha = 16`（风格简洁，不易过拟合记住原物体）
- **Batch Size**：`train_batch_size = 1`, `gradient_accumulation_steps = 4`（等效 batch = 4）
- **优化器**：`AdamW8bit`（若 Windows 下 `bitsandbytes` 安装不便，可回退 PyTorch 原生 `AdamW` + `--cache_latents`）
- **学习率**：UNet `1e-4`（Text Encoder 不训），cosine schedule，warmup 50 steps
- **总步数**：64 张图约 **900–1200 steps**（每 200 steps 保存 checkpoint，用固定 4 个训练集外验证 Prompt 出图挑选最优权重）
- **预期耗时**：RTX 4080 Super 上约 **20–35 分钟**
- **产物落盘**：`out/lora-weights/svox_style_sdxl_v1.safetensors`（gitignored）

固定验证 Prompt（训练集外新物体，检验泛化能力）：
1. `svox_prop, a single ribbed orange pumpkin with curved green stem ...`
2. `svox_prop, a single dark grey stone blacksmith anvil ...`
3. `svox_prop, a single wooden beer mug with white foam ...`
4. `svox_prop, a single red spotted mushroom with cream stem ...`

---

## 6. 统一命名与 `svox` S2 接入规范

### 6.1 权威命名约定（全仓库唯一口径）
- **Profile 名**：`cn_local_painter`
- **配置文件路径**：`configs/models.cn_local_painter.yaml`（与 `config.py` 的 `models.{profile}.yaml` 查找规则严格一致）
- **Image Provider 名**：`local_painter`
- **主机地址环境变量**：`LOCAL_PAINTER_URL`（默认 `http://127.0.0.1:8788`；双机局域网部署时在笔记本配置弹窗填入 `http://<4080_LAN_IP>:8788`）

### 6.2 Prompt 与 Negative Prompt 拆分策略（解决 SDXL 77-token 截断与 `Avoid:` 污染）
- 现有云端 `recraft` / `dashscope` 无 `negative_prompt` 接口，继续沿用 `painter_prompt(positive, neg)`（即 `Avoid:` 拼接）保持 100% 兼容。
- 在 `ImageGenRequest`（`src/svox/runtime/providers.py`）中新增可选字段：
  - `negative_prompt: str | None = None`
  - `subject: str | None = None`（供 `local_painter` 构造与训练 caption 严格同构、≤ 60 词的精简正向 Prompt）
- `ProdImageProvider` 处理 `provider == "local_painter"` 时：
  - 自动构造 `"{trigger_word}, a single {subject} as one game-prop concept for a stylized voxel village, three-quarter view, chunky readable voxel volumes, flat local color, hard edges between color regions, flat solid magenta #FF00FF background, no shadow, no pedestal, no border"`；
  - 将 `request.negative_prompt` 独立发送给微服的 `negative_prompt` 字段，绝不把 `Avoid:` 混入正向 Prompt。

### 6.3 本地/局域网画师微服（`scripts/local_painter_server.py`）
- 启动命令支持 `--host 0.0.0.0 --port 8788 --base-model ... --lora ...`。
- **必须内置全局推理互斥锁（`threading.Lock`）**：`svox` S2 阶段会用 `ThreadPoolExecutor(max_workers=4)` 同时并发 4 个生图请求，互斥锁将其串行排队执行，彻底避免单卡 OOM；4080 Super 串行 4 张总耗时仅 ~10–15 秒。
- 接口约定：
  - `GET /health` → `{"ok": true, "model": "sdxl-svox-lora-v1", "device": "cuda"}`
  - `POST /v1/paint` → 请求 JSON：`{"prompt": "...", "negative_prompt": "...", "seed": 42, "width": 1024, "height": 1024, "steps": 24, "guidance_scale": 7.0, "lora_scale": 0.85}`；响应 JSON：`{"png_base64": "...", "model_id": "sdxl-svox-lora-v1", "seed": 42}`。

### 6.4 `svox` 代码改动清单
1. **`src/svox/runtime/providers.py`**：`ImageGenRequest` 新增可选字段 `negative_prompt`、`subject`。
2. **`src/svox/concept/tools.py`**：`generate_concept()` 构造 `ImageGenRequest` 时一并传入 `negative_prompt=neg` 与 `subject=brief["subject"]`。
3. **`src/svox/runtime/http.py`**：
   - 新增 `local_painter_base()` 读取 `LOCAL_PAINTER_URL`（默认 `http://127.0.0.1:8788`）；
   - `ProdImageProvider.generate()` 新增 `role.provider == "local_painter"` 分支，支持 `trigger_word`、`steps`、`guidance_scale`、`lora_scale` 等 `role.extra` 参数。
4. **`configs/models.cn_local_painter.yaml`**：
   - `planner` / `vision`：`dashscope / qwen3.7-plus`
   - `painter` / `painter_flat` / `painter_fast`：`provider: local_painter`, `model: sdxl-svox-lora-v1`, `trigger_word: "svox_prop"`, `timeout_s: 180`（为 4 张串行排队留足超时余量）
   - `ortho_mesh` / `ortho_mesh_fb`：`tencent_tokenhub / hy-3d-3.1` 与 `hy-3d-express`
5. **`src/svox/runtime/settings.py`**：
   - `ALLOWED_HOSTS` 新增 `"LOCAL_PAINTER_URL"`；
   - `PROFILE_META` 新增 `"cn_local_painter"`（label: `"国内 API + 本地 LoRA 画师"`，required: `["DASHSCOPE_API_KEY", "TENCENT_TOKENHUB_API_KEY"]`，hosts 含 `"LOCAL_PAINTER_URL"`）；
   - `save_settings()` 校验提示同步支持新 profile；
   - `check_connectivity()` 当 profile 为 `cn_local_painter` 时，额外增加 `GET {LOCAL_PAINTER_URL}/health` 免费连通探测。
6. **`web-preview/index.html` & `web-preview/app.js`**：
   - `#cfg-profile` 下拉框新增 `cn_local_painter` 选项；
   - `HOST_LABELS` 增加 `LOCAL_PAINTER_URL` 说明，修复 profile 提示文案硬编码。

---

## 7. 验收标准与测试清单

### 7.1 单元测试（必须全部在 `HEARTHVOX_MODELS=mock` 下通过）
- `tests/unit/test_runtime.py`：新增 `local_painter` provider 请求格式（精简正向 Prompt + 独立 `negative_prompt` + `trigger_word`）及 `cn_local_painter` profile 加载/连通检测单测（mock HTTP，不连真服务）。
- `tests/unit/test_s2.py`：确认现有 S2 测试 100% 回归通过。
- 全量执行 `pytest tests/unit -q` 零失败。

### 7.2 端到端效果验收（4080 Super 画师主机 + 笔记本工坊）
对 5 个训练集外的新物体（南瓜、铁砧、红菇、木桶、陶罐）运行完整 S1→S2→S3→S4：
1. **S2 过门率**：每轮 4 张概念图中至少 3 张通过 Gate B，无白边框、无地面底座、无倒影；
2. **风格一致性**：体素块面明显、配色柔和统一、具备 Stonehearth 道具气质；
3. **S4 成品**：24³ 直接 3D 网格体素化后，在网页 3D 预览和 MagicaVoxel (`.vox`) 中结构清晰、无粉红异物。
