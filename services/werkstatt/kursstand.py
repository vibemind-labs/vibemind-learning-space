"""The state of a Werkstatt course at a glance, for the course page. Nothing is written here."""

from __future__ import annotations

from itertools import groupby
from typing import Any, get_args

from spaces.learning.services.werkstatt.befunde import Quellen, befunde_je_aufgabe, blockierende
from spaces.learning.services.werkstatt.inhalt import Grobentwurf, fach_aus
from spaces.learning.services.werkstatt.pruefung import Befund

_OFFEN = ("queued", "running")
_ARTEN = frozenset(get_args(Grobentwurf.model_fields["default_kind"].annotation))
_TITEL_LAENGE = 120


def kursstand(inhalt: dict[str, Any], *, quellen: Quellen | None) -> dict[str, Any]:
    """`inhalt` is `WerkstattStore.kursinhalt`; `quellen` is the current source state, None if it
    is not ready."""
    fach = fach_aus(inhalt)
    in_arbeit = aufgaben_in_arbeit(inhalt)
    aufgaben = [a for a in inhalt["aufgaben"] if not a["deleted"]]
    befunde = befunde_je_aufgabe(
        {
            a["task_id"]: (a["fassungen"][-1], a["fassungen"][:-1])
            for a in aufgaben if a["fassungen"] and a["task_id"] not in in_arbeit
        },
        fach=fach, quellen=quellen,
    )
    zeilen = [
        (a["chapter_title"], {
            "task_id": a["task_id"], "nummer": nummer, "titel": aufgaben_titel(a),
            "art": aufgaben_art(a["fassungen"][-1]["content"]) if a["fassungen"] else None,
            "zustand": (
                "in_arbeit" if a["task_id"] in in_arbeit
                else "idee" if not a["fassungen"]
                else _zustand(befunde[a["task_id"]])
            ),
            "fassung": a["neueste_fassung"],
        })
        for nummer, a in enumerate(aufgaben, start=1)
    ]
    return {
        "course_id": inhalt["course_id"], "titel": inhalt["title"], "fach": fach,
        "quellen_bereit": quellen is not None,
        "grobentwurf": _grobentwurf(inhalt["auftraege"], hat_aufgaben=bool(aufgaben)),
        "kapitel": [
            {"titel": titel, "aufgaben": [zeile for _, zeile in gruppe]}
            for titel, gruppe in groupby(zeilen, key=lambda z: z[0])
        ],
        "geloescht": [
            {"task_id": a["task_id"], "titel": aufgaben_titel(a), "fassung": a["neueste_fassung"]}
            for a in inhalt["aufgaben"] if a["deleted"]
        ],
    }


def aufgaben_in_arbeit(inhalt: dict[str, Any]) -> set[str]:
    """Tasks of `WerkstattStore.kursinhalt` that are waiting to be written out or being written."""
    return {
        a["task_id"] for a in inhalt["auftraege"]
        if a["kind"] == "ausformulieren" and a["state"] in _OFFEN
    }


def _zustand(befunde: list[Befund]) -> str:
    if blockierende(befunde):
        return "blockiert"
    return "hinweis" if befunde else "geprueft"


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


def _grobentwurf(auftraege: list[dict[str, Any]], *, hat_aufgaben: bool) -> str | None:
    entwuerfe = [a["state"] for a in auftraege if a["kind"] == "grobentwurf"]  # oldest first
    offen = next((s for s in entwuerfe if s in _OFFEN), None)
    if offen is not None:
        return str(offen)
    return "fehler" if entwuerfe and entwuerfe[-1] == "fehler" and not hat_aufgaben else None
