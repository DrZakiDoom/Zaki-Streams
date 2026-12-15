// Motion for the home page scarf: knitted bands that run like a marquee,
// speed up while the visitor scrolls, and tilt as the scarf scrolls away.
// Sections below "unroll" once as they come into view.
// Everything stays readable without this file (no hidden-by-default content
// unless .motion-on is set, and it is never set under reduced motion).

const clamp = (v, a, b) => Math.min(b, Math.max(a, v));

export function startScarf(root) {
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const state = new Map(); // band element -> { track, unit, pos, dir, speed, visible }
  let raf = 0;

  function fill(band) {
    const s = state.get(band);
    if (!s) return;
    const track = s.track;
    const first = track.firstElementChild;
    if (!first) return;
    [...track.children].slice(1).forEach((c) => c.remove());
    s.unit = first.getBoundingClientRect().width || 1;
    const need = band.getBoundingClientRect().width + s.unit * 2;
    let width = s.unit;
    while (width < need && track.children.length < 40) {
      const clone = first.cloneNode(true);
      clone.setAttribute("aria-hidden", "true");
      track.appendChild(clone);
      width += s.unit;
    }
    s.pos %= s.unit;
    place(s);
  }

  function place(s) {
    const x = ((s.pos % s.unit) + s.unit) % s.unit;
    s.track.style.transform = `translate3d(${-x.toFixed(2)}px, 0, 0)`;
  }

  const io = new IntersectionObserver((entries) => {
    for (const e of entries) {
      const s = state.get(e.target);
      if (s) s.visible = e.isIntersecting;
    }
  });

  function register(band) {
    const track = band.querySelector(".band-track");
    if (!track || state.has(band)) return;
    state.set(band, {
      track, unit: 1, pos: Math.random() * 400,
      dir: Number(band.dataset.dir || 1),
      speed: Number(band.dataset.speed || 40),
      visible: true,
    });
    fill(band);
    io.observe(band);
  }

  root.querySelectorAll(".band[data-dir]").forEach(register);

  // Section reveals: unroll a strip, then its rows, once.
  const blocks = root.querySelectorAll(".home-block, .patches-wrap, .scarf-end");
  const revealIO = new IntersectionObserver((entries) => {
    for (const e of entries) {
      if (!e.isIntersecting) continue;
      e.target.classList.add("is-in");
      revealIO.unobserve(e.target);
    }
  }, { rootMargin: "0px 0px -12% 0px" });

  if (!reduce) {
    root.classList.add("motion-on");
    blocks.forEach((b) => revealIO.observe(b));
  } else {
    blocks.forEach((b) => b.classList.add("is-in"));
  }

  const ro = new ResizeObserver(() => state.forEach((_, band) => fill(band)));
  ro.observe(root);
  // The display face changes band widths once it loads.
  document.fonts?.ready.then(() => state.forEach((_, band) => fill(band)));

  const hero = root.querySelector(".scarf");
  let lastY = scrollY;
  let last = performance.now();
  let vel = 0;

  function frame(t) {
    const dt = clamp((t - last) / 1000, 0, 0.064);
    last = t;
    const y = scrollY;
    const v = dt > 0 ? Math.abs(y - lastY) / dt : 0;
    lastY = y;
    vel += (v - vel) * 0.08; // smoothed scroll speed, px/s
    const boost = 1 + clamp(vel / 350, 0, 5);

    if (hero) {
      const r = hero.getBoundingClientRect();
      const p = clamp(-r.top / Math.max(r.height, 1), 0, 1);
      hero.style.setProperty("--p", p.toFixed(3));
    }
    state.forEach((s) => {
      if (!s.visible) return;
      s.pos += s.dir * s.speed * boost * dt;
      place(s);
    });
    raf = requestAnimationFrame(frame);
  }
  if (!reduce) raf = requestAnimationFrame(frame);

  return {
    /** Re-measure a band after its content changed (e.g. the score ticker). */
    refresh(band) { if (band) { register(band); fill(band); } },
    stop() {
      cancelAnimationFrame(raf);
      io.disconnect();
      revealIO.disconnect();
      ro.disconnect();
      state.clear();
    },
  };
}
