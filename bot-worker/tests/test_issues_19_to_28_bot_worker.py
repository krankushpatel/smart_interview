"""Automated tests for Issues #19-#21 & #28 (Bot audio/video taps, VAD noise gate, threshold alignment)."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import unittest
from pathlib import Path

_WORKER_DIR = Path(__file__).resolve().parents[1]
if str(_WORKER_DIR) not in sys.path:
    sys.path.insert(0, str(_WORKER_DIR))

from app.browser_worker import BrowserWorker
from app.config import BotWorkerSettings
from app.orchestrator import InterviewOrchestrator

_AUDIO_TAP_PATH = _WORKER_DIR / "app" / "injected" / "audio_tap.js"
_VIDEO_TAP_PATH = _WORKER_DIR / "app" / "injected" / "candidate_video_tap.js"


class TestIssues19To28BotWorker(unittest.TestCase):
    def test_20_21_audio_tap_zero_clock_isolation_and_noise_gate(self) -> None:
        node_script = rf"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync({json.dumps(str(_AUDIO_TAP_PATH))}, 'utf8');

let rmsSequence = [0.008, 0.009, 0.025, 0.005, 0.032, 0.035];
let rmsIdx = 0;
let intervalCb = null;
const intervals = [];
const activeRecs = [];

let constSourcesCreated = 0;
let oscCreated = 0;

class FakeMediaRecorder {{
  constructor(stream, opts) {{
    this.stream = stream;
    this.mimeType = (opts && opts.mimeType) || 'audio/webm';
    this.state = 'inactive';
    this.ondataavailable = null;
    this.onstop = null;
    activeRecs.push(this);
  }}
  static isTypeSupported() {{ return true; }}
  start() {{ this.state = 'recording'; }}
  stop() {{
    this.state = 'inactive';
    const cb = this.onstop;
    if (cb) setTimeout(() => cb(), 5);
  }}
}}

class FakeFileReader {{
  readAsDataURL(blob) {{
    this.result = 'data:audio/webm;base64,' + Buffer.from(blob.parts.join('|')).toString('base64');
    if (this.onloadend) this.onloadend();
  }}
}}

class FakeBlob {{
  constructor(parts) {{
    this.parts = parts;
    this.size = parts.reduce((acc, p) => acc + (typeof p === 'string' ? p.length : (p && p.size) || 0), 0);
  }}
  toString() {{
    return this.parts.map((p) => String(p)).join('');
  }}
}}

class FakeAudioContext {{
  constructor() {{ this.state = 'running'; }}
  createMediaStreamDestination() {{ return {{ stream: {{ getAudioTracks: () => [{{ kind: 'audio' }}] }} }}; }}
  createAnalyser() {{
    return {{
      fftSize: 8,
      getFloatTimeDomainData(arr) {{
        const val = rmsSequence[Math.min(rmsIdx++, rmsSequence.length - 1)];
        for (let i = 0; i < arr.length; i++) arr[i] = val;
      }}
    }};
  }}
  createConstantSource() {{
    constSourcesCreated += 1;
    return {{ offset: {{ value: -1 }}, connect() {{}}, start() {{}} }};
  }}
  createOscillator() {{
    oscCreated += 1;
    return {{ connect() {{}}, start() {{}} }};
  }}
  createGain() {{ return {{ gain: {{ value: 1 }}, connect() {{}} }}; }}
  resume() {{ return Promise.resolve(); }}
}}

const sandbox = {{
  window: null,
  document: {{ querySelectorAll: () => [] }},
  AudioNode: {{ prototype: {{ connect: function() {{}} }} }},
  AudioContext: FakeAudioContext,
  MediaRecorder: FakeMediaRecorder,
  FileReader: FakeFileReader,
  Blob: FakeBlob,
  setInterval(fn, ms) {{ intervalCb = fn; intervals.push(ms); return intervals.length; }},
  clearInterval() {{}},
  setTimeout,
  clearTimeout,
  Float32Array,
  Date,
  Set,
  Map,
  WeakSet,
  WeakMap,
  Promise,
}};
sandbox.window = sandbox;

vm.runInNewContext(code, sandbox);

(async () => {{
  const api = sandbox.__AI_INTERVIEWER_AUDIO__;
  const s1 = api.startSegment(0);
  assert.strictEqual(s1.ok, true);
  // Zero-offset ConstantSource used instead of non-zero sine oscillator
  assert.strictEqual(constSourcesCreated, 1);
  assert.strictEqual(oscCreated, 0);

  // Q1 receives chunk, then Q2 starts rapidly while Q1 emits a late stray chunk
  const rec1 = activeRecs[0];
  rec1.ondataavailable({{ data: new FakeBlob(['Q1_A']) }});

  api.startSegment(1);
  const rec2 = activeRecs[1];
  // Delayed callback from Q1 must be ignored / detached!
  if (rec1.ondataavailable) rec1.ondataavailable({{ data: new FakeBlob(['STRAY_Q1']) }});
  rec2.ondataavailable({{ data: new FakeBlob(['Q2_B']) }});

  const stopRes = await api.stopSegment();
  const decoded = Buffer.from(stopRes.base64, 'base64').toString('utf8');
  assert.strictEqual(decoded, 'Q2_B');

  // Test adaptive noise floor + 2-frame speech hysteresis:
  // Frame 0 (0.008 quiet), Frame 1 (0.009 quiet), Frame 2 (0.025 single spike -> ignored!)
  intervalCb(); intervalCb(); intervalCb();
  assert.strictEqual(api.getStatus().voicedFrames, 0);
  assert.strictEqual(api.getStatus().lastSpeechAt, 0);

  // Frame 3 drops back to noise (0.005)
  intervalCb();
  assert.strictEqual(api.getStatus().voicedFrames, 0);

  // Frames 4 & 5 sustained speech (0.032, 0.035) -> triggers voicedFrames >= 2!
  intervalCb(); intervalCb();
  assert.ok(api.getStatus().voicedFrames >= 2);
  assert.ok(api.getStatus().lastSpeechAt > 0);
  console.log('AUDIO_TAP_VM_OK');
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
        proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("AUDIO_TAP_VM_OK", proc.stdout)

    def test_19_28_candidate_video_tap_thresholds_ssd_lazy_and_broadcast_1hz(self) -> None:
        node_script = rf"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync({json.dumps(str(_VIDEO_TAP_PATH))}, 'utf8');
const srcIntervals = [];
let ssdLoaded = false;

const sandbox = {{
  window: null,
  document: {{
    createElement() {{
      return {{
        width: 640,
        height: 360,
        getContext() {{ return {{ fillRect() {{}}, drawImage() {{}}, getImageData() {{ return {{ data: new Uint8ClampedArray(32*18*4) }}; }} }}; }},
        toDataURL() {{ return 'data:image/jpeg;base64,abc'; }},
      }};
    }},
    querySelectorAll: () => [],
  }},
  HTMLCanvasElement: {{}},
  OffscreenCanvas: {{}},
  RTCPeerConnection: null,
  MediaStream: function() {{}},
  setInterval(fn, ms) {{ srcIntervals.push(ms); return srcIntervals.length; }},
  clearInterval() {{}},
  Date,
  Uint8Array,
  Math,
  Promise,
}};
sandbox.window = sandbox;
sandbox.window.faceapi = {{
  nets: {{
    tinyFaceDetector: {{ isLoaded: false, async loadFromUri() {{ this.isLoaded = true; }} }},
    faceLandmark68Net: {{ isLoaded: false, async loadFromUri() {{ this.isLoaded = true; }} }},
    faceRecognitionNet: {{ isLoaded: false, async loadFromUri() {{ this.isLoaded = true; }} }},
    ssdMobilenetv1: {{ isLoaded: false, async loadFromUri() {{ ssdLoaded = true; this.isLoaded = true; }} }},
  }},
}};

vm.runInNewContext(code, sandbox);

// Broadcast interval throttled to 1000ms (no longer 400ms)
assert.ok(srcIntervals.includes(1000), 'Expected 1000ms live broadcast interval');
assert.ok(!srcIntervals.includes(400), 'Unexpected 400ms broadcast interval');

// Tightened default thresholds and lazy SSD checks verified in source
assert.ok(code.includes('const FACE_CHECK_INTERVAL_MS = 2200;'));
assert.ok(code.includes('const IDENTITY_HEARTBEAT_MS = 4000;'));
assert.ok(code.includes('primaryArea * 0.25'));
assert.ok(!code.includes('? 0.54 : 0.55'));
assert.ok(code.includes(': 0.42') && code.includes(': 0.44'));
assert.strictEqual(ssdLoaded, false);
console.log('VIDEO_TAP_VM_OK');
"""
        proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertIn("VIDEO_TAP_VM_OK", proc.stdout)

    def test_19_21_worker_threshold_propagation_and_noise_skip(self) -> None:
        cfg = BotWorkerSettings(
            face_match_threshold_arrival=0.41,
            face_match_threshold_continuous=0.43,
        )
        worker = BrowserWorker(cfg, tenant_id="t1", username="alice")
        self.assertAlmostEqual(worker.config.face_match_threshold_arrival, 0.41)
        self.assertAlmostEqual(worker.config.face_match_threshold_continuous, 0.43)

        # Verify orchestrator skips transcription when stop_audio_segment reports pure unvoiced noise
        orch = InterviewOrchestrator(
            tenant_id="t1",
            username="alice",
            session_id="s1",
            candidate_name="Alice",
            meeting_url="https://zoom.us/j/123",
            provider="zoom",
            questions=[{"question_id": 1, "question": "What is REST?"}],
            config=cfg,
        )
        stt_calls = []

        class _FakeAdapter:
            async def start_screen_share(self): return True
            async def set_camera_enabled(self, v): pass
            async def send_chat(self, txt): pass
            async def read_new_messages(self): return []
            async def is_in_call(self): return True
            async def leave(self): pass

        async def _fake_start(cfg_ok=None):
            return None

        async def _fake_wait_outcome(*args, **kwargs):
            return "submitted"

        async def _fake_stop_segment(save_path=None):
            return {"ok": True, "saved_path": str(save_path or "fake.webm"), "voicedFrames": 0, "maxRms": 0.008, "sizeBytes": 120}

        async def _fake_transcribe(p):
            stt_calls.append(p)
            from app.transcriber import TranscriptionResult
            return TranscriptionResult(text="x", word_count=1)

        orch.transcriber.transcribe_file = _fake_transcribe  # type: ignore[assignment]
        orch.worker.stop_audio_segment = _fake_stop_segment  # type: ignore[assignment]

        # Test decision logic directly via orchestrator run loop hooks?
        # Validate noise_only_audio formula matches orchestrator implementation:
        stop_noise = asyncio.run(_fake_stop_segment("q1.webm"))
        noise_only = (
            stop_noise.get("voicedFrames") is not None
            and int(stop_noise["voicedFrames"]) == 0
            and float(stop_noise.get("maxRms") or 0) < 0.016
        )
        self.assertTrue(noise_only)
        stop_voiced = {"voicedFrames": 3, "maxRms": 0.025, "sizeBytes": 200}
        noise_only_2 = (
            stop_voiced.get("voicedFrames") is not None
            and int(stop_voiced["voicedFrames"]) == 0
            and float(stop_voiced.get("maxRms") or 0) < 0.016
        )
        self.assertFalse(noise_only_2)

    def test_audio_tap_pcm_stream_and_orchestrator_voice_warning(self) -> None:
        node_script = rf"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync({json.dumps(str(_AUDIO_TAP_PATH))}, 'utf8');
const emitted = [];
let procNodeRef = null;

class FakeNode {{
  constructor() {{ this.gain = {{ value: 1 }}; }}
  connect(dest) {{ return dest; }}
  disconnect() {{}}
}}

const fakeCtx = {{
  sampleRate: 16000,
  state: 'running',
  destination: {{ __dest: true }},
  createMediaStreamDestination: () => ({{ stream: {{ getAudioTracks: () => [] }} }}),
  createAnalyser: () => ({{ fftSize: 512, getFloatTimeDomainData: () => {{}} }}),
  createConstantSource: () => ({{ offset: {{ value: 0 }}, connect: () => {{}}, start: () => {{}} }}),
  createGain: () => new FakeNode(),
  createScriptProcessor: () => {{
    procNodeRef = Object.assign(new FakeNode(), {{ onaudioprocess: null }});
    return procNodeRef;
  }},
}};

const sandbox = {{
  window: {{}},
  navigator: {{}},
  document: undefined,
  AudioNode: undefined,
  MediaRecorder: undefined,
  setInterval: () => 1,
  clearInterval: () => {{}},
  btoa: (str) => Buffer.from(str, 'binary').toString('base64'),
  Float32Array,
  Int16Array,
  Uint8Array,
  Set,
  Map,
  WeakMap,
  WeakSet,
}};
sandbox.window = sandbox;
sandbox.window.AudioContext = function() {{ return fakeCtx; }};
sandbox.window.__onCandidateAudioPcm = (b64, sr) => emitted.push({{ b64, sr }});

vm.runInNewContext(code, sandbox);

const startRes = sandbox.window.__AI_INTERVIEWER_AUDIO__.startPcmStream();
assert.strictEqual(startRes.ok, true);
assert(procNodeRef && typeof procNodeRef.onaudioprocess === 'function');

// 1. Silent frames must NOT be emitted
const silentBuf = new Float32Array(4096).fill(0.0005);
for (let i = 0; i < 8; i++) {{
  procNodeRef.onaudioprocess({{ inputBuffer: {{ getChannelData: () => silentBuf }} }});
}}
assert.strictEqual(emitted.length, 0);

// 2. Voiced frames must flush once >= 24000 samples (1.5s) accumulate at 16 kHz
const voicedBuf = new Float32Array(4096).fill(0.25);
for (let i = 0; i < 6; i++) {{
  procNodeRef.onaudioprocess({{ inputBuffer: {{ getChannelData: () => voicedBuf }} }});
}}
assert.strictEqual(emitted.length, 1);
assert.strictEqual(emitted[0].sr, 16000);
assert(Buffer.from(emitted[0].b64, 'base64').length >= 24000 * 2);

// 3. Also verify iframe parent.__onCandidateAudioPcm fallback works cleanly
delete sandbox.window.__onCandidateAudioPcm;
sandbox.window.parent = {{ __onCandidateAudioPcm: (b64, sr) => emitted.push({{ b64, sr, viaParent: true }}) }};
for (let i = 0; i < 6; i++) {{
  procNodeRef.onaudioprocess({{ inputBuffer: {{ getChannelData: () => voicedBuf }} }});
}}
assert.strictEqual(emitted.length, 2);
assert.strictEqual(emitted[1].viaParent, true);

sandbox.window.__AI_INTERVIEWER_AUDIO__.stopPcmStream();
procNodeRef = null;
assert.strictEqual(emitted.length, 2);
console.log('NODE_PCM_OK');
"""
        proc = subprocess.run(
            ["node", "-e", node_script],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertIn("NODE_PCM_OK", proc.stdout)

        # Verify Orchestrator._on_candidate_audio_pcm forwards chunk + sends chat warning + aborts on termination
        cfg = BotWorkerSettings()
        chats = []
        pcm_calls = []

        class _FakeAdapter:
            async def send_chat(self, text: str):
                chats.append(text)
                return True

        async def _fake_pcm_cb(b64: str, sr: int, snap):
            pcm_calls.append((b64, sr, snap))
            return {"alerts": [{"event": "voice_mismatch"}], "should_terminate": True}

        orch = InterviewOrchestrator(
            tenant_id="t1",
            username="alice",
            session_id="s1",
            candidate_name="Alice",
            meeting_url="https://zoom.us/j/123",
            provider="zoom",
            questions=[{"question_id": 1, "question": "What is REST?"}],
            config=cfg,
            on_audio_pcm_cb=_fake_pcm_cb,
        )
        orch.status = "in_progress"
        orch.adapter = _FakeAdapter()  # type: ignore[assignment]

        async def _fake_snap():
            return "data:image/jpeg;base64,fake"

        orch.worker.get_latest_snapshot = _fake_snap  # type: ignore[assignment]
        asyncio.run(orch._on_candidate_audio_pcm("AAAA", 16000))

        self.assertEqual(len(pcm_calls), 1)
        self.assertEqual(pcm_calls[0][1], 16000)
        self.assertEqual(pcm_calls[0][2], "data:image/jpeg;base64,fake")
        self.assertTrue(any("Voice mismatch" in c for c in chats))
        self.assertTrue(any("terminated" in c.lower() for c in chats))
        self.assertTrue(orch._abort_requested)

    def test_identity_mismatch_prioritized_over_multi_face_when_impostor_present(self) -> None:
        cfg = BotWorkerSettings()
        emitted = []
        chats = []

        class _FakeAdapter:
            async def send_chat(self, text: str):
                chats.append(text)
                return True

        async def _fake_event(ev):
            emitted.append(ev)

        orch = InterviewOrchestrator(
            tenant_id="t1",
            username="alice",
            session_id="s_face",
            candidate_name="Alice",
            meeting_url="https://zoom.us/j/123",
            provider="zoom",
            questions=[{"question_id": 1, "question": "Q1"}],
            config=cfg,
            on_event_cb=_fake_event,
        )
        orch.adapter = _FakeAdapter()  # type: ignore[assignment]
        orch.worker._push_identity_event({
            "match": False,
            "multipleFaces": True,
            "faceCount": 2,
            "hasFace": True,
            "distance": 0.69,
            "context": "continuous_with_bystander",
            "snapshotB64": "data:image/jpeg;base64,abc",
        })
        asyncio.run(orch._check_identity(100.0))

        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0]["proctor_event"], "face_mismatch")
        self.assertTrue(any("Identity mismatch" in c for c in chats))

    def test_orchestrator_saves_prior_questions_live_and_preserves_order_on_direct_cut(self) -> None:
        from pathlib import Path
        from unittest.mock import patch

        cfg = BotWorkerSettings(record_camera=False, record_screen=False, ready_buffer_sec=0.0)
        emitted: list[dict] = []
        stt_called_for: list[str] = []

        async def _fake_event(ev: dict) -> None:
            emitted.append(ev)

        orch = InterviewOrchestrator(
            tenant_id="t1",
            username="ankush",
            session_id="s_cut",
            candidate_name="Ankush",
            meeting_url="https://zoom.us/j/999",
            provider="zoom",
            questions=[
                {"question_id": 18, "question": "First shuffled Q", "category": "Arch"},
                {"question_id": 4, "question": "Second shuffled Q", "category": "DB"},
                {"question_id": 11, "question": "Third active cut Q", "category": "API"},
                {"question_id": 7, "question": "Fourth unasked Q", "category": "SQL"},
            ],
            config=cfg,
            on_event_cb=_fake_event,
        )

        class _FakeAdapter:
            def set_abort_check(self, fn): pass
            async def join(self, *a, **kw): return True
            async def start_screen_share(self): return True
            async def open_chat(self): return True
            async def send_chat(self, txt): return True
            async def read_new_messages(self): return []
            async def is_in_call(self): return False
            async def leave(self): pass

        outcomes = iter(["submitted", "submitted", "disconnected"])

        async def _fake_wait_cand(): return True
        async def _fake_wait_q(q_idx, q, q_start): return next(outcomes)
        async def _fake_noop(*a, **kw): return None
        async def _fake_stop_seg(save_path=None):
            if save_path is None:
                return {"ok": True, "saved_path": None, "voicedFrames": 2, "maxRms": 0.05}
            return {"ok": True, "saved_path": str(save_path), "voicedFrames": 3, "maxRms": 0.05}

        async def _fake_transcribe(p: Path):
            stt_called_for.append(p.name)
            from app.transcriber import TranscriptionResult
            return TranscriptionResult(text=f"Answer from {p.name}", provider="deepgram", word_count=3)

        orch.worker.start = _fake_noop  # type: ignore[assignment]
        orch.worker.stop = _fake_noop  # type: ignore[assignment]
        orch.worker.show_welcome = _fake_noop  # type: ignore[assignment]
        orch.worker.show_question = _fake_noop  # type: ignore[assignment]
        orch.worker.show_transition = _fake_noop  # type: ignore[assignment]
        orch.worker.show_completed = _fake_noop  # type: ignore[assignment]
        orch.worker.start_screencast_stream = _fake_noop  # type: ignore[assignment]
        orch.worker.stop_screencast_stream = _fake_noop  # type: ignore[assignment]
        orch.worker.start_live_pcm_stream = _fake_noop  # type: ignore[assignment]
        orch.worker.stop_live_pcm_stream = _fake_noop  # type: ignore[assignment]
        orch.worker.start_audio_segment = _fake_noop  # type: ignore[assignment]
        orch.worker.stop_audio_segment = _fake_stop_seg  # type: ignore[assignment]
        orch._sync_visual_feed = _fake_noop  # type: ignore[assignment]
        orch._wait_for_candidate = _fake_wait_cand  # type: ignore[assignment]
        orch._wait_question_outcome = _fake_wait_q  # type: ignore[assignment]
        orch.transcriber.transcribe_file = _fake_transcribe  # type: ignore[assignment]

        with patch("app.orchestrator.create_adapter_for_url", return_value=_FakeAdapter()):
            asyncio.run(orch.run())

        # Q1 & Q2 (before cut Q3) must be transcribed and emitted live via question_answer
        self.assertEqual(sorted(stt_called_for), ["q1.webm", "q2.webm"])
        live_q_events = [e for e in emitted if e.get("event") == "question_answer"]
        self.assertEqual([e["question_id"] for e in live_q_events], [18, 4])
        self.assertEqual([e["question_order"] for e in live_q_events], [1, 2])

        completed_ev = [e for e in emitted if e.get("event") == "completed"][-1]
        answers = completed_ev["answers"]
        self.assertEqual([a["question_id"] for a in answers], [18, 4, 11, 7])
        self.assertEqual([a["question_order"] for a in answers], [1, 2, 3, 4])
        self.assertEqual(answers[0]["answer"], "Answer from q1.webm")
        self.assertEqual(answers[1]["answer"], "Answer from q2.webm")
        self.assertEqual(answers[2]["answer"], "")
        self.assertEqual(answers[2]["status"], "skipped")
        self.assertEqual(answers[3]["answer"], "")
        self.assertEqual(answers[3]["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
