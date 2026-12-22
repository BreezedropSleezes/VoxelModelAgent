# 实施方案：Web 工坊历史工单库与一键导出下载

> 状态：已完成并验收（2026-12-21）  
> 目标：让 Web 工坊具备「持久工作台」体验——刷新页面不再丢进度，可随时浏览/加载任意历史工单的概念图、正交三视图与 3D 成品，并直接在网页一键下载 `.qb` / `.vox` / `.glb` 或全套 ZIP 包。

---

## 1. 背景与痛点

当前 Web HUD (`web-preview/`) 存在两个明显的使用断层：
1. **无历史工单入口**：刷新浏览器就回到「空炉」，想重新查看之前做的南瓜/芜菁、或者直接调整分辨率重铸旧工单，只能去本地文件夹 `out/web-jobs/` 里翻找。
2. **无网页下载导出**：产物 `.qb` / `.vox` / `.glb` 虽然已落盘在 `out/web-jobs/job-<id>/`，但界面上只能看日志里的文本路径，没有直接下载按钮，也没法一键打包带走。

---

## 2. 功能设计

### 2.1 历史工单抽屉（`历史` 按钮）
- 在顶栏 `配置` 按钮左侧新增一个 **`历史`** 按钮（`#btn-history`），点击展开右侧/居中模态列表（与现有像素铁艺风保持统一）。
- 每条工单卡片显示：
  - **缩略图**：优先取已锁定的概念图，其次取最新候选概念图，其次取 `s3/front.png`（无图时显示占位符）；
  - **提示词摘要**（来自 `input_bundle.json -> intent.prompt`）与 **工单号**；
  - **当前阶段徽标**（来自 `fsm.json -> state`，如 `done` / `gate_c` / `gate_b` / `s2`）；
  - **成品体素信息**（若已出炉，显示体素尺寸与填充数，如 `23×24×22 · 5668`）；
  - **快捷操作**：`加载到工作台` 按钮 + 若已出炉直接提供 `.qb` / `.vox` / `.glb` / `ZIP` 下载链接。
- **点击「加载到工作台」后的完整状态还原**：
  - 自动还原 `currentId`、顶部 `工单 / 路线 / 状态 / 体素` 胶囊；
  - 若有 S2 候选图：还原 `概念图` Tab（含高亮已锁定卡片）；
  - 若有 S3 三视图：还原左侧 `ORTHO 正交三视` 槽位图 + `正交三视` Tab；
  - 若有 S4 `.glb`：加载 3D 预览到画布并解锁 `3D 成品` Tab，同时同步解锁「开炉」按钮（用户可直接切换分辨率/对称/去杂色，**零 API 成本原地重铸**！）；
  - 默认切到该工单最新完成的阶段 Tab（`s4 > s3 > s2`）。

### 2.2 一键导出下载条（成品工具栏）
- 当当前工单已有 S4 成品（或刚开炉完成）时，在画布底部工具栏（`.viewport-chrome`）自动显示一组紧凑下载按钮：
  - **`下载 .qb`**（Qubicle / Stonehearth 格式）
  - **`下载 .vox`**（MagicaVoxel 格式）
  - **`下载 .glb`**（通用 3D 网格格式）
  - **`打包 ZIP`**（一键下载包含 `.qb` + `.vox` + `.glb` + `job.json` + 三视图 + 锁定概念图的完整交付包）

---

## 3. 后端 API 契约（`src/svox/workshop.py` & `src/svox/serve.py`）

所有路径严格经过 `safe_job_id()` 校验，禁止目录穿越，禁止暴露 `.runtime-config.json` 等点开头文件。

### 3.1 `GET /api/jobs`
列出本机 `jobs_root` 下所有工单（按最近修改时间倒序，默认最多返回 50 条）。
```json
{
  "ok": true,
  "jobs": [
    {
      "id": "job-1797599167167",
      "prompt": "一个芜菁",
      "state": "done",
      "route": "research_then_concept",
      "updated_at": "2026-12-20T01:29:10Z",
      "thumb": "/jobs/job-1797599167167/concepts/bun_xxx/cnd_xxx.png",
      "has_s2": true,
      "has_s3": true,
      "has_s4": true,
      "size": [23, 24, 22],
      "filled": 5668,
      "downloads": {
        "qb": "/jobs/job-1797599167167/job-1797599167167.qb",
        "vox": "/jobs/job-1797599167167/job-1797599167167.vox",
        "glb": "/jobs/job-1797599167167/job-1797599167167.glb",
        "zip": "/api/jobs/job-1797599167167/export.zip"
      }
    }
  ]
}
```

### 3.2 `GET /api/jobs/{job_id}`
返回单个工单的完整恢复快照，供前端一键还原工作台状态：
- `id`、`prompt`、`seed`、`route`、`fsm`、`can_confirm_c`、`can_forge`
- `s2`：`{ candidates, pick_id, status }`（若 `s2_state.json` 存在）
- `s3`：`{ views: { front, side, top }, ready_for_image_p1 }`（若 `views.json` 存在）
- `s4`：`{ glb, qb, vox, zip, size, filled, silhouette_iou }`（若产物文件存在）

### 3.3 `GET /api/jobs/{job_id}/export.zip`
实时在内存中打包该工单的交付产物并返回 `application/zip`（`Content-Disposition: attachment; filename="{job_id}.zip"`）：
- 包含文件（按存在性自动收录）：
  - `{job_id}.qb`、`{job_id}.vox`、`{job_id}.glb`、`{job_id}.job.json`
  - `s3/front.png`、`s3/side.png`、`s3/top.png`
  - 已锁定的概念图 PNG（来自 `concept_sheet.json -> image_path`）
- 严格不包含任何 `.runtime-config.json` 或临时文件。

---

## 4. 文件改动清单

| 文件 | 改动内容 |
|------|----------|
| `src/svox/workshop.py` | 新增 `handle_list_jobs(jobs_root)`、`handle_get_job(jobs_root, job_id)`、`build_job_export_zip(jobs_root, job_id)` |
| `src/svox/serve.py` | 注册 `GET /api/jobs`、`GET /api/jobs/{id}`、`GET /api/jobs/{id}/export.zip` 路由 |
| `web-preview/index.html` | 顶栏新增「历史」按钮（`#btn-history`）与历史工单弹窗（`#history-modal`）；画布底部工具栏新增导出下载组（`#export-bar`：`.qb` / `.vox` / `.glb` / `ZIP`） |
| `web-preview/styles.css` | 历史工单卡片列表样式与导出按钮组样式 |
| `web-preview/app.js` | 实现历史列表拉取、一键加载还原工作台全阶段状态、以及出炉/加载后自动展示下载栏 |

---

## 5. 后续升级预留点

1. **双工单横向对比视图**：基于 `GET /api/jobs/{id}` 已有完整快照接口，后续只需加一个「对比模式」左右分栏渲染两个工单的概念图或 3D 模型即可（验收路线一/路线二时非常好用）。
2. **工单删除 / 重命名 / 收藏标签**：可在 `POST /api/jobs/{id}/meta` 或 `DELETE /api/jobs/{id}` 上扩展。

---

## 6. 验收标准与测试清单

- **单元测试（`tests/unit/test_history_export.py`）**：
  1. `GET /api/jobs` 按最新时间倒序返回工单列表，跳过 `.runtime-config.json` 等隐藏文件；
  2. `GET /api/jobs/{id}` 完整返回 `s2/s3/s4` 状态与下载链接，非法 `job_id` 返回 400/404；
  3. `GET /api/jobs/{id}/export.zip` 返回合法 ZIP 字节流，包含 `.qb` / `.vox` / `.glb` / `s3/*.png`，不含任何敏感配置文件；
  4. 全量 `pytest tests/unit -q` 零失败。
- **真机实测**：启动 8765 工坊调用真实接口验证本机历史工单列表与 ZIP 下载，结果回填至本文档第 7 节。

---

## 7. 实施与验收记录

- **实施日期**：2026-12-21
- **单元测试**：`tests/unit/test_history_export.py` 全部通过（`GET /api/jobs` 倒序且跳过 `.runtime-config.json`、`GET /api/jobs/{id}` 完整状态返回与 404 处理、`GET /api/jobs/{id}/export.zip` 合法 ZIP 且不含敏感配置）。
- **真机实测（本机 `out/web-jobs/`）**：
  - `GET /api/jobs` 成功扫描并倒序返回本机 **23 条历史工单**（最新为 `job-1797599167167`）。
  - `GET /api/jobs/job-1797599167167/export.zip` 实时打包返回 **1,190,563 bytes**（含 `.qb`、`.vox`、`.glb`、`.job.json`、正/侧/顶三视图与锁定概念图）。
  - 前端顶栏「历史」抽屉、一键加载工作台状态还原与画布底部导出下载条（`.qb` / `.vox` / `.glb` / `ZIP`）已上线。
