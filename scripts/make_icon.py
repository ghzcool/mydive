"""Generate assets/mydive.ico (MyDive logo) with Pillow."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def make_icon(path: Path) -> None:
    size = 256
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    # Soft outer ring + colored circle
    draw.ellipse((8, 8, size - 9, size - 9), fill=(26, 54, 93, 255))
    draw.ellipse((22, 22, size - 23, size - 23), fill=(74, 144, 217, 255))
    # Subtle highlight
    draw.ellipse((54, 42, size - 55, 128), fill=(120, 178, 238, 120))
    try:
        font = ImageFont.truetype("arialbd.ttf", 140)
    except OSError:
        font = ImageFont.load_default()
    draw.text((size // 2, size // 2 - 4), "M", font=font, fill=(255, 255, 255, 255), anchor="mm")
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    target = root / "assets" / "mydive.ico"
    make_icon(target)
    print(f"Wrote {target}")
