"""The findings of a Werkstatt task, computed in one place for the course page, for bringing a
version back and for the release.

Only what a model said is taken from the stored findings; every fixed rule is computed from the
content again. That takes up to seconds for a number or a graph (child process), so results are
remembered in this process."""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from threading import Lock
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session, sessionmaker

from spaces.learning.services.course_factory.application import current_provenance
from spaces.learning.services.course_factory.catalog import SourceCatalogLoader
from spaces.learning.services.course_factory.verification import SourceSnapshot
from spaces.learning.services.werkstatt.inhalt import Fach, inhalt_hash, inhalt_lesen
from spaces.learning.services.werkstatt.pruefung import (
    Befund,
    _befund,
    aufgabe_pruefen,
    ist_modellbefund,
    mit_grund,
)

# Findings that remind but do not hold a release back.
NICHT_BLOCKIEREND = frozenset({"rubric_scale_inconsistent", "lesson_body_thin"})

_FAEDEN = 4  # per call; how many child processes run at once is limited in `rechenplaetze`
_MERKEN_HOECHSTENS = 2_000
# Says nothing about the task, so it is tried again soon, but not on every request: each time takes
# up to both time limits.
_NUR_KURZ = "pruefung_nicht_moeglich"
_KURZ_S = 30.0
_uhr = time.monotonic


@dataclass(frozen=True)
class Quellen:
    """The current source state of a course: what lessons are checked against."""

    snapshots: tuple[SourceSnapshot, ...]
    kennung: tuple[tuple[str, int, str], ...]  # (source_id, revision, content_hash), sorted


_Schluessel = tuple[str, Fach, tuple[tuple[str, int, str], ...] | None]


@dataclass(frozen=True)
class _Gemerkt:
    befunde: tuple[Befund, ...]
    bis: float | None  # None: for good, a stored version never changes


_SPERRE = Lock()
_GEMERKT: OrderedDict[_Schluessel, _Gemerkt] = OrderedDict()
_LAUFEND: dict[_Schluessel, Future[tuple[Befund, ...]]] = {}


def quellen_lesen(session_factory: sessionmaker[Session], kurs: Mapping[str, Any]) -> Quellen | None:
    """The sources a change of a task would be checked against right now, or None if they are not
    ready. Unlike such a change this pins nothing on the course: reading writes nothing. As there,
    a course that names no sources is checked against all of its course's."""
    try:
        provenance = current_provenance(
            session_factory, kurs["course_id"],
            tuple(str(p["source_id"]) for p in kurs["source_provenance"]),
        )
        katalog = SourceCatalogLoader(session_factory).load(
            course_id=kurs["course_id"], provenance=provenance
        )
    except ValueError:  # SourceNotReady, no chunks or too large
        return None
    return Quellen(
        katalog.snapshots,
        tuple(sorted((p.source_id, p.revision, p.content_hash) for p in provenance)),
    )


def aktuelle_befunde(
    fassung: Mapping[str, Any], fruehere: Sequence[Mapping[str, Any]], *,
    fach: Fach, quellen: Quellen | None,
) -> list[Befund]:
    """What is wrong with a version now. `fruehere` are the versions before it: one that was
    brought back also carries what a model said about the same content back then."""
    schluessel = (str(fassung["id"]), fach, quellen.kennung if quellen else None)
    regeln = _einmal(schluessel, lambda: _regelbefunde(fassung["content"], fach, quellen))
    if any(b["code"] == "inhalt_ungueltig" for b in regeln):
        return [_kopie(b) for b in regeln]
    herkunft = [fassung]
    if fassung["art"] == "zurueckgeholt":
        gleich = inhalt_hash(fassung["content"])
        herkunft += [f for f in fruehere if inhalt_hash(f["content"]) == gleich]
    ergebnis = [_kopie(b) for b in regeln]
    for f in herkunft:
        for b in f["findings"]:
            if ist_modellbefund(str(b.get("code", ""))) and (kopie := _kopie(b)) not in ergebnis:
                ergebnis.append(kopie)
    return ergebnis


def befunde_je_aufgabe(
    aufgaben: Mapping[str, tuple[Mapping[str, Any], Sequence[Mapping[str, Any]]]], *,
    fach: Fach, quellen: Quellen | None,
) -> dict[str, list[Befund]]:
    """`aktuelle_befunde` for many tasks: task_id -> (version, earlier versions)."""
    with ThreadPoolExecutor(max_workers=_FAEDEN) as faeden:
        laeufe = {
            task_id: faeden.submit(aktuelle_befunde, fassung, fruehere, fach=fach, quellen=quellen)
            for task_id, (fassung, fruehere) in aufgaben.items()
        }
        return {task_id: lauf.result() for task_id, lauf in laeufe.items()}


def blockierende(befunde: Sequence[Befund]) -> list[Befund]:
    return [b for b in befunde if b["code"] not in NICHT_BLOCKIEREND]


def _kopie(befund: Mapping[str, Any]) -> Befund:
    return {"code": str(befund.get("code", "")), "text": str(befund.get("text") or "")}


def _regelbefunde(content: dict[str, Any], fach: Fach, quellen: Quellen | None) -> tuple[Befund, ...]:
    try:
        inhalt = inhalt_lesen(content)
    except ValidationError as error:
        befund = _befund("inhalt_ungueltig")
        return ({**befund, "text": mit_grund(befund["text"], error)},)
    befunde = aufgabe_pruefen(inhalt, sources=quellen.snapshots if quellen else (), fach=fach)
    if quellen is None and fach == "terminal" and inhalt.lektion is not None:
        befunde = [*befunde, _befund("quellen_nicht_bereit")]
    return tuple(befunde)


def _einmal(schluessel: _Schluessel, rechnen: Callable[[], tuple[Befund, ...]]) -> tuple[Befund, ...]:
    """Remembered result, or compute it; callers asking for the same meanwhile wait for that run."""
    with _SPERRE:
        treffer = _GEMERKT.get(schluessel)
        if treffer is not None and (treffer.bis is None or _uhr() < treffer.bis):
            _GEMERKT.move_to_end(schluessel)
            return treffer.befunde
        laufend = _LAUFEND.get(schluessel)
        if laufend is None:
            eigener: Future[tuple[Befund, ...]] = Future()
            _LAUFEND[schluessel] = eigener
    if laufend is not None:
        return laufend.result()
    try:
        befunde = rechnen()
    except BaseException as fehler:
        with _SPERRE:
            del _LAUFEND[schluessel]
        eigener.set_exception(fehler)
        raise
    kurz = any(b["code"] == _NUR_KURZ for b in befunde)
    with _SPERRE:
        _GEMERKT[schluessel] = _Gemerkt(befunde, _uhr() + _KURZ_S if kurz else None)
        _GEMERKT.move_to_end(schluessel)
        while len(_GEMERKT) > _MERKEN_HOECHSTENS:
            _GEMERKT.popitem(last=False)
        del _LAUFEND[schluessel]
    eigener.set_result(befunde)
    return befunde
