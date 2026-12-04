import * as THREE from 'three';

export interface MountainColours {
  snow: string;
  rock: string;
  forest: string;
}

/** A small deterministic random number generator, so the range looks the same on every visit. */
function random(seed: number): () => number {
  return () => {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    return seed / 2 ** 32;
  };
}

/** Peaks as (x, z, height, width): one big mountain and a ridge of smaller ones. */
const PEAKS: [number, number, number, number][] = [
  [0, 0, 11, 7],
  [-9, 3, 6.5, 5],
  [8, 2, 7.5, 5.5],
  [15, 6, 4.5, 4],
  [-16, 6, 4, 4.5],
  [4, -8, 5, 5],
  [-5, -7, 4.5, 4],
];

function heightAt(x: number, z: number, jitter: number): number {
  let h = 0;
  for (const [px, pz, ph, pw] of PEAKS) {
    const d = Math.hypot(x - px, z - pz) / pw;
    h = Math.max(h, ph * Math.exp(-d * d * 1.4) * (1 - 0.18 * Math.abs(Math.sin(Math.atan2(z - pz, x - px) * 3))));
  }
  return Math.max(0, h + jitter * (0.25 + h * 0.06));
}

/**
 * A low-poly, snow-capped mountain range that turns slowly, for the home page's header. Draws
 * only while visible; with reduced motion it's drawn once and stays still. Throws without WebGL.
 */
export function createMountains(host: HTMLElement, colours: MountainColours, still: boolean): { recolour(c: MountainColours): void; dispose(): void } {
  const width = host.clientWidth || 800;
  const height = host.clientHeight || 300;
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  renderer.setSize(width, height);
  host.appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(30, width / height, 1, 200);
  camera.position.set(0, 4, 34);
  camera.lookAt(0, 6.2, 0);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x667788, 1.6));
  const sun = new THREE.DirectionalLight(0xffffff, 2.2);
  sun.position.set(-25, 30, 20);
  scene.add(sun);

  // The terrain: a grid of triangles lifted into peaks, fading to nothing at a round rim, flat
  // shaded for the low-poly look.
  const grid = new THREE.PlaneGeometry(48, 48, 56, 56).toNonIndexed();
  grid.rotateX(-Math.PI / 2);
  const rand = random(7);
  const jitter = new Map<string, number>();
  const corners = grid.attributes['position'] as THREE.BufferAttribute;
  const kept: number[] = [];
  for (let i = 0; i < corners.count; i += 3) {
    const triangle: number[] = [];
    for (let k = i; k < i + 3; k++) {
      const x = corners.getX(k);
      const z = corners.getZ(k);
      const key = `${x.toFixed(3)},${z.toFixed(3)}`; // the same corner in every triangle gets the same height
      if (!jitter.has(key)) jitter.set(key, rand() - 0.5);
      const edge = Math.max(0, 1 - Math.hypot(x, z) / 22); // falls away to nothing at the rim
      triangle.push(x, heightAt(x, z, jitter.get(key)!) * Math.min(1, edge * 2.5), z);
    }
    // Only the mountains themselves: no flat ground around them.
    if (Math.max(triangle[1], triangle[4], triangle[7]) > 0.15) kept.push(...triangle);
  }
  grid.dispose();
  const plane = new THREE.BufferGeometry();
  plane.setAttribute('position', new THREE.Float32BufferAttribute(kept, 3));
  const position = plane.attributes['position'] as THREE.BufferAttribute;
  plane.computeVertexNormals();

  const colour = new Float32Array(position.count * 3);
  plane.setAttribute('color', new THREE.BufferAttribute(colour, 3));
  function paint(c: MountainColours): void {
    const snow = new THREE.Color(c.snow);
    const rock = new THREE.Color(c.rock);
    const forest = new THREE.Color(c.forest);
    for (let i = 0; i < position.count; i += 3) {
      // One colour per triangle, by its height and steepness.
      const y = (position.getY(i) + position.getY(i + 1) + position.getY(i + 2)) / 3;
      const pick = y > 4.2 ? snow : y > 1.6 ? rock : forest;
      for (let k = 0; k < 3; k++) pick.toArray(colour, (i + k) * 3);
    }
    plane.attributes['color'].needsUpdate = true;
  }
  paint(colours);
  const material = new THREE.MeshStandardMaterial({ vertexColors: true, flatShading: true, roughness: 0.9, metalness: 0 });
  const mountains = new THREE.Mesh(plane, material);
  mountains.rotation.y = 0.5;
  scene.add(mountains);

  const render = () => renderer.render(scene, camera);
  let frame = 0;
  let last = 0;
  let visible = true;
  const tick = (now: number) => {
    frame = 0;
    if (last) mountains.rotation.y += Math.min(0.05, (now - last) / 1000) * 0.06;
    last = now;
    render();
    if (visible && !still) frame = requestAnimationFrame(tick);
  };
  const start = () => {
    last = 0;
    if (!frame) frame = requestAnimationFrame(tick);
  };
  start();

  // Pause while it's scrolled away or the tab is hidden.
  const seen = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting && !document.hidden;
    if (visible) start();
  });
  seen.observe(host);
  const hidden = () => {
    visible = !document.hidden;
    if (visible) start();
  };
  document.addEventListener('visibilitychange', hidden);

  const resize = new ResizeObserver(() => {
    const w = host.clientWidth;
    const h = host.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    start();
  });
  resize.observe(host);

  return {
    recolour(c) {
      paint(c);
      start();
    },
    dispose() {
      cancelAnimationFrame(frame);
      seen.disconnect();
      resize.disconnect();
      document.removeEventListener('visibilitychange', hidden);
      plane.dispose();
      material.dispose();
      renderer.dispose();
      host.replaceChildren();
    },
  };
}
