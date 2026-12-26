# cython: annotation_typing=False
include "../include/config.pxi"
include "opcodes.pxi"

from cpython cimport array as c_array
from cpython.buffer cimport (
    PyBUF_SIMPLE, PyBuffer_FillInfo, PyBuffer_Release, PyObject_GetBuffer)
from cpython.bytearray cimport PyByteArray_AS_STRING, PyByteArray_GET_SIZE
from cpython.bytes cimport (
    PyBytes_AS_STRING, PyBytes_FromStringAndSize, PyBytes_GET_SIZE)
from cpython.list cimport PyList_GET_ITEM
from cpython.mem cimport PyMem_Free, PyMem_Realloc
from libc.math cimport ceil, floor
from libc.stdint cimport int32_t, uint32_t
from libc.stdlib cimport calloc, free, malloc
from libc.string cimport memcmp, memcpy, memset

import struct
from array import array
from collections.abc import Mapping, Sequence
from os import PathLike, fspath
from typing import Literal, Protocol, TypedDict, Union, runtime_checkable
from weakref import WeakSet, ref

from kivy.base import EventLoop
from kivy.clock import Clock
from kivy.event import EventDispatcher
from kivy.resources import resource_find

from kivy.graphics import scissor_instructions as _scissor

from kivy.graphics.instructions cimport (
    Instruction, InstructionGroup, Canvas, RenderContext, getActiveContext)
from kivy.graphics.stencil_instructions cimport (
    get_stencil_state, restore_stencil_state, reset_stencil_state)
from kivy.graphics.texture cimport Texture
from kivy.graphics.transformation cimport Matrix
from kivy.graphics.vulkan_backend.vkgl_direct cimport *
from kivy.graphics.vulkan_backend.vulkan_context cimport vulkan_direct_table

from kivy.graphics.vulkan_backend.vulkan_context import init as _vulkan_init

__all__ = (
    'ShaderInput', 'ShaderBuffer', 'VkShader', 'VkImage', 'VkInstruction',
    'VkInstructionGroup', 'VkCanvas', 'VkRenderContext', 'VkDraw', 'VkMesh',
    'spirv_assemble')


cdef const vkgl_direct_api *_api = \
    <const vkgl_direct_api *>vulkan_direct_table()

# Vulkan's own numbers (VkPrimitiveTopology, VkBlendFactor then VkBlendOp
# for colour and for alpha, VkCullModeFlags, VkFrontFace, VkCompareOp,
# VkFormat of 1 to 4 floats).
cdef dict _TOPOLOGIES = {
    'points': 0, 'lines': 1, 'line_strip': 2, 'triangles': 3,
    'triangle_strip': 4}
cdef dict _BLENDS = {
    'alpha': (6, 7, 0, 1, 7, 0),
    'premultiplied': (1, 7, 0, 1, 7, 0),
    'add': (1, 1, 0, 1, 1, 0),
}
cdef dict _CULLS = {None: 0, 'none': 0, 'front': 1, 'back': 2}
cdef dict _FRONT_FACES = {'ccw': 0, 'cw': 1}
cdef int _COMPARE_LESS_OR_EQUAL = 3
cdef tuple _FLOAT_FORMATS = (100, 103, 106, 109)

cdef tuple _KINDS = (
    'input', 'uniform_block', 'storage_block', 'push_constants', 'sampler',
    'storage_image')
cdef tuple _BASES = ('float', 'int', 'uint', 'bool', 'bytes')
cdef tuple _BLOCK_KINDS = ('uniform_block', 'storage_block', 'push_constants')

# What a resource is to a draw.
cdef enum:
    _SLOT_OTHER
    _SLOT_BLOCK
    _SLOT_SAMPLER
    _SLOT_STORAGE_IMAGE

# What the host writes itself, into a block that has a member of the name.
cdef enum:
    _HOST_TIME_INFO
    _HOST_RES
    _HOST_MOUSE_INFO
    _HOST_TIME
    _HOST_RESOLUTION
    _HOST_MOUSE
    _HOST_PROJECTION
    _HOST_MODELVIEW
    _HOST_OPACITY

cdef dict _HOST_NAMES = {
    'timeInfo': _HOST_TIME_INFO, 'res': _HOST_RES,
    'mouseInfo': _HOST_MOUSE_INFO, 'time': _HOST_TIME,
    'resolution': _HOST_RESOLUTION, 'mouse': _HOST_MOUSE,
    'projection_mat': _HOST_PROJECTION, 'modelview_mat': _HOST_MODELVIEW,
    'opacity': _HOST_OPACITY}

# What has to be asked for, for the values a shader's blocks take.
cdef enum:
    _WANTS_SIZE = 1
    _WANTS_CLOCK = 2
    _WANTS_POINTER = 4
    _WANTS_KIVY = 8

# How a block is given its bytes.
cdef enum:
    _GIVEN_PACKS
    _GIVEN_AS_IS
    _GIVEN_COPIED

# The canvases being drawn into and the contexts in use, innermost last.
cdef list _canvas_stack = []
cdef list _context_stack = []


SpirvSource = Union[str, PathLike, bytes, bytearray, memoryview]
ShaderSource = Union[SpirvSource, tuple[SpirvSource, str]]
BytesLike = Union[bytes, bytearray, memoryview, array, 'ShaderBuffer']
TextureSource = Union[Texture, 'VkImage', 'VkCanvas']
TextureGiven = Union[TextureSource, Sequence[Union[TextureSource, None]]]
Rect = tuple[float, float, float, float]
BlendFactors = tuple[int, int, int, int, int, int]
Blend = Union[Literal['alpha', 'premultiplied', 'add', 'none'], BlendFactors]
Mode = Literal[
    'points', 'lines', 'line_strip', 'triangles', 'triangle_strip']
Member = TypedDict('Member', {
    'name': str, 'offset': int, 'base': str, 'rows': int, 'columns': int,
    'count': int, 'array_stride': int, 'matrix_stride': int,
    'row_major': bool})
Resource = TypedDict('Resource', {
    'index': int, 'kind': str, 'name': str, 'type_name': str, 'set': int,
    'binding': int, 'location': int, 'format': int, 'count': int,
    'size': int, 'stride': int, 'members': tuple[Member, ...]})


cdef str _error():
    return _api.last_error().decode('utf-8', 'replace')


cdef str _label(dict resource):
    return resource['name'] or resource['type_name']


cdef int _host_count(int what) noexcept:
    # How many floats the host has for it.
    if what == _HOST_PROJECTION or what == _HOST_MODELVIEW:
        return 16
    if what == _HOST_RESOLUTION or what == _HOST_MOUSE:
        return 2
    if what == _HOST_TIME or what == _HOST_OPACITY:
        return 1
    return 4


cdef int _host_wants(int what) noexcept:
    if what == _HOST_TIME_INFO or what == _HOST_TIME:
        return _WANTS_CLOCK
    if what == _HOST_MOUSE_INFO or what == _HOST_MOUSE:
        return _WANTS_POINTER
    if what == _HOST_RES or what == _HOST_RESOLUTION:
        return _WANTS_SIZE
    return _WANTS_KIVY


@runtime_checkable
class ShaderInput(Protocol):
    def packed_size(self) -> int | None:
        ...

    def pack(self, buffer: ShaderBuffer) -> None:
        ...


def spirv_assemble(text: str | bytes) -> bytes:
    cdef bytes source = text.encode('utf-8') if isinstance(text, str) \
        else bytes(text)
    cdef uint32_t *words = NULL
    cdef size_t count = 0
    _vulkan_init()
    if not _api.assemble(source, len(source), &words, &count):
        raise ValueError('spirv_assemble: ' + _error())
    try:
        return (<const char *>words)[:count * 4]
    finally:
        _api.release_words(words)


cdef bytes _spirv_bytes(source):
    cdef bytes data
    if isinstance(source, (str, PathLike)):
        name = fspath(source)
        with open(resource_find(name) or name, 'rb') as stream:
            data = stream.read()
    else:
        data = bytes(memoryview(source))
    if len(data) < 20 or len(data) % 4:
        raise ValueError('VkShader: not SPIR-V: {} bytes'.format(len(data)))
    return data


# The lists of numbers a ShaderBuffer packs, and the arrays that hold
# such numbers as they are packed.
cdef enum:
    _LIST_FLOATS
    _LIST_INTS
    _LIST_UINTS

cdef tuple _LIST_CODES = ('f', 'i', 'I')


cdef class ShaderBuffer:
    def __cinit__(self, *args: object, **kwargs: object) -> None:
        self._data = NULL
        self._size = 0
        self._position = 0
        self._capacity = 0
        self._exports = 0
        self._locked = False

    def __init__(self, size: int = 0) -> None:
        self._resize(size)

    def __dealloc__(self) -> None:
        PyMem_Free(self._data)
        self._data = NULL

    cdef int _reserve(self, Py_ssize_t capacity) except -1:
        # Room for `capacity` bytes, in one piece that stays where it is
        # until more is asked for.
        cdef char *data
        if capacity <= self._capacity and self._data != NULL:
            return 0
        if self._exports:
            raise BufferError(
                'ShaderBuffer: it cannot be given more room while a '
                'memoryview of it is held')
        capacity = max(capacity, 16)
        data = <char *>PyMem_Realloc(self._data, capacity)
        if data == NULL:
            raise MemoryError()
        self._data = data
        self._capacity = capacity
        return 0

    cdef int _resize(self, Py_ssize_t size) except -1:
        if size < 0:
            raise ValueError('ShaderBuffer: a size is not negative')
        if size == self._size and self._data != NULL:
            return 0
        if self._exports:
            raise BufferError(
                'ShaderBuffer: its size cannot change while a memoryview '
                'of it is held')
        if size > self._capacity or self._data == NULL:
            # Twice what it had, so that a list that grows one element at
            # a time is not moved each time.
            self._reserve(max(size, self._capacity * 2))
        if size > self._size:
            memset(self._data + self._size, 0, size - self._size)
        self._size = size
        return 0

    def __getbuffer__(self, Py_buffer *view, int flags):
        PyBuffer_FillInfo(view, self, self._data, self._size, 0, flags)
        self._exports += 1

    def __releasebuffer__(self, Py_buffer *view):
        self._exports -= 1

    def __len__(self) -> int:
        return self._size

    @property
    def size(self) -> int:
        return self._size

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def block_size(self) -> int:
        return 0 if self._resource is None else self._resource['size']

    @property
    def stride(self) -> int:
        return 0 if self._resource is None else self._resource['stride']

    @property
    def members(self) -> tuple[Member, ...]:
        return () if self._resource is None else self._resource['members']

    def offset_of(self, name: str) -> int:
        for member in self.members:
            if member['name'] == name:
                return member['offset']
        raise KeyError(
            'ShaderBuffer: no member called "{}" among: {}'.format(
                name, ', '.join(m['name'] for m in self.members)
                or 'none'))

    def resize(self, size: int) -> None:
        if self._locked and size != self._size:
            raise ValueError(
                'ShaderBuffer: its size is the {} bytes packed_size() '
                'gave'.format(self._size))
        self._resize(size)

    def reserve(self, capacity: int) -> None:
        self._reserve(capacity)

    cdef char *_room(
            self, Py_ssize_t alignment, Py_ssize_t size) except NULL:
        # Where the next value goes: the position moved up to where the
        # alignment of the value puts it, what is skipped zeroed, and the
        # buffer made longer when it ends before the value does.
        cdef Py_ssize_t at = self._position
        cdef Py_ssize_t rest = at % alignment
        cdef Py_ssize_t end
        if rest:
            at += alignment - rest
        end = at + size
        if end > self._size:
            if self._locked:
                raise ValueError(
                    'ShaderBuffer: {} bytes at {} end after the {} bytes '
                    'packed_size() gave'.format(size, at, self._size))
            self._resize(end)
        if at > self._position:
            memset(self._data + self._position, 0, at - self._position)
        self._position = end
        return self._data + at

    cdef int _pack_list(self, object values, int kind) except -1:
        # Numbers of 4 bytes, one after the other.
        cdef Py_ssize_t count, index, at
        cdef c_array.array numbers
        cdef float real
        cdef int32_t whole
        cdef uint32_t natural
        if isinstance(values, array) and values.itemsize == 4 and \
                values.typecode == _LIST_CODES[kind]:
            numbers = values
            count = len(numbers)
            memcpy(self._room(4, count * 4), numbers.data.as_voidptr,
                   count * 4)
            return 0
        count = len(values)
        memset(self._room(4, count * 4), 0, count * 4)
        at = self._position - count * 4
        # It stays where it is while the values are read.
        self._exports += 1
        try:
            index = 0
            for value in values:
                if index == count:
                    break
                if kind == _LIST_FLOATS:
                    real = value
                    memcpy(self._data + at + index * 4, &real, 4)
                elif kind == _LIST_INTS:
                    whole = value
                    memcpy(self._data + at + index * 4, &whole, 4)
                else:
                    natural = value
                    memcpy(self._data + at + index * 4, &natural, 4)
                index += 1
        finally:
            self._exports -= 1
        return 0

    @property
    def position(self) -> int:
        return self._position

    @position.setter
    def position(self, position: int) -> None:
        if position < 0:
            raise ValueError('ShaderBuffer: a position is not negative')
        self._position = position

    def align(self, boundary: int) -> None:
        if boundary < 1:
            raise ValueError(
                'ShaderBuffer: a boundary is 1 or more, not {}'.format(
                    boundary))
        self._room(boundary, 0)

    def pack(
            self, format: Union[struct.Struct, str],
            *values: Union[float, int, bytes]) -> None:
        # One call of the struct module for all the values, where the
        # buffer is at.
        cdef Py_ssize_t size
        cdef Py_ssize_t at = self._position
        cdef Py_ssize_t before = self._size
        cdef bint named = isinstance(format, str)
        size = struct.calcsize(format) if named else format.size
        self._room(1, size)
        try:
            if named:
                struct.pack_into(format, self, at, *values)
            else:
                format.pack_into(self, at, *values)
        except BaseException:
            self._position = at
            self._size = before
            raise

    def pack_floats(self, values: Sequence[float]) -> None:
        self._pack_list(values, _LIST_FLOATS)

    def pack_ints(self, values: Sequence[int]) -> None:
        self._pack_list(values, _LIST_INTS)

    def pack_uints(self, values: Sequence[int]) -> None:
        self._pack_list(values, _LIST_UINTS)

    def pack_bytes(self, data: BytesLike, alignment: int = 1) -> None:
        cdef Py_buffer view
        if alignment < 1:
            raise ValueError(
                'ShaderBuffer: an alignment is 1 or more, not {}'.format(
                    alignment))
        PyObject_GetBuffer(data, &view, PyBUF_SIMPLE)
        try:
            memcpy(self._room(alignment, view.len), view.buf, view.len)
        finally:
            PyBuffer_Release(&view)


cdef ShaderBuffer _buffer_for(dict resource):
    # The buffer of a block, as long as the block is declared.
    cdef ShaderBuffer buffer = ShaderBuffer.__new__(ShaderBuffer)
    buffer._resource = resource
    buffer._resize(resource['size'])
    return buffer


cdef tuple _HOLDERS = (EventDispatcher, list, tuple, dict)


cdef int _packers(value, list found, set seen) except -1:
    # The EventDispatchers that pack, in `value`: itself, and what its
    # properties hold, alone or in a list, a tuple or a dict, all the way
    # down. Their properties are what the bytes are packed from.
    if isinstance(value, EventDispatcher):
        if id(value) in seen or not callable(getattr(value, 'pack', None)):
            return 0
        seen.add(id(value))
        found.append(value)
        for name in value.properties():
            held = getattr(value, name)
            if isinstance(held, _HOLDERS):
                _packers(held, found, seen)
        return 0
    for held in (value.values() if isinstance(value, dict) else value):
        if isinstance(held, _HOLDERS):
            _packers(held, found, seen)
    return 0


cdef class _Watch:
    # What the properties of an input are bound to, for an input that is an
    # EventDispatcher: when one changes, the shader is to pack the input
    # again, which it does once, at its next draw, however many changed.
    #
    # The properties hold this, and this holds the shader and what the
    # shader keeps of the input weakly: an input keeps no shader alive.
    # When the shader lets go of what it keeps, for another input or
    # because the shader goes, the properties are unbound. That is asked
    # of the weak reference and not done in a __dealloc__, where an input
    # that goes at the same time may be taken apart already.
    cdef object shader
    cdef object given
    cdef bint stale
    cdef list watched
    cdef list bound

    def __call__(self, *largs: object) -> None:
        cdef VkShader shader = self.shader()
        if shader is not None and not self.stale:
            self.stale = True
            shader._stale = True
            shader._changed()

    def gone(self, reference: object) -> None:
        self.release()
        self.given = None

    cdef int watch(self, value) except -1:
        # Binds to every property of the input and of what packs in it,
        # unless those are the ones bound already: a list that has another
        # element since is why this is asked before every pack.
        cdef list found = []
        cdef Py_ssize_t index
        _packers(value, found, set())
        if self.watched is not None and len(found) == len(self.watched):
            for index in range(len(found)):
                if found[index] is not self.watched[index]:
                    break
            else:
                return 0
        self.release()
        self.watched = found
        self.bound = []
        for dispatcher in found:
            for prop in dispatcher.properties().values():
                self.bound.append(
                    (dispatcher, prop, prop.fbind(dispatcher, self, 0)))
        return 0

    cdef int release(self) except -1:
        cdef list bound = self.bound
        self.bound = None
        self.watched = None
        if bound is not None:
            for dispatcher, prop, uid in bound:
                prop.unbind_uid(dispatcher, uid)
        return 0


cdef class _Given:
    # What a block was given, and the bytes it is bound to at a draw. Read
    # when it is given, at VkShader.update() and, for an object with
    # properties, before the draw that follows a change of one.
    cdef object value
    cdef dict resource
    cdef int mode
    cdef ShaderBuffer buffer
    cdef object data
    cdef _Watch watch
    cdef object __weakref__

    cdef int load(self) except -1:
        cdef dict resource = self.resource
        cdef ShaderBuffer buffer
        if self.mode == _GIVEN_PACKS:
            if self.watch is not None:
                self.watch.watch(self.value)
            # Into a buffer that is kept, from its start: of the size the
            # object says, or, when it leaves that to the shader, as long
            # as the block is declared and longer by what the object
            # packs past that.
            size = self.value.packed_size()
            buffer = self.buffer
            if buffer is None:
                buffer = _buffer_for(resource)
                self.buffer = buffer
            buffer._locked = False
            if size is not None:
                if not isinstance(size, int) or size < 0:
                    raise TypeError(
                        'VkShader: packed_size() of {} is a number of bytes '
                        'or None, not {!r}'.format(
                            type(self.value).__name__, size))
                buffer._resize(max(size, resource['size']))
                buffer._locked = True
            else:
                buffer._resize(resource['size'])
            buffer._position = 0
            self.value.pack(buffer)
            self.data = buffer
            if self.watch is not None:
                self.watch.stale = False
        elif self.mode == _GIVEN_COPIED:
            self.data = bytes(memoryview(self.value))
        if resource['kind'] != 'storage_block' and \
                len(self.data) > resource['size']:
            raise ValueError(
                'VkShader: {} bytes for "{}", which holds {}'.format(
                    len(self.data), _label(resource), resource['size']))
        return 0


cdef _Given _given(value, dict resource, VkShader shader):
    cdef _Given given = _Given.__new__(_Given)
    given.value = value
    given.resource = resource
    if isinstance(value, (bytes, bytearray, ShaderBuffer)):
        # Bound as it is: what is written into it since is drawn with.
        given.mode = _GIVEN_AS_IS
        given.data = value
    elif isinstance(value, ShaderInput):
        given.mode = _GIVEN_PACKS
        if isinstance(value, EventDispatcher):
            given.watch = _Watch.__new__(_Watch)
            given.watch.shader = ref(shader)
            given.watch.given = ref(given, given.watch.gone)
    else:
        try:
            memoryview(value)
        except TypeError:
            raise TypeError(
                'VkShader: "{}" takes a ShaderInput (packed_size() and '
                'pack()), a ShaderBuffer or bytes, not {}'.format(
                    _label(resource), type(value).__name__)) from None
        given.mode = _GIVEN_COPIED
    given.load()
    return given


cdef class _Upright:
    # A texture of Kivy's as the picture it is, its top row first and all
    # of it: a copy, for a texture that is stored the other way round or is
    # a region of a larger one. Made again when the shader is told that
    # what it is given changed, and once in every frame the shader draws
    # in, for a texture that is drawn into.
    cdef VkImage image
    cdef Texture texture
    cdef long frame
    cdef bint fresh


cdef int _check_texture(source) except -1:
    if source is not None and \
            not isinstance(source, (VkImage, VkCanvas, Texture)):
        raise TypeError(
            'VkShader: a texture is a VkImage, a VkCanvas or a Texture of '
            'Kivy, not {}'.format(type(source).__name__))
    return 0


cdef class VkImage:
    def __cinit__(self, *args: object, **kwargs: object) -> None:
        self._target = NULL

    def __init__(
            self, width: int, height: int, depth_stencil: bool = False
    ) -> None:
        _vulkan_init()
        self._width = width
        self._height = height
        self._target = _api.target_create(
            self._width, self._height, 1 if depth_stencil else 0)
        if self._target == NULL:
            raise RuntimeError('VkImage: ' + _error())

    def __dealloc__(self) -> None:
        if self._target != NULL:
            _api.target_destroy(self._target)
            self._target = NULL

    @property
    def width(self) -> int:
        return self._width

    @property
    def height(self) -> int:
        return self._height

    @property
    def size(self) -> tuple[int, int]:
        return self._width, self._height

    @property
    def pixels(self) -> bytes:
        cdef bytes data = PyBytes_FromStringAndSize(
            NULL, <Py_ssize_t>self._width * self._height * 4)
        if not _api.target_read(self._target, PyBytes_AS_STRING(data)):
            raise RuntimeError('VkImage: ' + _error())
        return data

    def clear(self, color: Sequence[float] = (0., 0., 0., 0.)) -> None:
        cdef float values[4]
        cdef int index
        for index in range(4):
            values[index] = color[index]
        _api.target_clear(self._target, values)


cdef class VkShader:
    def __cinit__(self, *args: object, **kwargs: object) -> None:
        self._program = NULL
        self._bindings = NULL
        self._kinds = NULL
        self._counts = NULL
        self._members = NULL
        self._capacity = 0
        self._resource_count = 0
        self._member_count = 0
        self._wants = 0
        self._stale = False
        self._input_index = -1
        self._content_index = -1
        self._content_slot = -1

    def __init__(
            self, *sources: ShaderSource,
            input: ShaderInput | BytesLike | None = None,
            textures: Mapping[str, TextureGiven] | None = None,
            animated: bool = False,
            input_block: str | int | None = None) -> None:
        cdef vkgl_module *modules
        cdef int count = len(sources)
        cdef int index
        cdef bytes data, name
        cdef list keep = []
        if count == 0:
            raise ValueError('VkShader: no SPIR-V was given')
        _vulkan_init()
        modules = <vkgl_module *>malloc(count * sizeof(vkgl_module))
        if modules == NULL:
            raise MemoryError()
        try:
            for index in range(count):
                source = sources[index]
                entry = None
                if isinstance(source, tuple):
                    source, entry = source
                data = _spirv_bytes(source)
                keep.append(data)
                modules[index].words = <const uint32_t *><const char *>data
                modules[index].word_count = len(data) // 4
                modules[index].entry = NULL
                if entry is not None:
                    name = entry.encode('utf-8')
                    keep.append(name)
                    modules[index].entry = name
            self._program = _api.program_create(modules, count)
        finally:
            free(modules)
        if self._program == NULL:
            raise ValueError('VkShader: ' + _error())

        self._blocks = {}
        self._users = WeakSet()
        self._reflect()
        if input_block is not None:
            self._input_index = self._find(input_block, _BLOCK_KINDS)
        self._animated = bool(animated)
        self._plan()
        self.input = input
        if textures:
            for key, value in textures.items():
                self.set_texture(key, value)

    def __dealloc__(self) -> None:
        if self._bindings != NULL:
            free(self._bindings)
            self._bindings = NULL
        if self._kinds != NULL:
            free(self._kinds)
            self._kinds = NULL
        if self._counts != NULL:
            free(self._counts)
            self._counts = NULL
        if self._members != NULL:
            free(self._members)
            self._members = NULL
        if self._program != NULL:
            _api.program_destroy(self._program)
            self._program = NULL

    cdef int _reflect(self) except -1:
        cdef const vkgl_resource *resource
        cdef const vkgl_member *member
        cdef HostMember *entry
        cdef uint32_t local_size[3]
        cdef int index, count, total, size, fit
        cdef int capacity = 0
        cdef list resources = []
        cdef list blocks = []
        cdef list plain = []
        self._compute = _api.program_is_compute(self._program) != 0
        self._fullscreen = _api.program_is_fullscreen(self._program) != 0
        _api.program_local_size(self._program, local_size)
        for index in range(3):
            self._local[index] = max(local_size[index], 1)
        self._local_size = (local_size[0], local_size[1], local_size[2])

        count = _api.program_resource_count(self._program)
        total = _api.program_member_count(self._program)
        self._kinds = <int *>calloc(max(count, 1), sizeof(int))
        self._counts = <int *>calloc(max(count, 1), sizeof(int))
        self._members = <HostMember *>calloc(
            max(total, 1), sizeof(HostMember))
        if self._kinds == NULL or self._counts == NULL or \
                self._members == NULL:
            raise MemoryError()
        self._resource_count = count
        self._data = [None] * count
        self._host_buffers = [None] * count
        self._samplers = [None] * count
        self._copies = [None] * count

        for index in range(count):
            resource = _api.program_resource(self._program, index)
            if resource.kind == VKGL_SAMPLER:
                self._kinds[index] = _SLOT_SAMPLER
            elif resource.kind == VKGL_STORAGE_IMAGE:
                self._kinds[index] = _SLOT_STORAGE_IMAGE
            elif resource.kind == VKGL_INPUT:
                self._kinds[index] = _SLOT_OTHER
            else:
                self._kinds[index] = _SLOT_BLOCK
            self._counts[index] = resource.count
            capacity += resource.count \
                if resource.kind == VKGL_SAMPLER else 1
            resources.append({
                'index': index,
                'kind': _KINDS[resource.kind],
                'name': resource.name.decode('utf-8', 'replace'),
                'type_name': resource.type_name.decode('utf-8', 'replace'),
                'set': resource.set,
                'binding': resource.binding,
                'location': resource.location,
                'format': resource.format,
                'count': resource.count,
                'size': resource.size,
                'stride': resource.stride,
                'members': [],
            })
        for index in range(total):
            member = _api.program_member(self._program, index)
            name = member.name.decode('utf-8', 'replace')
            resources[member.resource]['members'].append({
                'name': name,
                'offset': member.offset,
                'base': _BASES[member.base],
                'rows': member.rows,
                'columns': member.columns,
                'count': member.count,
                'array_stride': member.array_stride,
                'matrix_stride': member.matrix_stride,
                'row_major': bool(member.row_major),
            })
            # What the host writes into it, and where, worked out once.
            what = _HOST_NAMES.get(name)
            if what is None or member.base != VKGL_FLOAT:
                continue
            size = resources[member.resource]['size']
            entry = &self._members[self._member_count]
            memset(entry, 0, sizeof(HostMember))
            entry.resource = member.resource
            entry.what = what
            entry.offset = member.offset
            if member.columns > 1:
                # A matrix comes column by column; the block may want rows.
                if _host_count(what) != 16:
                    continue
                entry.row_major = member.row_major != 0
                entry.vectors = min(
                    member.rows if entry.row_major else member.columns, 4)
                entry.width = min(
                    member.columns if entry.row_major else member.rows, 4)
                entry.stride = member.matrix_stride
                fit = 0
                while fit < entry.vectors and member.offset + \
                        fit * entry.stride + entry.width * 4 <= size:
                    fit += 1
                entry.vectors = fit
                if fit == 0:
                    continue
            else:
                entry.count = min(_host_count(what), member.rows)
                if entry.count < 1 or \
                        member.offset + entry.count * 4 > size:
                    continue
            if self._host_buffers[member.resource] is None:
                self._host_buffers[member.resource] = _buffer_for(
                    resources[member.resource])
            self._member_count += 1

        for item in resources:
            item['members'] = tuple(item['members'])
            if item['kind'] not in _BLOCK_KINDS:
                continue
            blocks.append(item)
            if not any(m['name'] in _HOST_NAMES for m in item['members']):
                plain.append(item)
        self._resources = tuple(resources)

        # The block the input is for: the one called as PySpirv calls it,
        # else the only storage buffer, else the only block the host does
        # not write itself.
        for item in blocks:
            if item['name'] in ('uInput', 'uArgs'):
                self._input_index = item['index']
                break
        else:
            storage = [b for b in blocks if b['kind'] == 'storage_block']
            if len(storage) == 1:
                self._input_index = storage[0]['index']
            elif len(plain) == 1:
                self._input_index = plain[0]['index']

        # The sampler a canvas hands its image to.
        for item in resources:
            if item['kind'] == 'sampler' and item['name'] == 'uContent':
                self._content_index = item['index']

        self._capacity = max(capacity, 1)
        self._bindings = <vkgl_binding *>malloc(
            self._capacity * sizeof(vkgl_binding))
        if self._bindings == NULL:
            raise MemoryError()
        return 0

    cdef int _find(self, name, tuple kinds) except -2:
        # The index of the resource called `name`, by the variable's name,
        # the block type's or, for a texture, the parameter's.
        cdef dict resource
        if isinstance(name, int):
            if 0 <= name < len(self._resources) and \
                    self._resources[name]['kind'] in kinds:
                return name
            raise KeyError(name)
        for resource in self._resources:
            if resource['kind'] not in kinds:
                continue
            if name in (resource['name'], resource['type_name']) or \
                    resource['name'] == 'uTex_' + name:
                return resource['index']
        raise KeyError(
            'VkShader: nothing called "{}" among: {}'.format(
                name, ', '.join(
                    _label(r) for r in self._resources
                    if r['kind'] in kinds) or 'nothing'))

    cdef int _plan(self) except -1:
        # What every block is bound to at a draw, and what the host has to
        # ask for: worked out when what the shader is given changes.
        cdef int index
        cdef int wants = 0
        cdef HostMember *member
        cdef _Given given
        cdef _Upright copy
        for index in range(self._resource_count):
            if self._kinds[index] == _SLOT_SAMPLER:
                # What a texture holds may be what changed.
                if self._copies[index] is not None:
                    for copy in self._copies[index]:
                        if copy is not None:
                            copy.fresh = False
                continue
            if self._kinds[index] != _SLOT_BLOCK:
                continue
            data = self._host_buffers[index]
            given = None
            if index == self._input_index:
                given = self._input_given
            if given is None and self._blocks:
                given = self._blocks.get(index)
            if given is not None:
                data = given.data
            self._data[index] = data
        for index in range(self._member_count):
            member = &self._members[index]
            data = self._host_buffers[member.resource]
            member.active = data is not None and \
                self._data[member.resource] is data
            if member.active:
                wants |= _host_wants(member.what)
        self._wants = wants
        # The picture of a canvas goes to the sampler called for it, else
        # to the first one without a texture.
        self._content_slot = self._content_index
        if self._content_slot < 0:
            for index in range(self._resource_count):
                if self._kinds[index] == _SLOT_SAMPLER and \
                        self._samplers[index] is None:
                    self._content_slot = index
                    break
        return 0

    cdef void _changed(self):
        # What the shader is given has changed: its canvases draw again.
        cdef VkCanvas canvas
        for canvas in tuple(self._users):
            canvas._shader_changed(self)

    @property
    def kind(self) -> Literal['graphics', 'compute']:
        return 'compute' if self._compute else 'graphics'

    @property
    def local_size(self) -> tuple[int, int, int]:
        return self._local_size

    @property
    def resources(self) -> tuple[Resource, ...]:
        return self._resources

    @property
    def input(self) -> ShaderInput | BytesLike | None:
        return self._input

    @input.setter
    def input(self, value: ShaderInput | BytesLike | None) -> None:
        cdef _Given given = None
        if value is not None:
            if self._input_index < 0:
                raise ValueError(
                    'VkShader: the shader has no block for an input (or '
                    'more than one: name it with input_block)')
            given = _given(
                value, self._resources[self._input_index], self)
        self._input = value
        self._input_given = given
        self._plan()
        self._changed()

    @property
    def input_block(self) -> Resource | None:
        if self._input_index < 0:
            return None
        return self._resources[self._input_index]

    @input_block.setter
    def input_block(self, name: str | int | None) -> None:
        cdef int index = -1 if name is None else \
            self._find(name, _BLOCK_KINDS)
        cdef _Given given = None
        if self._input is not None:
            if index < 0:
                raise ValueError(
                    'VkShader: the input has to have a block to go into')
            given = _given(self._input, self._resources[index], self)
        self._input_index = index
        self._input_given = given
        self._plan()
        self._changed()

    @property
    def animated(self) -> bool:
        return self._animated

    @animated.setter
    def animated(self, value: bool) -> None:
        self._animated = bool(value)
        self._changed()

    @property
    def textures(self) -> dict[str, TextureGiven]:
        return {
            self._resources[index]['name']: value
            for index, value in enumerate(self._samplers)
            if value is not None}

    def set_texture(self, name: str | int, texture: TextureGiven | None
                    ) -> None:
        cdef int index = self._find(name, ('sampler',))
        if isinstance(texture, (list, tuple)):
            texture = tuple(texture)
            for source in texture:
                _check_texture(source)
        else:
            _check_texture(texture)
        self._samplers[index] = texture
        self._copies[index] = None
        self._plan()
        self._changed()

    def set_block(self, name: str | int,
                  data: ShaderInput | BytesLike | None) -> None:
        cdef int index = self._find(name, _BLOCK_KINDS)
        if data is None:
            self._blocks.pop(index, None)
        else:
            self._blocks[index] = _given(
                data, self._resources[index], self)
        self._plan()
        self._changed()

    def update(self) -> None:
        cdef _Given given
        if self._input_given is not None:
            given = self._input_given
            given.load()
        if self._blocks:
            for given in self._blocks.values():
                given.load()
        self._stale = False
        self._plan()
        self._changed()

    cdef int _repack(self) except -1:
        # What has a property that changed since it was packed packs again,
        # into the buffer it has. Left to be done when that fails.
        cdef _Given given
        if self._input_given is not None:
            given = self._input_given
            if given.watch is not None and given.watch.stale:
                given.load()
        if self._blocks:
            for given in self._blocks.values():
                if given.watch is not None and given.watch.stale:
                    given.load()
        self._stale = False
        return 0

    cdef void _write_host(self, const HostValues *host) noexcept:
        # The host's values into the blocks that take them: straight into
        # the bytes those blocks are bound to.
        cdef HostMember *member
        cdef const float *source
        cdef char *base
        cdef float part[4]
        cdef int index, vector, item
        for index in range(self._member_count):
            member = &self._members[index]
            if not member.active:
                continue
            if member.what == _HOST_TIME_INFO or member.what == _HOST_TIME:
                source = &host.time_info[0]
            elif member.what == _HOST_RES or \
                    member.what == _HOST_RESOLUTION:
                source = &host.res[0]
            elif member.what == _HOST_MOUSE_INFO or \
                    member.what == _HOST_MOUSE:
                source = &host.mouse_info[0]
            elif member.what == _HOST_PROJECTION:
                source = &host.projection[0]
            elif member.what == _HOST_MODELVIEW:
                source = &host.modelview[0]
            else:
                source = &host.opacity
            base = (<ShaderBuffer>PyList_GET_ITEM(
                self._host_buffers, member.resource))._data + member.offset
            if member.vectors == 0:
                memcpy(base, source, member.count * sizeof(float))
                continue
            for vector in range(member.vectors):
                for item in range(member.width):
                    part[item] = source[item * 4 + vector] \
                        if member.row_major else source[vector * 4 + item]
                memcpy(base + vector * member.stride, part,
                       member.width * sizeof(float))

    cdef VkImage _upright(self, int index, int element, Texture texture):
        # The image a sampler is given for a texture that cannot be handed
        # over as it is stored.
        cdef list copies = self._copies[index]
        cdef _Upright copy
        cdef float place[4]
        cdef long frame = Clock.frames
        if copies is None:
            copies = [None] * max(self._counts[index], 1)
            self._copies[index] = copies
        copy = copies[element]
        if copy is None:
            copy = _Upright.__new__(_Upright)
            copies[element] = copy
        if copy.image is None or copy.texture is not texture or \
                copy.image._width != max(texture._width, 1) or \
                copy.image._height != max(texture._height, 1):
            copy.image = VkImage(
                max(texture._width, 1), max(texture._height, 1))
            copy.texture = texture
            copy.fresh = False
        if not copy.fresh or copy.frame != frame:
            # Kivy draws the texture with (uvx, uvy) at the bottom left of
            # the picture and (uvx + uvw, uvy + uvh) at its top right.
            place[0] = texture._uvw
            place[1] = -texture._uvh
            place[2] = texture._uvx
            place[3] = texture._uvy + texture._uvh
            if not _api.copy_texture(
                    copy.image._target, texture._id, place):
                raise RuntimeError('VkShader: ' + _error())
            copy.frame = frame
            copy.fresh = True
        return copy.image

    cdef int fill(
            self, const int *px, VkImage content, VkImage output) except -1:
        # The bindings of one draw or dispatch over the pixels `px`, in
        # self._bindings: the bytes of the blocks, the textures, and what
        # the canvas lends (`content` to sample, `output` to write). Returns
        # how many there are. Nothing is made here: the bytes are the ones
        # kept since they were given, packed again first when a property
        # of what they were packed from changed.
        cdef HostValues host
        cdef int count = 0
        cdef int index, element, kind
        cdef vkgl_binding *binding
        cdef Texture texture
        cdef RenderContext context
        cdef object data, given, source
        if self._stale:
            self._repack()
        if self._wants:
            _host_values(self._wants, px, &host)
            self._write_host(&host)
        for index in range(self._resource_count):
            kind = self._kinds[index]
            if kind == _SLOT_BLOCK:
                data = <object>PyList_GET_ITEM(self._data, index)
                if data is None:
                    continue
                binding = &self._bindings[count]
                memset(binding, 0, sizeof(vkgl_binding))
                binding.resource = index
                if isinstance(data, ShaderBuffer):
                    binding.data = (<ShaderBuffer>data)._data
                    binding.size = (<ShaderBuffer>data)._size
                elif isinstance(data, bytes):
                    binding.data = PyBytes_AS_STRING(data)
                    binding.size = PyBytes_GET_SIZE(data)
                else:
                    binding.data = PyByteArray_AS_STRING(data)
                    binding.size = PyByteArray_GET_SIZE(data)
                count += 1
            elif kind == _SLOT_SAMPLER:
                given = <object>PyList_GET_ITEM(self._samplers, index)
                if given is None and content is not None and \
                        index == self._content_slot:
                    given = content
                if given is None:
                    continue
                for element in range(self._counts[index]):
                    source = given
                    if isinstance(given, tuple):
                        source = (<tuple>given)[element] \
                            if element < len(<tuple>given) else None
                    if isinstance(source, VkCanvas):
                        source = (<VkCanvas>source)._image
                    if source is None:
                        continue
                    binding = &self._bindings[count]
                    memset(binding, 0, sizeof(vkgl_binding))
                    binding.resource = index
                    binding.element = element
                    if isinstance(source, VkImage):
                        binding.target = (<VkImage>source)._target
                    else:
                        texture = <Texture>source
                        if texture.flags:
                            # Never used yet: Kivy gives it its storage and
                            # pixels when it binds it, so that happens now,
                            # and Kivy gets back the texture it had.
                            texture.bind()
                            context = getActiveContext()
                            if context is not None and \
                                    0 in context.bind_texture:
                                context.set_texture(
                                    0, context.bind_texture[0])
                        if texture._uvx == 0. and texture._uvy == 1. and \
                                texture._uvw == 1. and texture._uvh == -1.:
                            # Stored as the picture it is: its top row
                            # first, and all of it.
                            binding.texture = texture._id
                        else:
                            binding.target = self._upright(
                                index, element, texture)._target
                    count += 1
            elif kind == _SLOT_STORAGE_IMAGE:
                if output is None:
                    raise ValueError(
                        'VkShader: "{}" is an image the shader writes, which '
                        'only a compute pass over a canvas has'.format(
                            self._resources[index]['name']))
                binding = &self._bindings[count]
                memset(binding, 0, sizeof(vkgl_binding))
                binding.resource = index
                binding.target = output._target
                count += 1
        return count


cdef void _projection_for(
        Matrix projection, const int *viewport, const int *px,
        float *out) noexcept:
    # Kivy's projection puts its clip space over GL's viewport, y up, depth
    # -1...1. The same for the rectangle `px` in Vulkan's clip space: y
    # down, depth 0...1.
    cdef double scale_x = <double>viewport[2] / px[2]
    cdef double scale_y = <double>viewport[3] / px[3]
    cdef double move_x = \
        (2. * (viewport[0] - px[0]) + viewport[2]) / px[2] - 1.
    cdef double move_y = \
        (2. * (viewport[1] - px[1]) + viewport[3]) / px[3] - 1.
    cdef int column
    cdef double x, y, z, w
    for column in range(4):
        x = projection.mat[column * 4]
        y = projection.mat[column * 4 + 1]
        z = projection.mat[column * 4 + 2]
        w = projection.mat[column * 4 + 3]
        out[column * 4] = <float>(scale_x * x + move_x * w)
        out[column * 4 + 1] = <float>-(scale_y * y + move_y * w)
        out[column * 4 + 2] = <float>(.5 * z + .5 * w)
        out[column * 4 + 3] = <float>w


cdef int _host_values(int wants, const int *px, HostValues *host) except -1:
    # What the shader's blocks ask the host for, for a draw over `px`.
    cdef RenderContext context
    cdef Matrix matrix
    cdef int viewport[4]
    cdef int index
    cdef double mouse_x, mouse_y
    memset(host, 0, sizeof(HostValues))
    host.res[0] = px[2]
    host.res[1] = px[3]
    if wants & _WANTS_CLOCK:
        host.time_info[0] = Clock.get_boottime()
        host.time_info[1] = Clock.frametime
        host.time_info[2] = Clock.frames
    if wants & _WANTS_POINTER:
        window = EventLoop.window
        if window is not None:
            # In the pixels of the canvas, from its top left corner.
            position = window.mouse_pos
            mouse_x = position[0]
            mouse_y = position[1]
            host.mouse_info[0] = <float>(mouse_x - px[0])
            host.mouse_info[1] = <float>(px[1] + px[3] - mouse_y)
    if wants & _WANTS_KIVY:
        context = getActiveContext()
        if context is not None:
            _api.current_viewport(viewport)
            matrix = context.get_state('projection_mat')
            _projection_for(matrix, viewport, px, host.projection)
            matrix = context.get_state('modelview_mat')
            for index in range(16):
                host.modelview[index] = <float>matrix.mat[index]
            host.opacity = context.get_state('opacity')
    return 0


cdef int _blit(VkImage image, int *px) except -1:
    # The image as it is over the rectangle `px` of what is current. It
    # holds premultiplied colour, and is laid over what is there.
    if not _api.blit(image._target, px, NULL):
        raise RuntimeError('VkCanvas: ' + _error())
    return 0


cdef int _topology(str owner, mode) except -1:
    if mode not in _TOPOLOGIES:
        raise ValueError('{}: mode is one of {}'.format(
            owner, ', '.join(_TOPOLOGIES)))
    return _TOPOLOGIES[mode]


class _Tick:
    # Asks an animated canvas for a new frame at every frame of the Clock,
    # for as long as the canvas lives.
    def __init__(self, canvas: VkCanvas) -> None:
        self.canvas = ref(canvas)

    def __call__(self, dt: float) -> bool:
        canvas = self.canvas()
        if canvas is None:
            return False
        return canvas._on_frame()


cdef class VkInstruction(Instruction):
    cdef int apply(self) except -1:
        cdef VkRenderContext context = getActiveVkContext()
        if context is None:
            raise RuntimeError(
                '{}: drawn outside a VkRenderContext, which has the '
                'shader'.format(type(self).__name__))
        return self.vk_apply(context)

    cdef int vk_apply(self, VkRenderContext context) except -1:
        return 0


cdef class VkInstructionGroup(InstructionGroup):
    pass


cdef class VkCanvas(Canvas):
    def __init__(
            self, *, rect: Rect | None = None, **kwargs: object) -> None:
        self._post = []
        self._has_key = False
        self._passes_dirty = True
        self._clock_event = None
        Canvas.__init__(self, **kwargs)
        self.rect = rect

    @property
    def rect(self) -> Rect | None:
        return self._rect

    @rect.setter
    def rect(self, value: Sequence[float] | None) -> None:
        cdef int index
        if value is not None:
            value = tuple(float(number) for number in value)
            if len(value) != 4:
                raise ValueError('VkCanvas: rect is (x, y, width, height)')
        if value != self._rect:
            self._rect = value
            for index in range(4):
                self._rect_values[index] = \
                    value[index] if value is not None else 0.
            self.flag_update()

    @property
    def image(self) -> VkImage | None:
        return self._image

    @property
    def content(self) -> VkImage | None:
        return self._content

    @property
    def post_shaders(self) -> tuple[VkShader, ...]:
        return tuple(entry[0] for entry in self._post)

    def add_post_shader(
            self, shader: VkShader | ShaderSource, vertices: int = 6,
            instances: int = 1, *,
            input: ShaderInput | BytesLike | None = None,
            textures: Mapping[str, TextureGiven] | None = None,
            animated: bool = False,
            input_block: str | int | None = None) -> VkShader:
        if not isinstance(shader, VkShader):
            shader = VkShader(
                shader, input=input, textures=textures, animated=animated,
                input_block=input_block)
        elif input is not None or textures is not None or animated or \
                input_block is not None:
            raise ValueError(
                'VkCanvas: input, textures, animated and input_block make '
                'a shader of SPIR-V; a VkShader has them set on itself')
        self._post.append((shader, int(vertices), int(instances)))
        (<VkShader>shader)._users.add(self)
        self._touch()
        return shader

    def remove_post_shader(self, shader: VkShader) -> None:
        cdef list kept = [e for e in self._post if e[0] is not shader]
        if len(kept) == len(self._post):
            raise ValueError('VkCanvas: not a post shader of this canvas')
        self._post = kept
        if not self._uses(shader):
            (<VkShader>shader)._users.discard(self)
        self._touch()

    def clear_post_shaders(self) -> None:
        for shader in dict.fromkeys(self.post_shaders):
            self.remove_post_shader(shader)

    cdef bint _uses(self, VkShader shader):
        for entry in self._post:
            if entry[0] is shader:
                return True
        return False

    cdef void _shader_changed(self, VkShader shader):
        # What a shader of this canvas is given has changed.
        self._touch()

    cdef void _touch(self):
        # The image is to be made again from the content it has, and what
        # holds this canvas drawn again.
        self._passes_dirty = True
        if self.parent is not None:
            self.parent.flag_update()
        else:
            self.flag_update()

    cdef bint _is_animated(self):
        cdef VkShader shader
        for entry in self._post:
            shader = entry[0]
            if shader._animated:
                return True
        return False

    cdef void _animate(self):
        self._touch()

    def _on_frame(self) -> bool:
        if not self._is_animated():
            self._clock_event = None
            return False
        self._animate()
        return True

    cdef void _watch_clock(self):
        if self._clock_event is None and self._is_animated():
            self._clock_event = Clock.schedule_interval(_Tick(self), 0)

    cdef bint _place(self, int *px, int *viewport) except -1:
        # The rectangle of pixels this canvas is, in the pixels GL's
        # viewport is given in. False when there is nothing of it.
        cdef int current[4]
        cdef int index, corner
        cdef RenderContext context
        cdef Matrix projection, modelview
        cdef double m[16]
        cdef double x, y, w, clip_x, clip_y, pixel_x, pixel_y
        cdef double low_x = 0, low_y = 0, high_x = 0, high_y = 0
        if not _api.current_rect(current):
            return False
        _api.current_viewport(viewport)
        cdef double *rect = self._rect_values
        if self._rect is None:
            for index in range(4):
                px[index] = current[index]
            return px[2] > 0 and px[3] > 0
        context = getActiveContext()
        if context is None:
            # Nothing of Kivy's to place it by: the rectangle is in pixels.
            px[0] = <int>floor(rect[0] + .001)
            px[1] = <int>floor(rect[1] + .001)
            px[2] = <int>ceil(rect[2] - .001)
            px[3] = <int>ceil(rect[3] - .001)
        else:
            projection = context.get_state('projection_mat')
            modelview = context.get_state('modelview_mat')
            for index in range(16):
                m[index] = 0
            for index in range(4):
                for corner in range(4):
                    m[index * 4 + corner] = (
                        projection.mat[corner] * modelview.mat[index * 4] +
                        projection.mat[4 + corner] *
                        modelview.mat[index * 4 + 1] +
                        projection.mat[8 + corner] *
                        modelview.mat[index * 4 + 2] +
                        projection.mat[12 + corner] *
                        modelview.mat[index * 4 + 3])
            for corner in range(4):
                x = rect[0] + (rect[2] if corner & 1 else 0.)
                y = rect[1] + (rect[3] if corner & 2 else 0.)
                w = m[3] * x + m[7] * y + m[15]
                if w == 0:
                    w = 1
                clip_x = (m[0] * x + m[4] * y + m[12]) / w
                clip_y = (m[1] * x + m[5] * y + m[13]) / w
                pixel_x = viewport[0] + (clip_x + 1.) * .5 * viewport[2]
                pixel_y = viewport[1] + (clip_y + 1.) * .5 * viewport[3]
                if corner == 0:
                    low_x = high_x = pixel_x
                    low_y = high_y = pixel_y
                else:
                    low_x = min(low_x, pixel_x)
                    high_x = max(high_x, pixel_x)
                    low_y = min(low_y, pixel_y)
                    high_y = max(high_y, pixel_y)
            px[0] = <int>floor(low_x + .001)
            px[1] = <int>floor(low_y + .001)
            px[2] = <int>ceil(high_x - .001) - px[0]
            px[3] = <int>ceil(high_y - .001) - px[1]
        px[2] = min(px[2], 8192)
        px[3] = min(px[3], 8192)
        return px[2] > 0 and px[3] > 0

    cdef int apply(self) except -1:
        cdef int px[4]
        cdef int viewport[4]
        cdef int index
        cdef RenderContext context
        cdef Matrix matrix
        cdef CanvasKey key
        cdef bint redraw
        if not self._place(px, viewport):
            return 0

        # What the content was drawn with; anything else that changes it
        # flags the canvas, as it does for every canvas of Kivy's.
        memset(&key, 0, sizeof(CanvasKey))
        for index in range(4):
            key.px[index] = px[index]
            key.viewport[index] = viewport[index]
        context = getActiveContext()
        if context is not None:
            key.has_context = 1
            matrix = context.get_state('projection_mat')
            memcpy(key.projection, matrix.mat, sizeof(key.projection))
            matrix = context.get_state('modelview_mat')
            memcpy(key.modelview, matrix.mat, sizeof(key.modelview))
            key.opacity = context.get_state('opacity')
        redraw = (self.flags & GI_NEEDS_UPDATE) != 0 or \
            self._content is None or not self._has_key or \
            memcmp(&key, &self._key, sizeof(CanvasKey)) != 0
        if redraw:
            if self._content is None or \
                    self._content._width != px[2] or \
                    self._content._height != px[3]:
                self._content = VkImage(px[2], px[3], depth_stencil=True)
                self._spare_a = None
                self._spare_b = None
            for index in range(4):
                self._px[index] = px[index]
            self._render_content()
            self._key = key
            self._has_key = True
            self._passes_dirty = True
        if self._passes_dirty or self._is_animated():
            self._run_passes()
            self._passes_dirty = False
        _blit(self._image, px)
        self._watch_clock()
        return 0

    cdef int _render_content(self) except -1:
        cdef dict stencil
        cdef list outer = None
        _api.target_clear(self._content._target, NULL)
        if not _api.target_begin(
                self._content._target, self._px[0], self._px[1]):
            raise RuntimeError('VkCanvas: ' + _error())
        # A new picture has a stencil of its own: Kivy's count of its
        # stencil levels starts again in it, and goes on after it.
        stencil = get_stencil_state()
        reset_stencil_state()
        # The same for Kivy's scissors: the ones around the canvas clip
        # where its image is shown, not what is drawn into it.
        scissors = _scissor.scissor_stack
        if not scissors.empty:
            outer = []
            while not scissors.empty:
                outer.append(scissors.pop())
        _canvas_stack.append(self)
        try:
            self.draw_content()
        finally:
            _canvas_stack.pop()
            _api.target_end(self._content._target)
            while not scissors.empty:
                scissors.pop()
            if outer is not None:
                while outer:
                    scissors.push(outer.pop())
            restore_stencil_state(stencil)
        return 0

    cdef int draw_content(self) except -1:
        return Canvas.apply(self)

    cdef int _run_passes(self) except -1:
        cdef VkImage source = self._content
        cdef VkImage destination
        cdef VkShader shader
        for shader, vertices, instances in self._post:
            if source is not self._spare_a:
                if self._spare_a is None:
                    self._spare_a = VkImage(source._width, source._height)
                destination = self._spare_a
            else:
                if self._spare_b is None:
                    self._spare_b = VkImage(source._width, source._height)
                destination = self._spare_b
            self._run_pass(shader, source, destination, vertices, instances)
            source = destination
        self._image = source
        return 0

    cdef int _run_pass(
            self, VkShader shader, VkImage source, VkImage destination,
            int vertices, int instances) except -1:
        # One post shader: `source` is the picture it is handed, and
        # `destination` the one it makes.
        cdef vkgl_draw_call call
        cdef uint32_t groups[3]
        cdef int count
        cdef int px[4]
        px[0] = self._px[0]
        px[1] = self._px[1]
        px[2] = source._width
        px[3] = source._height
        if shader._compute:
            count = shader.fill(px, source, destination)
            groups[0] = (px[2] + shader._local[0] - 1) // shader._local[0]
            groups[1] = (px[3] + shader._local[1] - 1) // shader._local[1]
            groups[2] = 1
            if not _api.dispatch(
                    shader._program, shader._bindings, count, groups):
                raise RuntimeError('VkCanvas: ' + _error())
            return 0
        count = shader.fill(px, source, None)
        _api.target_clear(destination._target, NULL)
        if not _api.target_begin(destination._target, 0, 0):
            raise RuntimeError('VkCanvas: ' + _error())
        try:
            memset(&call, 0, sizeof(call))
            call.program = shader._program
            call.bindings = shader._bindings
            call.binding_count = count
            call.count = 3 if shader._fullscreen else vertices
            call.instances = 1 if shader._fullscreen else instances
            call.topology = 3
            call.area = VKGL_AREA_TARGET
            if not _api.draw(&call):
                raise RuntimeError('VkCanvas: ' + _error())
        finally:
            _api.target_end(destination._target)
        return 0


cdef class VkRenderContext(VkCanvas):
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
            rect: Rect | None = None, **kwargs: object) -> None:
        if sources:
            shader = VkShader(
                *sources, input=input, textures=textures, animated=animated,
                input_block=input_block)
        elif input is not None or textures is not None or animated or \
                input_block is not None:
            raise ValueError(
                'VkRenderContext: input, textures, animated and input_block '
                'make a shader of SPIR-V, and none was given')
        VkCanvas.__init__(self, rect=rect, **kwargs)
        self.shader = shader
        self.blend = blend
        self.cull = cull
        self.front_face = front_face
        self._depth_test = bool(depth_test)
        self._depth_write = bool(depth_write)

    @property
    def shader(self) -> VkShader | None:
        return self._shader

    @shader.setter
    def shader(self, shader: VkShader | None) -> None:
        cdef VkShader value = shader
        cdef VkShader old = self._shader
        if value is not None and value._compute:
            raise ValueError(
                'VkRenderContext: a compute shader draws nothing; it is a '
                'post shader of a canvas')
        self._shader = value
        if old is not None and not self._uses(old):
            old._users.discard(self)
        if value is not None:
            value._users.add(self)
        self.flag_update()

    cdef bint _uses(self, VkShader shader):
        return shader is self._shader or VkCanvas._uses(self, shader)

    cdef void _shader_changed(self, VkShader shader):
        if shader is self._shader:
            self.flag_update()
        VkCanvas._shader_changed(self, shader)

    @property
    def blend(self) -> Blend | None:
        return self._blend_name

    @blend.setter
    def blend(self, value: Blend | None) -> None:
        cdef int index
        if value is None or value == 'none':
            self._blend = 0
        else:
            factors = _BLENDS[value] if isinstance(value, str) else value
            if len(factors) != 6:
                raise ValueError(
                    'VkRenderContext: blend is a name or the 6 numbers of '
                    'Vulkan')
            for index in range(6):
                self._blend_factors[index] = factors[index]
            self._blend = 1
        self._blend_name = value
        self.flag_update()

    @property
    def cull(self) -> Literal['front', 'back'] | None:
        if self._cull == 1:
            return 'front'
        return 'back' if self._cull == 2 else None

    @cull.setter
    def cull(self, value: Literal['front', 'back', 'none'] | None) -> None:
        self._cull = _CULLS[value]
        self.flag_update()

    @property
    def front_face(self) -> Literal['ccw', 'cw']:
        return 'cw' if self._front_face else 'ccw'

    @front_face.setter
    def front_face(self, value: Literal['ccw', 'cw']) -> None:
        self._front_face = _FRONT_FACES[value]
        self.flag_update()

    @property
    def depth_test(self) -> bool:
        return bool(self._depth_test)

    @depth_test.setter
    def depth_test(self, value: bool) -> None:
        self._depth_test = bool(value)
        self.flag_update()

    @property
    def depth_write(self) -> bool:
        return bool(self._depth_write)

    @depth_write.setter
    def depth_write(self, value: bool) -> None:
        self._depth_write = bool(value)
        self.flag_update()

    cdef bint _is_animated(self):
        if self._shader is not None and self._shader._animated:
            return True
        return VkCanvas._is_animated(self)

    cdef void _animate(self):
        if self._shader is not None and self._shader._animated:
            # What it draws is what moves.
            self.flag_update()
        else:
            VkCanvas._animate(self)

    cdef int draw_content(self) except -1:
        _context_stack.append(self)
        try:
            return Canvas.apply(self)
        finally:
            _context_stack.pop()

    cdef int draw_call(
            self, unsigned int count, unsigned int instances, int topology,
            const void *vertices, size_t vertices_size, unsigned int stride,
            const vkgl_attribute *attributes, int attribute_count,
            const void *indices, int index_size) except -1:
        cdef VkShader shader = self._shader
        cdef VkCanvas canvas
        cdef vkgl_draw_call call
        cdef int index
        if shader is None:
            raise RuntimeError('VkRenderContext: it has no shader')
        # Clip space is the canvas being drawn into: this one, or one
        # inside it.
        canvas = _canvas_stack[-1] if _canvas_stack else self
        memset(&call, 0, sizeof(call))
        call.program = shader._program
        call.binding_count = shader.fill(canvas._px, None, None)
        call.bindings = shader._bindings
        call.vertices = vertices
        call.vertices_size = vertices_size
        call.vertex_stride = stride
        call.attributes = attributes
        call.attribute_count = attribute_count
        call.indices = indices
        call.index_size = index_size
        call.count = count
        call.instances = instances
        call.topology = topology
        call.area = VKGL_AREA_RECT
        for index in range(4):
            call.rect[index] = canvas._px[index]
        call.blend = self._blend
        for index in range(6):
            call.blend_factors[index] = self._blend_factors[index]
        call.cull = self._cull
        call.front_face = self._front_face
        call.depth_test = self._depth_test
        call.depth_write = self._depth_write
        call.depth_compare = _COMPARE_LESS_OR_EQUAL
        if not _api.draw(&call):
            raise RuntimeError('VkRenderContext: ' + _error())
        return 0


cdef VkRenderContext getActiveVkContext():
    return _context_stack[-1] if _context_stack else None


cdef class VkDraw(VkInstruction):
    cdef unsigned int _vertices
    cdef unsigned int _instances
    cdef str _mode
    cdef int _topology

    def __init__(
            self, *, vertices: int = 3, instances: int = 1,
            mode: Mode = 'triangles', **kwargs: object) -> None:
        self._vertices = vertices
        self._instances = instances
        self._topology = _topology('VkDraw', mode)
        self._mode = mode
        VkInstruction.__init__(self, **kwargs)

    @property
    def vertices(self) -> int:
        return self._vertices

    @vertices.setter
    def vertices(self, value: int) -> None:
        self._vertices = value
        self.flag_update()

    @property
    def instances(self) -> int:
        return self._instances

    @instances.setter
    def instances(self, value: int) -> None:
        self._instances = value
        self.flag_update()

    @property
    def mode(self) -> Mode:
        return self._mode

    @mode.setter
    def mode(self, value: Mode) -> None:
        self._topology = _topology('VkDraw', value)
        self._mode = value
        self.flag_update()

    cdef int vk_apply(self, VkRenderContext context) except -1:
        return context.draw_call(
            self._vertices, self._instances, self._topology,
            NULL, 0, 0, NULL, 0, NULL, 0)


cdef class VkMesh(VkInstruction):
    cdef c_array.array _vertices
    cdef c_array.array _indices
    cdef tuple _fmt
    cdef str _mode
    cdef int _topology
    cdef unsigned int _instances
    cdef vkgl_attribute _attributes[16]
    cdef int _attribute_count
    cdef unsigned int _stride
    cdef object _resolved_for

    def __init__(
            self, *, vertices: Sequence[float] = (),
            fmt: Sequence[tuple[str | int, int]] = (),
            indices: Sequence[int] | None = None,
            mode: Mode = 'triangles', instances: int = 1,
            **kwargs: object) -> None:
        self._vertices = array('f', vertices)
        self._indices = None if indices is None else array('I', indices)
        self._fmt = tuple((key, int(size)) for key, size in fmt)
        self._topology = _topology('VkMesh', mode)
        self._mode = mode
        self._instances = instances
        self._resolved_for = None
        if not self._fmt or len(self._fmt) > 16 or \
                any(size < 1 or size > 4 for key, size in self._fmt):
            raise ValueError(
                'VkMesh: fmt lists what a vertex is made of: (the name or '
                'location of a shader input, 1 to 4 floats), ...')
        self._stride = 4 * sum(size for key, size in self._fmt)
        VkInstruction.__init__(self, **kwargs)

    @property
    def vertices(self) -> list[float]:
        return self._vertices.tolist()

    @vertices.setter
    def vertices(self, value: Sequence[float]) -> None:
        self._vertices = array('f', value)
        self.flag_update()

    @property
    def indices(self) -> list[int] | None:
        return None if self._indices is None else self._indices.tolist()

    @indices.setter
    def indices(self, value: Sequence[int] | None) -> None:
        self._indices = None if value is None else array('I', value)
        self.flag_update()

    @property
    def fmt(self) -> tuple[tuple[str | int, int], ...]:
        return self._fmt

    @property
    def mode(self) -> Mode:
        return self._mode

    @mode.setter
    def mode(self, value: Mode) -> None:
        self._topology = _topology('VkMesh', value)
        self._mode = value
        self.flag_update()

    @property
    def instances(self) -> int:
        return self._instances

    @instances.setter
    def instances(self, value: int) -> None:
        self._instances = value
        self.flag_update()

    cdef int _resolve(self, VkShader shader) except -1:
        # Where the shader reads each part of a vertex.
        cdef unsigned int offset = 0
        cdef int index = 0
        for key, size in self._fmt:
            self._attributes[index].location = key if isinstance(key, int) \
                else shader._resources[
                    shader._find(key, ('input',))]['location']
            self._attributes[index].format = _FLOAT_FORMATS[size - 1]
            self._attributes[index].offset = offset
            offset += 4 * size
            index += 1
        self._attribute_count = index
        self._resolved_for = shader
        return 0

    cdef int vk_apply(self, VkRenderContext context) except -1:
        # The floats and the indices as the arrays hold them.
        cdef c_array.array vertices = self._vertices
        cdef c_array.array indices = self._indices
        cdef Py_ssize_t floats = len(vertices)
        if context._shader is None:
            raise RuntimeError('VkRenderContext: it has no shader')
        if self._resolved_for is not context._shader:
            self._resolve(context._shader)
        if floats == 0:
            return 0
        if indices is not None:
            if len(indices) == 0:
                return 0
            return context.draw_call(
                len(indices), self._instances, self._topology,
                vertices.data.as_voidptr, floats * 4, self._stride,
                self._attributes, self._attribute_count,
                indices.data.as_voidptr, 4)
        return context.draw_call(
            floats * 4 // self._stride, self._instances, self._topology,
            vertices.data.as_voidptr, floats * 4, self._stride,
            self._attributes, self._attribute_count, NULL, 0)
