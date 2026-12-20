# 路线一实施方案：S2 概念图 2D 风格 LoRA 微调与本地画师接入

> 本文档为独立可执行交接方案，可直接交给另一个开发窗口按步骤落地。

---

## 1. 目标与背景

当前 HearthVox (`svox`) 全链路已跑通：
- **S1**：`qwen3.7-plus` 收件与分类
- **S2**：`qwen3.7-plus` 规划体块与色板 + 云端 `wan2.7-image` 生成 3/4 概念图
- **S3**：腾讯云 TokenHub `hy-3d-3.1` 生成彩色 3D 网格 + `trimesh` 软件渲染正交三视图
- **S4**：`src/svox/generate/mesh_voxelize.py` 直接 3D 网格体素化（默认 `24³`，可选 `16³–64³`）+ Wu 色彩量化 + 导出 `.qb/.vox/.glb`

**核心痛点**：S3 与 S4 都是忠实还原 S2 概念图的，目前云端通用画师（`wan2.7-image`）画出的体素感仍偏随机（有时偏写实、有时画白边框、块面比例不统一）。  
**本路线目标**：利用本机 **RTX 4080 Super (16GB VRAM)**，训练一个轻量级 **Stonehearth 风格体素道具 2D 概念图 LoRA**，并将其作为可选的本地 `painter` provider 接入 `svox` 的 S2 阶段，实现：
1. 固定 3/4 等轴视角（yaw ~40° / pitch ~15°）、大块面、平涂低饱和色彩、纯洋红 `#FF00FF` 全出血背景；
2. 零单张生图 API 费用、风格高度统一、S2 Gate B 过门率显著提升。

---

## 2. 版权与工程红线（必须遵守）

1. **禁止将官方 `.qb` / `.vox` 二进制文件提交进 Git 仓库**（数据集渲染产物与原始模型仅放本机忽略目录，如 `out/lora-dataset/`）。
2. **仅学习「体素块面风格、配色气质与 3/4 构图」**，训练 caption 严禁写死特定官方物品专有名称或诱导 1:1 复刻；建议优先混入原创/CC0 体素道具或对本地参考资产做颜色/比例随机扰动增强。
3. **测试隔离**：仓库内所有 `tests/unit` 必须继续在 `HEARTHVOX_MODELS=mock` 下 0 网络、0 GPU 运行通过。
4. **保持现有云端 profile 可用**：不破坏 `configs/models.yaml` 与 `configs/models.cn.yaml`，通过新增 `configs/models.local_painter.yaml` 或 `provider: local_diffusers` 可选启用。

---

## 3. 硬件与基座模型选型（RTX 4080 Super 16GB）

| 项目 | 推荐选型 | 理由 |
|------|----------|------|
| 基座模型（首选） | **FLUX.1-schnell / FLUX.1-dev (NF4/FP8)** 或 **SDXL 1.0 Base** | 16GB 显存下，**SDXL 1.0 Base + LoRA** 训练最稳、生态最成熟、4 步/20 步推理仅需 2–4 秒/张、显存占用 ~8–10GB；若追求更高文字遵循度，可选 **FLUX.1-dev (fp8 + 梯度检查点)**，训练约 40–60 分钟。**建议 MVP 先用 SDXL 1.0 Base** 验证闭环，跑通后再决定是否升 FLUX。 |
| 训练框架 | `kohya_ss` / `ai-toolkit` / `diffusers` (`train_text_to_image_lora_sdxl.py`) | Windows + Python 3.12 下 `diffusers` 官方训练脚本或 `ai-toolkit` 最易脚本化复现。 |
| 触发词 | `svox_prop` | 固定前置触发词，绑定「体素块面 + 平涂 + 3/4 视角 + 纯 `#FF00FF` 背景」分布。 |

---

## 4. 数据集准备流水线（自动化 3/4 视角渲染）

目标规模：**40–80 张**干净的 1024×1024 PNG + 同名 `.txt` caption（全部放在 gitignored 的 `out/lora-dataset/train/`）。

### 4.1 数据采集与渲染脚本（新建 `scripts/render_lora_dataset.py`）
输入：本地目录中的体素模型（`.qb` / `.vox`），按品类均衡挑选（植物/蔬菜、食物/餐具、工具/武器、木箱/家具/杂物、小动物），**排除建筑/房屋/地形**。

渲染要求（**极其关键，必须与 S2 推理规范严格一致**）：
1. **背景**：严格纯洋红 `#FF00FF` 全出血，无白边、无相框、无地面、无阴影、无倒影。
2. **相机**：正交或弱透视 3/4 视角，主视角 `yaw = 40°, pitch = 15°`（可做小幅增强：`yaw ∈ [35°, 45°]`，`pitch ∈ [12°, 20°]`），物体居中，画面占比 **45%–65%**，四边留白 ≥15%。
3. **光照**：与 Stonehearth 一致的**平直面光照（flat shading）**——顶面最亮、右侧面次亮、正面略暗，无镜面高光、无 PBR 金属反射、无复杂 AO 噪点。
4. **渲染实现**：
   - 复用仓库已有的 `svox.export.glb._build_exposed_mesh` + `trimesh` / `pyrender` / 简易软件光栅器即可把 `.qb`/`.vox` 渲染成 1024×1024 PNG（仓库内已有 `src/svox/ortho/render.py` 软件光栅器，只需支持绕 Y/X 轴旋转矩阵 + 简单方向光面着色即可零额外 GPU 依赖出图！）。

### 4.2 自动 Caption 规范（每张图配同名 `.txt`）
格式必须与 `src/svox/concept/prompt.py` 的结构同构，方便推理时无缝衔接：
```text
svox_prop, a single <concise English object description> as one game-prop concept for a stylized voxel village, three-quarter view, chunky readable voxel volumes, flat local color, hard edges between color regions, flat solid magenta #FF00FF background, no shadow, no pedestal, no border
```
示例：
- `svox_prop, a single orange carrot with three green leafy fronds as one game-prop concept for a stylized voxel village, three-quarter view, chunky readable voxel volumes, flat local color, hard edges between color regions, flat solid magenta #FF00FF background, no shadow, no pedestal, no border`
- `svox_prop, a single wooden basket filled with purple berries as one game-prop concept for a stylized voxel village, three-quarter view, chunky readable voxel volumes, flat local color, hard edges between color regions, flat solid magenta #FF00FF background, no shadow, no pedestal, no border`

### 4.3 数据集质量自检
写一个校验脚本对 `out/lora-dataset/train/*.png` 逐张运行 `svox.concept.paint.key_magenta` + `svox.concept.gate.score_candidate`：
- 要求 **100% 样本通过 Gate B 硬指标**（`border_transparent >= 0.98`、`18% <= fg_coverage <= 75%`、无裁切）。

---

## 5. RTX 4080 Super 16GB 训练参数建议

以 **SDXL 1.0 Base + LoRA (`diffusers`)** 为例：
- **分辨率**：`1024x1024`（配合 `--enable_xformers_memory_efficient_attention` 或 PyTorch 2.x SDPA + `--gradient_checkpointing`）
- **精度**：`bf16`
- **LoRA Rank / Alpha**：`rank = 16`, `alpha = 16`（风格简洁，16 足够且不易过拟合记住原物体）
- **Batch Size**：`train_batch_size = 1`, `gradient_accumulation_steps = 4`（等效 batch = 4）
- **优化器**：`AdamW8bit` (`bitsandbytes`) 或 `Prodigy`
- **学习率**：UNet `1e-4`（Text Encoder 不训或 `1e-5`），cosine schedule，warmup 50 steps
- **总步数**：40–80 张图约 **800–1200 steps**（每 200 steps 保存 checkpoint 并用固定验证 prompt 出 4 张图肉眼挑最优，防止过拟合）
- **预期耗时**：RTX 4080 Super 上约 **20–35 分钟**
- **产物落盘**：`out/lora-weights/svox_style_sdxl_v1.safetensors`（gitignored）

验证 Prompt（固定 4 个训练集之外的新物体，检验泛化能力）：
1. `svox_prop, a single ribbed orange pumpkin with curved green stem ...`
2. `svox_prop, a single stone blacksmith anvil ...`
3. `svox_prop, a single wooden beer mug with foam ...`
4. `svox_prop, a single red spotted mushroom ...`

---

## 6. 接入 `svox` S2 阶段（代码改动清单）

采用**解耦的本地 HTTP 推理服务**（推荐），避免主工坊进程启动时强绑定 PyTorch/CUDA：

### 6.1 本地画师微服（新建 `scripts/local_painter_server.py`）
- 监听 `http://127.0.0.1:8788/v1/paint`（`POST JSON`）：
  - 请求体：`{"prompt": "...", "negative_prompt": "...", "seed": 42, "width": 1024, "height": 1024, "steps": 24, "lora_scale": 0.85}`
  - 响应体：直接返回 `image/png` 二进制或 `{"png_base64": "...", "model_id": "sdxl+svox_lora_v1"}`
- 启动时加载 SDXL Base + `svox_style_sdxl_v1.safetensors`，支持 `GET /health` 供前端「连通检测」探测。
- 显存管理：常驻 ~8GB VRAM，与云端 S1 (`qwen3.7-plus`) 和云端 S3 (`hy-3d-3.1`) 零冲突。

### 6.2 `svox` 运行时接入点
1. **`src/svox/runtime/http.py`**：
   - 在 `ProdImageProvider.generate()` 中新增 `provider == "local_painter"` 分支：
     - 读取 `LOCAL_PAINTER_URL`（默认 `http://127.0.0.1:8788`）；
     - 若配置了 `role.extra.get("trigger_word")`（如 `svox_prop`），自动前置拼入 prompt；
     - 调用 `POST {LOCAL_PAINTER_URL}/v1/paint`，返回 `ImageGenResult(png=..., model_id=role.model)`。
2. **`configs/models.local_painter.yaml`**（或更新 `configs/models.cn.yaml` 增加可选 profile）：
   - `planner` / `vision`：仍用 `dashscope / qwen3.7-plus`
   - `painter` / `painter_flat` / `painter_fast`：`provider: local_painter`, `model: sdxl-svox-lora-v1`, `trigger_word: "svox_prop"`, `timeout_s: 60`
   - `ortho_mesh`：仍用 `tencent_tokenhub / hy-3d-3.1`
3. **`src/svox/runtime/config.py` & `src/svox/runtime/settings.py`**：
   - `default_config_path()` 支持 `HEARTHVOX_MODELS_PROFILE=cn_local_painter`；
   - `POST /api/config/check` 为 `local_painter` 增加 `GET {LOCAL_PAINTER_URL}/health` 免费探测；
   - 前端配置弹窗 profile 下拉框增加「国内 API + 本地 LoRA 画师」选项。

---

## 7. 验收标准与测试清单

### 7.1 单元测试（必须全部在 `HEARTHVOX_MODELS=mock` 下通过）
- `tests/unit/test_runtime.py`：新增 `local_painter` provider 请求格式与 `trigger_word` 前置拼接单测（mock HTTP，不连真服务）。
- `tests/unit/test_s2.py`：确认现有 S2 测试 100% 回归通过。
- 全量执行 `pytest tests/unit -q` 零失败。

### 7.2 端到端效果验收（真机 RTX 4080 Super）
对 5 个训练集外的新物体（如：南瓜、铁砧、红菇、木桶、陶罐）运行完整 S1→S2→S3→S4：
1. **S2 过门率**：每轮 4 张概念图中至少 3 张通过 Gate B，无白边框、无地面底座、无倒影；
2. **风格一致性**：体素块面明显、配色柔和统一、一眼具备 Stonehearth 道具气质；
3. **S4 成品**：24³ 直接 3D 网格体素化后，在网页 3D 预览和 MagicaVoxel (`.vox`) 中结构清晰、无粉红异物。
