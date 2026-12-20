import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";

export function createPreview(canvas) {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;

  const scene = new THREE.Scene();
  scene.fog = new THREE.Fog(0x10161a, 28, 90);

  const camera = new THREE.PerspectiveCamera(42, 1, 0.1, 400);
  camera.position.set(16, 13, 20);

  const controls = new OrbitControls(camera, canvas);
  controls.enableDamping = true;
  controls.target.set(4, 5, 3);

  scene.add(new THREE.HemisphereLight(0xffe6c8, 0x1b2830, 1.05));
  const key = new THREE.DirectionalLight(0xffd7a8, 1.2);
  key.position.set(18, 26, 10);
  scene.add(key);
  const fill = new THREE.DirectionalLight(0x7ea7c9, 0.35);
  fill.position.set(-16, 8, -12);
  scene.add(fill);

  const grid = new THREE.GridHelper(48, 24, 0x6a5344, 0x2a3338);
  grid.position.y = 0;
  scene.add(grid);

  const loader = new GLTFLoader();
  let current = null;
  const hearth = makeHearth();
  scene.add(hearth);

  function resize() {
    const w = canvas.clientWidth || canvas.parentElement.clientWidth;
    const h = canvas.clientHeight || canvas.parentElement.clientHeight;
    renderer.setSize(w, h, false);
    camera.aspect = w / Math.max(h, 1);
    camera.updateProjectionMatrix();
  }

  function fit(object) {
    const box = new THREE.Box3().setFromObject(object);
    if (box.isEmpty()) return;
    const size = box.getSize(new THREE.Vector3());
    const center = box.getCenter(new THREE.Vector3());
    const maxDim = Math.max(size.x, size.y, size.z, 1);
    const dist = maxDim * 2.15;
    controls.target.copy(center);
    camera.position.set(center.x + dist * 0.72, center.y + dist * 0.58, center.z + dist * 0.9);
    camera.near = Math.max(0.02, dist / 80);
    camera.far = dist * 40;
    camera.updateProjectionMatrix();
  }

  function clearModel() {
    if (!current) return;
    scene.remove(current);
    current.traverse((obj) => {
      if (obj.geometry) obj.geometry.dispose();
      const mat = obj.material;
      if (!mat) return;
      for (const m of Array.isArray(mat) ? mat : [mat]) m.dispose?.();
    });
    current = null;
  }

  async function loadUrl(url) {
    clearModel();
    hearth.visible = false;
    const gltf = await loader.loadAsync(url);
    current = gltf.scene;
    current.traverse((obj) => {
      if (!obj.isMesh || !obj.material) return;
      const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
      for (const m of mats) {
        if ("vertexColors" in m) m.vertexColors = true;
        if ("flatShading" in m) m.flatShading = true;
        m.side = THREE.DoubleSide;
      }
    });
    scene.add(current);
    fit(current);
  }

  function reset() {
    if (current) fit(current);
    else {
      hearth.visible = true;
      camera.position.set(16, 13, 20);
      controls.target.set(4, 5, 3);
    }
  }

  function showHearth() {
    clearModel();
    hearth.visible = true;
    reset();
  }

  function frame() {
    controls.update();
    hearth.rotation.y += 0.004;
    renderer.render(scene, camera);
    requestAnimationFrame(frame);
  }

  const ro = new ResizeObserver(resize);
  ro.observe(canvas.parentElement);
  resize();
  frame();

  return { loadUrl, reset, showHearth, resize };
}

function makeHearth() {
  const root = new THREE.Group();
  const geo = new THREE.BoxGeometry(1, 1, 1);
  const colors = [0x9a4314, 0xe8893a, 0x3a4a52, 0xefe6d4];
  const mats = colors.map((c) => new THREE.MeshLambertMaterial({ color: c, flatShading: true }));
  const pattern = [
    [0, 0, 0, 2], [1, 0, 0, 2], [2, 0, 0, 2],
    [0, 0, 1, 2], [2, 0, 1, 2],
    [0, 0, 2, 2], [1, 0, 2, 2], [2, 0, 2, 2],
    [1, 1, 1, 0], [1, 2, 1, 1],
    [0, 1, 1, 3], [2, 1, 1, 3],
  ];
  for (const [x, y, z, ci] of pattern) {
    const mesh = new THREE.Mesh(geo, mats[ci]);
    mesh.position.set(x, y + 0.5, z);
    root.add(mesh);
  }
  root.position.set(3, 0, 2);
  return root;
}
