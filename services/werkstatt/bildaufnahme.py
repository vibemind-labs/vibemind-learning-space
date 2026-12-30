"""Taking in a picture a person attaches to a message.

Nothing of the uploaded file is kept but the picture itself: it is read by its content, turned the
right way, made smaller and written anew. The receipt (`beleg`) names the stored picture for one
course; a message can only carry pictures with such a receipt.

The bytes come from outside, so what surrounds the pixels never reaches Pillow: it copies EXIF
entries as often as they are listed and unpacks text blocks, and a small file could fill the
memory that way.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
import struct
import time
from dataclasses import dataclass
from typing import Any, Literal

from PIL import Image

from spaces.learning.claw.commons import MAX_BYTES
from spaces.learning.services.werkstatt.ansicht_link import signieren, signiert_lesen

logger = logging.getLogger(__name__)

MAX_ROH_BYTES = 10 * 1024 * 1024
MAX_PUNKTE = 50_000_000
MAX_KANTE = 1_568  # px
BELEG_S = 24 * 3600
_BELEG = b"werkstatt-bildbeleg:"

_JPEG_GUETEN = (90, 80, 70, 55, 40, 25)
_MAX_DURCHGAENGE = 100  # progressive JPEGs have about ten
# A marker: neither data (FF 00) nor a restart inside the data (FF D0 to FF D7).
_JPEG_MARKE = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]")
# With a length and a meaning for the picture. Decoders do not agree on where any other one ends.
_JPEG_SEGMENTE = frozenset({*range(0xC0, 0xD0), *range(0xDA, 0xF0), 0xFE} - {0xC8})
# APP0 and APP14 stay: they say how the colours are stored.
_JPEG_BEIGABEN = frozenset({*range(0xE1, 0xEE), 0xEF, 0xFE})
_PNG_KOPF = b"\x89PNG\r\n\x1a\n"
_PNG_BILD = frozenset({b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"})
_DREHUNG = {
    2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180, 4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE, 6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


class BildAbgelehnt(ValueError):
    def __init__(self, code: Literal["zu_gross", "kein_bild", "zu_viele_punkte"]) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Aufnahme:
    name: str  # bild-<sha16>.(png|jpg)
    daten: bytes
    breite: int
    hoehe: int


def aufnehmen(roh: bytes) -> Aufnahme:
    """The picture as it is stored, at most MAX_KANTE px and MAX_BYTES; BildAbgelehnt if it is none."""
    if len(roh) > MAX_ROH_BYTES:
        raise BildAbgelehnt("zu_gross")
    try:
        bild = _entpacken(roh)
    except BildAbgelehnt:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise BildAbgelehnt("zu_viele_punkte") from error
    except Exception as error:  # a decoder fed with arbitrary bytes raises almost anything
        logger.warning("Bild nicht lesbar: %s", type(error).__name__)
        raise BildAbgelehnt("kein_bild") from error
    daten, endung, (breite, hoehe) = _schreiben(bild)
    return Aufnahme(f"bild-{hashlib.sha256(daten).hexdigest()[:16]}.{endung}", daten, breite, hoehe)


# reading


def _entpacken(roh: bytes) -> Image.Image:
    """The first picture in the file, turned and small, as L, LA, RGB or RGBA."""
    if roh.startswith(_PNG_KOPF):
        art, (roh, exif) = "PNG", _png(roh)
    elif roh.startswith(b"\xff\xd8\xff"):
        art, (roh, exif) = "JPEG", _jpeg(roh)
    elif roh.startswith(b"RIFF") and roh[8:12] == b"WEBP":
        art, exif = "WEBP", b""
        _punkte_pruefen(*_webp_masse(roh))  # opening it already takes the memory for the whole picture
    else:
        raise BildAbgelehnt("kein_bild")
    bild: Image.Image = Image.open(io.BytesIO(roh), formats=(art,))
    _punkte_pruefen(*bild.size)
    exif = exif or bild.info.get("exif", b"")
    if bild.mode in ("1", "P") or ("transparency" in bild.info and bild.mode in ("L", "RGB")):
        durchsichtig = "transparency" in bild.info
        bild = bild.convert("RGBA" if durchsichtig else "L" if bild.mode == "1" else "RGB")
    bild.thumbnail((MAX_KANTE, MAX_KANTE))  # a JPEG is unpacked at a reduced size right away
    bild.load()
    if bild.mode == "I;16":
        bild = bild.convert("I").point(lambda wert: wert * (1 / 257)).convert("L")
    elif bild.mode not in ("L", "LA", "RGB", "RGBA"):
        bild = bild.convert("RGB")
    if bild.mode in ("LA", "RGBA"):
        alpha = bild.getchannel("A")
        if alpha.getextrema() == (255, 255):
            bild = bild.convert(bild.mode[:-1])
        else:  # what was rubbed out is only invisible, its colours are still there
            leer = Image.new(bild.mode, bild.size, (0,) * len(bild.mode))
            bild = Image.composite(bild, leer, alpha.point(lambda wert: 255 if wert else 0))
    drehung = _DREHUNG.get(_exif_drehung(exif))
    if drehung is not None:
        bild = bild.transpose(drehung)
    bild.info = {}  # Pillow would write some of it into the new file
    return bild


def _punkte_pruefen(breite: int, hoehe: int) -> None:
    if breite * hoehe > MAX_PUNKTE:
        raise BildAbgelehnt("zu_viele_punkte")


def _png(roh: bytes) -> tuple[bytes, bytes]:
    """The file with nothing but its (first) picture, and its EXIF."""
    teile, exif, pos, art = [_PNG_KOPF], b"", len(_PNG_KOPF), b""
    while art != b"IEND":
        laenge, art = struct.unpack_from(">I4s", roh, pos)
        ende = pos + laenge + 12
        if ende > len(roh):
            raise BildAbgelehnt("kein_bild")
        if art in _PNG_BILD:
            teile.append(roh[pos:ende])
        elif art == b"eXIf":
            exif = roh[pos + 8:ende - 4]
        pos = ende
    return b"".join(teile), exif


def _jpeg(roh: bytes) -> tuple[bytes, bytes]:
    """The file with nothing but its (first) picture, and the first segment of its EXIF."""
    bild, exif = _jpeg_filtern(roh)
    # Taking parts out must not have put a new one together.
    if _jpeg_filtern(bild) != (bild, b""):
        raise BildAbgelehnt("kein_bild")
    # Each pass goes over the whole picture again and needs only a few bytes in the file.
    if bild.count(b"\xff\xda") > _MAX_DURCHGAENGE:
        raise BildAbgelehnt("kein_bild")
    return bild, exif


def _jpeg_filtern(roh: bytes) -> tuple[bytes, bytes]:
    """Whole segments and the data of the passes; what else stands between two segments is dropped."""
    teile, exif, pos, daten = [roh[:2]], b"", 2, False
    while (gefunden := _JPEG_MARKE.search(roh, pos)) is not None:
        beginn, ende = gefunden.span()
        if daten:
            teile.append(roh[pos:beginn].rstrip(b"\xff"))  # only fill bytes can end it that way
        marke = roh[ende - 1]
        if marke == 0xD9:
            teile.append(roh[beginn:ende])
            break
        laenge = int.from_bytes(roh[ende:ende + 2], "big")
        ende += laenge
        if marke not in _JPEG_SEGMENTE or laenge < 2 or ende > len(roh):
            raise BildAbgelehnt("kein_bild")
        if marke not in _JPEG_BEIGABEN:
            teile.append(roh[beginn:ende])
        elif marke == 0xE1 and not exif and roh[beginn + 4:beginn + 10] == b"Exif\0\0":
            exif = roh[beginn + 10:ende]
        pos, daten = ende, marke == 0xDA
    else:
        if daten:
            teile.append(roh[pos:])
    return b"".join(teile), exif


def _webp_masse(roh: bytes) -> tuple[int, int]:
    art = roh[12:16]
    if art == b"VP8X":
        flaeche = roh[20:30]
        return int.from_bytes(flaeche[4:7], "little") + 1, int.from_bytes(flaeche[7:10], "little") + 1
    if art == b"VP8 " and roh[23:26] == b"\x9d\x01\x2a":
        breite, hoehe = struct.unpack_from("<HH", roh, 26)
        return breite & 0x3FFF, hoehe & 0x3FFF
    if art == b"VP8L" and roh[20:21] == b"\x2f":
        (masse,) = struct.unpack_from("<I", roh, 21)
        return (masse & 0x3FFF) + 1, (masse >> 14 & 0x3FFF) + 1
    raise BildAbgelehnt("kein_bild")


def _exif_drehung(exif: bytes) -> int:
    """The orientation (1 to 8); 1, as it is, if EXIF is broken or does not say."""
    exif = exif.removeprefix(b"Exif\0\0")
    folge = {b"II": "<", b"MM": ">"}.get(exif[:2])
    if folge is None:
        return 1
    try:
        (beginn,) = struct.unpack_from(f"{folge}I", exif, 4)
        (anzahl,) = struct.unpack_from(f"{folge}H", exif, beginn)
        for n in range(anzahl):
            feld, art, _anzahl, wert = struct.unpack_from(f"{folge}HHIH", exif, beginn + 2 + 12 * n)
            if feld == 0x0112:
                return wert if art == 3 else 1
    except struct.error:
        pass
    return 1


# writing


def _schreiben(bild: Image.Image) -> tuple[bytes, str, tuple[int, int]]:
    daten = _als(bild, "PNG")
    if len(daten) <= MAX_BYTES:
        return daten, "png", bild.size
    if bild.mode in ("LA", "RGBA"):
        grund = Image.new("RGBA", bild.size, "white")
        grund.alpha_composite(bild.convert("RGBA"))
        bild = grund.convert("RGB")
    while True:
        for guete in _JPEG_GUETEN:
            daten = _als(bild, "JPEG", quality=guete)
            if len(daten) <= MAX_BYTES:
                return daten, "jpg", bild.size
        bild = bild.reduce(2)  # nothing but noise gets here


def _als(bild: Image.Image, art: str, **angaben: Any) -> bytes:
    ziel = io.BytesIO()
    bild.save(ziel, art, **angaben)
    return ziel.getvalue()


# the receipt


def _kurs(course_id: str) -> str:
    """Of the same length for every course, so that no receipt gets too long."""
    return hashlib.sha256(course_id.encode()).hexdigest()


def beleg_ausstellen(course_id: str, aufnahme: Aufnahme, *, now: float | None = None) -> str:
    ablauf = int(now if now is not None else time.time()) + BELEG_S
    return signieren(_BELEG, {
        "k": _kurs(course_id), "n": aufnahme.name, "b": aufnahme.breite, "h": aufnahme.hoehe, "e": ablauf,
    })


def beleg_lesen(course_id: str, beleg: str, *, now: float | None = None) -> dict[str, Any]:
    """`{image, width, height}`; LookupError if the receipt is forged, expired or of another course."""
    angaben = signiert_lesen(_BELEG, beleg, now=now)
    if angaben["k"] != _kurs(course_id):
        raise LookupError("receipt belongs to another course")
    return {
        "image": f"/lernsequenz-medien/{angaben['n']}", "width": angaben["b"], "height": angaben["h"],
    }
