import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { CSS2DObject, CSS2DRenderer } from 'three/addons/renderers/CSS2DRenderer.js';

/** What the 3D chart draws: a grid of values, rows back to front, columns left to right. */
export interface SceneInput {
  grid: (number | null)[][];
  rowLabels: string[];
  colLabels: { index: number; label: string }[];
  max: number;
  ramp: [low: string, high: string];
  highlight: string;
  text: string;
  floor: string;
  reducedMotion: boolean;
}

export interface Hover {
  row: number;
  col: number;
  x: number; // px, from the host's top left
  y: number;
}

const ROW_GAP = 3.2; // seasons are spread out front to back
const HEIGHT = 10; // the deepest week's bar
const GROW_MS = 900;

/**
 * The season snow depth chart, drawn with Three.js: one bar per week per season. Drag to turn it.
 * Draws only while something moves (dragging, easing, growing). Throws if WebGL isn't available.
 */
export function createScene(host: HTMLElement, input: SceneInput, onHover: (hover: Hover | null) => void): { dispose(): void } {
  const rows = input.grid.length;
  const cols = Math.max(...input.grid.map((r) => r.length));
  const width = host.clientWidth || 600;
  const height = host.clientHeight || 360;

  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  renderer.setSize(width, height);
  host.appendChild(renderer.domElement);
  const labels = new CSS2DRenderer();
  labels.setSize(width, height);
  Object.assign(labels.domElement.style, { position: 'absolute', inset: '0', pointerEvents: 'none' });
  host.appendChild(labels.domElement);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(32, width / height, 0.5, 400);
  camera.position.set(-cols * 0.3, cols * 0.66, cols * 1.05);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x8899aa, 2.2));
  const sun = new THREE.DirectionalLight(0xffffff, 1.6);
  sun.position.set(-20, 40, 25);
  scene.add(sun);

  // The floor under the bars.
  const depth = rows * ROW_GAP;
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(cols + 2, depth + 1), new THREE.MeshBasicMaterial({ color: input.floor }));
  floor.rotation.x = -Math.PI / 2;
  floor.position.y = -0.01;
  scene.add(floor);

  // The bars: one instanced box per week per season, standing on the floor.
  const box = new THREE.BoxGeometry(0.78, 1, 1.6);
  box.translate(0, 0.5, 0);
  const material = new THREE.MeshStandardMaterial({ color: 0xffffff, roughness: 0.55, metalness: 0 });
  const cells: { row: number; col: number; value: number }[] = [];
  input.grid.forEach((row, r) => row.forEach((value, c) => value !== null && cells.push({ row: r, col: c, value })));
  const bars = new THREE.InstancedMesh(box, material, Math.max(1, cells.length));
  bars.count = cells.length;
  scene.add(bars);

  const low = new THREE.Color(input.ramp[0]);
  const high = new THREE.Color(input.ramp[1]);
  const colourOf = (value: number) => low.clone().lerp(high, Math.min(1, value / input.max));
  const x = (col: number) => col - (cols - 1) / 2;
  const z = (row: number) => (row - (rows - 1) / 2) * ROW_GAP;
  const matrix = new THREE.Matrix4();
  function place(grow: number): void {
    cells.forEach((cell, i) => {
      const h = Math.max(0.04, (cell.value / input.max) * HEIGHT) * grow;
      matrix.makeScale(1, h, 1).setPosition(x(cell.col), 0, z(cell.row));
      bars.setMatrixAt(i, matrix);
    });
    bars.instanceMatrix.needsUpdate = true;
  }
  cells.forEach((cell, i) => bars.setColorAt(i, colourOf(cell.value)));

  // Labels: the seasons down the left, the months along the front.
  const label = (text: string, position: THREE.Vector3, align: 'left' | 'right' | 'center') => {
    const element = document.createElement('div');
    element.textContent = text;
    Object.assign(element.style, {
      color: input.text, font: '500 11px system-ui, sans-serif', whiteSpace: 'nowrap',
      transform: align === 'right' ? 'translateX(-50%)' : align === 'left' ? 'translateX(50%)' : '',
    });
    const object = new CSS2DObject(element);
    object.position.copy(position);
    scene.add(object);
  };
  input.rowLabels.forEach((text, r) => label(text, new THREE.Vector3(x(0) - 1.2, 0, z(r)), 'right'));
  input.colLabels.forEach(({ index, label: text }) => label(text, new THREE.Vector3(x(index), 0, z(rows - 1) + ROW_GAP), 'center'));

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.set(0, HEIGHT * 0.15, ROW_GAP * 0.6);
  controls.enableDamping = true;
  controls.enablePan = false;
  controls.enableZoom = false; // the page scrolls with the wheel
  controls.minPolarAngle = 0.25;
  controls.maxPolarAngle = 1.4;
  controls.update();

  // Draw only while something is moving.
  let until = 0;
  let frame = 0;
  let started = 0;
  const tick = (now: number) => {
    frame = 0;
    if (started) {
      const t = Math.min(1, (now - started) / GROW_MS);
      place(1 - (1 - t) ** 3);
      if (t === 1) started = 0;
    }
    controls.update();
    renderer.render(scene, camera);
    labels.render(scene, camera);
    if (now < until || started) frame = requestAnimationFrame(tick);
  };
  const draw = (ms = 0) => {
    until = Math.max(until, performance.now() + ms);
    if (!frame) frame = requestAnimationFrame(tick);
  };
  controls.addEventListener('change', () => draw());
  controls.addEventListener('end', () => draw(1200)); // let the easing finish
  if (input.reducedMotion) {
    place(1);
  } else {
    place(0);
    started = performance.now();
  }
  draw();

  // Hovering a bar: highlight it and say which it is.
  const ray = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  let hovered = -1;
  const setHovered = (i: number) => {
    if (i === hovered) return;
    if (hovered >= 0) bars.setColorAt(hovered, colourOf(cells[hovered].value));
    if (i >= 0) bars.setColorAt(i, new THREE.Color(input.highlight));
    hovered = i;
    if (bars.instanceColor) bars.instanceColor.needsUpdate = true;
    draw();
  };
  const move = (event: PointerEvent) => {
    const rect = renderer.domElement.getBoundingClientRect();
    pointer.set(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
    ray.setFromCamera(pointer, camera);
    const hit = ray.intersectObject(bars)[0];
    const i = hit?.instanceId ?? -1;
    setHovered(i);
    onHover(i >= 0 ? { row: cells[i].row, col: cells[i].col, x: event.clientX - rect.left, y: event.clientY - rect.top } : null);
  };
  const leave = () => {
    setHovered(-1);
    onHover(null);
  };
  renderer.domElement.addEventListener('pointermove', move);
  renderer.domElement.addEventListener('pointerleave', leave);

  const resize = new ResizeObserver(() => {
    const w = host.clientWidth;
    const h = host.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h);
    labels.setSize(w, h);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    draw();
  });
  resize.observe(host);

  return {
    dispose() {
      cancelAnimationFrame(frame);
      resize.disconnect();
      controls.dispose();
      renderer.domElement.removeEventListener('pointermove', move);
      renderer.domElement.removeEventListener('pointerleave', leave);
      box.dispose();
      material.dispose();
      floor.geometry.dispose();
      (floor.material as THREE.Material).dispose();
      renderer.dispose();
      host.replaceChildren();
    },
  };
}
