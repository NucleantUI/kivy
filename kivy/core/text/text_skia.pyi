"""
Skia text provider
==================

Text measured and drawn by Skia (:mod:`kivy.lib.skia._skia`), on the GPU,
straight into the Vulkan image behind the label's texture. Kivy's canvas then
draws that texture as any other; no pixel goes through Python.

Vulkan only: it draws through the Vulkan backend and has no other way.

Laid out as the SDL3 provider lays text out: each run's line box starts at
its (x, y), an outline grows it by its width on every side, and font sizes
are whole pixels.

Not in this version: kerning and shaping (``font_kerning``,
``font_direction``, ``font_script_name``), fallback fonts and color emoji.
"""

from kivy.core.image import ImageData
from kivy.core.text import LabelBase


class LabelSkia(LabelBase):
    """The ``skia`` text provider."""

    def get_extents(self, text: str) -> tuple[int, int]:
        """The advance and the line height of `text`; with
        ``limit_render_to_text_bbox``, the advance and the height of its
        ink."""

    def get_ascent(self) -> int: ...

    def get_descent(self) -> int:
        """Negative below the baseline, as the SDL3 provider gives it."""

    def _render_end(self) -> ImageData:
        """Has Skia draw the collected runs into the label's texture, and
        returns a one pixel image, which Kivy does not upload."""
