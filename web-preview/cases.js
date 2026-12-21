import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";

const PAGE_SIZE = 48;

const state = {
  offset: 0,
  totalMatched: 0,
  items: [],
  current: null,
  mediaMode: "3d",
  currentQbUrl: null,
  filtersInited: false,
};

const els = {
  q: document.getElementById("q-input"),
  domain: document.getElementById("domain-select"),
  category: document.getElementById("category-select"),
  enriched: document.getElementById("enriched-select"),
  pairedOnly: document.getElementById("paired-only"),
  sheetMode: document.getElementById("sheet-mode"),
  btnRefresh: document.getElementById("btn-refresh"),
  grid: document.getElementById("grid"),
  empty: document.getElementById("empty-state"),
  btnPrev: document.getElementById("btn-prev"),
  btnNext: document.getElementById("btn-next"),
  pageInfo: document.getElementById("page-info"),
  stTotal: document.getElementById("st-total"),
  stEnriched: document.getElementById("st-enriched"),
  stPaired: document.getElementById("st-paired"),
  stMatched: document.getElementById("st-matched"),
  backdrop: document.getElementById("detail-backdrop"),
  btnClose: document.getElementById("btn-close-detail"),
  btnCopyId: document.getElementById("btn-copy-id"),
  dTitle: document.getElementById("d-title"),
  dSub: document.getElementById("d-sub"),
  mediaTabs: document.getElementById("media-tabs"),
  mediaImg: document.getElementById("media-img"),
  qbCanvas: document.getElementById("qb-canvas"),
  qbStatus: document.getElementById("qb-status"),
  variantsBar: document.getElementById("variants-bar"),
  variantsList: document.getElementById("variants-list"),
  fileLinks: document.getElementById("file-links"),
  dSemSrc: document.getElementById("d-sem-src"),
  dSummaryZh: document.getElementById("d-summary-zh"),
  dSummaryEn: document.getElementById("d-summary-en"),
  dSemKv: document.getElementById("d-sem-kv"),
  dParts: document.getElementById("d-parts"),
  dKeywords: document.getElementById("d-keywords"),
  dMatTags: document.getElementById("d-material-tags"),
  dAliasesWrap: document.getElementById("d-aliases-wrap"),
  dAliases: document.getElementById("d-aliases"),
  dGeomKv: document.getElementById("d-geom-kv"),
  dMatricesWrap: document.getElementById("d-matrices-wrap"),
  dMatrices: document.getElementById("d-matrices"),
  dPalette: document.getElementById("d-palette"),
  dStyleKv: document.getElementById("d-style-kv"),
  dStyleTags: document.getElementById("d-style-tags"),
  dSourceKv: document.getElementById("d-source-kv"),
  toast: document.getElementById("toast"),
};

let toastTimer = null;
function showToast(text) {
  els.toast.textContent = text;
  els.toast.classList.remove("hide");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => els.toast.classList.add("hide"), 1800);
}

function copyText(text, label = "已复制") {
  navigator.clipboard?.writeText(text).then(
    () => showToast(`${label}: ${text}`),
    () => showToast("复制失败，请手动选择"),
  );
}

function caseFileUrl(rel) {
  return rel ? `/case-files/${rel.split("/").map(encodeURIComponent).join("/")}` : "";
}

function esc(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

/* ==================== Lightweight .qb Parser + Three.js Viewer ==================== */
function parseQb(buffer) {
  const dv = new DataView(buffer);
  const bytes = new Uint8Array(buffer);
  if (bytes.length < 24) throw new Error("QB 文件过短");
  const version = dv.getUint32(0, true);
  const colorFmt = dv.getUint32(4, true); // 0=RGBA, 1=BGRA
  // zAxisOrientation at 8
  const compressed = dv.getUint32(12, true);
  // visMask at 16
  const numMatrices = dv.getUint32(20, true);
  let off = 24;
  const xs = [];
  const ys = [];
  const zs = [];
  const rs = [];
  const gs = [];
  const bs = [];

  const NEXT_SLICE = 6;
  const CODE_FLAG = 2;

  function pushVoxel(x, y, z, r, g, b, a) {
    if (a === 0) return;
    xs.push(x);
    ys.push(y);
    zs.push(z);
    if (colorFmt === 1) {
      rs.push(b); gs.push(g); bs.push(r);
    } else {
      rs.push(r); gs.push(g); bs.push(b);
    }
  }

  for (let m = 0; m < numMatrices && off < bytes.length; m++) {
    const nlen = bytes[off++];
    off += nlen;
    const sx = dv.getUint32(off, true); off += 4;
    const sy = dv.getUint32(off, true); off += 4;
    const sz = dv.getUint32(off, true); off += 4;
    const px = dv.getInt32(off, true); off += 4;
    const py = dv.getInt32(off, true); off += 4;
    const pz = dv.getInt32(off, true); off += 4;

    if (compressed === 0) {
      for (let z = 0; z < sz; z++) {
        for (let y = 0; y < sy; y++) {
          for (let x = 0; x < sx; x++) {
            const r = bytes[off];
            const g = bytes[off + 1];
            const b = bytes[off + 2];
            const a = bytes[off + 3];
            off += 4;
            pushVoxel(x + px, y + py, z + pz, r, g, b, a);
          }
        }
      }
    } else {
      for (let z = 0; z < sz && off + 4 <= bytes.length; z++) {
        let idx = 0;
        while (off + 4 <= bytes.length) {
          const val = dv.getUint32(off, true); off += 4;
          if (val === NEXT_SLICE) break;
          if (val === CODE_FLAG) {
            const count = dv.getUint32(off, true); off += 4;
            const cval = dv.getUint32(off, true); off += 4;
            const r = cval & 0xff;
            const g = (cval >> 8) & 0xff;
            const b = (cval >> 16) & 0xff;
            const a = (cval >> 24) & 0xff;
            for (let c = 0; c < count; c++) {
              const x = idx % sx;
              const y = Math.floor(idx / sx);
              pushVoxel(x + px, y + py, z + pz, r, g, b, a);
              idx++;
            }
          } else {
            const r = val & 0xff;
            const g = (val >> 8) & 0xff;
            const b = (val >> 16) & 0xff;
            const a = (val >> 24) & 0xff;
            const x = idx % sx;
            const y = Math.floor(idx / sx);
            pushVoxel(x + px, y + py, z + pz, r, g, b, a);
            idx++;
          }
        }
      }
    }
  }
  return { version, count: xs.length, xs, ys, zs, rs, gs, bs };
}

let viewer = null;
function ensureViewer() {
  if (viewer) return viewer;
  const renderer = new THREE.WebGLRenderer({ canvas: els.qbCanvas, antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(40, 1, 0.1, 400);
  camera.position.set(18, 16, -24);
  const controls = new OrbitControls(camera, els.qbCanvas);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;

  scene.add(new THREE.HemisphereLight(0xfff0dc, 0x26323d, 1.15));
  const key = new THREE.DirectionalLight(0xffe0be, 1.1);
  key.position.set(-16, 26, -18);
  scene.add(key);
  const fill = new THREE.DirectionalLight(0x88b4d8, 0.45);
  fill.position.set(18, 10, 16);
  scene.add(fill);

  const grid = new THREE.GridHelper(32, 32, 0x6a5344, 0x263038);
  scene.add(grid);

  const group = new THREE.Group();
  scene.add(group);

  function resize() {
    const rect = els.qbCanvas.parentElement.getBoundingClientRect();
    const w = Math.max(10, Math.floor(rect.width));
    const h = Math.max(10, Math.floor(rect.height));
    if (els.qbCanvas.width !== w || els.qbCanvas.height !== h) {
      renderer.setSize(w, h, false);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
    }
  }

  function animate() {
    requestAnimationFrame(animate);
    if (!els.backdrop.classList.contains("hide") && state.mediaMode === "3d") {
      resize();
      controls.update();
      renderer.render(scene, camera);
    }
  }
  animate();

  viewer = { renderer, scene, camera, controls, group, resize };
  return viewer;
}

async function loadQbIntoViewer(url) {
  state.currentQbUrl = url;
  els.qbStatus.classList.remove("hide");
  els.qbStatus.textContent = "正在加载 3D 体素模型…";
  const v = ensureViewer();
  while (v.group.children.length) {
    const obj = v.group.children.pop();
    if (obj.geometry) obj.geometry.dispose();
    if (obj.material) obj.material.dispose();
  }
  try {
    const resp = await fetch(url);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const buf = await resp.arrayBuffer();
    if (state.currentQbUrl !== url) return;
    const data = parseQb(buf);
    if (data.count === 0) {
      els.qbStatus.textContent = "该模型没有非空体素";
      return;
    }
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity, minZ = Infinity, maxZ = -Infinity;
    for (let i = 0; i < data.count; i++) {
      if (data.xs[i] < minX) minX = data.xs[i];
      if (data.xs[i] > maxX) maxX = data.xs[i];
      if (data.ys[i] < minY) minY = data.ys[i];
      if (data.ys[i] > maxY) maxY = data.ys[i];
      if (data.zs[i] < minZ) minZ = data.zs[i];
      if (data.zs[i] > maxZ) maxZ = data.zs[i];
    }
    const cx = (minX + maxX) / 2;
    const cz = (minZ + maxZ) / 2;
    const size = Math.max(maxX - minX + 1, maxY - minY + 1, maxZ - minZ + 1);

    const geo = new THREE.BoxGeometry(1, 1, 1);
    const mat = new THREE.MeshLambertMaterial({ color: 0xffffff });
    const mesh = new THREE.InstancedMesh(geo, mat, data.count);
    const dummy = new THREE.Object3D();
    const color = new THREE.Color();
    for (let i = 0; i < data.count; i++) {
      dummy.position.set(data.xs[i] - cx, data.ys[i] - minY + 0.5, data.zs[i] - cz);
      dummy.updateMatrix();
      mesh.setMatrixAt(i, dummy.matrix);
      color.setRGB(data.rs[i] / 255, data.gs[i] / 255, data.bs[i] / 255, THREE.SRGBColorSpace);
      mesh.setColorAt(i, color);
    }
    mesh.instanceMatrix.needsUpdate = true;
    mesh.instanceColor.needsUpdate = true;
    v.group.add(mesh);

    const h = maxY - minY + 1;
    v.controls.target.set(0, h / 2, 0);
    const dist = Math.max(10, size * 1.9);
    // Stonehearth faces -Z, place camera at front-3/4 (-Z, +X, +Y)
    v.camera.position.set(dist * 0.72, h * 0.5 + dist * 0.52, -dist * 0.85);
    v.controls.update();
    els.qbStatus.textContent = `体素数 ${data.count} · 拖拽旋转 · 滚轮缩放`;
  } catch (err) {
    els.qbStatus.textContent = `3D 加载失败：${err.message || err}`;
  }
}

/* ==================== Data Loading & Rendering ==================== */
async function fetchCases({ keepOffset = false } = {}) {
  if (!keepOffset) state.offset = 0;
  const params = new URLSearchParams({
    offset: String(state.offset),
    limit: String(PAGE_SIZE),
  });
  if (els.q.value.trim()) params.set("q", els.q.value.trim());
  if (els.domain.value) params.set("domain", els.domain.value);
  if (els.category.value) params.set("category", els.category.value);
  if (els.enriched.value) params.set("enriched", els.enriched.value);
  if (els.pairedOnly.checked) params.set("paired", "1");

  const res = await fetch(`/api/cases?${params.toString()}`);
  const data = await res.json();
  if (!data.ok) {
    showToast("读取案例库失败");
    return;
  }

  els.stTotal.textContent = data.stats.total;
  els.stEnriched.textContent = data.stats.enriched;
  els.stPaired.textContent = data.stats.paired;
  els.stMatched.textContent = data.stats.matched;
  state.totalMatched = data.stats.matched;
  state.items = data.items || [];

  if (!state.filtersInited) {
    state.filtersInited = true;
    for (const [dom, cnt] of data.domains || []) {
      const opt = document.createElement("option");
      opt.value = dom;
      opt.textContent = `${dom} (${cnt})`;
      els.domain.appendChild(opt);
    }
    for (const [cat, cnt] of data.categories || []) {
      const opt = document.createElement("option");
      opt.value = cat;
      opt.textContent = `${cat} (${cnt})`;
      els.category.appendChild(opt);
    }
  }
  renderGrid();
}

function renderGrid() {
  const showSheet = els.sheetMode.checked;
  els.grid.innerHTML = "";
  els.empty.classList.toggle("hide", state.items.length > 0);
  for (const rec of state.items) {
    const files = rec.files || {};
    const views = files.views || {};
    const geom = rec.geometry || {};
    const st = rec.style || {};
    const sem = rec.semantics || {};
    const hasZh = Boolean(sem.summary_zh);
    const thumbRel = showSheet && views.sheet ? views.sheet : (files.preview_png || views.sheet || files.icon_png);
    const title = sem.name_en || rec.case_id;
    const summary = sem.summary_zh || sem.desc_en || (sem.parts || []).join(" · ") || "（待语义增强）";
    const bbox = (geom.bbox_xyz || []).join("×") || "—";
    const swatches = (st.palette_hex || [])
      .slice(0, 6)
      .map((hex) => `<span class="swatch" style="background:${esc(hex)}" title="${esc(hex)}"></span>`)
      .join("");

    const card = document.createElement("button");
    card.type = "button";
    card.className = "card";
    card.innerHTML = `
      <div class="card-media">
        ${thumbRel ? `<img src="${caseFileUrl(thumbRel)}" loading="lazy" alt="${esc(title)}" class="${showSheet ? "" : "pixelated"}" />` : ""}
        <div class="card-badges">
          <span class="mini-badge">${esc(rec.category)}</span>
          ${hasZh ? '<span class="mini-badge ok">已增强</span>' : (rec.shared_icon ? '<span class="mini-badge warn">共用原图</span>' : "")}
        </div>
      </div>
      <div class="card-body">
        <div class="card-title" title="${esc(title)}">${esc(title)}</div>
        <div class="card-summary">${esc(summary)}</div>
        <div class="card-meta">
          <span>${esc(bbox)} · res ${esc(geom.recommended_res ?? "—")}</span>
          <span>${esc(st.color_count ?? 0)} 色</span>
        </div>
        <div class="swatches">${swatches}</div>
      </div>
    `;
    card.addEventListener("click", () => openDetail(rec));
    els.grid.appendChild(card);
  }

  const totalPages = Math.max(1, Math.ceil(state.totalMatched / PAGE_SIZE));
  const curPage = Math.floor(state.offset / PAGE_SIZE) + 1;
  els.pageInfo.textContent = `第 ${curPage} / ${totalPages} 页（共 ${state.totalMatched} 条）`;
  els.btnPrev.disabled = state.offset <= 0;
  els.btnNext.disabled = state.offset + PAGE_SIZE >= state.totalMatched;
}

function kvHtml(pairs) {
  return pairs
    .map(([k, v]) => `<div class="kv"><span class="k">${esc(k)}</span><span class="v">${esc(v)}</span></div>`)
    .join("");
}

function chipsHtml(list) {
  if (!list || !list.length) return '<span class="muted">—</span>';
  return list.map((t) => `<span class="chip">${esc(t)}</span>`).join("");
}

function setMediaMode(mode, qbOverrideUrl = null) {
  if (!state.current) return;
  const files = state.current.files || {};
  const views = files.views || {};
  state.mediaMode = mode;

  for (const btn of els.mediaTabs.querySelectorAll("button")) {
    btn.classList.toggle("active", btn.dataset.mode === mode);
  }

  if (mode === "3d") {
    els.mediaImg.classList.add("hide");
    els.qbCanvas.classList.remove("hide");
    const targetUrl = qbOverrideUrl || caseFileUrl(files.model_qb);
    loadQbIntoViewer(targetUrl);
    return;
  }

  els.qbCanvas.classList.add("hide");
  els.qbStatus.classList.add("hide");
  let rel = null;
  if (mode === "sheet") rel = views.sheet;
  else if (mode === "preview") rel = files.preview_png;
  else if (mode === "icon") rel = files.icon_png;
  else if (mode === "front") rel = views.front;
  else if (mode === "side") rel = views.side;
  else if (mode === "top") rel = views.top;

  if (rel) {
    els.mediaImg.src = caseFileUrl(rel);
    els.mediaImg.classList.remove("hide");
  } else {
    els.mediaImg.classList.add("hide");
  }
}

function openDetail(rec) {
  state.current = rec;
  const files = rec.files || {};
  const views = files.views || {};
  const geom = rec.geometry || {};
  const st = rec.style || {};
  const sem = rec.semantics || {};
  const src = rec.source || {};

  els.dTitle.textContent = sem.name_en || rec.case_id;
  els.dSub.textContent = rec.id;

  // Enable/disable media tab buttons based on available files
  const tabAvail = {
    "3d": Boolean(files.model_qb),
    sheet: Boolean(views.sheet),
    preview: Boolean(files.preview_png),
    icon: Boolean(files.icon_png),
    front: Boolean(views.front),
    side: Boolean(views.side),
    top: Boolean(views.top),
  };
  for (const btn of els.mediaTabs.querySelectorAll("button")) {
    btn.disabled = !tabAvail[btn.dataset.mode];
  }

  // Variants switcher
  const variants = files.variants || [];
  if (variants.length > 0) {
    els.variantsBar.classList.remove("hide");
    els.variantsList.innerHTML = "";
    const allVars = [{ label: "主模型", rel: files.model_qb }].concat(
      variants.map((v) => ({ label: v.split("/").pop().replace(/\.qb$/i, ""), rel: v })),
    );
    allVars.forEach((item, idx) => {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = item.label;
      if (idx === 0) b.classList.add("active");
      b.addEventListener("click", () => {
        for (const other of els.variantsList.querySelectorAll("button")) other.classList.remove("active");
        b.classList.add("active");
        setMediaMode("3d", caseFileUrl(item.rel));
      });
      els.variantsList.appendChild(b);
    });
  } else {
    els.variantsBar.classList.add("hide");
  }

  // Download/open links
  const links = [];
  if (files.model_qb) links.push(["下载 model.qb", caseFileUrl(files.model_qb), true]);
  if (views.sheet) links.push(["打开四视图", caseFileUrl(views.sheet), false]);
  if (views.iso) links.push(["透明 3/4 图", caseFileUrl(views.iso), false]);
  if (files.icon_png) links.push(["原始 icon.png", caseFileUrl(files.icon_png), false]);
  els.fileLinks.innerHTML = links
    .map(([label, href, dl]) => `<a href="${href}" ${dl ? "download" : 'target="_blank" rel="noopener"'}>${esc(label)}</a>`)
    .join("");

  // Semantics
  const srcLabel = sem.semantic_source || "metadata_only";
  els.dSemSrc.textContent = srcLabel;
  els.dSemSrc.classList.toggle("ok", srcLabel.startsWith("vlm:"));
  els.dSummaryZh.textContent = sem.summary_zh || "（尚未生成中文语义描述）";
  els.dSummaryEn.textContent = sem.summary_en || sem.desc_en || "";
  els.dSemKv.innerHTML = kvHtml([
    ["domain", rec.domain],
    ["category", rec.category],
    ["name_en", sem.name_en || "—"],
    ["is_item", rec.is_item ? "true" : "false"],
  ]);
  els.dParts.innerHTML = chipsHtml(sem.parts);
  els.dKeywords.innerHTML = chipsHtml(sem.keywords);
  els.dMatTags.innerHTML = chipsHtml(sem.material_tags);
  if ((rec.aliases || []).length) {
    els.dAliasesWrap.classList.remove("hide");
    els.dAliases.innerHTML = chipsHtml(rec.aliases);
  } else {
    els.dAliasesWrap.classList.add("hide");
  }

  // Geometry
  els.dGeomKv.innerHTML = kvHtml([
    ["bbox_xyz", (geom.bbox_xyz || []).join(" × ")],
    ["grid_xyz", (geom.grid_xyz || []).join(" × ")],
    ["aspect_ratio", (geom.aspect_ratio || []).join(" : ")],
    ["recommended_res", geom.recommended_res ?? "—"],
    ["filled_voxels", geom.filled_voxels ?? "—"],
    ["fill_ratio", geom.fill_ratio ?? "—"],
    ["symmetry_x / z", `${geom.symmetry_x ? "Y" : "N"} / ${geom.symmetry_z ? "Y" : "N"}`],
    ["matrix_count", geom.matrix_count ?? 1],
    ["qb_version", geom.version || "—"],
    ["sha256", rec.model_sha256 || "—"],
  ]);
  if ((geom.matrix_names || []).length) {
    els.dMatricesWrap.classList.remove("hide");
    els.dMatrices.innerHTML = chipsHtml(geom.matrix_names);
  } else {
    els.dMatricesWrap.classList.add("hide");
  }

  // Palette & Style
  els.dPalette.innerHTML = "";
  for (const hex of st.palette_hex || []) {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "pal-item";
    item.title = "点击复制色值";
    item.innerHTML = `<div class="pal-color" style="background:${esc(hex)}"></div><div class="pal-hex">${esc(hex)}</div>`;
    item.addEventListener("click", () => copyText(hex, "已复制色值"));
    els.dPalette.appendChild(item);
  }
  els.dStyleKv.innerHTML = kvHtml([
    ["color_count", st.color_count ?? "—"],
    ["shared_icon", rec.shared_icon ? "true" : "false"],
    ["sat median / p90", `${st.saturation_median ?? "—"} / ${st.saturation_p90 ?? "—"}`],
    ["val median / range", `${st.value_median ?? "—"} / ${(st.value_range || []).join("~")}`],
  ]);
  els.dStyleTags.innerHTML = chipsHtml(st.style_tags);

  // Source
  els.dSourceKv.innerHTML = kvHtml([
    ["local dir", files.dir || "—"],
    ["source qb", src.model_qb || "—"],
    ["source json", src.entity_json || "—"],
    ["source icon", src.icon_png || "—"],
  ]);

  els.backdrop.classList.remove("hide");
  setMediaMode(files.model_qb ? "3d" : (views.sheet ? "sheet" : "preview"));
}

function closeDetail() {
  els.backdrop.classList.add("hide");
  state.currentQbUrl = null;
}

/* ==================== Events ==================== */
let qTimer = null;
els.q.addEventListener("input", () => {
  clearTimeout(qTimer);
  qTimer = setTimeout(() => fetchCases({ keepOffset: false }), 180);
});
for (const el of [els.domain, els.category, els.enriched, els.pairedOnly]) {
  el.addEventListener("change", () => fetchCases({ keepOffset: false }));
}
els.sheetMode.addEventListener("change", renderGrid);
els.btnRefresh.addEventListener("click", () => fetchCases({ keepOffset: true }));
els.btnPrev.addEventListener("click", () => {
  state.offset = Math.max(0, state.offset - PAGE_SIZE);
  fetchCases({ keepOffset: true });
  window.scrollTo({ top: 0, behavior: "smooth" });
});
els.btnNext.addEventListener("click", () => {
  state.offset += PAGE_SIZE;
  fetchCases({ keepOffset: true });
  window.scrollTo({ top: 0, behavior: "smooth" });
});
els.btnClose.addEventListener("click", closeDetail);
els.btnCopyId.addEventListener("click", () => state.current && copyText(state.current.id, "已复制 ID"));
els.backdrop.addEventListener("click", (e) => {
  if (e.target === els.backdrop) closeDetail();
});
window.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !els.backdrop.classList.contains("hide")) closeDetail();
});
for (const btn of els.mediaTabs.querySelectorAll("button")) {
  btn.addEventListener("click", () => {
    if (!btn.disabled) setMediaMode(btn.dataset.mode);
  });
}

fetchCases();
