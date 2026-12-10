import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  getSpeakableQuestionText,
  pickPreferredEnglishVoiceIndex,
  splitIntoSpeechChunks,
} from './question-tts.helpers.ts';
import {
  evaluateDisplayEnvironment,
  isSecondaryWindowPlacement,
  type DisplayEnvironmentSnapshot,
} from './display-proctor.ts';

function baseDesktopSnap(overrides: Partial<DisplayEnvironmentSnapshot> = {}): DisplayEnvironmentSnapshot {
  return {
    isMobile: false,
    isSecureContext: true,
    hasIsExtendedApi: true,
    isExtended: false,
    screenCount: null,
    screenAvailLeft: 0,
    screenAvailTop: 0,
    screenWidth: 1920,
    screenHeight: 1080,
    windowScreenX: 0,
    windowScreenY: 0,
    ...overrides,
  };
}

describe('Feature 1: Question TTS Helpers', () => {
  it('returns cleaned question text and protects hide_from_student questions', () => {
    assert.equal(getSpeakableQuestionText(null), '');
    assert.equal(
      getSpeakableQuestionText({ question: '  Explain   the\nCAP   theorem?  ', hide_from_student: false }),
      'Explain the CAP theorem?',
    );
    assert.equal(
      getSpeakableQuestionText({ question: 'Secret hidden question text', hide_from_student: true }),
      'Look carefully at the diagram above and explain your answer.',
    );
  });

  it('splits long questions cleanly within chunk caps on sentence/word bounds', () => {
    const longQ =
      'First sentence explains the distributed lock problem in detail across multiple services. ' +
      'Second sentence asks how fencing tokens prevent stale writes after a stop-the-world GC pause? ' +
      'Third sentence requests concrete failure scenarios and recovery invariants.';
    const chunks = splitIntoSpeechChunks(longQ, 120);
    assert.ok(chunks.length >= 2);
    for (const c of chunks) {
      assert.ok(c.length <= 120, `chunk exceeded cap: ${c.length}`);
    }
    assert.equal(chunks.join(' ').replace(/\s+/g, ' ').trim(), longQ);
  });

  it('prefers English natural/local voices cleanly', () => {
    const voices = [
      { lang: 'es-ES', name: 'Spanish', localService: true },
      { lang: 'en-GB', name: 'Generic UK', localService: false },
      { lang: 'en-US', name: 'Microsoft Natural English', localService: true },
    ];
    assert.equal(pickPreferredEnglishVoiceIndex(voices), 2);
    assert.equal(pickPreferredEnglishVoiceIndex([{ lang: 'fr-FR', name: 'French' }]), -1);
  });
});

describe('Feature 3: Web Portal Display / Multi-Screen Proctor Helpers', () => {
  it('allows normal single-monitor Chrome/Edge setups including taskbar offsets & Windows -8px snap', () => {
    assert.deepEqual(evaluateDisplayEnvironment(baseDesktopSnap()), {
      supported: true,
      multiScreenDetected: false,
      reason: 'none',
      message: '',
    });

    // Windows 11 maximized window has screenX = -8, screenY = -8; vertical left taskbar sets availLeft = 64
    const singleWithOffsets = baseDesktopSnap({
      screenAvailLeft: 64,
      screenAvailTop: 0,
      windowScreenX: -8,
      windowScreenY: -8,
    });
    assert.equal(isSecondaryWindowPlacement(singleWithOffsets), false);
    assert.equal(evaluateDisplayEnvironment(singleWithOffsets).multiScreenDetected, false);
  });

  it('detects extended external screen immediately via Screen.isExtended', () => {
    const res = evaluateDisplayEnvironment(baseDesktopSnap({ isExtended: true }));
    assert.equal(res.multiScreenDetected, true);
    assert.equal(res.reason, 'extended_display');
    assert.equal(res.supported, true);
  });

  it('detects multiple displays from Window Management screenCount when granted', () => {
    const res = evaluateDisplayEnvironment(baseDesktopSnap({ isExtended: false, screenCount: 2 }));
    assert.equal(res.multiScreenDetected, true);
    assert.equal(res.reason, 'multiple_screen_details');
  });

  it('detects browser placed on a secondary monitor via display origin coordinates', () => {
    const rightMonitor = baseDesktopSnap({ screenAvailLeft: 1920, windowScreenX: 1920 });
    assert.equal(isSecondaryWindowPlacement(rightMonitor), true);
    assert.equal(evaluateDisplayEnvironment(rightMonitor).reason, 'secondary_window_bounds');

    const leftMonitor = baseDesktopSnap({ screenAvailLeft: -1920, windowScreenX: -1920 });
    assert.equal(evaluateDisplayEnvironment(leftMonitor).multiScreenDetected, true);
  });

  it('skips multi-screen blocking on mobile devices and flags unsupported desktop browsers', () => {
    const mob = evaluateDisplayEnvironment(
      baseDesktopSnap({ isMobile: true, hasIsExtendedApi: false, isExtended: null }),
    );
    assert.equal(mob.supported, true);
    assert.equal(mob.multiScreenDetected, false);
    assert.equal(mob.reason, 'mobile_skipped');

    const firefox = evaluateDisplayEnvironment(
      baseDesktopSnap({ hasIsExtendedApi: false, isExtended: null }),
    );
    assert.equal(firefox.supported, false);
    assert.equal(firefox.reason, 'unsupported_browser');

    const insecure = evaluateDisplayEnvironment(
      baseDesktopSnap({ isSecureContext: false, hasIsExtendedApi: false, isExtended: null }),
    );
    assert.equal(insecure.supported, false);
    assert.equal(insecure.reason, 'insecure_context');
  });
});
