# Docstrings: text_skia.pyi.

from __future__ import annotations

__all__ = ('LabelSkia', )

from typing import TYPE_CHECKING

from kivy.core.image import ImageData
from kivy.core.text import LabelBase
from kivy.lib.skia import _skia

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import Any

    _Color = tuple[float, ...]
    _Run = tuple[str, float, float, _Color, _Color, _skia.Font]

# Kivy's font_hinting -> Skia's.
_HINTING: dict[str | None, int] = {None: 0, 'light': 1, 'normal': 2, 'mono': 3}


def _rgba(color: Sequence[float]) -> _Color:
    color = list(color) + [1.0] * (4 - len(color))
    return tuple(color[:4])


class LabelSkia(LabelBase):
    _provider_name: str = 'skia'

    _skia_fonts: dict[str, _skia.Font] = {}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._baseline_offset: int = 0
        self._runs: list[_Run] = []

    def _get_font_id(self) -> str:
        return '|'.join([str(self.options[x]) for x
            in ('font_size', 'font_name_r', 'bold', 'italic', 'underline',
                'strikethrough', 'font_hinting', 'font_blended',
                'outline_width')])

    def _font(self) -> _skia.Font:
        options = self.options
        key = self._get_font_id()
        font = LabelSkia._skia_fonts.get(key)
        if font is None:
            # Whole sizes, at least 1: what the SDL provider draws.
            font = LabelSkia._skia_fonts[key] = _skia.Font(
                options['font_name_r'],
                max(1, int(options['font_size'])),
                hinting=_HINTING.get(options['font_hinting'], 2),
                antialias=bool(options['font_blended']),
                underline=bool(options['underline']),
                strikethrough=bool(options['strikethrough']),
                outline_width=options['outline_width'] or 0)
        return font

    def get_extents(self, text: str) -> tuple[int, int]:
        width, height, ink_top, ink_bottom = _skia.text_extents(
            self._font(), text)
        if self.options['limit_render_to_text_bbox']:
            self._baseline_offset = ink_top
            return width, ink_bottom - ink_top
        return width, height

    def get_ascent(self) -> int:
        return _skia.font_metrics(self._font())[0]

    def get_descent(self) -> int:
        return -_skia.font_metrics(self._font())[1]

    def _render_begin(self) -> None:
        self._runs = []

    def _render_text(self, text: str, x: float, y: float) -> None:
        options = self.options
        if options['limit_render_to_text_bbox']:
            y -= self._baseline_offset
        self._runs.append((
            text, x, y, _rgba(options['color']),
            _rgba(options['outline_color'] or (0, 0, 0, 1)), self._font()))

    def _render_end(self) -> ImageData:
        runs, self._runs = self._runs, []
        if self.texture is not None:
            _skia.draw_text(self.texture, runs)
        # The text is in the texture already; a one pixel image is what
        # `_render_real` does not upload.
        return ImageData(1, 1, 'rgba', b'\x00\x00\x00\x00')


LabelBase.register_provider(LabelSkia)
