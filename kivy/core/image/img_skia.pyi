"""
Skia image loader
=================

Images decoded by Skia (:mod:`kivy.lib.skia._skia`): png, jpeg, webp, bmp,
ico and wbmp. Skia writes the image straight into the Vulkan image behind
the texture when Kivy first binds it, and again whenever the graphics
context reloads; Kivy's canvas then draws the texture as any other. Only the
file's bytes go through Python, never the decoded pixels.

Vulkan only: it draws through the Vulkan backend and has no other way.

With ``keep_data`` the caller asks for the pixels to be held in memory (as
``read_pixel`` needs); they are then decoded into bytes, which Kivy uploads.

Saves png, jpg and webp.
"""

from typing import BinaryIO

from kivy.core.image import ImageData, ImageLoaderBase


class ImageLoaderSkia(ImageLoaderBase):
    """The ``skia`` image loader."""

    @staticmethod
    def extensions() -> tuple[str, ...]: ...

    @staticmethod
    def can_load_memory() -> bool: ...

    @staticmethod
    def can_save(fmt: str, is_bytesio_like: bool = False) -> bool: ...

    @staticmethod
    def save(
        filename: str | BinaryIO,
        width: int,
        height: int,
        pixelfmt: str,
        pixels: bytes,
        flipped: bool = False,
        imagefmt: str | None = None,
    ) -> bool:
        """Encodes rgb or rgba `pixels` as `imagefmt` and writes them to
        the file named `filename`, or to it when it is a file object."""

    def load(self, filename: str | BinaryIO) -> list[ImageData]:
        """Reads the image's size. Its pixels are not decoded here: the
        ImageData holds the encoded image, and makes the texture Skia draws
        it into when :class:`~kivy.core.image.ImageLoaderBase` asks for one
        (also for each frame of a zip sequence). With ``keep_data`` the
        ImageData holds decoded pixels as any other loader's."""
