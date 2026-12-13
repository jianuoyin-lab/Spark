"""Render assets/spark.svg into high-DPI PNG and multi-size Windows ICO."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


def render_svg(svg_path: Path, size: int = 1024) -> Image.Image:
    renderer = QSvgRenderer(str(svg_path))
    if not renderer.isValid():
        raise ValueError(f"Invalid SVG: {svg_path}")
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    renderer.render(painter)
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return Image.open(BytesIO(bytes(buffer.data()))).convert("RGBA")


def build_spark_icon(assets_dir: Path | None = None) -> tuple[Path, Path]:
    assets = assets_dir or (Path(__file__).resolve().parents[1] / "assets")
    svg_path = assets / "spark.svg"
    png_path = assets / "spark.png"
    ico_path = assets / "spark.ico"

    master = render_svg(svg_path, 1024)
    master.save(png_path)

    ico_sizes = (256, 128, 64, 48, 32, 24, 16)
    frames = [master.resize((s, s), Image.Resampling.LANCZOS) for s in ico_sizes]
    frames[0].save(
        ico_path,
        format="ICO",
        sizes=[(s, s) for s in ico_sizes],
        append_images=frames[1:],
    )
    return png_path, ico_path


if __name__ == "__main__":
    png, ico = build_spark_icon()
    print(f"Generated {png} and {ico}")
