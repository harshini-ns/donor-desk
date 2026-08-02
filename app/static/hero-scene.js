// Ambient WebGL particle field behind the landing hero. Purely decorative —
// wrapped the same way as landing.js's Framer Motion mount: skipped under
// prefers-reduced-motion, and if the CDN import or WebGL context fails, this
// script just does nothing and the existing CSS gradient backdrop
// (.hero::before in app.css) remains, unaffected.
//
// Particle count and geometry follow the ui-ux-pro-max-skill's threejs
// guidelines: BufferGeometry + Points (not individual meshes), well under
// the ~3000-particle mobile-safe ceiling, alpha:true canvas composited over
// the existing HTML/CSS background rather than a solid clear color.

const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
if (!reduceMotion) {
  mount();
}

async function mount() {
  const canvas = document.getElementById("hero-canvas");
  if (!canvas || !window.WebGLRenderingContext) return;

  let THREE;
  try {
    THREE = await import("three");
  } catch (err) {
    console.error("Donor Desk: hero background failed to load; static gradient remains visible.", err);
    return;
  }

  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true });
  } catch (err) {
    console.error("Donor Desk: WebGL unavailable; static gradient remains visible.", err);
    return;
  }

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(50, 1, 0.1, 100);
  camera.position.z = 14;

  // Brand palette only (same hues as app.css) — teal/cyan primary, warm
  // orange accent, mixed per-particle via vertex colors.
  const PALETTE = [
    new THREE.Color(0x0891b2),
    new THREE.Color(0x22d3ee),
    new THREE.Color(0xea580c),
    new THREE.Color(0xfb923c),
  ];

  const COUNT = 2400; // still well under the ~3000 mobile-safe ceiling
  const positions = new Float32Array(COUNT * 3);
  const colors = new Float32Array(COUNT * 3);
  for (let i = 0; i < COUNT; i++) {
    // Only a slight outward bias. A strongly hollow shell combined with the
    // 2.1x horizontal stretch below opened a wide bare gap through the middle
    // and split the field into two visibly separate clusters; the stretch
    // already thins out the centre enough on its own to keep text readable.
    const radius = 9 * (0.2 + 0.8 * Math.cbrt(Math.random()));
    const theta = Math.random() * Math.PI * 2;
    const phi = Math.acos(2 * Math.random() - 1);
    // X is stretched well past Y so the field fills the full width of a wide
    // monitor instead of leaving the outer thirds empty; Y stays compressed
    // so it reads as a horizontal band behind the hero, not a ball.
    positions[i * 3] = radius * Math.sin(phi) * Math.cos(theta) * 2.1;
    positions[i * 3 + 1] = radius * Math.sin(phi) * Math.sin(theta) * 0.62;
    positions[i * 3 + 2] = radius * Math.cos(phi) * 0.6 - 4;

    const c = PALETTE[Math.floor(Math.random() * PALETTE.length)];
    colors[i * 3] = c.r;
    colors[i * 3 + 1] = c.g;
    colors[i * 3 + 2] = c.b;
  }

  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  geometry.setAttribute("color", new THREE.BufferAttribute(colors, 3));

  const material = new THREE.PointsMaterial({
    size: 0.1,
    vertexColors: true,
    transparent: true,
    opacity: 0.6,
    depthWrite: false,
    blending: THREE.AdditiveBlending,
    sizeAttenuation: true,
  });

  const points = new THREE.Points(geometry, material);
  scene.add(points);

  // Two soft gradient orbs give the field depth and colour presence that a
  // bare point cloud can't — drawn once into a canvas texture rather than
  // loaded as an image file, so there's no extra network request.
  function glowTexture(hex) {
    const size = 128;
    const c = document.createElement("canvas");
    c.width = c.height = size;
    const ctx = c.getContext("2d");
    const grad = ctx.createRadialGradient(size / 2, size / 2, 0, size / 2, size / 2, size / 2);
    grad.addColorStop(0, hex + "cc");
    grad.addColorStop(0.4, hex + "44");
    grad.addColorStop(1, hex + "00");
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, size, size);
    return new THREE.CanvasTexture(c);
  }

  // Spread wide to match the stretched particle field, so a wide screen has
  // colour presence out toward the edges rather than only in the middle.
  // Large and low-opacity on purpose: at a smaller scale the sprite's own
  // circular boundary was visible as a hard edge across the hero. Scaling
  // them well past the viewport puts that edge off-screen, leaving only the
  // soft middle of the falloff.
  const orbs = [
    { tex: glowTexture("#0891b2"), pos: [-8, 1.6, -3], scale: 30 },
    { tex: glowTexture("#ea580c"), pos: [9, -1.4, -4], scale: 26 },
  ].map(function (o) {
    const sprite = new THREE.Sprite(
      new THREE.SpriteMaterial({ map: o.tex, transparent: true, opacity: 0.38, depthWrite: false, blending: THREE.AdditiveBlending })
    );
    sprite.position.set(o.pos[0], o.pos[1], o.pos[2]);
    sprite.scale.setScalar(o.scale);
    scene.add(sprite);
    return sprite;
  });

  // Gentle pointer parallax — the whole field leans a few degrees toward the
  // cursor. Capped small so it reads as depth, never as motion sickness.
  var pointerX = 0, pointerY = 0;
  window.addEventListener(
    "pointermove",
    function (e) {
      pointerX = (e.clientX / window.innerWidth - 0.5) * 2;
      pointerY = (e.clientY / window.innerHeight - 0.5) * 2;
    },
    { passive: true }
  );

  function resize() {
    const width = canvas.clientWidth;
    const height = canvas.clientHeight || 512;
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(width, height, false);
  }
  resize();
  window.addEventListener("resize", resize);

  let running = true;
  document.addEventListener("visibilitychange", () => {
    running = document.visibilityState === "visible";
  });

  const clock = new THREE.Clock();
  function animate() {
    requestAnimationFrame(animate);
    if (!running) return;
    const t = clock.getElapsedTime();
    // A gentle sway rather than continuous Y-rotation: the field is stretched
    // 2.1x on X, so spinning it would visibly pulse wider and narrower.
    // Oscillating within a small angle keeps the silhouette stable.
    points.rotation.y = Math.sin(t * 0.06) * 0.16;
    points.rotation.z = Math.sin(t * 0.045) * 0.03;

    // Ease the camera toward the pointer instead of snapping to it. Kept
    // small so the field stays centred rather than drifting off to one side.
    camera.position.x += (pointerX * 0.5 - camera.position.x) * 0.04;
    camera.position.y += (-pointerY * 0.35 - camera.position.y) * 0.04;
    camera.lookAt(0, 0, -2);

    orbs[0].position.y = 1.6 + Math.sin(t * 0.25) * 0.6;
    orbs[1].position.y = -1.4 + Math.cos(t * 0.2) * 0.6;

    renderer.render(scene, camera);
  }
  animate();
}
