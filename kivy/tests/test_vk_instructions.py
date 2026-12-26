# kivy.graphics.vk_instructions: shaders given as SPIR-V, the canvas that
# draws into an image of its own, and the post shaders of that canvas.
#
# Everything is drawn into an Fbo of Kivy's, the way a widget's canvas is
# drawn into the window, and the pixels are read back: from the Fbo (rows
# from the bottom, as Kivy counts them) and from the images of the canvases
# (rows from the top).
#
# The shaders are in vk_shaders/, as SPIR-V assembly with the GLSL they were
# compiled from on top. Their interface is the one PySpirv gives its .spv
# files.
#
# Run with KIVY_WINDOW=vulkan KIVY_GL_BACKEND=vulkan. To keep the native
# window off the screen: KCFG_GRAPHICS_WINDOW_STATE=hidden.

from __future__ import annotations

from array import array
from functools import lru_cache
import gc
import os
import struct
from typing import TYPE_CHECKING, ClassVar
from weakref import ref

import pytest

from kivy.event import EventDispatcher
from kivy.graphics import (
    Callback, ClearBuffers, ClearColor, Color, Fbo, PopMatrix, PushMatrix,
    Rectangle, ScissorPop, ScissorPush, StencilPop, StencilPush,
    StencilUnUse, StencilUse, Translate)
from kivy.graphics.texture import Texture
from kivy.graphics.vk_instructions import (
    ShaderBuffer, ShaderInput, VkCanvas, VkDraw, VkImage,
    VkInstructionGroup, VkMesh, VkRenderContext, VkShader, spirv_assemble)
from kivy.properties import ListProperty, NumericProperty

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from kivy.core.window import WindowBase
    from kivy.graphics.instructions import Canvas, Instruction

    Pixel = tuple[int, ...]
    Rgba = tuple[float, float, float, float]

SHADERS: str = os.path.join(os.path.dirname(__file__), 'vk_shaders')

BLACK: Pixel = (0, 0, 0, 255)
RED: Pixel = (255, 0, 0, 255)
GREEN: Pixel = (0, 255, 0, 255)
BLUE: Pixel = (0, 0, 255, 255)
NOTHING: Pixel = (0, 0, 0, 0)


@pytest.fixture(autouse=True)
def window() -> WindowBase:
    from kivy.base import EventLoop
    EventLoop.ensure_window()
    return EventLoop.window


@lru_cache(maxsize=None)
def spirv(name: str) -> bytes:
    with open(os.path.join(SHADERS, name + '.spvasm')) as stream:
        return spirv_assemble(stream.read())


def make_fbo(width: int, height: int, **kwargs: bool) -> Fbo:
    fbo = Fbo(size=(width, height), **kwargs)
    with fbo:
        ClearColor(0, 0, 0, 1)
        ClearBuffers()
    return fbo


def at(fbo: Fbo, x: int, y: int) -> Pixel:
    # A pixel of the Fbo, y counted from the bottom as Kivy does.
    fbo.draw()
    start = (y * fbo.size[0] + x) * 4
    return tuple(fbo.pixels[start:start + 4])


def image_at(image: VkImage, x: int, y: int) -> Pixel:
    # A pixel of a VkImage, y counted from the top.
    start = (y * image.width + x) * 4
    return tuple(image.pixels[start:start + 4])


def near(got: Sequence[int], want: Sequence[int], slack: int = 2) -> bool:
    return len(got) == len(want) and all(
        abs(a - b) <= slack for a, b in zip(got, want))


def red_and_green(canvas: Canvas) -> None:
    # Red at the bottom left and green at the top right of 64 x 64.
    with canvas:
        Color(1, 0, 0, 1)
        Rectangle(pos=(0, 0), size=(32, 32))
        Color(0, 1, 0, 1)
        Rectangle(pos=(32, 32), size=(32, 32))


def counting(calls: list[int]) -> Callable[[Instruction], None]:
    # What a Callback of Kivy's calls: notes that it was drawn.
    def count(instruction: Instruction) -> None:
        calls.append(1)
    return count


class Tint:
    # The input of tint.spvasm: struct Tint { vec4 color; float amount; }.
    # Not a subclass of ShaderInput: having its two functions is enough.

    PACKED: ClassVar[struct.Struct] = struct.Struct('<4f f')

    def __init__(
            self, color: Rgba = (1., 1., 1., 1.), amount: float = 1.) -> None:
        self.color: Rgba = color
        self.amount: float = amount
        self.buffers: list[ShaderBuffer] = []
        self.lengths: list[int] = []

    def packed_size(self) -> int:
        return self.PACKED.size

    def pack(self, buffer: ShaderBuffer) -> None:
        # What it was handed is kept, for the tests to look at.
        self.buffers.append(buffer)
        self.lengths.append(len(buffer))
        buffer.pack(self.PACKED, *self.color, self.amount)


class Floats(ShaderInput):
    # The input of args.spvasm: float data[], as many as it has, with a
    # format that is made when they are set.

    def __init__(self, *values: float) -> None:
        self.values: tuple[float, ...] = ()
        self.packed: struct.Struct = struct.Struct('<0f')
        self.set(*values)

    def set(self, *values: float) -> None:
        self.values = values
        self.packed = struct.Struct('<{}f'.format(len(values)))

    def packed_size(self) -> int:
        return self.packed.size

    def pack(self, buffer: ShaderBuffer) -> None:
        buffer.pack(self.packed, *self.values)


class Stream(ShaderInput):
    # The same list of floats from an object that cannot say its size
    # ahead: the buffer becomes as long as what is packed.

    def __init__(self, *values: float) -> None:
        self.values: list[float] = list(values)
        self.buffers: list[ShaderBuffer] = []
        self.capacities: list[int] = []

    def packed_size(self) -> None:
        return None

    def pack(self, buffer: ShaderBuffer) -> None:
        self.buffers.append(buffer)
        buffer.pack_floats(self.values)
        self.capacities.append(buffer.capacity)


class Mixed(ShaderInput):
    # The input of mixed.spvasm. Its format names the kind of each value:
    # a float3 and a float, an int, a uint, a bool (4 bytes), 4 bytes the
    # shader skips, an int2, 8 bytes that end the structure. Then a list,
    # as long as it is.

    HEAD: ClassVar[struct.Struct] = struct.Struct('<3f f i I I 4x 2i 8x')

    def __init__(
            self, tint: tuple[float, float, float], blend: float,
            steps: int, mask: int, on: bool, shift: tuple[int, int],
            levels: list[float]) -> None:
        self.tint: tuple[float, float, float] = tint
        self.blend: float = blend
        self.steps: int = steps
        self.mask: int = mask
        self.on: bool = on
        self.shift: tuple[int, int] = shift
        self.levels: list[float] = levels
        self.buffer: ShaderBuffer | None = None

    def packed_size(self) -> None:
        return None

    def pack(self, buffer: ShaderBuffer) -> None:
        self.buffer = buffer
        buffer.pack(
            self.HEAD, *self.tint, self.blend, self.steps, self.mask,
            self.on, *self.shift)
        buffer.pack_floats(self.levels)


class Light:
    # One element of the input of lights.spvasm: struct Light { vec3
    # position; float power; vec4 color; }. A value inside an input: it
    # packs itself where the buffer is at.

    PACKED: ClassVar[struct.Struct] = struct.Struct('<3f f 4f')

    def __init__(self, x: float, power: float, colour: Rgba) -> None:
        self.x: float = x
        self.power: float = power
        self.colour: Rgba = colour

    def pack(self, buffer: ShaderBuffer) -> None:
        buffer.pack(self.PACKED, self.x, 0., 0., self.power, *self.colour)


class Lights(ShaderInput):
    # The input of lights.spvasm: Light value[], as many as it has.

    def __init__(self, *lights: Light) -> None:
        self.lights: list[Light] = list(lights)
        self.buffer: ShaderBuffer | None = None

    def packed_size(self) -> None:
        return None

    def pack(self, buffer: ShaderBuffer) -> None:
        self.buffer = buffer
        for light in self.lights:
            light.pack(buffer)


class Shade(EventDispatcher, ShaderInput):
    # The input of tint.spvasm with its values in properties of Kivy's:
    # the shader binds to them, and nobody tells it of a change.

    PACKED: ClassVar[struct.Struct] = struct.Struct('<4f f')

    color: ListProperty = ListProperty([1., 1., 1., 1.])
    amount: NumericProperty = NumericProperty(1.)

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.packs: int = 0

    def packed_size(self) -> int:
        return self.PACKED.size

    def pack(self, buffer: ShaderBuffer) -> None:
        self.packs += 1
        buffer.pack(self.PACKED, *self.color, self.amount)


class Lamp(EventDispatcher):
    # A Light with properties: a value inside an input that says itself
    # when it changed.

    PACKED: ClassVar[struct.Struct] = struct.Struct('<3f f 4f')

    x: NumericProperty = NumericProperty(0.)
    power: NumericProperty = NumericProperty(1.)
    colour: ListProperty = ListProperty([1., 1., 1., 1.])

    def pack(self, buffer: ShaderBuffer) -> None:
        buffer.pack(self.PACKED, self.x, 0., 0., self.power, *self.colour)


class Lamps(EventDispatcher):
    # The input of lights.spvasm, its list a property too. Not a subclass
    # of ShaderInput: an EventDispatcher with the two functions.

    lamps: ListProperty = ListProperty()

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.packs: int = 0

    def packed_size(self) -> None:
        return None

    def pack(self, buffer: ShaderBuffer) -> None:
        self.packs += 1
        for lamp in self.lamps:
            lamp.pack(buffer)


class Push(EventDispatcher):
    # The push constants of fragment.spvasm: time: float, 4 bytes the
    # shader skips, resolution: vec2, mouse: vec2.

    PACKED: ClassVar[struct.Struct] = struct.Struct('<f 4x 2f 2f')

    height: NumericProperty = NumericProperty(0.)

    def packed_size(self) -> int:
        return self.PACKED.size

    def pack(self, buffer: ShaderBuffer) -> None:
        buffer.pack(self.PACKED, 0., 0., self.height, 0., 0.)


class Appends(ShaderInput):
    # What an input cannot do: add to the buffer.

    def packed_size(self) -> int:
        return 20

    def pack(self, buffer: ShaderBuffer) -> None:
        buffer += struct.pack('<4ff', 1., 1., 1., 1., 1.)


class Resizes(ShaderInput):
    # Nor this: say a size, then give the buffer another.

    def packed_size(self) -> int:
        return 20

    def pack(self, buffer: ShaderBuffer) -> None:
        buffer.resize(24)


# SPIR-V


def test_assembly_becomes_spirv() -> None:
    data = spirv('swap')
    assert struct.unpack_from('<I', data)[0] == 0x07230203
    assert len(data) % 4 == 0


def test_assembly_that_is_wrong_is_an_error() -> None:
    with pytest.raises(ValueError):
        spirv_assemble('OpNothingOfTheKind')


def test_a_shader_is_read_out_of_its_spirv() -> None:
    shader = VkShader(spirv('tint'))
    assert shader.kind == 'compute'
    assert shader.local_size == (8, 8, 1)
    by_name = {resource['name']: resource for resource in shader.resources}
    assert by_name['uOutput']['kind'] == 'storage_image'
    assert by_name['uOutput']['binding'] == 0
    assert by_name['uContent']['kind'] == 'sampler'
    assert by_name['uContent']['binding'] == 2

    block = by_name['u']
    assert (block['kind'], block['type_name']) == ('uniform_block', 'Uniforms')
    assert (block['set'], block['binding'], block['size']) == (0, 1, 48)
    assert [(member['name'], member['offset'], member['rows'])
            for member in block['members']] == [
        ('timeInfo', 0, 4), ('res', 16, 4), ('mouseInfo', 32, 4)]

    block = by_name['uInput']
    assert block['kind'] == 'storage_block'
    assert block['binding'] == 3
    assert [(member['name'], member['offset'], member['base'], member['rows'])
            for member in block['members']] == [
        ('value.color', 0, 'float', 4), ('value.amount', 16, 'float', 1)]
    # The block the input goes into is found by the name PySpirv gives it.
    assert shader.input_block is block


def test_the_stages_of_a_shader_can_come_from_one_module_or_several() -> None:
    one = VkShader(spirv('graphics'))
    assert one.kind == 'graphics'
    assert [r['name'] for r in one.resources] == ['u']

    two = VkShader(spirv('mesh_vert'), (spirv('mesh_frag'), 'main'))
    assert two.kind == 'graphics'
    inputs = {r['name']: r['location'] for r in two.resources
              if r['kind'] == 'input'}
    assert inputs == {'vPosition': 0, 'vColor': 1}
    scene = [r for r in two.resources if r['kind'] == 'uniform_block'][0]
    assert [(m['name'], m['offset'], m['rows'], m['columns'])
            for m in scene['members']] == [
        ('projection_mat', 0, 4, 4), ('modelview_mat', 64, 4, 4),
        ('opacity', 128, 1, 1)]
    # Kivy's values are written by the host: no block is left for an input.
    assert two.input_block is None


def test_a_list_at_the_end_of_a_block_has_a_stride() -> None:
    shader = VkShader(spirv('args'))
    block = shader.input_block
    assert (block['name'], block['type_name']) == ('uArgs', 'ShaderArgs')
    assert (block['size'], block['stride']) == (0, 4)


def test_push_constants_are_a_block() -> None:
    shader = VkShader(spirv('fragment'))
    block = shader.resources[0]
    assert block['kind'] == 'push_constants'
    assert [(m['name'], m['offset']) for m in block['members']] == [
        ('time', 0), ('resolution', 8), ('mouse', 16)]


def test_a_spv_file_is_loaded(tmp_path: Path) -> None:
    path = tmp_path / 'swap.spv'
    path.write_bytes(spirv('swap'))
    assert VkShader(str(path)).kind == 'graphics'
    assert VkShader(path).kind == 'graphics'


def test_what_is_not_spirv_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        VkShader()
    with pytest.raises(ValueError):
        VkShader(b'short')
    with pytest.raises(ValueError):
        VkShader(b'not SPIR-V, whatever its length is..')
    path = tmp_path / 'empty.spv'
    path.write_bytes(b'')
    with pytest.raises(ValueError):
        VkShader(str(path))
    # A module with no stage of the name asked for.
    with pytest.raises(ValueError):
        VkShader((spirv('swap'), 'no_such_entry_point'))


def test_names_the_shader_does_not_have_are_errors() -> None:
    shader = VkShader(spirv('texture'))
    with pytest.raises(KeyError):
        shader.set_texture('c', VkImage(1, 1))
    with pytest.raises(KeyError):
        shader.set_block('uInput', b'\0' * 4)
    # No block an input could go into.
    with pytest.raises(ValueError):
        shader.input = Tint()
    with pytest.raises(ValueError):
        VkShader(spirv('texture'), input=Tint())


# Drawing with a shader


def test_vertex_and_fragment_stages_of_one_module_draw() -> None:
    fbo = make_fbo(64, 32)
    with fbo:
        context = VkRenderContext(spirv('graphics'))
    with context:
        VkDraw(vertices=3)
    # uv is (0, 0) at the top left; blue is the width the shader is told.
    assert near(at(fbo, 1, 30), (6, 12, 64, 255))
    assert near(at(fbo, 62, 30), (249, 12, 64, 255))
    assert near(at(fbo, 1, 1), (6, 243, 64, 255))
    assert near(at(fbo, 62, 1), (249, 243, 64, 255))


def test_a_fragment_stage_alone_covers_its_canvas() -> None:
    fbo = make_fbo(64, 32)
    with fbo:
        context = VkRenderContext(spirv('fragment'))
    with context:
        VkDraw()
    # Blue is the height, given as a push constant.
    assert near(at(fbo, 1, 30), (6, 12, 32, 255))
    assert near(at(fbo, 62, 1), (249, 243, 32, 255))


def test_a_canvas_with_a_rectangle_is_that_part_of_the_picture() -> None:
    fbo = make_fbo(64, 32)
    with fbo:
        context = VkRenderContext(spirv('fragment'), rect=(16, 8, 32, 16))
    with context:
        VkDraw()
    assert at(fbo, 8, 4) == BLACK
    assert at(fbo, 48, 8) == BLACK
    assert at(fbo, 16, 24) == BLACK
    assert context.image.size == (32, 16)
    assert near(at(fbo, 16, 23), (4, 8, 16, 255))
    assert near(at(fbo, 47, 8), (251, 247, 16, 255))


def test_the_pointer_is_given_from_the_top_left_of_the_canvas(
        window: WindowBase) -> None:
    was = window.mouse_pos
    try:
        # Kivy counts its y from the bottom of the window.
        window.mouse_pos = (48, 48)
        fbo = make_fbo(64, 64)
        with fbo:
            context = VkRenderContext(spirv('pointer'), rect=(32, 0, 32, 64))
        with context:
            VkDraw()
        # 16 of 32 pixels across the canvas, 16 of 64 down it.
        assert near(at(fbo, 48, 32), (128, 64, 0, 255))
        assert at(fbo, 16, 32) == BLACK
    finally:
        window.mouse_pos = was


def test_a_mesh_is_placed_by_kivys_matrices() -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        context = VkRenderContext(spirv('mesh_vert'), spirv('mesh_frag'))
    with context:
        PushMatrix()
        move = Translate(0, 0, 0)
        mesh = VkMesh(
            vertices=[8, 8, 1, 0, 0, 1,
                      24, 8, 1, 0, 0, 1,
                      24, 16, 1, 0, 0, 1,
                      8, 16, 1, 0, 0, 1],
            fmt=[('vPosition', 2), ('vColor', 4)],
            indices=[0, 1, 2, 2, 3, 0])
        PopMatrix()
    assert mesh.fmt == (('vPosition', 2), ('vColor', 4))
    assert at(fbo, 16, 12) == RED
    assert at(fbo, 8, 8) == RED
    assert at(fbo, 23, 15) == RED
    assert at(fbo, 7, 12) == BLACK
    assert at(fbo, 24, 12) == BLACK
    assert at(fbo, 16, 16) == BLACK
    # Not upside down.
    assert at(fbo, 16, 52) == BLACK

    move.x = 32
    assert at(fbo, 16, 12) == BLACK
    assert at(fbo, 48, 12) == RED

    # Without indices, and by location: the two triangles spelled out.
    quad = mesh.vertices
    corners = [quad[index * 6:index * 6 + 6] for index in range(4)]
    context.remove(mesh)
    with context:
        VkMesh(
            vertices=sum((corners[index] for index in (0, 1, 2, 2, 3, 0)), []),
            fmt=[(0, 2), (1, 4)])
    assert at(fbo, 16, 12) == RED


def test_a_mesh_in_a_canvas_with_a_rectangle_stays_where_kivy_puts_it(
        ) -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        context = VkRenderContext(
            spirv('mesh_vert'), spirv('mesh_frag'), rect=(32, 32, 32, 32))
    with context:
        VkMesh(
            vertices=[40, 40, 0, 1, 0, 1,
                      56, 40, 0, 1, 0, 1,
                      56, 48, 0, 1, 0, 1,
                      40, 48, 0, 1, 0, 1],
            fmt=[('vPosition', 2), ('vColor', 4)],
            mode='triangle_strip', indices=[0, 1, 3, 2])
    # There is no image before the canvas is first drawn.
    assert context.image is None
    assert at(fbo, 48, 44) == GREEN
    assert context.image.size == (32, 32)
    assert at(fbo, 48, 52) == BLACK
    assert at(fbo, 36, 44) == BLACK


def test_opacity_reaches_the_shader() -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        context = VkRenderContext(spirv('mesh_vert'), spirv('mesh_frag'))
    with context:
        VkMesh(
            vertices=[0, 0, 1, 0, 0, 1, 64, 0, 1, 0, 0, 1, 0, 64, 1, 0, 0, 1],
            fmt=[('vPosition', 2), ('vColor', 4)])
    assert at(fbo, 8, 8) == RED
    context.opacity = .5
    assert near(at(fbo, 8, 8), (128, 0, 0, 255))


def test_blending_is_the_contexts() -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        Color(0, 0, 1, 1)
        Rectangle(size=(64, 64))
        context = VkRenderContext(
            spirv('mesh_vert'), spirv('mesh_frag'), blend='add')
    with context:
        VkMesh(
            vertices=[0, 0, 1, 0, 0, 1, 64, 0, 1, 0, 0, 1, 0, 64, 1, 0, 0, 1],
            fmt=[('vPosition', 2), ('vColor', 4)])
    # The canvas is a picture of its own, laid over the blue.
    assert at(fbo, 8, 8) == RED
    assert at(fbo, 56, 56) == BLUE
    assert context.blend == 'add'
    with pytest.raises(KeyError):
        context.blend = 'no such blending'


def test_textures_are_given_by_name() -> None:
    fbo = make_fbo(64, 16)
    red = VkImage(4, 4)
    red.clear((1, 0, 0, 1))
    blue = Texture.create(size=(2, 2), colorfmt='rgba')
    blue.blit_buffer(bytes(BLUE) * 4, colorfmt='rgba', bufferfmt='ubyte')
    shader = VkShader(spirv('texture'), textures={'a': red, 'uTex_b': blue})
    assert shader.textures == {'uTex_a': red, 'uTex_b': blue}
    with fbo:
        context = VkRenderContext(shader=shader)
    with context:
        VkDraw()
    assert at(fbo, 8, 8) == RED
    assert at(fbo, 56, 8) == BLUE

    # Another texture, and the pictures drawn with the shader follow.
    green = VkImage(4, 4)
    green.clear((0, 1, 0, 1))
    shader.set_texture('b', green)
    assert at(fbo, 56, 8) == GREEN


def test_a_texture_of_kivys_is_handed_over_as_the_picture_kivy_draws(
        ) -> None:
    fbo = make_fbo(64, 16)
    rows = Texture.create(size=(1, 2), colorfmt='rgba')
    rows.mag_filter = rows.min_filter = 'nearest'
    rows.blit_buffer(
        bytes(RED) + bytes(BLUE), colorfmt='rgba', bufferfmt='ubyte')
    shader = VkShader(spirv('texture'), textures={'a': rows, 'b': rows})
    with fbo:
        context = VkRenderContext(shader=shader)
    with context:
        VkDraw()
    # Kivy takes the first row of a buffer for the bottom of the picture,
    # and uv.y = 0 is the top of it.
    assert at(fbo, 8, 12) == BLUE
    assert at(fbo, 8, 3) == RED

    # Kivy told that the first row is the top one, as it is in a picture
    # it loads.
    rows.flip_vertical()
    shader.update()
    assert at(fbo, 8, 12) == RED
    assert at(fbo, 8, 3) == BLUE


def test_a_region_of_a_texture_is_handed_over_alone() -> None:
    fbo = make_fbo(64, 16)
    whole = Texture.create(size=(2, 2), colorfmt='rgba')
    whole.blit_buffer(
        bytes(RED) + bytes(GREEN) + bytes(BLUE) + bytes(BLACK),
        colorfmt='rgba', bufferfmt='ubyte')
    # Counted from the bottom left, as Kivy does: green is at (1, 0) and
    # blue at (0, 1).
    with fbo:
        context = VkRenderContext(spirv('texture'), textures={
            'a': whole.get_region(1, 0, 1, 1),
            'b': whole.get_region(0, 1, 1, 1)})
    with context:
        VkDraw()
    assert at(fbo, 8, 8) == GREEN
    assert at(fbo, 56, 8) == BLUE


def test_a_texture_kivy_drew_into_is_handed_over_upright() -> None:
    picture = make_fbo(64, 64)
    red_and_green(picture)
    with picture:
        Color(0, 0, 1, 1)
        corner = Rectangle(pos=(0, 48), size=(0, 0))
    picture.draw()
    shader = VkShader(spirv('texture'), textures={
        'a': picture.texture, 'b': picture.texture})
    fbo = make_fbo(64, 64)
    with fbo:
        context = VkRenderContext(shader=shader)
    with context:
        VkDraw()
    # Red at the bottom left and green at the top right, as Kivy drew them.
    assert at(fbo, 8, 8) == RED
    assert at(fbo, 56, 56) == GREEN
    assert at(fbo, 8, 56) == BLACK
    assert at(fbo, 56, 8) == BLACK

    # What the texture holds changes, and the shader is told so.
    corner.size = (16, 16)
    picture.draw()
    shader.update()
    assert at(fbo, 8, 56) == BLUE
    assert at(fbo, 8, 8) == RED


def test_what_is_not_a_texture_is_an_error() -> None:
    shader = VkShader(spirv('texture'))
    with pytest.raises(TypeError):
        shader.set_texture('a', object())
    with pytest.raises(TypeError):
        shader.set_texture('a', [VkImage(1, 1), 'b'])
    assert shader.textures == {}


def test_a_compute_shader_does_not_draw() -> None:
    with pytest.raises(ValueError):
        VkRenderContext(spirv('tint'))


# The canvas and its image


def test_a_canvas_draws_into_its_image_and_the_image_is_forwarded() -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
    red_and_green(canvas)
    assert at(fbo, 8, 8) == RED
    assert at(fbo, 56, 56) == GREEN
    assert at(fbo, 8, 56) == BLACK
    assert at(fbo, 56, 8) == BLACK

    image = canvas.image
    assert isinstance(image, VkImage)
    assert image.size == (64, 64)
    assert canvas.content is image
    # Its first row is the top one, and nothing is where nothing was drawn.
    assert image_at(image, 56, 8) == GREEN
    assert image_at(image, 8, 56) == RED
    assert image_at(image, 8, 8) == NOTHING


def test_a_canvas_of_a_part_holds_kivys_drawing_where_it_is() -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas(rect=(16, 8, 32, 16))
    with canvas:
        Color(1, 0, 0, 1)
        Rectangle(pos=(0, 0), size=(32, 16))
        Color(0, 1, 0, 1)
        Rectangle(pos=(32, 16), size=(32, 48))
    # Only what is inside the rectangle of the canvas.
    assert at(fbo, 24, 12) == RED
    assert at(fbo, 40, 20) == GREEN
    assert at(fbo, 40, 12) == BLACK
    assert at(fbo, 24, 20) == BLACK
    assert at(fbo, 8, 4) == BLACK
    assert at(fbo, 56, 40) == BLACK
    assert canvas.image.size == (32, 16)
    assert image_at(canvas.image, 8, 12) == RED
    assert image_at(canvas.image, 24, 4) == GREEN
    assert image_at(canvas.image, 24, 12) == NOTHING


@pytest.mark.parametrize('rect, corner, inside, outside', [
    ((-16, -16, 48, 48), (0, 0), (8, 8), (24, 8)),
    ((40, 40, 48, 48), (48, 48), (56, 56), (44, 44)),
    ((-16, 40, 96, 48), (48, 48), (56, 56), (44, 44)),
])
def test_a_canvas_can_reach_outside_the_picture(
        rect: tuple[int, int, int, int], corner: tuple[int, int],
        inside: tuple[int, int], outside: tuple[int, int]) -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas(rect=rect)
    with canvas:
        Color(0, 1, 0, 1)
        Rectangle(pos=corner, size=(16, 16))
    assert at(fbo, *inside) == GREEN
    assert at(fbo, *outside) == BLACK
    assert canvas.image.size == rect[2:]
    canvas.add_post_shader(spirv('swap'))
    assert at(fbo, *inside) == RED
    assert at(fbo, *outside) == BLACK
    canvas.add_post_shader(VkShader(spirv('tint'), input=Tint()))
    assert at(fbo, *inside) == BLUE
    assert at(fbo, *outside) == BLACK


def test_the_image_is_laid_over_what_is_there() -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        Color(0, 0, 1, 1)
        Rectangle(size=(64, 64))
        Color(1, 1, 1, 1)
        canvas = VkCanvas()
    with canvas:
        Color(1, 0, 0, .5)
        Rectangle(pos=(0, 0), size=(32, 32))
    assert at(fbo, 56, 56) == BLUE
    assert near(at(fbo, 8, 8), (128, 0, 128, 255))


def test_the_opacity_of_a_canvas_is_in_its_image() -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
    red_and_green(canvas)
    canvas.opacity = .5
    assert near(at(fbo, 8, 8), (128, 0, 0, 255))
    assert near(image_at(canvas.image, 8, 56), (128, 0, 0, 128))


def test_content_is_drawn_once_until_it_changes() -> None:
    fbo = make_fbo(64, 64)
    drawn: list[int] = []
    with fbo:
        canvas = VkCanvas()
    with canvas:
        Callback(counting(drawn))
        Color(1, 0, 0, 1)
        rectangle = Rectangle(size=(64, 64))
    assert at(fbo, 8, 8) == RED
    assert len(drawn) == 1

    # What holds the canvas is drawn again: the image is what it had.
    fbo.ask_update()
    assert at(fbo, 8, 8) == RED
    assert len(drawn) == 1

    # A post shader works on the image it has.
    canvas.add_post_shader(VkShader(spirv('tint'), input=Tint()))
    assert at(fbo, 8, 8) == BLUE
    assert len(drawn) == 1

    # What is in the canvas changes.
    rectangle.size = (32, 32)
    assert at(fbo, 8, 8) == BLUE
    assert at(fbo, 56, 56) == BLACK
    assert len(drawn) == 2


def test_canvases_nest() -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        outer = VkCanvas()
    with outer:
        inner = VkCanvas(rect=(16, 16, 32, 32))
    with inner:
        Color(0, 1, 0, 1)
        Rectangle(size=(64, 64))
    assert inner.rect == (16, 16, 32, 32)
    assert at(fbo, 32, 32) == GREEN
    assert at(fbo, 8, 8) == BLACK
    assert at(fbo, 56, 32) == BLACK
    assert at(fbo, 32, 50) == BLACK
    assert inner.image.size == (32, 32)
    assert outer.image.size == (64, 64)

    # Each has its own post shaders: green to red inside, red to blue around.
    inner.add_post_shader(spirv('swap'))
    assert at(fbo, 32, 32) == RED
    outer.add_post_shader(VkShader(spirv('tint'), input=Tint()))
    assert at(fbo, 32, 32) == BLUE
    assert at(fbo, 8, 8) == BLACK

    inner.rect = (0, 0, 16, 16)
    assert at(fbo, 8, 8) == BLUE
    assert at(fbo, 32, 32) == BLACK


def test_a_scissor_clips_where_the_image_is_shown_not_the_image() -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        ScissorPush(x=0, y=0, width=32, height=64)
        canvas = VkCanvas()
        ScissorPop()
    with canvas:
        Color(1, 0, 0, 1)
        Rectangle(size=(64, 64))
    assert at(fbo, 16, 32) == RED
    assert at(fbo, 48, 32) == BLACK
    assert image_at(canvas.image, 48, 32) == RED


def test_a_scissor_inside_a_canvas_clips_what_is_drawn_into_it() -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
        Color(0, 1, 0, 1)
        after = Rectangle(pos=(48, 0), size=(16, 16))
    with canvas:
        ScissorPush(x=0, y=0, width=64, height=16)
        Color(1, 0, 0, 1)
        Rectangle(size=(32, 64))
        ScissorPop()
    assert at(fbo, 16, 8) == RED
    assert at(fbo, 16, 32) == BLACK
    # The rows of the image count from the top.
    assert image_at(canvas.image, 16, 56) == RED
    assert image_at(canvas.image, 16, 32) == NOTHING
    # And nothing of it is left behind.
    assert after.size == (16, 16)
    assert at(fbo, 56, 8) == GREEN
    assert at(fbo, 56, 32) == BLACK


def test_a_stencil_clips_where_the_image_is_shown() -> None:
    fbo = make_fbo(64, 64, with_stencilbuffer=True)
    with fbo:
        StencilPush()
        Rectangle(pos=(0, 0), size=(32, 64))
        StencilUse()
        canvas = VkCanvas()
        StencilUnUse()
        Rectangle(pos=(0, 0), size=(32, 64))
        StencilPop()
    with canvas:
        Color(1, 0, 0, 1)
        Rectangle(size=(64, 64))
    assert at(fbo, 16, 32) == RED
    assert at(fbo, 48, 32) == BLACK
    assert image_at(canvas.image, 48, 32) == RED


def test_a_stencil_inside_a_canvas_is_its_own() -> None:
    fbo = make_fbo(64, 64, with_stencilbuffer=True)
    with fbo:
        StencilPush()
        Rectangle(pos=(0, 0), size=(64, 32))
        StencilUse()
        canvas = VkCanvas()
        StencilUnUse()
        Rectangle(pos=(0, 0), size=(64, 32))
        StencilPop()
    with canvas:
        StencilPush()
        Rectangle(pos=(0, 0), size=(32, 64))
        StencilUse()
        Color(1, 0, 0, 1)
        Rectangle(size=(64, 64))
        StencilUnUse()
        Rectangle(pos=(0, 0), size=(32, 64))
        StencilPop()
    # The left half inside the canvas, and of that the bottom half outside.
    assert at(fbo, 16, 16) == RED
    assert at(fbo, 48, 16) == BLACK
    assert at(fbo, 16, 48) == BLACK
    assert image_at(canvas.image, 16, 16) == RED
    assert image_at(canvas.image, 48, 16) == NOTHING


def test_a_widget_can_have_the_canvas() -> None:
    from kivy.uix.widget import Widget

    class Picture(Widget):
        def __init__(self, **kwargs: object) -> None:
            self.canvas = VkCanvas()
            super().__init__(**kwargs)
            with self.canvas:
                Color(1, 0, 0, 1)
                Rectangle(pos=(0, 0), size=(64, 64))

    widget = Picture(size=(64, 64))
    assert isinstance(widget.canvas, VkCanvas)
    shader = widget.canvas.add_post_shader(
        VkShader(spirv('tint'), input=Tint()))
    fbo = make_fbo(64, 64)
    fbo.add(widget.canvas)
    assert at(fbo, 32, 32) == BLUE
    widget.canvas.remove_post_shader(shader)
    assert at(fbo, 32, 32) == RED
    widget.opacity = .5
    assert near(at(fbo, 32, 32), (128, 0, 0, 255))
    fbo.remove(widget.canvas)


def test_the_window_shows_a_widget_with_the_canvas(
        window: WindowBase) -> None:
    from kivy.uix.widget import Widget

    class Picture(Widget):
        def __init__(self, **kwargs: object) -> None:
            self.canvas = VkCanvas()
            super().__init__(**kwargs)
            with self.canvas:
                # The bottom left quarter of the window.
                Color(1, 0, 0, 1)
                Rectangle(size=(window.width / 2., window.height / 2.))

    def shown() -> tuple[Pixel, Pixel]:
        # What the window hands to the display: its size, and the middle
        # of its bottom left and of its top right quarter.
        surface = window._win.surface
        surface.capture_next_present()
        window.dispatch('on_draw')
        window.dispatch('on_flip')
        image = surface.captured()
        if image is None:
            pytest.skip('the swapchain cannot be read back here')
        width, height, pixels = image

        def pixel(x: int, y: int) -> Pixel:
            start = (y * width + x) * 4
            return tuple(pixels[start:start + 4])

        return (pixel(width // 4, height * 3 // 4),
                pixel(width * 3 // 4, height // 4))

    # What the tests before this one left on the window is set aside.
    others = list(window.children)
    colour = window.clearcolor
    for other in others:
        window.remove_widget(other)
    window.clearcolor = (0, 0, 0, 1)
    widget = Picture()
    window.add_widget(widget)
    try:
        assert shown() == (RED, BLACK)
        shader = widget.canvas.add_post_shader(
            VkShader(spirv('tint'), input=Tint()))
        assert shown() == (BLUE, BLACK)
        widget.canvas.add_post_shader(spirv('swap'))
        assert shown() == (BLUE, BLACK)
        widget.canvas.remove_post_shader(shader)
        assert shown() == (GREEN, BLACK)
        widget.canvas.clear_post_shaders()
        assert shown() == (RED, BLACK)
    finally:
        window.remove_widget(widget)
        for other in reversed(others):
            window.add_widget(other)
        window.clearcolor = colour


def test_a_group_of_instructions_is_drawn_with_the_context() -> None:
    fbo = make_fbo(64, 32)
    with fbo:
        context = VkRenderContext(spirv('fragment'))
    group = VkInstructionGroup()
    group.add(VkDraw())
    context.add(group)
    assert near(at(fbo, 1, 30), (6, 12, 32, 255))
    context.remove(group)
    assert at(fbo, 1, 30) == BLACK


# Post shaders


def test_a_compute_post_shader_makes_the_image_from_the_content() -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
    red_and_green(canvas)
    assert at(fbo, 8, 8) == RED

    shader = canvas.add_post_shader(VkShader(spirv('tint'), input=Tint()))
    assert canvas.post_shaders == (shader,)
    # Red and blue change places; green stays, and so does nothing at all.
    assert at(fbo, 8, 8) == BLUE
    assert at(fbo, 56, 56) == GREEN
    assert at(fbo, 8, 56) == BLACK
    # The content is what was drawn, the image what the shader made of it.
    assert canvas.image is not canvas.content
    assert image_at(canvas.content, 8, 56) == RED
    assert image_at(canvas.image, 8, 56) == BLUE
    assert image_at(canvas.image, 8, 8) == NOTHING

    canvas.remove_post_shader(shader)
    assert canvas.post_shaders == ()
    assert at(fbo, 8, 8) == RED
    assert canvas.image is canvas.content
    with pytest.raises(ValueError):
        canvas.remove_post_shader(shader)


def test_a_graphics_post_shader_makes_the_image_from_the_content() -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
    red_and_green(canvas)
    # Given as what a VkShader is made of: red and green change places.
    shader = canvas.add_post_shader(spirv('swap'))
    assert isinstance(shader, VkShader)
    assert at(fbo, 8, 8) == GREEN
    assert at(fbo, 56, 56) == RED
    assert at(fbo, 8, 56) == BLACK
    assert image_at(canvas.image, 8, 56) == GREEN
    assert image_at(canvas.image, 56, 8) == RED
    canvas.clear_post_shaders()
    assert at(fbo, 8, 8) == RED


def test_a_post_shader_takes_its_input_and_textures_where_it_is_added(
        ) -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
    red_and_green(canvas)
    blue = VkImage(4, 4)
    blue.clear((0, 0, 1, 1))
    # The picture of the canvas goes to the sampler left without a texture:
    # the left half is the canvas, the right half the texture.
    shader = canvas.add_post_shader(spirv('texture'), textures={'b': blue})
    assert shader.textures == {'uTex_b': blue}
    assert at(fbo, 8, 8) == RED
    assert at(fbo, 8, 56) == BLACK
    assert at(fbo, 56, 56) == BLUE
    assert at(fbo, 56, 8) == BLUE

    canvas.clear_post_shaders()
    tint = Tint()
    shader = canvas.add_post_shader(
        spirv('tint'), input=tint, animated=True)
    assert shader.input is tint
    assert shader.animated
    assert at(fbo, 8, 8) == BLUE

    # A shader that is made already has them set on itself.
    with pytest.raises(ValueError):
        canvas.add_post_shader(shader, textures={'b': blue})
    with pytest.raises(ValueError):
        canvas.add_post_shader(shader, input=Tint())


def test_post_shaders_run_in_the_order_they_were_added() -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
    red_and_green(canvas)
    tint = VkShader(spirv('tint'), input=Tint())
    swap = VkShader(spirv('swap'))

    canvas.add_post_shader(tint)
    canvas.add_post_shader(swap)
    assert canvas.post_shaders == (tint, swap)
    assert at(fbo, 8, 8) == BLUE
    assert at(fbo, 56, 56) == RED

    canvas.clear_post_shaders()
    canvas.add_post_shader(swap)
    canvas.add_post_shader(tint)
    assert at(fbo, 8, 8) == GREEN
    assert at(fbo, 56, 56) == BLUE

    # Three of them: each is handed what the one before it made.
    canvas.add_post_shader(swap)
    assert at(fbo, 8, 8) == RED
    assert at(fbo, 56, 56) == BLUE


def test_the_input_of_a_shader_packs_itself() -> None:
    tint = Tint(color=(1., 1., .5, 1.))
    assert isinstance(tint, ShaderInput)
    assert not isinstance(object(), ShaderInput)

    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
    red_and_green(canvas)
    shader = canvas.add_post_shader(VkShader(spirv('tint'), input=tint))
    assert shader.input is tint
    assert near(at(fbo, 8, 8), (0, 0, 128, 255))

    # The object is changed, and the shader told so.
    tint.amount = 0.
    shader.update()
    assert at(fbo, 8, 8) == RED

    # Another object says so itself.
    shader.input = Tint()
    assert at(fbo, 8, 8) == BLUE


class Overruns(ShaderInput):
    # Nor this: say a size, then pack more.

    def packed_size(self) -> int:
        return 20

    def pack(self, buffer: ShaderBuffer) -> None:
        buffer.pack('<4f f f', 1., 1., 1., 1., 1., 1.)


def test_the_input_packs_into_one_buffer_when_given_and_at_update() -> None:
    tint = Tint()
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
    red_and_green(canvas)
    shader = canvas.add_post_shader(VkShader(spirv('tint'), input=tint))
    # Packed once, when it was given, into a buffer already as long as it
    # said it is.
    assert tint.lengths == [20]
    for _ in range(3):
        fbo.ask_update()
        canvas.ask_update()
        assert at(fbo, 8, 8) == BLUE
    # Drawing does not pack.
    assert tint.lengths == [20]

    tint.amount = 0.
    shader.update()
    assert at(fbo, 8, 8) == RED
    # Packed again, into the same buffer.
    assert tint.lengths == [20, 20]
    assert tint.buffers[0] is tint.buffers[1]
    assert struct.unpack('<4ff', tint.buffers[0]) == (1., 1., 1., 1., 0.)

    # What a texture or a flag of the shader changes does not pack either.
    shader.animated = True
    shader.animated = False
    assert tint.lengths == [20, 20]


def test_an_input_cannot_make_its_buffer_longer() -> None:
    with pytest.raises(TypeError):
        VkShader(spirv('tint'), input=Appends())
    shader = VkShader(spirv('tint'))
    with pytest.raises(TypeError):
        shader.input = Appends()
    # The size an input gave is the size of its buffer.
    with pytest.raises(ValueError, match='packed_size'):
        shader.input = Resizes()
    with pytest.raises(ValueError, match='packed_size'):
        shader.input = Overruns()
    assert shader.input is None


def test_a_buffer_is_bytes_of_a_size_that_is_asked_for() -> None:
    buffer = ShaderBuffer(8)
    assert len(buffer) == buffer.size == 8
    assert bytes(buffer) == bytes(8)
    struct.pack_into('<2f', buffer, 0, 1., 2.)
    assert struct.unpack('<2f', buffer) == (1., 2.)

    # Longer: what it held stays, and the rest is zeros.
    buffer.resize(12)
    assert struct.unpack('<3f', buffer) == (1., 2., 0.)
    # Shorter and longer again within the room it has moves nothing.
    room = buffer.capacity
    assert room >= 12
    buffer.resize(4)
    buffer.resize(12)
    assert buffer.capacity == room
    assert struct.unpack('<3f', buffer) == (1., 0., 0.)
    # Room asked for ahead is there when the size follows.
    buffer.reserve(256)
    assert buffer.capacity >= 256
    room = buffer.capacity
    buffer.resize(200)
    assert (len(buffer), buffer.capacity) == (200, room)

    # Not while something holds its bytes.
    view = memoryview(buffer)
    with pytest.raises(BufferError):
        buffer.resize(300)
    view.release()
    buffer.resize(300)
    with pytest.raises(ValueError):
        buffer.resize(-1)

    # It is no block's buffer: nothing to say about a block.
    assert (buffer.block_size, buffer.stride, buffer.members) == (0, 0, ())
    with pytest.raises(KeyError):
        buffer.offset_of('value.amount')


def test_the_buffer_of_an_input_says_where_its_block_puts_things() -> None:
    tint = Tint((1., 1., .5, 1.), 1.)
    shader = VkShader(spirv('tint'), input=tint)
    buffer = tint.buffers[0]
    assert isinstance(buffer, ShaderBuffer)
    assert (len(buffer), buffer.block_size, buffer.stride) == (20, 20, 0)
    assert buffer.members == shader.input_block['members']
    assert buffer.offset_of('value.color') == 0
    assert buffer.offset_of('value.amount') == 16
    # What the object packed, read back with its own format.
    assert Tint.PACKED.unpack(buffer) == (1., 1., .5, 1., 1.)

    # A block that ends with a list: the block is what comes before it,
    # and the stride is of one element.
    stream = Stream(1., 0., 0.)
    VkShader(spirv('args'), input=stream)
    assert (stream.buffers[0].block_size, stream.buffers[0].stride) == (0, 4)


def test_an_input_of_several_kinds_packs_with_its_format() -> None:
    # Floats, whole numbers with and without a sign, a switch and a list:
    # the format of the class says what each is.
    mixed = Mixed(
        tint=(1., 0., 0.), blend=.5, steps=3, mask=0xff00, on=True,
        shift=(0, 1), levels=[.25, 1.])
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
    red_and_green(canvas)
    shader = canvas.add_post_shader(spirv('mixed'), input=mixed)
    assert near(at(fbo, 8, 8), (128, 128, 255, 255))

    # Where the format put each value is where the shader reads it, and
    # the list starts where the structure ends.
    buffer = mixed.buffer
    assert buffer is not None
    assert [buffer.offset_of(name) for name in (
        'value.tint', 'value.blend', 'value.steps', 'value.mask',
        'value.on', 'value.shift', 'levels')] == [0, 12, 16, 20, 24, 32, 48]
    assert (buffer.block_size, buffer.stride) == (Mixed.HEAD.size, 4)
    assert buffer.position == len(buffer) == 48 + 2 * 4

    # The switch off, then a longer list: the same buffer, grown.
    mixed.on = False
    shader.update()
    assert near(at(fbo, 8, 8), (128, 128, 0, 255))
    mixed.on = True
    mixed.levels.append(.5)
    shader.update()
    assert mixed.buffer is buffer and len(buffer) == 48 + 3 * 4
    assert near(at(fbo, 8, 8), (128, 128, 128, 255))
    # And a shorter one: it is as long as what was packed, no more.
    del mixed.levels[1:]
    shader.update()
    assert len(buffer) == 48 + 4
    assert near(at(fbo, 8, 8), (128, 128, 64, 255))


def test_an_input_made_of_things_that_pack_hands_its_buffer_on() -> None:
    # A list of structures: each packs itself after the one before it,
    # and none of them knows where that is.
    lights = Lights(Light(.25, .5, (1., 0., 0., 1.)),
                    Light(.75, 1., (0., 0., 1., 1.)))
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
    red_and_green(canvas)
    shader = canvas.add_post_shader(spirv('lights'), input=lights)
    assert near(at(fbo, 8, 8), (128, 0, 0, 255))
    assert near(at(fbo, 56, 8), (0, 0, 255, 255))

    buffer = lights.buffer
    assert buffer is not None
    assert (buffer.block_size, buffer.stride) == (0, Light.PACKED.size)
    assert buffer.position == len(buffer) == 2 * 32

    # One more light, on the left: the same buffer, one structure longer.
    lights.lights.append(Light(.25, 1., (0., 1., 0., 1.)))
    shader.update()
    assert lights.buffer is buffer and len(buffer) == 3 * 32
    assert near(at(fbo, 8, 8), (128, 255, 0, 255))
    assert near(at(fbo, 56, 8), (0, 0, 255, 255))


def test_a_buffer_packs_where_it_is_at_and_moves_on() -> None:
    pair = struct.Struct('<f i')
    buffer = ShaderBuffer()
    assert (len(buffer), buffer.position) == (0, 0)
    # One call of struct for all the values; the next ones land after.
    buffer.pack(pair, 1.5, -2)
    buffer.pack('<3f I', 1., 2., 3., 7)
    assert buffer.position == len(buffer) == 24
    assert struct.unpack('<f i 3f I', buffer) == (1.5, -2, 1., 2., 3., 7)

    # Lists of numbers, as many as there are.
    buffer.pack_floats([.5, .25])
    buffer.pack_ints((-1, 2))
    buffer.pack_uints(array('I', (3, 4)))
    buffer.pack_floats(array('f', (8.,)))
    assert buffer.position == len(buffer) == 24 + 7 * 4
    assert struct.unpack_from('<2f 2i 2I f', buffer, 24) == (
        .5, .25, -1, 2, 3, 4, 8.)

    # Up to a boundary: what is skipped is zeros, and bytes as they are.
    buffer.align(16)
    assert buffer.position == len(buffer) == 64
    assert bytes(buffer)[52:] == bytes(12)
    buffer.pack_bytes(b'\x01\x02')
    buffer.pack_bytes(b'\x03', alignment=4)
    assert buffer.position == len(buffer) == 69
    assert bytes(buffer)[64:] == b'\x01\x02\x00\x00\x03'

    # Values that are not what the format says: nothing moves.
    with pytest.raises(struct.error):
        buffer.pack(pair, 1.)
    assert buffer.position == len(buffer) == 69

    # Back at the start it packs over what it holds, and stays as long.
    buffer.position = 0
    buffer.pack(pair, 4., 5)
    assert (buffer.position, len(buffer)) == (8, 69)
    assert struct.unpack_from('<f i', buffer) == (4., 5)
    # An offset of the caller's own does not move it.
    struct.pack_into('<f', buffer, 8, 9.)
    assert buffer.position == 8
    assert struct.unpack_from('<f', buffer, 8) == (9.,)
    with pytest.raises(ValueError):
        buffer.position = -1
    with pytest.raises(ValueError):
        buffer.align(0)


def test_what_cannot_pack_is_not_an_input() -> None:
    class OnlyPacks:
        def pack(self, buffer: ShaderBuffer) -> None:
            buffer.pack('<f', 1.)

    class WrongSize(ShaderInput):
        def packed_size(self) -> int:
            return 'twenty'    # type: ignore[return-value]

        def pack(self, buffer: ShaderBuffer) -> None:
            buffer.pack('<f', 1.)

    class TooLong(ShaderInput):
        def packed_size(self) -> int:
            return 64

        def pack(self, buffer: ShaderBuffer) -> None:
            buffer.pack('<f', 1.)

    shader = VkShader(spirv('tint'))
    assert not isinstance(OnlyPacks(), ShaderInput)
    with pytest.raises(TypeError):
        shader.input = OnlyPacks()
    with pytest.raises(TypeError):
        shader.input = object()
    with pytest.raises(TypeError):
        shader.input = WrongSize()
    # More bytes than a block that is not a list holds.
    with pytest.raises(ValueError):
        shader.set_block('u', TooLong())
    with pytest.raises(ValueError):
        shader.set_block('u', bytes(64))
    assert shader.input is None


def test_an_input_of_a_size_that_changes_gets_a_buffer_of_the_new_size(
        ) -> None:
    floats = Floats(.2, .4, .6)
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
    shader = canvas.add_post_shader(VkShader(spirv('args'), input=floats))
    assert near(at(fbo, 8, 8), (51, 102, 153, 255))
    assert near(at(fbo, 60, 60), (51, 102, 153, 255))
    floats.set(1., 0., 0., 1., 1.)
    shader.update()
    assert at(fbo, 8, 8) == RED


def test_an_input_that_cannot_say_its_size_packs_what_it_has() -> None:
    stream = Stream(0., 1., 0.)
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
    shader = canvas.add_post_shader(VkShader(spirv('args'), input=stream))
    assert at(fbo, 8, 8) == GREEN
    stream.values[:] = (0., 0., 1.)
    shader.update()
    assert at(fbo, 8, 8) == BLUE
    stream.values[:] = (1., 0., 0., 1.)
    shader.update()
    assert at(fbo, 8, 8) == RED
    # One buffer all along, as long as what was packed, moved only when
    # it had no room for one more.
    assert all(buffer is stream.buffers[0] for buffer in stream.buffers)
    assert len(stream.buffers) == 3
    assert len(stream.buffers[0]) == 16
    assert stream.capacities[0] == stream.capacities[1]


def test_an_input_with_properties_packs_again_by_itself() -> None:
    shade = Shade(color=[1., 1., .5, 1.])
    assert isinstance(shade, ShaderInput)
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
    red_and_green(canvas)
    shader = canvas.add_post_shader(spirv('tint'), input=shade)
    assert near(at(fbo, 8, 8), (0, 0, 128, 255))
    assert shade.packs == 1

    # A property is set, and that is all there is to do. It is packed at
    # the draw that follows, not where it is set.
    shade.amount = 0.
    assert shade.packs == 1
    assert at(fbo, 8, 8) == RED
    assert shade.packs == 2

    # However many changed, a list changed in place among them: one pack.
    shade.amount = 1.
    shade.color[2] = 1.
    shade.color[0] = .5
    assert shade.packs == 2
    assert at(fbo, 8, 8) == BLUE
    assert shade.packs == 3

    # Nothing changed: nothing is packed.
    fbo.ask_update()
    canvas.ask_update()
    assert at(fbo, 8, 8) == BLUE
    assert shade.packs == 3

    # update() still packs there and then, and leaves the draw nothing to
    # pack.
    shade.amount = 0.
    shader.update()
    assert shade.packs == 4
    assert at(fbo, 8, 8) == RED
    assert shade.packs == 4


def test_what_packs_inside_an_input_with_properties_is_followed() -> None:
    left = Lamp(x=.25, power=.5, colour=[1., 0., 0., 1.])
    right = Lamp(x=.75, colour=[0., 0., 1., 1.])
    lamps = Lamps(lamps=[left, right])
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
    red_and_green(canvas)
    canvas.add_post_shader(spirv('lights'), input=lamps)
    assert near(at(fbo, 8, 8), (128, 0, 0, 255))
    assert near(at(fbo, 56, 8), (0, 0, 255, 255))
    assert lamps.packs == 1

    # A property of a lamp in the list.
    left.power = 1.
    assert near(at(fbo, 8, 8), (255, 0, 0, 255))
    assert lamps.packs == 2

    # A lamp put into the list, and then a property of that one.
    extra = Lamp(x=.25, power=.5, colour=[0., 1., 0., 1.])
    lamps.lamps.append(extra)
    assert near(at(fbo, 8, 8), (255, 128, 0, 255))
    extra.colour[2] = 1.
    assert near(at(fbo, 8, 8), (255, 128, 128, 255))
    assert lamps.packs == 4

    # One taken out is let go of: what it does is nothing to the shader.
    lamps.lamps.remove(left)
    assert near(at(fbo, 8, 8), (0, 128, 128, 255))
    assert lamps.packs == 5
    assert not left.get_property_observers('power')
    left.power = .25
    assert near(at(fbo, 8, 8), (0, 128, 128, 255))
    assert lamps.packs == 5


def test_a_block_with_properties_packs_again_by_itself() -> None:
    fbo = make_fbo(64, 32)
    with fbo:
        context = VkRenderContext(spirv('fragment'))
    with context:
        VkDraw()
    # Blue is the height: the one the host writes, until the block is
    # given an object.
    assert near(at(fbo, 1, 30), (6, 12, 32, 255))
    push = Push(height=64.)
    context.shader.set_block('Push', push)
    assert near(at(fbo, 1, 30), (6, 12, 64, 255))
    push.height = 128.
    assert near(at(fbo, 1, 30), (6, 12, 128, 255))


def test_an_input_keeps_no_shader_and_a_shader_takes_its_bindings_along(
) -> None:
    shade = Shade()
    assert not shade.get_property_observers('amount')
    shader = VkShader(spirv('tint'), input=shade)
    assert len(shade.get_property_observers('amount')) == 1
    assert len(shade.get_property_observers('color')) == 1

    # Every shader the object is given to binds for itself, and lets go
    # when it is given something else.
    other = VkShader(spirv('tint'), input=shade)
    assert len(shade.get_property_observers('amount')) == 2
    other.input = Tint()
    assert len(shade.get_property_observers('amount')) == 1

    # The object does not keep the shader, and the shader that goes
    # leaves nothing bound.
    gone = ref(shader)
    del shader
    gc.collect()
    assert gone() is None
    assert not shade.get_property_observers('amount')
    assert not shade.get_property_observers('color')
    shade.amount = .5


def test_bytes_are_an_input_too() -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        canvas = VkCanvas()
    shader = canvas.add_post_shader(
        VkShader(spirv('args'), input=array('f', (.2, .4, .6))))
    assert near(at(fbo, 8, 8), (51, 102, 153, 255))
    assert near(at(fbo, 60, 60), (51, 102, 153, 255))
    shader.input = struct.pack('<3f', 1., 0., 0.)
    assert at(fbo, 8, 8) == RED
    shader.input = Floats(0., 0., 1.)
    assert at(fbo, 8, 8) == BLUE

    # A bytearray is bound as it is: written into, and the shader told so.
    data = bytearray(12)
    shader.input = data
    assert at(fbo, 8, 8) == BLACK
    struct.pack_into('<3f', data, 0, 0., 1., 0.)
    shader.update()
    assert at(fbo, 8, 8) == GREEN

    # And so is a buffer made by hand.
    buffer = ShaderBuffer(12)
    shader.input = buffer
    assert shader.input is buffer
    assert at(fbo, 8, 8) == BLACK
    struct.pack_into('<3f', buffer, 0, 1., 0., 0.)
    shader.update()
    assert at(fbo, 8, 8) == RED


def test_a_post_shader_of_a_part_of_the_picture() -> None:
    fbo = make_fbo(64, 64)
    with fbo:
        Color(1, 0, 0, 1)
        Rectangle(size=(64, 64))
        canvas = VkCanvas(rect=(32, 0, 32, 64))
    with canvas:
        Color(1, 0, 0, 1)
        Rectangle(size=(64, 64))
    canvas.add_post_shader(VkShader(spirv('tint'), input=Tint()))
    assert at(fbo, 16, 32) == RED
    assert at(fbo, 48, 32) == BLUE
    assert canvas.image.size == (32, 64)


def test_an_animated_shader_asks_for_every_frame() -> None:
    from kivy.clock import Clock
    fbo = make_fbo(64, 64)
    frames: list[int] = []
    drawn: list[int] = []
    with fbo:
        Callback(counting(frames))
        canvas = VkCanvas()
    with canvas:
        Callback(counting(drawn))
        Color(1, 0, 0, 1)
        Rectangle(size=(64, 64))
    shader = canvas.add_post_shader(
        VkShader(spirv('tint'), input=Tint(), animated=True))
    assert shader.animated
    assert at(fbo, 8, 8) == BLUE
    assert (len(frames), len(drawn)) == (1, 1)

    # Nothing changed but the time: what holds the canvas is drawn again,
    # the shader runs again, and the content is the one it had.
    Clock.tick()
    assert at(fbo, 8, 8) == BLUE
    assert (len(frames), len(drawn)) == (2, 1)
    Clock.tick()
    fbo.draw()
    assert (len(frames), len(drawn)) == (3, 1)

    shader.animated = False
    fbo.draw()
    count = len(frames)
    Clock.tick()
    Clock.tick()
    fbo.draw()
    assert len(frames) == count
