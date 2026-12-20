# VoxelModelAgent

把输入（**参考图 / 三视图**为主，可加文字与修改指令）变成石炉气质 **独立体素模型** 的 Agent。无图时按描述搜相关图，再给出正交三视概念图（正/侧/顶），然后走同一条像图路径。

当前仓库里已经落地的是生成核 **svox**（Python CLI），四个程序化主题只是目录演示，**不是**产品扩展方式。产品方案见 [`docs/stonehearth-voxel-pipeline.md`](docs/stonehearth-voxel-pipeline.md)。

- 范围：道具 / 物品 / 植物 / 动物等独立模型，**不做建筑**
- 颜色：跟参考图、描述或主题资产走，不是全局暖土黄强制色板
- 导出：`.vox`（必出）＋ `.qb` ＋ `.glb`
- 现状：生成核可 CLI 调用；Web 工坊 HUD 已接三视开炉（尚无 LLM 搜图/概念图）

> **GitHub 仓库**：https://github.com/BreezedropSleezes/VoxelModelAgent

## 安装

```bash
cd voxel-model
python3 -m pip install -e .
# 或不用安装，直接：
PYTHONPATH=src python3 -m svox --help
```

依赖：Python ≥ 3.11、`numpy`、`PyYAML`、`Pillow`。

## 一条命令跑 example

```bash
# 三视图 → 体素（当前产品主路径）
PYTHONPATH=src python3 -m svox run \
  --front refs/examples/box/front.png \
  --side refs/examples/box/side.png \
  --top refs/examples/box/top.png \
  --out out/box --id box-p1

# 或 manifest
PYTHONPATH=src python3 -m svox run -m manifests/examples/image-p1-box.yaml -o out/box

# 目录演示（程序化，不是产品扩展方式）
PYTHONPATH=src python3 -m svox run \
  --manifest manifests/examples/carrot.yaml \
  --out out/carrot
```

安装 editable 后也可用：

```bash
svox run -m manifests/examples/carrot.yaml -o out/carrot
```

成功时 stdout 会打印 `filled=…` 与各产物路径；`out/<id>.vox` 应用 MagicaVoxel 可打开。

## 炉素工坊（Web）

```bash
PYTHONPATH=src python -m svox serve --port 8765
```

打开 http://127.0.0.1:8765/ ：先说话或丢图点「发送」收件；三视齐了要「确认三视」才开炉。可先点「试炼红盒子」。纯文字这一刀只收件、不出模。

## 主题

| theme | 说明 |
|-------|------|
| `carrot` | 锥形根＋绿叶（食物向优先） |
| `crate` | 板条箱＋铁箍 |
| `stew` | 炖锅占位（色板参考 food 气质统计） |
| `basket` | 浆果篮占位 |

`svox themes` 可列出。建筑类 theme（`house` / `cottage` / …）在 normalize 阶段直接拒绝。

## 与参考样例对照（不在仓库内）

验收用石炉风格 food `.qb` 仅存在于 **Agent Store**，**禁止**提交进公开/私有 Git 仓：

- 路径：`/cursor/stores/self/media/refs/food/*.qb`
- 清单：`/cursor/stores/self/docs/food-ref-samples.md`
- 本仓只保留 **统计摘要**：[`docs/food-ref-stats.md`](docs/food-ref-stats.md)

对照方式：用本 CLI 生成 `stew` / `basket` 等，与参考样例并排看尺度（多约 10³）与色数气质；不要把官方二进制拷进本树。

## 流水线模块

```
normalize → generate → stylize → export → validate
```

| 模块 | MVP 状态 |
|------|----------|
| Job Spec / YAML manifest | ✅ |
| 程序化 `carrot`/`crate`/`stew`/`basket` | ✅ |
| 主题色量化 + 去孤点 | ✅ |
| `.vox` / `.qb` / `.glb` | ✅ |
| 三视图 → 体素（P1 可视外壳） | ✅ |
| 参考图 → 像图路径（P2 / 搜图 / 三视概念图） | ❌ |
| Web 工坊 HUD（三视开炉＋预览） | ✅ `svox serve` |
| LLM 对话 / 搜图 / 三视概念图 | ❌ |
| Web3D 预览站 | ❌ 空壳目录 `web-preview/` |
| 批跑 manifest 列表 | ❌ 目前一次一个 job |

## 方案文档

产品/技术计划见 [`docs/stonehearth-voxel-pipeline.md`](docs/stonehearth-voxel-pipeline.md)。
