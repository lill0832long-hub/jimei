/**
 * Swarm Visual Core Engine (Clean-Room Independent Implementation)
 * -----------------------------------------------------------------
 * Unified visual construction & multi-agent cursor swarm engine built for:
 *   - Suite A: Frontend UI embedding (full-page or scoped container), live review,
 *              layout diagnostics, and multi-agent streaming canvas.
 *   - Suite B: Deterministic 60fps headless video rendering (MP4, ProRes 4444 Alpha,
 *              WebM Alpha, Chroma Green, PNG Sequence) with OfflineAudioContext WAV export.
 *
 * Zero external runtime dependencies. Isolated inside Shadow DOM.
 * Default flagship visual identity: "dark-hive" (深色工蜂样式).
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.SwarmVisual = api;
})(typeof globalThis !== "undefined" ? globalThis : window, function () {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";
  const VERSION = "1.0.0";

  // ------------------------------------------------------------------ Themes

  const THEMES = {
    "dark-hive": {
      id: "dark-hive",
      label: "深色工蜂 (Dark Hive)",
      canvasBg: "#0B0D12",
      surfaceBg: "#131722",
      placeholderBg: "rgba(245, 158, 11, 0.08)",
      placeholderBorder: "rgba(251, 191, 36, 0.48)",
      gridColor: "rgba(245, 158, 11, 0.08)",
      rulerBg: "#0F131C",
      rulerBorder: "rgba(245, 158, 11, 0.22)",
      rulerText: "#8A94A8",
      rulerActive: "rgba(245, 158, 11, 0.22)",
      guideColor: "#F59E0B",
      guideGlow: "rgba(245, 158, 11, 0.45)",
      selectionColor: "#FBBF24",
      measureColor: "#FB923C",
      caretColor: "#FBBF24",
      penColor: "#F59E0B",
      hudBg: "rgba(13, 16, 24, 0.88)",
      hudBorder: "rgba(245, 158, 11, 0.28)",
      hudText: "#F3F4F6",
      hudMuted: "#94A3B8",
      accent: "#F59E0B",
      accentSoft: "rgba(245, 158, 11, 0.16)",
      pillBg: "rgba(11, 13, 18, 0.92)",
      pillText: "#F8FAFC",
      hexGrid: true,
      palette: [
        "#F59E0B", "#FBBF24", "#FB923C", "#38BDF8", "#34D399", "#A78BFA",
        "#FB7185", "#22D3EE", "#FACC15", "#4ADE80", "#C084FC", "#F97316",
      ],
    },
    "figma-light": {
      id: "figma-light",
      label: "协作浅色 (Collab Light)",
      canvasBg: "#F8FAFC",
      surfaceBg: "#FFFFFF",
      placeholderBg: "rgba(15, 23, 42, 0.06)",
      placeholderBorder: "rgba(13, 153, 255, 0.55)",
      gridColor: "rgba(15, 23, 42, 0.05)",
      rulerBg: "#FFFFFF",
      rulerBorder: "#E2E8F0",
      rulerText: "#64748B",
      rulerActive: "rgba(13, 153, 255, 0.14)",
      guideColor: "#F24822",
      guideGlow: "rgba(242, 72, 34, 0.28)",
      selectionColor: "#0D99FF",
      measureColor: "#F24822",
      caretColor: "#0D99FF",
      penColor: "#0D99FF",
      hudBg: "rgba(255, 255, 255, 0.92)",
      hudBorder: "rgba(15, 23, 42, 0.12)",
      hudText: "#0F172A",
      hudMuted: "#64748B",
      accent: "#0D99FF",
      accentSoft: "rgba(13, 153, 255, 0.12)",
      pillBg: "rgba(15, 23, 42, 0.92)",
      pillText: "#FFFFFF",
      hexGrid: false,
      palette: [
        "#0D99FF", "#9747FF", "#14AE5C", "#F24822", "#FF8A00", "#E8467C",
        "#00B5CE", "#FFC700", "#1ABCFE", "#0ACF83", "#A259FF", "#FF7262",
      ],
    },
    "cyber-cyan": {
      id: "cyber-cyan",
      label: "极客赛博 (Cyber Cyan)",
      canvasBg: "#050A12",
      surfaceBg: "#0B1320",
      placeholderBg: "rgba(56, 189, 248, 0.09)",
      placeholderBorder: "rgba(56, 189, 248, 0.52)",
      gridColor: "rgba(56, 189, 248, 0.07)",
      rulerBg: "#07101C",
      rulerBorder: "rgba(56, 189, 248, 0.24)",
      rulerText: "#64748B",
      rulerActive: "rgba(56, 189, 248, 0.2)",
      guideColor: "#22D3EE",
      guideGlow: "rgba(34, 211, 238, 0.45)",
      selectionColor: "#38BDF8",
      measureColor: "#F472B6",
      caretColor: "#22D3EE",
      penColor: "#38BDF8",
      hudBg: "rgba(7, 16, 28, 0.9)",
      hudBorder: "rgba(56, 189, 248, 0.3)",
      hudText: "#E2E8F0",
      hudMuted: "#7DD3FC",
      accent: "#38BDF8",
      accentSoft: "rgba(56, 189, 248, 0.16)",
      pillBg: "rgba(5, 10, 18, 0.92)",
      pillText: "#E0F2FE",
      hexGrid: true,
      palette: [
        "#38BDF8", "#22D3EE", "#818CF8", "#34D399", "#F472B6", "#FBBF24",
        "#60A5FA", "#2DD4BF", "#A78BFA", "#FB7185", "#4ADE80", "#E879F9",
      ],
    },
    "minimal-mono": {
      id: "minimal-mono",
      label: "极简暗灰 (Minimal Mono)",
      canvasBg: "#0E0E10",
      surfaceBg: "#18181B",
      placeholderBg: "rgba(255, 255, 255, 0.06)",
      placeholderBorder: "rgba(255, 255, 255, 0.36)",
      gridColor: "rgba(255, 255, 255, 0.05)",
      rulerBg: "#141417",
      rulerBorder: "rgba(255, 255, 255, 0.14)",
      rulerText: "#71717A",
      rulerActive: "rgba(255, 255, 255, 0.14)",
      guideColor: "#FAFAFA",
      guideGlow: "rgba(255, 255, 255, 0.3)",
      selectionColor: "#E4E4E7",
      measureColor: "#F59E0B",
      caretColor: "#FAFAFA",
      penColor: "#E4E4E7",
      hudBg: "rgba(20, 20, 23, 0.9)",
      hudBorder: "rgba(255, 255, 255, 0.16)",
      hudText: "#FAFAFA",
      hudMuted: "#A1A1AA",
      accent: "#FAFAFA",
      accentSoft: "rgba(255, 255, 255, 0.12)",
      pillBg: "rgba(14, 14, 16, 0.92)",
      pillText: "#FAFAFA",
      hexGrid: false,
      palette: [
        "#FAFAFA", "#E4E4E7", "#D4D4D8", "#F59E0B", "#A1A1AA", "#FBBF24",
        "#E5E7EB", "#CBD5E1", "#94A3B8", "#FDE047", "#D6D3D1", "#F8FAFC",
      ],
    },
  };

  // ------------------------------------------------------------------ Squads

  const SQUADS = {
    "bee-cn": [
      "工蜂·布局", "工蜂·视觉", "工蜂·排版", "工蜂·动效",
      "工蜂·连线", "工蜂·校准", "工蜂·组件", "工蜂·光影",
      "工蜂·栅格", "工蜂·构图", "工蜂·复刻", "工蜂·精修",
    ],
    "bee-en": [
      "Worker-01", "Worker-02", "Worker-03", "Worker-04",
      "Grid-Bee", "Type-Bee", "Shape-Bee", "Line-Bee",
      "Clone-Bee", "Light-Bee", "Snap-Bee", "Polish-Bee",
    ],
    "agent-cn": [
      "架构师", "视觉设计", "前端工程", "动效导演",
      "交互审查", "排版专家", "组件工匠", "色彩校准",
      "数据绑定", "无障碍检", "性能调优", "终稿验收",
    ],
    "agent-en": [
      "Architect", "Designer", "Frontend", "Motion",
      "Typographer", "Component", "Layout", "Colorist",
      "Vector", "Reviewer", "Polisher", "Director",
    ],
  };

  // ------------------------------------------------------------------ Utils

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const lerp = (a, b, t) => a + (b - a) * t;
  const easeInOutCubic = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
  const easeOutCubic = (t) => 1 - Math.pow(1 - t, 3);
  const round1 = (n) => Math.round(n * 10) / 10;

  // Deterministic PRNG (Mulberry32) so video renders are repeatable frame-for-frame
  function createRng(seed) {
    let s = (seed >>> 0) || 0x5f3759df;
    return function () {
      s += 0x6d2b79f5;
      let t = Math.imul(s ^ (s >>> 15), 1 | s);
      t ^= t + Math.imul(t ^ (t >>> 7), 61 | t);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function colorAlpha(cssColor) {
    if (!cssColor || cssColor === "transparent" || cssColor === "none") return 0;
    const slash = cssColor.match(/\/\s*([\d.]+%?)\s*\)/);
    if (slash) return slash[1].endsWith("%") ? parseFloat(slash[1]) / 100 : parseFloat(slash[1]);
    const rgba = cssColor.match(/^rgba?\(([^)]+)\)/);
    if (rgba) {
      const parts = rgba[1].split(",").map((p) => p.trim());
      return parts.length >= 4 ? parseFloat(parts[3]) : 1;
    }
    return 1;
  }

  function hasVisualBox(cs) {
    const bgAlpha = colorAlpha(cs.backgroundColor);
    const hasBgImg = cs.backgroundImage && cs.backgroundImage !== "none";
    const hasShadow = cs.boxShadow && cs.boxShadow !== "none";
    const hasBackdrop = (cs.backdropFilter && cs.backdropFilter !== "none") ||
      (cs.webkitBackdropFilter && cs.webkitBackdropFilter !== "none");
    const bw = [
      parseFloat(cs.borderTopWidth) || 0,
      parseFloat(cs.borderRightWidth) || 0,
      parseFloat(cs.borderBottomWidth) || 0,
      parseFloat(cs.borderLeftWidth) || 0,
    ];
    const bc = [cs.borderTopColor, cs.borderRightColor, cs.borderBottomColor, cs.borderLeftColor];
    const bs = [cs.borderTopStyle, cs.borderRightStyle, cs.borderBottomStyle, cs.borderLeftStyle];
    let visibleSides = 0;
    for (let i = 0; i < 4; i++) {
      if (bw[i] > 0.2 && bs[i] !== "none" && colorAlpha(bc[i]) > 0.02) visibleSides++;
    }
    return {
      isBox: bgAlpha > 0.02 || hasBgImg || hasShadow || hasBackdrop || visibleSides >= 2,
      singleSide: visibleSides === 1 ? bw.findIndex((w, i) => w > 0.2 && bs[i] !== "none" && colorAlpha(bc[i]) > 0.02) : -1,
      bw, bc, bs,
    };
  }

  function svgEl(tag, attrs) {
    const el = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
    }
    return el;
  }

  // ------------------------------------------------------------------ Cursor SVG Factory (Clean-Room Dark Worker-Bee Geometry)

  function buildCursorSVG(tool, color, accent) {
    if (tool === "crosshair") {
      return `<svg viewBox="0 0 24 24" width="22" height="22" fill="none">
        <line x1="12" y1="2" x2="12" y2="8.5" stroke="#0B0D12" stroke-width="3.2" stroke-linecap="round"/>
        <line x1="12" y1="15.5" x2="12" y2="22" stroke="#0B0D12" stroke-width="3.2" stroke-linecap="round"/>
        <line x1="2" y1="12" x2="8.5" y2="12" stroke="#0B0D12" stroke-width="3.2" stroke-linecap="round"/>
        <line x1="15.5" y1="12" x2="22" y2="12" stroke="#0B0D12" stroke-width="3.2" stroke-linecap="round"/>
        <line x1="12" y1="2" x2="12" y2="8.5" stroke="${color}" stroke-width="1.6" stroke-linecap="round"/>
        <line x1="12" y1="15.5" x2="12" y2="22" stroke="${color}" stroke-width="1.6" stroke-linecap="round"/>
        <line x1="2" y1="12" x2="8.5" y2="12" stroke="${color}" stroke-width="1.6" stroke-linecap="round"/>
        <line x1="15.5" y1="12" x2="22" y2="12" stroke="${color}" stroke-width="1.6" stroke-linecap="round"/>
        <polygon points="12,9.2 14.4,10.6 14.4,13.4 12,14.8 9.6,13.4 9.6,10.6" fill="${accent || color}" stroke="#0B0D12" stroke-width="1"/>
      </svg>`;
    }
    if (tool === "ibeam") {
      return `<svg viewBox="0 0 20 24" width="18" height="22" fill="none">
        <path d="M6 3h8M6 21h8M10 3v18" stroke="#0B0D12" stroke-width="3.6" stroke-linecap="round"/>
        <path d="M6 3h8M6 21h8M10 3v18" stroke="${color}" stroke-width="1.8" stroke-linecap="round"/>
      </svg>`;
    }
    if (tool === "pen") {
      return `<svg viewBox="0 0 24 24" width="22" height="22" fill="none">
        <path d="M3 3l7.2 17.2 2.9-5.6 5.6-2.9L3 3z" fill="${color}" stroke="#0B0D12" stroke-width="1.8" stroke-linejoin="round"/>
        <circle cx="11.5" cy="11.5" r="2" fill="#0B0D12"/>
        <path d="M13.8 13.8l5.5 5.5" stroke="${accent || color}" stroke-width="2" stroke-linecap="round"/>
      </svg>`;
    }
    if (tool === "clone") {
      return `<svg viewBox="0 0 28 28" width="24" height="24" fill="none">
        <path d="M3.5 2.5L17.5 11.2L11.4 13.1L8.8 19.2L3.5 2.5Z" fill="${color}" stroke="#0B0D12" stroke-width="1.8" stroke-linejoin="round"/>
        <polygon points="20,14 25.2,17 25.2,23 20,26 14.8,23 14.8,17" fill="#0B0D12" stroke="${color}" stroke-width="1.4"/>
        <path d="M20 17.2v5.6M17.2 20h5.6" stroke="${color}" stroke-width="1.6" stroke-linecap="round"/>
      </svg>`;
    }
    // Default Worker-Bee Geometric Dart with Hex Wing Accent
    return `<svg viewBox="0 0 24 24" width="22" height="22" fill="none">
      <path d="M3.2 2.4L19.6 10.6L12.6 12.8L9.6 19.8L3.2 2.4Z" fill="${color}" stroke="#0B0D12" stroke-width="1.8" stroke-linejoin="round"/>
      <polygon points="10.2,9.2 12.2,8.1 14.2,9.2 14.2,11.4 12.2,12.5 10.2,11.4" fill="#0B0D12" opacity="0.45"/>
    </svg>`;
  }

  // ------------------------------------------------------------------ Procedural Sound Engine (Web Audio + Offline WAV Export)

  // Warm E-major pentatonic MIDI notes spanning bass to crystalline upper register
  const PENTA_MIDI = [52, 56, 59, 61, 64, 68, 71, 73, 76, 80, 83, 85, 88];
  const midiToHz = (m) => 440 * Math.pow(2, (m - 69) / 12);

  class SoundEngine {
    constructor(opts = {}) {
      this.enabled = opts.enabled !== false;
      this.ctx = null;
      this.offline = false;
      this.bpm = opts.bpm || 108;
      this.log = [];
      this.recordLog = opts.recordLog !== false;
      this.simTimeProvider = opts.simTimeProvider || null;
      this._lastSlot = new Map();
      this._voiceCount = 0;
    }

    init(audioCtx) {
      if (this.ctx) return true;
      try {
        const Ctx = audioCtx ? null : (window.AudioContext || window.webkitAudioContext);
        this.ctx = audioCtx || (Ctx ? new Ctx({ latencyHint: "interactive" }) : null);
      } catch (_) {
        return false;
      }
      if (!this.ctx) return false;
      this.offline = Boolean(audioCtx);

      const ctx = this.ctx;
      const out = ctx.createGain();
      out.gain.value = this.enabled ? 0.92 : 0;

      const comp = ctx.createDynamicsCompressor();
      comp.threshold.value = -16;
      comp.knee.value = 14;
      comp.ratio.value = 4.5;
      comp.attack.value = 0.004;
      comp.release.value = 0.24;

      const master = ctx.createGain();
      master.gain.value = 0.88;
      master.connect(comp);
      comp.connect(out);
      out.connect(ctx.destination);

      // Synthetic studio room impulse response (seeded deterministic noise)
      const verb = ctx.createConvolver();
      verb.buffer = this._makeImpulse(2.1, 2.8);
      const wet = ctx.createGain();
      wet.gain.value = 0.34;
      verb.connect(wet);
      wet.connect(master);

      this.out = out;
      this.master = master;
      this.verb = verb;
      this.noiseBuf = this._makeNoise(0.8);
      this.t0 = this.offline ? 0 : ctx.currentTime;
      return true;
    }

    _makeImpulse(secs, decay) {
      const sr = this.ctx.sampleRate;
      const len = Math.floor(sr * secs);
      const buf = this.ctx.createBuffer(2, len, sr);
      const rng = createRng(1337);
      for (let ch = 0; ch < 2; ch++) {
        const data = buf.getChannelData(ch);
        let lp = 0;
        for (let i = 0; i < len; i++) {
          const k = i / len;
          const alpha = 0.5 - 0.38 * k;
          lp += alpha * (rng() * 2 - 1 - lp);
          const env = Math.pow(1 - k, decay) * (i < sr * 0.01 ? i / (sr * 0.01) : 1);
          data[i] = lp * env;
        }
      }
      return buf;
    }

    _makeNoise(secs) {
      const sr = this.ctx.sampleRate;
      const len = Math.floor(sr * secs);
      const buf = this.ctx.createBuffer(1, len, sr);
      const data = buf.getChannelData(0);
      const rng = createRng(9001);
      for (let i = 0; i < len; i++) data[i] = rng() * 2 - 1;
      return buf;
    }

    setEnabled(on) {
      this.enabled = Boolean(on);
      if (this.ctx && this.out && !this.offline) {
        const now = this.ctx.currentTime;
        this.out.gain.cancelScheduledValues(now);
        this.out.gain.setTargetAtTime(this.enabled ? 0.92 : 0, now, 0.04);
        if (this.enabled && this.ctx.state === "suspended") {
          this.ctx.resume().catch(() => {});
        }
      }
    }

    resume() {
      if (this.ctx && !this.offline && this.ctx.state === "suspended") {
        this.ctx.resume().catch(() => {});
      }
    }

    get blocked() {
      return !this.offline && Boolean(this.ctx) && this.ctx.state !== "running";
    }

    _eventTime(explicitT) {
      if (typeof explicitT === "number") return explicitT;
      if (this.simTimeProvider) return this.simTimeProvider();
      return this.ctx ? this.ctx.currentTime : 0;
    }

    _record(type, payload, explicitT) {
      if (this.recordLog && !this.offline) {
        this.log.push({ t: round1(this._eventTime(explicitT) * 1000) / 1000, type, ...payload });
      }
    }

    _canPlayLive() {
      return this.enabled && Boolean(this.ctx) && (this.offline || this.ctx.state === "running");
    }

    _bus(when, pan, wetAmt) {
      const g = this.ctx.createGain();
      const p = this.ctx.createStereoPanner();
      p.pan.setValueAtTime(clamp(pan || 0, -0.85, 0.85), when);
      g.connect(p);
      p.connect(this.master);
      if (wetAmt > 0 && this.verb) {
        const s = this.ctx.createGain();
        s.gain.value = wetAmt;
        p.connect(s);
        s.connect(this.verb);
      }
      return g;
    }

    _when(explicitT) {
      if (this.offline) return Math.max(0.005, explicitT || 0);
      return this.ctx.currentTime + 0.008;
    }

    intro(explicitT) {
      this._record("intro", {}, explicitT);
      if (!this._canPlayLive()) return;
      const t = this._when(explicitT);
      const bus = this._bus(t, 0, 0.65);
      // Warm hive shimmer swell
      [52, 59, 64, 68].forEach((m, idx) => {
        const osc = this.ctx.createOscillator();
        const g = this.ctx.createGain();
        osc.type = idx % 2 === 0 ? "triangle" : "sine";
        osc.frequency.setValueAtTime(midiToHz(m), t + idx * 0.06);
        g.gain.setValueAtTime(0.0001, t + idx * 0.06);
        g.gain.linearRampToValueAtTime(0.065, t + idx * 0.06 + 0.25);
        g.gain.exponentialRampToValueAtTime(0.0001, t + idx * 0.06 + 1.15);
        osc.connect(g);
        g.connect(bus);
        osc.start(t + idx * 0.06);
        osc.stop(t + idx * 0.06 + 1.2);
      });
    }

    key(pan = 0, isSpace = false, explicitT) {
      this._record("key", { pan: round1(pan), isSpace: Boolean(isSpace) }, explicitT);
      if (!this._canPlayLive()) return;
      const t = this._when(explicitT);
      const bus = this._bus(t, pan, 0.06);

      // Sharp tactile switch click
      const src = this.ctx.createBufferSource();
      src.buffer = this.noiseBuf;
      const bp = this.ctx.createBiquadFilter();
      bp.type = "bandpass";
      bp.frequency.setValueAtTime(isSpace ? 1500 : 2800 + (Math.abs(pan) * 500), t);
      bp.Q.value = 2.4;
      const ng = this.ctx.createGain();
      ng.gain.setValueAtTime(isSpace ? 0.14 : 0.09, t);
      ng.gain.exponentialRampToValueAtTime(0.0001, t + 0.018);
      src.connect(bp);
      bp.connect(ng);
      ng.connect(bus);
      src.start(t, (Math.abs(pan) * 0.2) % 0.5, 0.025);

      // Short woody thock body
      const osc = this.ctx.createOscillator();
      const og = this.ctx.createGain();
      osc.type = "triangle";
      osc.frequency.setValueAtTime(isSpace ? 145 : 225, t);
      osc.frequency.exponentialRampToValueAtTime(isSpace ? 68 : 95, t + 0.032);
      og.gain.setValueAtTime(isSpace ? 0.14 : 0.075, t);
      og.gain.exponentialRampToValueAtTime(0.0001, t + 0.036);
      osc.connect(og);
      og.connect(bus);
      osc.start(t);
      osc.stop(t + 0.04);
    }

    click(pan = 0, down = true, explicitT) {
      this._record("click", { pan: round1(pan), down: Boolean(down) }, explicitT);
      if (!this._canPlayLive()) return;
      const t = this._when(explicitT);
      const bus = this._bus(t, pan, 0.05);
      const src = this.ctx.createBufferSource();
      src.buffer = this.noiseBuf;
      const hp = this.ctx.createBiquadFilter();
      hp.type = "bandpass";
      hp.frequency.value = down ? 2200 : 3400;
      hp.Q.value = 3.0;
      const g = this.ctx.createGain();
      g.gain.setValueAtTime(down ? 0.09 : 0.06, t);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.014);
      src.connect(hp);
      hp.connect(g);
      g.connect(bus);
      src.start(t, 0.1, 0.02);
    }

    snap(pan = 0, explicitT) {
      this._record("snap", { pan: round1(pan) }, explicitT);
      if (!this._canPlayLive()) return;
      const t = this._when(explicitT);
      const bus = this._bus(t, pan, 0.22);
      const osc = this.ctx.createOscillator();
      const g = this.ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(1760, t);
      osc.frequency.exponentialRampToValueAtTime(2637, t + 0.045);
      g.gain.setValueAtTime(0.06, t);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.075);
      osc.connect(g);
      g.connect(bus);
      osc.start(t);
      osc.stop(t + 0.08);
    }

    note(pan = 0, areaNorm = 0.2, xNorm = 0.5, explicitT) {
      this._record("note", { pan: round1(pan), areaNorm: round1(areaNorm), xNorm: round1(xNorm) }, explicitT);
      if (!this._canPlayLive()) return;
      const baseT = this._when(explicitT);
      // Quantize softly to 16th-note pulse so multiple workers harmonize
      const step = 60 / this.bpm / 4;
      const slotIdx = Math.ceil(baseT / step);
      const slotKey = String(slotIdx);
      const prevCount = this._lastSlot.get(slotKey) || 0;
      if (prevCount >= 2) return;
      this._lastSlot.set(slotKey, prevCount + 1);
      if (this._lastSlot.size > 48) {
        const first = this._lastSlot.keys().next().value;
        this._lastSlot.delete(first);
      }
      const t = this.offline ? baseT : Math.max(baseT, slotIdx * step);

      // Large boxes -> lower warm registers; small badges -> higher crystalline notes; rises left -> right
      const sizeScore = 1 - clamp(areaNorm, 0, 1);
      const idx = clamp(
        Math.round((sizeScore * 0.65 + clamp(xNorm, 0, 1) * 0.35) * (PENTA_MIDI.length - 1)),
        0,
        PENTA_MIDI.length - 1
      );
      const freq = midiToHz(PENTA_MIDI[idx]);
      const bus = this._bus(t, pan, 0.48);

      // Glass-marimba voice: fundamental sine + soft 2nd harmonic
      const osc1 = this.ctx.createOscillator();
      const osc2 = this.ctx.createOscillator();
      const g1 = this.ctx.createGain();
      const g2 = this.ctx.createGain();
      osc1.type = "sine";
      osc2.type = "triangle";
      osc1.frequency.setValueAtTime(freq, t);
      osc2.frequency.setValueAtTime(freq * 2, t);

      g1.gain.setValueAtTime(0.0001, t);
      g1.gain.linearRampToValueAtTime(0.075, t + 0.008);
      g1.gain.exponentialRampToValueAtTime(0.0001, t + 0.65);

      g2.gain.setValueAtTime(0.0001, t);
      g2.gain.linearRampToValueAtTime(0.022, t + 0.005);
      g2.gain.exponentialRampToValueAtTime(0.0001, t + 0.18);

      osc1.connect(g1);
      osc2.connect(g2);
      g1.connect(bus);
      g2.connect(bus);
      osc1.start(t);
      osc2.start(t);
      osc1.stop(t + 0.7);
      osc2.stop(t + 0.22);
    }

    finale(explicitT) {
      this._record("finale", {}, explicitT);
      if (!this._canPlayLive()) return;
      const t = this._when(explicitT);
      const bus = this._bus(t, 0, 0.72);
      [52, 59, 64, 68, 76].forEach((m, i) => {
        const osc = this.ctx.createOscillator();
        const g = this.ctx.createGain();
        const onset = t + i * 0.055;
        osc.type = "sine";
        osc.frequency.setValueAtTime(midiToHz(m), onset);
        g.gain.setValueAtTime(0.0001, onset);
        g.gain.linearRampToValueAtTime(0.07, onset + 0.03);
        g.gain.exponentialRampToValueAtTime(0.0001, onset + 1.8);
        osc.connect(g);
        g.connect(bus);
        osc.start(onset);
        osc.stop(onset + 1.9);
      });
    }

    close() {
      if (this.ctx && !this.offline && this.ctx.close) {
        this.ctx.close().catch(() => {});
      }
      this.ctx = null;
    }

    /**
     * Render recorded sfxLog deterministically via OfflineAudioContext into 16-bit Stereo WAV Uint8Array.
     */
    static async renderOfflineWav(events, durationSec, sampleRate = 48000) {
      const totalSecs = Math.max(1, durationSec + 1.5);
      const frames = Math.ceil(totalSecs * sampleRate);
      const OfflineCtx = window.OfflineAudioContext || window.webkitOfflineAudioContext;
      const offlineCtx = new OfflineCtx(2, frames, sampleRate);
      const sfx = new SoundEngine({ enabled: true, recordLog: false });
      sfx.init(offlineCtx);

      for (const ev of events || []) {
        const t = Math.max(0.005, Number(ev.t) || 0);
        if (ev.type === "intro") sfx.intro(t);
        else if (ev.type === "key") sfx.key(ev.pan, ev.isSpace, t);
        else if (ev.type === "click") sfx.click(ev.pan, ev.down, t);
        else if (ev.type === "snap") sfx.snap(ev.pan, t);
        else if (ev.type === "note") sfx.note(ev.pan, ev.areaNorm, ev.xNorm, t);
        else if (ev.type === "finale") sfx.finale(t);
      }

      const audioBuffer = await offlineCtx.startRendering();
      return encodeWav16(audioBuffer);
    }
  }

  function encodeWav16(buffer) {
    const numCh = buffer.numberOfChannels;
    const sampleRate = buffer.sampleRate;
    const length = buffer.length;
    const bytesPerSample = 2;
    const dataBytes = length * numCh * bytesPerSample;
    const out = new ArrayBuffer(44 + dataBytes);
    const view = new DataView(out);

    const writeStr = (off, str) => {
      for (let i = 0; i < str.length; i++) view.setUint8(off + i, str.charCodeAt(i));
    };
    writeStr(0, "RIFF");
    view.setUint32(4, 36 + dataBytes, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true); // PCM
    view.setUint16(22, numCh, true);
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, sampleRate * numCh * bytesPerSample, true);
    view.setUint16(32, numCh * bytesPerSample, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, dataBytes, true);

    const channels = [];
    for (let c = 0; c < numCh; c++) channels.push(buffer.getChannelData(c));
    let offset = 44;
    for (let i = 0; i < length; i++) {
      for (let c = 0; c < numCh; c++) {
        const s = clamp(channels[c][i], -1, 1);
        view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
        offset += 2;
      }
    }
    return new Uint8Array(out);
  }

  // ------------------------------------------------------------------ DOM Scanner -> Blueprint Compiler

  function scanDOM(container, opts = {}) {
    const isFullPage = !container || container === document.body || container === document.documentElement;
    const rootEl = isFullPage ? document.body : container;
    const rootRect = isFullPage
      ? { left: -window.scrollX, top: -window.scrollY, width: Math.max(document.documentElement.scrollWidth, window.innerWidth), height: Math.max(document.documentElement.scrollHeight, window.innerHeight) }
      : rootEl.getBoundingClientRect();

    const originX = isFullPage ? 0 : rootRect.left;
    const originY = isFullPage ? 0 : rootRect.top;
    const worldW = isFullPage ? Math.max(document.documentElement.clientWidth, window.innerWidth) : rootRect.width;
    const worldH = isFullPage ? Math.min(opts.maxHeight || 24000, Math.max(document.documentElement.scrollHeight, window.innerHeight)) : rootRect.height;
    const maxItems = opts.maxItems || 1200;
    const skipBackdrop = opts.background === "transparent" || opts.background === "chroma-green";

    const pageBg = getComputedStyle(rootEl).backgroundColor;
    const detectedBg = colorAlpha(pageBg) > 0.05 ? pageBg : getComputedStyle(document.documentElement).backgroundColor;

    const tasks = [];
    const elToBoxTaskId = new WeakMap();
    const siblingGroups = new Map();
    let seq = 0;

    const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "META", "LINK", "HEAD", "BR", "OPTION", "TEMPLATE"]);

    function toLocal(rect) {
      return {
        x: round1(rect.left + (isFullPage ? window.scrollX : 0) - originX),
        y: round1(rect.top + (isFullPage ? window.scrollY : 0) - originY),
        w: round1(rect.width),
        h: round1(rect.height),
      };
    }

    function findParentTask(el) {
      let p = el.parentElement;
      while (p && p !== rootEl.parentElement) {
        if (elToBoxTaskId.has(p)) return elToBoxTaskId.get(p);
        p = p.parentElement;
      }
      return null;
    }

    function isDirectTextLeaf(el) {
      if (el.children.length === 0) return Boolean((el.textContent || "").trim());
      // Inline-only children (strong, em, a, code, b, i) without distinct visual boxes/colors
      const inlineTags = new Set(["SPAN", "STRONG", "B", "EM", "I", "U", "CODE", "MARK", "A", "SMALL", "SUB", "SUP"]);
      const parentCs = getComputedStyle(el);
      let hasText = false;
      for (const n of el.childNodes) {
        if (n.nodeType === 3 && n.textContent.trim()) hasText = true;
        else if (n.nodeType === 1) {
          if (!inlineTags.has(n.tagName)) return false;
          const childCs = getComputedStyle(n);
          if (hasVisualBox(childCs).isBox) return false;
          if (childCs.color !== parentCs.color || childCs.fontSize !== parentCs.fontSize) return false;
          if ((n.textContent || "").trim()) hasText = true;
        }
      }
      return hasText;
    }

    function walk(el, depth) {
      if (!el || tasks.length >= maxItems) return;
      if (el.nodeType !== 1 || SKIP_TAGS.has(el.tagName)) return;
      if (el.hasAttribute("data-swarm-ignore") || el.classList.contains("swarm-visual-host")) return;

      const cs = getComputedStyle(el);
      if (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity) < 0.02) return;

      const rect = el.getBoundingClientRect();
      if (rect.width < 2 && rect.height < 2) return;

      const box = toLocal(rect);
      if (box.y > worldH + 60 || box.y + box.h < -60) return;

      const parentTaskId = findParentTask(el);
      const tag = el.tagName.toUpperCase();

      // 1. Media, Live Dynamic 3D Canvas & Live Video elements: IMG, SVG, CANVAS, VIDEO
      if (tag === "IMG" || tag === "SVG" || tag === "CANVAS" || tag === "VIDEO") {
        if (box.w >= 6 && box.h >= 6) {
          if (tag === "CANVAS" && (el.hasAttribute("data-swarm-3d") || el.hasAttribute("data-swarm-live"))) {
            const id = `t_${++seq}`;
            tasks.push({
              id,
              kind: "live3d",
              ...box,
              parentId: parentTaskId,
              depth,
              borderRadius: cs.borderRadius,
              opacity: parseFloat(cs.opacity) || 1,
              sourceCanvas: el,
              scene3dId: el.getAttribute("data-swarm-3d-id") || "",
              presetLabel: (el.getAttribute("data-swarm-3d") || "3D SCENE").toUpperCase(),
              isBackdrop3d: box.w >= worldW * 0.65 && box.h >= 360,
            });
            return;
          }
          if (tag === "VIDEO" && (el.hasAttribute("data-swarm-live") || el.hasAttribute("data-swarm-video"))) {
            const id = `t_${++seq}`;
            tasks.push({
              id,
              kind: "livevideo",
              ...box,
              parentId: parentTaskId,
              depth,
              borderRadius: cs.borderRadius,
              objectFit: cs.objectFit || "cover",
              opacity: parseFloat(cs.opacity) || 1,
              sourceVideo: el,
              presetLabel: (el.getAttribute("data-swarm-video") || "AI 3D VIDEO").toUpperCase(),
              isBackdrop3d: box.w >= worldW * 0.65 && box.h >= 360,
            });
            return;
          }
          let payload = { mediaType: tag.toLowerCase() };
          if (tag === "IMG") payload.src = el.currentSrc || el.src || "";
          else if (tag === "SVG") payload.svgHtml = el.outerHTML;
          else if (tag === "CANVAS") {
            try { payload.src = el.toDataURL("image/png"); } catch (_) { payload.placeholder = true; }
          } else {
            payload.placeholder = true;
          }
          const id = `t_${++seq}`;
          tasks.push({
            id,
            kind: "media",
            ...box,
            parentId: parentTaskId,
            depth,
            borderRadius: cs.borderRadius,
            objectFit: cs.objectFit || "cover",
            opacity: parseFloat(cs.opacity) || 1,
            ...payload,
          });
        }
        return;
      }

      // 2. Horizontal rules & thin 1-2px hairline divider bars
      const isThinHLine = box.h <= 2.5 && box.w >= 24 && colorAlpha(cs.backgroundColor) > 0.04;
      const isThinVLine = box.w <= 2.5 && box.h >= 24 && colorAlpha(cs.backgroundColor) > 0.04;
      if (tag === "HR" || isThinHLine || isThinVLine) {
        const id = `t_${++seq}`;
        const op = parseFloat(cs.opacity);
        const rawStroke = colorAlpha(cs.borderTopColor) > 0.05 ? cs.borderTopColor : (colorAlpha(cs.backgroundColor) > 0.05 ? cs.backgroundColor : "rgba(44,45,50,0.2)");
        const coords = isThinVLine
          ? { x1: round1(box.x + box.w / 2), y1: box.y, x2: round1(box.x + box.w / 2), y2: round1(box.y + box.h) }
          : { x1: box.x, y1: round1(box.y + box.h / 2), x2: round1(box.x + box.w), y2: round1(box.y + box.h / 2) };
        tasks.push({
          id,
          kind: "line",
          ...coords,
          x: box.x,
          y: box.y,
          w: Math.max(1, box.w),
          h: Math.max(1, box.h),
          stroke: rawStroke,
          strokeWidth: Math.max(1, isThinVLine ? box.w : (parseFloat(cs.borderTopWidth) || box.h || 1)),
          opacity: Number.isFinite(op) ? op : 1,
          parentId: parentTaskId,
          depth,
        });
        return;
      }

      // 3. Visual Box / Single-Side Line
      const vis = hasVisualBox(cs);
      const isRootCanvasCover = el === rootEl && box.w >= worldW * 0.92 && box.h >= worldH * 0.92;
      if (vis.isBox && !isRootCanvasCover && el !== document.body) {
        const id = `t_${++seq}`;
        const task = {
          id,
          kind: "rect",
          ...box,
          parentId: parentTaskId,
          depth,
          style: {
            backgroundColor: cs.backgroundColor,
            backgroundImage: cs.backgroundImage,
            backgroundSize: cs.backgroundSize,
            backgroundPosition: cs.backgroundPosition,
            borderTop: cs.borderTop,
            borderRight: cs.borderRight,
            borderBottom: cs.borderBottom,
            borderLeft: cs.borderLeft,
            borderRadius: cs.borderRadius,
            boxShadow: cs.boxShadow,
            backdropFilter: cs.backdropFilter || cs.webkitBackdropFilter || "none",
            opacity: cs.opacity,
          },
        };
        tasks.push(task);
        elToBoxTaskId.set(el, id);

        // Register for repeated-component sibling detection
        if (el.parentElement && box.w >= 48 && box.h >= 24 && box.w < worldW * 0.85) {
          const sig = `${tag}|${Math.round(box.w / 18)}|${Math.round(box.h / 18)}|${el.className ? String(el.className).split(/\s+/).slice(0, 2).join(".") : ""}`;
          let byParent = siblingGroups.get(el.parentElement);
          if (!byParent) {
            byParent = new Map();
            siblingGroups.set(el.parentElement, byParent);
          }
          let arr = byParent.get(sig);
          if (!arr) {
            arr = [];
            byParent.set(sig, arr);
          }
          arr.push(task);
        }
      } else if (vis.singleSide >= 0 && (box.w >= 12 || box.h >= 12)) {
        const s = vis.singleSide; // 0:T 1:R 2:B 3:L
        const id = `t_${++seq}`;
        const coords =
          s === 0 ? { x1: box.x, y1: box.y, x2: box.x + box.w, y2: box.y } :
          s === 2 ? { x1: box.x, y1: box.y + box.h, x2: box.x + box.w, y2: box.y + box.h } :
          s === 1 ? { x1: box.x + box.w, y1: box.y, x2: box.x + box.w, y2: box.y + box.h } :
                    { x1: box.x, y1: box.y, x2: box.x, y2: box.y + box.h };
        tasks.push({
          id,
          kind: "line",
          ...coords,
          x: box.x,
          y: box.y,
          w: box.w,
          h: box.h,
          stroke: vis.bc[s],
          strokeWidth: Math.max(1, vis.bw[s]),
          parentId: parentTaskId,
          depth,
        });
      }

      // 3.5 Form Input / Textarea placeholder & text capture
      if (tag === "INPUT" || tag === "TEXTAREA") {
        const inputType = (el.getAttribute("type") || "text").toLowerCase();
        if (inputType !== "checkbox" && inputType !== "radio" && inputType !== "hidden") {
          const val = (el.value || "").trim();
          const ph = (el.getAttribute("placeholder") || "").trim();
          const displayStr = val || ph;
          if (displayStr) {
            const id = `t_${++seq}`;
            const fontSize = parseFloat(cs.fontSize) || 15;
            tasks.push({
              id,
              kind: "text",
              ...box,
              parentId: elToBoxTaskId.get(el) || parentTaskId,
              depth: depth + 1,
              text: displayStr,
              fontSize,
              style: {
                fontFamily: cs.fontFamily,
                fontSize: cs.fontSize,
                fontWeight: cs.fontWeight,
                lineHeight: cs.lineHeight,
                letterSpacing: cs.letterSpacing,
                color: cs.color,
                opacity: val ? "1" : "0.24",
                paddingTop: cs.paddingTop,
                paddingRight: cs.paddingRight,
                paddingBottom: cs.paddingBottom,
                paddingLeft: cs.paddingLeft,
                display: "flex",
                alignItems: "center",
              },
            });
          }
        }
        return;
      }

      // 4. Text Leaf Block
      if (isDirectTextLeaf(el)) {
        const rawText = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
        if (rawText) {
          const id = `t_${++seq}`;
          const fontSize = parseFloat(cs.fontSize) || 14;
          tasks.push({
            id,
            kind: "text",
            ...box,
            parentId: elToBoxTaskId.get(el) || parentTaskId,
            depth: depth + 1,
            text: rawText,
            fontSize,
            style: {
              fontFamily: cs.fontFamily,
              fontSize: cs.fontSize,
              fontWeight: cs.fontWeight,
              fontStyle: cs.fontStyle,
              lineHeight: cs.lineHeight,
              letterSpacing: cs.letterSpacing,
              color: cs.color,
              textAlign: cs.textAlign,
              textTransform: cs.textTransform,
              textDecoration: cs.textDecorationLine && cs.textDecorationLine !== "none" ? cs.textDecoration : "none",
              paddingTop: cs.paddingTop,
              paddingRight: cs.paddingRight,
              paddingBottom: cs.paddingBottom,
              paddingLeft: cs.paddingLeft,
              display: cs.display === "inline" ? "block" : cs.display,
              alignItems: cs.alignItems,
              justifyContent: cs.justifyContent,
            },
          });
        }
        return;
      }

      for (const child of el.children) walk(child, depth + 1);
    }

    walk(rootEl, 0);

    // 5. Mark repeated sibling groups (Master + Duplicate)
    let masterCount = 0;
    let duplicateCount = 0;
    for (const sigMap of siblingGroups.values()) {
      for (const group of sigMap.values()) {
        if (group.length < 2) continue;
        const master = group[0];
        master.isMaster = true;
        masterCount++;
        for (let i = 1; i < group.length; i++) {
          const dup = group[i];
          dup.duplicateOf = master.id;
          dup.masterBox = { x: master.x, y: master.y, w: master.w, h: master.h };
          duplicateCount++;
        }
      }
    }

    // 6. Cluster vertical alignment guides (left edges shared by >= 3 elements)
    const xBuckets = new Map();
    for (const t of tasks) {
      if (t.x < 4 || t.w < 20) continue;
      const key = Math.round(t.x / 3) * 3;
      const arr = xBuckets.get(key) || [];
      arr.push(t);
      xBuckets.set(key, arr);
    }
    const guides = [];
    for (const [pos, arr] of xBuckets.entries()) {
      if (arr.length >= 3) {
        guides.push({ axis: "v", pos, count: arr.length });
      }
    }
    guides.sort((a, b) => b.count - a.count);
    const topGuides = guides.slice(0, 5);

    // Order tasks top-down, parents naturally precede children
    tasks.sort((a, b) => {
      if (Math.abs(a.y - b.y) > 28) return a.y - b.y;
      if (a.depth !== b.depth) return a.depth - b.depth;
      return a.x - b.x;
    });

    return {
      version: VERSION,
      mode: isFullPage ? "page" : "container",
      width: Math.round(worldW),
      height: Math.round(worldH),
      detectedBg: colorAlpha(detectedBg) > 0.05 ? detectedBg : null,
      guides: topGuides,
      tasks,
      stats: {
        totalTasks: tasks.length,
        rects: tasks.filter((t) => t.kind === "rect").length,
        texts: tasks.filter((t) => t.kind === "text").length,
        lines: tasks.filter((t) => t.kind === "line").length,
        medias: tasks.filter((t) => t.kind === "media").length,
        masters: masterCount,
        duplicates: duplicateCount,
        guides: topGuides.length,
      },
    };
  }

  // ------------------------------------------------------------------ Shadow DOM Styles

  function buildStyles(theme, isScoped, bgCss) {
    const hexPattern = theme.hexGrid
      ? `background-image:
          radial-gradient(circle at 1px 1px, ${theme.gridColor} 1.1px, transparent 0),
          linear-gradient(30deg, transparent 49.4%, ${theme.gridColor} 49.6%, ${theme.gridColor} 50.4%, transparent 50.6%),
          linear-gradient(150deg, transparent 49.4%, ${theme.gridColor} 49.6%, ${theme.gridColor} 50.4%, transparent 50.6%);
         background-size: 28px 28px, 56px 96px, 56px 96px;`
      : "";

    return `
      :host {
        all: initial;
        position: ${isScoped ? "absolute" : "fixed"};
        inset: 0;
        z-index: 2147483640;
        pointer-events: auto;
        border-radius: inherit;
        font-family: "Inter", "Segoe UI", system-ui, -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
        color: ${theme.hudText};
        overflow: hidden;
        transition: opacity 0.45s cubic-bezier(0.22, 1, 0.36, 1);
      }
      * { box-sizing: border-box; }
      .stage {
        position: absolute;
        inset: 0;
        overflow: hidden;
        background: ${bgCss};
        ${bgCss === "transparent" || bgCss === "#00FF00" ? "" : hexPattern}
      }
      .world {
        position: absolute;
        left: 0;
        top: 0;
        transform-origin: 0 0;
        will-change: transform;
      }
      .items-layer, .overlay-layer, .diag-layer {
        position: absolute;
        inset: 0;
        pointer-events: none;
      }
      .cursors-layer {
        position: fixed;
        inset: 0;
        pointer-events: none;
        z-index: 30;
      }
      :host(.scoped) .cursors-layer {
        position: absolute;
      }

      /* Intro Hive Core */
      .intro-core {
        position: absolute;
        left: 50%;
        top: 50%;
        transform: translate(-50%, -50%) scale(0.88);
        opacity: 0;
        pointer-events: none;
        display: flex;
        flex-direction: column;
        align-items: center;
        gap: 10px;
        transition: opacity 0.4s ease, transform 0.5s cubic-bezier(0.22, 1, 0.36, 1);
        z-index: 15;
      }
      .intro-core.visible {
        opacity: 1;
        transform: translate(-50%, -50%) scale(1);
      }
      .intro-core.gone {
        opacity: 0;
        transform: translate(-50%, -50%) scale(1.15);
      }
      .hive-emblem {
        width: 58px;
        height: 58px;
        display: grid;
        place-items: center;
        filter: drop-shadow(0 0 18px ${theme.guideGlow});
        animation: hivePulse 1.8s ease-in-out infinite;
      }
      .intro-label {
        font-size: 12px;
        letter-spacing: 0.14em;
        text-transform: uppercase;
        color: ${theme.accent};
        background: ${theme.hudBg};
        border: 1px solid ${theme.hudBorder};
        padding: 4px 12px;
        border-radius: 999px;
        font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      }
      @keyframes hivePulse {
        0%, 100% { transform: scale(1); opacity: 0.92; }
        50% { transform: scale(1.07); opacity: 1; }
      }

      /* Rulers */
      .ruler-top, .ruler-left, .ruler-corner {
        position: absolute;
        z-index: 22;
        background: ${theme.rulerBg};
        pointer-events: none;
        transition: transform 0.35s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.3s ease;
      }
      .ruler-corner {
        left: 0; top: 0; width: 22px; height: 22px;
        border-right: 1px solid ${theme.rulerBorder};
        border-bottom: 1px solid ${theme.rulerBorder};
        display: grid; place-items: center;
      }
      .ruler-top {
        left: 22px; top: 0; width: calc(100% - 22px); height: 22px;
        border-bottom: 1px solid ${theme.rulerBorder};
      }
      .ruler-left {
        left: 0; top: 22px; width: 22px; height: calc(100% - 22px);
        border-right: 1px solid ${theme.rulerBorder};
      }
      .rulers-hidden .ruler-top,
      .rulers-hidden .ruler-left,
      .rulers-hidden .ruler-corner {
        opacity: 0;
      }

      /* Rendered Items */
      .item-rect, .item-text, .item-media {
        position: absolute;
        overflow: visible;
        z-index: 2;
      }
      .item-live3d {
        position: absolute;
        overflow: hidden;
        z-index: 1;
      }
      .item-live3d.backdrop-3d {
        z-index: 0;
      }
      .item-live3d canvas {
        width: 100%;
        height: 100%;
        display: block;
      }
      .live3d-hud {
        position: absolute;
        left: 12px;
        bottom: 12px;
        padding: 3px 8px;
        border-radius: 5px;
        background: ${theme.hudBg};
        border: 1px solid ${theme.hudBorder};
        color: ${theme.accent};
        font-size: 10px;
        font-family: ui-monospace, SFMono-Regular, monospace;
        font-weight: 700;
        letter-spacing: 0.06em;
        pointer-events: none;
        transition: opacity 0.4s ease;
      }
      .live3d-hud.done {
        opacity: 0;
      }
      .item-rect.draft {
        background: ${theme.placeholderBg} !important;
        border: 1px dashed ${theme.placeholderBorder} !important;
        box-shadow: none !important;
      }
      .item-rect.revealed {
        transition: background-color 0.28s ease, box-shadow 0.28s ease, border-color 0.24s ease;
      }
      .item-text {
        white-space: pre-wrap;
        word-break: break-word;
      }
      .item-text.typing-box {
        outline: 1px solid ${theme.selectionColor};
        outline-offset: 2px;
      }
      .text-caret {
        display: inline-block;
        width: 2px;
        height: 1.05em;
        background: ${theme.caretColor};
        vertical-align: -0.14em;
        margin-left: 1px;
        box-shadow: 0 0 8px ${theme.guideGlow};
      }
      .item-media {
        overflow: hidden;
      }
      .item-media .media-placeholder {
        position: absolute;
        inset: 0;
        background: ${theme.placeholderBg};
        border: 1px dashed ${theme.placeholderBorder};
        display: grid;
        place-items: center;
        color: ${theme.accent};
        font-size: 11px;
        font-family: ui-monospace, monospace;
      }
      .item-media .media-real {
        position: absolute;
        inset: 0;
        width: 100%;
        height: 100%;
        clip-path: inset(0 0 100% 0);
      }
      .item-media .media-real img,
      .item-media .media-real svg {
        width: 100%;
        height: 100%;
        display: block;
      }

      /* Active Draw Boxes & Badges */
      .draw-marquee {
        position: absolute;
        border: 1.5px solid ${theme.selectionColor};
        background: ${theme.accentSoft};
        pointer-events: none;
      }
      .draw-marquee .corner {
        position: absolute;
        width: 6px;
        height: 6px;
        background: ${theme.canvasBg};
        border: 1.5px solid ${theme.selectionColor};
      }
      .draw-marquee .c-tl { left: -3.5px; top: -3.5px; }
      .draw-marquee .c-tr { right: -3.5px; top: -3.5px; }
      .draw-marquee .c-bl { left: -3.5px; bottom: -3.5px; }
      .draw-marquee .c-br { right: -3.5px; bottom: -3.5px; }
      .size-badge {
        position: absolute;
        left: 50%;
        bottom: -24px;
        transform: translateX(-50%);
        background: ${theme.selectionColor};
        color: #0B0D12;
        font-size: 10px;
        font-weight: 700;
        padding: 2px 6px;
        border-radius: 4px;
        white-space: nowrap;
        font-family: ui-monospace, SFMono-Regular, monospace;
        box-shadow: 0 2px 8px rgba(0, 0, 0, 0.35);
      }
      .measure-bar {
        position: absolute;
        background: ${theme.measureColor};
        pointer-events: none;
      }
      .measure-label {
        position: absolute;
        background: ${theme.measureColor};
        color: #0B0D12;
        font-size: 10px;
        font-weight: 700;
        padding: 1px 5px;
        border-radius: 3px;
        font-family: ui-monospace, monospace;
        transform: translate(-50%, -50%);
        white-space: nowrap;
      }

      /* Alignment Guides */
      .guide-line {
        position: absolute;
        pointer-events: none;
        opacity: 0.72;
        transition: opacity 0.5s ease;
      }
      .guide-line.settled {
        opacity: 0.22;
      }
      .guide-line.v {
        top: 0;
        bottom: 0;
        width: 1px;
        background: linear-gradient(180deg, ${theme.guideColor}, ${theme.guideGlow});
        box-shadow: 0 0 6px ${theme.guideGlow};
      }
      .guide-line.h {
        left: 0;
        right: 0;
        height: 1px;
        background: linear-gradient(90deg, ${theme.guideColor}, ${theme.guideGlow});
        box-shadow: 0 0 6px ${theme.guideGlow};
      }

      /* Worker-Bee Cursors */
      .bee-cursor {
        position: absolute;
        left: 0;
        top: 0;
        will-change: transform, opacity;
        pointer-events: none;
      }
      .bee-icon {
        position: absolute;
        left: -2px;
        top: -2px;
        filter: drop-shadow(0 2px 6px rgba(0, 0, 0, 0.5));
      }
      .bee-icon.crosshair { left: -11px; top: -11px; }
      .bee-icon.ibeam { left: -9px; top: -11px; }
      .bee-tag {
        position: absolute;
        left: 16px;
        top: 15px;
        display: inline-flex;
        align-items: center;
        gap: 5px;
        padding: 2px 7px 2px 5px;
        border-radius: 5px;
        background: ${theme.pillBg};
        border: 1px solid var(--c, ${theme.accent});
        color: ${theme.pillText};
        font-size: 10.5px;
        font-weight: 600;
        line-height: 1.3;
        white-space: nowrap;
        box-shadow: 0 4px 14px rgba(0, 0, 0, 0.45);
      }
      .bee-dot {
        width: 6px;
        height: 6px;
        background: var(--c, ${theme.accent});
        clip-path: polygon(50% 0%, 95% 25%, 95% 75%, 50% 100%, 5% 75%, 5% 25%);
        flex: none;
      }
      .bee-action {
        font-size: 9px;
        opacity: 0.72;
        font-family: ui-monospace, monospace;
        color: var(--c, ${theme.accent});
      }

      /* Diagnostics Overlay */
      .diag-box {
        position: absolute;
        border: 1px dashed rgba(56, 189, 248, 0.55);
        pointer-events: none;
      }
      .diag-box.master { border-color: #F59E0B; border-style: solid; }
      .diag-box.dup { border-color: #34D399; }
      .diag-chip {
        position: absolute;
        top: -16px;
        left: 0;
        font-size: 9px;
        font-family: ui-monospace, monospace;
        padding: 1px 4px;
        border-radius: 3px;
        background: #0B0D12;
        color: #FBBF24;
        border: 1px solid rgba(245, 158, 11, 0.45);
      }

      /* Floating Studio HUD */
      .hud {
        position: ${isScoped ? "absolute" : "fixed"};
        left: 50%;
        bottom: 18px;
        transform: translateX(-50%);
        z-index: 40;
        display: flex;
        align-items: center;
        gap: 8px;
        padding: 7px 12px;
        border-radius: 999px;
        background: ${theme.hudBg};
        border: 1px solid ${theme.hudBorder};
        backdrop-filter: blur(12px);
        box-shadow: 0 12px 32px rgba(0, 0, 0, 0.45);
        font-size: 12px;
        transition: opacity 0.25s ease, transform 0.25s ease;
      }
      .hud.hidden {
        opacity: 0;
        pointer-events: none;
        transform: translateX(-50%) translateY(16px);
      }
      .hud-hex {
        width: 10px;
        height: 10px;
        background: ${theme.accent};
        clip-path: polygon(50% 0%, 95% 25%, 95% 75%, 50% 100%, 5% 75%, 5% 25%);
      }
      .hud-status {
        color: ${theme.hudText};
        font-variant-numeric: tabular-nums;
        white-space: nowrap;
      }
      .hud-status b { color: ${theme.accent}; font-weight: 700; }
      .hud-progress {
        width: 68px;
        height: 4px;
        border-radius: 999px;
        background: rgba(255, 255, 255, 0.12);
        overflow: hidden;
      }
      .hud-bar {
        height: 100%;
        width: 0%;
        background: linear-gradient(90deg, ${theme.accent}, #FDE68A);
        transition: width 0.12s linear;
      }
      .hud-sep {
        width: 1px;
        height: 14px;
        background: ${theme.hudBorder};
      }
      .hud button {
        appearance: none;
        border: 1px solid transparent;
        background: transparent;
        color: ${theme.hudText};
        font-size: 11.5px;
        font-weight: 500;
        padding: 4px 8px;
        border-radius: 999px;
        cursor: pointer;
        transition: background 0.15s ease, border-color 0.15s ease, color 0.15s ease;
        white-space: nowrap;
      }
      .hud button:hover {
        background: ${theme.accentSoft};
        border-color: ${theme.hudBorder};
      }
      .hud button.active {
        background: ${theme.accent};
        color: #0B0D12;
        font-weight: 700;
      }
      .hud button.primary {
        background: ${theme.accent};
        color: #0B0D12;
        font-weight: 700;
        padding: 4px 11px;
      }
    `;
  }

  // ------------------------------------------------------------------ Swarm Session Engine

  class SwarmSession {
    constructor(opts = {}) {
      this.opts = Object.assign(
        {
          container: null,
          theme: "dark-hive",
          squad: "bee-cn",
          background: "theme",
          blueprint: null,
          liveStream: false,
          deterministic: false,
          tour: false,
          speed: 1,
          seed: 20261126,
          rulers: true,
          hud: null,
          diagnostics: false,
          sound: true,
          autoGoLive: false,
          goLiveDelayMs: 900,
          introDuration: 0.9,
          respectReducedMotion: false,
          agents: { min: 6, max: 20, intro: 10, flock: 14 },
          onReady: null,
          onProgress: null,
          onMarker: null,
          onComplete: null,
          onGoLive: null,
        },
        opts
      );

      if (this.opts.hud === null) {
        this.opts.hud = !this.opts.deterministic;
      }

      this.theme = typeof this.opts.theme === "string"
        ? (THEMES[this.opts.theme] || THEMES["dark-hive"])
        : Object.assign({}, THEMES["dark-hive"], this.opts.theme);

      this.squadNames = Array.isArray(this.opts.squad)
        ? this.opts.squad
        : (SQUADS[this.opts.squad] || SQUADS["bee-cn"]);

      this.rng = createRng(this.opts.seed);
      this.simTime = 0;
      this.dead = false;
      this.paused = false;
      this.phase = "init"; // init -> intro -> build -> complete -> live
      this.speed = this.opts.speed;
      this.tour = Boolean(this.opts.tour);
      this.diagnostics = Boolean(this.opts.diagnostics);
      this.markers = [];
      this.mouse = null;

      this.tasks = [];
      this.taskMap = new Map();
      this.doneIds = new Set();
      this.doneCount = 0;
      this.guides = [];
      this.guideNodes = [];
      this.itemNodes = new Map();
      this.live3dViews = [];
      this.liveVideoViews = [];
      this.workers = [];
      this.activeMarquees = new Map();
      this.activeLinesSvg = null;
      this.tourScrollAcc = 0;
      this.completeAt = null;
      this._halfMarked = false;
      this._rafId = 0;
      this._lastRaf = 0;
      this._unbinds = [];
      this._hiddenSourceEls = [];

      this.sfx = new SoundEngine({
        enabled: this.opts.sound,
        recordLog: true,
        simTimeProvider: () => this.simTime,
      });

      this._init();
    }

    _resolveContainer() {
      if (!this.opts.container) return null;
      if (typeof this.opts.container === "string") return document.querySelector(this.opts.container);
      return this.opts.container;
    }

    _resolveBgCss(bp) {
      const bg = this.opts.background;
      if (bg === "transparent") return "transparent";
      if (bg === "chroma-green") return "#00FF00";
      if (bg === "auto" && bp && bp.detectedBg) return bp.detectedBg;
      if (bg && bg !== "theme" && bg !== "auto") return bg;
      return this.theme.canvasBg;
    }

    _mark(name, detail = {}) {
      const m = { t: round1(this.simTime * 1000) / 1000, name, ...detail };
      this.markers.push(m);
      if (typeof this.opts.onMarker === "function") this.opts.onMarker(m);
    }

    _init() {
      const targetEl = this._resolveContainer();
      this.isScoped = Boolean(targetEl && targetEl !== document.body && targetEl !== document.documentElement);
      this.targetEl = targetEl || document.body;

      // Reduced motion accessibility check (interactive only)
      if (!this.opts.deterministic && this.opts.respectReducedMotion && window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        this.phase = "complete";
        if (typeof this.opts.onComplete === "function") this.opts.onComplete({ skipped: true });
        return;
      }

      // 1. Acquire blueprint
      if (this.opts.blueprint) {
        this.blueprint = JSON.parse(JSON.stringify(this.opts.blueprint));
      } else if (this.opts.liveStream) {
        const r = this.isScoped ? this.targetEl.getBoundingClientRect() : { width: window.innerWidth, height: window.innerHeight };
        this.blueprint = {
          version: VERSION,
          mode: this.isScoped ? "container" : "page",
          width: Math.round(r.width),
          height: Math.round(r.height),
          guides: [],
          tasks: [],
          stats: { totalTasks: 0 },
        };
      } else {
        this.blueprint = scanDOM(this.isScoped ? this.targetEl : document.body, {
          background: this.opts.background,
          maxItems: this.opts.maxItems,
        });
      }

      // 2. Mount Shadow DOM host
      if (this.isScoped) {
        const cs = getComputedStyle(this.targetEl);
        if (cs.position === "static") {
          this._prevTargetPos = this.targetEl.style.position;
          this.targetEl.style.position = "relative";
        }
      }

      // Hide source DOM in transparent/chroma modes so only swarm overlay renders on Alpha=0
      if (this.opts.background === "transparent" || this.opts.background === "chroma-green") {
        const hideRoot = this.isScoped ? this.targetEl : document.body;
        for (const child of hideRoot.children) {
          if (child.classList && child.classList.contains("swarm-visual-host")) continue;
          this._hiddenSourceEls.push({ el: child, prev: child.style.visibility });
          child.style.visibility = "hidden";
        }
      }

      this.host = document.createElement("div");
      this.host.className = "swarm-visual-host" + (this.isScoped ? " scoped" : "");
      this.host.setAttribute("data-swarm-ignore", "true");
      this.shadow = this.host.attachShadow({ mode: "open" });

      const bgCss = this._resolveBgCss(this.blueprint);
      const style = document.createElement("style");
      style.textContent = buildStyles(this.theme, this.isScoped, bgCss);
      this.shadow.appendChild(style);

      this.stage = document.createElement("div");
      this.stage.className = "stage" + (this.opts.rulers ? "" : " rulers-hidden");

      this.world = document.createElement("div");
      this.world.className = "world";
      this.world.style.width = `${this.blueprint.width}px`;
      this.world.style.height = `${this.blueprint.height}px`;

      this.itemsLayer = document.createElement("div");
      this.itemsLayer.className = "items-layer";

      this.linesSvg = svgEl("svg", {
        width: this.blueprint.width,
        height: this.blueprint.height,
        viewBox: `0 0 ${this.blueprint.width} ${this.blueprint.height}`,
      });
      this.linesSvg.style.cssText = "position:absolute;inset:0;pointer-events:none;overflow:visible;";

      this.overlayLayer = document.createElement("div");
      this.overlayLayer.className = "overlay-layer";

      this.diagLayer = document.createElement("div");
      this.diagLayer.className = "diag-layer";

      this.world.append(this.itemsLayer, this.linesSvg, this.overlayLayer, this.diagLayer);

      // Rulers
      this.rulerCorner = document.createElement("div");
      this.rulerCorner.className = "ruler-corner";
      this.rulerCorner.innerHTML = `<svg width="10" height="10" viewBox="0 0 10 10"><polygon points="5,0.5 9.2,2.8 9.2,7.2 5,9.5 0.8,7.2 0.8,2.8" fill="${this.theme.accent}" opacity="0.85"/></svg>`;
      this.rulerTop = document.createElement("canvas");
      this.rulerTop.className = "ruler-top";
      this.rulerLeft = document.createElement("canvas");
      this.rulerLeft.className = "ruler-left";

      // Intro Hive Core
      this.introCore = document.createElement("div");
      this.introCore.className = "intro-core";
      this.introCore.innerHTML = `
        <div class="hive-emblem">
          <svg viewBox="0 0 64 64" width="58" height="58" fill="none">
            <polygon points="32,4 56,18 56,46 32,60 8,46 8,18" stroke="${this.theme.accent}" stroke-width="2.2" fill="${this.theme.accentSoft}"/>
            <polygon points="32,14 47,23 47,41 32,50 17,41 17,23" stroke="${this.theme.selectionColor}" stroke-width="1.4" stroke-dasharray="3 3" opacity="0.85"/>
            <polygon points="32,24 39,28 39,36 32,40 25,36 25,28" fill="${this.theme.accent}"/>
          </svg>
        </div>
        <div class="intro-label">SWARM HIVE // BUILDING</div>
      `;

      this.cursorsLayer = document.createElement("div");
      this.cursorsLayer.className = "cursors-layer";

      this.stage.append(this.world, this.rulerCorner, this.rulerTop, this.rulerLeft, this.introCore, this.cursorsLayer);

      // Floating Studio HUD
      this.hud = document.createElement("div");
      this.hud.className = "hud" + (this.opts.hud ? "" : " hidden");
      this.hud.innerHTML = `
        <span class="hud-hex"></span>
        <span class="hud-status">准备中...</span>
        <div class="hud-progress"><div class="hud-bar"></div></div>
        <span class="hud-sep"></span>
        <button data-act="speed" title="切换倍速">${this.speed}×</button>
        <button data-act="tour" class="${this.tour ? "active" : ""}" title="自动滚动跟拍">Tour</button>
        <button data-act="diag" class="${this.diagnostics ? "active" : ""}" title="布局对齐与复用体检">体检</button>
        <button data-act="sound" class="${this.opts.sound ? "active" : ""}" title="音效开关 (M)">音效</button>
        <button data-act="replay" title="重播">重播</button>
        <button data-act="live" class="primary" title="切换到真实可交互界面">Go Live</button>
        <button data-act="hide" title="隐藏工具栏 (H)">隐藏</button>
      `;
      this.hudStatus = this.hud.querySelector(".hud-status");
      this.hudBar = this.hud.querySelector(".hud-bar");

      this.shadow.append(this.stage, this.hud);
      (this.isScoped ? this.targetEl : document.documentElement).appendChild(this.host);

      // Load tasks & guides
      for (const t of this.blueprint.tasks || []) this._registerTask(t);
      this.guides = (this.blueprint.guides || []).slice();

      this._measureViewport();
      this._drawRulers();
      this._spawnIntroWorkers();
      this._bindEvents();

      if (!this.opts.deterministic && this.opts.sound) {
        this.sfx.init();
      }

      this.phase = "intro";
      this.introCore.classList.add("visible");
      this._mark("intro_start", { totalTasks: this.tasks.length });
      this.sfx.intro(this.simTime);

      if (typeof this.opts.onReady === "function") {
        this.opts.onReady({ stats: this.blueprint.stats, session: this });
      }

      if (!this.opts.deterministic) {
        this._lastRaf = performance.now();
        this._rafId = requestAnimationFrame((now) => this._rafLoop(now));
      }
    }

    _registerTask(raw) {
      const task = Object.assign(
        {
          id: `t_${this.tasks.length + 1}`,
          kind: "rect",
          x: 0,
          y: 0,
          w: 100,
          h: 40,
          state: "wait", // wait | active | done
          parentId: null,
          duplicateOf: null,
        },
        raw
      );
      this.tasks.push(task);
      this.taskMap.set(task.id, task);
      return task;
    }

    /**
     * Public API for Multi-Agent Live Streaming Canvas:
     * Push new blueprint tasks on the fly (optionally pinned to a specific agent name).
     */
    pushTask(rawTask) {
      const task = this._registerTask(rawTask);
      if (this.phase === "complete") {
        this.phase = "build";
        this.completeAt = null;
      }
      return task.id;
    }

    _measureViewport() {
      const r = this.host.getBoundingClientRect();
      this.vp = {
        w: Math.max(1, Math.round(r.width || window.innerWidth)),
        h: Math.max(1, Math.round(r.height || window.innerHeight)),
        sx: this.isScoped ? 0 : window.scrollX,
        sy: this.isScoped ? 0 : window.scrollY,
      };
      this.world.style.transform = `translate3d(${-this.vp.sx}px, ${-this.vp.sy}px, 0)`;
    }

    _drawRulers() {
      if (!this.opts.rulers) return;
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const topW = Math.max(1, this.vp.w - 22);
      const leftH = Math.max(1, this.vp.h - 22);

      // Top ruler
      this.rulerTop.width = topW * dpr;
      this.rulerTop.height = 22 * dpr;
      const tc = this.rulerTop.getContext("2d");
      tc.scale(dpr, dpr);
      tc.clearRect(0, 0, topW, 22);
      tc.fillStyle = this.theme.rulerText;
      tc.strokeStyle = this.theme.rulerBorder;
      tc.font = "9px ui-monospace, monospace";
      const startX = Math.floor(this.vp.sx / 50) * 50;
      for (let x = startX; x < this.vp.sx + topW + 50; x += 10) {
        const px = x - this.vp.sx;
        if (px < 0 || px > topW) continue;
        const major = x % 100 === 0;
        const mid = x % 50 === 0;
        tc.beginPath();
        tc.moveTo(px + 0.5, 22);
        tc.lineTo(px + 0.5, major ? 6 : mid ? 12 : 16);
        tc.stroke();
        if (major && x >= 0) tc.fillText(String(x), px + 3, 11);
      }

      // Left ruler
      this.rulerLeft.width = 22 * dpr;
      this.rulerLeft.height = leftH * dpr;
      const lc = this.rulerLeft.getContext("2d");
      lc.scale(dpr, dpr);
      lc.clearRect(0, 0, 22, leftH);
      lc.fillStyle = this.theme.rulerText;
      lc.strokeStyle = this.theme.rulerBorder;
      lc.font = "9px ui-monospace, monospace";
      const startY = Math.floor(this.vp.sy / 50) * 50;
      for (let y = startY; y < this.vp.sy + leftH + 50; y += 10) {
        const py = y - this.vp.sy;
        if (py < 0 || py > leftH) continue;
        const major = y % 100 === 0;
        const mid = y % 50 === 0;
        lc.beginPath();
        lc.moveTo(22, py + 0.5);
        lc.lineTo(major ? 6 : mid ? 12 : 16, py + 0.5);
        lc.stroke();
        if (major && y >= 0) {
          lc.save();
          lc.translate(10, py + 12);
          lc.rotate(-Math.PI / 2);
          lc.fillText(String(y), 0, 0);
          lc.restore();
        }
      }
    }

    _createWorker(idx) {
      const color = this.theme.palette[idx % this.theme.palette.length];
      const name = this.squadNames[idx % this.squadNames.length];
      const el = document.createElement("div");
      el.className = "bee-cursor";
      el.style.setProperty("--c", color);

      const icon = document.createElement("div");
      icon.className = "bee-icon";
      icon.innerHTML = buildCursorSVG("arrow", color, this.theme.accent);

      const tag = document.createElement("div");
      tag.className = "bee-tag";
      tag.innerHTML = `<span class="bee-dot"></span><span>${name}</span><span class="bee-action"></span>`;

      el.append(icon, tag);
      this.cursorsLayer.appendChild(el);

      const angle = (idx / Math.max(1, this.opts.agents.intro)) * Math.PI * 2;
      const cx = this.vp.w * 0.5;
      const cy = this.vp.h * 0.5;
      const radius = 112 + (idx % 3) * 34;

      return {
        id: idx,
        name,
        color,
        el,
        icon,
        actionEl: tag.querySelector(".bee-action"),
        tool: "arrow",
        x: cx + Math.cos(angle) * radius,
        y: cy + Math.sin(angle) * radius,
        vx: -Math.sin(angle) * 90,
        vy: Math.cos(angle) * 90,
        orbitAngle: angle,
        orbitRadius: radius,
        orbitSpeed: (idx % 2 === 0 ? 1 : -1) * (1.8 + (idx % 4) * 0.35),
        task: null,
        stage: "idle", // idle | move | work
        stageT: 0,
        stageDur: 0.3,
        fromX: 0,
        fromY: 0,
        ctrlX: 0,
        ctrlY: 0,
        toX: 0,
        toY: 0,
        worked: false,
        typedChars: 0,
        marqueeEl: null,
        measureEl: null,
        lineNode: null,
      };
    }

    _setWorkerTool(w, tool, actionText) {
      if (w.tool !== tool) {
        w.tool = tool;
        w.icon.className = `bee-icon ${tool}`;
        w.icon.innerHTML = buildCursorSVG(tool, w.color, this.theme.accent);
      }
      if (actionText !== undefined) {
        w.actionEl.textContent = actionText;
      }
    }

    _spawnIntroWorkers() {
      const count = this.opts.agents.intro || 10;
      for (let i = 0; i < count; i++) {
        this.workers.push(this._createWorker(i));
      }
    }

    _bindEvents() {
      const on = (t, ev, fn, opt) => {
        t.addEventListener(ev, fn, opt);
        this._unbinds.push(() => t.removeEventListener(ev, fn, opt));
      };
      if (!this.isScoped) {
        on(window, "scroll", () => {
          this._measureViewport();
          this._drawRulers();
        }, { passive: true });
      }
      on(window, "resize", () => {
        this._measureViewport();
        this._drawRulers();
      });
      on(window, "pointermove", (e) => {
        const r = this.host.getBoundingClientRect();
        this.mouse = { x: e.clientX - r.left, y: e.clientY - r.top };
      }, { passive: true });
      on(window, "pointerdown", () => this.sfx.resume(), true);
      on(window, "keydown", (e) => {
        if (this.opts.deterministic) return;
        if (e.key === "Escape") this.destroy(false);
        else if ((e.key === "h" || e.key === "H") && !e.ctrlKey && !e.metaKey) {
          this.hud.classList.toggle("hidden");
        } else if ((e.key === "m" || e.key === "M") && !e.ctrlKey && !e.metaKey) {
          this.sfx.setEnabled(!this.sfx.enabled);
          this._syncHudButtons();
        }
      });
      on(this.hud, "click", (e) => {
        const btn = e.target.closest("button");
        if (!btn) return;
        const act = btn.dataset.act;
        if (act === "speed") {
          const speeds = [1, 1.5, 2, 3];
          this.speed = speeds[(speeds.indexOf(this.speed) + 1) % speeds.length];
          btn.textContent = `${this.speed}×`;
        } else if (act === "tour") {
          this.tour = !this.tour;
          this._syncHudButtons();
        } else if (act === "diag") {
          this.diagnostics = !this.diagnostics;
          this._renderDiagnostics();
          this._syncHudButtons();
        } else if (act === "sound") {
          if (this.sfx.blocked) this.sfx.resume();
          else this.sfx.setEnabled(!this.sfx.enabled);
          this._syncHudButtons();
        } else if (act === "replay") {
          this.replay();
        } else if (act === "live") {
          this.goLive();
        } else if (act === "hide") {
          this.hud.classList.add("hidden");
        }
      });
    }

    _syncHudButtons() {
      const tourBtn = this.hud.querySelector('[data-act="tour"]');
      const diagBtn = this.hud.querySelector('[data-act="diag"]');
      const soundBtn = this.hud.querySelector('[data-act="sound"]');
      if (tourBtn) tourBtn.classList.toggle("active", this.tour);
      if (diagBtn) diagBtn.classList.toggle("active", this.diagnostics);
      if (soundBtn) soundBtn.classList.toggle("active", this.sfx.enabled);
    }

    _spawnGuides() {
      if (!this.guides.length || this.guideNodes.length) return;
      for (const g of this.guides) {
        const line = document.createElement("div");
        line.className = `guide-line ${g.axis}`;
        if (g.axis === "v") line.style.left = `${g.pos}px`;
        else line.style.top = `${g.pos}px`;
        this.overlayLayer.appendChild(line);
        this.guideNodes.push(line);
        this.sfx.snap((g.pos / Math.max(1, this.vp.w)) * 1.6 - 0.8, this.simTime);
      }
      this._mark("guides_placed", { count: this.guides.length });
    }

    _renderDiagnostics() {
      this.diagLayer.innerHTML = "";
      if (!this.diagnostics) return;
      for (const t of this.tasks) {
        if (t.kind !== "rect" && !t.isMaster && !t.duplicateOf) continue;
        const d = document.createElement("div");
        d.className = "diag-box" + (t.isMaster ? " master" : t.duplicateOf ? " dup" : "");
        d.style.cssText = `left:${t.x}px;top:${t.y}px;width:${t.w}px;height:${t.h}px;`;
        if (t.isMaster || t.duplicateOf) {
          const chip = document.createElement("span");
          chip.className = "diag-chip";
          chip.textContent = t.isMaster ? `MASTER ${Math.round(t.w)}×${Math.round(t.h)}` : `CLONE`;
          d.appendChild(chip);
        }
        this.diagLayer.appendChild(d);
      }
    }

    _pickNextTask(worker) {
      const frontier = this.vp.sy + this.vp.h + 180;
      let best = null;
      let bestScore = Infinity;

      for (const t of this.tasks) {
        if (t.state !== "wait") continue;
        if (t.parentId && !this.doneIds.has(t.parentId)) continue;
        if (t.duplicateOf && !this.doneIds.has(t.duplicateOf)) continue;
        if (t.agent && t.agent !== worker.name) continue;
        if (!this.isScoped && t.y > frontier) continue;

        const wx = t.x - this.vp.sx;
        const wy = t.y - this.vp.sy;
        const dist = Math.hypot(wx - worker.x, wy - worker.y);
        const kindBias = (t.kind === "live3d" || t.kind === "livevideo") ? -80 : t.kind === "rect" ? 0 : t.kind === "line" ? 40 : t.kind === "media" ? 70 : 110;
        const score = t.y * 0.65 + dist * 0.35 + kindBias;
        if (score < bestScore) {
          bestScore = score;
          best = t;
        }
      }
      return best;
    }

    _assignTask(w, task) {
      task.state = "active";
      w.task = task;
      w.worked = true;
      w.stage = "move";
      w.stageT = 0;

      const startX = task.duplicateOf && task.masterBox ? task.masterBox.x + task.masterBox.w * 0.5 : (task.kind === "line" ? task.x1 : task.x);
      const startY = task.duplicateOf && task.masterBox ? task.masterBox.y + task.masterBox.h * 0.5 : (task.kind === "line" ? task.y1 : task.y);
      const targetVx = startX - this.vp.sx;
      const targetVy = startY - this.vp.sy;
      const dist = Math.hypot(targetVx - w.x, targetVy - w.y);

      w.fromX = w.x;
      w.fromY = w.y;
      w.toX = targetVx;
      w.toY = targetVy;
      // Organic curved flight arc control point
      const midX = (w.fromX + w.toX) * 0.5;
      const midY = (w.fromY + w.toY) * 0.5;
      const perp = (this.rng() - 0.5) * Math.min(120, dist * 0.32);
      const angle = Math.atan2(w.toY - w.fromY, w.toX - w.fromX) + Math.PI / 2;
      w.ctrlX = midX + Math.cos(angle) * perp;
      w.ctrlY = midY + Math.sin(angle) * perp;
      w.stageDur = clamp(dist / 1350, 0.14, 0.42);

      const toolMap = { rect: "crosshair", media: "crosshair", live3d: "crosshair", livevideo: "crosshair", text: "ibeam", line: "pen" };
      const tool = task.duplicateOf ? "clone" : (toolMap[task.kind] || "arrow");
      const label = task.duplicateOf ? "CLONE" : task.kind === "live3d" ? "3D" : task.kind === "livevideo" ? "VIDEO" : task.kind === "text" ? "TYPE" : task.kind === "line" ? "PEN" : "DRAW";
      this._setWorkerTool(w, tool, label);
    }

    _beginWork(w) {
      const t = w.task;
      w.stage = "work";
      w.stageT = 0;
      const pan = clamp(((t.x - this.vp.sx) / Math.max(1, this.vp.w)) * 1.6 - 0.8, -0.8, 0.8);
      this.sfx.click(pan, true, this.simTime);

      if (t.kind === "rect") {
        w.stageDur = t.duplicateOf ? 0.34 : clamp(0.22 + Math.hypot(t.w, t.h) / 1400, 0.24, 0.56);
        const node = document.createElement("div");
        node.className = "item-rect draft";
        node.style.cssText = `left:${t.x}px;top:${t.y}px;width:0px;height:0px;`;
        if (t.style && t.style.borderRadius) node.style.borderRadius = t.style.borderRadius;
        this.itemsLayer.appendChild(node);
        this.itemNodes.set(t.id, node);

        const mq = document.createElement("div");
        mq.className = "draw-marquee";
        mq.innerHTML = `<span class="corner c-tl"></span><span class="corner c-tr"></span><span class="corner c-bl"></span><span class="corner c-br"></span><span class="size-badge">0 × 0</span>`;
        this.overlayLayer.appendChild(mq);
        w.marqueeEl = mq;

        if (t.duplicateOf && t.masterBox) {
          this._createCloneMeasure(w, t.masterBox, t);
        }
      } else if (t.kind === "media") {
        w.stageDur = clamp(0.32 + Math.hypot(t.w, t.h) / 1200, 0.32, 0.68);
        const node = document.createElement("div");
        node.className = "item-media";
        node.style.cssText = `left:${t.x}px;top:${t.y}px;width:0px;height:0px;border-radius:${t.borderRadius || "0px"};`;
        const ph = document.createElement("div");
        ph.className = "media-placeholder";
        ph.textContent = `${Math.round(t.w)}×${Math.round(t.h)}`;
        const real = document.createElement("div");
        real.className = "media-real";
        if (t.svgHtml) {
          real.innerHTML = t.svgHtml;
        } else if (t.src) {
          const img = document.createElement("img");
          img.src = t.src;
          img.style.objectFit = t.objectFit || "cover";
          real.appendChild(img);
        }
        node.append(ph, real);
        this.itemsLayer.appendChild(node);
        this.itemNodes.set(t.id, node);

        const mq = document.createElement("div");
        mq.className = "draw-marquee";
        mq.innerHTML = `<span class="corner c-tl"></span><span class="corner c-tr"></span><span class="corner c-bl"></span><span class="corner c-br"></span><span class="size-badge">MEDIA</span>`;
        this.overlayLayer.appendChild(mq);
        w.marqueeEl = mq;
      } else if (t.kind === "live3d") {
        w.stageDur = clamp(0.75 + Math.hypot(t.w, t.h) / 2200, 0.85, 1.35);
        const node = document.createElement("div");
        node.className = "item-live3d" + (t.isBackdrop3d ? " backdrop-3d" : "");
        node.style.cssText = `left:${t.x}px;top:${t.y}px;width:0px;height:0px;border-radius:${t.borderRadius || "0px"};`;

        const dpr = Math.min(2, window.devicePixelRatio || 1);
        const mirrorCanvas = document.createElement("canvas");
        mirrorCanvas.width = Math.max(1, Math.round(t.w * dpr));
        mirrorCanvas.height = Math.max(1, Math.round(t.h * dpr));
        const mirrorCtx = mirrorCanvas.getContext("2d");

        const hudChip = document.createElement("div");
        hudChip.className = "live3d-hud";
        hudChip.textContent = `3D // ${t.presetLabel || "SCENE"} · WIREFRAME`;

        node.append(mirrorCanvas, hudChip);
        this.itemsLayer.appendChild(node);
        this.itemNodes.set(t.id, node);

        const scene3d = (window.Swarm3D && t.scene3dId) ? window.Swarm3D.get(t.scene3dId) : null;
        if (scene3d) {
          scene3d.externalClock = true;
          scene3d.setBuildProgress(0.05);
        }
        const entry = { task: t, node, mirrorCanvas, mirrorCtx, hudChip, scene3d, buildProgress: 0.05 };
        this.live3dViews.push(entry);
        w.live3dEntry = entry;

        const mq = document.createElement("div");
        mq.className = "draw-marquee";
        mq.innerHTML = `<span class="corner c-tl"></span><span class="corner c-tr"></span><span class="corner c-bl"></span><span class="corner c-br"></span><span class="size-badge">3D VIEWPORT</span>`;
        this.overlayLayer.appendChild(mq);
        w.marqueeEl = mq;
      } else if (t.kind === "livevideo") {
        w.stageDur = clamp(0.65 + Math.hypot(t.w, t.h) / 2200, 0.72, 1.25);
        const node = document.createElement("div");
        node.className = "item-live3d" + (t.isBackdrop3d ? " backdrop-3d" : "");
        node.style.cssText = `left:${t.x}px;top:${t.y}px;width:0px;height:0px;border-radius:${t.borderRadius || "0px"};`;

        const dpr = Math.min(2, window.devicePixelRatio || 1);
        const mirrorCanvas = document.createElement("canvas");
        mirrorCanvas.width = Math.max(1, Math.round(t.w * dpr));
        mirrorCanvas.height = Math.max(1, Math.round(t.h * dpr));
        mirrorCanvas.style.clipPath = "inset(0 0 100% 0)";
        const mirrorCtx = mirrorCanvas.getContext("2d");

        const ph = document.createElement("div");
        ph.className = "media-placeholder";
        ph.style.cssText = "position:absolute;inset:0;display:grid;place-items:center;font-family:ui-monospace,monospace;font-size:11px;";
        ph.textContent = `VIDEO // ${t.presetLabel} ${Math.round(t.w)}×${Math.round(t.h)}`;

        const hudChip = document.createElement("div");
        hudChip.className = "live3d-hud";
        hudChip.textContent = `VIDEO // ${t.presetLabel} · DECODING`;

        node.append(ph, mirrorCanvas, hudChip);
        this.itemsLayer.appendChild(node);
        this.itemNodes.set(t.id, node);

        if (t.sourceVideo && !this.opts.deterministic && t.sourceVideo.paused) {
          t.sourceVideo.play().catch(() => {});
        }
        const entry = { task: t, node, ph, mirrorCanvas, mirrorCtx, hudChip };
        this.liveVideoViews.push(entry);
        w.liveVideoEntry = entry;

        const mq = document.createElement("div");
        mq.className = "draw-marquee";
        mq.innerHTML = `<span class="corner c-tl"></span><span class="corner c-tr"></span><span class="corner c-bl"></span><span class="corner c-br"></span><span class="size-badge">VIDEO STREAM</span>`;
        this.overlayLayer.appendChild(mq);
        w.marqueeEl = mq;
      } else if (t.kind === "text") {
        const chars = (t.text || "").length;
        w.stageDur = clamp(0.18 + chars * 0.018, 0.22, 1.35);
        w.typedChars = 0;
        const isSingleLine = t.h <= (t.fontSize || 14) * 1.75 && chars < 80;
        const node = document.createElement("div");
        node.className = "item-text typing-box";
        node.style.cssText = isSingleLine
          ? `left:${t.x}px;top:${t.y}px;min-width:${Math.ceil(t.w)}px;min-height:${t.h}px;white-space:nowrap;`
          : `left:${t.x}px;top:${t.y}px;width:${Math.ceil(t.w) + 4}px;min-height:${t.h}px;`;
        if (t.style) {
          for (const [k, v] of Object.entries(t.style)) {
            if (v != null && v !== "") node.style[k] = v;
          }
        }
        if (isSingleLine) node.style.whiteSpace = "nowrap";
        node.innerHTML = `<span class="t-body"></span><span class="text-caret"></span>`;
        this.itemsLayer.appendChild(node);
        this.itemNodes.set(t.id, node);
      } else if (t.kind === "line") {
        w.stageDur = clamp(0.2 + Math.hypot(t.x2 - t.x1, t.y2 - t.y1) / 1400, 0.2, 0.45);
        const line = svgEl("line", {
          x1: t.x1,
          y1: t.y1,
          x2: t.x1,
          y2: t.y1,
          stroke: t.stroke || this.theme.penColor,
          "stroke-width": t.strokeWidth || 1.5,
          "stroke-opacity": t.opacity != null ? t.opacity : 1,
          "stroke-linecap": "round",
        });
        this.linesSvg.appendChild(line);
        w.lineNode = line;
      }
    }

    _createCloneMeasure(w, m, d) {
      const gapX = Math.round(d.x - (m.x + m.w));
      const gapY = Math.round(d.y - (m.y + m.h));
      const wrap = document.createElement("div");
      if (gapX > 4 && Math.abs(d.y - m.y) < m.h * 0.8) {
        const y = m.y + m.h * 0.5;
        wrap.innerHTML = `
          <div class="measure-bar" style="left:${m.x + m.w}px;top:${y}px;width:${gapX}px;height:1.5px;"></div>
          <div class="measure-label" style="left:${m.x + m.w + gapX / 2}px;top:${y - 12}px;">⌥ +${gapX}px</div>
        `;
      } else if (gapY > 4) {
        const x = m.x + m.w * 0.5;
        wrap.innerHTML = `
          <div class="measure-bar" style="left:${x}px;top:${m.y + m.h}px;width:1.5px;height:${gapY}px;"></div>
          <div class="measure-label" style="left:${x + 28}px;top:${m.y + m.h + gapY / 2}px;">⌥ +${gapY}px</div>
        `;
      }
      this.overlayLayer.appendChild(wrap);
      w.measureEl = wrap;
    }

    _stepWork(w, dt) {
      const t = w.task;
      w.stageT += dt * this.speed;
      const p = clamp(w.stageT / Math.max(0.05, w.stageDur), 0, 1);
      const ep = easeOutCubic(p);

      if (t.kind === "rect") {
        const node = this.itemNodes.get(t.id);
        if (t.duplicateOf && t.masterBox) {
          const cx = lerp(t.masterBox.x, t.x, ep);
          const cy = lerp(t.masterBox.y, t.y, ep);
          node.style.left = `${cx}px`;
          node.style.top = `${cy}px`;
          node.style.width = `${t.w}px`;
          node.style.height = `${t.h}px`;
          w.x = cx + t.w * 0.5 - this.vp.sx;
          w.y = cy + t.h * 0.5 - this.vp.sy;
          if (w.marqueeEl) {
            w.marqueeEl.style.cssText = `left:${cx}px;top:${cy}px;width:${t.w}px;height:${t.h}px;`;
            w.marqueeEl.querySelector(".size-badge").textContent = `⌥ CLONE ${Math.round(t.w)}×${Math.round(t.h)}`;
          }
        } else {
          const cw = Math.max(1, t.w * ep);
          const ch = Math.max(1, t.h * ep);
          node.style.width = `${cw}px`;
          node.style.height = `${ch}px`;
          w.x = t.x + cw - this.vp.sx;
          w.y = t.y + ch - this.vp.sy;
          if (w.marqueeEl) {
            w.marqueeEl.style.cssText = `left:${t.x}px;top:${t.y}px;width:${cw}px;height:${ch}px;`;
            w.marqueeEl.querySelector(".size-badge").textContent = `${Math.round(cw)} × ${Math.round(ch)}`;
          }
        }
      } else if (t.kind === "media") {
        const node = this.itemNodes.get(t.id);
        const drawP = clamp(p / 0.58, 0, 1);
        const revealP = clamp((p - 0.58) / 0.42, 0, 1);
        const cw = Math.max(1, t.w * easeOutCubic(drawP));
        const ch = Math.max(1, t.h * easeOutCubic(drawP));
        node.style.width = `${cw}px`;
        node.style.height = `${ch}px`;
        const real = node.querySelector(".media-real");
        if (real && revealP > 0) {
          real.style.clipPath = `inset(0 0 ${round1((1 - easeOutCubic(revealP)) * 100)}% 0)`;
        }
        w.x = t.x + cw - this.vp.sx;
        w.y = t.y + ch - this.vp.sy;
        if (w.marqueeEl) {
          w.marqueeEl.style.cssText = `left:${t.x}px;top:${t.y}px;width:${cw}px;height:${ch}px;`;
          w.marqueeEl.querySelector(".size-badge").textContent = `${Math.round(cw)} × ${Math.round(ch)}`;
        }
      } else if (t.kind === "live3d") {
        const entry = w.live3dEntry;
        const boxP = clamp(p / 0.45, 0, 1);
        const shadeP = clamp((p - 0.35) / 0.65, 0, 1);
        const cw = Math.max(1, t.w * easeOutCubic(boxP));
        const ch = Math.max(1, t.h * easeOutCubic(boxP));
        if (entry) {
          entry.node.style.width = `${cw}px`;
          entry.node.style.height = `${ch}px`;
          entry.buildProgress = 0.05 + easeOutCubic(shadeP) * 0.95;
          if (entry.hudChip) {
            entry.hudChip.textContent = shadeP < 0.25
              ? `3D // ${t.presetLabel} · WIREFRAME`
              : `3D // ${t.presetLabel} · SHADING ${Math.round(shadeP * 100)}%`;
          }
        }
        w.x = t.x + cw - this.vp.sx;
        w.y = t.y + ch - this.vp.sy;
        if (w.marqueeEl) {
          w.marqueeEl.style.cssText = `left:${t.x}px;top:${t.y}px;width:${cw}px;height:${ch}px;`;
          w.marqueeEl.querySelector(".size-badge").textContent = `3D ${Math.round(cw)} × ${Math.round(ch)}`;
        }
      } else if (t.kind === "livevideo") {
        const entry = w.liveVideoEntry;
        const boxP = clamp(p / 0.45, 0, 1);
        const revealP = clamp((p - 0.38) / 0.62, 0, 1);
        const cw = Math.max(1, t.w * easeOutCubic(boxP));
        const ch = Math.max(1, t.h * easeOutCubic(boxP));
        if (entry) {
          entry.node.style.width = `${cw}px`;
          entry.node.style.height = `${ch}px`;
          entry.mirrorCanvas.style.clipPath = `inset(0 0 ${round1((1 - easeOutCubic(revealP)) * 100)}% 0)`;
          if (entry.hudChip) {
            entry.hudChip.textContent = revealP < 0.2
              ? `VIDEO // ${t.presetLabel} · FRAME LOCK`
              : `VIDEO // ${t.presetLabel} · LIVE ${Math.round(revealP * 100)}%`;
          }
        }
        w.x = t.x + cw - this.vp.sx;
        w.y = t.y + ch - this.vp.sy;
        if (w.marqueeEl) {
          w.marqueeEl.style.cssText = `left:${t.x}px;top:${t.y}px;width:${cw}px;height:${ch}px;`;
          w.marqueeEl.querySelector(".size-badge").textContent = `VIDEO ${Math.round(cw)} × ${Math.round(ch)}`;
        }
      } else if (t.kind === "text") {
        const node = this.itemNodes.get(t.id);
        const full = t.text || "";
        const targetChars = Math.min(full.length, Math.ceil(full.length * p));
        if (targetChars > w.typedChars) {
          const ch = full[targetChars - 1];
          const pan = clamp(((t.x - this.vp.sx) / Math.max(1, this.vp.w)) * 1.6 - 0.8, -0.8, 0.8);
          if (targetChars - w.typedChars >= 1 && (targetChars % 2 === 1 || ch === " ")) {
            this.sfx.key(pan, ch === " ", this.simTime);
          }
          w.typedChars = targetChars;
          const body = node.querySelector(".t-body");
          if (body) body.textContent = full.slice(0, targetChars);
          // Heading font-size step-up polish for large display titles
          if (t.fontSize >= 28 && p < 0.85) {
            const stepped = lerp(Math.max(16, t.fontSize * 0.62), t.fontSize, easeOutCubic(p / 0.85));
            node.style.fontSize = `${round1(stepped)}px`;
          } else if (t.style && t.style.fontSize) {
            node.style.fontSize = t.style.fontSize;
          }
        }
        const progressX = t.x + Math.min(t.w, (targetChars / Math.max(1, full.length)) * t.w);
        w.x = progressX - this.vp.sx;
        w.y = t.y + Math.min(t.h * 0.6, (t.fontSize || 14) * 0.9) - this.vp.sy;
      } else if (t.kind === "line") {
        const lx = lerp(t.x1, t.x2, ep);
        const ly = lerp(t.y1, t.y2, ep);
        if (w.lineNode) {
          w.lineNode.setAttribute("x2", String(round1(lx)));
          w.lineNode.setAttribute("y2", String(round1(ly)));
        }
        w.x = lx - this.vp.sx;
        w.y = ly - this.vp.sy;
      }

      if (p >= 1) {
        this._finishWork(w);
      }
    }

    _finishWork(w) {
      const t = w.task;
      const pan = clamp(((t.x + t.w * 0.5 - this.vp.sx) / Math.max(1, this.vp.w)) * 1.6 - 0.8, -0.8, 0.8);
      const areaNorm = clamp((t.w * t.h) / Math.max(1, this.vp.w * this.vp.h * 0.45), 0, 1);
      const xNorm = clamp((t.x - this.vp.sx) / Math.max(1, this.vp.w), 0, 1);

      if (t.kind === "rect") {
        const node = this.itemNodes.get(t.id);
        if (node) {
          node.classList.remove("draft");
          node.classList.add("revealed");
          node.style.left = `${t.x}px`;
          node.style.top = `${t.y}px`;
          node.style.width = `${t.w}px`;
          node.style.height = `${t.h}px`;
          if (t.style) {
            for (const [k, v] of Object.entries(t.style)) {
              if (v != null) node.style[k] = v;
            }
          }
        }
        this.sfx.note(pan, areaNorm, xNorm, this.simTime);
      } else if (t.kind === "media") {
        const node = this.itemNodes.get(t.id);
        if (node) {
          node.style.width = `${t.w}px`;
          node.style.height = `${t.h}px`;
          const real = node.querySelector(".media-real");
          const ph = node.querySelector(".media-placeholder");
          if (real) real.style.clipPath = "inset(0 0 0% 0)";
          if (ph && (t.src || t.svgHtml)) ph.style.opacity = "0";
        }
        this.sfx.note(pan, areaNorm, xNorm, this.simTime);
      } else if (t.kind === "live3d") {
        const entry = w.live3dEntry;
        if (entry) {
          entry.node.style.width = `${t.w}px`;
          entry.node.style.height = `${t.h}px`;
          entry.buildProgress = 1;
          if (entry.hudChip) entry.hudChip.classList.add("done");
        }
        w.live3dEntry = null;
        this.sfx.note(pan, areaNorm, xNorm, this.simTime);
      } else if (t.kind === "livevideo") {
        const entry = w.liveVideoEntry;
        if (entry) {
          entry.node.style.width = `${t.w}px`;
          entry.node.style.height = `${t.h}px`;
          entry.mirrorCanvas.style.clipPath = "inset(0 0 0% 0)";
          if (entry.ph) entry.ph.style.opacity = "0";
          if (entry.hudChip) entry.hudChip.classList.add("done");
        }
        w.liveVideoEntry = null;
        this.sfx.note(pan, areaNorm, xNorm, this.simTime);
      } else if (t.kind === "text") {
        const node = this.itemNodes.get(t.id);
        if (node) {
          node.classList.remove("typing-box");
          const body = node.querySelector(".t-body");
          const caret = node.querySelector(".text-caret");
          if (body) body.textContent = t.text || "";
          if (caret) caret.remove();
          if (t.style && t.style.fontSize) node.style.fontSize = t.style.fontSize;
        }
      } else if (t.kind === "line") {
        if (w.lineNode) {
          w.lineNode.setAttribute("x2", String(t.x2));
          w.lineNode.setAttribute("y2", String(t.y2));
        }
        this.sfx.snap(pan, this.simTime);
      }

      if (w.marqueeEl) { w.marqueeEl.remove(); w.marqueeEl = null; }
      if (w.measureEl) { w.measureEl.remove(); w.measureEl = null; }
      w.lineNode = null;
      this.sfx.click(pan, false, this.simTime);

      t.state = "done";
      this.doneIds.add(t.id);
      this.doneCount++;
      w.task = null;
      w.stage = "idle";
      this._setWorkerTool(w, "arrow", "");

      if (!this._halfMarked && this.tasks.length >= 6 && this.doneCount >= Math.ceil(this.tasks.length * 0.5)) {
        this._halfMarked = true;
        this._mark("halfway", { done: this.doneCount, total: this.tasks.length });
      }
      if (typeof this.opts.onProgress === "function") {
        this.opts.onProgress(this.doneCount, this.tasks.length);
      }
    }

    _stepBoids(w, dt) {
      let sepX = 0, sepY = 0, aliX = 0, aliY = 0, cohX = 0, cohY = 0, neighbors = 0;
      for (const o of this.workers) {
        if (o === w || o.task) continue;
        const dx = w.x - o.x;
        const dy = w.y - o.y;
        const d = Math.hypot(dx, dy);
        if (d > 0.1 && d < 120) {
          neighbors++;
          cohX += o.x;
          cohY += o.y;
          aliX += o.vx;
          aliY += o.vy;
          if (d < 48) {
            sepX += (dx / d) * (48 - d);
            sepY += (dy / d) * (48 - d);
          }
        }
      }
      if (neighbors > 0) {
        cohX = (cohX / neighbors - w.x) * 0.8;
        cohY = (cohY / neighbors - w.y) * 0.8;
        aliX = (aliX / neighbors - w.vx) * 0.6;
        aliY = (aliY / neighbors - w.vy) * 0.6;
      }

      // Gentle pull toward mouse (or center orbit)
      const tx = this.mouse ? this.mouse.x : this.vp.w * 0.5 + Math.cos(this.simTime * 0.8 + w.id) * 140;
      const ty = this.mouse ? this.mouse.y : this.vp.h * 0.5 + Math.sin(this.simTime * 0.9 + w.id) * 90;
      const mdx = tx - w.x;
      const mdy = ty - w.y;
      const md = Math.hypot(mdx, mdy) || 1;
      const attract = md > 90 ? 1.2 : -1.8;

      w.vx += (sepX * 3.5 + aliX + cohX + (mdx / md) * 160 * attract) * dt;
      w.vy += (sepY * 3.5 + aliY + cohY + (mdy / md) * 160 * attract) * dt;

      // Soft viewport boundary steer
      const pad = 42;
      if (w.x < pad) w.vx += 320 * dt;
      if (w.x > this.vp.w - pad) w.vx -= 320 * dt;
      if (w.y < pad) w.vy += 320 * dt;
      if (w.y > this.vp.h - pad) w.vy -= 320 * dt;

      const spd = Math.hypot(w.vx, w.vy) || 1;
      const maxSpd = 220;
      if (spd > maxSpd) {
        w.vx = (w.vx / spd) * maxSpd;
        w.vy = (w.vy / spd) * maxSpd;
      }
      w.x += w.vx * dt;
      w.y += w.vy * dt;
    }

    _stepTour(dt) {
      if (!this.tour || this.isScoped || this.phase !== "build") return;
      const maxScroll = Math.max(0, this.blueprint.height - this.vp.h);
      if (this.vp.sy >= maxScroll - 2) return;

      const visiblePending = this.tasks.filter((t) => t.state !== "done" && t.y <= this.vp.sy + this.vp.h + 100).length;
      const targetSpeed = visiblePending <= 6 ? 260 : visiblePending <= 14 ? 110 : 18;
      this.tourScrollAcc += targetSpeed * this.speed * dt;
      if (this.tourScrollAcc >= 1) {
        const dy = Math.floor(this.tourScrollAcc);
        this.tourScrollAcc -= dy;
        window.scrollBy(0, dy);
        this._measureViewport();
        this._drawRulers();
      }
    }

    _updateHud() {
      if (!this.opts.hud) return;
      const total = this.tasks.length;
      const activeWorkers = this.workers.filter((w) => w.task).length;
      if (this.phase === "intro") {
        this.hudStatus.innerHTML = `<b>${this.workers.length}</b> 工蜂集结 · ${total} 图层`;
      } else if (this.phase === "build") {
        this.hudStatus.innerHTML = `<b>${activeWorkers || this.workers.length}</b> 工蜂作业 · <b>${this.doneCount}</b> / ${total}`;
      } else if (this.phase === "complete") {
        this.hudStatus.innerHTML = `构建完成 · <b>${total}</b> 图层 · <b>${round1(this.completeAt || this.simTime)}s</b>`;
      }
      const pct = total ? Math.round((this.doneCount / total) * 100) : 100;
      this.hudBar.style.width = `${pct}%`;
    }

    _syncLive3D() {
      if (!this.live3dViews.length) return;
      for (const entry of this.live3dViews) {
        if (entry.scene3d && !entry.scene3d.dead) {
          entry.scene3d.renderAt(this.simTime, entry.buildProgress);
        }
        const src = entry.task.sourceCanvas;
        if (src && src.width > 0 && src.height > 0 && entry.mirrorCtx) {
          entry.mirrorCtx.clearRect(0, 0, entry.mirrorCanvas.width, entry.mirrorCanvas.height);
          try {
            entry.mirrorCtx.drawImage(src, 0, 0, entry.mirrorCanvas.width, entry.mirrorCanvas.height);
          } catch (_) {}
        }
      }
    }

    _syncLiveVideos() {
      if (!this.liveVideoViews.length) return;
      for (const entry of this.liveVideoViews) {
        const vid = entry.task.sourceVideo;
        if (!vid || vid.readyState < 2 || !vid.videoWidth || !entry.mirrorCtx) continue;
        const cw = entry.mirrorCanvas.width;
        const ch = entry.mirrorCanvas.height;
        const vw = vid.videoWidth;
        const vh = vid.videoHeight;
        // object-fit: cover aspect crop
        const srcAspect = vw / vh;
        const dstAspect = cw / ch;
        let sx = 0, sy = 0, sw = vw, sh = vh;
        if (entry.task.objectFit !== "contain") {
          if (srcAspect > dstAspect) {
            sw = vh * dstAspect;
            sx = (vw - sw) * 0.5;
          } else {
            sh = vw / dstAspect;
            sy = (vh - sh) * 0.5;
          }
        }
        entry.mirrorCtx.clearRect(0, 0, cw, ch);
        try {
          entry.mirrorCtx.drawImage(vid, sx, sy, sw, sh, 0, 0, cw, ch);
        } catch (_) {}
      }
    }

    /**
     * Deterministic frame seek helper for headless video rendering (`render-video.mjs`).
     * Locks every `<video data-swarm-live>` element to exact `simTime % duration`.
     */
    async seekLiveVideos() {
      if (!this.liveVideoViews.length) return;
      await Promise.all(this.liveVideoViews.map((entry) => {
        const vid = entry.task.sourceVideo;
        if (!vid || !Number.isFinite(vid.duration) || vid.duration <= 0.05) return Promise.resolve();
        const target = this.simTime % vid.duration;
        if (Math.abs(vid.currentTime - target) < 0.008) return Promise.resolve();
        return new Promise((resolve) => {
          const timer = setTimeout(resolve, 250);
          const done = () => { clearTimeout(timer); resolve(); };
          vid.addEventListener("seeked", done, { once: true });
          try { vid.currentTime = target; } catch (_) { done(); }
        });
      }));
      this._syncLiveVideos();
    }

    _renderWorkers() {
      this._syncLive3D();
      this._syncLiveVideos();
      for (const w of this.workers) {
        w.el.style.transform = `translate3d(${round1(w.x)}px, ${round1(w.y)}px, 0)`;
      }
    }

    /**
     * Advance simulation by fixed dt seconds. Used both by rAF and deterministic video renderer.
     */
    stepFixed(dt) {
      if (this.dead || this.paused) return this.getState();
      const stepDt = Math.max(0.001, Math.min(0.08, dt));
      this.simTime += stepDt;

      // 1. Intro Orbit Phase
      if (this.phase === "intro") {
        const cx = this.vp.w * 0.5;
        const cy = this.vp.h * 0.5;
        for (const w of this.workers) {
          w.orbitAngle += w.orbitSpeed * stepDt * this.speed;
          w.x = cx + Math.cos(w.orbitAngle) * w.orbitRadius;
          w.y = cy + Math.sin(w.orbitAngle) * (w.orbitRadius * 0.72);
        }
        if (this.simTime >= this.opts.introDuration / Math.max(0.5, this.speed)) {
          this.phase = "build";
          this.introCore.classList.add("gone");
          this._spawnGuides();
          if (this.diagnostics) this._renderDiagnostics();
          this._mark("build_start");
        }
      }

      // 2. Active Build Phase
      if (this.phase === "build") {
        // Dynamically scale worker count up to max if backlog is high
        const pending = this.tasks.length - this.doneCount;
        if (pending > this.workers.length * 3 && this.workers.length < (this.opts.agents.max || 20)) {
          this.workers.push(this._createWorker(this.workers.length));
        }

        for (const w of this.workers) {
          if (!w.task) {
            const next = this._pickNextTask(w);
            if (next) {
              this._assignTask(w, next);
            } else {
              this._stepBoids(w, stepDt);
            }
          }
          if (w.task) {
            if (w.stage === "move") {
              w.stageT += stepDt * this.speed;
              const u = clamp(w.stageT / Math.max(0.05, w.stageDur), 0, 1);
              const e = easeInOutCubic(u);
              const inv = 1 - e;
              w.x = inv * inv * w.fromX + 2 * inv * e * w.ctrlX + e * e * w.toX;
              w.y = inv * inv * w.fromY + 2 * inv * e * w.ctrlY + e * e * w.toY;
              if (u >= 1) this._beginWork(w);
            } else if (w.stage === "work") {
              this._stepWork(w, stepDt);
            }
          }
        }

        this._stepTour(stepDt);

        if (!this.opts.liveStream && this.doneCount >= this.tasks.length) {
          this.phase = "complete";
          this.completeAt = this.simTime;
          if (!this.diagnostics) {
            for (const g of this.guideNodes) g.classList.add("settled");
          }
          this.sfx.finale(this.simTime);
          this._mark("build_complete", { totalTasks: this.tasks.length });
          if (typeof this.opts.onComplete === "function") {
            this.opts.onComplete({
              duration: round1(this.simTime),
              tasks: this.tasks.length,
              workers: this.workers.length,
              markers: this.markers,
            });
          }
          if (this.opts.autoGoLive && !this.opts.deterministic) {
            setTimeout(() => { if (!this.dead) this.goLive(); }, this.opts.goLiveDelayMs);
          }
        }
      }

      // 3. Finale Boids Flocking Phase
      if (this.phase === "complete") {
        for (const w of this.workers) {
          this._stepBoids(w, stepDt);
        }
      }

      this._renderWorkers();
      this._updateHud();
      return this.getState();
    }

    _rafLoop(now) {
      if (this.dead) return;
      const dt = Math.min(0.05, Math.max(0.001, (now - this._lastRaf) / 1000));
      this._lastRaf = now;
      this.stepFixed(dt);
      this._rafId = requestAnimationFrame((t) => this._rafLoop(t));
    }

    getState() {
      return {
        phase: this.phase,
        simTime: round1(this.simTime * 1000) / 1000,
        done: this.doneCount,
        total: this.tasks.length,
        completeAt: this.completeAt,
        workers: this.workers.length,
        markers: this.markers,
        sfxCount: this.sfx.log.length,
      };
    }

    getSfxLog() {
      return this.sfx.log.slice();
    }

    async renderAudioWavBase64(sampleRate = 48000) {
      const bytes = await SoundEngine.renderOfflineWav(this.sfx.log, this.simTime, sampleRate);
      let bin = "";
      const chunk = 0x8000;
      for (let i = 0; i < bytes.length; i += chunk) {
        bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
      }
      return btoa(bin);
    }

    setDiagnostics(on) {
      this.diagnostics = Boolean(on);
      this._renderDiagnostics();
      this._syncHudButtons();
    }

    replay() {
      const savedOpts = Object.assign({}, this.opts, { speed: this.speed, tour: this.tour, diagnostics: this.diagnostics });
      this.destroy(false);
      return new SwarmSession(savedOpts);
    }

    goLive() {
      if (this.dead) return;
      this._mark("go_live");
      this.phase = "live";
      if (typeof this.opts.onGoLive === "function") this.opts.onGoLive();
      this.destroy(true);
    }

    destroy(fade = false) {
      if (this.dead) return;
      this.dead = true;
      if (this._rafId) cancelAnimationFrame(this._rafId);
      for (const u of this._unbinds) u();
      this._unbinds = [];
      for (const entry of this.live3dViews || []) {
        if (entry.scene3d && !entry.scene3d.dead) {
          entry.scene3d.externalClock = false;
          entry.scene3d.setBuildProgress(1);
        }
      }
      this.live3dViews = [];
      for (const { el, prev } of this._hiddenSourceEls) el.style.visibility = prev;
      this._hiddenSourceEls = [];
      if (this._prevTargetPos !== undefined && this.targetEl) {
        this.targetEl.style.position = this._prevTargetPos;
      }
      this.sfx.close();
      if (this.host) {
        if (fade) {
          this.host.style.opacity = "0";
          setTimeout(() => this.host && this.host.remove(), 460);
        } else {
          this.host.remove();
        }
      }
    }
  }

  // ------------------------------------------------------------------ Built-in Worker-Bee Skill Hub
  // Allows any page or agent loading `swarm-core.js` to invoke Optical 3D PBR, GLB Studio,
  // Scroll-Scrubbed Cycles Sequences, Canvas 2D fallback, or Live Video via `SwarmVisual.use(...)`.

  const _scriptBaseUrl = (() => {
    try {
      const cur = document.currentScript && document.currentScript.src;
      if (cur) return cur.slice(0, cur.lastIndexOf("/") + 1);
      const scripts = document.querySelectorAll('script[src*="swarm-core.js"]');
      if (scripts.length) {
        const s = scripts[scripts.length - 1].src;
        return s.slice(0, s.lastIndexOf("/") + 1);
      }
    } catch (_) {}
    return "./";
  })();

  const _loadedScripts = new Map();
  function _loadClassicScript(url) {
    if (_loadedScripts.has(url)) return _loadedScripts.get(url);
    const p = new Promise((resolve, reject) => {
      const s = document.createElement("script");
      s.src = url;
      s.async = true;
      s.onload = () => resolve();
      s.onerror = (e) => reject(new Error(`Failed to load ${url}`));
      document.head.appendChild(s);
    });
    _loadedScripts.set(url, p);
    return p;
  }

  const SKILL_REGISTRY = new Map();

  function registerSkill(name, handler, meta = {}) {
    SKILL_REGISTRY.set(name, {
      name,
      handler,
      tier: meta.tier || "runtime",
      description: meta.description || "",
      presets: meta.presets || [],
    });
  }

  const _rootWin = typeof window !== "undefined" ? window : globalThis;

  // Skill 1: Optical Studio v2.0 (Three.js WebGL2 PBR + GTAO + 56-Tap Vogel Bokeh)
  registerSkill(
    "optical-3d",
    async (target, opts = {}) => {
      if (!_rootWin.Swarm3DPBR) {
        try {
          const mod = await import(`${_scriptBaseUrl}swarm-3d-pbr.js`);
          if (mod && mod.Swarm3DPBR) _rootWin.Swarm3DPBR = mod.Swarm3DPBR;
        } catch (err) {
          console.warn(
            "[SwarmVisual] Optical Studio v2.0 requires `<script type=\"importmap\">` mapping \"three\" & \"three/addons/\". Falling back to lightweight Canvas 2D 3D (`swarm-3d.js`).",
            err && err.message ? err.message : err
          );
          if (!_rootWin.Swarm3D) await _loadClassicScript(`${_scriptBaseUrl}swarm-3d.js`);
          const fallbackMap = { "hero-strands": "bio-strands", "tech-morph": "bio-morph", "hive-core": "hive-core" };
          return _rootWin.Swarm3D.mount(target, Object.assign({}, opts, { preset: fallbackMap[opts.preset] || opts.preset || "bio-strands" }));
        }
      }
      return _rootWin.Swarm3DPBR.mount(target, opts);
    },
    {
      tier: "Tier-1A",
      description: "Three.js r187 WebGL2 PBR + Studio Negative-Fill Glass + GTAO + 56-Tap F/1.8 Optical Bokeh",
      presets: ["hero-strands", "tech-morph", "hive-core", "glb"],
    }
  );

  // Skill 2: External Sculpted .GLB / Draco Asset Optical Stage
  registerSkill(
    "glb-studio",
    async (target, opts = {}) => {
      return useSkill("optical-3d", target, Object.assign({}, opts, { preset: "glb" }));
    },
    {
      tier: "Tier-1B",
      description: "Loads external Blender/C4D/Tripo3D/Hunyuan3D .glb/.gltf models into the Optical PBR + Bokeh stage",
      presets: ["glb"],
    }
  );

  // Skill 3: Apple/Glyphic-Style 60fps Scroll-Scrubbed & Looping Frame Sequence Player (Blender Cycles / Octane)
  registerSkill(
    "scroll-seq",
    async (target, opts = {}) => {
      if (!_rootWin.SwarmScrollSeq) {
        await _loadClassicScript(`${_scriptBaseUrl}swarm-scroll-seq.js`);
      }
      return _rootWin.SwarmScrollSeq.mount(target, opts);
    },
    {
      tier: "Tier-2",
      description: "High-precision 60fps looping / scroll-scrubbed canvas frame sequence player for Blender Cycles & Octane renders",
      presets: ["loop", "pingpong", "scroll", "manual"],
    }
  );

  // Skill 4: Lightweight Zero-Importmap Canvas 2D Procedural 3D Fallback
  registerSkill(
    "canvas-3d",
    async (target, opts = {}) => {
      if (!_rootWin.Swarm3D || _rootWin.Swarm3D === _rootWin.Swarm3DPBR) {
        await _loadClassicScript(`${_scriptBaseUrl}swarm-3d.js`);
      }
      return _rootWin.Swarm3D.mount(target, opts);
    },
    {
      tier: "Fallback",
      description: "Zero-dependency 2D canvas procedural 3D fallback",
      presets: ["bio-strands", "bio-morph", "hive-core"],
    }
  );

  // Skill 5: Live Video Layer Helper (`<video data-swarm-live>`)
  registerSkill(
    "live-video",
    async (target, opts = {}) => {
      const el = typeof target === "string" ? document.querySelector(target) : target;
      if (!el) throw new Error("SwarmVisual live-video: element not found");
      el.setAttribute("data-swarm-live", "video");
      if (opts.src) el.src = opts.src;
      if (opts.poster) el.poster = opts.poster;
      el.muted = true;
      el.loop = opts.loop !== false;
      el.playsInline = true;
      el.autoplay = opts.autoplay !== false;
      try { await el.play(); } catch (_) {}
      return el;
    },
    {
      tier: "Tier-3",
      description: "Seamless looping AI / Cycles MP4 video layer natively synced with Swarm wireframe reveal",
      presets: ["loop-mp4"],
    }
  );

  async function useSkill(name, target, opts = {}) {
    const entry = SKILL_REGISTRY.get(name);
    if (!entry) {
      throw new Error(`SwarmVisual: unknown skill "${name}". Available: ${Array.from(SKILL_REGISTRY.keys()).join(", ")}`);
    }
    return entry.handler(target, opts);
  }

  /**
   * Declarative auto-mount for all elements annotated with `data-swarm-skill="..."`
   * Example: `<canvas data-swarm-skill="optical-3d" data-preset="hero-strands" data-palette="bio-light"></canvas>`
   */
  async function autoMountSkills(root = document) {
    const nodes = Array.from((root || document).querySelectorAll("[data-swarm-skill]"));
    const mounted = [];
    for (const el of nodes) {
      const skillName = el.getAttribute("data-swarm-skill");
      const opts = {
        preset: el.getAttribute("data-preset") || el.getAttribute("data-swarm-3d") || undefined,
        palette: el.getAttribute("data-palette") || undefined,
        modelUrl: el.getAttribute("data-model-url") || undefined,
        pattern: el.getAttribute("data-pattern") || undefined,
        count: el.getAttribute("data-count") ? Number(el.getAttribute("data-count")) : undefined,
        mode: el.getAttribute("data-mode") || undefined,
        fps: el.getAttribute("data-fps") ? Number(el.getAttribute("data-fps")) : undefined,
        bokeh: el.getAttribute("data-bokeh") !== "false",
        gtao: el.getAttribute("data-gtao") !== "false",
        src: el.getAttribute("data-src") || undefined,
        poster: el.getAttribute("data-poster") || undefined,
      };
      // Strip undefined keys cleanly
      Object.keys(opts).forEach((k) => { if (opts[k] === undefined) delete opts[k]; });
      const instance = await useSkill(skillName, el, opts);
      mounted.push({ skill: skillName, el, instance });
    }
    return mounted;
  }

  function listSkills() {
    return Array.from(SKILL_REGISTRY.values()).map(({ name, tier, description, presets }) => ({
      name,
      tier,
      description,
      presets,
    }));
  }

  return {
    VERSION,
    THEMES,
    SQUADS,
    SoundEngine,
    scanDOM,
    skills: {
      list: listSkills,
      register: registerSkill,
      use: useSkill,
      autoMount: autoMountSkills,
    },
    registerSkill,
    use: useSkill,
    autoMountSkills,
    mount3D(target, opts) {
      return useSkill("optical-3d", target, opts);
    },
    mountGLB(target, modelUrl, opts = {}) {
      return useSkill("glb-studio", target, Object.assign({ modelUrl }, opts));
    },
    mountSequence(target, opts) {
      return useSkill("scroll-seq", target, opts);
    },
    mount(options) {
      return new SwarmSession(options);
    },
  };
});
