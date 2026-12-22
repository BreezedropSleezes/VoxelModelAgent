# 实施方案：S4 体素化精修与「体素美颜」（摆正 + 去杂色 + 对称）

> 状态：已完成并验收（2026-12-21）  
> 目标：在不消耗任何云端 API 额度的前提下，用纯确定性几何/色彩算子显著提升 S4 体素成品的规整度与 Stonehearth 手工体素质感，并为后续升级提供清晰的参数契约与扩展点。

---

## 1. 背景与痛点

在直接 3D 网格体素化（`src/svox/generate/mesh_voxelize.py`）上线后，S4 已能保留 360° 真彩色与真实凹槽，但实测仍有 3 个常见瑕疵：

1. **偏航角锯齿**：混元 3D 生成的网格常带有 10°–35° 水平偏航角，直接体素化后原本平直的箱面、手柄、底边会出现明显阶梯锯齿。
2. **交界处杂色麻点**：两个色块交界处（例如芜菁紫白交界）在 3D 网格采样 + Wu 量化后，容易出现 1–2 个体素的孤立异色麻点。
3. **对称道具不对称**：箱子、南瓜、陶罐、武器、凳子等对称物件，在 3D 推理后左右略有歪斜，体素化后肉眼很明显。

---

## 2. 总体架构与处理管线

精修算子全部插入在 S4 确定性内核内部，保持 `HEARTHVOX_MODELS=mock` 100% 可测、零外网依赖：

```
s3/preview.glb (3D 彩色网格)
   │
   ▼  [1. 主轴自动摆正 align_yaw（可选，默认开启）]
   │  对网格水平投影 (X, Z) 计算最小面积外接矩形（Rotating Calipers / 90° 扫描）
   │  取最小偏转角 yaw ∈ [-45°, 45°] 绕 Y 轴摆正，使主边平行于 X/Z 轴
   │
   ▼  [2. 表面密集采样 + 封闭内部实心填充]
   │  等比映射到目标分辨率（16³ / 24³ / 32³ / 48³ / 64³），底面贴齐 Y=0
   │
   ▼  [3. 左右对称镜像 symmetry_x（可选，默认关闭）]
   │  将网格沿 X 轴中心平面做左右镜像合并（保留较规整半边或并集镜像），
   │  同步对称颜色与占位，再补齐封闭腔体
   │
   ▼  [4. Wu 色彩量化（k=8 + 稀有槽）]
   │
   ▼  [5. 表面邻域多数投票去杂色 smooth_colors（可选，默认开启）]
   │  仅对暴露表面体素执行 1–2 轮 3×3×3 邻域多数投票：
   │  当某体素颜色在 26-邻域中出现次数 ≤ 2 且存在明确多数色（占比 ≥ 55%）时，
   │  替换为该多数色；保留大色块锐利边界，只抹除 1-voxel 杂点
   │
   ▼  [6. 孤立碎点清理 & .qb / .vox / .glb 导出]
```

---

## 3. 核心算法细节

### 3.1 主轴自动摆正（`_align_mesh_yaw`）
- **输入**：`verts` `(N, 3)`（Y 轴朝上）。
- **方法**：
  - 将 `(X, Z)` 投影到 2D 平面，对水平点集（下采样至最多 4096 点以保速度）在 `[-45°, 45°]` 范围内按 `1°` 步长做粗扫 + `0.2°` 精扫；
  - 最小化旋转后 AABB 面积 `span_x * span_z`（等价于找到水平投影最小外接矩形的方向）；
  - 为避免把本来已经正向对齐的圆形物体（如正圆南瓜/球体）无意义乱转，设置**收益门槛**：仅当最佳旋转使 AABB 面积至少缩小 `>= 3%` 时才应用旋转（圆形物体面积变化 < 3%，自动保持原朝向不动！）。
- **记录元数据**：`vol.meta["polish"]["yaw_deg"]` 记录实际旋转角度（度）。

### 3.2 左右对称镜像（`_apply_symmetry_x`）
- **开关**：`symmetry: bool = False`（由前端勾选框或 `/api/generate` 传入，写入 `job.params.symmetry`）。
- **规则**：
  - 以当前体素占据包围盒的 X 中心 `cx = (x_min + x_max) / 2` 为对称轴（避免偏心导致镜像错位）；
  - 取占据体素更多（或更饱满）的一侧作为参考半边，镜像复制到另一侧（同时同步占据状态与 RGBA 颜色）；
  - 保证 `size` 与底部 `y=0` 贴地不变。

### 3.3 表面邻域多数投票去杂色（`denoise_surface_colors`）
- **位置**：`src/svox/stylize/__init__.py`（放在 Wu 量化之后、统计颜色数之前）。
- **规则**：
  - 仅在已占据体素中统计 3×3×3（26-邻域）内其他已占据邻居的颜色分布；
  - 若当前体素自身颜色在邻居中的出现次数 `<= 2`，且邻居中占比最高的颜色（众数色）出现次数 `>= 4` 且占有效邻居数的 `>= 55%`，则把该体素替换为众数色；
  - 使用双缓冲快照同步更新（不依赖遍历顺序，完全确定性），默认执行 `1` 轮（可配置 `0..2` 轮）。
  - 实测特性：只清孤立 1-voxel 麻点，不侵蚀细小结构（如绿蒂、眼睛、细条纹不会丢失）。

---

## 4. 接口契约与文件改动清单

| 文件 | 改动内容 |
|------|----------|
| `src/svox/generate/mesh_voxelize.py` | 新增 `_align_mesh_yaw()`、`_apply_symmetry_x()`；`voxelize_mesh_bytes()` 增加参数 `align_yaw: bool = True`、`symmetry: bool = False` 并记录 `vol.meta["polish"]` |
| `src/svox/generate/image_p1.py` | 将 `job.params.symmetry` 与 `align_yaw` 透传给 `voxelize_mesh_file()` |
| `src/svox/stylize/__init__.py` | 新增 `denoise_surface_colors(vol, rounds=1)` 并在 `stylize()` 中执行，把替换体素数写入 `vol.meta["stylize"]["color_denoised"]` |
| `src/svox/workshop.py` | `handle_forge()` 新增可选参数 `symmetry: bool | None = None`、`align_yaw: bool = True`、`color_denoise: bool = True` |
| `src/svox/serve.py` | `POST /api/generate` 解析 `symmetry` / `align_yaw` / `color_denoise` 并透传给 `handle_forge()` |
| `web-preview/index.html` & `web-preview/app.js` | 在分辨率下拉框旁新增「左右对称」勾选框（`#voxel-sym`）与「去杂色」勾选框（`#voxel-denoise`，默认勾选），开炉时传给后端，改完选项可直接再点「开炉」零成本秒级重铸 |

---

## 5. 后续升级预留点

1. **底座自动削平（Flatten Base）**：若未来发现某些 3D 网格底部呈圆弧导致摆不稳，可在 `mesh_voxelize.py` 增加 `flatten_base_layers: int = 0` 参数，将底面 1 层拉平。
2. **自定义色板锁定**：可在 `stylize()` 里增加 `palette_size`（6 / 8 / 12 / 16）前端调节项。
3. **前后对称（Z 轴）**：`_apply_symmetry_x` 抽象为通用轴对称 `_apply_symmetry(vol, axis)` 即可轻松扩展 Z 轴或四向对称。

---

## 6. 验收标准与测试清单

- **单元测试（`tests/unit/test_voxel_polish.py`）**：
  1. 旋转 22° 的长方体网格经 `_align_mesh_yaw` 后自动摆正到 `|残余角| < 2°`；正圆圆柱体不被无意义乱转；
  2. `_apply_symmetry_x` 输出严格满足 `voxels[x] == voxels[mirror(x)]`；
  3. `denoise_surface_colors` 能抹除单点异色麻点，同时保留 2×2 以上色块与锐利边界；
  4. `handle_forge(..., resolution=24, symmetry=True)` 端到端通过且 `vol.meta` 正确记录 `polish` 与 `color_denoised`。
- **真机实测**：用本机 `out/web-jobs/job-1797599167167` 重铸验证速度、体素数与去杂色效果，结果回填到本文档第 7 节。

---

## 7. 实施与验收记录

- **实施日期**：2026-12-21
- **单元测试**：`tests/unit/test_voxel_polish.py` 4/4 通过（旋转 22° 长方体摆正、正圆圆柱不误转、X 轴对称镜像、单点杂色抹除与大色块保留）。
- **真机实测（`job-1797599167167` 芜菁，24³ + 对称 + 去杂色）**：
  - 耗时：`1.65s`（纯本地重铸，0 API 费用）
  - 输出尺寸：`[23, 24, 22]`，填充体素：`6059`
  - 元数据记录：`polish = {'align_yaw': True, 'yaw_deg': 0.0, 'symmetry_x': True}`（正确识别圆形芜菁不乱转），`stylize.color_denoised = 10`（自动清除 10 个表面孤立杂色麻点）
  - Gate D：`pass = True`，`iou = 1.0`
