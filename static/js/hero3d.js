(function () {
  "use strict";
  const canvas = document.getElementById("hero-canvas");
  const loader = document.currentScript;
  const threeSrc = loader && loader.getAttribute("data-three-src");
  if (!canvas || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

  // Load three.js only after the page has loaded and the browser is idle.
  function loadThree() {
    if (window.THREE) { initHero(); return; }
    if (!threeSrc) return;
    const script = document.createElement("script");
    script.src = threeSrc;
    script.async = true;
    script.onload = initHero;
    document.body.appendChild(script);
  }
  function scheduleThree() {
    if ("requestIdleCallback" in window) window.requestIdleCallback(loadThree, { timeout: 2500 });
    else window.setTimeout(loadThree, 200);
  }
  if (document.readyState === "complete") scheduleThree();
  else window.addEventListener("load", scheduleThree, { once: true });

  function initHero() {
  if (!window.THREE) return;

  const fallback = document.querySelector(".hero-static-art");
  let renderer;
  try {
    renderer = new window.THREE.WebGLRenderer({ canvas: canvas, alpha: true, antialias: true });
  } catch (error) {
    return;
  }

  const THREE = window.THREE;
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(38, 1, 0.1, 100);
  camera.position.z = 8;
  const group = new THREE.Group();
  scene.add(group);
  function getTokenColor(token) {
    const color = window.getComputedStyle(document.documentElement).getPropertyValue(token).trim();
    return parseInt(color.replace("#", ""), 16);
  }

  const glass = new THREE.Mesh(
    new THREE.PlaneGeometry(3.2, 3.8),
    new THREE.MeshBasicMaterial({ color: getTokenColor("--surface"), transparent: true, opacity: 0.22, side: THREE.DoubleSide })
  );
  glass.position.z = -0.15;
  group.add(glass);

  const tealRing = new THREE.Mesh(
    new THREE.TorusGeometry(3.1, 0.012, 8, 160),
    new THREE.MeshBasicMaterial({ color: getTokenColor("--teas-accent"), transparent: true, opacity: 0.78 })
  );
  tealRing.rotation.set(0.55, 0.35, -0.38);
  group.add(tealRing);
  const blueRing = new THREE.Mesh(
    new THREE.TorusGeometry(3.0, 0.012, 8, 160),
    new THREE.MeshBasicMaterial({ color: getTokenColor("--hesi-accent"), transparent: true, opacity: 0.72 })
  );
  blueRing.rotation.set(-0.45, 0.2, 0.52);
  group.add(blueRing);

  const light = new THREE.PointLight(getTokenColor("--surface"), 1.4);
  light.position.set(1.7, 2.2, 4);
  scene.add(light);
  scene.add(new THREE.AmbientLight(getTokenColor("--surface"), 0.7));

  let targetX = 0;
  let targetY = 0;
  let frame = 0;
  let active = true;
  let visible = true;
  let running = false;
  const resize = function () {
    const bounds = canvas.getBoundingClientRect();
    const width = Math.max(1, bounds.width);
    const height = Math.max(1, bounds.height);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    renderer.render(scene, camera);
  };
  const onPointerMove = function (event) {
    const bounds = canvas.getBoundingClientRect();
    targetY = ((event.clientX - bounds.left) / bounds.width - 0.5) * 0.12;
    targetX = ((event.clientY - bounds.top) / bounds.height - 0.5) * 0.08;
  };
  const animate = function () {
    if (!active || !visible) {
      running = false;
      return;
    }
    group.rotation.x += (targetX - group.rotation.x) * 0.025;
    group.rotation.y += (targetY - group.rotation.y) * 0.025;
    tealRing.rotation.z += 0.0008;
    blueRing.rotation.z -= 0.0006;
    renderer.render(scene, camera);
    frame = window.requestAnimationFrame(animate);
  };
  const start = function () {
    if (running || !active || !visible) return;
    running = true;
    frame = window.requestAnimationFrame(animate);
  };
  const pause = function () {
    window.cancelAnimationFrame(frame);
    running = false;
  };

  resize();
  canvas.style.opacity = "1";
  if (fallback) fallback.style.opacity = "0";
  if (window.matchMedia("(hover: hover)").matches) {
    canvas.addEventListener("pointermove", onPointerMove, { passive: true });
  }
  window.addEventListener("resize", resize, { passive: true });
  document.addEventListener("visibilitychange", function () {
    active = !document.hidden;
    if (active) start();
    else pause();
  });
  if ("IntersectionObserver" in window) {
    const observer = new IntersectionObserver(function (entries) {
      visible = entries[0].isIntersecting;
      if (visible) start();
      else pause();
    });
    observer.observe(canvas);
  }
  start();
  }
})();
