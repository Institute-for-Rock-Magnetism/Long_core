"""Forgiving specimen search for the Queue page.

The search looks in the specimen ID, the description and the batch. It ignores
spaces around the text and treats separators loosely: spaces, hyphens,
underscores, dots and slashes all count as "some separator or none", so
"ax10 3r", "AX10-3r" and "ax103r" find the same specimen. Every word typed must
appear somewhere in the record.

Match case off (the default) ignores letter case. Match case on compares
letters exactly but keeps the loose separators and the trimming, because IDs
such as AX17-1-ams are typed with every kind of separator.
"""

from __future__ import annotations

import re
from typing import Iterable

from ..infrastructure.irm_database import Specimen

_SEPARATORS = re.compile(r"[\s\-_./\\,;:]+")


def _fold(text: str, match_case: bool) -> str:
    return text if match_case else text.casefold()


def _compact(text: str) -> str:
    return _SEPARATORS.sub("", text)


def search_words(text: str) -> list[str]:
    return [word for word in _SEPARATORS.split((text or "").strip()) if word]


def text_matches(haystacks: Iterable[str], text: str, *, match_case: bool = False) -> bool:
    """True when ``text`` (loosely) appears in any of ``haystacks``; empty text matches all."""
    query = (text or "").strip()
    if not query:
        return True
    fields = [_fold(str(value or ""), match_case) for value in haystacks]
    folded_query = _fold(query, match_case)
    compact_query = _compact(folded_query)
    compact_fields = [_compact(field) for field in fields]
    if compact_query and any(compact_query in field for field in compact_fields):
        return True
    words = [_fold(word, match_case) for word in search_words(query)]
    joined = " ".join(fields)
    compact_joined = " ".join(compact_fields)
    return bool(words) and all(word in joined or word in compact_joined for word in words)


def specimen_search_matches(
    specimen: Specimen, text: str = "", batch: str = "", *, match_case: bool = False,
) -> bool:
    """Limit Specimen (ID, description or batch) and Limit Batch ID, forgivingly."""
    if batch and (specimen.batch_id or "") != batch:
        return False
    return text_matches(
        (specimen.specimen_id, specimen.description, specimen.batch_id), text, match_case=match_case,
    )


def matching_specimens(
    specimens: Iterable[Specimen], text: str, *, match_case: bool = False,
) -> list[Specimen]:
    """Specimens whose ID matches ``text`` loosely, best first (exact, then prefix, then contains)."""
    query = (text or "").strip()
    if not query:
        return []
    found = [s for s in specimens if specimen_search_matches(s, query, match_case=match_case)]
    key_query = _compact(_fold(query, match_case))

    def rank(specimen: Specimen) -> tuple[int, str]:
        sid = _compact(_fold(specimen.specimen_id or "", match_case))
        if sid == key_query:
            return (0, sid)
        if sid.startswith(key_query):
            return (1, sid)
        if key_query in sid:
            return (2, sid)
        return (3, sid)

    return sorted(found, key=rank)


def exact_specimen(specimens: Iterable[Specimen], text: str, *, match_case: bool = False) -> Specimen | None:
    """The specimen whose ID is exactly ``text`` (trimmed; case per ``match_case``)."""
    query = (text or "").strip()
    if not query:
        return None
    if not match_case:
        query = query.casefold()
    for specimen in specimens:
        sid = (specimen.specimen_id or "").strip()
        if (sid if match_case else sid.casefold()) == query:
            return specimen
    return None


def specimen_choice_text(specimen: Specimen) -> str:
    """'ID — description (batch)' for lists and the type-ahead."""
    text = specimen.specimen_id
    if specimen.description:
        text += f" — {specimen.description}"
    if specimen.batch_id:
        text += f" ({specimen.batch_id})"
    return text
