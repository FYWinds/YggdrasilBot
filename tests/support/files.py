"""Small valid files for vision, upload and document tests."""

import io
from collections.abc import Mapping

from PIL import Image, ImageColor


def png(color: str = "red", size: tuple[int, int] = (8, 8)) -> bytes:
    """A PNG of one color."""
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "PNG")
    return out.getvalue()


_COLORS = ("red", "green", "blue", "orange", "black", "white")


def color_of(picture: bytes) -> str:
    """The color :func:`png` was given, read back from a picture in any format: what the bot sends is re-encoded,
    so tests name the picture instead of comparing bytes. ``?`` for anything else."""
    with Image.open(io.BytesIO(picture)) as img:
        pixel = img.convert("RGB").getpixel((0, 0))
    return next((name for name in _COLORS if ImageColor.getrgb(name) == pixel), "?")


def colors(pictures: Mapping[str, tuple[bytes, str]]) -> dict[str, tuple[str, str]]:
    """``reply_images``' answer with every picture named by :func:`color_of`."""
    return {key: (color_of(picture), caption) for key, (picture, caption) in pictures.items()}


def text_pdf(*lines: str) -> bytes:
    """A minimal single-page PDF with a Helvetica text layer."""
    ops = " ".join(f"({line}) Tj 0 -22 Td" for line in lines)
    content = f"BT /F1 18 Tf 20 120 Td {ops} ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 144] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)
