"""Course state for the course page: one state per task, read without writing anything."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, event, update
from sqlalchemy.orm import sessionmaker

from spaces.learning.services.db.models import Base, utc_now
from spaces.learning.services.werkstatt.befunde import Quellen
from spaces.learning.services.werkstatt.kursstand import kursstand
from spaces.learning.services.werkstatt.models import WerkstattAuftrag
from spaces.learning.services.werkstatt.store import WerkstattStore
from spaces.learning.tests.unit.test_werkstatt_pruefung import SRC, gut, quiz

QUELLEN = Quellen(SRC, tuple((s.source_id, s.revision, s.content_hash) for s in SRC))
PROVENIENZ = [{"source_id": s.source_id, "revision": s.revision, "content_hash": s.content_hash} for s in SRC]
PRUEFER = {"code": "pruefer_zu_leicht", "text": "Die Aufgabe ist zu leicht."}
VIER = [{"option_id": x, "text": f"Option {x}"} for x in "abcd"]


class _Kurs:
    def __init__(self, tmp_path: Path, *, fach: str = "terminal") -> None:
        self.engine = create_engine(f"sqlite:///{tmp_path / 'kursstand.db'}")
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.store = WerkstattStore(self.factory)
        self.neuer_kurs("c1", fach=fach)

    def neuer_kurs(self, course_id: str, *, fach: str = "terminal") -> None:
        self.store.kurs_anlegen(
            course_id, title="Beispielkurs", audience="A", default_kind="quiz", outcomes=["x"],
            source_provenance=PROVENIENZ, owner_ref="kursleitung-a", fach=fach,
        )

    def aufgabe(self, *inhalte: dict[str, Any], kapitel: str = "K1", summary: str = "Kurz",
                findings: list[dict[str, str]] | None = None, course_id: str = "c1") -> str:
        """A task with one version per content; `findings` belong to the first."""
        t = self.store.aufgabe_anlegen(course_id, chapter_title=kapitel, summary=summary)["task_id"]
        for n, inhalt in enumerate(inhalte):
            self.store.fassung_anlegen(
                t, content=inhalt, based_on=n or None, author_ref="kursleitung-a", reason="r",
                art="neu", findings=(findings or []) if n == 0 else [],
            )
        return t

    def auftrag(self, kind: str, state: str, *, task_id: str | None = None, alter_min: int = 0) -> None:
        auftrag = self.store.auftrag_anlegen("c1", kind=kind, input={}, task_id=task_id)
        with self.factory.begin() as session:
            session.execute(
                update(WerkstattAuftrag).where(WerkstattAuftrag.id == auftrag["id"])
                .values(state=state, created_at=utc_now() - timedelta(minutes=alter_min))
            )

    def stand(self, quellen: Quellen | None = QUELLEN, course_id: str = "c1") -> dict[str, Any]:
        return kursstand(self.store.kursinhalt(course_id), quellen=quellen)

    def einzige(self, quellen: Quellen | None = QUELLEN) -> dict[str, Any]:
        [kapitel] = self.stand(quellen)["kapitel"]
        [aufgabe] = kapitel["aufgaben"]
        return aufgabe


@pytest.fixture()
def kurs(tmp_path: Path) -> _Kurs:
    return _Kurs(tmp_path)


def _frei(**over: Any) -> dict[str, Any]:
    return quiz(lektion=None, citation_ids=[], **over)


def _raten() -> dict[str, Any]:
    return _frei(options=VIER, correct_option_ids=["a", "b", "c"])


def _alle(stand: dict[str, Any]) -> list[dict[str, Any]]:
    return [a for k in stand["kapitel"] for a in k["aufgaben"]]


# states


def test_geprueft_und_die_ganze_form(kurs: _Kurs) -> None:
    t = kurs.aufgabe(gut().model_dump(mode="json"))
    assert kurs.stand() == {
        "course_id": "c1", "titel": "Beispielkurs", "fach": "terminal", "quellen_bereit": True,
        "grobentwurf": None,
        "kapitel": [{"titel": "K1", "aufgaben": [
            {"task_id": t, "nummer": 1, "titel": "Kurz", "art": "quiz", "zustand": "geprueft", "fassung": 1},
        ]}],
        "geloescht": [],
    }


def test_idee(kurs: _Kurs) -> None:
    kurs.aufgabe()
    a = kurs.einzige()
    assert (a["zustand"], a["art"], a["fassung"]) == ("idee", None, None)


def test_hinweis(kurs: _Kurs) -> None:
    # A lesson that only announces is a reminder, not a reason to hold the release back.
    inhalt = gut().model_dump(mode="json")
    aussage = "Der Parameter Recurse durchsucht saemtliche Unterverzeichnisse gruendlich und vollstaendig."
    inhalt["lektion"]["claims"].append({**inhalt["lektion"]["claims"][0], "claim_id": "c2", "text": aussage})
    kurs.aufgabe(inhalt)
    assert kurs.einzige()["zustand"] == "hinweis"


def test_blockiert(kurs: _Kurs) -> None:
    kurs.aufgabe(_raten())
    assert kurs.einzige()["zustand"] == "blockiert"


@pytest.mark.parametrize("state", ["queued", "running"])
def test_in_arbeit_geht_vor(kurs: _Kurs, state: str) -> None:
    idee, blockiert = kurs.aufgabe(), kurs.aufgabe(_raten())
    for t in (idee, blockiert):
        kurs.auftrag("ausformulieren", state, task_id=t)
    assert [a["zustand"] for a in _alle(kurs.stand())] == ["in_arbeit", "in_arbeit"]


@pytest.mark.parametrize("state", ["fertig", "fehler"])
def test_beendeter_auftrag_ist_nicht_in_arbeit(kurs: _Kurs, state: str) -> None:
    kurs.auftrag("ausformulieren", state, task_id=kurs.aufgabe())
    assert kurs.einzige()["zustand"] == "idee"


def test_offener_auftrag_zaehlt_auch_vor_einem_juengeren_beendeten(kurs: _Kurs) -> None:
    t = kurs.aufgabe()
    kurs.auftrag("ausformulieren", "running", task_id=t, alter_min=5)
    kurs.auftrag("ausformulieren", "fehler", task_id=t)
    assert kurs.einzige()["zustand"] == "in_arbeit"


def test_ohne_quellen_ist_die_lektion_gesperrt(kurs: _Kurs) -> None:
    kurs.aufgabe(gut().model_dump(mode="json"))
    assert kurs.stand(None)["quellen_bereit"] is False
    assert kurs.einzige(None)["zustand"] == "blockiert"


def test_unlesbarer_inhalt_ist_blockiert_ohne_art(kurs: _Kurs) -> None:
    kurs.aufgabe({"kind": "exercise", "prompt": "kein gueltiger Typ"})
    a = kurs.einzige()
    assert (a["zustand"], a["art"], a["fassung"]) == ("blockiert", None, 1)


def test_zurueckgeholte_mit_altem_befund_ist_blockiert(kurs: _Kurs) -> None:
    t = kurs.aufgabe(_frei(), _frei(prompt="Welcher Befehl prueft einen Ordner?"), findings=[PRUEFER])
    assert kurs.einzige()["zustand"] == "geprueft"
    kurs.store.zurueckholen(t, 1, author_ref="kursleitung-a", findings=[])
    a = kurs.einzige()
    assert (a["zustand"], a["fassung"]) == ("blockiert", 3)


def test_anderes_fach_prueft_alle_neu(kurs: _Kurs) -> None:
    for _ in range(2):
        kurs.aufgabe(_frei(prompt="Was gibt das aus?\n```\nprint(1)\n```"))
    assert [a["zustand"] for a in _alle(kurs.stand())] == ["blockiert"] * 2
    assert kurs.store.kurs_aendern("c1", fach="mathe")["fach"] == "mathe"
    stand = kurs.stand()
    assert stand["fach"] == "mathe" and [a["zustand"] for a in _alle(stand)] == ["geprueft"] * 2
    # Changing something else leaves it alone.
    assert kurs.store.kurs_aendern("c1", title="Neu")["fach"] == "mathe"


# structure


def test_nummern_zaehlen_ohne_geloeschte(kurs: _Kurs) -> None:
    a = kurs.aufgabe(_frei(), summary="A")
    weg = kurs.aufgabe(_frei(), _raten(), summary="Weg")
    idee_weg = kurs.aufgabe(summary="Idee weg")
    b = kurs.aufgabe(kapitel="K2", summary="B")
    c = kurs.aufgabe(kapitel="K2", summary="C")
    for t in (weg, idee_weg):
        kurs.store.aufgabe_loeschen(t, author_ref="kursleitung-a")
    stand = kurs.stand()
    assert [(k["titel"], [(x["task_id"], x["nummer"], x["titel"]) for x in k["aufgaben"]])
            for k in stand["kapitel"]] == [("K1", [(a, 1, "A")]), ("K2", [(b, 2, "B"), (c, 3, "C")])]
    assert stand["geloescht"] == [
        {"task_id": weg, "titel": "Weg", "fassung": 2},
        {"task_id": idee_weg, "titel": "Idee weg", "fassung": None},
    ]


def test_nur_aufeinanderfolgende_bilden_ein_kapitel(kurs: _Kurs) -> None:
    a, b, c = kurs.aufgabe(), kurs.aufgabe(kapitel="K2"), kurs.aufgabe()
    kurs.store.reihenfolge_setzen("c1", [a, b, c])
    assert [(k["titel"], [x["nummer"] for x in k["aufgaben"]]) for k in kurs.stand()["kapitel"]] == [
        ("K1", [1]), ("K2", [2]), ("K1", [3])]


@pytest.mark.parametrize(("summary", "titel"), [
    ("number: Wendepunkt von f(x)", "Wendepunkt von f(x)"),
    ("  Quiz :\n Welcher\tBefehl\n\n passt?", "Welcher Befehl passt?"),
    ("Hinweis: erst lesen", "Hinweis: erst lesen"),
    ("number:", "K1"),
    ("x" * 120, "x" * 120),
    ("x" * 121, "x" * 119 + "…"),
    ("Wort " * 24 + "Ende", "Wort " * 23 + "Wort…"),
    ("a" * 100 + " " + "b" * 40, "a" * 100 + "…"),
])
def test_titel_ist_eine_kurze_zeile(kurs: _Kurs, summary: str, titel: str) -> None:
    kurs.aufgabe(summary=summary)
    assert kurs.einzige()["titel"] == titel and len(titel) <= 120


def test_leere_kurzfassung_nimmt_den_aufgabentext(kurs: _Kurs) -> None:
    t = kurs.aufgabe(_frei(prompt="Wort\n" * 50), summary=" ")
    kurs.aufgabe(summary="", kapitel="K " * 100)
    assert [a["titel"] for a in _alle(kurs.stand())] == ["Wort " * 23 + "Wort…", "K " * 59 + "K…"]
    kurs.store.aufgabe_loeschen(t, author_ref="kursleitung-a")
    assert kurs.stand()["geloescht"][0]["titel"] == "Wort " * 23 + "Wort…"


# rough draft


def test_grobentwurf_offen(kurs: _Kurs) -> None:
    kurs.auftrag("grobentwurf", "fehler", alter_min=5)
    kurs.auftrag("grobentwurf", "queued")
    assert kurs.stand()["grobentwurf"] == "queued"


def test_grobentwurf_laeuft(kurs: _Kurs) -> None:
    kurs.auftrag("grobentwurf", "running")
    assert kurs.stand()["grobentwurf"] == "running"


def test_grobentwurf_fehler_nur_ohne_aufgabe(kurs: _Kurs) -> None:
    kurs.auftrag("grobentwurf", "fehler")
    assert kurs.stand()["grobentwurf"] == "fehler"
    t = kurs.aufgabe()
    assert kurs.stand()["grobentwurf"] is None
    kurs.store.aufgabe_loeschen(t, author_ref="kursleitung-a")
    assert kurs.stand()["grobentwurf"] == "fehler"


def test_grobentwurf_zaehlt_nur_der_letzte(kurs: _Kurs) -> None:
    kurs.auftrag("grobentwurf", "fehler", alter_min=5)
    kurs.auftrag("grobentwurf", "fertig")
    assert kurs.stand()["grobentwurf"] is None


# reading


def test_abfragen_haengen_nicht_an_der_aufgabenzahl(kurs: _Kurs) -> None:
    kurs.neuer_kurs("c2")
    for course_id, anzahl in (("c1", 2), ("c2", 20)):
        for _ in range(anzahl):
            kurs.aufgabe(_frei(), _raten(), course_id=course_id)
    abfragen: list[str] = []
    event.listen(kurs.engine, "before_cursor_execute",
                 lambda _c, _k, statement, *_: abfragen.append(statement))
    gezaehlt = []
    for course_id, anzahl in (("c1", 2), ("c2", 20)):
        abfragen.clear()
        assert len(_alle(kurs.stand(course_id=course_id))) == anzahl
        gezaehlt.append(len(abfragen))
    assert gezaehlt[0] == gezaehlt[1]
    auftraege = [a for a in abfragen if WerkstattAuftrag.__tablename__ in a]
    assert auftraege and not any(".input" in a or ".result" in a for a in auftraege)


def test_lesen_schreibt_nichts(kurs: _Kurs, tmp_path: Path) -> None:
    kurs.aufgabe(gut().model_dump(mode="json"))
    kurs.auftrag("grobentwurf", "queued")
    vorher, datei = kurs.store.kurs("c1"), (tmp_path / "kursstand.db").read_bytes()
    kurs.stand(None)
    # Another source state than the pinned one does not get pinned either.
    kurs.stand(Quellen(SRC, (("neu", 2, "b" * 64),)))
    nachher = kurs.store.kurs("c1")
    assert nachher["updated_at"] == vorher["updated_at"]
    assert nachher["source_provenance"] == vorher["source_provenance"] == PROVENIENZ
    assert (tmp_path / "kursstand.db").read_bytes() == datei


def test_kursinhalt_nur_dieser_kurs(kurs: _Kurs) -> None:
    kurs.neuer_kurs("c2")
    kurs.aufgabe(_frei(), course_id="c2")
    eigene = kurs.aufgabe(_frei(), _raten())
    kurs.auftrag("ausformulieren", "fertig", task_id=eigene)
    inhalt = kurs.store.kursinhalt("c1")
    [aufgabe] = inhalt["aufgaben"]
    assert aufgabe["task_id"] == eigene and aufgabe["neueste_fassung"] == 2
    assert aufgabe["fassungen"] == kurs.store.fassungen(eigene)
    # Without input and result: a result repeats a whole version.
    assert inhalt["auftraege"] == [{"kind": "ausformulieren", "task_id": eigene, "state": "fertig"}]
    assert kurs.store.kursinhalt("c2")["auftraege"] == []
    with pytest.raises(LookupError, match="kurs_unbekannt"):
        kurs.store.kursinhalt("nope")


def test_vorhandene_kurse(kurs: _Kurs) -> None:
    kurs.neuer_kurs("c2")
    assert kurs.store.vorhandene_kurse(["c1", "nope"]) == {"c1"}
    assert kurs.store.vorhandene_kurse([]) == set()
