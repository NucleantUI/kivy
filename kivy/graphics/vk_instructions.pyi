'''
Vulkan instructions
===================

Instructions that draw with Vulkan itself, next to the ones of Kivy that go
through the OpenGL names. Shaders are SPIR-V modules (``.spv`` files, as
PySpirv writes them), what they are given is read out of the SPIR-V, and a
canvas can run shaders over what was drawn into it::

    from kivy.graphics import Color, Rectangle
    from kivy.graphics.vk_instructions import (
        ShaderBuffer, ShaderInput, VkCanvas, VkShader)
    from kivy.uix.widget import Widget


    class Ripple(ShaderInput):
        # The class the shader was written for: packs itself into the
        # buffer the shader keeps for it, with the layout the buffer read
        # out of the shader.
        def __init__(self, strength: float, speed: float) -> None:
            self.strength: float = strength
            self.speed: float = speed

        def packed_size(self) -> None:
            return None

        def pack(self, into: ShaderBuffer) -> None:
            into.layout.pack_into(into, 0, self.strength, self.speed)


    class Picture(Widget):
        def __init__(self, **kwargs: object) -> None:
            self.canvas = VkCanvas()
            super().__init__(**kwargs)
            with self.canvas:
                Color(1, 0, 0, 1)
                Rectangle(size=(200, 200))
            self.look: Ripple = Ripple(.5, 2.)
            self.ripple: VkShader = self.canvas.add_post_shader(
                VkShader('ripple.spv', input=self.look, animated=True))

        def stir(self, strength: float) -> None:
            self.look.strength = strength
            self.ripple.update()

        def calm(self) -> None:
            self.canvas.remove_post_shader(self.ripple)

A :class:`VkCanvas` draws what is in it into an image of its own, a
:class:`VkImage`, and that image is what goes on: to its post shaders, each
handed the image the one before it made, and then to whatever holds the
canvas. Kivy's own instructions draw into it as they do anywhere.

A :class:`VkRenderContext` is such a canvas with a shader, and
:class:`VkDraw` and :class:`VkMesh` in it draw with that shader.

Everything here is Vulkan's way round: clip space's y = -1 is the top of the
picture, its depth runs from 0 to 1, and the first row of an image is its top
row.

.. versionadded:: 3.0.0
'''

import struct
from array import array
from collections.abc import Mapping, Sequence
from os import PathLike
from typing import (
    Literal, Protocol, TypeAlias, TypedDict, runtime_checkable)

from kivy.graphics.instructions import Canvas, Instruction, InstructionGroup
from kivy.graphics.texture import Texture

__all__ = (
    'ShaderInput', 'ShaderBuffer', 'VkShader', 'VkImage', 'VkInstruction',
    'VkInstructionGroup', 'VkCanvas', 'VkRenderContext', 'VkDraw', 'VkMesh',
    'spirv_assemble')

SpirvSource: TypeAlias = str | PathLike[str] | bytes | bytearray | memoryview
'''A SPIR-V module: the path of a ``.spv`` file, or its bytes.'''

ShaderSource: TypeAlias = SpirvSource | tuple[SpirvSource, str]
'''A module, or a module and the name of the entry point to take from it.'''

BytesLike: TypeAlias = (
    'bytes | bytearray | memoryview | array[float] | array[int] '
    '| ShaderBuffer')
'''The bytes of a block, from anything that has the buffer protocol.'''

TextureSource: TypeAlias = 'Texture | VkImage | VkCanvas'
'''What a sampler can be given.'''

TextureGiven: TypeAlias = 'TextureSource | Sequence[TextureSource | None]'
'''A texture, or one for each element of an array of samplers.'''

Rect: TypeAlias = tuple[float, float, float, float]
'''(x, y, width, height).'''

BlendFactors: TypeAlias = tuple[int, int, int, int, int, int]
'''Vulkan's numbers: ``VkBlendFactor`` of the source and of the destination
then ``VkBlendOp``, for colour and then for alpha.'''

Blend: TypeAlias = (
    Literal['alpha', 'premultiplied', 'add', 'none'] | BlendFactors)

Mode: TypeAlias = Literal[
    'points', 'lines', 'line_strip', 'triangles', 'triangle_strip']


class Member(TypedDict):
    '''One member of a block, as the SPIR-V declares it.'''

    name: str
    '''With what it is inside: ``'value.blend'``, ``'lights[2].color'``.'''
    offset: int
    '''In bytes, from the start of the block.'''
    base: Literal['float', 'int', 'uint', 'bool', 'bytes']
    rows: int
    '''How many of `base` a vector is, or a column of a matrix.'''
    columns: int
    '''1 unless it is a matrix.'''
    count: int
    '''Elements, of an array.'''
    array_stride: int
    matrix_stride: int
    row_major: bool


class Resource(TypedDict):
    '''One thing a shader declares, as the SPIR-V declares it.'''

    index: int
    '''Its place in :attr:`VkShader.resources`.'''
    kind: Literal[
        'input', 'uniform_block', 'storage_block', 'push_constants',
        'sampler', 'storage_image']
    '''``'input'`` is what the vertex stage reads of a vertex.'''
    name: str
    '''The variable's.'''
    type_name: str
    '''Of a block: its structure's.'''
    set: int
    binding: int
    location: int
    '''Of an input.'''
    format: int
    '''Of an input: the ``VkFormat`` the shader reads there.'''
    count: int
    '''Elements of an array of samplers; locations a matrix input takes.'''
    size: int
    '''Of a block, in bytes, without the list it may end with.'''
    stride: int
    '''Of a storage block: the bytes of one element of the list it ends
    with, 0 when it ends with none.'''
    members: tuple[Member, ...]
    '''Of a block.'''


class ShaderBuffer:
    '''The bytes of one block of a shader: what a :class:`ShaderInput`
    packs itself into.

    It is memory of its own, of a size that is asked for and never changes
    by itself: there is nothing to add to it with, so packing writes at
    offsets and makes nothing. It has the buffer protocol, so
    ``struct.pack_into`` and the ``pack_into`` of a ``struct.Struct`` write
    into it, and ``bytes()``, ``memoryview()`` and ``struct.unpack`` read
    it.

    The buffer a shader hands to :meth:`ShaderInput.pack` knows the block
    it is for, as the SPIR-V declares it: :attr:`members` with their
    offsets, and :attr:`layout`, which has the alignment of the block in
    it::

        def pack(self, into: ShaderBuffer) -> None:
            # struct Glow { vec3 tint; float blend; vec2 at; } needs no
            # padding spelled out: the layout skips what lies between.
            red, green, blue = self.tint
            into.layout.pack_into(
                into, 0, red, green, blue, self.blend, self.x, self.y)

    One made by hand, ``ShaderBuffer(size)``, is bytes and no more; a
    shader takes it as :attr:`VkShader.input` and binds it as it is.

    Its memory is one piece, aligned for any number, that stays where it
    is until the buffer needs more room than it has.

    :Parameters:
        `size`: int, defaults to 0
            Its size in bytes, all zeros.
    '''

    def __init__(self, size: int = 0) -> None: ...

    def __len__(self) -> int: ...

    def __buffer__(self, flags: int, /) -> memoryview: ...

    def __release_buffer__(self, view: memoryview, /) -> None: ...

    @property
    def size(self) -> int:
        '''Its size in bytes: what a draw gives the shader.'''

    @property
    def capacity(self) -> int:
        '''The bytes it has room for without being moved.'''

    @property
    def block_size(self) -> int:
        '''The size of the block as the shader declares it, without the
        list it may end with. 0 for a buffer made by hand.'''

    @property
    def stride(self) -> int:
        '''The bytes of one element of the list the block ends with: the
        elements start at :attr:`block_size`. 0 when it ends with none.'''

    @property
    def members(self) -> tuple[Member, ...]:
        '''The members of the block. Empty for a buffer made by hand.'''

    @property
    def layout(self) -> struct.Struct:
        '''The block as a ``struct.Struct``, made once: its members in
        the order of the shader, each a number or the numbers of a vector
        (a matrix column by column, an array element by element), with the
        bytes between them and after them skipped. Its size is
        :attr:`block_size`; the list a block may end with is not in it.

        Raises ``ValueError`` for a buffer made by hand, and for a block
        that is not made of numbers of 4 bytes.'''

    def offset_of(self, name: str) -> int:
        '''Where the member `name` starts (``'value.blend'``). Raises
        ``KeyError`` when the block has none of the name.'''

    def resize(self, size: int) -> None:
        '''Give it another size. What it held stays, as far as it fits, and
        what is new is zeros. Within its :attr:`capacity` nothing is moved;
        beyond it the room is doubled.

        For an input whose block ends with a list::

            into.resize(into.block_size + len(self.items) * into.stride)

        Raises ``ValueError`` in a :meth:`ShaderInput.pack` whose
        :meth:`~ShaderInput.packed_size` gave the size, and
        ``BufferError`` while a ``memoryview`` of the buffer is held.'''

    def reserve(self, capacity: int) -> None:
        '''Make room for `capacity` bytes now, so that sizes up to it move
        nothing later.'''


@runtime_checkable
class ShaderInput(Protocol):
    '''What a :class:`VkShader` takes as its input: an object that packs
    itself.

    A SPIR-V shader has no uniforms to set one by one. It has a block, and
    the object given as :attr:`VkShader.input` writes the bytes of that
    block, in the layout the shader declares (``std430`` for PySpirv's
    ``ShaderInput`` block: a ``vec3`` is aligned like a ``vec4``, and so
    on). The :class:`ShaderBuffer` it writes into has that layout::

        class Mix(ShaderInput):
            def __init__(
                    self, tint: tuple[float, float, float, float],
                    blend: float) -> None:
                self.tint: tuple[float, float, float, float] = tint
                self.blend: float = blend

            def packed_size(self) -> None:
                return None

            def pack(self, into: ShaderBuffer) -> None:
                red, green, blue, alpha = self.tint
                into.layout.pack_into(
                    into, 0, red, green, blue, alpha, self.blend)

    The shader keeps one buffer for the object and hands that same buffer
    to :meth:`pack` every time, so nothing is made for a value or for a
    draw. The object packs when it is given to the shader and when
    :meth:`VkShader.update` is called; a draw takes the bytes that are in
    the buffer.

    Having the two functions is enough: the class need not be a subclass.
    '''

    def packed_size(self) -> int | None:
        '''How many bytes :meth:`pack` writes, when the object knows: the
        buffer :meth:`pack` is handed is then exactly that long and stays
        so, and every value has its fixed place in it. Asked before each
        :meth:`pack`; the buffer is given another size only when the number
        is not the one of the last time.

        None when the object leaves it to the buffer: the buffer then
        comes as long as the block is declared, or as the last
        :meth:`pack` left it, and :meth:`pack` may
        :meth:`~ShaderBuffer.resize` it, for a block that ends with a
        list.'''

    def pack(self, into: ShaderBuffer) -> None:
        '''Write the values into `into`, each at its offset: the
        ``pack_into`` of :attr:`ShaderBuffer.layout`, of a
        ``struct.Struct`` made once, or ``struct.pack_into``.

        `into` is the shader's buffer for this object, the same one at
        every call, holding what the last call wrote.'''


def spirv_assemble(text: str | bytes) -> bytes:
    '''SPIR-V from its assembly text (what ``spirv-dis`` prints), for
    Vulkan 1.0. Raises ``ValueError`` with the assembler's message.'''


class VkImage:
    '''A picture on the GPU that is drawn into and sampled: what a
    :class:`VkCanvas` draws into, and a texture a :class:`VkShader` can be
    given. 8 bits of red, green, blue and alpha, the colour premultiplied by
    alpha; its first row is the top one.

    :Parameters:
        `width`, `height`: int
            Its size in pixels.
        `depth_stencil`: bool, defaults to False
            With a depth and stencil buffer, for what is drawn into it.
    '''

    def __init__(
        self, width: int, height: int, depth_stencil: bool = False
    ) -> None: ...

    @property
    def size(self) -> tuple[int, int]:
        '''(width, height) in pixels.'''

    @property
    def width(self) -> int: ...

    @property
    def height(self) -> int: ...

    @property
    def pixels(self) -> bytes:
        '''Its pixels, 4 bytes each (red, green, blue, alpha), the top row
        first. Read back from the GPU: for tests and screenshots.'''

    def clear(self, color: Sequence[float] = (0., 0., 0., 0.)) -> None:
        '''Fill it with one colour.'''


class VkShader:
    '''A shader made of SPIR-V.

    :Parameters:
        `*sources`
            The modules: each the path of a ``.spv`` file (found the way
            Kivy finds resources), its bytes, or ``(either, 'name')`` to
            name the entry point to take from it. Together they hold a
            vertex and a fragment stage, a fragment stage alone, or a
            compute stage. PySpirv's graphics target, one module with both
            stages, is one source.
        `input`: :class:`ShaderInput` or bytes, defaults to None
            See :attr:`input`.
        `textures`: mapping, defaults to None
            The textures the shader samples, beside its input: name to
            texture, each as for :meth:`set_texture`. For a shader of
            PySpirv, the names of the ``Texture`` parameters of its
            ``main``::

                # def main(uv: float2, look: Mix, paper: Texture) -> float4
                VkShader('mix.spv', input=Mix(), textures={'paper': paper})
        `animated`: bool, defaults to False
            See :attr:`animated`.
        `input_block`: str or int, defaults to None
            See :attr:`input_block`.

    A fragment stage alone is drawn over the whole of its canvas, by a
    vertex stage that gives it ``uv`` at location 0, (0, 0) at the top left
    and (1, 1) at the bottom right, and a white ``color`` at location 1.

    What the shader declares is read out of the SPIR-V, :attr:`resources`,
    and given by name:

    * **The input**: one block, written by :attr:`input`.
    * **What the host knows**, written into any other block that has a
      member of the name: ``timeInfo`` (seconds, seconds of the last frame,
      frames, 0), ``res`` (width and height of the canvas in pixels, 0, 0),
      ``mouseInfo`` (the pointer's x and y in the pixels of the canvas,
      from its top left corner, 0, 0), and likewise ``time``,
      ``resolution`` and ``mouse``; ``projection_mat``,
      ``modelview_mat`` and ``opacity`` as Kivy has them where the shader
      draws, the projection made for Vulkan's clip space.
    * **Textures**, by name: `textures`, :meth:`set_texture`.
    * **The picture of the canvas**, for a post shader: handed to the
      sampler called ``uContent``, or else to the first sampler with no
      texture. A compute shader writes the new picture into its storage
      image (``uOutput``).

    Nothing is made at a draw: every block is bound to bytes that are kept
    from when they were given, and the host writes its own values straight
    into the ones it keeps.

    Raises ``ValueError`` when the modules are not SPIR-V this can draw
    with, with the reason.
    '''

    def __init__(
        self, *sources: ShaderSource,
        input: ShaderInput | BytesLike | None = None,
        textures: Mapping[str, TextureGiven] | None = None,
        animated: bool = False,
        input_block: str | int | None = None,
    ) -> None: ...

    @property
    def kind(self) -> Literal['graphics', 'compute']: ...

    @property
    def local_size(self) -> tuple[int, int, int]:
        '''The size of a compute shader's work group, (x, y, z).'''

    @property
    def resources(self) -> tuple[Resource, ...]:
        '''What the shader declares, in the order of the SPIR-V.'''

    @property
    def input(self) -> ShaderInput | BytesLike | None:
        '''What the input block is given:

        * a :class:`ShaderInput`, which packs itself into a buffer the
          shader keeps for it, now and at every :meth:`update`;
        * ``bytes``, a ``bytearray`` or a :class:`ShaderBuffer`, bound as
          they are: what is written into them afterwards is what is drawn
          with, once :meth:`update` has said so;
        * anything else with the buffer protocol (``array.array``, a
          ``memoryview``), copied now and at every :meth:`update`;
        * None for nothing.

        Setting it draws the canvases that use the shader again. Raises
        ``TypeError`` for what is none of these, and ``ValueError`` for
        more bytes than a block that ends with no list holds.'''

    @input.setter
    def input(self, value: ShaderInput | BytesLike | None) -> None: ...

    @property
    def input_block(self) -> Resource | None:
        '''The block :attr:`input` goes into, as it is in
        :attr:`resources`: the one PySpirv calls ``uInput`` or ``uArgs``,
        else the only storage block, else the only block that has no member
        the host writes. Set it by name, or by its index in
        :attr:`resources`, when that is not the one.'''

    @input_block.setter
    def input_block(self, name: str | int | None) -> None: ...

    @property
    def animated(self) -> bool:
        '''Whether the shader runs again at every frame, for what changes
        with the time alone. The input is not packed again for it.'''

    @animated.setter
    def animated(self, value: bool) -> None: ...

    @property
    def textures(self) -> dict[str, TextureGiven]:
        '''The textures given, by the name of their sampler.'''

    def set_texture(
        self, name: str | int, texture: TextureGiven | None
    ) -> None:
        '''Give the sampler `name` a texture: a :class:`VkImage`, a
        :class:`VkCanvas` (the image it has made), a texture of Kivy's, or
        a sequence of them for an array of samplers. None takes it away.

        `name` is the sampler's, or PySpirv's parameter for it (``'a'`` for
        ``uTex_a``), or its index in :attr:`resources`.

        Every texture is handed over the same way round, whatever it is:
        as the picture it shows, (0, 0) at the start of its top row, all of
        it. That is how an image and a picture Kivy loaded are stored, and
        they are sampled as they are, a texture of Kivy's with the wrapping
        and the filters it was given. A texture of Kivy's that is stored
        the other way round (one an ``Fbo`` drew into, one handed a buffer)
        or that is a region of a larger one is copied into an image first:
        when it is given, at :meth:`update`, and once in every frame the
        shader draws in. The copy is sampled linear, clamped to its edges.

        For PySpirv that is ``textures-top-down = true``.

        Raises ``KeyError`` for a name the shader has no sampler of, and
        ``TypeError`` for what is not a texture.'''

    def set_block(
        self, name: str | int, data: ShaderInput | BytesLike | None
    ) -> None:
        '''Give the bytes of a block that is not the input (as
        :attr:`input` takes them), instead of what the host would write
        into it. None takes them away.'''

    def update(self) -> None:
        '''Say that what the shader is given has changed: the input packs
        itself again, into the buffer it had, what was copied is copied
        again, and the canvases using the shader are drawn again.

        Needed after changing the input object itself, or the bytes of a
        buffer that was given: setting :attr:`input`, a texture or a
        block does it. Also after what a texture holds has changed, for
        the shader to draw with it now. What :meth:`ShaderInput.pack`
        raises is raised here.'''


class VkInstruction(Instruction):
    '''An instruction that draws with the shader of the
    :class:`VkRenderContext` it is in. Outside one it raises
    ``RuntimeError`` when drawn.

    To write one, in Cython: subclass it and override
    ``cdef int vk_apply(self, VkRenderContext context) except -1``, which
    draws with ``context.draw_call(...)``.
    '''


class VkInstructionGroup(InstructionGroup):
    '''A group of instructions, as :class:`~kivy.graphics.InstructionGroup`
    is, for the ones of this module.'''


class VkCanvas(Canvas):
    '''A canvas that draws into an image of its own and forwards the image.

    What is in the canvas, Kivy's instructions and the ones of this module
    alike, is drawn into :attr:`content`. The post shaders then make
    :attr:`image` of it, and the image is laid over what holds the canvas.
    The content is drawn again only when something in it changed, so
    whatever redraws around it costs one image.

    A widget has it by setting it before Kivy makes its own::

        class Picture(Widget):
            def __init__(self, **kwargs):
                self.canvas = VkCanvas()
                super().__init__(**kwargs)

    :Parameters:
        `rect`: tuple, defaults to None
            See :attr:`rect`.

    What clips the canvas from outside, a scissor or a stencil, clips where
    the image is shown; inside, the canvas starts with neither.
    '''

    def __init__(
        self, *, rect: Rect | None = None, **kwargs: object
    ) -> None: ...

    @property
    def rect(self) -> Rect | None:
        '''The part of the picture the canvas is: (x, y, width, height) in
        the coordinates its instructions draw in, or None for all of what
        it is drawn into (the window, an Fbo, the canvas around it). The
        image is that many pixels, and nothing is drawn outside it.'''

    @rect.setter
    def rect(self, value: Sequence[float] | None) -> None: ...

    @property
    def image(self) -> VkImage | None:
        '''What the canvas forwards: its content, as the post shaders left
        it. None until the canvas has been drawn. A :class:`VkShader` takes
        the canvas itself as a texture.'''

    @property
    def content(self) -> VkImage | None:
        '''What was drawn into the canvas, before any post shader. None
        until the canvas has been drawn.'''

    @property
    def post_shaders(self) -> tuple[VkShader, ...]:
        '''The post shaders, in the order they run.'''

    def add_post_shader(
        self, shader: VkShader | ShaderSource, vertices: int = 6,
        instances: int = 1, *,
        input: ShaderInput | BytesLike | None = None,
        textures: Mapping[str, TextureGiven] | None = None,
        animated: bool = False,
        input_block: str | int | None = None,
    ) -> VkShader:
        '''Add a shader that makes a new picture of the canvas's, after the
        ones already added. Returns the :class:`VkShader`, which is
        `shader` or made of it (a path, bytes) with `input`, `textures`,
        `animated` and `input_block` as :class:`VkShader` takes them::

            canvas.add_post_shader(
                'mix.spv', input=Mix(), textures={'paper': paper})

        A :class:`VkShader` has those set on itself: giving them here with
        one is a ``ValueError``.

        A compute shader is run over the whole picture: it samples the one
        it is handed and writes the new one. A graphics shader is drawn
        into the new one: a fragment stage alone over all of it, and with a
        vertex stage of its own `vertices` vertices, `instances` times.'''

    def remove_post_shader(self, shader: VkShader) -> None:
        '''Take a post shader away. Raises ``ValueError`` when the canvas
        does not have it.'''

    def clear_post_shaders(self) -> None:
        '''Take every post shader away.'''


class VkRenderContext(VkCanvas):
    '''A :class:`VkCanvas` with a shader: the :class:`VkInstruction`
    instructions in it draw with it, into the canvas's image. Clip space is
    the canvas.

    :Parameters:
        `*sources`, `input`, `textures`, `animated`, `input_block`
            What a :class:`VkShader` is made of, to make :attr:`shader`.
        `shader`: :class:`VkShader`, defaults to None
            Or the shader itself.
        `blend`: defaults to ``'alpha'``
            See :attr:`blend`.
        `cull`: defaults to None
            The faces not drawn: ``'front'``, ``'back'`` or None.
        `front_face`: defaults to ``'ccw'``
            The winding of a front face, ``'ccw'`` or ``'cw'``, as seen in
            the picture.
        `depth_test`, `depth_write`: bool, default to False
            Test against, and write, the depth buffer of the canvas.
        `rect`
            As for :class:`VkCanvas`.
    '''

    def __init__(
        self, *sources: ShaderSource, shader: VkShader | None = None,
        input: ShaderInput | BytesLike | None = None,
        textures: Mapping[str, TextureGiven] | None = None,
        animated: bool = False,
        input_block: str | int | None = None,
        blend: Blend | None = 'alpha',
        cull: Literal['front', 'back', 'none'] | None = None,
        front_face: Literal['ccw', 'cw'] = 'ccw',
        depth_test: bool = False, depth_write: bool = False,
        rect: Rect | None = None, **kwargs: object,
    ) -> None: ...

    @property
    def shader(self) -> VkShader | None:
        '''The shader its instructions draw with. Not a compute shader.'''

    @shader.setter
    def shader(self, shader: VkShader | None) -> None: ...

    @property
    def blend(self) -> Blend | None:
        '''How what is drawn is laid over what the canvas has:
        ``'alpha'`` for colour that is not premultiplied,
        ``'premultiplied'`` for colour that is, ``'add'``, None to replace
        it, or Vulkan's six numbers (``VkBlendFactor`` of the source and of
        the destination then ``VkBlendOp``, for colour and for alpha).'''

    @blend.setter
    def blend(self, value: Blend | None) -> None: ...

    @property
    def cull(self) -> Literal['front', 'back'] | None: ...

    @cull.setter
    def cull(self, value: Literal['front', 'back', 'none'] | None) -> None: ...

    @property
    def front_face(self) -> Literal['ccw', 'cw']: ...

    @front_face.setter
    def front_face(self, value: Literal['ccw', 'cw']) -> None: ...

    @property
    def depth_test(self) -> bool: ...

    @depth_test.setter
    def depth_test(self, value: bool) -> None: ...

    @property
    def depth_write(self) -> bool: ...

    @depth_write.setter
    def depth_write(self, value: bool) -> None: ...


class VkDraw(VkInstruction):
    '''Draws vertices the shader makes up itself, from their index: what
    PySpirv's graphics target does, and what a fragment stage alone needs.

    :Parameters:
        `vertices`: int, defaults to 3
            How many.
        `instances`: int, defaults to 1
        `mode`: str, defaults to ``'triangles'``
            ``'points'``, ``'lines'``, ``'line_strip'``, ``'triangles'`` or
            ``'triangle_strip'``.
    '''

    def __init__(
        self, *, vertices: int = 3, instances: int = 1,
        mode: Mode = 'triangles', **kwargs: object,
    ) -> None: ...

    vertices: int
    instances: int
    mode: Mode


class VkMesh(VkInstruction):
    '''Draws vertices given as floats.

    :Parameters:
        `vertices`: list of float
            The vertices, one after the other.
        `fmt`: list of tuple
            What a vertex is made of, in order: ``(name, count)`` with the
            name of an input of the vertex stage, or its location, and how
            many floats it is (1 to 4)::

                VkMesh(vertices=[x, y, r, g, b, a, ...],
                       fmt=[('vPosition', 2), ('vColor', 4)])
        `indices`: list of int, defaults to None
            The vertices to draw, in order. None for all of them as they
            come.
        `mode`: str, defaults to ``'triangles'``
            As for :class:`VkDraw`.
        `instances`: int, defaults to 1

    A shader that places them with Kivy's ``projection_mat`` and
    ``modelview_mat`` (see :class:`VkShader`) draws them where Kivy's own
    instructions would.
    '''

    def __init__(
        self, *, vertices: Sequence[float] = (),
        fmt: Sequence[tuple[str | int, int]] = (),
        indices: Sequence[int] | None = None,
        mode: Mode = 'triangles', instances: int = 1, **kwargs: object,
    ) -> None: ...

    mode: Mode
    instances: int

    @property
    def vertices(self) -> list[float]:
        '''A copy of them. Set from any sequence of floats.'''

    @vertices.setter
    def vertices(self, value: Sequence[float]) -> None: ...

    @property
    def indices(self) -> list[int] | None: ...

    @indices.setter
    def indices(self, value: Sequence[int] | None) -> None: ...

    @property
    def fmt(self) -> tuple[tuple[str | int, int], ...]: ...
