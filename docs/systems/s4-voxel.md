# S4 三视图 → 体素

把已确认的正交三视收成 Stonehearth 气质的实心体素：剪影可读、色从物体来、内部填满，再导出 `.vox` / `.qb` / `.glb`。几何只来自可视外壳；颜色只来自这三张图里真正看得到的像素。

来源：[体素生成](618e7464-e1ca-499e-a95a-29516c557311) 设计稿。总装见 [`README.md`](README.md)。

现有代码 `carve_visual_hull`（三视 AND + RGB 平均）是 **P1 几何** 的起点，着色与 stylize 按本文升级。

---

## 目标与非目标

**目标**

- 输入：对齐过的正/侧/顶（可另加背视）。轴与生成器一致：X 右、Y 上、Z 朝前。正视 u→X、v 上→Y；侧视 u→Z、v 上→Y；顶视 u→X、v 下→+Z。
- 输出：稠密 `VoxelVolume`（`a=0` 为空）→ stylize → 现有导出。
- 食物工作点：网格约 10³–12³，色数 4–11。
- 单轴硬顶 **64**。调色板目标 **8±4（4–12）**，默认 **8**。
- 封闭内腔填实。开口容器（炖锅、篮子）因空腔连着边界，保持开口。

**非目标**

- 剪影看不见的凹陷（碗内壁、把手内侧）恢复不了。可视外壳是这些剪影能给出的最大体积。
- 默认不做八叉树，不跑 Voxify3D / DVGO。64³ 布尔交集约 26 万格，稠密网格够用。
- 网格体素化（voxquant、FileToVox）是 mesh 后端，默认到 1024、常只做表面，不是本条路。
- LLM 不写 MagicaVoxel / Qubicle 二进制，也不吐调色板索引长表。

---

## 算法管线

### P1 必选

三张正交剪影各挤出棱柱再求交（Laurentini 1994）。体素留下 ⇔ 三张图上的投影都在物体内。现有 `front & side & top` 保持为**唯一几何来源**。

着色改为**沿射线第一次命中**，替换三视图 RGB 平均（平均会把看不见的面涂进体素）。

| 步骤 | 规则 |
|------|------|
| 背景 | `alpha < 16` 空；近白（`min(RGB)≥245` 且色度 `≤10`）空 |
| 轴一致性 | 正视宽=顶视宽、正视高=侧视高、侧视宽=顶视高。共享轴差 **>5%** 失败，退回 S3。2%–5% 用平均长度 |
| 落到网格 | Job 写了 `size` 就用。否则：三边都 `≤24` 且轴一致 → 像素原大。高清图按类别把最长轴收到：item **12**、prop **16**、plant **24**、animal **32**、unknown **16**。其余轴同比四舍五入，夹到 **[4, 64]** |
| 重采样 | 缩小：面积盒式滤波，覆盖率 `≥0.35` 才占格。等倍/放大：最近邻。禁止拉伸，等比后居中留空 |
| 求交 | 目标网格上 AND |
| 上色 | 每条射线从相机往里，第一块实心拿走该像素颜色。只对「它是第一命中」的视图取色，通道中值。无人看到的体素标内腔，不参与建色 |
| 调色板 | 只从外壳像素建色。默认 Wu（1992）到 `k=8` |
| 导出 | 体积是权威。`.glb` 只预览 |

深度只当外壳前表面：射线第一块实心 = 该视图深度。用明暗猜凹陷默认关闭（与填内腔冲突）。

### P1.5（确定性，不引模型）

1. **2× 超采样再多数表决**：源图最长边至少是目标 2 倍时，在 `min(2×目标, 64)` 雕刻，2×2×2 里 `≥4` 票再降采样。目标 ≥48 跳过。
2. **封闭内腔填实**：从六面边界沿空体素 6-连通泛洪。到不了的空格用相邻外壳众数色填上。开口容器连着边界，不会被填。记 `filled_interior`。
3. **稀有色保留 2 槽**：Wu 之后，占比 `≥1%`、与所有中心 Lab ΔE76 `>20`、却没进板的色，换掉最小簇，最多 2 次（无随机版 `kmeans_rare`）。
4. **剪影锁**：去孤点后把体积投回三视。源剪影像素掉了覆盖，沿该射线补回最近空位。
5. **色不一致**：外壳体素被两图同时看到且 ΔE76 `>35` 记争议。占比 `>0.15` 报警 `phantom_hull`。
6. **贴地阴影丢掉**：色度 `≤12`、亮度 `<80`、且 4-连通到背景的像素视为空。

八叉树在本上限不值得做；内部雕刻要超过 128 再换。

### P2

- **弱照片一致性雕刻**：只删同时满足：它是某视图第一命中；另外两图该投影 ΔE76 都 `>35`；删后该射线上还有别的体素。Kutulakos–Seitz photo hull 的保守子集，切交叉多余角，保持剪影 IoU。
- 可选背视作为第四棱柱。缺背视不阻塞。
- **神经体素不进默认 Job。** Voxify3D 吃网格或 50–100 张已知相机正交图。等 mesh 后端存在且用户打开离线开关，才允许降到 ≤64 再交回同一套 stylize。

---

## 抽象与 stylize

顺序固定，占用和颜色分开改。

| 顺序 | 操作 | 规则 |
|------|------|------|
| 1 | 收到粗网格 | item 最长轴 >32 警告 `detail_creep`；任一轴 <6 警告 `too_coarse` |
| 2 | 近色合并 | 建板前，Lab ΔE76 `<10` 的外壳像素并到大簇 |
| 3 | 量化 | 默认 Wu，`k = palette_size`（4–16，默认 8）。若 Wu 切在明度上丢掉 ≥3% 的色相桶，改用中位切。k-means 仅 `job.seed` 固定且从 Wu 初始化，最多 20 轮。关 NeuQuant、八叉树量化、**禁止误差扩散** |
| 4 | 最近色 | Lab 里派到调色板，每体素一索引 |
| 5 | 块面加固 | 一遍。6 邻某索引 `≥4` 票且 ΔE76 `<18` → 改成该索引。不改占用 |
| 6 | 渐变折叠 | 仅 beauty。沿轴 ≥4 且 ≥3 个调色板色、明度单调的段，中间收到较近端点 |
| 7 | 椒盐 | 6 邻为 0 的格删掉。最长轴 `≤16` 时组件 `<2` 删除，否则 `<4`。然后剪影锁 |
| 8 | 薄壁 | `min_thickness=auto`：最短轴 `≤12` 为 **1**，否则 **2**。只能恢复「2× 外壳有、降采样丢了」的格。外壳外不加厚 |
| 9 | 内腔 | 默认 `enclosed`。`none` 仅用户明确要中空 |
| 10 | 预览网格 | 仅 `.glb`。按调色板索引和法向贪心合并。跨色合并视为错误 |

stylize 后数 6-连通组件：`≥4` 警告 `fragmented`，`≥8` 失败。不自动搭桥。

---

## 风格与审美门禁

默认 `pass=beauty`。`faithful`：`k` 用请求值（≤16），不做渐变折叠，块面只在 ΔE76 `<8` 时发生，`min_thickness=1`，组件阈值固定 2。两种 pass 都填封闭内腔、都锁剪影、都不用抖动。

| 门禁 | 阈值 |
|------|------|
| 空体积 / 轴 >64 | 失败 |
| 剪影 IoU（投影 vs 源占用） | `<0.97` 警告，`<0.90` 失败 |
| 色数 | 必须 `≤ palette_size`。beauty 下落在 4–12 外警告；`<2` 警告 |
| 填充率 item/prop | `<0.02` 或 `>0.90` 警告 |
| plant | `<0.01` 或 `>0.75` 警告 |
| animal | `<0.02` 或 `>0.80` 警告 |
| 争议外壳占比 | `>0.15` 警告 `phantom_hull` |
| 内腔新增占比 | `>0.25` 警告 `enclosed_fill_large` |
| 像图后端的 `palette_source` | 必须 `reference` |

审美顺序：剪影可读 → 部件对比（稀有槽保住叶/焦边）→ 微细节。不另铺暖色 AO，不用全局土黄板。`phantom_hull` 靠改视图或 P2 弱雕刻，不对 10³ 食物做形态学开运算。

---

## JobSpec / 导出契约

```yaml
images: { front, side, top }   # 背视可选，不进 P1
params:
  size: [12, 16, 12]           # 省略则按类别最长轴
  palette_size: 8              # 4..16
  palette_source: reference
  pass: beauty                 # beauty | faithful
  interior: enclosed           # enclosed | none
  min_thickness: auto          # auto | 1 | 2
  backend: image_p1
export:
  formats: [vox, qb, glb]
```

RunLog 至少：网格来源、`palette_algo`、三视 IoU、填充率、争议占比、`filled_interior`、孤点/组件删除数、`pass`。

体积 Y 向上是权威。导出只是编码。

- **`.vox`**：单块 SIZE+XYZI+RGBA。调色板 0 留空。轴映射保持现有：MagicaVoxel `(x, y, z_up)` = 内部 `(x, z, y)`。
- **`.qb`**：`version=0x0101`，`colorFormat=0`，`zAxisOrientation=1`，`compressed=0`，**`visibilityMaskEncoded=0`**（现有 writer 写成 1 是错的：严格读者会把 alpha 当遮罩）。内部 Y 上写成 QB 的 Z 上：尺寸 `(sx, sz, sy)`。静态道具不要拆多矩阵。
- **`.glb`**：预览。贪心合并、顶点色。截断只许发生在预览网格，不许回写体积。

---

## Agent 如何迭代

- **颜色、色数、椒盐、封闭孔、厚度：** 改 Job 字段重跑 stylize，或对现有体积做局部操作。不重画三视。
- **比例、缺部件、多出来的角、剪影不对：** 改对应视图，整块重雕刻。默认丢掉旧体积。

局部操作是确定性工具，写进 RunLog 的 op 栈。模型若输出 `.vox`/`.qb` 字节、base64 或大段索引表，该轮拒绝。`likeness_required` 时先让用户确认三视再雕刻。

---

## MVP：先在现有外壳上改什么

不换后端，按序补：

1. 去掉 `(rgb//16)*16` 再取前 16 色。改为外壳像素 Wu，`k=8`，加 2 个稀有槽。
2. 三视平均 → 第一命中上色。内腔泛洪后用邻居众数，不参与建色。
3. 封闭腔泛洪填实。
4. 孤点删除后剪影锁；最长轴 `≤16` 时丢掉小于 2 的组件。
5. 缩放前 5% 轴一致性。缩小用盒式滤波 + 0.35 覆盖率；禁止拉伸。
6. 门禁换成填充率、IoU、色数、争议占比。`.qb` visibility 改 0。

仍不引入八叉树、DVGO、Voxify3D。

---

## 参考文献

- Laurentini, *The Visual Hull Concept*, PAMI 1994
- Kutulakos & Seitz, *A Theory of Shape by Space Carving*, IJCV 2000
- Seitz & Dyer, *Photorealistic Scene Reconstruction by Voxel Coloring*, 1997
- Wu 1992 颜色量化；vengi Palette（Wu / MedianCut / KMeans）
- Voxify3D：https://github.com/yichuanH/Voxify3D_official
- 贪心网格：https://0fps.net/2012/06/30/meshing-in-a-minecraft-game/
- 石炉导出：https://stonehearth.github.io/modding_guide/modding_guide/basic/art/modeling/index.html
- Qubicle Binary：http://qubicle-constructor.com/qubicle-docs/docs/file/qb
