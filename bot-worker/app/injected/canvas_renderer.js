/**
 * Self-Hosted AI Interviewer Bot — Virtual On-Screen Question Display & MediaStream Hook.
 *
 * Injected via Playwright `addInitScript` BEFORE page scripts execute.
 * - Renders a 1280x720 HD Question Card with live ticking countdown timer on an offscreen HTML5 Canvas.
 * - Intercepts `navigator.mediaDevices.getUserMedia` and `getDisplayMedia` so Zoom Web, Google Meet,
 *   and Microsoft Teams receive the live Canvas stream as the bot's real camera / screen-share feed.
 * - Cross-platform: requires ZERO virtual webcam drivers (no OBS, no v4l2loopback).
 */
(() => {
  if (window.__AI_INTERVIEWER_DISPLAY__) return;

  const WIDTH = 1280;
  const HEIGHT = 720;
  const FPS = 10;

  const state = {
    mode: "welcome", // "welcome" | "question" | "transition" | "completed"
    brandTitle: "Eklakhya Interview Panel",
    candidateName: "Candidate",
    topic: "Technical Assessment",
    questionIndex: 0,
    totalQuestions: 10,
    questionText: "Welcome! Your Technical Interview is about to begin.",
    subtitle: "Speak clearly into your microphone. Use chat commands to navigate.",
    statusText: "Initializing interview session...",
    transitionIcon: "✅",
    transitionColor: "#10b981",
    timeLimitSec: 300,
    deadlineMs: 0,
    pausedRemainingSec: null,
    finalScore: null,
  };

  let canvas = null;
  let ctx = null;
  let masterVideoStream = null;
  let adminDisplayStream = null;
  let silentAudioStream = null;
  let micAudioCtx = null;
  let micDest = null;
  let talkGain = null;
  let talkSource = null;
  let talkSinkEl = null;
  let talkActive = false;
  let talkNextPlayTime = 0;
  let renderTimer = null;
  let frameCount = 0;
  let displayShareRequests = 0;
  const activeDisplayTracks = new Set();

  function registerDisplayTrack(track) {
    if (!track) return;
    activeDisplayTracks.add(track);
    const cleanup = () => {
      activeDisplayTracks.delete(track);
    };
    try {
      if (typeof track.addEventListener === "function") {
        track.addEventListener("ended", cleanup, { once: true });
      }
      if (typeof track.stop === "function") {
        const origStop = track.stop.bind(track);
        track.stop = () => {
          cleanup();
          return origStop();
        };
      }
    } catch (e) {}
  }

  function ensureCanvas() {
    if (canvas && ctx) return true;
    if (typeof document === "undefined") return false;
    canvas = document.createElement("canvas");
    canvas.width = WIDTH;
    canvas.height = HEIGHT;
    canvas.setAttribute("data-ai-bot-display", "true");
    canvas.__isAiInterviewerBot = true;
    canvas.id = "ai-interviewer-display-canvas";
    // Use alpha: true (BGRA/RGBA) — { alpha: false } emits BGRX on headless Chromium, which Zoom SDK's WASM sharer drops.
    ctx = canvas.getContext("2d", { alpha: true });
    startRenderLoop();
    return true;
  }

  function ensureMicGraph() {
    if (micAudioCtx && micDest && talkGain) {
      if (micAudioCtx.state === "suspended") {
        micAudioCtx.resume().catch(() => {});
      }
      return true;
    }
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      micAudioCtx = new AudioCtx();
      micAudioCtx.__AI_BOT_INTERNAL_CTX__ = true;
      micDest = micAudioCtx.createMediaStreamDestination();
      micDest.stream.__isAiInterviewerBot = true;

      const osc = micAudioCtx.createOscillator();
      const idleGain = micAudioCtx.createGain();
      idleGain.gain.value = 0.00001; // Virtually silent keep-alive signal
      osc.connect(idleGain);
      idleGain.connect(micDest);
      osc.start();

      talkGain = micAudioCtx.createGain();
      talkGain.gain.value = talkActive ? 1.0 : 0.0;
      talkGain.connect(micDest);

      silentAudioStream = micDest.stream;
      return true;
    } catch (e) {
      return false;
    }
  }

  function getSilentAudioTrack() {
    try {
      if (!ensureMicGraph()) return null;
      const track = silentAudioStream ? silentAudioStream.getAudioTracks()[0] : null;
      if (!track) return null;
      const cloned = track.clone();
      cloned.__isAiInterviewerBot = true;
      return cloned;
    } catch (e) {
      return null;
    }
  }

  function attachTalkAudioStream(incomingStream) {
    if (!incomingStream || !ensureMicGraph()) return false;
    try {
      incomingStream.__isAiInterviewerBot = true;
      if (typeof incomingStream.getAudioTracks === "function") {
        incomingStream.getAudioTracks().forEach((t) => { t.__isAiInterviewerBot = true; });
      }
      if (talkSource) {
        try { talkSource.disconnect(); } catch (_) {}
        talkSource = null;
      }
      if (!talkSinkEl) {
        talkSinkEl = document.createElement("audio");
        talkSinkEl.muted = true;
        talkSinkEl.autoplay = true;
        talkSinkEl.playsInline = true;
        talkSinkEl.__isAiInterviewerBot = true;
        talkSinkEl.style.display = "none";
      }
      if (typeof document !== "undefined" && document.body && !talkSinkEl.isConnected) {
        document.body.appendChild(talkSinkEl);
      }
      talkSinkEl.srcObject = incomingStream;
      talkSinkEl.play().catch(() => {});

      talkSource = micAudioCtx.createMediaStreamSource(incomingStream);
      talkSource.connect(talkGain);
      return true;
    } catch (e) {
      return false;
    }
  }

  function setTalkActive(active) {
    talkActive = !!active;
    if (!talkActive) {
      talkNextPlayTime = 0;
    }
    try {
      if (micAudioCtx && micAudioCtx.state === "suspended") {
        micAudioCtx.resume().catch(() => {});
      }
      if (talkGain && micAudioCtx) {
        talkGain.gain.setValueAtTime(talkActive ? 1.0 : 0.0, micAudioCtx.currentTime);
      }
    } catch (e) {}
    return talkActive;
  }

  function pushTalkPcm(b64, sampleRate = 16000) {
    if (!b64 || !ensureMicGraph() || !micAudioCtx || !talkGain) return { ok: false };
    try {
      if (micAudioCtx.state === "suspended") {
        micAudioCtx.resume().catch(() => {});
      }
      if (talkActive) {
        talkGain.gain.setValueAtTime(1.0, micAudioCtx.currentTime);
      }
      const bin = atob(b64);
      const len = bin.length;
      const bytes = new Uint8Array(len);
      for (let i = 0; i < len; i++) {
        bytes[i] = bin.charCodeAt(i);
      }
      const sampleCount = Math.floor(bytes.byteLength / 2);
      if (sampleCount <= 0) return { ok: false };
      const view = new DataView(bytes.buffer, bytes.byteOffset, sampleCount * 2);
      const floats = new Float32Array(sampleCount);
      for (let i = 0; i < sampleCount; i++) {
        floats[i] = view.getInt16(i * 2, true) / 32768.0;
      }
      const sr = sampleRate && sampleRate > 0 ? sampleRate : 16000;
      const buf = micAudioCtx.createBuffer(1, sampleCount, sr);
      buf.copyToChannel(floats, 0);
      const src = micAudioCtx.createBufferSource();
      src.buffer = buf;
      src.connect(talkGain);
      const now = micAudioCtx.currentTime;
      if (talkNextPlayTime < now || talkNextPlayTime - now > 0.45) {
        talkNextPlayTime = now + 0.03;
      }
      src.start(talkNextPlayTime);
      talkNextPlayTime += buf.duration;
      return { ok: true, samples: sampleCount };
    } catch (e) {
      return { ok: false, error: String(e) };
    }
  }

  const rawTrackLabelGetter = (() => {
    try {
      if (typeof MediaStreamTrack !== "undefined" && MediaStreamTrack.prototype) {
        const desc = Object.getOwnPropertyDescriptor(MediaStreamTrack.prototype, "label");
        return desc && typeof desc.get === "function" ? desc.get : null;
      }
    } catch (e) {}
    return null;
  })();

  const botTrackIds = (() => {
    if (typeof Set === "undefined") return null;
    if (!window.__AI_BOT_TRACK_IDS__) window.__AI_BOT_TRACK_IDS__ = new Set();
    return window.__AI_BOT_TRACK_IDS__;
  })();

  const botTrackLabels = (() => {
    if (typeof Set === "undefined") return null;
    if (!window.__AI_BOT_TRACK_LABELS__) window.__AI_BOT_TRACK_LABELS__ = new Set();
    return window.__AI_BOT_TRACK_LABELS__;
  })();

  function registerBotTrack(t, surface = "camera") {
    if (!t) return t;
    const isDisplay = surface === "display";
    const desiredLabel = isDisplay ? "AI Interviewer Question Screen" : "AI Interviewer Display Camera";
    try {
      if (rawTrackLabelGetter) {
        const nativeLbl = String(rawTrackLabelGetter.call(t) || "").trim();
        if (nativeLbl && nativeLbl.toLowerCase() !== "remote video" && botTrackLabels) {
          botTrackLabels.add(nativeLbl);
        }
      }
    } catch (e) {}
    try {
      if (t.id && botTrackIds) botTrackIds.add(String(t.id));
    } catch (e) {}
    try {
      t.__isAiInterviewerBot = true;
    } catch (e) {}
    try {
      Object.defineProperty(t, "label", {
        value: desiredLabel,
        writable: false,
        configurable: true,
      });
      Object.defineProperty(t, "__isAiInterviewerBot", {
        value: true,
        writable: false,
        configurable: true,
      });
    } catch (e) {}
    return t;
  }

  function isKnownBotTrack(t) {
    if (!t) return false;
    if (t.__isAiInterviewerBot) return true;
    if (t.id && botTrackIds && botTrackIds.has(String(t.id))) return true;
    try {
      const lbl = String(t.label || "");
      if (lbl.includes("AI Interviewer")) return true;
      if (lbl && lbl.toLowerCase() !== "remote video" && botTrackLabels && botTrackLabels.has(lbl)) return true;
    } catch (e) {}
    try {
      const st = typeof t.getSettings === "function" ? t.getSettings() : null;
      if (st && st.deviceId === "ai-interviewer-virtual-cam") return true;
    } catch (e) {}
    return false;
  }

  try {
    if (
      typeof MediaStreamTrack !== "undefined" &&
      MediaStreamTrack.prototype &&
      typeof MediaStreamTrack.prototype.clone === "function" &&
      !window.__AI_BOT_CLONE_PATCHED__
    ) {
      window.__AI_BOT_CLONE_PATCHED__ = true;
      const origTrackClone = MediaStreamTrack.prototype.clone;
      MediaStreamTrack.prototype.clone = function () {
        const clonedTrack = origTrackClone.apply(this, arguments);
        if (this && isKnownBotTrack(this) && clonedTrack) {
          const isDisp = String(this.label || "").includes("Question Screen");
          registerBotTrack(clonedTrack, isDisp ? "display" : "camera");
        }
        return clonedTrack;
      };
    }
  } catch (e) {}

  function getCanvasVideoTrack(surface = "camera") {
    ensureCanvas();
    if (!canvas) return null;
    // Draw at least one frame before capturing
    renderFrame();
    if (!masterVideoStream) {
      masterVideoStream = canvas.captureStream(FPS);
      masterVideoStream.__isAiInterviewerBot = true;
    }
    const track = masterVideoStream.getVideoTracks()[0];
    if (!track) return null;
    registerBotTrack(track, surface);
    const cloned = track.clone();
    const isDisplay = surface === "display";
    try {
      cloned.contentHint = isDisplay ? "text" : "detail";
    } catch (e) {}
    // Spoof track settings so WebRTC clients preserve sharp 1280x720 spatial text quality
    const origGetSettings = cloned.getSettings ? cloned.getSettings.bind(cloned) : () => ({});
    cloned.getSettings = () => ({
      ...origGetSettings(),
      width: WIDTH,
      height: HEIGHT,
      frameRate: FPS,
      ...(isDisplay
        ? { displaySurface: "monitor", logicalSurface: true, cursor: "never" }
        : { deviceId: "ai-interviewer-virtual-cam" }),
    });
    if (typeof cloned.applyConstraints === "function") {
      cloned.applyConstraints = async () => {};
    }
    registerBotTrack(cloned, surface);
    return cloned;
  }

  function drawRoundedRect(c, x, y, w, h, r) {
    const radius = Math.min(r, w / 2, h / 2);
    c.beginPath();
    c.moveTo(x + radius, y);
    c.arcTo(x + w, y, x + w, y + h, radius);
    c.arcTo(x + w, y + h, x, y + h, radius);
    c.arcTo(x, y + h, x, y, radius);
    c.arcTo(x, y, x + w, y, radius);
    c.closePath();
  }

  function wrapLines(c, text, maxWidth) {
    const paragraphs = String(text || "").split("\n");
    const lines = [];
    for (const para of paragraphs) {
      if (!para.trim()) {
        lines.push("");
        continue;
      }
      const words = para.split(/\s+/);
      let current = "";
      for (const word of words) {
        const test = current ? current + " " + word : word;
        if (c.measureText(test).width <= maxWidth) {
          current = test;
        } else {
          if (current) lines.push(current);
          // Break ultra-long tokens if needed
          if (c.measureText(word).width > maxWidth) {
            let chunk = "";
            for (const ch of word) {
              if (c.measureText(chunk + ch).width > maxWidth) {
                lines.push(chunk);
                chunk = ch;
              } else {
                chunk += ch;
              }
            }
            current = chunk;
          } else {
            current = word;
          }
        }
      }
      if (current) lines.push(current);
    }
    return lines;
  }

  function formatTime(sec) {
    const clamped = Math.max(0, Math.ceil(sec));
    const m = Math.floor(clamped / 60);
    const s = clamped % 60;
    return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }

  function getRemainingSec() {
    if (state.pausedRemainingSec !== null && state.pausedRemainingSec !== undefined) {
      return Math.max(0, state.pausedRemainingSec);
    }
    if (!state.deadlineMs) return state.timeLimitSec;
    return Math.max(0, (state.deadlineMs - Date.now()) / 1000);
  }

  function renderFrame() {
    if (!ctx) return;
    frameCount++;

    // 1. Background gradient
    const bg = ctx.createLinearGradient(0, 0, WIDTH, HEIGHT);
    bg.addColorStop(0, "#090e1a");
    bg.addColorStop(0.55, "#0f172a");
    bg.addColorStop(1, "#131c33");
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, WIDTH, HEIGHT);

    // Subtle decorative ambient glows
    const glow1 = ctx.createRadialGradient(200, 120, 20, 200, 120, 420);
    glow1.addColorStop(0, "rgba(79, 70, 229, 0.16)");
    glow1.addColorStop(1, "rgba(79, 70, 229, 0)");
    ctx.fillStyle = glow1;
    ctx.fillRect(0, 0, WIDTH, HEIGHT);

    const glow2 = ctx.createRadialGradient(WIDTH - 180, HEIGHT - 120, 20, WIDTH - 180, HEIGHT - 120, 380);
    glow2.addColorStop(0, "rgba(14, 165, 233, 0.14)");
    glow2.addColorStop(1, "rgba(14, 165, 233, 0)");
    ctx.fillStyle = glow2;
    ctx.fillRect(0, 0, WIDTH, HEIGHT);

    // Safe-zone margins (important for Meet/Teams dynamic tile cropping)
    const PAD_X = 64;
    const PAD_Y = 44;

    // 2. Top Header Bar
    // Live pulsing dot
    const pulse = 0.55 + 0.45 * Math.sin(frameCount * 0.25);
    ctx.beginPath();
    ctx.arc(PAD_X + 10, PAD_Y + 18, 7, 0, Math.PI * 2);
    ctx.fillStyle = `rgba(34, 197, 94, ${pulse.toFixed(2)})`;
    ctx.fill();

    // Brand Title
    ctx.font = "700 22px 'Segoe UI', Roboto, Arial, sans-serif";
    ctx.fillStyle = "#f8fafc";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(String(state.brandTitle || "AI Interview Panel").slice(0, 38), PAD_X + 28, PAD_Y + 18);

    // Candidate Name Pill
    ctx.font = "600 16px 'Segoe UI', Roboto, Arial, sans-serif";
    const candLabel = `Candidate: ${String(state.candidateName || "Candidate").slice(0, 34)}`;
    ctx.fillStyle = "#cbd5e1";
    ctx.fillText(candLabel, PAD_X + 28, PAD_Y + 46);

    // Right-side Topic + Question Progress Badges
    const qBadgeText =
      state.mode === "question"
        ? `QUESTION ${state.questionIndex + 1} OF ${state.totalQuestions}`
        : state.mode === "completed"
        ? "SESSION COMPLETE"
        : state.mode === "transition"
        ? "SAVING RESPONSE"
        : "READY TO START";

    ctx.font = "700 16px 'Segoe UI', Roboto, Arial, sans-serif";
    const qBadgeW = ctx.measureText(qBadgeText).width + 36;
    const qBadgeX = WIDTH - PAD_X - qBadgeW;
    drawRoundedRect(ctx, qBadgeX, PAD_Y + 4, qBadgeW, 38, 19);
    ctx.fillStyle = state.mode === "completed" ? "rgba(16, 185, 129, 0.2)" : "rgba(99, 102, 241, 0.22)";
    ctx.fill();
    ctx.strokeStyle = state.mode === "completed" ? "#10b981" : "#6366f1";
    ctx.lineWidth = 1.5;
    ctx.stroke();

    ctx.fillStyle = state.mode === "completed" ? "#34d399" : "#a5b4fc";
    ctx.textAlign = "center";
    ctx.fillText(qBadgeText, qBadgeX + qBadgeW / 2, PAD_Y + 23);

    // Topic pill to the left of Q badge
    if (state.topic) {
      const topicText = state.topic.toUpperCase().slice(0, 28);
      ctx.font = "600 14px 'Segoe UI', Roboto, Arial, sans-serif";
      const tBadgeW = ctx.measureText(topicText).width + 28;
      const tBadgeX = qBadgeX - tBadgeW - 14;
      drawRoundedRect(ctx, tBadgeX, PAD_Y + 6, tBadgeW, 34, 17);
      ctx.fillStyle = "rgba(30, 41, 59, 0.85)";
      ctx.fill();
      ctx.strokeStyle = "#334155";
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.fillStyle = "#38bdf8";
      ctx.fillText(topicText, tBadgeX + tBadgeW / 2, PAD_Y + 23);
    }

    // 3. Main Center Card
    const cardX = PAD_X;
    const cardY = 122;
    const cardW = WIDTH - PAD_X * 2;
    const cardH = 446;

    drawRoundedRect(ctx, cardX, cardY, cardW, cardH, 24);
    ctx.fillStyle = "rgba(15, 23, 42, 0.96)";
    ctx.fill();
    ctx.strokeStyle = "rgba(148, 163, 184, 0.32)";
    ctx.lineWidth = 2;
    ctx.stroke();

    // Accent strip on top of card
    ctx.save();
    drawRoundedRect(ctx, cardX, cardY, cardW, cardH, 24);
    ctx.clip();
    const stripGrad = ctx.createLinearGradient(cardX, cardY, cardX + cardW, cardY);
    if (state.mode === "completed") {
      stripGrad.addColorStop(0, "#10b981");
      stripGrad.addColorStop(1, "#06b6d4");
    } else if (state.mode === "transition") {
      stripGrad.addColorStop(0, state.transitionColor || "#10b981");
      stripGrad.addColorStop(1, "#38bdf8");
    } else {
      stripGrad.addColorStop(0, "#6366f1");
      stripGrad.addColorStop(0.5, "#38bdf8");
      stripGrad.addColorStop(1, "#818cf8");
    }
    ctx.fillStyle = stripGrad;
    ctx.fillRect(cardX, cardY, cardW, 6);
    ctx.restore();

    // Render Card Body based on mode
    if (state.mode === "question") {
      renderQuestionCardBody(cardX, cardY, cardW, cardH);
    } else if (state.mode === "transition") {
      renderTransitionCardBody(cardX, cardY, cardW, cardH);
    } else if (state.mode === "completed") {
      renderCompletedCardBody(cardX, cardY, cardW, cardH);
    } else {
      renderWelcomeCardBody(cardX, cardY, cardW, cardH);
    }

    // 4. Bottom Footer Bar (Listening indicator + Chat Commands)
    const footY = HEIGHT - 66;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";

    // Mini animated soundwave bars
    for (let i = 0; i < 4; i++) {
      const h = 8 + Math.abs(Math.sin(frameCount * 0.35 + i * 1.1)) * 16;
      ctx.fillStyle = "#38bdf8";
      drawRoundedRect(ctx, PAD_X + i * 8, footY - h / 2, 4, h, 2);
      ctx.fill();
    }

    ctx.font = "600 18px 'Segoe UI', Roboto, Arial, sans-serif";
    ctx.fillStyle = "#cbd5e1";
    ctx.fillText(state.statusText || "Listening to your microphone...", PAD_X + 44, footY);

    // Command Shortcuts on right
    const commands = [
      { cmd: "/submit", desc: "Next" },
      { cmd: "/skip", desc: "Skip" },
      { cmd: "/repeat", desc: "Repeat" },
      { cmd: "/end", desc: "Finish" },
    ];
    let curX = WIDTH - PAD_X;
    for (let i = commands.length - 1; i >= 0; i--) {
      const item = commands[i];
      ctx.font = "600 15px 'Segoe UI', Roboto, Arial, sans-serif";
      const descW = ctx.measureText(item.desc).width;
      ctx.font = "700 15px Consolas, monospace";
      const cmdW = ctx.measureText(item.cmd).width;
      const pillW = cmdW + descW + 30;
      curX -= pillW;

      drawRoundedRect(ctx, curX, footY - 17, pillW, 34, 8);
      ctx.fillStyle = "rgba(30, 41, 59, 0.9)";
      ctx.fill();
      ctx.strokeStyle = "rgba(71, 85, 105, 0.7)";
      ctx.lineWidth = 1;
      ctx.stroke();

      ctx.textAlign = "left";
      ctx.font = "700 15px Consolas, monospace";
      ctx.fillStyle = "#38bdf8";
      ctx.fillText(item.cmd, curX + 10, footY);

      ctx.font = "500 15px 'Segoe UI', Roboto, Arial, sans-serif";
      ctx.fillStyle = "#94a3b8";
      ctx.fillText(item.desc, curX + 18 + cmdW, footY);

      curX -= 10;
    }

    // Subtle 1px liveness heartbeat so Chromium captureStream continuously emits keep-alive frames
    ctx.fillStyle = frameCount % 2 === 0 ? "#0f172a" : "#101a30";
    ctx.fillRect(WIDTH - 2, HEIGHT - 2, 1, 1);
  }

  function fitQuestionLines(c, qText, textMaxW, textAreaHeight) {
    const sizes = [
      { fontSize: 40, lineHeight: 54 },
      { fontSize: 36, lineHeight: 49 },
      { fontSize: 32, lineHeight: 44 },
      { fontSize: 28, lineHeight: 38 },
      { fontSize: 24, lineHeight: 33 },
      { fontSize: 20, lineHeight: 28 },
    ];
    for (const sz of sizes) {
      c.font = `700 ${sz.fontSize}px 'Segoe UI', Roboto, Arial, sans-serif`;
      const wrapped = wrapLines(c, qText, textMaxW);
      if (wrapped.length * sz.lineHeight <= textAreaHeight) {
        return { ...sz, lines: wrapped, truncated: false };
      }
    }
    const smallest = sizes[sizes.length - 1];
    c.font = `700 ${smallest.fontSize}px 'Segoe UI', Roboto, Arial, sans-serif`;
    const allLines = wrapLines(c, qText, textMaxW);
    const maxLines = Math.max(1, Math.floor(textAreaHeight / smallest.lineHeight));
    const clipped = allLines.slice(0, maxLines);
    const truncated = allLines.length > maxLines;
    if (truncated && clipped.length > 0) {
      let last = clipped[clipped.length - 1];
      while (last.length > 0 && c.measureText(last + "...").width > textMaxW) {
        last = last.slice(0, -1).trimEnd();
      }
      clipped[clipped.length - 1] = last + "...";
    }
    return { ...smallest, lines: clipped, truncated };
  }

  function renderQuestionCardBody(cardX, cardY, cardW, cardH) {
    const innerPad = 52;
    const textMaxW = cardW - innerPad * 2;
    const qText = state.questionText || "";

    const textAreaTop = cardY + 38;
    const textAreaHeight = cardH - 148;
    const fitted = fitQuestionLines(ctx, qText, textMaxW, textAreaHeight);
    const { fontSize, lineHeight, lines, truncated } = fitted;

    ctx.font = `700 ${fontSize}px 'Segoe UI', Roboto, Arial, sans-serif`;
    const totalTextH = lines.length * lineHeight;
    let startY = textAreaTop + Math.max(0, (textAreaHeight - totalTextH) / 2) + lineHeight / 2;

    ctx.fillStyle = "#f8fafc";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    for (const line of lines) {
      ctx.fillText(line, cardX + innerPad, startY);
      startY += lineHeight;
    }

    // Bottom Timer + Progress Bar inside card
    const remaining = getRemainingSec();
    const total = Math.max(1, state.timeLimitSec || 300);
    const ratio = Math.max(0, Math.min(1, remaining / total));

    let timerColor = "#38bdf8";
    if (remaining <= 20) timerColor = "#ef4444";
    else if (remaining <= 60) timerColor = "#f59e0b";

    const barY = cardY + cardH - 72;
    const barW = cardW - innerPad * 2 - 190;

    // Timer Label + Overflow Hint if prompt exceeded smallest fit
    ctx.font = "600 15px 'Segoe UI', Roboto, Arial, sans-serif";
    ctx.fillStyle = "#cbd5e1";
    ctx.textAlign = "left";
    ctx.fillText("TIME REMAINING FOR THIS QUESTION", cardX + innerPad, barY - 22);
    if (truncated) {
      ctx.font = "600 14px 'Segoe UI', Roboto, Arial, sans-serif";
      ctx.fillStyle = "#38bdf8";
      ctx.textAlign = "right";
      ctx.fillText("Full question also posted in meeting chat", cardX + innerPad + barW, barY - 22);
    }

    // Progress bar track
    drawRoundedRect(ctx, cardX + innerPad, barY, barW, 14, 7);
    ctx.fillStyle = "#1e293b";
    ctx.fill();

    // Progress bar fill
    if (ratio > 0.01) {
      drawRoundedRect(ctx, cardX + innerPad, barY, Math.max(14, barW * ratio), 14, 7);
      ctx.fillStyle = timerColor;
      ctx.fill();
    }

    // Digital countdown clock on right
    const clockBoxX = cardX + cardW - innerPad - 165;
    drawRoundedRect(ctx, clockBoxX, barY - 34, 165, 58, 14);
    ctx.fillStyle = "rgba(15, 23, 42, 0.95)";
    ctx.fill();
    ctx.strokeStyle = timerColor;
    ctx.lineWidth = 2;
    ctx.stroke();

    ctx.font = "700 32px Consolas, 'Courier New', monospace";
    ctx.fillStyle = timerColor;
    ctx.textAlign = "center";
    ctx.fillText(formatTime(remaining), clockBoxX + 82.5, barY - 4);
  }

  function renderWelcomeCardBody(cardX, cardY, cardW, cardH) {
    const cx = cardX + cardW / 2;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";

    ctx.font = "700 44px 'Segoe UI', Roboto, Arial, sans-serif";
    ctx.fillStyle = "#f8fafc";
    ctx.fillText(`Welcome, ${state.candidateName}!`, cx, cardY + 130);

    ctx.font = "500 24px 'Segoe UI', Roboto, Arial, sans-serif";
    ctx.fillStyle = "#94a3b8";
    ctx.fillText(
      `Your Technical Interview (${state.totalQuestions} Questions) is starting shortly.`,
      cx,
      cardY + 195
    );

    // Instruction box
    const boxW = cardW - 180;
    const boxX = cardX + 90;
    const boxY = cardY + 250;
    drawRoundedRect(ctx, boxX, boxY, boxW, 130, 16);
    ctx.fillStyle = "rgba(30, 41, 59, 0.7)";
    ctx.fill();
    ctx.strokeStyle = "rgba(99, 102, 241, 0.35)";
    ctx.lineWidth = 1.5;
    ctx.stroke();

    ctx.font = "600 20px 'Segoe UI', Roboto, Arial, sans-serif";
    ctx.fillStyle = "#e2e8f0";
    ctx.fillText("1. Read each question shown here & in the meeting chat", cx, boxY + 34);
    ctx.fillText("2. Speak your answer clearly into your microphone", cx, boxY + 68);
    ctx.fillText("3. Type /submit in chat when done (or wait for timer)", cx, boxY + 102);
  }

  function renderTransitionCardBody(cardX, cardY, cardW, cardH) {
    const cx = cardX + cardW / 2;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";

    ctx.font = "700 64px 'Segoe UI Emoji', 'Segoe UI', sans-serif";
    ctx.fillStyle = state.transitionColor || "#10b981";
    ctx.fillText(state.transitionIcon || "✅", cx, cardY + 150);

    ctx.font = "700 38px 'Segoe UI', Roboto, Arial, sans-serif";
    ctx.fillStyle = "#f8fafc";
    ctx.fillText(state.questionText || "Answer Recorded!", cx, cardY + 235);

    ctx.font = "500 22px 'Segoe UI', Roboto, Arial, sans-serif";
    ctx.fillStyle = "#94a3b8";
    ctx.fillText(state.subtitle || "Loading next question...", cx, cardY + 295);
  }

  function renderCompletedCardBody(cardX, cardY, cardW, cardH) {
    const cx = cardX + cardW / 2;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";

    ctx.font = "700 58px 'Segoe UI Emoji', 'Segoe UI', sans-serif";
    ctx.fillText("🎉", cx, cardY + 125);

    ctx.font = "700 42px 'Segoe UI', Roboto, Arial, sans-serif";
    ctx.fillStyle = "#34d399";
    ctx.fillText("Interview Completed!", cx, cardY + 205);

    ctx.font = "500 23px 'Segoe UI', Roboto, Arial, sans-serif";
    ctx.fillStyle = "#cbd5e1";
    ctx.fillText(
      `Thank you, ${state.candidateName}. All responses have been captured.`,
      cx,
      cardY + 265
    );

    if (state.finalScore !== null && state.finalScore !== undefined) {
      const scoreLabel = `Score: ${state.finalScore}`;
      ctx.font = "700 28px 'Segoe UI', Roboto, Arial, sans-serif";
      const pillW = Math.max(320, ctx.measureText(scoreLabel).width + 68);
      drawRoundedRect(ctx, cx - pillW / 2, cardY + 310, pillW, 68, 16);
      ctx.fillStyle = "rgba(16, 185, 129, 0.16)";
      ctx.fill();
      ctx.strokeStyle = "#10b981";
      ctx.lineWidth = 2;
      ctx.stroke();

      ctx.fillStyle = "#34d399";
      ctx.fillText(scoreLabel, cx, cardY + 344);
    } else {
      ctx.font = "500 20px 'Segoe UI', Roboto, Arial, sans-serif";
      ctx.fillStyle = "#94a3b8";
      ctx.fillText(
        "Your AI Evaluation Report is being generated and sent to your dashboard.",
        cx,
        cardY + 335
      );
    }
  }

  function startRenderLoop() {
    if (renderTimer) return;
    renderFrame();
    renderTimer = setInterval(renderFrame, Math.round(1000 / FPS));
  }

  // =========================================================================
  // Hook navigator.mediaDevices so meeting platforms pick up our virtual feed.
  // CRITICAL: We DO NOT intercept on Google Accounts/authentication pages so that
  // real webcam face verification, 2FA, passkeys, and normal sign-in work seamlessly.
  // =========================================================================
  function isMeetingPlatform() {
    try {
      if (window.__AI_USE_REAL_CAMERA__ === true) return false;
      const host = (window.location && window.location.hostname) ? window.location.hostname.toLowerCase() : "";
      const path = (window.location && window.location.pathname) ? window.location.pathname.toLowerCase() : "";

      // Explicitly bypass on ANY authentication, login, account, or verification page
      if (
        host.includes("accounts.google") ||
        host.includes("myaccount.google") ||
        host.includes("identity.google") ||
        host.includes("passkeys.google") ||
        host.includes("login.microsoftonline") ||
        host.includes("login.live.com") ||
        path.includes("/signin") ||
        path.includes("/challenge") ||
        path.includes("/v3/signin") ||
        path.includes("/identifier") ||
        path.includes("/verify") ||
        path.includes("/speedbump")
      ) {
        return false;
      }

      const matchesDomain = (domain) => host === domain || host.endsWith("." + domain);

      // Intercept only on known meeting platforms or local test servers (empty host for mock set_content)
      if (
        host === "" ||
        host === "about:blank" ||
        matchesDomain("meet.google.com") ||
        matchesDomain("zoom.us") ||
        matchesDomain("teams.microsoft.com") ||
        matchesDomain("teams.live.com") ||
        matchesDomain("teams.cloud.microsoft") ||
        host === "localhost" ||
        host.endsWith(".localhost") ||
        host === "127.0.0.1"
      ) {
        return true;
      }

      return false;
    } catch (e) {
      return true;
    }
  }

  function installMediaHooks() {
    if (!navigator.mediaDevices) {
      try {
        Object.defineProperty(navigator, "mediaDevices", {
          value: {},
          configurable: true,
        });
      } catch (e) {
        return;
      }
    }

    const md = navigator.mediaDevices;
    const origGetUserMedia = (md && typeof md.getUserMedia === "function") ? md.getUserMedia.bind(md) : null;
    const origGetDisplayMedia = (md && typeof md.getDisplayMedia === "function") ? md.getDisplayMedia.bind(md) : null;
    const origEnumerate = (md && typeof md.enumerateDevices === "function") ? md.enumerateDevices.bind(md) : null;

    // Tag local video elements whenever the bot's virtual stream is attached
    try {
      const origSrcObjectDesc = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, "srcObject");
      if (origSrcObjectDesc && origSrcObjectDesc.set) {
        Object.defineProperty(HTMLMediaElement.prototype, "srcObject", {
          set(val) {
            if (val && (val.__isAiInterviewerBot || (val.getVideoTracks && val.getVideoTracks().some(t => isKnownBotTrack(t))))) {
              try {
                this.setAttribute("data-ai-bot-virtual-preview", "true");
                this.__isAiInterviewerBot = true;
              } catch (e) {}
            }
            return origSrcObjectDesc.set.call(this, val);
          },
          get() {
            return origSrcObjectDesc.get.call(this);
          },
          configurable: true,
        });
      }
    } catch (e) {}

    md.getUserMedia = async (constraints = {}) => {
      if (!isMeetingPlatform()) {
        if (origGetUserMedia) {
          return await origGetUserMedia(constraints);
        }
        throw new Error("Physical camera not available on non-meeting domain");
      }
      const tracks = [];
      if (constraints.video) {
        const vt = getCanvasVideoTrack("camera");
        if (vt) tracks.push(vt);
      }
      if (constraints.audio) {
        const at = getSilentAudioTrack();
        if (at) tracks.push(at);
      }
      if (tracks.length === 0) {
        const vt = getCanvasVideoTrack("camera");
        if (vt) tracks.push(vt);
      }
      const ms = new MediaStream(tracks);
      ms.__isAiInterviewerBot = true;
      return ms;
    };

    md.getDisplayMedia = async (options) => {
      if (!isMeetingPlatform() && origGetDisplayMedia) {
        return await origGetDisplayMedia(options);
      }
      displayShareRequests += 1;
      const tracks = [];
      const vt = getCanvasVideoTrack("display");
      if (vt) {
        registerDisplayTrack(vt);
        tracks.push(vt);
      }
      const ms = new MediaStream(tracks);
      ms.__isAiInterviewerBot = true;
      return ms;
    };

    md.enumerateDevices = async () => {
      if (!isMeetingPlatform() && origEnumerate) {
        return await origEnumerate();
      }
      let existing = [];
      try {
        if (origEnumerate) existing = await origEnumerate();
      } catch (e) {
        existing = [];
      }
      const hasCam = existing.some((d) => d.kind === "videoinput");
      const hasMic = existing.some((d) => d.kind === "audioinput");
      const result = [...existing];
      if (!hasCam) {
        result.push({
          deviceId: "ai-interviewer-virtual-cam",
          groupId: "ai-interviewer-group",
          kind: "videoinput",
          label: "AI Interviewer Display Camera",
          toJSON() {
            return this;
          },
        });
      }
      if (!hasMic) {
        result.push({
          deviceId: "ai-interviewer-virtual-mic",
          groupId: "ai-interviewer-group",
          kind: "audioinput",
          label: "AI Interviewer Virtual Mic",
          toJSON() {
            return this;
          },
        });
      }
      return result;
    };
  }

  installMediaHooks();

  // Public control API called from Python via Playwright page.evaluate(...)
  window.__AI_INTERVIEWER_DISPLAY__ = {
    useRealCamera(enable = true) {
      window.__AI_USE_REAL_CAMERA__ = !!enable;
      return { ok: true, usingRealCamera: window.__AI_USE_REAL_CAMERA__ };
    },
    update(patch = {}) {
      Object.assign(state, patch);
      if (typeof patch.timeLimitSec === "number" && patch.resetTimer) {
        state.deadlineMs = Date.now() + patch.timeLimitSec * 1000;
        state.pausedRemainingSec = null;
      }
      ensureCanvas();
      renderFrame();
      return { ok: true, mode: state.mode, questionIndex: state.questionIndex };
    },
    attachTalkAudioStream(stream) {
      return attachTalkAudioStream(stream);
    },
    pushTalkPcm(b64, sampleRate = 16000) {
      return pushTalkPcm(b64, sampleRate);
    },
    setTalkActive(active) {
      return setTalkActive(active);
    },
    stopDisplayShare() {
      let stopped = 0;
      for (const track of Array.from(activeDisplayTracks)) {
        try {
          if (typeof track.stop === "function") track.stop();
          stopped += 1;
        } catch (_) {}
      }
      activeDisplayTracks.clear();
      return { ok: true, stopped };
    },
    getState() {
      const liveDisplay = Array.from(activeDisplayTracks).some((t) => !t.readyState || t.readyState === "live");
      return {
        ...state,
        remainingSec: getRemainingSec(),
        frameCount,
        hasMic: Boolean(micDest),
        talkActive,
        displayShareRequests,
        displayShareActive: liveDisplay,
      };
    },
    getLiveDisplayStream() {
      ensureCanvas();
      if (!canvas) return null;
      renderFrame();
      if (!adminDisplayStream) {
        if (typeof canvas.captureStream !== "function") return null;
        adminDisplayStream = canvas.captureStream(FPS);
        adminDisplayStream.__isAiInterviewerBot = true;
        try {
          const tracks = typeof adminDisplayStream.getVideoTracks === "function" ? adminDisplayStream.getVideoTracks() : [];
          for (const t of tracks) {
            registerBotTrack(t, "display");
          }
        } catch (e) {}
      }
      return adminDisplayStream;
    },
    snapshotDataUrl() {
      ensureCanvas();
      renderFrame();
      return canvas ? canvas.toDataURL("image/png") : null;
    },
  };
})();
