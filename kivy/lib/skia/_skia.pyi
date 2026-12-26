"""
Skia, for the ``skia`` text and image providers
===============================================

Text measured and drawn, and images decoded and drawn, by Skia (Ganesh on
Vulkan) straight into the Vulkan image behind a Kivy texture. Vulkan only:
Skia shares the Vulkan backend's device, and there is no drawing without it.

What is drawn is the texture's pixel rows, first row at the top, which is the
order Kivy's image data comes in: a texture flipped with
``Texture.flip_vertical()`` shows it upright. Pixels are written as straight
alpha, the way Kivy blends textures.

Main thread only.
"""

from collections.abc import Sequence

from kivy.graphics.texture import Texture


class SkiaError(Exception):
    """A call into Skia failed; the message says why."""


class Font:
    """A font file at a size, with how its text is drawn.

    :Parameters:
        `path`: str or bytes
            The font file.
        `size`: float
            In pixels.
        `hinting`: int
            0 none, 1 slight, 2 normal, 3 full.
        `antialias`: bool
        `underline`, `strikethrough`: bool
        `outline_width`: float
            An outline grows what is measured and drawn by its width on
            every side.
    """

    def __init__(
        self,
        path: str | bytes,
        size: float,
        hinting: int = 2,
        antialias: bool = True,
        underline: bool = False,
        strikethrough: bool = False,
        outline_width: float = 0,
    ) -> None: ...


def gpu_available() -> bool:
    """True when Skia has a context on the Vulkan backend's device. It is
    made the first time it is needed, so this is False before the backend
    is up."""


def text_extents(font: Font, text: str | bytes) -> tuple[int, int, int, int]:
    """``(width, height, ink_top, ink_bottom)`` of one line of `text`.

    `width` is the advance and `height` the line's height (ascent plus
    descent). `ink_top` and `ink_bottom` are the first row and one past the
    last row that hold ink, from the top of that line box; they are equal
    when nothing is drawn."""


def font_metrics(font: Font) -> tuple[int, int]:
    """``(ascent, descent)`` in whole pixels, both positive."""


def draw_text(
    texture: Texture,
    runs: list[tuple[str | bytes, float, float, Sequence[float],
                     Sequence[float], Font]],
) -> bool:
    """Clears `texture` and draws `runs` into it.

    A run is ``(text, x, y, color, outline_color, font)``: `x`, `y` is the
    top left of its line box and the colors are rgba, straight alpha. The
    texels of a run's box that its ink leaves empty hold the run's color
    (its outline's, when it has one) at alpha 0, so the text keeps its color
    to the edge when the texture is sampled between its texels. A
    texture with no storage yet gets it, and one with mipmaps has them made
    from what was drawn. A region of a texture (what Kivy gives for mipmaps
    at a size that is no power of two) is drawn at its place in the texture
    it is a part of, which is cleared as a whole.

    False, with nothing drawn, when the texture has no name yet (it was
    never bound). Raises :class:`SkiaError`."""


def image_size(data: bytes) -> tuple[int, int] | None:
    """The size of the encoded image `data` as it is shown, or None when
    Skia cannot decode it."""


def draw_image(texture: Texture, data: bytes) -> bool:
    """Clears `texture` and writes the decoded image at its top left;
    regions, mipmaps and the result as for :func:`draw_text`.

    Raises :class:`SkiaError`."""


def image_pixels(data: bytes, width: int, height: int) -> bytes | None:
    """The decoded image as rgba bytes, straight alpha, first row first.
    `width` and `height` are those of :func:`image_size`. None when it
    cannot be decoded."""


def encode_image(
    fmt: str | bytes, pixels: bytes, width: int, height: int,
    channels: int = 4, flipped: bool = False, quality: int = 90,
) -> bytes:
    """`pixels` encoded as `fmt`: ``'png'``, ``'jpg'`` / ``'jpeg'`` or
    ``'webp'``.

    The pixels are `channels` bytes each, 3 (rgb) or 4 (rgba, straight
    alpha), first row first; with `flipped` the last row is the image's
    first. `quality` is 0-100, for the lossy formats.

    Raises :class:`SkiaError`."""
