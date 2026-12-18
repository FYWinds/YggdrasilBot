"""What the in-sandbox `ygg.show` hands to the bot, and what the bot then sends; on the host, no sandboxd needed."""

import io
import json
import sys
from pathlib import Path

import pytest
from PIL import Image

from yggdrasil.media import compact_image

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sandbox" / "lib"))

import ygg


def test_a_gif_reaches_qq_as_the_animation_it_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prod, 2026-12-18: asked for a GIF, the bot made one with ffmpeg and sent its first frame as a PNG."""
    frames = [Image.new("RGB", (8, 8), color) for color in ("red", "blue", "green")]
    out = io.BytesIO()
    frames[0].save(out, "GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
    made = tmp_path / "a.gif"
    made.write_bytes(out.getvalue())
    monkeypatch.setattr(ygg, "_cell", None)
    monkeypatch.setenv("YGG_CELL_DIR", str(tmp_path))

    ygg.show(str(made))

    [effect] = [json.loads(line) for line in (tmp_path / "effects.jsonl").read_text(encoding="utf-8").splitlines()]
    assert effect["path"].endswith("show-1.gif")
    sent = compact_image(Path(effect["path"]).read_bytes(), ours=True)  # what the reply's picture goes out as
    with Image.open(io.BytesIO(sent)) as picture:
        assert (picture.format, getattr(picture, "n_frames", 1)) == ("GIF", 3)
