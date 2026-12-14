from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw


def build_high_res_icon() -> Image.Image:
    """Render a 512x512 version of the tidybox badge for macOS and Windows app icons."""
    img = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([48, 80, 464, 432], radius=96, fill=(30, 41, 59, 255))
    draw.rounded_rectangle([112, 144, 272, 200], radius=32, fill=(16, 185, 129, 255))
    draw.rounded_rectangle([112, 240, 400, 368], radius=48, fill=(248, 250, 252, 255))
    return img


def main() -> None:
    out_dir = Path("build_assets")
    out_dir.mkdir(exist_ok=True)

    icon = build_high_res_icon()
    icon.save(
        out_dir / "icon.ico",
        format="ICO",
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    icon.save(out_dir / "icon.icns", format="ICNS")
    print(f"Generated icons in {out_dir.resolve()}")


if __name__ == "__main__":
    main()
