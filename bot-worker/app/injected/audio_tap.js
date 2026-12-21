/**
 * Self-Hosted AI Interviewer Bot — Universal Incoming Audio Tap & Per-Question Recorder.
 *
 * Injected via Playwright `addInitScript` into ALL frames (main + iframes) BEFORE page scripts load.
 * Captures candidate audio across ALL 3 platforms via 3 complementary hooks:
 *   Hook 1: RTCPeerConnection incoming remote audio tracks (Google Meet, Microsoft Teams)
 *   Hook 2: HTMLMediaElement.srcObject setter (DOM <audio>/<video> streams)
 *   Hook 3: AudioNode.prototype.connect(ctx.destination) (Zoom Web Client WASM / AudioWorklet!)
 *
 * Mixes all candidate audio into a single AudioContext destination, records exact per-question
 * `.webm` (Opus) segments, and tracks live RMS amplitude for silence & frame-selection detection.
 */
(() => {
  if (window.__AI_INTERVIEWER_AUDIO__) return;

  const origAudioNodeConnect =
    typeof AudioNode !== "undefined" && AudioNode.prototype && AudioNode.prototype.connect
      ? AudioNode.prototype.connect
      : null;

  let audioCtx = null;
  let mixerDest = null;
  let analyser = null;
  let pcmInputGain = null;
  let pcmProc = null;
  let pcmMuteSink = null;
  let pcmEnabled = false;
  let pcmChunks = [];
  let pcmBufferedSamples = 0;
  let pcmWindowPeak = 0;
  let pcmChunksEmitted = 0;
  let liveIntercomEnabled = false;
  let intercomChunks = [];
  let intercomSamples = 0;
  let intercomWindowPeak = 0;
  let silentKeepAlive = null;
  const PCM_TARGET_SR = 16000;
  const PCM_FLUSH_SAMPLES = 24000; // 1.5s at 16 kHz mono Int16
  const INTERCOM_FLUSH_SAMPLES = 2400; // ~150ms low-latency 16 kHz mono Int16 for Admin Live Listen

  const tappedTrackIds = new Set();
  const activeSources = new Map();
  const foreignContextTapMap = new WeakMap(); // Foreign AudioContext -> MediaStreamAudioDestinationNode
  const tappedWebAudioNodes = new WeakSet();  // Prevent double-tapping same AudioNode

  let recorder = null;
  let recordedChunks = [];
  let activeSegId = 0;
  let currentSegmentIndex = -1;
  let segmentStartedAt = 0;

  let sessionRecorder = null;
  let sessionChunks = [];

  let lastSpeechAt = 0;
  let peakLevel = 0;
  let segmentMaxRms = 0;
  let noiseFloor = 0.006;
  let consecutiveSpeechFrames = 0;
  let segmentVoicedFrames = 0;
  let levelTimer = null;
  let wasmTapCount = 0;

  function safeConnect(src, dst) {
    if (origAudioNodeConnect) {
      return origAudioNodeConnect.call(src, dst);
    }
    return src.connect(dst);
  }

  function ensureAudioGraph() {
    if (audioCtx && mixerDest) {
      if (audioCtx.state === "suspended") {
        audioCtx.resume().catch(() => {});
      }
      return true;
    }
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      audioCtx = new AudioCtx();
      audioCtx.__AI_BOT_INTERNAL_CTX__ = true;
      mixerDest = audioCtx.createMediaStreamDestination();
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 512;
      pcmInputGain = audioCtx.createGain();
      pcmInputGain.gain.value = 1.0;

      // True digital-zero keep-alive clock so MediaRecorder maintains timestamps without sine bleed
      if (typeof audioCtx.createConstantSource === "function") {
        const silenceSrc = audioCtx.createConstantSource();
        silenceSrc.offset.value = 0;
        safeConnect(silenceSrc, mixerDest);
        silenceSrc.start();
        silentKeepAlive = silenceSrc;
      } else {
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        gain.gain.value = 0;
        safeConnect(osc, gain);
        safeConnect(gain, mixerDest);
        osc.start();
        silentKeepAlive = osc;
      }

      // Monitor live RMS speech energy with adaptive noise floor + hysteresis every 150ms
      const freqData = new Float32Array(analyser.fftSize);
      levelTimer = setInterval(() => {
        if (!analyser) return;
        analyser.getFloatTimeDomainData(freqData);
        let sumSq = 0;
        for (let i = 0; i < freqData.length; i++) {
          sumSq += freqData[i] * freqData[i];
        }
        const rms = Math.sqrt(sumSq / freqData.length);
        peakLevel = rms;
        if (rms > segmentMaxRms) {
          segmentMaxRms = rms;
        }
        const speechThreshold = Math.max(0.016, noiseFloor * 2.5);
        if (rms > speechThreshold) {
          consecutiveSpeechFrames += 1;
          if (consecutiveSpeechFrames >= 2) {
            lastSpeechAt = Date.now();
            segmentVoicedFrames += consecutiveSpeechFrames === 2 ? 2 : 1;
          }
        } else {
          consecutiveSpeechFrames = 0;
          const alpha = rms < noiseFloor ? 0.12 : 0.04;
          noiseFloor = Math.min(0.035, Math.max(0.004, noiseFloor * (1 - alpha) + rms * alpha));
        }
      }, 150);

      return true;
    } catch (e) {
      return false;
    }
  }

  function tapAudioTrack(track) {
    if (!track || track.kind !== "audio") return;
    if (track.__isAiInterviewerBot) return;
    if (tappedTrackIds.has(track.id)) return;
    if (track.label && track.label.toLowerCase().includes("ai interviewer")) return;

    if (!ensureAudioGraph()) return;

    try {
      tappedTrackIds.add(track.id);
      const stream = new MediaStream([track]);

      // Chromium WebRTC bug workaround (crbug.com/933677):
      // Remote WebRTC audio tracks produce silence in WebAudio unless also bound to a muted <audio> sink.
      let sinkEl = null;
      try {
        sinkEl = document.createElement("audio");
        sinkEl.__isAudioTapSink = true;
        sinkEl.muted = true;
        sinkEl.autoplay = true;
        sinkEl.srcObject = stream;
        sinkEl.play().catch(() => {});
      } catch (_) {}

      const source = audioCtx.createMediaStreamSource(stream);
      safeConnect(source, mixerDest);
      if (analyser) {
        safeConnect(source, analyser);
      }
      if (pcmInputGain) {
        safeConnect(source, pcmInputGain);
      }
      activeSources.set(track.id, { source, sinkEl });

      track.addEventListener("ended", () => {
        tappedTrackIds.delete(track.id);
        const entry = activeSources.get(track.id);
        if (entry) {
          try {
            entry.source.disconnect();
          } catch (_) {}
          if (entry.sinkEl) {
            try {
              entry.sinkEl.srcObject = null;
            } catch (_) {}
          }
          activeSources.delete(track.id);
        }
      });
    } catch (e) {
      tappedTrackIds.delete(track.id);
    }
  }

  const hookedAddTrackStreams = new WeakSet();
  function tapStream(stream) {
    if (!stream || stream.__isAiInterviewerBot || typeof stream.getAudioTracks !== "function") return;
    for (const track of stream.getAudioTracks()) {
      tapAudioTrack(track);
    }
    if (!hookedAddTrackStreams.has(stream) && typeof stream.addEventListener === "function") {
      hookedAddTrackStreams.add(stream);
      try {
        stream.addEventListener("addtrack", (ev) => {
          if (ev && ev.track && ev.track.kind === "audio") {
            tapAudioTrack(ev.track);
          }
        });
      } catch (_) {}
    }
  }

  // -------------------------------------------------------------------------
  // Hook 1: RTCPeerConnection incoming remote audio tracks (Google Meet, Teams)
  // -------------------------------------------------------------------------
  const OrigRTCPeerConnection = window.RTCPeerConnection || window.webkitRTCPeerConnection;
  if (OrigRTCPeerConnection) {
    const WrappedRTCPeerConnection = function (...args) {
      const pc = new OrigRTCPeerConnection(...args);
      pc.addEventListener("track", (event) => {
        if (pc.__isAiBotIntercomPc) return;
        if (event.track && event.track.kind === "audio") {
          tapAudioTrack(event.track);
        }
        if (event.streams) {
          for (const s of event.streams) {
            tapStream(s);
          }
        }
      });
      return pc;
    };
    WrappedRTCPeerConnection.prototype = OrigRTCPeerConnection.prototype;
    Object.setPrototypeOf(WrappedRTCPeerConnection, OrigRTCPeerConnection);
    window.RTCPeerConnection = WrappedRTCPeerConnection;
    if (window.webkitRTCPeerConnection) {
      window.webkitRTCPeerConnection = WrappedRTCPeerConnection;
    }
  }

  // -------------------------------------------------------------------------
  // Hook 2: HTMLMediaElement.srcObject + play() + periodic DOM audio scan
  // Catches remote <audio>/<video> even if muted initially (e.g., Teams/Meet)
  // -------------------------------------------------------------------------
  function tryTapMediaElement(el) {
    if (!el || el.__isAiInterviewerBot || el.__isAudioTapSink) return;
    try {
      if (el.hasAttribute && el.hasAttribute("data-ai-bot-virtual-preview")) return;
      const val = el.srcObject;
      if (val && typeof val.getAudioTracks === "function") {
        if (el.tagName === "AUDIO" || !el.muted || val.getAudioTracks().some((t) => !t.__isAiInterviewerBot)) {
          tapStream(val);
        }
      }
    } catch (_) {}
  }

  try {
    const desc = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, "srcObject");
    if (desc && desc.set && desc.get) {
      Object.defineProperty(HTMLMediaElement.prototype, "srcObject", {
        configurable: true,
        enumerable: true,
        get() {
          return desc.get.call(this);
        },
        set(val) {
          const res = desc.set.call(this, val);
          tryTapMediaElement(this);
          return res;
        },
      });
    }
    const origPlay = HTMLMediaElement.prototype.play;
    if (typeof origPlay === "function") {
      HTMLMediaElement.prototype.play = function (...args) {
        tryTapMediaElement(this);
        return origPlay.apply(this, args);
      };
    }
  } catch (e) {}

  setInterval(() => {
    try {
      if (typeof document === "undefined") return;
      document.querySelectorAll("audio, video").forEach((el) => tryTapMediaElement(el));
      if (audioCtx && audioCtx.state === "suspended") {
        audioCtx.resume().catch(() => {});
      }
    } catch (_) {}
  }, 1500);

  // -------------------------------------------------------------------------
  // Hook 3: AudioNode.prototype.connect(ctx.destination) — ZOOM WEB WASM AUDIO!
  // Zoom Web Client decodes voice in WebAssembly & plays via AudioWorkletNode /
  // ScriptProcessorNode / AudioBufferSourceNode -> audioCtx.destination.
  // Tapping every foreign node connecting to AudioDestinationNode captures 100%
  // of Zoom Web Client speaker audio with ZERO OS drivers!
  // -------------------------------------------------------------------------
  if (origAudioNodeConnect) {
    AudioNode.prototype.connect = function (destination, ...rest) {
      const result = origAudioNodeConnect.call(this, destination, ...rest);
      try {
        const srcCtx = this && this.context;
        if (
          srcCtx &&
          !srcCtx.__AI_BOT_INTERNAL_CTX__ &&
          destination &&
          destination === srcCtx.destination &&
          typeof srcCtx.createMediaStreamDestination === "function" &&
          !tappedWebAudioNodes.has(this)
        ) {
          tappedWebAudioNodes.add(this);
          let foreignDest = foreignContextTapMap.get(srcCtx);
          if (!foreignDest) {
            foreignDest = srcCtx.createMediaStreamDestination();
            foreignContextTapMap.set(srcCtx, foreignDest);
            tapStream(foreignDest.stream);
          }
          // Tap this speaker-bound node into our foreign MediaStreamAudioDestinationNode
          const outputIdx = typeof rest[0] === "number" ? rest[0] : 0;
          origAudioNodeConnect.call(this, foreignDest, outputIdx);
          wasmTapCount++;
        }
      } catch (_) {}
      return result;
    };
  }

  function pickMimeType() {
    const candidates = [
      "audio/webm;codecs=opus",
      "audio/webm",
      "audio/ogg;codecs=opus",
    ];
    for (const m of candidates) {
      if (typeof MediaRecorder !== "undefined" && MediaRecorder.isTypeSupported(m)) {
        return m;
      }
    }
    return "";
  }

  function blobToBase64(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onloadend = () => {
        const res = String(reader.result || "");
        const comma = res.indexOf(",");
        resolve(comma >= 0 ? res.slice(comma + 1) : res);
      };
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    });
  }

  function downsample16kInt16(float32, inputSr) {
    if (inputSr === PCM_TARGET_SR) {
      const out = new Int16Array(float32.length);
      for (let i = 0; i < float32.length; i++) {
        const s = Math.max(-1, Math.min(1, float32[i]));
        out[i] = s < 0 ? s * 32768 : s * 32767;
      }
      return out;
    }
    const ratio = inputSr / PCM_TARGET_SR;
    const newLen = Math.max(1, Math.round(float32.length / ratio));
    const out = new Int16Array(newLen);
    for (let i = 0; i < newLen; i++) {
      const pos = i * ratio;
      const idx = Math.floor(pos);
      const frac = pos - idx;
      const s0 = float32[idx] || 0;
      const s1 = float32[Math.min(float32.length - 1, idx + 1)] || s0;
      const v = Math.max(-1, Math.min(1, s0 + (s1 - s0) * frac));
      out[i] = v < 0 ? v * 32768 : v * 32767;
    }
    return out;
  }

  function int16ArrayToBase64(int16) {
    const bytes = new Uint8Array(int16.buffer, int16.byteOffset, int16.byteLength);
    let bin = "";
    const step = 0x8000;
    for (let i = 0; i < bytes.length; i += step) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, Math.min(i + step, bytes.length)));
    }
    return btoa(bin);
  }

  function resolvePcmEmitFn() {
    if (typeof window.__onCandidateAudioPcm === "function") return window.__onCandidateAudioPcm;
    try {
      if (typeof window.parent !== "undefined" && typeof window.parent.__onCandidateAudioPcm === "function") {
        return window.parent.__onCandidateAudioPcm;
      }
    } catch (_) {}
    try {
      if (typeof window.top !== "undefined" && typeof window.top.__onCandidateAudioPcm === "function") {
        return window.top.__onCandidateAudioPcm;
      }
    } catch (_) {}
    return null;
  }

  function resolveIntercomPcmEmitFn() {
    if (typeof window.__onLiveIntercomPcm === "function") return window.__onLiveIntercomPcm;
    try {
      if (typeof window.parent !== "undefined" && typeof window.parent.__onLiveIntercomPcm === "function") {
        return window.parent.__onLiveIntercomPcm;
      }
    } catch (_) {}
    try {
      if (typeof window.top !== "undefined" && typeof window.top.__onLiveIntercomPcm === "function") {
        return window.top.__onLiveIntercomPcm;
      }
    } catch (_) {}
    return null;
  }

  function flushIntercomWindow() {
    if (!intercomChunks.length || intercomSamples <= 0) return;
    const peak = intercomWindowPeak;
    const merged = new Int16Array(intercomSamples);
    let off = 0;
    for (const ch of intercomChunks) {
      merged.set(ch, off);
      off += ch.length;
    }
    intercomChunks = [];
    intercomSamples = 0;
    intercomWindowPeak = 0;
    const emitFn = resolveIntercomPcmEmitFn();
    if (!liveIntercomEnabled || peak < 0.0012 || !emitFn) return;
    try {
      const b64 = int16ArrayToBase64(merged);
      emitFn(b64, PCM_TARGET_SR);
    } catch (_) {}
  }

  function flushPcmWindow() {
    if (!pcmChunks.length || pcmBufferedSamples <= 0) return;
    const peak = pcmWindowPeak;
    const merged = new Int16Array(pcmBufferedSamples);
    let off = 0;
    for (const ch of pcmChunks) {
      merged.set(ch, off);
      off += ch.length;
    }
    pcmChunks = [];
    pcmBufferedSamples = 0;
    pcmWindowPeak = 0;
    const emitFn = resolvePcmEmitFn();
    if (peak < 0.004 || !emitFn) return;
    try {
      const b64 = int16ArrayToBase64(merged);
      pcmChunksEmitted += 1;
      if (pcmChunksEmitted === 1) {
        console.log("[AudioTap] First 16kHz PCM chunk emitted to live speaker proctor.");
      }
      emitFn(b64, PCM_TARGET_SR);
    } catch (_) {}
  }

  // Public API called from Python via Playwright evaluate(...)
  window.__AI_INTERVIEWER_AUDIO__ = {
    startSegment(qIndex = 0) {
      if (!ensureAudioGraph()) {
        return { ok: false, error: "AudioContext unavailable" };
      }
      if (recorder) {
        const oldRec = recorder;
        oldRec.ondataavailable = null;
        oldRec.onstop = null;
        oldRec.onerror = null;
        if (oldRec.state === "recording") {
          try {
            oldRec.stop();
          } catch (_) {}
        }
        recorder = null;
      }

      activeSegId += 1;
      const mySegId = activeSegId;
      const segChunks = [];
      recordedChunks = segChunks;
      currentSegmentIndex = qIndex;
      segmentStartedAt = Date.now();
      segmentMaxRms = 0;
      segmentVoicedFrames = 0;
      consecutiveSpeechFrames = 0;

      const mimeType = pickMimeType();
      try {
        const nextRec = mimeType
          ? new MediaRecorder(mixerDest.stream, { mimeType, audioBitsPerSecond: 64000 })
          : new MediaRecorder(mixerDest.stream);

        nextRec.ondataavailable = (ev) => {
          if (mySegId !== activeSegId) return;
          if (ev.data && ev.data.size > 0) {
            segChunks.push(ev.data);
          }
        };
        recorder = nextRec;
        recorder.__segChunks = segChunks;
        recorder.__segId = mySegId;
        nextRec.start(500);
        return {
          ok: true,
          qIndex,
          mimeType: nextRec.mimeType || mimeType || "audio/webm",
          tappedTracks: tappedTrackIds.size,
          wasmTapCount,
        };
      } catch (e) {
        return { ok: false, error: String(e) };
      }
    },

    stopSegment() {
      return new Promise((resolve) => {
        const qIdx = currentSegmentIndex;
        const durationMs = segmentStartedAt ? Date.now() - segmentStartedAt : 0;
        const maxRms = segmentMaxRms;
        const voicedFrames = segmentVoicedFrames;
        const voicedDurationMs = voicedFrames * 150;

        const targetRec = recorder;
        if (!targetRec || targetRec.state === "inactive") {
          resolve({
            ok: true,
            qIndex: qIdx,
            mimeType: "audio/webm",
            sizeBytes: 0,
            durationMs,
            maxRms,
            voicedFrames,
            voicedDurationMs,
            base64: "",
            tappedTracks: tappedTrackIds.size,
            wasmTapCount,
          });
          return;
        }

        const segChunks = Array.isArray(targetRec.__segChunks) ? targetRec.__segChunks : recordedChunks;
        const mimeType = targetRec.mimeType || "audio/webm";
        let settled = false;
        const finishStop = async () => {
          if (settled) return;
          settled = true;
          clearTimeout(stopTimer);
          targetRec.ondataavailable = null;
          targetRec.onstop = null;
          if (recorder === targetRec) {
            recorder = null;
            recordedChunks = [];
          }
          try {
            const blob = new Blob(segChunks, { type: mimeType });
            const b64 = blob.size > 0 ? await blobToBase64(blob) : "";
            resolve({
              ok: true,
              qIndex: qIdx,
              mimeType,
              sizeBytes: blob.size,
              durationMs,
              maxRms,
              voicedFrames,
              voicedDurationMs,
              base64: b64,
              tappedTracks: tappedTrackIds.size,
              wasmTapCount,
            });
          } catch (e) {
            resolve({ ok: false, qIndex: qIdx, error: String(e), sizeBytes: 0, maxRms, voicedFrames, voicedDurationMs, base64: "" });
          }
        };

        const stopTimer = setTimeout(finishStop, 3000);
        targetRec.onstop = finishStop;

        try {
          targetRec.stop();
        } catch (e) {
          clearTimeout(stopTimer);
          if (recorder === targetRec) recorder = null;
          resolve({ ok: false, qIndex: qIdx, error: String(e), sizeBytes: 0, maxRms, voicedFrames, voicedDurationMs, base64: "" });
        }
      });
    },

    getStatus() {
      return {
        tappedTracks: tappedTrackIds.size,
        wasmTapCount,
        recording: Boolean(recorder && recorder.state === "recording"),
        currentSegmentIndex,
        rmsLevel: peakLevel,
        segmentMaxRms,
        noiseFloor: Number(noiseFloor.toFixed(5)),
        isSpeaking: consecutiveSpeechFrames >= 2,
        voicedFrames: segmentVoicedFrames,
        voicedDurationMs: segmentVoicedFrames * 150,
        lastSpeechAt,
        msSinceSpeech: lastSpeechAt ? Date.now() - lastSpeechAt : null,
        pcmEnabled,
        pcmChunksEmitted,
      };
    },

    tapExternalStream(stream) {
      tapStream(stream);
      return { tappedTracks: tappedTrackIds.size, wasmTapCount };
    },

    getMixedAudioTrack() {
      try {
        if (!ensureAudioGraph()) return null;
        if (mixerDest && mixerDest.stream) {
          const tracks = mixerDest.stream.getAudioTracks();
          if (tracks.length > 0) return tracks[0];
        }
      } catch (e) {}
      return null;
    },

    startSessionAudio() {
      if (!ensureAudioGraph()) return { ok: false };
      if (sessionRecorder && sessionRecorder.state === "recording") {
        return { ok: true, alreadyRecording: true };
      }
      sessionChunks = [];
      const mimeType = pickMimeType();
      try {
        sessionRecorder = mimeType
          ? new MediaRecorder(mixerDest.stream, { mimeType, audioBitsPerSecond: 64000 })
          : new MediaRecorder(mixerDest.stream);
        sessionRecorder.ondataavailable = (ev) => {
          if (ev.data && ev.data.size > 0) sessionChunks.push(ev.data);
        };
        sessionRecorder.start(1000);
        return { ok: true };
      } catch (e) {
        return { ok: false, error: String(e) };
      }
    },

    stopSessionAudio() {
      return new Promise((resolve) => {
        if (!sessionRecorder || sessionRecorder.state === "inactive") {
          resolve({ ok: false, sizeBytes: 0, base64: "" });
          return;
        }
        const mimeType = sessionRecorder.mimeType || "audio/webm";
        sessionRecorder.onstop = async () => {
          try {
            const blob = new Blob(sessionChunks, { type: mimeType });
            const b64 = blob.size > 0 ? await blobToBase64(blob) : "";
            sessionChunks = [];
            resolve({ ok: blob.size > 0, sizeBytes: blob.size, base64: b64 });
          } catch (e) {
            resolve({ ok: false, sizeBytes: 0, base64: "" });
          }
        };
        try {
          sessionRecorder.stop();
        } catch (e) {
          resolve({ ok: false, sizeBytes: 0, base64: "" });
        }
      });
    },

    startPcmStream() {
      if (!ensureAudioGraph() || !pcmInputGain) return { ok: false };
      if (pcmEnabled && pcmProc) return { ok: true, alreadyRunning: true, tappedTracks: tappedTrackIds.size };
      try {
        pcmChunks = [];
        pcmBufferedSamples = 0;
        pcmWindowPeak = 0;
        pcmMuteSink = audioCtx.createGain();
        pcmMuteSink.gain.value = 0;
        pcmProc = audioCtx.createScriptProcessor(4096, 1, 1);
        pcmProc.onaudioprocess = (ev) => {
          if (!pcmEnabled && !liveIntercomEnabled) return;
          const input = ev.inputBuffer.getChannelData(0);
          let maxAbs = 0;
          for (let i = 0; i < input.length; i++) {
            const a = Math.abs(input[i]);
            if (a > maxAbs) maxAbs = a;
          }
          const resampled = downsample16kInt16(input, audioCtx.sampleRate || 48000);
          if (pcmEnabled) {
            if (maxAbs > pcmWindowPeak) pcmWindowPeak = maxAbs;
            pcmChunks.push(resampled);
            pcmBufferedSamples += resampled.length;
            if (pcmBufferedSamples >= PCM_FLUSH_SAMPLES) {
              flushPcmWindow();
            }
          }
          if (liveIntercomEnabled) {
            if (maxAbs > intercomWindowPeak) intercomWindowPeak = maxAbs;
            intercomChunks.push(resampled);
            intercomSamples += resampled.length;
            if (intercomSamples >= INTERCOM_FLUSH_SAMPLES) {
              flushIntercomWindow();
            }
          }
        };
        safeConnect(pcmInputGain, pcmProc);
        safeConnect(pcmProc, pcmMuteSink);
        safeConnect(pcmMuteSink, audioCtx.destination);
        pcmEnabled = true;
        return { ok: true, tappedTracks: tappedTrackIds.size };
      } catch (e) {
        return { ok: false, error: String(e) };
      }
    },

    setIntercomEnabled(enabled) {
      const nextVal = !!enabled;
      if (liveIntercomEnabled === nextVal && (!nextVal || (pcmEnabled && pcmProc))) {
        return { ok: true, liveIntercomEnabled };
      }
      liveIntercomEnabled = nextVal;
      intercomChunks = [];
      intercomSamples = 0;
      intercomWindowPeak = 0;
      if (liveIntercomEnabled && (!pcmEnabled || !pcmProc)) {
        this.startPcmStream();
      }
      return { ok: true, liveIntercomEnabled };
    },

    stopPcmStream() {
      pcmEnabled = false;
      liveIntercomEnabled = false;
      pcmChunks = [];
      pcmBufferedSamples = 0;
      pcmWindowPeak = 0;
      intercomChunks = [];
      intercomSamples = 0;
      intercomWindowPeak = 0;
      try { if (pcmProc) pcmProc.disconnect(); } catch (_) {}
      try { if (pcmMuteSink) pcmMuteSink.disconnect(); } catch (_) {}
      pcmProc = null;
      pcmMuteSink = null;
      return { ok: true };
    },
  };
})();
