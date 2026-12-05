"""Opt-in UI-TARS acceptance on two synthetic icon screens with local weights."""

import os
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from app.desktop_automation.visual_grounding import ground_visual

pytestmark = pytest.mark.skipif(
    os.environ.get("XCAGI_COMPUTER_USE_VLM_LIVE") != "1",
    reason="requires a local UI-TARS 1.5 model",
)


@pytest.mark.parametrize("trash_on_left", [True, False], ids=["trash-left", "trash-right"])
def test_real_model_finds_the_trash_button_after_layout_change(trash_on_left):
    model_path = Path(os.environ.get("XCAGI_COMPUTER_USE_VLM_PATH", ""))
    assert model_path.is_absolute() and model_path.is_dir(), (
        "Set a local absolute UI-TARS model path"
    )
    image = Image.new("RGB", (640, 320), "#f4f5f8")
    draw = ImageDraw.Draw(image)
    centers = [194, 446]
    trash, print_icon = centers if trash_on_left else reversed(centers)
    for center in centers:
        draw.rounded_rectangle(
            (center - 65, 96, center + 65, 224),
            radius=12,
            fill="white",
            outline="#a4acb8",
            width=3,
        )
    ink = "#283344"
    draw.rounded_rectangle((trash - 26, 144, trash + 26, 194), radius=5, outline=ink, width=5)
    draw.line((trash - 32, 138, trash + 32, 138), fill=ink, width=6)
    draw.rounded_rectangle((trash - 12, 127, trash + 12, 138), radius=3, outline=ink, width=4)
    for offset in (-11, 0, 11):
        draw.line((trash + offset, 151, trash + offset, 184), fill=ink, width=3)
    draw.rectangle((print_icon - 20, 126, print_icon + 20, 152), outline=ink, width=4)
    draw.rounded_rectangle(
        (print_icon - 32, 145, print_icon + 32, 179),
        radius=6,
        outline=ink,
        width=5,
    )
    draw.rectangle((print_icon - 21, 168, print_icon + 21, 193), fill="white", outline=ink, width=4)
    draw.ellipse((print_icon + 16, 153, print_icon + 21, 158), fill=ink)

    result = ground_visual(image, "the button showing a trash can", image.size)
    assert result["status"] == "candidate", result
    x, y = result["candidate"]["x"], result["candidate"]["y"]
    assert trash - 65 < x < trash + 65 and 96 < y < 224, (x, y, trash)
