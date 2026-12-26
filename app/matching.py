"""Title parsing and match scoring, so that only the right movie is applied automatically."""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any, NamedTuple

ACCEPT_SCORE = 85  # applied without asking
REVIEW_SCORE = 60  # worth showing to the user

_NUMBER_WORDS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
}
_TRAILING_ARTICLE = re.compile(r"^(.*),\s*(the|a|an)\b\s*(.*)$", re.IGNORECASE)
# "Title 12", "Title #12", "Title Vol. 12: Subtitle", "Title 12 (Studio)"
_VOLUME = re.compile(
    r"^(?P<base>.*?[^\s#])\s*(?:#|\b(?:vol(?:ume)?|no)\b\.?)?\s*#?(?P<num>\d{1,4})\s*(?:[:(\[\u2013-].*)?$",
    re.IGNORECASE,
)
_ABBREVIATIONS = re.compile(r"\b(mr|mrs|ms|dr|jr|sr|st|vs)\b(?!\.)", re.IGNORECASE)


class Title(NamedTuple):
    words: tuple[str, ...]  # normalized words without the volume number
    number: int | None


def clean_quotes(text: str) -> str:
    return re.sub(r"[\u2018\u2019\u00b4`]", "'", text or "")


def _words(text: str) -> tuple[str, ...]:
    text = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    words = re.findall(r"[a-z0-9]+", text.replace("'", "").replace("&", " and "))
    words = [_NUMBER_WORDS.get(w, w) for w in words]
    if len(words) > 1 and words[0] in ("the", "a", "an"):
        words = words[1:]
    while len(words) > 1 and words[-1] in ("vol", "volume"):
        words.pop()
    return tuple(words)


@lru_cache(maxsize=20000)  # collections read all titles of the library
def parse_title(title: str) -> Title:
    text = clean_quotes(title).strip()
    article = _TRAILING_ARTICLE.match(text)
    if article:
        text = f"{article.group(1)} {article.group(3)}".strip()
    m = _VOLUME.match(text)
    if m and _words(m.group("base")):
        return Title(_words(m.group("base")), int(m.group("num")))
    return Title(_words(re.sub(r"\([^)]*\)\s*$", "", text) or text), None)


def without_hash(title: str) -> str:
    """The same text for "Title #2" and "Title 2", which are spelled differently on every site."""
    return " ".join(re.sub(r"\s#\s*(?=\d)", " ", title or "").lower().split())


def series_name(title: str) -> str:
    """Display name of the series a numbered title belongs to."""
    m = _VOLUME.match(clean_quotes(title).strip())
    return m.group("base").strip(" -:,") if m else title.strip()


_STUDIO_NOISE = {"the", "video", "videos", "film", "films", "productions", "production", "entertainment", "pictures", "studio", "studios", "inc", "llc", "com"}


def studio_key(studio: str) -> str:
    """The same text for "Diabolic" and "Diabolic Video"."""
    words = re.findall(r"[a-z0-9]+", clean_quotes(studio).lower().replace("'", ""))
    return " ".join([w for w in words if w not in _STUDIO_NOISE] or words)



def other_studio(a: str, b: str) -> bool:
    """Whether both studios are known and differ: movies with the same title are then different."""
    return bool(a and b) and studio_key(a) != studio_key(b)



def one_series(a: list[tuple[int, int | None]], b: list[tuple[int, int | None]]) -> bool:
    """Whether the volumes (number, year) of two studios can be one series.

    Series often change studio, or are listed under the director's own company. They are different when
    both have the same volume, or when a later volume came out well before an earlier one.
    """
    for number, year in a:
        for other, other_year in b:
            if number == other:
                return False
            if year and other_year and (number - other) * (year - other_year) < 0 and abs(year - other_year) > 1:
                return False
    return True


def score_title(title: str, year: int | None, other: str, other_year: int | None) -> int:
    """Return 0-100: how likely both titles name the same movie."""
    ours, theirs = parse_title(title), parse_title(other)
    if not ours.words or not theirs.words:
        return 0
    same_year = bool(year and other_year and int(year) == int(other_year))
    same_number = ours.number == theirs.number
    first_volume = {ours.number, theirs.number} == {None, 1}

    # "Bomb Shell" is also written "Bombshell"
    if ours.words == theirs.words or "".join(ours.words) == "".join(theirs.words):
        if same_number:
            score = 100
        elif first_volume:
            score = 88  # "Title" is often how the first volume is listed
        else:
            return 0
    elif same_number:
        short, long = sorted((ours.words, theirs.words), key=len)
        ratio = SequenceMatcher(None, " ".join(ours.words), " ".join(theirs.words)).ratio()
        if len(short) >= 2 and long[: len(short)] == short and ours.number is not None:
            score = 88 if same_year else 76
        elif ratio >= 0.9:
            score = 87 if same_year else 75
        elif ratio >= 0.8 or (len(short) >= 2 and long[: len(short)] == short):
            score = 68
        else:
            return 0
    else:
        return 0

    if year and other_year:
        gap = abs(int(year) - int(other_year))
        score -= 0 if gap == 0 else (2 if gap == 1 else 25)
    elif ours.number is None or first_volume:
        score -= 20  # remakes often reuse a title without a number
    else:
        score -= 8
    return max(0, score)


def rank(title: str, year: int | None, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the plausible items, best first, each with a `score`."""
    out = []
    for item in items:
        names = [item.get("title") or "", *(item.get("aka") or [])]
        score = max(score_title(title, year, n, item.get("year")) for n in names if n) if any(names) else 0
        if score >= REVIEW_SCORE:
            out.append({**item, "score": score})
    out.sort(key=lambda i: -i["score"])
    return out


def confident(ranked: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the best item, unless it is weak or two different movies fit equally well."""
    if not ranked or ranked[0]["score"] < ACCEPT_SCORE:
        return None
    best = ranked[0]
    for other in ranked[1:]:
        if other["score"] < best["score"]:
            break
        if (other.get("studio") or "").lower() != (best.get("studio") or "").lower():
            return None
    return best


def search_queries(title: str) -> list[str]:
    """Queries to try in order. Sites match the text literally, so spelling variants matter."""
    text = re.sub(r"[#\[\](){}*^~|\\/\"!?]+", " ", clean_quotes(title))
    text = re.sub(r"\s{2,}", " ", text).strip()
    out = [text, _ABBREVIATIONS.sub(r"\1.", text)]
    volume = _VOLUME.match(text)
    if volume:
        base = volume.group("base").strip(" -:,")
        out.append(base)
        words = base.split()
        if len(words) >= 4:
            out.append(f"{' '.join(words[:2])} {volume.group('num')}")
    no_article = re.sub(r"^(?:the|an?)\s+", "", text, flags=re.IGNORECASE)
    out.insert(2, no_article)
    return [q for q in dict.fromkeys(out) if len(q) >= 3]
