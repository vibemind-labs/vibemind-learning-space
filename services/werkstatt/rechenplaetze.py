"""Running the child-process checks (`nachrechnen`, `graph`): at most four at a time in this
process, and once more if a run failed for a reason that says nothing about the task."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Condition
from typing import TypeVar

from spaces.learning.services.werkstatt.graph import GraphFehler
from spaces.learning.services.werkstatt.nachrechnen import NachrechnenFehler, ist_fluechtig

logger = logging.getLogger(__name__)

T = TypeVar("T")


class Rechenplaetze:
    """A place is held only while a child runs, never while waiting for anything else, so those
    who wait cannot lock each other out."""

    def __init__(self, anzahl: int) -> None:
        self._anzahl = anzahl
        self._frei = Condition()
        self._laufend = 0
        self._warten_auf_allein = 0
        self._allein = False

    @contextmanager
    def einer(self) -> Iterator[None]:
        with self._frei:
            # Whoever needs to be alone goes first, or a steady stream would keep them waiting.
            self._frei.wait_for(
                lambda: not self._allein and not self._warten_auf_allein and self._laufend < self._anzahl
            )
            self._laufend += 1
        try:
            yield
        finally:
            with self._frei:
                self._laufend -= 1
                self._frei.notify_all()

    @contextmanager
    def allein(self) -> Iterator[None]:
        with self._frei:
            self._warten_auf_allein += 1
            try:
                self._frei.wait_for(lambda: not self._allein and not self._laufend)
                self._allein = True
            finally:
                self._warten_auf_allein -= 1
        try:
            yield
        finally:
            with self._frei:
                self._allein = False
                self._frei.notify_all()


_PLAETZE = Rechenplaetze(4)


def _grund(fehler: Exception) -> str:
    return str(fehler).split(":", 1)[0]  # after the colon stands a name out of the task


def mit_wiederholung(rechnen: Callable[..., T], *, wiederholung_s: float) -> T:
    """`rechnen()`; if that failed for a passing reason, `rechnen(timeout_s=wiederholung_s)` with
    no other check beside it. The time limit counts the start of the child and its imports, so
    under load it can hit a calculation that is fine."""
    try:
        with _PLAETZE.einer():
            return rechnen()
    except (NachrechnenFehler, GraphFehler) as fehler:
        if not ist_fluechtig(str(fehler)):
            logger.warning("Werkstatt check not possible for this content: %s", _grund(fehler))
            raise
        logger.warning("Werkstatt check failed, trying once more: %s", _grund(fehler))
    try:
        with _PLAETZE.allein():
            return rechnen(timeout_s=wiederholung_s)
    except (NachrechnenFehler, GraphFehler) as fehler:
        logger.warning("Werkstatt check failed again: %s", _grund(fehler))
        raise
