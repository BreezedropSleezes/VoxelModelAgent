# 路线二实施方案（已升级）：分级多模态案例库 + 脱敏风格投影 RAG

> 本文档在初版「零训练纯统计风格库」基础上升级为**两层架构**：
> 1. **本地分级多模态案例库（`case_library/`，已 `.gitignore`）**：完整收录 `.qb` 体素模型、`icon.png` 参考图、变体模型 `variants/` 以及几何/配色/语义元数据 `meta.json`，覆盖道具、食物、植物、家具、动物、怪物、装备、武器、职业服装、人体与发型等全品类，可直接用于本地浏览、RAG 检索与路线一 LoRA 微调。
> 2. **脱敏风格投影层（`configs/style_refs.v1.json`，可纳入 Git）**：仅保留聚合统计、代表色板、通用体块范式与中英文检索标签（不含任何 `.qb`/`.png`/`.vox` 路径、文件名、URL 或官方游戏名），无缝接入 S2 规划器与 S4 默认分辨率推荐。

---

## 1. 目录结构

```text
case_library/                          # .gitignore 忽略，绝不提交官方二进制
├── index.jsonl                        # 全量案例总索引（一行一条 JSON）
├── stats.json                         # 域/品类/配对状态统计
├── README.md                          # 目录说明与增强命令
└── cases/
    └── <domain>/                      # entities / jobs / data / mixins
        └── <category>/                # food / plants / furniture / humans_hair / humans_body / job_* / ...
            └── <case_id>/             # 单案例独立自包含目录
                ├── meta.json          # 几何特征、色板、风格标签、语义描述、源相对路径
                ├── model.qb           # 主体素模型
                ├── icon.png           # 参考图片（如有）
                └── variants/          # 变体模型（如 rotting / empty / female / iconic 等）
```

### `meta.json` 示例（如芜青篮 `entities:food:turnip_basket`）
- `files`：`model_qb`、`icon_png`、`variants` 本地相对路径
- `source`：来源目录的相对路径（仅本地留存）
- `geometry`：`matrix_count`、`matrix_names`、`grid_xyz`、`bbox_xyz`、`aspect_ratio`、`filled_voxels`、`fill_ratio`、`symmetry_x`、`symmetry_z`、`recommended_res`
- `style`：`color_count`、`palette_hex`（Wu 量化）、`saturation_median`、`saturation_p90`、`value_median`、`value_range`、`style_tags`
- `semantics`：`name_en`、`desc_en`（解析自 `locales/en.json`）、`material_tags`、`summary_zh`、`summary_en`、`parts`、`keywords`、`semantic_source`

---

## 2. 脚本与模块清单

| 文件 | 作用 |
| --- | --- |
| `scripts/build_case_library.py` | 扫描本机参考目录（`entities/`、`jobs/`、`data/`、`mixins/`），解析全部 `.qb`（单/多矩阵、未压缩/RLE）与 `locales/en.json`，按 SHA-256 去重与清洗噪声后分级生成 `case_library/`，并导出脱敏 `configs/style_refs.v1.json` |
| `scripts/render_case_views.py` | 批量为全部案例渲染统一 3/4 等距 `preview.png`、透明背景 `views/iso.png`、正/侧/顶正交视图与 2×2 总览拼图 `views/sheet.png`（可直接复用于本地查库、VLM 标注与路线一 LoRA 数据集） |
| `scripts/enrich_case_semantics.py` | **模型无关**（任意 OpenAI 兼容视觉接口）的语义增强脚本，支持断点续跑、`--dry-run`、按品类/条数批处理及 `--refresh-style-refs` 自动重算风格投影层 |
| `src/svox/concept/style_refs.py` | 轻量本地 Style RAG：`load_style_refs()`（缓存 + 缺失平滑降级）、`retrieve_style_hints()`、`harmonize_palette()` |
| `src/svox/concept/loop.py` | 在 `run_s2()` 注入脱敏 `style_hints` 与 SYSTEM 指引，并在响应与 `concept_sheet.json` 中携带 `recommended_res` |
| `src/svox/concept/tools.py` | `style_brief()` 优先采用风格库默认色板，并对传入颜色做温和色域校正 `harmonize_palette()`（保持色相不变） |
| `src/svox/workshop.py` | `handle_forge()` 未手动传分辨率时优先采用 `concept_sheet.json` 的 `recommended_res`（回退 `24`） |
| `web-preview/app.js` | 收到 S2 响应的 `recommended_res` 后自动同步 `#voxel-res` 下拉框默认值 |
| `tests/unit/test_style_refs.py` | 检索、缺失降级、荧光色校正、S2 注入脱敏断言 |

---

## 3. 常用命令

```bash
# 1) 全量重建本地案例库 + 脱敏风格投影
python scripts/build_case_library.py \
    --input "E:\Unity_Learn\ML-Agents-Demo\StoneHearth-Scripts-Reference\stonehearth" \
    --output case_library \
    --style-refs configs/style_refs.v1.json

# 2) 按需使用任意 OpenAI 兼容 VLM 补全中英文语义描述（例如更强视觉模型）
python scripts/enrich_case_semantics.py --dry-run --category food,plants --limit 20
python scripts/enrich_case_semantics.py \
    --base-url "https://your-openai-compat-endpoint/v1" \
    --api-key-env VLM_API_KEY \
    --model "your-vision-model" \
    --category food,plants \
    --limit 50 \
    --refresh-style-refs

# 3) 运行单元测试
pytest tests/unit -q
```

---

## 4. 版权与工程红线

1. `case_library/` 已加入 `.gitignore`，严禁将 `.qb` / `.vox` / `.png` 参考二进制提交至 Git。
2. `configs/style_refs.v1.json` 及注入给 S2 `planner` / `painter` 的 `style_hints` 禁止包含 `.qb` / `.vox` / `.png` / URL / 官方游戏名。
3. 所有单元测试在 `HEARTHVOX_MODELS=mock` 下通过，且 `configs/style_refs.v1.json` 缺失时平滑降级。
