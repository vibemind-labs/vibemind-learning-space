"""How a Werkstatt task is named wherever people read it. Kept light: the release page of the claw
loads it too, without the checks and the database behind `kursstand`."""

from __future__ import annotations

from typing import Any, get_args

from spaces.learning.services.werkstatt.inhalt import Grobentwurf

_ARTEN = frozenset(get_args(Grobentwurf.model_fields["default_kind"].annotation))
_TITEL_LAENGE = 120


def aufgaben_art(content: dict[str, Any]) -> str | None:
    kind = content.get("kind")
    return kind if isinstance(kind, str) and kind in _ARTEN else None


def aufgaben_titel(aufgabe: dict[str, Any]) -> str:
    """One short line: the summary without the kind that plans put in front ("number: ..."); if
    nothing is left, the start of the task's own text."""
    summary = str(aufgabe["summary"])
    kopf, trenner, rest = summary.partition(":")
    if trenner and kopf.strip().lower() in _ARTEN:
        summary = rest
    prompt = aufgabe["fassungen"][-1]["content"].get("prompt") if aufgabe["fassungen"] else None
    return (
        kurze_zeile(summary)
        or (kurze_zeile(prompt) if isinstance(prompt, str) else "")
        or kurze_zeile(str(aufgabe["chapter_title"]))
    )


def kurze_zeile(text: str) -> str:
    """The start of a text as one line of at most 120 characters."""
    text = " ".join(text.split())
    if len(text) <= _TITEL_LAENGE:
        return text
    kopf = text[:_TITEL_LAENGE - 1]
    if text[len(kopf)] != " ":  # inside a word: back to the one before, if there is one
        kopf = kopf.rpartition(" ")[0] or kopf
    return kopf.rstrip() + "…"
