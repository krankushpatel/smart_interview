export interface SpeakableQuestionInput {
  question?: string;
  hide_from_student?: boolean;
}

export interface SpeechVoiceLike {
  lang?: string;
  name?: string;
  localService?: boolean;
}

const HIDDEN_DIAGRAM_SPEECH = 'Look carefully at the diagram above and explain your answer.';

/** Return the exact text allowed to be spoken aloud for the current question. */
export function getSpeakableQuestionText(question: SpeakableQuestionInput | null | undefined): string {
  if (!question) return '';
  if (question.hide_from_student) {
    return HIDDEN_DIAGRAM_SPEECH;
  }
  return String(question.question || '').replace(/\s+/g, ' ').trim();
}

/**
 * Split long questions into bounded segments on sentence/word boundaries so
 * Chromium SpeechSynthesis does not silently stall mid-utterance (~15s quirk).
 */
export function splitIntoSpeechChunks(text: string, maxChunkLen = 200): string[] {
  const clean = String(text || '').replace(/\s+/g, ' ').trim();
  if (!clean) return [];
  const cap = Math.max(40, Math.floor(maxChunkLen));
  if (clean.length <= cap) return [clean];

  const sentences = clean
    .split(/(?<=[.!?;:])\s+/)
    .map((s) => s.trim())
    .filter(Boolean);

  const chunks: string[] = [];
  let current = '';

  const flushCurrent = () => {
    if (current) {
      chunks.push(current);
      current = '';
    }
  };

  for (const sentence of sentences) {
    if (sentence.length > cap) {
      flushCurrent();
      const words = sentence.split(/\s+/);
      let part = '';
      for (const word of words) {
        if (!part) {
          part = word;
        } else if (part.length + 1 + word.length <= cap) {
          part += ` ${word}`;
        } else {
          chunks.push(part);
          part = word;
        }
      }
      if (part) chunks.push(part);
      continue;
    }

    if (!current) {
      current = sentence;
    } else if (current.length + 1 + sentence.length <= cap) {
      current += ` ${sentence}`;
    } else {
      flushCurrent();
      current = sentence;
    }
  }
  flushCurrent();
  return chunks;
}

/** Pick the index of the best English voice from available SpeechSynthesis voices. */
export function pickPreferredEnglishVoiceIndex(voices: ReadonlyArray<SpeechVoiceLike>): number {
  if (!voices.length) return -1;
  let bestIdx = -1;
  let bestScore = -1;

  for (let i = 0; i < voices.length; i++) {
    const v = voices[i];
    const lang = String(v?.lang || '').toLowerCase();
    const name = String(v?.name || '').toLowerCase();
    if (!lang.startsWith('en')) continue;

    let score = 10;
    if (lang === 'en-in' || lang === 'en_in') score += 8;
    else if (lang === 'en-us' || lang === 'en_us') score += 7;
    else if (lang === 'en-gb' || lang === 'en_gb') score += 6;
    if (v.localService) score += 3;
    if (name.includes('natural') || name.includes('google') || name.includes('microsoft')) score += 4;

    if (score > bestScore) {
      bestScore = score;
      bestIdx = i;
    }
  }
  return bestIdx;
}
