"""confirm.py — pure, audio-free matching of spoken transcripts.

Whole-word / whole-phrase matching on a normalised transcript. Substring matching
on speech is unsafe: "no, don't do it" contains "do it", "yesterday" contains
"yes", "eyes" contains "yes", and "nonstop" contains "stop".
"""
from __future__ import annotations

import re

YES_PHRASES = ("yes", "yeah", "yep", "yup", "sure", "do it", "proceed", "go ahead",
               "confirm", "confirmed", "affirmative", "go for it", "please do")
# any of these anywhere → not a yes. Contractions ending in n't are handled too.
NEGATIONS = ("no", "not", "dont", "do not", "stop", "cancel", "wait", "never",
             "nope", "nah", "abort", "hold on", "hold", "but", "maybe", "unless")
MAX_CONFIRM_WORDS = 6
# contractions as Whisper may print them without the apostrophe
_NEG_CONTRACTIONS = {"dont", "cant", "wont", "shouldnt", "didnt", "doesnt", "isnt",
                     "arent", "wasnt", "werent", "havent", "hasnt", "wouldnt",
                     "couldnt", "aint"}


def normalize(text: str) -> list[str]:
    """Lower-case, unify apostrophes, drop punctuation → list of words.
    Apostrophes are removed inside words so "don't" → "dont"."""
    t = (text or "").lower().replace("\u2019", "'").replace("\u2018", "'")
    t = re.sub(r"[^a-z0-9' ]+", " ", t)
    words = []
    for w in t.split():
        w = w.strip("'")
        if w:
            words.append(w.replace("'", ""))
    return words


def _has_phrase(words: list[str], phrase: str) -> bool:
    p = phrase.split()
    k = len(p)
    return any(words[i:i + k] == p for i in range(len(words) - k + 1))


def contains_phrase(text: str, phrases) -> bool:
    """True if any phrase occurs as whole words in *text*."""
    words = normalize(text)
    return any(_has_phrase(words, " ".join(normalize(p))) for p in phrases if normalize(p))


def is_affirmative(text: str, max_words: int = MAX_CONFIRM_WORDS) -> bool:
    """A short, unambiguous yes. Silence, long utterances and anything with a
    negation or hedge are treated as NO."""
    words = normalize(text)
    if not words or len(words) > max_words:
        return False
    raw = (text or "").lower().replace("\u2019", "'")
    if re.search(r"n't\b", raw) or any(w in _NEG_CONTRACTIONS for w in words):
        return False
    if any(_has_phrase(words, n) for n in NEGATIONS):
        return False
    return any(_has_phrase(words, y) for y in YES_PHRASES)
