export interface VoiceCheckVerification {
  verified: boolean;
  mode: 'mobile' | 'strict_web';
  reason: string;
  detail: string;
  matchedWords: number;
}

export function isMobileDeviceClient(): boolean {
  if (typeof navigator === 'undefined') return false;
  const ua = navigator.userAgent || '';
  const mobileUa = /android|webos|iphone|ipad|ipod|blackberry|iemobile|opera mini|mobile/i.test(ua);
  const touchSmallScreen =
    typeof window !== 'undefined' && (navigator.maxTouchPoints || 0) > 0 && window.innerWidth <= 900;
  return mobileUa || touchSmallScreen;
}

export function normalizeVoiceWords(text: string): string[] {
  const s = (text || '')
    .toLowerCase()
    .trim()
    .replace(/\bi['’]m\b/g, 'i am')
    .replace(/\bname['’]s\b/g, 'name is')
    .replace(/\biam\b/g, 'i am')
    .replace(/\b4\b/g, 'for')
    .replace(/[^a-z0-9\s]/g, ' ');
  return s.split(/\s+/).filter(Boolean);
}

function levenshtein(a: string, b: string): number {
  if (a === b) return 0;
  if (!a) return b.length;
  if (!b) return a.length;
  let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    for (let j = 1; j <= b.length; j++) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1;
      cur.push(Math.min(cur[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost));
    }
    prev = cur;
  }
  return prev[b.length];
}

function consonantSkeleton(word: string): string {
  return word.toLowerCase().replace(/[aeiouyh]/g, '');
}

function phoneticNorm(word: string): string {
  return (word || '')
    .toLowerCase()
    .replace(/[^a-z0-9]/g, '')
    .replace(/ph/g, 'f')
    .replace(/sh/g, 's')
    .replace(/zh/g, 'j')
    .replace(/ck/g, 'k')
    .replace(/w/g, 'v')
    .replace(/[rl]/g, 'n')
    .replace(/(.)\1+/g, '$1');
}

function longestCommonSuffix(a: string, b: string): number {
  const n = Math.min(a.length, b.length);
  let count = 0;
  for (let i = 1; i <= n; i++) {
    if (a[a.length - i] === b[b.length - i]) count++;
    else break;
  }
  return count;
}

export function tokenMatchesName(spoken: string, expected: string): boolean {
  const a = (spoken || '').toLowerCase().replace(/[^a-z0-9]/g, '');
  const b = (expected || '').toLowerCase().replace(/[^a-z0-9]/g, '');
  if (!a || !b) return false;
  if (a === b) return true;
  const maxLen = Math.max(a.length, b.length);
  if (maxLen <= 2) return false;
  const dist = levenshtein(a, b);
  const sim = 1 - dist / maxLen;
  if (maxLen === 3) return sim >= 0.66;
  if (sim >= 0.65) return true;
  const pa = phoneticNorm(a);
  const pb = phoneticNorm(b);
  if (pa && pb) {
    const pmax = Math.max(pa.length, pb.length);
    const psim = 1 - levenshtein(pa, pb) / pmax;
    if (pmax >= 4 && psim >= 0.68) return true;
  }
  if (Math.min(a.length, b.length) >= 6 && longestCommonSuffix(a, b) >= 4 && sim >= 0.5) {
    return true;
  }
  if (a[0] === b[0] && sim >= 0.5) {
    const ca = consonantSkeleton(a);
    const cb = consonantSkeleton(b);
    if (ca && ca === cb) return true;
  }
  return false;
}

function findSubseqAnchors(words: string[], target: string[], start: number, maxGap = 2): number[][] {
  if (!target.length) return [];
  const matches: number[][] = [];
  const n = words.length;
  const first = target[0];
  for (let i = start; i < n; i++) {
    if (words[i] !== first) continue;
    const idxs = [i];
    let cur = i;
    let ok = true;
    for (let ti = 1; ti < target.length; ti++) {
      const t = target[ti];
      let found = -1;
      const limit = Math.min(n, cur + 1 + maxGap + 1);
      for (let j = cur + 1; j < limit; j++) {
        if (words[j] === t) {
          found = j;
          break;
        }
      }
      if (found === -1) {
        ok = false;
        break;
      }
      idxs.push(found);
      cur = found;
    }
    if (ok) matches.push(idxs);
  }
  return matches;
}

function verifyStrictDesktop(spoken: string[], nameTokens: string[]): VoiceCheckVerification {
  if (spoken.length < 8) {
    return {
      verified: false,
      mode: 'strict_web',
      reason: 'incomplete_sentence',
      detail: 'Please read the complete sentence clearly from start to finish.',
      matchedWords: spoken.length,
    };
  }

  const checkNameTokens = nameTokens.filter((t) => t && t !== 'student');
  const introHits = findSubseqAnchors(spoken, ['my', 'name', 'is'], 0, 2);
  if (!introHits.length) {
    return {
      verified: false,
      mode: 'strict_web',
      reason: 'missing_intro',
      detail: 'Sentence must start clearly with "My name is <your name>".',
      matchedWords: 0,
    };
  }

  let sawClosingWithoutName = false;
  for (const intro of introHits) {
    const iIs = intro[intro.length - 1];
    const closingHits = findSubseqAnchors(spoken, ['i', 'am', 'ready', 'for', 'the', 'test'], iIs + 1, 2);
    if (!closingHits.length) continue;

    for (const closing of closingHits) {
      const iIamStart = closing[0];
      const iTest = closing[closing.length - 1];
      const rawBetween = spoken.slice(iIs + 1, iIamStart);
      let nameSlice: string[];
      if (rawBetween.length > 0 && rawBetween[rawBetween.length - 1] === 'and') {
        nameSlice = rawBetween.slice(0, -1);
      } else if (rawBetween.length > 1 && rawBetween.includes('and')) {
        nameSlice = rawBetween.slice(0, rawBetween.indexOf('and'));
      } else {
        nameSlice = rawBetween;
      }

      if (!nameSlice.length) {
        sawClosingWithoutName = true;
        continue;
      }
      if (nameSlice.length > Math.max(4, checkNameTokens.length + 2)) continue;

      if (checkNameTokens.length > 0) {
        const matchedExpected = checkNameTokens.filter((exp) =>
          nameSlice.some((sp) => tokenMatchesName(sp, exp))
        ).length;
        const minRequired = checkNameTokens.length <= 2 ? 1 : Math.max(1, Math.ceil(checkNameTokens.length / 2));
        if (matchedExpected < minRequired) {
          sawClosingWithoutName = true;
          continue;
        }
        const unmatchedSpoken = nameSlice.filter(
          (sp) => !checkNameTokens.some((exp) => tokenMatchesName(sp, exp))
        ).length;
        if (unmatchedSpoken > 1) continue;
      }

      const trailing = spoken.slice(iTest + 1);
      if (trailing.length > 3) continue;

      return {
        verified: true,
        mode: 'strict_web',
        reason: 'ok',
        detail: 'Complete sentence verified.',
        matchedWords: intro.length + nameSlice.length + closing.length,
      };
    }
  }

  if (sawClosingWithoutName) {
    return {
      verified: false,
      mode: 'strict_web',
      reason: 'name_mismatch',
      detail: 'Your spoken name did not match your registered name. Please read the exact sentence clearly.',
      matchedWords: 0,
    };
  }

  return {
    verified: false,
    mode: 'strict_web',
    reason: 'phrase_mismatch',
    detail: 'Sentence did not match. Please read: "My name is <your name> and I am ready for the test".',
    matchedWords: 0,
  };
}

function verifyMobileWords(spoken: string[], nameTokens: string[]): VoiceCheckVerification {
  if (spoken.length < 3) {
    return {
      verified: false,
      mode: 'mobile',
      reason: 'too_few_words',
      detail: 'Please speak at least 3-4 words from the prompt sentence clearly.',
      matchedWords: spoken.length,
    };
  }

  const promptVocab = ['my', 'name', 'is', 'and', 'i', 'am', 'ready', 'for', 'the', 'test'];
  const spokenSet = new Set(spoken);
  const matchedVocab = promptVocab.filter((w) => spokenSet.has(w));
  const checkNameTokens = nameTokens.filter((t) => t && t !== 'student');
  const nameHit = checkNameTokens.some((exp) => spoken.some((sp) => tokenMatchesName(sp, exp)));
  const totalMatched = matchedVocab.length + (nameHit ? 1 : 0);

  const hasReady = spokenSet.has('ready');
  const hasTest = spokenSet.has('test');
  const hasNameAnchor = nameHit || (spokenSet.has('name') && spokenSet.has('my'));
  const validAnchor = (hasReady && hasTest) || ((hasReady || hasTest) && hasNameAnchor);

  if (totalMatched >= 4 && validAnchor) {
    return {
      verified: true,
      mode: 'mobile',
      reason: 'ok',
      detail: 'Mobile voice check words verified.',
      matchedWords: totalMatched,
    };
  }
  if (totalMatched >= 3 && hasReady && hasTest && (hasNameAnchor || spokenSet.has('for') || spokenSet.has('am'))) {
    return {
      verified: true,
      mode: 'mobile',
      reason: 'ok',
      detail: 'Mobile voice check words verified.',
      matchedWords: totalMatched,
    };
  }

  return {
    verified: false,
    mode: 'mobile',
    reason: 'phrase_mismatch',
    detail: 'Please speak at least 3-4 key words from the prompt including "ready" and "test".',
    matchedWords: totalMatched,
  };
}

export function verifyVoiceCheckPhrase(
  transcript: string,
  studentName: string,
  isMobile = isMobileDeviceClient(),
): VoiceCheckVerification {
  const spoken = normalizeVoiceWords(transcript);
  const nameTokens = normalizeVoiceWords(studentName);
  return isMobile ? verifyMobileWords(spoken, nameTokens) : verifyStrictDesktop(spoken, nameTokens);
}
