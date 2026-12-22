/**
 * Self-Hosted AI Interviewer Bot — Candidate Face Video Grabber & Continuous Session Recorder.
 *
 * Injected into Playwright Chromium sessions to:
 * 1. Continuously detect & isolate the candidate's camera video tile in Zoom, Google Meet, or MS Teams.
 * 2. Broadcast live JPEG snapshots every 1.2s to Python via `window.__onCandidateCameraFrame`
 *    for real-time Admin Live View monitoring (/ws/view-camera/{username}).
 * 3. Record the candidate's face video + candidate audio into a standard .webm video file
 *    via in-browser MediaRecorder for post-interview playback in the Admin Scorecard.
 */
(() => {
  if (window.__AI_CANDIDATE_VIDEO__) return;

  const WIDTH = 640;
  const HEIGHT = 360;
  const FPS = 15;

  let canvas = null;
  let ctx = null;
  let renderTimer = null;
  let liveBroadcastTimer = null;

  let recorder = null;
  let recordedChunks = [];
  let recordingStartedAt = 0;
  let isRecording = false;

  let candidateName = "Candidate";
  let hasActiveCandidateStream = false;
  let frameCount = 0;
  let lastSuccessfulFrameTime = 0;
  const FALLBACK_GRACE_PERIOD_MS = 2500;

  let tappedRemoteVideo = null;
  const tappedRemoteVideos = [];
  let canvasPixelsValid = false;
  let liveVideoStream = null;
  let lastFrameSig = "";
  let lastFrameChangedAt = 0;
  let streamFrozen = false;

  // --- IN-BROWSER FACE DETECTOR (Pico.js) ---
  let picoClassifier = null;
  let hasDetectedFace = true;
  let detectedFacesCount = 1;
  let faceMissingSince = 0;
  let lastFaceCheckTime = 0;
  const FACE_CHECK_INTERVAL_MS = 2200;

  // --- SMART-TRIGGERED IDENTITY & MULTI-FACE VERIFICATION (face-api.js) ---
  let faceApiModelsLoaded = false;
  let faceApiModelsLoading = false;
  let ssdModelLoading = false;
  let identityCheckRunning = false;
  let identityStatus = "pending"; // pending | verified | mismatch | multiple_faces
  let identityDistance = null;
  let identityMismatchCount = 0;
  let identityVerifiedOnce = false;
  let needsReverifyAfterMissing = false;
  let lastIdentityCheckTime = 0;
  let lastMultiFaceEmitTime = 0;
  let lastFaceApiVerifiedAt = 0;
  let lastSsdFallbackTime = 0;
  let consecutiveTinyMisses = 0;
  const IDENTITY_HEARTBEAT_MS = 4000;
  const SSD_FALLBACK_COOLDOWN_MS = 15000;

  function emitIdentityResult(payload) {
    try {
      const fn = (typeof window.__onIdentityCheckResult === "function") ? window.__onIdentityCheckResult
        : (typeof window.parent !== "undefined" && typeof window.parent.__onIdentityCheckResult === "function") ? window.parent.__onIdentityCheckResult
        : (typeof window.top !== "undefined" && typeof window.top.__onIdentityCheckResult === "function") ? window.top.__onIdentityCheckResult
        : null;
      if (fn) fn(payload);
    } catch (_) {}
  }

  function isCanvasBlank() {
    if (!canvas || !ctx) return true;
    try {
      const sw = 32, sh = 18;
      if (!window.__blankCheckCanvas) {
        window.__blankCheckCanvas = document.createElement("canvas");
        window.__blankCheckCanvas.width = sw;
        window.__blankCheckCanvas.height = sh;
      }
      const bCtx = window.__blankCheckCanvas.getContext("2d", { willReadFrequently: true });
      if (!bCtx) return false;
      bCtx.drawImage(canvas, 0, 0, sw, sh);
      const d = bCtx.getImageData(0, 0, sw, sh).data;
      let minL = 255, maxL = 0;
      let sig = 0;
      for (let i = 0; i < d.length; i += 4) {
        const l = (d[i] + d[i + 1] + d[i + 2]) / 3;
        if (l < minL) minL = l;
        if (l > maxL) maxL = l;
        sig = (sig * 31 + Math.round(l)) & 0x7fffffff;
      }
      const sigStr = `${minL.toFixed(0)}_${maxL.toFixed(0)}_${sig}`;
      const nowMs = Date.now();
      if (sigStr !== lastFrameSig) {
        lastFrameSig = sigStr;
        lastFrameChangedAt = nowMs;
        streamFrozen = false;
      } else if (lastFrameChangedAt > 0 && nowMs - lastFrameChangedAt >= 2500) {
        streamFrozen = true;
      }
      return (maxL - minL) < 8;
    } catch (_) {
      return false;
    }
  }

  async function ensureFaceApiModels() {
    if (faceApiModelsLoaded) return true;
    if (faceApiModelsLoading || typeof window.faceapi === "undefined") return false;
    faceApiModelsLoading = true;
    try {
      const uri = "/__ai_bot_models__";
      await window.faceapi.nets.tinyFaceDetector.loadFromUri(uri);
      await window.faceapi.nets.faceLandmark68Net.loadFromUri(uri);
      await window.faceapi.nets.faceRecognitionNet.loadFromUri(uri);
      faceApiModelsLoaded = true;
      console.log("[CandidateVideoTap] face-api.js models loaded for identity verification.");
      return true;
    } catch (e) {
      console.warn("[CandidateVideoTap] Failed to load face-api models:", e);
      return false;
    } finally {
      faceApiModelsLoading = false;
    }
  }

  async function ensureSsdModelLoaded() {
    if (typeof window.faceapi === "undefined" || !window.faceapi.nets.ssdMobilenetv1) return false;
    if (window.faceapi.nets.ssdMobilenetv1.isLoaded) return true;
    if (ssdModelLoading) return false;
    ssdModelLoading = true;
    try {
      await window.faceapi.nets.ssdMobilenetv1.loadFromUri("/__ai_bot_models__");
      return Boolean(window.faceapi.nets.ssdMobilenetv1.isLoaded);
    } catch (_) {
      return false;
    } finally {
      ssdModelLoading = false;
    }
  }

  function resolveFaceThreshold(context) {
    const cfg = (typeof window !== "undefined" && window.__FACE_MATCH_THRESHOLDS__) || {};
    const arrival = Number(cfg.arrival);
    const continuous = Number(cfg.continuous);
    if (context === "arrival") {
      return Number.isFinite(arrival) && arrival > 0 ? arrival : 0.42;
    }
    return Number.isFinite(continuous) && continuous > 0 ? continuous : 0.44;
  }

  function isIdentityMonitoringActive() {
    try {
      if (window.__AI_BOT_OFFLOAD_IDENTITY__ === true) return false;
      if (window.__AI_BOT_IDENTITY_ACTIVE__ === false) return false;
      if (typeof window.top !== "undefined" && window.top && window.top !== window) {
        if (window.top.__AI_BOT_OFFLOAD_IDENTITY__ === true) return false;
        if (window.top.__AI_BOT_IDENTITY_ACTIVE__ === false) return false;
      }
    } catch (_) {}
    return true;
  }

  async function runIdentityCheckIfNeeded(forceCheck = false, presenceOnly = false) {
    if (!isIdentityMonitoringActive()) return;
    const expected = window.__EXPECTED_FACE_DESCRIPTOR__;
    const hasExpected = Array.isArray(expected) && expected.length > 0;
    if (identityCheckRunning || !canvas || !hasActiveCandidateStream || !canvasPixelsValid) return;

    const now = Date.now();
    const isArrival = !identityVerifiedOnce;
    const isSeatSwap = needsReverifyAfterMissing;
    const isHeartbeat = (now - lastIdentityCheckTime) >= IDENTITY_HEARTBEAT_MS;
    const wantDescriptor = Boolean(hasExpected && (isArrival || isSeatSwap || isHeartbeat || forceCheck));

    if (!forceCheck && !isArrival && !isSeatSwap && !isHeartbeat && !presenceOnly) return;
    if (presenceOnly && !wantDescriptor && (now - lastFaceApiVerifiedAt < 3500)) return;

    identityCheckRunning = true;
    if (wantDescriptor) {
      lastIdentityCheckTime = now;
    }
    try {
      const ready = await ensureFaceApiModels();
      if (!ready) return;

      const opts = new window.faceapi.TinyFaceDetectorOptions({ inputSize: 320, scoreThreshold: 0.30 });
      const rawDets = wantDescriptor
        ? await window.faceapi.detectAllFaces(canvas, opts).withFaceLandmarks().withFaceDescriptors()
        : await window.faceapi.detectAllFaces(canvas, opts);

      let dets = (rawDets || []).filter(d => {
        const det = d && (d.detection || d);
        return det && det.score >= 0.30 && det.box && det.box.width >= 16;
      });

      if (dets.length === 0) {
        consecutiveTinyMisses += 1;
        const allowSsd =
          !isCanvasBlank()
          && (isArrival || consecutiveTinyMisses >= 3)
          && (now - lastSsdFallbackTime >= SSD_FALLBACK_COOLDOWN_MS);
        if (allowSsd && await ensureSsdModelLoaded()) {
          lastSsdFallbackTime = now;
          const ssdOpts = new window.faceapi.SsdMobilenetv1Options({ minConfidence: 0.32 });
          const ssdRaw = wantDescriptor
            ? await window.faceapi.detectAllFaces(canvas, ssdOpts).withFaceLandmarks().withFaceDescriptors()
            : await window.faceapi.detectAllFaces(canvas, ssdOpts);
          dets = (ssdRaw || []).filter(d => {
            const det = d && (d.detection || d);
            return det && det.score >= 0.32 && det.box && det.box.width >= 16;
          });
        }
      } else {
        consecutiveTinyMisses = 0;
      }

      if (dets.length === 0) {
        return;
      }

      // Sort descending by bounding box area and keep only significant foreground faces
      // so distant background bystanders (<25% of primary face or <30px) never mask face mismatch.
      dets.sort((a, b) => {
        const ba = (a.detection || a).box;
        const bb = (b.detection || b).box;
        return (bb.width * bb.height) - (ba.width * ba.height);
      });
      const primaryDet = dets[0];
      const pBox = (primaryDet.detection || primaryDet).box;
      const primaryArea = Math.max(1, pBox.width * pBox.height);
      const fgDets = dets.filter((d, idx) => {
        if (idx === 0) return true;
        const det = d.detection || d;
        const box = det.box;
        return box.width >= 30 && box.height >= 30 && (box.width * box.height) >= (primaryArea * 0.25);
      });

      hasDetectedFace = true;
      detectedFacesCount = fgDets.length;
      faceMissingSince = 0;
      lastFaceApiVerifiedAt = now;

      let computedMatch = true;
      let computedDist = null;
      let computedThreshold = resolveFaceThreshold(isArrival ? "arrival" : (isSeatSwap ? "seat_swap" : "continuous"));
      let computedContext = isArrival ? "arrival" : (isSeatSwap ? "seat_swap" : "continuous");

      if (wantDescriptor && primaryDet.descriptor) {
        const raw = primaryDet.descriptor;
        let norm = 0;
        for (let i = 0; i < raw.length; i++) norm += raw[i] * raw[i];
        norm = Math.sqrt(norm);
        const live = new Array(128);
        for (let i = 0; i < 128; i++) live[i] = norm > 0 ? raw[i] / norm : raw[i];

        const templates = Array.isArray(expected[0]) ? expected : [expected];
        let dist = 999;
        for (const tmpl of templates) {
          if (!Array.isArray(tmpl) || tmpl.length !== 128) continue;
          let sumSq = 0;
          for (let i = 0; i < 128; i++) {
            const diff = live[i] - tmpl[i];
            sumSq += diff * diff;
          }
          const d = Math.sqrt(sumSq);
          if (d < dist) dist = d;
        }
        computedMatch = dist < computedThreshold;
        computedDist = Number(dist.toFixed(4));
        identityDistance = computedDist;
      }

      if (!computedMatch && wantDescriptor && primaryDet.descriptor) {
        identityStatus = "mismatch";
        identityMismatchCount += 1;
        let snapshotB64 = "";
        try { snapshotB64 = canvas.toDataURL("image/jpeg", 0.72); } catch (_) {}
        emitIdentityResult({
          match: false,
          multipleFaces: fgDets.length > 1,
          faceCount: fgDets.length,
          hasFace: true,
          distance: computedDist,
          threshold: computedThreshold,
          context: fgDets.length > 1 ? `${computedContext}_with_bystander` : computedContext,
          snapshotB64,
        });
        return;
      }

      if (fgDets.length > 1) {
        identityStatus = "multiple_faces";
        if (now - lastMultiFaceEmitTime >= 8000) {
          lastMultiFaceEmitTime = now;
          let snap = "";
          try { snap = canvas.toDataURL("image/jpeg", 0.72); } catch (_) {}
          emitIdentityResult({
            match: true,
            multipleFaces: true,
            faceCount: fgDets.length,
            hasFace: true,
            distance: computedDist,
            threshold: computedThreshold,
            context: "multi_face",
            snapshotB64: snap,
          });
        }
        return;
      }

      if (!wantDescriptor || !primaryDet.descriptor) return;

      identityStatus = "verified";
      identityVerifiedOnce = true;
      needsReverifyAfterMissing = false;
      emitIdentityResult({
        match: true,
        multipleFaces: false,
        faceCount: 1,
        hasFace: true,
        distance: computedDist,
        threshold: computedThreshold,
        context: computedContext,
        snapshotB64: "",
      });
    } catch (err) {
      console.warn("[CandidateVideoTap] Identity check error:", err);
    } finally {
      identityCheckRunning = false;
    }
  }

  function initPicoClassifier() {
    if (picoClassifier || typeof window.pico === "undefined" || !window.__PICO_CASCADE_B64__) return;
    try {
      const b64 = window.__PICO_CASCADE_B64__;
      const binary = atob(b64);
      const bytes = new Int8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      picoClassifier = window.pico.unpack_cascade(bytes);
      console.log("[CandidateVideoTap] Pico Face Detector cascade initialized.");
    } catch (e) {
      console.warn("[CandidateVideoTap] Failed to unpack pico cascade:", e);
    }
  }

  function checkFacePresence() {
    const now = Date.now();
    if (now - lastFaceCheckTime < FACE_CHECK_INTERVAL_MS) return;
    lastFaceCheckTime = now;

    if (!canvas || !ctx || !hasActiveCandidateStream || !canvasPixelsValid) {
      hasDetectedFace = false;
      detectedFacesCount = 0;
      if (faceMissingSince === 0) faceMissingSince = now;
      return;
    }

    if (!picoClassifier) {
      initPicoClassifier();
      if (!picoClassifier) {
        runIdentityCheckIfNeeded();
        return;
      }
    }

    try {
      const sampleW = 320;
      const sampleH = 180;
      if (!window.__faceSampleCanvas) {
        window.__faceSampleCanvas = document.createElement("canvas");
        window.__faceSampleCanvas.width = sampleW;
        window.__faceSampleCanvas.height = sampleH;
      }
      const sCanvas = window.__faceSampleCanvas;
      const sCtx = sCanvas.getContext("2d", { willReadFrequently: true });
      if (!sCtx) return;

      sCtx.drawImage(canvas, 0, 0, sampleW, sampleH);
      const rgba = sCtx.getImageData(0, 0, sampleW, sampleH).data;
      const pixels = new Uint8Array(sampleW * sampleH);
      for (let i = 0; i < sampleW * sampleH; i++) {
        pixels[i] = (rgba[i * 4] * 0.299 + rgba[i * 4 + 1] * 0.587 + rgba[i * 4 + 2] * 0.114);
      }

      const image = { pixels, nrows: sampleH, ncols: sampleW, ldim: sampleW };
      const params = {
        shiftfactor: 0.1,
        minsize: 20,
        maxsize: 170,
        scalefactor: 1.12
      };
      const dets = window.pico.run_cascade(image, picoClassifier, params);
      const clusters = window.pico.cluster_detections(dets, 0.2);
      const validRaw = clusters.filter(c => c[3] > 8.5);
      const maxPicoSize = validRaw.length ? Math.max(...validRaw.map(c => c[2] || 0)) : 0;
      const validFaces = validRaw.filter(c => c[2] >= 30 && c[2] >= (maxPicoSize * 0.45));

      if (validFaces.length > 0) {
        if (faceMissingSince > 0) {
          needsReverifyAfterMissing = true;
        }
        hasDetectedFace = true;
        detectedFacesCount = validFaces.length;
        faceMissingSince = 0;
        runIdentityCheckIfNeeded(validFaces.length > 1);
      } else {
        // Pico can miss non-frontal/low-light faces; run lightweight TinyFace presence fallback before marking missing
        runIdentityCheckIfNeeded(false, true);
        if (now - lastFaceApiVerifiedAt <= 7500) {
          hasDetectedFace = true;
          faceMissingSince = 0;
        } else {
          hasDetectedFace = false;
          detectedFacesCount = 0;
          if (faceMissingSince === 0) faceMissingSince = now;
        }
      }
    } catch (err) {}
  }

  // Intercept WebGL & WebGL2 getContext before any Zoom/Meet/Teams scripts run
  // Force preserveDrawingBuffer: true so WebAssembly/WebGL video canvases can be read
  // by 2D ctx.drawImage / toDataURL / captureStream without returning blank black pixels!
  try {
    if (typeof HTMLCanvasElement !== "undefined" && HTMLCanvasElement.prototype.getContext) {
      const origCanvasGetContext = HTMLCanvasElement.prototype.getContext;
      HTMLCanvasElement.prototype.getContext = function (type, attributes) {
        if (type === "webgl" || type === "webgl2" || type === "experimental-webgl") {
          attributes = Object.assign({}, attributes, { preserveDrawingBuffer: true });
        }
        return origCanvasGetContext.call(this, type, attributes);
      };
    }
    if (typeof OffscreenCanvas !== "undefined" && OffscreenCanvas.prototype.getContext) {
      const origOffscreenGetContext = OffscreenCanvas.prototype.getContext;
      OffscreenCanvas.prototype.getContext = function (type, attributes) {
        if (type === "webgl" || type === "webgl2" || type === "experimental-webgl") {
          attributes = Object.assign({}, attributes, { preserveDrawingBuffer: true });
        }
        return origOffscreenGetContext.call(this, type, attributes);
      };
    }
  } catch (e) {}

  // Intercept WebRTC RTCPeerConnection remote video tracks (Google Meet, Teams, WebRTC Zoom)
  try {
    if (typeof window !== "undefined" && window.RTCPeerConnection) {
      const origAddEventListener = RTCPeerConnection.prototype.addEventListener;
      RTCPeerConnection.prototype.addEventListener = function (type, listener, options) {
        if (type === "track") {
          const wrappedListener = function (event) {
            captureRemoteVideoTrack(event);
            return listener.apply(this, arguments);
          };
          return origAddEventListener.call(this, type, wrappedListener, options);
        }
        return origAddEventListener.apply(this, arguments);
      };

      const origOntrackDesc = Object.getOwnPropertyDescriptor(RTCPeerConnection.prototype, "ontrack");
      if (origOntrackDesc && origOntrackDesc.set) {
        Object.defineProperty(RTCPeerConnection.prototype, "ontrack", {
          set(fn) {
            const wrapped = function (event) {
              captureRemoteVideoTrack(event);
              if (typeof fn === "function") return fn.apply(this, arguments);
            };
            return origOntrackDesc.set.call(this, wrapped);
          },
          get() {
            return origOntrackDesc.get ? origOntrackDesc.get.call(this) : null;
          },
        });
      }
    }
  } catch (e) {}

  function _isScreenTrackLabel(label) {
    return /screen|display|window|monitor|presentation|share|bot|canvas/i.test(String(label || ""));
  }

  function _isBotTrack(track) {
    if (!track) return false;
    if (track.__isAiInterviewerBot) return true;
    try {
      const ids = window.__AI_BOT_TRACK_IDS__ || (window.top && window.top.__AI_BOT_TRACK_IDS__);
      if (ids && typeof ids.has === "function" && track.id && ids.has(String(track.id))) return true;
    } catch (_) {}
    try {
      const lbl = String(track.label || "");
      if (lbl.includes("AI Interviewer")) return true;
      const labels = window.__AI_BOT_TRACK_LABELS__ || (window.top && window.top.__AI_BOT_TRACK_LABELS__);
      if (lbl && lbl.toLowerCase() !== "remote video" && labels && typeof labels.has === "function" && labels.has(lbl)) {
        return true;
      }
    } catch (_) {}
    try {
      const st = typeof track.getSettings === "function" ? track.getSettings() : null;
      if (st && st.deviceId === "ai-interviewer-virtual-cam") return true;
    } catch (_) {}
    return false;
  }

  function captureRemoteVideoTrack(event) {
    try {
      if (!event || !event.track || event.track.kind !== "video") return;
      if (_isBotTrack(event.track)) return;
      if (_isScreenTrackLabel(event.track.label)) return;

      const stream = event.streams && event.streams[0] ? event.streams[0] : new MediaStream([event.track]);
      const v = document.createElement("video");
      v.autoplay = true;
      v.muted = true;
      v.playsInline = true;
      v.setAttribute("data-ai-tapped-remote", "true");
      v.style.position = "fixed";
      v.style.opacity = "0";
      v.style.pointerEvents = "none";
      v.style.zIndex = "-9999";
      v.srcObject = stream;
      v.play().catch(() => {});
      (document.body || document.documentElement).appendChild(v);

      tappedRemoteVideos.push({ video: v, track: event.track });
      tappedRemoteVideo = v;
      event.track.addEventListener("ended", () => {
        const idx = tappedRemoteVideos.findIndex((item) => item.track === event.track);
        if (idx >= 0) {
          try { tappedRemoteVideos[idx].video.remove(); } catch (_) {}
          tappedRemoteVideos.splice(idx, 1);
        }
        if (tappedRemoteVideo === v) {
          tappedRemoteVideo = tappedRemoteVideos.length ? tappedRemoteVideos[tappedRemoteVideos.length - 1].video : null;
        }
      });
    } catch (e) {}
  }

  function _pickTappedRemoteVideo() {
    for (let i = tappedRemoteVideos.length - 1; i >= 0; i--) {
      const item = tappedRemoteVideos[i];
      if (!item || !item.track || item.track.readyState === "ended") {
        try { item?.video?.remove(); } catch (_) {}
        tappedRemoteVideos.splice(i, 1);
        continue;
      }
      if (_isScreenTrackLabel(item.track.label)) continue;
      const v = item.video;
      if (v && v.readyState >= 2 && v.videoWidth >= 50 && v.videoHeight >= 50) {
        return v;
      }
    }
    return null;
  }

  function getAllDocuments() {
    const docs = [document];
    try {
      const iframes = Array.from(document.querySelectorAll("iframe"));
      for (const f of iframes) {
        try {
          if (f.contentDocument && f.contentDocument.body) {
            docs.push(f.contentDocument);
          }
        } catch (e) {}
      }
    } catch (e) {}
    return docs;
  }

  function ensureCanvas() {
    if (canvas && ctx) return true;
    if (typeof document === "undefined") return false;
    canvas = document.createElement("canvas");
    canvas.width = WIDTH;
    canvas.height = HEIGHT;
    ctx = canvas.getContext("2d", { alpha: false });
    return true;
  }

  /**
   * Find candidate video/canvas across Google Meet, Microsoft Teams, and Zoom Web.
   */
  function findCandidateElement() {
    if (typeof document === "undefined") return null;

    const docs = getAllDocuments();

    // 1. Prefer visible DOM <video> elements (Google Meet & MS Teams & WebRTC Zoom)
    //    Exclude self-view tiles, bot virtual camera, and presentation/screen-share tiles.
    const allFoundVideos = [];
    for (const doc of docs) {
      const videos = Array.from(doc.querySelectorAll("video"));
      for (const v of videos) {
        try {
          if (v.hasAttribute("data-ai-tapped-remote")) continue;
          if (v.readyState >= 2 && v.videoWidth >= 50 && v.videoHeight >= 50) {
            if (v.hasAttribute("data-ai-bot-virtual-preview") || v.__isAiInterviewerBot) {
              continue;
            }

            const isVirtualCam = v.srcObject && (
              v.srcObject.__isAiInterviewerBot ||
              (v.srcObject.getVideoTracks && v.srcObject.getVideoTracks().some(t =>
                _isBotTrack(t) ||
                _isScreenTrackLabel(t.label)
              ))
            );
            if (isVirtualCam) continue;

            const isPresentation = Boolean(
              v.closest('[data-is-presentation="true"], [data-requested-participant-id*="presentation"], [data-participant-id*="presentation"], [data-tid*="presentation"], [data-tid*="screenshare"], [class*="presentation"], [class*="screenshare"], [class*="sharing-canvas"], [class*="share-screen"], [class*="screen-share"], [class*="chat-container"], [data-testid*="chat"]')
            );
            if (isPresentation) continue;

            const ariaLower = (v.getAttribute("aria-label") || "").toLowerCase();
            const labeledAncestor = v.closest("[aria-label]");
            const ancestorAria = (labeledAncestor ? (labeledAncestor.getAttribute("aria-label") || "") : "").toLowerCase();
            const parentSelf = v.closest("[data-self-name], [data-is-self='true'], [aria-label*='Your presentation'], [aria-label*='video preview' i], .self-view, [class*='self-view'], [class*='self-video'], [class*='local-video']");
            const classSelf = (v.className && typeof v.className === "string" && (v.className.includes("self") || v.className.includes("local")));
            const ariaSelf = /\byou\b/.test(ariaLower)
              || ariaLower.includes("your camera")
              || ariaLower.includes("video preview")
              || ariaLower.includes("self view")
              || /ai\s*interviewer/.test(ariaLower)
              || /\byou\b/.test(ancestorAria)
              || ancestorAria.includes("your camera")
              || ancestorAria.includes("video preview")
              || ancestorAria.includes("self view")
              || /ai\s*interviewer/.test(ancestorAria);
            const isSelfView = !!(parentSelf || classSelf || ariaSelf);

            allFoundVideos.push({ video: v, isSelfView, area: v.videoWidth * v.videoHeight });
          }
        } catch (e) {
          continue;
        }
      }
    }

    const remoteVideos = allFoundVideos.filter(v => !v.isSelfView);
    if (remoteVideos.length > 0) {
      remoteVideos.sort((a, b) => b.area - a.area);
      return remoteVideos[0].video;
    }

    // 2. Directly tapped WebRTC remote video track (excluding screen-share labels)
    const tapped = _pickTappedRemoteVideo();
    if (tapped) {
      return tapped;
    }

    // 3. Zoom Web Client: check for Zoom WebAssembly / WebGL video canvases (exclude sharing/self/bot canvases!)
    const candidateCanvases = [];
    for (const doc of docs) {
      const canvases = Array.from(doc.querySelectorAll("canvas"));
      for (const c of canvases) {
        try {
          if (c.getAttribute("data-ai-bot-display") === "true" || c.id === "ai-interviewer-display-canvas" || c.__isAiInterviewerBot) {
            continue;
          }

          const clsStr = typeof c.className === "string" ? c.className.toLowerCase() : "";
          const idStr = (c.id || "").toLowerCase();
          if (
            idStr.includes("sharing") ||
            idStr.includes("share-screen") ||
            clsStr.includes("sharing") ||
            clsStr.includes("share-screen") ||
            clsStr.includes("screen-share") ||
            c.closest('[data-is-presentation="true"], [data-tid*="presentation"], [data-tid*="screenshare"], [class*="presentation"], [class*="screenshare"], [class*="sharing-canvas"], [class*="share-screen"], [class*="screen-share"], [class*="chat-container"], [data-testid*="chat"]')
          ) {
            continue;
          }

          const labeledAncestor = c.closest("[aria-label]");
          const ancestorAria = (labeledAncestor ? (labeledAncestor.getAttribute("aria-label") || "") : "").toLowerCase();
          const isSelf = Boolean(
            c.closest("[data-self-name], [data-is-self='true'], [aria-label*='Your presentation'], [data-ai-bot-display='true'], .self-view, [class*='self-view'], [class*='self-video'], [class*='local-video']")
          ) || /\byou\b/.test(ancestorAria) || ancestorAria.includes("your camera") || ancestorAria.includes("self view") || /ai\s*interviewer/.test(ancestorAria);
          if (isSelf) continue;

          const w = c.clientWidth || c.width || 0;
          const h = c.clientHeight || c.height || 0;
          const area = w * h;

          const isZoomVideoCanvas =
            idStr === "video-canvas" ||
            idStr.includes("speaker") ||
            idStr.includes("video") ||
            clsStr.includes("main-canvas") ||
            clsStr.includes("speaker-canvas") ||
            clsStr.includes("gallery-video-canvas") ||
            clsStr.includes("video-canvas") ||
            clsStr.includes("video-avatar") ||
            Boolean(c.closest(".speaker-active-container, .speaker-bar-container, .video-avatar__avatar-footer, .gallery-video-container, [data-testid='video-player'], .main-view")) ||
            (w >= 120 && h >= 80);

          if (isZoomVideoCanvas && area > 0) {
            candidateCanvases.push({ canvas: c, area });
          }
        } catch (e) {
          continue;
        }
      }
    }

    if (candidateCanvases.length > 0) {
      candidateCanvases.sort((a, b) => b.area - a.area);
      return candidateCanvases[0].canvas;
    }

    return null;
  }

  /**
   * Render candidate avatar fallback when candidate camera is muted or not joined yet.
   */
  function renderFallbackTile() {
    if (!ctx) return;
    // Dark sleek background matching platform theme
    ctx.fillStyle = "#0f172a";
    ctx.fillRect(0, 0, WIDTH, HEIGHT);

    // Subtle center box
    ctx.fillStyle = "#1e293b";
    ctx.beginPath();
    ctx.roundRect ? ctx.roundRect(WIDTH / 2 - 120, HEIGHT / 2 - 70, 240, 140, 16) : ctx.rect(WIDTH / 2 - 120, HEIGHT / 2 - 70, 240, 140);
    ctx.fill();

    // Initials Avatar Circle
    ctx.fillStyle = "#3b82f6";
    ctx.beginPath();
    ctx.arc(WIDTH / 2, HEIGHT / 2 - 15, 32, 0, Math.PI * 2);
    ctx.fill();

    // Initial Letter
    const initial = (candidateName || "C").trim().charAt(0).toUpperCase();
    ctx.fillStyle = "#ffffff";
    ctx.font = "bold 24px -apple-system, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(initial, WIDTH / 2, HEIGHT / 2 - 14);

    // Candidate Name
    ctx.fillStyle = "#f8fafc";
    ctx.font = "bold 13px -apple-system, sans-serif";
    ctx.fillText(candidateName || "Candidate", WIDTH / 2, HEIGHT / 2 + 30);

    // Status
    ctx.fillStyle = "#94a3b8";
    ctx.font = "11px -apple-system, sans-serif";
    ctx.fillText("Camera Muted / Connecting...", WIDTH / 2, HEIGHT / 2 + 48);
  }

  /**
   * Main render loop drawing the active candidate stream to offscreen canvas.
   * Uses frame smoothing grace period to eliminate rapid blinking/flickering.
   */
  // Diagnostic: periodically log what elements are found
  let _diagCounter = 0;
  function renderFrame() {
    if (!ensureCanvas()) return;
    frameCount++;
    _diagCounter++;

    const targetEl = findCandidateElement();

    if (_diagCounter % 60 === 1) {
      try {
        const allVids = Array.from(document.querySelectorAll("video"));
        const allCanvas = Array.from(document.querySelectorAll("canvas"));
        if (allVids.length > 0 || allCanvas.length > 0 || tappedRemoteVideo || targetEl) {
          const vidInfo = allVids.map(v => ({
            id: v.id, cls: (v.className||"").substring(0,50),
            ready: v.readyState, w: v.videoWidth, h: v.videoHeight,
            isBot: !!(v.__isAiInterviewerBot || v.hasAttribute("data-ai-bot-virtual-preview")),
            src: v.src ? v.src.substring(0,30) : (v.srcObject ? "MediaStream" : "none")
          }));
          const canvasInfo = allCanvas.map(c => ({
            id: c.id, cls: (c.className||"").substring(0,50),
            w: c.clientWidth || c.width, h: c.clientHeight || c.height,
            isBot: !!(c.__isAiInterviewerBot || c.getAttribute("data-ai-bot-display")==="true")
          }));
          console.log("[CandidateVideoTap] DIAG: tappedRemote=" + (tappedRemoteVideo ? ("readyState="+tappedRemoteVideo.readyState+",w="+tappedRemoteVideo.videoWidth) : "null") +
            " | videos=" + JSON.stringify(vidInfo) +
            " | canvases=" + JSON.stringify(canvasInfo) +
            " | target=" + (targetEl ? (targetEl.tagName + "#" + targetEl.id) : "null"));
        }
      } catch(e) {}
    }

    if (targetEl) {
      try {
        ctx.fillStyle = "#000000";
        ctx.fillRect(0, 0, WIDTH, HEIGHT);
        const srcW = targetEl.videoWidth || targetEl.clientWidth || targetEl.width || WIDTH;
        const srcH = targetEl.videoHeight || targetEl.clientHeight || targetEl.height || HEIGHT;
        const scale = Math.min(WIDTH / Math.max(1, srcW), HEIGHT / Math.max(1, srcH));
        const drawW = Math.max(1, Math.round(srcW * scale));
        const drawH = Math.max(1, Math.round(srcH * scale));
        const dx = Math.round((WIDTH - drawW) / 2);
        const dy = Math.round((HEIGHT - drawH) / 2);
        ctx.drawImage(targetEl, dx, dy, drawW, drawH);
        const blank = isCanvasBlank();
        if (!blank) {
          canvasPixelsValid = true;
          hasActiveCandidateStream = true;
          lastSuccessfulFrameTime = Date.now();
        } else if (Date.now() - lastSuccessfulFrameTime >= FALLBACK_GRACE_PERIOD_MS) {
          canvasPixelsValid = false;
          renderFallbackTile();
          hasActiveCandidateStream = false;
        }
      } catch (e) {
        if (Date.now() - lastSuccessfulFrameTime >= FALLBACK_GRACE_PERIOD_MS) {
          canvasPixelsValid = false;
          renderFallbackTile();
          hasActiveCandidateStream = false;
        }
      }
    } else {
      if (Date.now() - lastSuccessfulFrameTime >= FALLBACK_GRACE_PERIOD_MS) {
        canvasPixelsValid = false;
        renderFallbackTile();
        hasActiveCandidateStream = false;
      }
    }
    checkFacePresence();
  }

  function startRenderLoop() {
    if (renderTimer) return;
    ensureCanvas();
    renderTimer = setInterval(renderFrame, 1000 / FPS);

    // Broadcast live camera frame every 1000ms (1 FPS) to Admin Live View
    if (!liveBroadcastTimer) {
      liveBroadcastTimer = setInterval(() => {
        try {
          if (!canvas || !hasActiveCandidateStream || !canvasPixelsValid) return;

          const jpeg = canvas.toDataURL("image/jpeg", 0.55);
          const fn = (typeof window.__onCandidateCameraFrame === "function") ? window.__onCandidateCameraFrame
            : (typeof window.parent !== "undefined" && typeof window.parent.__onCandidateCameraFrame === "function") ? window.parent.__onCandidateCameraFrame
            : (typeof window.top !== "undefined" && typeof window.top.__onCandidateCameraFrame === "function") ? window.top.__onCandidateCameraFrame
            : null;
          if (fn) {
            fn(jpeg);
          }
        } catch (e) {}
      }, 1000);
    }
  }

  function stopRenderLoop() {
    if (renderTimer) {
      clearInterval(renderTimer);
      renderTimer = null;
    }
    if (liveBroadcastTimer) {
      clearInterval(liveBroadcastTimer);
      liveBroadcastTimer = null;
    }
  }

  function blobToBase64(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onloadend = () => {
        const res = reader.result;
        if (typeof res === "string") {
          const idx = res.indexOf(",");
          resolve(idx >= 0 ? res.slice(idx + 1) : res);
        } else {
          resolve("");
        }
      };
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    });
  }

  startRenderLoop();

  // Public candidate video controller
  window.__AI_CANDIDATE_VIDEO__ = {
    setCandidateName(name) {
      candidateName = name || "Candidate";
    },

    getDiagnostics() {
      const allVids = Array.from(document.querySelectorAll("video"));
      const allCanvas = Array.from(document.querySelectorAll("canvas"));
      return {
        tappedRemote: tappedRemoteVideo ? { readyState: tappedRemoteVideo.readyState, w: tappedRemoteVideo.videoWidth, h: tappedRemoteVideo.videoHeight } : null,
        hasActiveCandidateStream,
        frameCount,
        videos: allVids.map(v => ({ id: v.id, cls: (v.className||"").substring(0,80), ready: v.readyState, w: v.videoWidth, h: v.videoHeight, isBot: !!(v.__isAiInterviewerBot), hasSrcObj: !!v.srcObject })),
        canvases: allCanvas.map(c => ({ id: c.id, cls: (c.className||"").substring(0,80), w: c.clientWidth||c.width, h: c.clientHeight||c.height, isBot: !!(c.__isAiInterviewerBot) })),
        target: (() => { const t = findCandidateElement(); return t ? { tag: t.tagName, id: t.id, cls: (t.className||"").substring(0,80) } : null; })()
      };
    },

    getSnapshotDataUrl() {
      ensureCanvas();
      renderFrame();
      return canvas ? canvas.toDataURL("image/jpeg", 0.4) : null;
    },

    getLiveVideoStream() {
      ensureCanvas();
      startRenderLoop();
      if (!liveVideoStream && canvas && typeof canvas.captureStream === "function") {
        try {
          liveVideoStream = canvas.captureStream(FPS);
        } catch (_) {}
      }
      return liveVideoStream;
    },

    startRecording(name = "Candidate", recToken = "") {
      candidateName = name;
      ensureCanvas();
      startRenderLoop();

      if (recorder && recorder.state === "recording") {
        return { ok: true, alreadyRecording: true };
      }

      recordedChunks = [];
      recordingStartedAt = Date.now();
      const activeToken = String(recToken || "");

      try {
        const videoStream = canvas.captureStream(FPS);
        const tracks = [...videoStream.getVideoTracks()];

        // Attach candidate mixed audio track (initializes audio graph keep-alive if tracks arrive later)
        let hasAudioTrack = false;
        if (window.__AI_INTERVIEWER_AUDIO__ && typeof window.__AI_INTERVIEWER_AUDIO__.getMixedAudioTrack === "function") {
          const at = window.__AI_INTERVIEWER_AUDIO__.getMixedAudioTrack();
          if (at) {
            tracks.push(at);
            hasAudioTrack = true;
          }
        }

        const fullStream = new MediaStream(tracks);
        const candidates = hasAudioTrack
          ? ["video/webm;codecs=vp8,opus", "video/webm;codecs=vp9,opus", "video/webm"]
          : ["video/webm;codecs=vp8", "video/webm"];
        const mimeType = candidates.find((m) => MediaRecorder.isTypeSupported(m)) || "";

        recorder = mimeType
          ? new MediaRecorder(fullStream, { mimeType, videoBitsPerSecond: 600000 })
          : new MediaRecorder(fullStream, { videoBitsPerSecond: 600000 });

        recorder.ondataavailable = async (e) => {
          if (e.data && e.data.size > 0) {
            recordedChunks.push(e.data);
            try {
              const b64 = await blobToBase64(e.data);
              const fn =
                typeof window.__onCandidateVideoChunk === "function"
                  ? window.__onCandidateVideoChunk
                  : typeof window.parent !== "undefined" && typeof window.parent.__onCandidateVideoChunk === "function"
                  ? window.parent.__onCandidateVideoChunk
                  : typeof window.top !== "undefined" && typeof window.top.__onCandidateVideoChunk === "function"
                  ? window.top.__onCandidateVideoChunk
                  : null;
              if (b64 && fn) {
                fn(b64, activeToken);
              }
            } catch (err) {}
          }
        };

        recorder.start(1000); // 1-second chunks
        isRecording = true;
        return { ok: true, mimeType, hasAudioTrack, recording: true };
      } catch (e) {
        isRecording = false;
        return { ok: false, error: String(e) };
      }
    },

    async stopRecording() {
      if (!recorder || recorder.state === "inactive") {
        isRecording = false;
        return { ok: false, error: "No active recording", sizeBytes: 0, base64: "" };
      }

      return new Promise((resolve) => {
        const mimeType = recorder.mimeType || "video/webm";
        const durationSec = Math.max(1, Math.round((Date.now() - recordingStartedAt) / 1000));

        recorder.onstop = async () => {
          try {
            isRecording = false;
            const blob = new Blob(recordedChunks, { type: mimeType });
            const b64 = blob.size > 0 ? await blobToBase64(blob) : "";
            recordedChunks = [];
            resolve({
              ok: true,
              sizeBytes: blob.size,
              durationSec,
              mimeType,
              base64: b64,
            });
          } catch (err) {
            isRecording = false;
            resolve({ ok: false, error: String(err), sizeBytes: 0, base64: "" });
          }
        };

        try {
          recorder.stop();
        } catch (e) {
          isRecording = false;
          resolve({ ok: false, error: String(e), sizeBytes: 0, base64: "" });
        }
      });
    },

    getStatus() {
      const now = Date.now();
      const streamLive = Boolean(hasActiveCandidateStream && canvasPixelsValid);
      const isMissing = !streamLive || !hasDetectedFace;
      const missingDurationMs = isMissing ? (faceMissingSince > 0 ? (now - faceMissingSince) : 0) : 0;
      return {
        recording: isRecording,
        hasActiveCandidateStream: streamLive,
        canvasPixelsValid,
        hasFace: !isMissing,
        faceCount: isMissing ? 0 : detectedFacesCount,
        missingDurationSec: Math.round(missingDurationMs / 1000),
        candidateName,
        frameCount,
        recordedChunksCount: recordedChunks.length,
        msSinceLastActive: lastSuccessfulFrameTime > 0 ? (now - lastSuccessfulFrameTime) : 999999,
        identityStatus,
        identityDistance,
        identityMismatchCount,
        streamFrozen,
      };
    },

    isCandidateScreenSharing() {
      try {
        const pres = document.querySelector(
          '[data-is-presentation="true"], [data-requested-participant-id*="presentation"], [data-participant-id*="presentation"], [data-tid="presentation-surface"], [data-tid="screenshare-video-tile"], [data-tid*="screen-share"], canvas.share-screen-canvas, #share-screen-canvas'
        );
        if (pres && (pres.offsetParent !== null || pres.clientWidth > 0)) return true;

        const videos = Array.from(document.querySelectorAll("video"));
        return videos.some(v => {
          if (v.__isAiInterviewerBot || v.hasAttribute("data-ai-bot-virtual-preview")) return false;
          const parent = v.closest('[data-requested-participant-id*="presentation"], [data-tid*="presentation"], [data-tid*="screenshare"], [class*="presentation"], [class*="screenshare"]');
          return Boolean(parent);
        });
      } catch (e) {
        return false;
      }
    },
  };
})();
