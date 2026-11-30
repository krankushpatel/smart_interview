"""Deterministic detection of unintelligible text (no LLM calls)."""
from __future__ import annotations

import re
from typing import Tuple

VALID_SHORT_ANSWERS = {
    "yes", "no", "true", "false", "none", "null", "na", "n/a", "nil",
    "0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10",
    "a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l", "m",
    "n", "o", "p", "q", "r", "s", "t", "u", "v", "w", "x", "y", "z",
    "i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x",
    "alpha", "beta", "gamma", "delta", "sigma", "omega", "theta", "lambda", "pi",
}

KEYBOARD_MASHES = [
    "asdf", "qwer", "zxcv", "jkl;", "fghj", "sdfg", "wert", "yuiop",
    "ghjk", "hjkl", "qaz", "wsx", "edc", "rfv", "tgb", "yhn", "ujm",
    "poiuy", "lkjhg", "mnbvc", "dfghj", "sdfgh", "qwert", "asdfg",
]

COMMON_BIGRAMS = [
    "th", "he", "in", "er", "an", "re", "on", "at", "en", "nd",
    "ti", "es", "or", "te", "of", "ed", "is", "it", "al", "ar",
    "st", "to", "nt", "ng", "se", "ha", "as", "ou", "io", "le",
    "ve", "co", "me", "de", "hi", "ri", "ro", "ic", "ne", "ea",
]


def is_gibberish(text: str) -> bool:
    """Return True if text appears to be gibberish, random keystrokes, or unintelligible."""
    if not text or not isinstance(text, str):
        return True

    text = text.strip()
    if not text:
        return True

    if re.search(r"[\d+\-*/=<>≡%ΩV]", text):
        if re.search(r"\d", text) and (re.search(r"[+\-*/=]", text) or re.search(r"[VΩ%]", text)):
            return False

    if re.search(r"(.)\1{4,}", text):
        return True

    text_lower = text.lower()
    for mash in KEYBOARD_MASHES:
        if mash in text_lower:
            return True

    if len(text) > 8:
        for pattern_len in range(2, len(text) // 2 + 1):
            pattern = text[:pattern_len]
            repeats = len(text) // pattern_len
            if pattern * repeats == text[: pattern_len * repeats] and pattern_len * repeats == len(text):
                return True

    if len(text) <= 25:
        stripped_lower = text_lower.strip().rstrip(".,!?;:")
        if stripped_lower in VALID_SHORT_ANSWERS:
            return False
        words = text.split()
        if len(words) == 1:
            if re.search(r"[aeiou]", stripped_lower) and len(set(stripped_lower)) > 1:
                return False
            if re.match(r"^[\d.,]+$", text) or re.match(r"^[\d.]+\s*[a-z%]*$", text):
                return False

    alpha_chars = [c for c in text_lower if c.isalpha()]
    if len(alpha_chars) > 5 and sum(1 for c in alpha_chars if c in "aeiou") == 0:
        return True

    special_chars = [c for c in text if not c.isalnum() and not c.isspace()]
    if len(special_chars) > len(text) * 0.4 and len(text) > 10:
        return True

    if len(text) > 8:
        for pattern_len in range(2, len(text) // 2):
            pattern = text[:pattern_len]
            repeats = len(text) // pattern_len
            if pattern * repeats == text[: pattern_len * repeats]:
                return True

    if len(text_lower) > 15:
        bigram_count = sum(1 for bg in COMMON_BIGRAMS if bg in text_lower)
        if bigram_count == 0 and len(set(text_lower.replace(" ", ""))) > 5:
            return True

    if len(text) >= 6:
        pair1 = text[0:2]
        pair2 = text[2:4]
        if pair1 == pair2 and text[0] != text[1]:
            expected = (pair1 + pair2) * (len(text) // 4 + 1)
            if expected[: len(text)] == text:
                return True

    return False


def get_gibberish_reason(text: str) -> Tuple[bool, str]:
    """Return (is_gibberish, reason) explaining why text was flagged."""
    if not is_gibberish(text):
        return False, ""

    text = text.strip() if text else ""
    if not text:
        return True, "Empty answer"
    if re.search(r"(.)\1{4,}", text):
        return True, "Contains repeated characters"

    text_lower = text.lower()
    for mash in KEYBOARD_MASHES:
        if mash in text_lower:
            return True, "Contains keyboard mash pattern"

    alpha_chars = [c for c in text_lower if c.isalpha()]
    if len(alpha_chars) > 5 and sum(1 for c in alpha_chars if c in "aeiou") == 0:
        return True, "Contains no vowels"

    special_chars = [c for c in text if not c.isalnum() and not c.isspace()]
    if len(special_chars) > len(text) * 0.4:
        return True, "Contains too many special characters"

    if len(text) > 8:
        for pattern_len in range(2, len(text) // 2):
            pattern = text[:pattern_len]
            repeats = len(text) // pattern_len
            if pattern * repeats == text[: pattern_len * repeats]:
                return True, "Contains repeating pattern"

    if len(text_lower) > 15 and sum(1 for bg in COMMON_BIGRAMS if bg in text_lower) == 0:
        return True, "Lacks common text patterns"

    return True, "Appears to be unintelligible text"
