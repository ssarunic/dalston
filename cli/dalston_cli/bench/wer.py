"""Word error rate, with the text normalisation it is measured under.

WER depends heavily on normalisation, so the normaliser has a name that is
stored with every result. Change the rules and you must change the name;
results under different names are not comparable.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

NORMALIZER = "basic-en-v1"

# English only. Written forms that speech-to-text models produce where reference transcripts
# spell the word out. Deliberately short: this is not a number or date
# normaliser, and digits are left as the model wrote them.
_ABBREVIATIONS = {
    "mr": "mister",
    "mrs": "missus",
    "dr": "doctor",
    "st": "saint",
    "&": "and",
}
_EDGE_APOSTROPHE = re.compile(r"(^'+|'+$)")


def _fold(char: str) -> str:
    """Drop accents from Latin letters; leave every other script as written.

    In other scripts the marks that Unicode calls "combining" are often the
    vowels, so stripping them everywhere would change the words.
    """
    base = unicodedata.normalize("NFKD", char)
    return base[0] if base[0].isascii() and base[0].isalpha() else char


def _keep(char: str) -> bool:
    """Letters, digits and the marks that belong to them, in any script."""
    return char.isalnum() or char == "'" or unicodedata.category(char).startswith("M")


def normalize(text: str) -> list[str]:
    """Lowercase, strip punctuation and Latin accents, expand a few abbreviations.

    Words are whatever is separated by spaces, in any script. That makes the
    score meaningless for languages written without spaces between words.
    """
    text = unicodedata.normalize("NFC", text).lower().replace("’", "'")
    text = "".join(_fold(c) for c in text)
    text = text.replace("&", " & ").replace("-", " ")
    words = []
    for raw in text.split():
        raw = raw.rstrip(".")
        word = _ABBREVIATIONS.get(raw) or "".join(c for c in raw if _keep(c))
        word = _EDGE_APOSTROPHE.sub("", word)
        if word:
            words.append(word)
    return words


@dataclass(frozen=True)
class Errors:
    substitutions: int = 0
    deletions: int = 0
    insertions: int = 0
    reference_words: int = 0

    @property
    def total(self) -> int:
        return self.substitutions + self.deletions + self.insertions

    @property
    def wer(self) -> float:
        """Errors per reference word. Can exceed 1.0 when there are insertions."""
        return self.total / self.reference_words if self.reference_words else 0.0

    def __add__(self, other: Errors) -> Errors:
        return Errors(
            self.substitutions + other.substitutions,
            self.deletions + other.deletions,
            self.insertions + other.insertions,
            self.reference_words + other.reference_words,
        )


def count_errors(reference: list[str], hypothesis: list[str]) -> Errors:
    """Minimum-edit alignment of two word lists, split by error type."""
    rows, cols = len(reference) + 1, len(hypothesis) + 1
    # cost[i][j] = (edits, substitutions, deletions, insertions)
    previous = [(j, 0, 0, j) for j in range(cols)]
    for i in range(1, rows):
        current = [(i, 0, i, 0)]
        for j in range(1, cols):
            if reference[i - 1] == hypothesis[j - 1]:
                current.append(previous[j - 1])
                continue
            sub, dele, ins = previous[j - 1], previous[j], current[j - 1]
            best = min(sub, dele, ins, key=lambda c: c[0])
            if best is sub:
                current.append((sub[0] + 1, sub[1] + 1, sub[2], sub[3]))
            elif best is dele:
                current.append((dele[0] + 1, dele[1], dele[2] + 1, dele[3]))
            else:
                current.append((ins[0] + 1, ins[1], ins[2], ins[3] + 1))
        previous = current
    _, subs, dels, inss = previous[-1]
    return Errors(subs, dels, inss, len(reference))


def score(reference: str, hypothesis: str) -> Errors:
    return count_errors(normalize(reference), normalize(hypothesis))
