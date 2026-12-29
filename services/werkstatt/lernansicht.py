"""A task version as learners would get it after the release: the same item, the same projection,
but built in memory from one version, without a session and without writing to the database."""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Mapping
from threading import Lock
from typing import Any

from spaces.learning.services.adaptive_engine.darstellung import STANDARD_FELDER
from spaces.learning.services.adaptive_engine.session_service import oeffentliche_aufgabe
from spaces.learning.services.werkstatt.inhalt import Fach, inhalt_lesen
from spaces.learning.services.werkstatt.katalog import GraphBildFehlt, aufgabe_als_item

GEMERKT_MAX = 128

_Schluessel = tuple[str, str, tuple[tuple[str, str], ...]]
# A version never changes, but its ids and order are drawn at random: remembered, a second look
# shows the same task and draws no graph again. Kept as JSON, so no caller can change it.
_GEMERKT: OrderedDict[_Schluessel, str] = OrderedDict()
_SPERRE = Lock()


class AnsichtBildFehlt(RuntimeError):
    """A graph of the task could not be drawn or stored; the task would be unsolvable without it."""


def lernansicht(fassung: Mapping[str, Any], *, fach: Fach, code_regeln: Mapping[str, str]) -> dict[str, Any]:
    """The ``PublicTask`` of a stored version (``id``, ``content``) as JSON.

    Differs from a released task only in ``id`` (the version's), in ``source_refs`` (always empty:
    the quoted passages can hold the answer) and in the template's field names, which are filled in
    where the learner's page would use its defaults."""
    schluessel = (str(fassung["id"]), fach, tuple(sorted(code_regeln.items())))
    with _SPERRE:
        gemerkt = _GEMERKT.get(schluessel)
        if gemerkt is not None:
            _GEMERKT.move_to_end(schluessel)
            return json.loads(gemerkt)
    aufgabe = _aufgabe(schluessel[0], fassung["content"], fach, code_regeln)
    darstellung = aufgabe["presentation"]
    if darstellung.get("shell") and "image" not in darstellung:
        # The window could not be drawn this time; the next look tries again.
        return aufgabe
    with _SPERRE:
        # Whoever finished first decides the order for everyone who asked at the same time.
        gemerkt = _GEMERKT.setdefault(schluessel, json.dumps(aufgabe))
        _GEMERKT.move_to_end(schluessel)
        while len(_GEMERKT) > GEMERKT_MAX:
            _GEMERKT.popitem(last=False)
    return json.loads(gemerkt)


def _aufgabe(kennung: str, content: dict[str, Any], fach: Fach, code_regeln: Mapping[str, str]) -> dict[str, Any]:
    try:
        item = aufgabe_als_item(
            inhalt_lesen(content), item_id=kennung, course_id="", course_revision=1, activity_id=kennung,
            listen_platz=1, refs={}, mathe=fach == "mathe", code_regeln=code_regeln,
        )
    except GraphBildFehlt as fehler:
        raise AnsichtBildFehlt(str(fehler)) from fehler
    aufgabe = oeffentliche_aufgabe(item, f"ansicht:{kennung}").model_dump(mode="json")
    darstellung = aufgabe["presentation"]
    vorlage = darstellung.get("vorlage")
    if vorlage is not None and "vorlage_felder" not in darstellung:
        darstellung["vorlage_felder"] = list(STANDARD_FELDER[vorlage])
    return aufgabe
