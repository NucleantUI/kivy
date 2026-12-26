# The skia text and image providers: what Skia draws into Kivy's textures on
# the Vulkan backend. Pixels are read back from the textures themselves, or
# from an Fbo the textures are drawn into the way a widget draws them.

from __future__ import annotations

import gc
import io
import struct
import zlib
from typing import TYPE_CHECKING

import pytest

from kivy.lib.skia import _skia

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path
    from typing import Any, Self

    from kivy.core.image import Image
    from kivy.core.text.text_skia import LabelSkia
    from kivy.core.window import WindowBase
    from kivy.graphics.texture import Texture

RED = (255, 0, 0)
GREEN = (0, 255, 0)
WHITE = (255, 255, 255)


@pytest.fixture(autouse=True)
def window() -> WindowBase:
    from kivy.base import EventLoop
    EventLoop.ensure_window()
    return EventLoop.window


def png(width: int, height: int, rgba: bytes) -> bytes:
    # A PNG of 8-bit rgba pixels, written by hand: what is decoded is then
    # known exactly.
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack('>I', len(data)) + body + struct.pack(
            '>I', zlib.crc32(body))

    rows = b''.join(
        b'\x00' + rgba[y * width * 4:(y + 1) * width * 4]
        for y in range(height))
    header = struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header)
            + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


class Pixels:
    # rgba bytes with their size; rows in the order they were read.

    def __init__(self, data: bytes, width: int, height: int) -> None:
        self.data: bytes = bytes(data)
        self.width: int = width
        self.height: int = height

    @classmethod
    def of(cls, texture: Texture) -> Self:
        # A texture's own rows, the first one Skia drew first.
        return cls(texture.pixels, texture.width, texture.height)

    def at(self, x: int, y: int) -> tuple[int, ...]:
        offset = (y * self.width + x) * 4
        return tuple(self.data[offset:offset + 4])

    def alpha(self, x: int, y: int) -> int:
        return self.data[(y * self.width + x) * 4 + 3]

    def inked(self) -> list[tuple[int, int]]:
        return [(x, y) for y in range(self.height)
                for x in range(self.width) if self.alpha(x, y)]

    def ink_rows(self) -> tuple[int, int] | None:
        rows = sorted({y for _, y in self.inked()})
        return (rows[0], rows[-1]) if rows else None

    def ink_columns(self) -> tuple[int, int] | None:
        columns = sorted({x for x, _ in self.inked()})
        return (columns[0], columns[-1]) if columns else None


def core_label(**options: Any) -> LabelSkia:
    from kivy.core.text import Label
    options.setdefault('font_size', 32)
    label = Label(**options)
    label.refresh()
    return label


def font_of(label: LabelSkia) -> _skia.Font:
    return label._font()


def shown(
        texture: Texture, background: Sequence[float] = (1, 1, 1, 1),
        offset: float = 0) -> Pixels:
    # The texture drawn the way a widget draws it, over `background`; rows
    # from the top of what is shown. With `offset` it is drawn that far
    # off the pixels, so each pixel shown is between the texture's.
    from kivy.graphics import ClearBuffers, ClearColor, Color, Fbo, Rectangle
    width, height = texture.size
    fbo = Fbo(size=(width, height))
    with fbo:
        ClearColor(*background)
        ClearBuffers()
        Color(1, 1, 1, 1)
        Rectangle(
            pos=(offset, offset), size=(width, height), texture=texture)
    fbo.draw()
    data = fbo.pixels
    row = width * 4
    rows = [data[y * row:(y + 1) * row] for y in range(height)]
    return Pixels(b''.join(reversed(rows)), width, height)


# -- providers

def test_skia_is_the_text_provider_and_the_first_image_loader() -> None:
    from kivy.core.image import ImageLoader
    from kivy.core.text import Label
    assert Label.__name__ == 'LabelSkia'
    assert ImageLoader.loaders[0].__name__ == 'ImageLoaderSkia'
    assert _skia.gpu_available()


# -- text

def test_text_is_drawn_into_the_labels_texture() -> None:
    label = core_label(text='Hello')
    pixels = Pixels.of(label.texture)
    width, height, ink_top, ink_bottom = _skia.text_extents(
        font_of(label), 'Hello')
    assert label.texture.size == (width, height)
    # Where Skia says the ink is, is where it is.
    assert pixels.ink_rows() == (ink_top, ink_bottom - 1)
    left, right = pixels.ink_columns()
    assert 0 <= left < 6 and width - 6 < right < width


def test_nothing_of_the_text_is_uploaded_by_kivy() -> None:
    label = core_label(text='Hello')
    label.texture.bind()
    label._render_begin()
    label._render_text('Hello', 0, 0)
    data = label._render_end()
    assert (data.width, data.height) == (1, 1)


def test_text_is_straight_alpha() -> None:
    # Half transparent red: every texel that has ink is fully red, its
    # coverage only in the alpha.
    label = core_label(text='Hello', color=(1, 0, 0, 0.5))
    pixels = Pixels.of(label.texture)
    inked = pixels.inked()
    assert len(inked) > 200
    assert {pixels.at(x, y)[:3] for x, y in inked} == {RED}
    assert max(pixels.alpha(x, y) for x, y in inked) in (127, 128)
    assert min(pixels.alpha(x, y) for x, y in inked) < 60


def test_antialiased_white_text_on_white_is_invisible() -> None:
    label = core_label(text='Hello, edges')
    pixels = shown(label.texture)
    values = set(pixels.data)
    assert min(values) >= 254, sorted(values)[:5]


def test_text_drawn_between_pixels_keeps_its_color_to_the_edge() -> None:
    # Sampled between its texels, the ink is mixed with the texels beside
    # it: they hold the text's color at no alpha, not black.
    label = core_label(text='Hello, edges')
    pixels = shown(label.texture, offset=0.5)
    values = set(pixels.data)
    assert min(values) >= 254, sorted(values)[:5]


def test_each_run_has_its_own_color_around_its_ink() -> None:
    from kivy.core.text.markup import MarkupLabel
    label = MarkupLabel(
        text='[color=ff0000]MMM[/color][color=00ff00]MMM[/color]',
        font_size=32)
    label.refresh()
    middle = label.texture.width // 2
    # Red text over red is not seen, nor green over green.
    for color, columns in (
            ((1, 0, 0, 1), range(0, middle - 2)),
            ((0, 1, 0, 1), range(middle + 2, label.texture.width - 1))):
        pixels = shown(label.texture, background=color, offset=0.5)
        expected = tuple(int(value * 255) for value in color)
        seen = {pixels.at(x, y) for x in columns
                for y in range(pixels.height - 1)}
        assert all(
            abs(a - b) <= 1 for pixel in seen
            for a, b in zip(pixel, expected)), sorted(seen)[:5]


def test_an_outlined_run_has_the_outlines_color_around_it() -> None:
    label = core_label(
        text='Hi', color=(1, 0, 0, 1), outline_width=2,
        outline_color=(0, 1, 0))
    pixels = Pixels.of(label.texture)
    empty = {pixels.at(x, y) for y in range(pixels.height)
             for x in range(pixels.width) if not pixels.alpha(x, y)}
    assert empty == {(0, 255, 0, 0)}


def test_text_on_a_dark_background_has_no_dark_fringe() -> None:
    # Blended as Kivy blends, an edge texel is the background moved toward
    # the text's color, never below either.
    label = core_label(text='Hello', color=(1, 0.5, 0.25, 1))
    pixels = shown(label.texture, background=(0.5, 0.25, 0.125, 1))
    for y in range(pixels.height):
        for x in range(pixels.width):
            r, g, b, _ = pixels.at(x, y)
            assert 126 <= r <= 255 and 62 <= g <= 129 and 30 <= b <= 65, (
                x, y, (r, g, b))


def test_the_first_row_of_the_text_is_shown_on_top() -> None:
    label = core_label(text='L')
    own = Pixels.of(label.texture)
    seen = shown(label.texture, background=(0, 0, 0, 0))
    assert own.ink_rows() == seen.ink_rows()
    # An L's foot is at its bottom.
    top, bottom = seen.ink_rows()

    def ink_in(row: int) -> int:
        return sum(1 for x in range(seen.width) if seen.alpha(x, row))

    assert ink_in(bottom - 1) > 2 * ink_in(top + 1)


def test_tight_extents_leave_no_empty_rows() -> None:
    label = core_label(text='acemnorsuvwxz', limit_render_to_text_bbox=True)
    pixels = Pixels.of(label.texture)
    _, line_height, ink_top, ink_bottom = _skia.text_extents(
        font_of(label), 'acemnorsuvwxz')
    assert label.texture.height == ink_bottom - ink_top < line_height
    assert pixels.ink_rows() == (0, label.texture.height - 1)


def test_an_outline_grows_the_text_and_is_drawn_around_it() -> None:
    plain = core_label(text='Hi', color=(1, 0, 0, 1))
    outlined = core_label(
        text='Hi', color=(1, 0, 0, 1), outline_width=3,
        outline_color=(0, 1, 0))
    assert outlined.texture.width == plain.texture.width + 6
    assert outlined.texture.height == plain.texture.height + 6
    pixels = Pixels.of(outlined.texture)
    colors = {pixels.at(x, y)[:3] for x, y in pixels.inked()
              if pixels.alpha(x, y) == 255}
    assert RED in colors and GREEN in colors
    # The outline is the outermost ink of every row that has any.
    for y in range(*pixels.ink_rows()):
        row = [x for x in range(pixels.width) if pixels.alpha(x, y) == 255]
        if row:
            assert pixels.at(row[0], y)[:3] == GREEN
            assert pixels.at(row[-1], y)[:3] == GREEN


def test_underline_and_strikethrough_are_whole_rows() -> None:
    def full_rows(label: LabelSkia) -> list[int]:
        pixels = Pixels.of(label.texture)
        return [y for y in range(pixels.height)
                if all(pixels.alpha(x, y) == 255
                       for x in range(pixels.width))]

    assert full_rows(core_label(text='abc')) == []
    ascent = core_label(text='abc').get_ascent()
    under = full_rows(core_label(text='abc', underline=True))
    assert under and min(under) >= ascent
    struck = full_rows(core_label(text='abc', strikethrough=True))
    assert struck and max(struck) < ascent


def test_an_aliased_font_has_no_partial_coverage() -> None:
    label = core_label(text='Hello', font_blended=False)
    pixels = Pixels.of(label.texture)
    assert {pixels.alpha(x, y) for x, y in pixels.inked()} == {255}


def test_markup_runs_keep_their_colors_and_places() -> None:
    from kivy.core.text.markup import MarkupLabel
    label = MarkupLabel(
        text='[color=ff0000]MMM[/color][color=00ff00]MMM[/color]',
        font_size=32)
    label.refresh()
    pixels = Pixels.of(label.texture)
    middle = pixels.width // 2
    left = {pixels.at(x, y)[:3] for x, y in pixels.inked() if x < middle - 2}
    right = {pixels.at(x, y)[:3] for x, y in pixels.inked() if x > middle + 2}
    assert left == {RED}
    assert right == {GREEN}


def test_changed_text_is_drawn_into_the_same_texture() -> None:
    label = core_label(text='III', text_size=(200, 60))
    texture = label.texture
    before = Pixels.of(texture).inked()
    label.text = 'MMMMMM'
    label.refresh()
    assert label.texture is texture
    after = Pixels.of(texture).inked()
    assert len(after) > 2 * len(before)
    label.text = ''
    label.refresh()
    label.texture.bind()


def test_a_mipmapped_label_is_drawn_like_a_plain_one() -> None:
    # With mipmaps Kivy gives a part of a texture whose size is a power of
    # two: the text is drawn at that part's place.
    from kivy.graphics.texture import TextureRegion
    plain = core_label(text='Hello')
    label = core_label(text='Hello', mipmap=True)
    assert label.texture.mipmap
    assert isinstance(label.texture, TextureRegion)
    assert label.texture.size == plain.texture.size
    assert shown(label.texture).data == shown(plain.texture).data


def test_a_label_widget_shows_its_text() -> None:
    from kivy.uix.label import Label
    label = Label(text='Hello', font_size=32, color=(1, 0, 0, 1))
    label.texture_update()
    pixels = Pixels.of(label.texture)
    inked = pixels.inked()
    assert len(inked) > 200
    assert {pixels.at(x, y)[:3] for x, y in inked} == {RED}


def test_textures_skia_drew_into_are_released() -> None:
    # Each label's image is let go with what Skia holds on it.
    for index in range(40):
        label = core_label(text='label {}'.format(index))
        label.texture.bind()
    del label
    gc.collect()
    from kivy.graphics.context import get_context
    get_context().flush()
    assert len(Pixels.of(core_label(text='after').texture).inked()) > 100


# -- images

# Two rows of four: red, green, blue, half transparent white; then black.
PICTURE = bytes(
    [255, 0, 0, 255, 0, 255, 0, 255, 0, 0, 255, 255, 255, 255, 255, 128]
    + [0, 0, 0, 255] * 4)


def core_image(data: bytes, ext: str = 'png', **options: bool) -> Image:
    from kivy.core.image import Image
    return Image(io.BytesIO(data), ext=ext, nocache=True, **options)


def test_an_image_arrives_in_its_texture_unchanged() -> None:
    image = core_image(png(4, 2, PICTURE))
    assert type(image.image).__name__ == 'ImageLoaderSkia'
    assert image.size == (4, 2)
    # Its pixels were never in Python.
    assert image.image._data[0].data is None
    # Straight alpha, to the bit: the half transparent white stays white.
    assert bytes(image.texture.pixels) == PICTURE


def test_an_image_is_shown_upright() -> None:
    image = core_image(png(4, 2, PICTURE))
    seen = shown(image.texture, background=(0, 0, 0, 1))
    assert [seen.at(x, 0)[:3] for x in range(3)] == [RED, GREEN, (0, 0, 255)]
    assert seen.at(0, 1)[:3] == (0, 0, 0)


def test_a_half_transparent_white_image_over_white_is_white() -> None:
    image = core_image(png(4, 2, PICTURE))
    seen = shown(image.texture)
    assert seen.at(3, 0)[:3] == WHITE


def test_an_image_from_a_file(tmp_path: Path) -> None:
    from kivy.core.image import Image
    path = tmp_path / 'picture.png'
    path.write_bytes(png(4, 2, PICTURE))
    image = Image(str(path), nocache=True)
    assert type(image.image).__name__ == 'ImageLoaderSkia'
    assert bytes(image.texture.pixels) == PICTURE


def test_keep_data_holds_the_pixels() -> None:
    image = core_image(png(4, 2, PICTURE), keep_data=True)
    assert image.image._data[0].data == PICTURE
    assert image.read_pixel(0, 0) == [1.0, 0.0, 0.0, 1.0]
    assert bytes(image.texture.pixels) == PICTURE


# Eight blue pixels: a second frame.
SECOND = bytes([0, 0, 255, 255] * 8)


def zip_of(tmp_path: Path, frames: Sequence[tuple[str, bytes]]) -> str:
    import zipfile
    path = tmp_path / 'sequence.zip'
    with zipfile.ZipFile(path, 'w') as archive:
        for name, data in frames:
            archive.writestr(name, data)
    return str(path)


def test_each_frame_of_a_zip_sequence_is_drawn(tmp_path: Path) -> None:
    from kivy.core.image import ImageLoader
    path = zip_of(tmp_path, [
        ('0.png', png(4, 2, PICTURE)), ('1.png', png(4, 2, SECOND))])
    textures = ImageLoader.load(path, nocache=True).textures
    assert len(textures) == 2
    assert bytes(textures[0].pixels) == PICTURE
    assert bytes(textures[1].pixels) == SECOND


def test_a_corrupt_frame_read_ahead_shows_the_frame_before_it(
        tmp_path: Path) -> None:
    # Read ahead (as the Loader does), a frame that cannot be decoded gets
    # a copy of the frame before it; letting go of that frame's data once
    # its texture is made must not leave the copy without an image.
    from kivy.core.image import ImageLoader
    path = zip_of(tmp_path, [
        ('0.png', png(4, 2, PICTURE)), ('1.png', b'not a png'),
        ('2.png', png(4, 2, SECOND))])
    image = ImageLoader.load(path, nocache=True, keep_data=False, _lazy=False)
    assert image._data[1] is not image._data[0]
    textures = image.textures
    assert [bytes(texture.pixels) for texture in textures] == [
        PICTURE, PICTURE, SECOND]
    assert textures[1] is not textures[0]
    assert all(data.source_image is None for data in image._data)


def test_a_loader_of_another_kind_makes_the_texture_of_a_skia_frame() -> None:
    # A sequence whose first frame another loader read still gets the
    # frames Skia reads.
    from kivy.core.image import ImageData, ImageLoaderBase

    class Other(ImageLoaderBase):
        def load(self, filename: str) -> list[ImageData]:
            return [ImageData(4, 2, 'rgba', PICTURE)]

    frame = core_image(png(4, 2, SECOND)).image._data[0]
    assert frame.data is None

    def the_frame() -> ImageData:
        return frame

    texture = Other('sequence.other', nocache=True)._get_texture(
        1, the_frame)
    assert bytes(texture.pixels) == SECOND


@pytest.mark.parametrize('fmt', ['jpg', 'webp'])
def test_lossy_formats_are_decoded(fmt: str) -> None:
    # A red left half and a blue right half survive either codec.
    width, height = 32, 16
    rgba = b''.join(
        bytes([255, 0, 0, 255] if x < width // 2 else [0, 0, 255, 255])
        for _ in range(height) for x in range(width))
    encoded = _skia.encode_image(fmt, rgba, width, height, quality=95)
    image = core_image(encoded, ext=fmt)
    assert image.size == (width, height)
    pixels = Pixels.of(image.texture)
    r, g, b, a = pixels.at(4, 8)
    assert r > 230 and g < 30 and b < 30 and a == 255
    r, g, b, a = pixels.at(width - 4, 8)
    assert r < 30 and g < 30 and b > 230 and a == 255


def test_what_is_not_an_image_is_refused() -> None:
    assert _skia.image_size(b'not an image at all') is None
    from kivy.graphics.texture import Texture
    texture = Texture.create(size=(4, 4), colorfmt='rgba')
    texture.bind()
    with pytest.raises(_skia.SkiaError):
        _skia.draw_image(texture, b'not an image at all')


def test_a_mipmapped_image_has_its_smaller_levels() -> None:
    from kivy.graphics import ClearBuffers, ClearColor, Color, Fbo, Rectangle
    # One pixel black and white checks: only a smaller level is gray.
    size = 64
    rgba = b''.join(
        bytes([255, 255, 255, 255] if (x + y) % 2 else [0, 0, 0, 255])
        for y in range(size) for x in range(size))
    image = core_image(png(size, size, rgba), mipmap=True)
    texture = image.texture
    assert texture.mipmap
    fbo = Fbo(size=(8, 8))
    with fbo:
        ClearColor(1, 0, 0, 1)
        ClearBuffers()
        Color(1, 1, 1, 1)
        Rectangle(pos=(0, 0), size=(8, 8), texture=texture)
    fbo.draw()
    values = set(fbo.pixels[0::4])
    assert all(100 < value < 156 for value in values), sorted(values)


def test_a_mipmapped_image_of_any_size_is_whole() -> None:
    from kivy.graphics.texture import TextureRegion
    # Five by three: no power of two, so a part of a texture that is.
    # Every pixel its own color, all opaque: shown, they are as they were.
    rgba = bytes(value for index in range(15)
                 for value in (index * 16, 255 - index * 16, index * 5, 255))
    image = core_image(png(5, 3, rgba), mipmap=True)
    assert isinstance(image.texture, TextureRegion)
    assert image.texture.size == (5, 3)
    assert shown(image.texture, background=(0, 0, 0, 1)).data == rgba


def test_images_are_saved_and_read_back(tmp_path: Path) -> None:
    from kivy.core.image import Image
    image = core_image(png(4, 2, PICTURE))
    path = tmp_path / 'saved.png'
    assert image.save(str(path))
    assert path.read_bytes().startswith(b'\x89PNG')
    assert bytes(Image(str(path), nocache=True).texture.pixels) == PICTURE

    stream = io.BytesIO()
    assert image.save(stream, fmt='png')
    assert bytes(core_image(stream.getvalue()).texture.pixels) == PICTURE

    for name, magic in (('saved.jpg', b'\xff\xd8'), ('saved.webp', b'RIFF')):
        path = tmp_path / name
        assert image.save(str(path))
        assert path.read_bytes().startswith(magic)
        assert Image(str(path), nocache=True).size == (4, 2)


def test_a_flipped_save_starts_with_the_last_row() -> None:
    flipped = _skia.encode_image('png', PICTURE, 4, 2, flipped=True)
    pixels = _skia.image_pixels(flipped, 4, 2)
    assert pixels[:16] == PICTURE[16:] and pixels[16:] == PICTURE[:16]
    rgb = bytes(PICTURE[i] for i in range(len(PICTURE)) if i % 4 != 3)
    opaque = _skia.image_pixels(
        _skia.encode_image('png', rgb, 4, 2, channels=3), 4, 2)
    assert opaque[:12] == bytes([255, 0, 0, 255, 0, 255, 0, 255,
                                 0, 0, 255, 255])
    assert opaque[15] == 255
