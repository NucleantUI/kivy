# Docstrings: img_skia.pyi.

from __future__ import annotations

__all__ = ('ImageLoaderSkia', )

from typing import TYPE_CHECKING

from kivy.core.image import ImageData, ImageLoader, ImageLoaderBase
from kivy.graphics.texture import Texture
from kivy.lib.skia import _skia
from kivy.logger import Logger

if TYPE_CHECKING:
    from typing import BinaryIO


class _Encoded:
    # What an ImageData of this loader holds in place of pixels: the encoded
    # image, which Skia draws into the texture.
    __slots__ = ('data', )

    def __init__(self, data: bytes) -> None:
        self.data: bytes = data

    def create_texture(self, imagedata: ImageData, mipmap: bool) -> Texture:
        # Called by ImageLoaderBase for the ImageData that holds this.
        data = self.data

        # A plain function: the texture's reload observers hold it (and
        # `data`) for as long as the texture lives.
        def fill(texture: Texture) -> None:
            _skia.draw_image(texture, data)

        # Filled when Kivy first binds it, and again after the graphics
        # context is reloaded, as a label's texture is.
        texture = Texture.create(
            size=imagedata.size, colorfmt='rgba', mipmap=mipmap,
            callback=fill)
        texture.add_reload_observer(fill)
        return texture


class ImageLoaderSkia(ImageLoaderBase):
    _provider_name: str = 'skia'

    @staticmethod
    def extensions() -> tuple[str, ...]:
        # GIF stays with the loaders that read every frame.
        return ('png', 'jpg', 'jpeg', 'jpe', 'webp', 'bmp', 'ico', 'wbmp')

    @staticmethod
    def can_load_memory() -> bool:
        return True

    @staticmethod
    def can_save(fmt: str, is_bytesio_like: bool = False) -> bool:
        return fmt in ('png', 'jpg', 'jpeg', 'webp')

    @staticmethod
    def save(filename: str | BinaryIO, width: int, height: int,
             pixelfmt: str, pixels: bytes, flipped: bool = False,
             imagefmt: str | None = None) -> bool:
        if pixelfmt not in ('rgb', 'rgba'):
            raise Exception('Skia saves rgb and rgba pixels only')
        encoded = _skia.encode_image(
            imagefmt or 'png', bytes(pixels), width, height,
            channels=len(pixelfmt), flipped=flipped)
        if callable(getattr(filename, 'write', None)):
            filename.write(encoded)
        else:
            with open(filename, 'wb') as fd:
                fd.write(encoded)
        return True

    def load(self, filename: str | BinaryIO) -> list[ImageData]:
        if self._inline:
            if callable(getattr(filename, 'seek', None)):
                filename.seek(0)
            data = filename.read()
            source = None
        else:
            with open(filename, 'rb') as fd:
                data = fd.read()
            source = filename
        size = _skia.image_size(data)
        if size is None:
            Logger.warning('Image: Unable to load image <%s>' % filename)
            raise Exception('Skia: Unable to load image')
        width, height = size
        if not self._inline:
            self.filename = filename

        if self.keep_data:
            # The caller wants the pixels held in memory (read_pixel).
            pixels = _skia.image_pixels(data, width, height)
            if pixels is None:
                raise Exception('Skia: Unable to decode image')
            return [ImageData(width, height, 'rgba', pixels, source=source)]
        return [ImageData(width, height, 'rgba', None, source=source,
                          source_image=_Encoded(data))]


ImageLoader.register(ImageLoaderSkia)
