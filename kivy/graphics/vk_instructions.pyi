'''
Vulkan instructions
===================

Instructions that draw with Vulkan itself, next to the ones of Kivy that go
through the OpenGL names. Shaders are SPIR-V modules (``.spv`` files, as
PySpirv writes them), what they are given is read out of the SPIR-V, and a
canvas can run shaders over what was drawn into it::

    import struct
    from kivy.graphics import Color, Rectangle
    from kivy.graphics.vk_instructions import VkCanvas, VkShader
    from kivy.uix.widget import Widget


    class Ripple:
        # The class the shader was written for: packs itself the way the
        # shader's structure is laid out.
        def __init__(self, strength, speed):
            self.strength = strength
            self.speed = speed

        def pack(self, into):
            into += struct.pack('<2f', self.strength, self.speed)


    class Picture(Widget):
        def __init__(self, **kwargs):
            self.canvas = VkCanvas()
            super().__init__(**kwargs)
            with self.canvas:
                Color(1, 0, 0, 1)
                Rectangle(size=(200, 200))
            self.ripple = self.canvas.add_post_shader(
                VkShader('ripple.spv', input=Ripple(.5, 2.), animated=True))

        def calm(self):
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

from os import PathLike
from typing import Protocol, runtime_checkable

from kivy.graphics.instructions import Canvas, Instruction, InstructionGroup

__all__ = (
    'ShaderInput', 'VkShader', 'VkImage', 'VkInstruction',
    'VkInstructionGroup', 'VkCanvas', 'VkRenderContext', 'VkDraw', 'VkMesh',
    'spirv_assemble')


@runtime_checkable
class ShaderInput(Protocol):
    '''What a :class:`VkShader` takes as its input: an object that packs
    itself.

    A SPIR-V shader has no uniforms to set one by one. It has a block, and
    the object given as :attr:`VkShader.input` writes the bytes of that
    block, in the layout the shader declares (``std430`` for PySpirv's
    ``ShaderInput`` block: a ``vec3`` is aligned like a ``vec4``, and so on)::

        class Mix:
            def __init__(self, tint, blend):
                self.tint = tint
                self.blend = blend

            def pack(self, into):
                into += struct.pack('<4ff', *self.tint, self.blend)

    :attr:`VkShader.resources` tells the offset of every member.
    '''

    def pack(self, into: bytearray) -> None:
        '''Append the bytes of the object to `into`. Called at every draw
        with the shader.'''


def spirv_assemble(text) -> bytes:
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

    def __init__(self, width: int, height: int, depth_stencil=False): ...

    @property
    def size(self) -> tuple:
        '''(width, height) in pixels.'''

    @property
    def width(self) -> int: ...

    @property
    def height(self) -> int: ...

    @property
    def pixels(self) -> bytes:
        '''Its pixels, 4 bytes each (red, green, blue, alpha), the top row
        first. Read back from the GPU: for tests and screenshots.'''

    def clear(self, color=(0., 0., 0., 0.)):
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
        `input`: :class:`ShaderInput` or bytes-like, defaults to None
            See :attr:`input`.
        `textures`: dict, defaults to None
            Name to texture, each as for :meth:`set_texture`.
        `animated`: bool, defaults to False
            See :attr:`animated`.
        `input_block`: str, defaults to None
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
    * **Textures**, by :meth:`set_texture`.
    * **The picture of the canvas**, for a post shader: handed to the
      sampler called ``uContent``, or else to the first sampler with no
      texture. A compute shader writes the new picture into its storage
      image (``uOutput``).

    Raises ``ValueError`` when the modules are not SPIR-V this can draw
    with, with the reason.
    '''

    def __init__(self, *sources: 'str | PathLike | bytes | tuple',
                 input=None, textures=None, animated=False,
                 input_block=None): ...

    @property
    def kind(self) -> str:
        '''``'graphics'`` or ``'compute'``.'''

    @property
    def local_size(self) -> tuple:
        '''The size of a compute shader's work group, (x, y, z).'''

    @property
    def resources(self) -> tuple:
        '''What the shader declares, each a dict: its ``kind`` (``'input'``
        for what the vertex stage reads of a vertex, ``'uniform_block'``,
        ``'storage_block'``, ``'push_constants'``, ``'sampler'``,
        ``'storage_image'``), ``name``, ``type_name``, ``set``, ``binding``,
        ``location``, ``format``, ``count``, ``size`` in bytes, ``stride``
        of the list a storage block ends with, and for a block its
        ``members``: ``name`` (``'value.blend'``, ``'lights[2].color'``),
        ``offset``, ``base`` (``'float'``, ``'int'``, ``'uint'``,
        ``'bool'``, ``'bytes'``), ``rows``, ``columns``, ``count``,
        ``array_stride``, ``matrix_stride`` and ``row_major``.'''

    @property
    def input(self):
        '''What the input block is given: a :class:`ShaderInput`, which
        packs itself at every draw, or bytes (anything with the buffer
        protocol: ``bytes``, ``array.array``, a ``struct.pack`` result).
        None for nothing.

        Setting it draws the canvases that use the shader again. After
        changing the object itself, call :meth:`update`.'''

    @input.setter
    def input(self, value): ...

    @property
    def input_block(self):
        '''The block :attr:`input` goes into, as it is in
        :attr:`resources`: the one PySpirv calls ``uInput`` or ``uArgs``,
        else the only storage block, else the only block that has no member
        the host writes. Set it by name when that is not the one.'''

    @input_block.setter
    def input_block(self, name): ...

    @property
    def animated(self) -> bool:
        '''Whether the shader runs again at every frame, for what changes
        with the time alone.'''

    @animated.setter
    def animated(self, value): ...

    @property
    def textures(self) -> dict:
        '''The textures given, by the name of their sampler.'''

    def set_texture(self, name, texture):
        '''Give the sampler `name` a texture: a :class:`VkImage`, a
        :class:`VkCanvas` (the image it has made), a texture of Kivy's, or
        a list of them for an array of samplers. None takes it away.

        `name` is the sampler's, or PySpirv's parameter for it (``'a'`` for
        ``uTex_a``).

        A texture is sampled as it is stored, all of it: (0, 0) is the
        start of its first row. That is the top row of an image and of a
        picture Kivy loaded, and the bottom row of a texture Kivy drew
        into or was handed a buffer for.'''

    def set_block(self, name, data):
        '''Give the bytes of a block that is not the input (as
        :attr:`input` takes them), instead of what the host would write
        into it. None takes them away.'''

    def update(self):
        '''Say that what the shader is given has changed, so that the
        canvases using it are drawn again. Needed only after changing the
        input object itself: setting :attr:`input`, a texture or a block
        does it.'''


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

    def __init__(self, *, rect=None, **kwargs): ...

    @property
    def rect(self):
        '''The part of the picture the canvas is: (x, y, width, height) in
        the coordinates its instructions draw in, or None for all of what
        it is drawn into (the window, an Fbo, the canvas around it). The
        image is that many pixels, and nothing is drawn outside it.'''

    @rect.setter
    def rect(self, value): ...

    @property
    def image(self) -> VkImage:
        '''What the canvas forwards: its content, as the post shaders left
        it. None until the canvas has been drawn. A :class:`VkShader` takes
        the canvas itself as a texture.'''

    @property
    def content(self) -> VkImage:
        '''What was drawn into the canvas, before any post shader.'''

    @property
    def post_shaders(self) -> tuple:
        '''The post shaders, in the order they run.'''

    def add_post_shader(self, shader, vertices=6, instances=1) -> VkShader:
        '''Add a shader that makes a new picture of the canvas's, after the
        ones already added. Returns the :class:`VkShader`, which is
        `shader` or made of it (a path, bytes).

        A compute shader is run over the whole picture: it samples the one
        it is handed and writes the new one. A graphics shader is drawn
        into the new one: a fragment stage alone over all of it, and with a
        vertex stage of its own `vertices` vertices, `instances` times.'''

    def remove_post_shader(self, shader):
        '''Take a post shader away. Raises ``ValueError`` when the canvas
        does not have it.'''

    def clear_post_shaders(self):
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

    def __init__(self, *sources, shader=None, blend='alpha', cull=None,
                 front_face='ccw', depth_test=False, depth_write=False,
                 rect=None, **kwargs): ...

    @property
    def shader(self) -> VkShader:
        '''The shader its instructions draw with. Not a compute shader.'''

    @shader.setter
    def shader(self, value): ...

    @property
    def blend(self):
        '''How what is drawn is laid over what the canvas has:
        ``'alpha'`` for colour that is not premultiplied,
        ``'premultiplied'`` for colour that is, ``'add'``, None to replace
        it, or Vulkan's six numbers (``VkBlendFactor`` of the source and of
        the destination then ``VkBlendOp``, for colour and for alpha).'''

    @blend.setter
    def blend(self, value): ...

    @property
    def cull(self): ...

    @cull.setter
    def cull(self, value): ...

    @property
    def front_face(self) -> str: ...

    @front_face.setter
    def front_face(self, value): ...

    @property
    def depth_test(self) -> bool: ...

    @depth_test.setter
    def depth_test(self, value): ...

    @property
    def depth_write(self) -> bool: ...

    @depth_write.setter
    def depth_write(self, value): ...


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

    def __init__(self, *, vertices=3, instances=1, mode='triangles',
                 **kwargs): ...

    vertices: int
    instances: int
    mode: str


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

    def __init__(self, *, vertices=(), fmt=(), indices=None,
                 mode='triangles', instances=1, **kwargs): ...

    vertices: list
    indices: 'list | None'
    mode: str

    @property
    def fmt(self) -> tuple: ...
