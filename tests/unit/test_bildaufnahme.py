"""Taking in an attached picture: what comes out, what is refused, and the receipt for it."""

from __future__ import annotations

import hashlib
import io
import os
import struct
import zlib
from collections.abc import Callable
from typing import Any

import pytest
from PIL import Image, TiffImagePlugin

from spaces.learning.claw.commons import MAX_BYTES
from spaces.learning.services.werkstatt import ansicht_link, bildaufnahme
from spaces.learning.services.werkstatt.ansicht_link import ansicht_lesen, ansicht_url
from spaces.learning.services.werkstatt.bildaufnahme import (
    BildAbgelehnt,
    aufnehmen,
    beleg_ausstellen,
    beleg_lesen,
)

ROT, BLAU = (220, 20, 20), (20, 20, 220)
SKRIPT = b"<script>alert(1)</script>"


def bytes_von(bild: Image.Image, art: str, **angaben: Any) -> bytes:
    ziel = io.BytesIO()
    bild.save(ziel, art, **angaben)
    return ziel.getvalue()


def zweifarbig(breite: int = 80, hoehe: int = 40, modus: str = "RGB") -> Image.Image:
    """Left red, right blue."""
    bild = Image.new("RGB", (breite, hoehe), ROT)
    bild.paste(BLAU, (breite // 2, 0, breite, hoehe))
    return bild.convert(modus)


def stueck(art: bytes, inhalt: bytes) -> bytes:
    return struct.pack(">I", len(inhalt)) + art + inhalt + struct.pack(">I", zlib.crc32(art + inhalt))


def segment(marke: int, inhalt: bytes) -> bytes:
    return bytes((0xFF, marke)) + struct.pack(">H", len(inhalt) + 2) + inhalt


def oeffnen(daten: bytes) -> Image.Image:
    bild = Image.open(io.BytesIO(daten))
    bild.load()
    return bild


def etwa(farbe: Any, soll: tuple[int, ...]) -> bool:
    return all(abs(a - b) <= 25 for a, b in zip(farbe, soll, strict=True))


def abgelehnt(roh: bytes) -> str:
    with pytest.raises(BildAbgelehnt) as fehler:
        aufnehmen(roh)
    return fehler.value.code


# what comes out


@pytest.mark.parametrize("art", ["PNG", "JPEG", "WEBP"])
def test_name_masse_und_inhalt_passen_zusammen(art: str) -> None:
    roh = bytes_von(zweifarbig(), art)
    ergebnis = aufnehmen(roh)
    assert ergebnis == aufnehmen(roh)
    assert (ergebnis.breite, ergebnis.hoehe) == (80, 40) == oeffnen(ergebnis.daten).size
    assert ergebnis.name == f"bild-{hashlib.sha256(ergebnis.daten).hexdigest()[:16]}.png"
    assert etwa(oeffnen(ergebnis.daten).getpixel((10, 20)), ROT)


def exif_mit_ort(drehung: int) -> Image.Exif:
    exif = Image.Exif()
    exif[0x0112] = drehung
    exif[0x010F] = "Kamerahersteller"
    exif.get_ifd(0x8825).update({1: "N", 2: (52.0, 31.0, 12.0), 3: "E", 4: (13.0, 24.0, 18.0)})
    return exif


@pytest.mark.parametrize(("drehung", "ecke_rot"), [
    (1, (10, 20)), (2, (70, 20)), (3, (70, 20)), (4, (10, 20)),
    (5, (20, 10)), (6, (20, 10)), (7, (20, 70)), (8, (20, 70)),
])
@pytest.mark.parametrize("art", ["PNG", "JPEG", "WEBP"])
def test_gedreht_und_ohne_ort(art: str, drehung: int, ecke_rot: tuple[int, int]) -> None:
    roh = bytes_von(zweifarbig(), art, exif=exif_mit_ort(drehung))
    assert b"Kamerahersteller" in roh
    ergebnis = aufnehmen(roh)
    bild = oeffnen(ergebnis.daten)
    assert (ergebnis.breite, ergebnis.hoehe) == ((80, 40) if drehung < 5 else (40, 80)) == bild.size
    assert etwa(bild.getpixel(ecke_rot), ROT)
    assert not bild.getexif() and set(bild.info) <= {"dpi"}
    assert b"Kamerahersteller" not in ergebnis.daten


def test_big_endian_und_kaputte_angaben_zur_drehung() -> None:
    jpeg = bytes_von(zweifarbig(), "JPEG")
    gross = b"MM\0*" + struct.pack(">LH", 8, 1) + struct.pack(">HHLHH", 0x0112, 3, 1, 6, 0) + bytes(4)
    assert aufnehmen(jpeg[:2] + segment(0xE1, b"Exif\0\0" + gross) + jpeg[2:]).breite == 40
    for kaputt in (b"", b"II", b"XX*\0\x08\0\0\0", b"II*\0\xff\xff\xff\xff", b"II*\0\x08\0\0\0\xff\xff",
                   gross.replace(b"\0\x06", b"\0\x63")):
        assert aufnehmen(jpeg[:2] + segment(0xE1, b"Exif\0\0" + kaputt) + jpeg[2:]).breite == 80


def test_nichts_ausser_dem_bild_kommt_mit() -> None:
    jpeg = bytes_von(zweifarbig(), "JPEG", comment="Bemerkung", xmp=b"<x>Bemerkung</x>", icc_profile=b"Bemerkung" * 20)
    png = bytes_von(zweifarbig(), "PNG", icc_profile=b"Bemerkung" * 20)
    png = png[:33] + stueck(b"tEXt", b"Comment\0Bemerkung") + png[33:]
    webp = bytes_von(zweifarbig(), "WEBP", xmp=b"<x>Bemerkung</x>", icc_profile=b"Bemerkung" * 20)
    for roh in (jpeg, png, webp):
        ergebnis = aufnehmen(roh + SKRIPT)
        assert SKRIPT not in ergebnis.daten and b"Bemerkung" not in ergebnis.daten
        bild = oeffnen(ergebnis.daten)
        assert not {"icc_profile", "comment", "xmp", "exif"} & set(bild.info) and not getattr(bild, "text", None)
        assert ergebnis.daten.endswith(b"IEND\xaeB`\x82")


def rauschen(breite: int, hoehe: int) -> Image.Image:
    return Image.frombytes("RGB", (breite, hoehe), os.urandom(breite * hoehe * 3))


def test_grosses_foto_wird_klein() -> None:
    foto = rauschen(400, 300).resize((4000, 3000), Image.Resampling.BICUBIC)
    ergebnis = aufnehmen(bytes_von(foto, "JPEG", quality=85))
    assert (ergebnis.breite, ergebnis.hoehe) == (1568, 1176)
    assert len(ergebnis.daten) <= MAX_BYTES and ergebnis.name.endswith(".jpg")
    assert oeffnen(ergebnis.daten).format == "JPEG"


def test_auch_reines_rauschen_passt_hinein() -> None:
    schwarzweiss = Image.frombytes("L", (1568, 1568), os.urandom(1568 * 1568)).point(lambda v: 255 * (v > 127))
    for bild in (rauschen(1568, 1568), schwarzweiss):
        ergebnis = aufnehmen(bytes_von(bild, "WEBP", quality=90))
        assert len(ergebnis.daten) <= MAX_BYTES
        assert ergebnis.breite == ergebnis.hoehe == oeffnen(ergebnis.daten).width >= 784


def test_genau_die_laengste_kante_bleibt() -> None:
    assert aufnehmen(bytes_von(zweifarbig(1568, 100), "PNG")).breite == 1568
    kleiner = aufnehmen(bytes_von(zweifarbig(100, 1569), "PNG"))
    assert (kleiner.breite, kleiner.hoehe) == (100, 1568)


@pytest.mark.parametrize(("breite", "hoehe"), [(1, 1), (1, 900), (900, 1), (1, 9000), (9000, 1)])
@pytest.mark.parametrize("art", ["PNG", "JPEG", "WEBP"])
def test_ein_bildpunkt_breit_oder_hoch(art: str, breite: int, hoehe: int) -> None:
    ergebnis = aufnehmen(bytes_von(Image.new("RGB", (breite, hoehe), ROT), art))
    assert (ergebnis.breite, ergebnis.hoehe) == (min(breite, 1568), min(hoehe, 1568))


def palette(durchsichtig: bool) -> bytes:
    bild = zweifarbig().quantize(2)
    return bytes_von(bild, "PNG", **({"transparency": bild.getpixel((10, 20))} if durchsichtig else {}))


def grau16(**angaben: Any) -> bytes:
    bild = Image.frombytes("I;16", (80, 40), (bytes(80) + struct.pack("<H", 0x8000) * 40) * 40)
    return bytes_von(bild, "PNG", **angaben)


@pytest.mark.parametrize(("roh", "links", "rechts"), [
    (lambda: bytes_von(zweifarbig(modus="CMYK"), "JPEG"), ROT, BLAU),
    (lambda: palette(False), ROT, BLAU),
    (lambda: palette(True), None, (*BLAU, 255)),
    (grau16, (0,), (128,)),
    (lambda: grau16(transparency=0), (0,), (128,)),
    (lambda: bytes_von(zweifarbig(modus="L").point(lambda v: 255 * (v > 75)), "PNG", transparency=0), (255,), None),
    (lambda: bytes_von(zweifarbig(modus="L").point(lambda v: 255 * (v > 75)).convert("1"), "PNG"), (255,), (0,)),
    (lambda: bytes_von(zweifarbig(modus="LA"), "PNG"), (80,), (43,)),
    (lambda: bytes_von(zweifarbig(modus="RGBA"), "PNG"), ROT, BLAU),
])
def test_farbarten(roh: Callable[[], bytes], links: Any, rechts: Any) -> None:
    bild = oeffnen(aufnehmen(roh()).daten)
    for x, soll in ((10, links), (70, rechts)):
        farbe = bild.getpixel((x, 20))
        farbe = farbe if isinstance(farbe, tuple) else (farbe,)
        if soll is None:
            assert farbe[-1] == 0  # transparent stays transparent
        else:
            assert etwa(farbe[:len(soll)], soll), (farbe, soll)


def test_durchsichtiges_wird_im_jpeg_weiss() -> None:
    bild = rauschen(1500, 1500).convert("RGBA")
    bild.paste((0, 0, 0, 0), (0, 0, 700, 1500))
    ergebnis = aufnehmen(bytes_von(bild, "WEBP", lossless=True))
    assert ergebnis.name.endswith(".jpg")
    assert etwa(oeffnen(ergebnis.daten).getpixel((100, 700)), (255, 255, 255))


def durchsichtige_palette() -> bytes:
    bild = zweifarbig().quantize(2)
    return bytes_von(bild, "PNG", transparency=bytes((0, 0)))


@pytest.mark.parametrize("modus", ["RGBA", "LA"])
@pytest.mark.parametrize("art", ["PNG", "WEBP"])
@pytest.mark.parametrize("kante", [200, 1600])
def test_ausradiertes_laesst_sich_nicht_wiederherstellen(art: str, modus: str, kante: int) -> None:
    """Rubbed out in many programs means only: transparent, the colours are still in the file."""
    bild = rauschen(kante // 8, kante // 8).resize((kante, kante), 0).convert(modus)
    alpha = Image.new("L", bild.size, 255)
    alpha.paste(0, (0, 0, kante // 2, kante))
    bild.putalpha(alpha)
    roh = bytes_von(bild, art, **({"lossless": True, "exact": True} if art == "WEBP" else {}))
    assert len(oeffnen(roh).convert("RGB").crop((0, 0, 40, 40)).getcolors(9999)) > 1
    aufnahme = aufnehmen(roh)
    ergebnis = oeffnen(aufnahme.daten).convert("RGBA")
    halb = ergebnis.width // 2 - 4
    einfarbig = (0, 0, 0, 0) if aufnahme.name.endswith("png") else (255, 255, 255, 255)
    assert ergebnis.crop((0, 0, halb, halb)).getcolors() == [(halb * halb, einfarbig)]
    assert ergebnis.getpixel((ergebnis.width - 5, 5))[3] == 255


def test_auch_farben_einer_durchsichtigen_palette_gehen_nicht_mit() -> None:
    bild = oeffnen(aufnehmen(durchsichtige_palette()).daten)
    assert bild.convert("RGBA").getcolors() == [(80 * 40, (0, 0, 0, 0))]


@pytest.mark.parametrize("art", ["PNG", "WEBP"])
def test_nur_das_erste_einzelbild(art: str) -> None:
    rot, blau = (Image.new("RGB", (60, 60), f) for f in (ROT, BLAU))
    ergebnis = aufnehmen(bytes_von(rot, art, save_all=True, append_images=[blau, rot], duration=50))
    bild = oeffnen(ergebnis.daten)
    assert getattr(bild, "n_frames", 1) == 1 and etwa(bild.getpixel((30, 30))[:3], ROT)


# what is refused


@pytest.mark.parametrize("roh", [
    b"", b"x", b"<!DOCTYPE html><html><script>alert(1)</script></html>", b"<svg xmlns='http://www.w3.org/2000/svg'/>",
    b"\x89PNG\r\n\x1a\n", b"\x89PNG\r\n\x1a\n" + SKRIPT, b"\xff\xd8\xff", b"\xff\xd8\xff" + SKRIPT,
    b"\xff\xd8\xff\xd9", b"RIFF\0\0\0\0WEBP", b"RIFF\0\0\0\0WEBPVP8X", b"RIFF\0\0\0\0WEBPVP8 " + bytes(40),
    b"RIFF\0\0\0\0WEBPVP8L" + bytes(40), b"RIFF\0\0\0\0WEBPICCP" + bytes(40), b"%PDF-1.7", b"PK\x03\x04",
])
def test_kein_bild(roh: bytes) -> None:
    assert abgelehnt(roh) == "kein_bild"


@pytest.mark.parametrize("art", ["GIF", "BMP", "TIFF", "ICO", "PPM", "JPEG2000"])
def test_andere_bildarten_sind_kein_bild(art: str) -> None:
    assert abgelehnt(bytes_von(zweifarbig(), art)) == "kein_bild"


@pytest.mark.parametrize("art", ["PNG", "JPEG", "WEBP"])
def test_abgeschnitten_oder_beschaedigt_endet_nie_anders(art: str) -> None:
    roh = bytes_von(rauschen(120, 90), art, exif=exif_mit_ort(6))
    assert abgelehnt(roh[:len(roh) // 2]) == "kein_bild"
    for n in range(0, len(roh), max(1, len(roh) // 60)):
        for versuch in (roh[:n], roh[:n] + b"\xff\xff\xff\xff" + roh[n + 4:], roh[:n] + bytes(8) + roh[n:]):
            try:
                ergebnis = aufnehmen(versuch)
            except BildAbgelehnt as fehler:
                assert fehler.code in ("kein_bild", "zu_viele_punkte")
            else:
                assert oeffnen(ergebnis.daten).size == (ergebnis.breite, ergebnis.hoehe)


def png_kopf(breite: int, hoehe: int) -> bytes:
    """Announces a size; its pixels are no valid data, so unpacking it would be `kein_bild`."""
    return (b"\x89PNG\r\n\x1a\n" + stueck(b"IHDR", struct.pack(">IIBBBBB", breite, hoehe, 8, 2, 0, 0, 0))
            + stueck(b"IDAT", b"keine Daten") + stueck(b"IEND", b""))


def webp_kopf(art: bytes, breite: int, hoehe: int) -> bytes:
    inhalt = {
        b"VP8X": bytes(4) + (breite - 1).to_bytes(3, "little") + (hoehe - 1).to_bytes(3, "little"),
        b"VP8 ": b"\x10\0\0\x9d\x01\x2a" + struct.pack("<HH", breite & 0x3FFF, hoehe & 0x3FFF),
        b"VP8L": b"\x2f" + (breite - 1 & 0x3FFF | (hoehe - 1 & 0x3FFF) << 14).to_bytes(4, "little"),
    }[art] + bytes(30)
    return b"RIFF" + struct.pack("<I", len(inhalt) + 12) + b"WEBP" + art + struct.pack("<I", len(inhalt)) + inhalt


def jpeg_kopf(breite: int, hoehe: int) -> bytes:
    return bytes_von(zweifarbig(), "JPEG").replace(struct.pack(">HH", 40, 80), struct.pack(">HH", hoehe, breite), 1)


@pytest.mark.parametrize("roh", [
    png_kopf(10_000, 6_000), png_kopf(50_000_001, 1), png_kopf(12_000, 8_000), png_kopf(2**31 - 1, 2**31 - 1),
    jpeg_kopf(10_000, 6_000), jpeg_kopf(65_535, 65_535),
    webp_kopf(b"VP8 ", 10_000, 6_000), webp_kopf(b"VP8L", 16_384, 16_384), webp_kopf(b"VP8X", 10_000, 6_000),
    webp_kopf(b"VP8X", 2**24, 2**8),
])
@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
def test_zu_viele_bildpunkte_ohne_zu_entpacken(roh: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
    def nie(*_: Any, **__: Any) -> None:
        raise AssertionError("unpacked")

    monkeypatch.setattr(bildaufnahme.Image.Image, "thumbnail", nie)
    assert abgelehnt(roh) == "zu_viele_punkte"


def test_fuenfzig_millionen_bildpunkte_sind_erlaubt() -> None:
    ergebnis = aufnehmen(bytes_von(Image.new("L", (10_000, 5_000), 90), "PNG"))
    assert (ergebnis.breite, ergebnis.hoehe) == (1568, 784)


def test_zu_grosse_datei() -> None:
    png = bytes_von(zweifarbig(), "PNG")
    assert aufnehmen(png + bytes(10 * 1024 * 1024 - len(png))).breite == 80
    assert abgelehnt(png + bytes(10 * 1024 * 1024 - len(png) + 1)) == "zu_gross"


# what is meant to use up memory or time


def test_riesige_bloecke_im_png_werden_nicht_entpackt() -> None:
    png = bytes_von(zweifarbig(), "PNG")
    bombe = zlib.compress(bytes(50_000_000), 9)
    beigaben = (stueck(b"iCCP", b"x\0\0" + bombe) + stueck(b"zTXt", b"x\0\0" + bombe)
                + stueck(b"iTXt", b"x\0\x01\0\0\0" + bombe) + stueck(b"tEXt", b"x\0" + b"y" * 3_000_000))
    assert aufnehmen(png[:33] + beigaben + png[33:]).daten == aufnehmen(png).daten


@pytest.fixture()
def gelesen(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every time Pillow reads such entries. It copies the same bytes once per entry, so a small file
    could fill the memory."""
    rufe: list[str] = []
    monkeypatch.setattr(Image.Exif, "load", lambda *_: rufe.append("exif"))
    monkeypatch.setattr(TiffImagePlugin.ImageFileDirectory_v2, "load", lambda *_: rufe.append("mp"))
    return rufe


def ohne_jfif(progressiv: bool = False) -> bytes:
    """With it, Pillow would not look into EXIF by itself."""
    jpeg = bytes_von(zweifarbig(), "JPEG", progressive=progressiv)
    return jpeg[:2] + jpeg[20:]


def test_exif_bekommt_pillow_nie_zu_sehen(gelesen: list[str]) -> None:
    exif = exif_mit_ort(6)
    dateien = [bytes_von(zweifarbig(), art, exif=exif) for art in ("PNG", "JPEG", "WEBP")]
    jpeg = ohne_jfif()
    gelesen.clear()  # writing them reads it too
    for roh in (*dateien, jpeg[:2] + segment(0xE1, exif.tobytes()) + jpeg[2:]):
        assert aufnehmen(roh).breite == 40
    assert gelesen == []


EXIF_TEIL = segment(0xE1, exif_mit_ort(6).tobytes())
MP_TEIL = segment(0xE2, b"MPF\0" + exif_mit_ort(6).tobytes()[6:])


@pytest.mark.parametrize("teil", [EXIF_TEIL, MP_TEIL])
@pytest.mark.parametrize("huelle", [
    lambda teil: b"\xff" + segment(0xE1, b"x") + teil[1:],  # put together by what is taken out between
    lambda teil: b"\xff" + segment(0xE2, b"x") + teil[1:],
    lambda teil: b"\xff\xff" + segment(0xFE, b"x") + teil[1:],
    lambda teil: b"\xff" + segment(0xE1, b"x") + segment(0xE1, b"x")[1:] + teil[1:],
    lambda teil: b"\xff" + segment(0xE1, b"x") * 2 + b"\xff" + segment(0xE1, b"x") + teil[1:],
    lambda teil: segment(0xF0, teil),  # Pillow does not skip the content of these
    lambda teil: segment(0xFD, teil),
    lambda teil: segment(0xC8, teil),
    lambda teil: b"\xff\x02" + teil,
    lambda teil: b"\xff\xd0" + teil,
    lambda teil: b"\xff\xd8" + teil,
    lambda teil: b"Muell\xff\0" + teil,
    lambda teil: b"\xff\xe1\0\0" + teil,
])
def test_versteckte_angaben_im_jpeg(gelesen: list[str], teil: bytes, huelle: Callable[[bytes], bytes]) -> None:
    jpeg, viele = ohne_jfif(), ohne_jfif(progressiv=True)
    zweiter = viele.index(b"\xff\xda", viele.index(b"\xff\xda") + 2)  # between two passes
    for roh, stelle in ((jpeg, 2), (jpeg, jpeg.index(b"\xff\xda")), (viele, 2), (viele, zweiter), (jpeg, len(jpeg) - 2)):
        gelesen.clear()
        try:
            assert aufnehmen(roh[:stelle] + huelle(teil) + roh[stelle:]).breite in (40, 80)
        except BildAbgelehnt as fehler:
            assert fehler.code == "kein_bild"
        assert gelesen == []


def test_nach_dem_filtern_steht_nur_noch_das_bild_da() -> None:
    jpeg = ohne_jfif()
    kleben = b"\xff" + segment(0xE1, b"x") + EXIF_TEIL[1:]
    for roh in (jpeg[:2] + kleben + jpeg[2:], jpeg[:-2] + kleben + jpeg[-2:]):
        assert bildaufnahme._jpeg(roh)[0] == jpeg


def test_fuellbytes_wie_von_kameras_sind_erlaubt() -> None:
    jpeg = bytes_von(zweifarbig(), "JPEG", exif=exif_mit_ort(6), progressive=True)
    gefuellt, pos = jpeg[:2], 2
    while jpeg[pos + 1] != 0xDA:
        ende = pos + 2 + int.from_bytes(jpeg[pos + 2:pos + 4], "big")
        gefuellt += b"\xff\xff" + jpeg[pos:ende]
        pos = ende
    gefuellt += b"\xff" + jpeg[pos:-2] + b"\xff\xff" + jpeg[-2:]
    assert aufnehmen(gefuellt) == aufnehmen(jpeg)
    assert aufnehmen(gefuellt).breite == 40


@pytest.mark.parametrize("progressiv", [False, True])
def test_jpeg_mit_restart_marken(progressiv: bool) -> None:
    """They stand in the middle of the data and belong to the picture."""
    bild = rauschen(20, 10).resize((160, 80), 0).convert("RGB")
    jpeg = bytes_von(bild, "JPEG", restart_marker_blocks=1, progressive=progressiv)
    assert all(jpeg.count(bytes((0xFF, 0xD0 + n))) > 1 for n in range(8))
    exif = segment(0xE1, exif_mit_ort(1).tobytes())
    assert bildaufnahme._jpeg(jpeg[:2] + exif + jpeg[2:])[0] == jpeg
    assert oeffnen(aufnehmen(jpeg).daten).convert("RGB").tobytes() == oeffnen(jpeg).tobytes()


def test_jpeg_mit_sehr_vielen_durchgaengen() -> None:
    """Each pass goes over the whole picture again and costs only a few bytes in the file."""
    jpeg = bytes_von(zweifarbig(), "JPEG", progressive=True)
    assert aufnehmen(jpeg).breite == 80
    durchgang = jpeg[jpeg.rindex(b"\xff\xda"):-2]
    assert abgelehnt(jpeg[:-2] + durchgang * 200 + jpeg[-2:]) == "kein_bild"
    # Taking a segment out never puts a marker together.
    versteckt = b"\xff" + segment(0xE1, b"x") + durchgang[1:]
    assert bildaufnahme._jpeg(jpeg[:-2] + versteckt * 200 + jpeg[-2:])[0] == bildaufnahme._jpeg(jpeg)[0]


def test_angehaengtes_video_stoert_nicht() -> None:
    jpeg = bytes_von(zweifarbig(), "JPEG")
    assert aufnehmen(jpeg + b"\xff\xda" * 100_000).daten == aufnehmen(jpeg).daten


# the receipt

KURS, ANDERER = "kurs-1", "kurs-2"


@pytest.fixture()
def schluessel(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEARNING_VIBEMIND_SERVICE_KEY", "erfundener-dienstschluessel-0123456789")
    monkeypatch.setenv("LEARNING_PUBLIC_API_URL", "https://lernen.example.test")


def test_beleg_gilt_fuer_diesen_kurs_und_24_stunden(schluessel: None) -> None:
    aufnahme = aufnehmen(bytes_von(zweifarbig(), "PNG"))
    beleg = beleg_ausstellen(KURS, aufnahme, now=1_000_000)
    assert beleg_lesen(KURS, beleg, now=1_000_000 + 86_399) == {
        "image": f"/lernsequenz-medien/{aufnahme.name}", "width": 80, "height": 40}
    for kurs, wann in ((ANDERER, 1_000_000), (KURS, 1_000_000 + 86_401)):
        with pytest.raises(LookupError):
            beleg_lesen(kurs, beleg, now=wann)
    assert KURS not in beleg


@pytest.mark.parametrize("aendern", [
    lambda b: "", lambda b: "x", lambda b: ".", lambda b: b[:-1], lambda b: b + "0", lambda b: b.split(".")[0],
    lambda b: b.split(".")[0] + ".", lambda b: "." + b.split(".")[1], lambda b: "A" + b[1:], lambda b: "ü" + b,
    lambda b: b.split(".")[0] + ".ü",
])
def test_veraenderter_beleg(schluessel: None, aendern: Callable[[str], str]) -> None:
    beleg = beleg_ausstellen(KURS, aufnehmen(bytes_von(zweifarbig(), "PNG")))
    with pytest.raises(LookupError):
        beleg_lesen(KURS, aendern(beleg))


def test_beleg_mit_anderem_schluessel_oder_ohne(schluessel: None, monkeypatch: pytest.MonkeyPatch) -> None:
    aufnahme = aufnehmen(bytes_von(zweifarbig(), "PNG"))
    beleg = beleg_ausstellen(KURS, aufnahme)
    monkeypatch.setenv("LEARNING_VIBEMIND_SERVICE_KEY", "anderer-dienstschluessel-0123456789012")
    with pytest.raises(LookupError):
        beleg_lesen(KURS, beleg)
    monkeypatch.setenv("LEARNING_VIBEMIND_SERVICE_KEY", "kurz")
    with pytest.raises(RuntimeError):
        beleg_ausstellen(KURS, aufnahme)


def test_beleg_und_ansicht_verweis_sind_nicht_austauschbar(schluessel: None) -> None:
    aufnahme = aufnehmen(bytes_von(zweifarbig(), "PNG"))
    ansicht = ansicht_url("12345678-1234-4234-8234-123456789abc", 1).rpartition("/")[2]
    assert ansicht_lesen(ansicht)[1] == 1
    with pytest.raises(LookupError):
        ansicht_lesen(beleg_ausstellen(KURS, aufnahme))
    with pytest.raises(LookupError):
        beleg_lesen(KURS, ansicht)


def test_beleg_bleibt_kurz_und_wird_in_fester_zeit_verglichen(
    schluessel: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    aufnahme = aufnehmen(bytes_von(zweifarbig(), "PNG"))
    beleg = beleg_ausstellen("\U0001f600" * 128, aufnahme)
    assert len(beleg) <= 400
    rufe: list[int] = []
    echt = ansicht_link.hmac.compare_digest
    monkeypatch.setattr(ansicht_link.hmac, "compare_digest", lambda a, b: rufe.append(1) or echt(a, b))
    beleg_lesen("\U0001f600" * 128, beleg)
    assert rufe
