include "../include/config.pxi"
include "opcodes.pxi"

from libc.math cimport ceil, floor
from libc.stdint cimport uint32_t
from libc.stdlib cimport free, malloc
from libc.string cimport memset

import struct
from array import array
from os import PathLike, fspath
from typing import Protocol, runtime_checkable
from weakref import WeakSet, ref

from kivy.base import EventLoop
from kivy.clock import Clock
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
    'ShaderInput', 'VkShader', 'VkImage', 'VkInstruction',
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

# What the host writes itself, into a block that has a member of the name.
cdef frozenset _HOST_NAMES = frozenset((
    'timeInfo', 'res', 'mouseInfo', 'time', 'resolution', 'mouse',
    'projection_mat', 'modelview_mat', 'opacity'))

# The canvases being drawn into and the contexts in use, innermost last.
cdef list _canvas_stack = []
cdef list _context_stack = []


cdef str _error():
    return _api.last_error().decode('utf-8', 'replace')


@runtime_checkable
class ShaderInput(Protocol):
    def pack(self, into: bytearray) -> None:
        ...


def spirv_assemble(text):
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


cdef bytes _packed(value, dict resource):
    # What a block is given, as its bytes.
    cdef bytes data
    if callable(getattr(value, 'pack', None)):
        buffer = bytearray()
        value.pack(buffer)
        data = bytes(buffer)
    else:
        data = bytes(memoryview(value))
    if resource['kind'] != 'storage_block' and len(data) > resource['size']:
        raise ValueError(
            'VkShader: {} bytes for "{}", which holds {}'.format(
                len(data), resource['name'] or resource['type_name'],
                resource['size']))
    return data


cdef class VkImage:
    def __cinit__(self, *args, **kwargs):
        self._target = NULL

    def __init__(self, int width, int height, depth_stencil=False):
        _vulkan_init()
        self._target = _api.target_create(
            width, height, 1 if depth_stencil else 0)
        if self._target == NULL:
            raise RuntimeError('VkImage: ' + _error())
        self._width = width
        self._height = height

    def __dealloc__(self):
        if self._target != NULL:
            _api.target_destroy(self._target)
            self._target = NULL

    @property
    def width(self):
        return self._width

    @property
    def height(self):
        return self._height

    @property
    def size(self):
        return self._width, self._height

    @property
    def pixels(self):
        cdef bytearray data = bytearray(self._width * self._height * 4)
        cdef unsigned char[::1] view = data
        if not _api.target_read(self._target, &view[0]):
            raise RuntimeError('VkImage: ' + _error())
        return bytes(data)

    def clear(self, color=(0., 0., 0., 0.)):
        cdef float values[4]
        cdef int index
        for index in range(4):
            values[index] = color[index]
        _api.target_clear(self._target, values)


cdef class VkShader:
    def __cinit__(self, *args, **kwargs):
        self._program = NULL
        self._bindings = NULL
        self._capacity = 0
        self._input_index = -1
        self._content_index = -1

    def __init__(self, *sources, input=None, textures=None, animated=False,
                 input_block=None):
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
        self._textures = {}
        self._keep = []
        self._users = WeakSet()
        self._reflect()
        if input_block is not None:
            self._input_index = self._find(input_block, _BLOCK_KINDS)
        self.input = input
        self._animated = bool(animated)
        if textures:
            for key, value in dict(textures).items():
                self.set_texture(key, value)

    def __dealloc__(self):
        if self._bindings != NULL:
            free(self._bindings)
            self._bindings = NULL
        if self._program != NULL:
            _api.program_destroy(self._program)
            self._program = NULL

    cdef int _reflect(self) except -1:
        cdef const vkgl_resource *resource
        cdef const vkgl_member *member
        cdef uint32_t local_size[3]
        cdef int index
        cdef list resources = []
        self._compute = _api.program_is_compute(self._program) != 0
        self._fullscreen = _api.program_is_fullscreen(self._program) != 0
        _api.program_local_size(self._program, local_size)
        self._local_size = (local_size[0], local_size[1], local_size[2])
        for index in range(_api.program_resource_count(self._program)):
            resource = _api.program_resource(self._program, index)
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
        for index in range(_api.program_member_count(self._program)):
            member = _api.program_member(self._program, index)
            resources[member.resource]['members'].append({
                'name': member.name.decode('utf-8', 'replace'),
                'offset': member.offset,
                'base': _BASES[member.base],
                'rows': member.rows,
                'columns': member.columns,
                'count': member.count,
                'array_stride': member.array_stride,
                'matrix_stride': member.matrix_stride,
                'row_major': bool(member.row_major),
            })
        cdef int capacity = 0
        cdef set wants = set()
        cdef list blocks = []
        cdef list plain = []
        for item in resources:
            item['members'] = tuple(item['members'])
            capacity += item['count'] if item['kind'] == 'sampler' else 1
            if item['kind'] not in _BLOCK_KINDS:
                continue
            blocks.append(item)
            named = [m['name'] for m in item['members']
                     if m['name'] in _HOST_NAMES]
            if not named:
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
        for item in blocks:
            if item['index'] == self._input_index:
                continue
            wants.update(
                m['name'] for m in item['members']
                if m['name'] in _HOST_NAMES)
        self._wants = frozenset(wants)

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
                    r['name'] or r['type_name'] for r in self._resources
                    if r['kind'] in kinds) or 'nothing'))

    @property
    def kind(self):
        return 'compute' if self._compute else 'graphics'

    @property
    def local_size(self):
        return self._local_size

    @property
    def resources(self):
        return self._resources

    @property
    def input(self):
        return self._input

    @input.setter
    def input(self, value):
        if value is not None and self._input_index < 0:
            raise ValueError(
                'VkShader: the shader has no block for an input (or more '
                'than one: name it with input_block)')
        self._input = value
        self.update()

    @property
    def input_block(self):
        if self._input_index < 0:
            return None
        return self._resources[self._input_index]

    @input_block.setter
    def input_block(self, name):
        self._input_index = -1 if name is None else \
            self._find(name, _BLOCK_KINDS)
        self.update()

    @property
    def animated(self):
        return self._animated

    @animated.setter
    def animated(self, value):
        self._animated = bool(value)
        self.update()

    @property
    def textures(self):
        return {
            self._resources[index]['name']: value
            for index, value in self._textures.items()}

    def set_texture(self, name, texture):
        cdef int index = self._find(name, ('sampler',))
        if texture is None:
            self._textures.pop(index, None)
        else:
            self._textures[index] = texture
        self.update()

    def set_block(self, name, data):
        cdef int index = self._find(name, _BLOCK_KINDS)
        if data is None:
            self._blocks.pop(index, None)
        else:
            self._blocks[index] = data
        self.update()

    def update(self):
        cdef VkCanvas canvas
        for canvas in tuple(self._users):
            canvas._shader_changed(self)

    cdef bytes _block_bytes(self, int index, dict resource, dict host):
        cdef int count, offset, column
        if index == self._input_index and self._input is not None:
            return _packed(self._input, resource)
        if index in self._blocks:
            return _packed(self._blocks[index], resource)
        if not host:
            return None
        # The host's own values, where the block has a member for them.
        buffer = None
        for member in resource['members']:
            values = host.get(member['name'])
            if values is None or member['base'] != 'float':
                continue
            if buffer is None:
                buffer = bytearray(resource['size'])
            offset = member['offset']
            if member['columns'] > 1:
                # A matrix comes column by column; the block may want rows.
                rows, columns = member['rows'], member['columns']
                if member['row_major']:
                    values = [values[c * 4 + r]
                              for r in range(4) for c in range(4)]
                    rows, columns = columns, rows
                for column in range(columns):
                    part = values[column * 4:column * 4 + rows]
                    if offset + len(part) * 4 <= len(buffer):
                        struct.pack_into(
                            '<{}f'.format(len(part)), buffer, offset, *part)
                    offset += member['matrix_stride']
            else:
                count = min(len(values), member['rows'])
                if offset + count * 4 <= len(buffer):
                    struct.pack_into(
                        '<{}f'.format(count), buffer, offset, *values[:count])
        return bytes(buffer) if buffer is not None else None

    cdef int fill(self, dict host, VkImage content, VkImage output) except -1:
        # The bindings of one draw or dispatch, in self._bindings: what the
        # input packs, the textures, and what the canvas lends (`content` to
        # sample, `output` to write). Returns how many there are.
        cdef int count = 0
        cdef int index, element, content_index
        cdef dict resource
        cdef vkgl_binding *binding
        cdef bytes data
        cdef Texture texture
        cdef RenderContext context
        self._keep = []
        content_index = self._content_index
        if content is not None and content_index < 0:
            # No sampler is called for it: the first one without a texture.
            for resource in self._resources:
                if resource['kind'] == 'sampler' and \
                        resource['index'] not in self._textures:
                    content_index = resource['index']
                    break
        for resource in self._resources:
            index = resource['index']
            kind = resource['kind']
            if kind in _BLOCK_KINDS:
                data = self._block_bytes(index, resource, host)
                if data is None:
                    continue
                self._keep.append(data)
                binding = &self._bindings[count]
                memset(binding, 0, sizeof(vkgl_binding))
                binding.resource = index
                binding.data = <const char *>data
                binding.size = len(data)
                count += 1
            elif kind == 'sampler':
                given = self._textures.get(index)
                if given is None and content is not None and \
                        index == content_index:
                    given = content
                for element in range(resource['count']):
                    source = given
                    if isinstance(given, (list, tuple)):
                        source = given[element] if element < len(given) \
                            else None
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
                        texture = source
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
                        binding.texture = texture.id
                    self._keep.append(source)
                    count += 1
            elif kind == 'storage_image':
                if output is None:
                    raise ValueError(
                        'VkShader: "{}" is an image the shader writes, which '
                        'only a compute pass over a canvas has'.format(
                            resource['name']))
                binding = &self._bindings[count]
                memset(binding, 0, sizeof(vkgl_binding))
                binding.resource = index
                binding.target = output._target
                count += 1
        return count


cdef list _matrix_values(Matrix matrix):
    cdef int index
    return [matrix.mat[index] for index in range(16)]


cdef list _projection_for(Matrix projection, int *viewport, int *px):
    # Kivy's projection puts its clip space over GL's viewport, y up, depth
    # -1...1. The same for the rectangle `px` in Vulkan's clip space: y
    # down, depth 0...1.
    cdef double scale_x = <double>viewport[2] / px[2]
    cdef double scale_y = <double>viewport[3] / px[3]
    cdef double move_x = \
        (2. * (viewport[0] - px[0]) + viewport[2]) / px[2] - 1.
    cdef double move_y = \
        (2. * (viewport[1] - px[1]) + viewport[3]) / px[3] - 1.
    cdef list out = [0.] * 16
    cdef int column
    cdef double x, y, z, w
    for column in range(4):
        x = projection.mat[column * 4]
        y = projection.mat[column * 4 + 1]
        z = projection.mat[column * 4 + 2]
        w = projection.mat[column * 4 + 3]
        out[column * 4] = scale_x * x + move_x * w
        out[column * 4 + 1] = -(scale_y * y + move_y * w)
        out[column * 4 + 2] = .5 * z + .5 * w
        out[column * 4 + 3] = w
    return out


cdef dict _host_values(VkShader shader, int *px):
    # What the shader's blocks ask the host for, for a draw over `px`.
    cdef frozenset wants = shader._wants
    cdef dict values = {}
    cdef RenderContext context
    cdef int viewport[4]
    cdef double mouse_x = 0, mouse_y = 0
    if not wants:
        return values
    now = Clock.get_boottime()
    values['timeInfo'] = (now, Clock.frametime, Clock.frames, 0.)
    values['time'] = (now,)
    values['res'] = (px[2], px[3], 0., 0.)
    values['resolution'] = (px[2], px[3])
    if 'mouse' in wants or 'mouseInfo' in wants:
        window = EventLoop.window
        if window is not None:
            # In the pixels of the canvas, from its top left corner.
            mouse_x, mouse_y = window.mouse_pos
            mouse_x -= px[0]
            mouse_y = px[1] + px[3] - mouse_y
        values['mouse'] = (mouse_x, mouse_y)
        values['mouseInfo'] = (mouse_x, mouse_y, 0., 0.)
    if 'projection_mat' in wants or 'modelview_mat' in wants or \
            'opacity' in wants:
        context = getActiveContext()
        if context is not None:
            _api.current_viewport(viewport)
            values['projection_mat'] = _projection_for(
                context.get_state('projection_mat'), viewport, px)
            values['modelview_mat'] = _matrix_values(
                context.get_state('modelview_mat'))
            values['opacity'] = (context.get_state('opacity'),)
    return values


cdef int _blit(VkImage image, int *px) except -1:
    # The image as it is over the rectangle `px` of what is current. It
    # holds premultiplied colour, and is laid over what is there.
    if not _api.blit(image._target, px, NULL):
        raise RuntimeError('VkCanvas: ' + _error())
    return 0


class _Tick:
    # Asks an animated canvas for a new frame at every frame of the Clock,
    # for as long as the canvas lives.
    def __init__(self, canvas):
        self.canvas = ref(canvas)

    def __call__(self, dt):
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
    def __init__(self, **kwargs):
        rect = kwargs.pop('rect', None)
        self._post = []
        self._key = None
        self._passes_dirty = True
        self._clock_event = None
        Canvas.__init__(self, **kwargs)
        self.rect = rect

    @property
    def rect(self):
        return self._rect

    @rect.setter
    def rect(self, value):
        if value is not None:
            value = tuple(float(number) for number in value)
            if len(value) != 4:
                raise ValueError('VkCanvas: rect is (x, y, width, height)')
        if value != self._rect:
            self._rect = value
            self.flag_update()

    @property
    def image(self):
        return self._image

    @property
    def content(self):
        return self._content

    @property
    def post_shaders(self):
        return tuple(entry[0] for entry in self._post)

    def add_post_shader(self, shader, vertices=6, instances=1):
        if not isinstance(shader, VkShader):
            shader = VkShader(shader)
        self._post.append((shader, int(vertices), int(instances)))
        (<VkShader>shader)._users.add(self)
        self._touch()
        return shader

    def remove_post_shader(self, shader):
        cdef list kept = [e for e in self._post if e[0] is not shader]
        if len(kept) == len(self._post):
            raise ValueError('VkCanvas: not a post shader of this canvas')
        self._post = kept
        if not self._uses(shader):
            (<VkShader>shader)._users.discard(self)
        self._touch()

    def clear_post_shaders(self):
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

    def _on_frame(self):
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
        if self._rect is None:
            for index in range(4):
                px[index] = current[index]
            return px[2] > 0 and px[3] > 0
        context = getActiveContext()
        if context is None:
            # Nothing of Kivy's to place it by: the rectangle is in pixels.
            px[0] = <int>floor(self._rect[0] + .001)
            px[1] = <int>floor(self._rect[1] + .001)
            px[2] = <int>ceil(self._rect[2] - .001)
            px[3] = <int>ceil(self._rect[3] - .001)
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
                x = self._rect[0] + (self._rect[2] if corner & 1 else 0.)
                y = self._rect[1] + (self._rect[3] if corner & 2 else 0.)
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
        cdef bint redraw
        if not self._place(px, viewport):
            return 0

        # What the content was drawn with; anything else that changes it
        # flags the canvas, as it does for every canvas of Kivy's.
        context = getActiveContext()
        key = (px[0], px[1], px[2], px[3],
               viewport[0], viewport[1], viewport[2], viewport[3])
        if context is not None:
            key += (
                context.get_state('projection_mat').get(),
                context.get_state('modelview_mat').get(),
                context.get_state('opacity'))
        redraw = (self.flags & GI_NEEDS_UPDATE) != 0 or \
            self._content is None or key != self._key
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
            self._passes_dirty = True
        if self._passes_dirty or self._is_animated():
            self._run_passes()
            self._passes_dirty = False
        _blit(self._image, px)
        self._watch_clock()
        return 0

    cdef int _render_content(self) except -1:
        cdef dict stencil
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
        cdef list outer = []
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
            count = shader.fill(_host_values(shader, px), source, destination)
            groups[0] = (px[2] + shader._local_size[0] - 1) // \
                shader._local_size[0]
            groups[1] = (px[3] + shader._local_size[1] - 1) // \
                shader._local_size[1]
            groups[2] = 1
            if not _api.dispatch(
                    shader._program, shader._bindings, count, groups):
                raise RuntimeError('VkCanvas: ' + _error())
            return 0
        count = shader.fill(_host_values(shader, px), source, None)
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
    def __init__(self, *sources, **kwargs):
        shader = kwargs.pop('shader', None)
        options = {
            name: kwargs.pop(name) for name in
            ('input', 'textures', 'animated', 'input_block')
            if name in kwargs}
        blend = kwargs.pop('blend', 'alpha')
        cull = kwargs.pop('cull', None)
        front_face = kwargs.pop('front_face', 'ccw')
        depth_test = kwargs.pop('depth_test', False)
        depth_write = kwargs.pop('depth_write', False)
        if sources:
            shader = VkShader(*sources, **options)
        elif options:
            raise ValueError(
                'VkRenderContext: {} without SPIR-V to make a shader '
                'of'.format(', '.join(options)))
        VkCanvas.__init__(self, **kwargs)
        self.shader = shader
        self.blend = blend
        self.cull = cull
        self.front_face = front_face
        self._depth_test = bool(depth_test)
        self._depth_write = bool(depth_write)

    @property
    def shader(self):
        return self._shader

    @shader.setter
    def shader(self, VkShader value):
        if value is not None and value._compute:
            raise ValueError(
                'VkRenderContext: a compute shader draws nothing; it is a '
                'post shader of a canvas')
        cdef VkShader old = self._shader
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
    def blend(self):
        return self._blend_name

    @blend.setter
    def blend(self, value):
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
    def cull(self):
        return {0: None, 1: 'front', 2: 'back'}[self._cull]

    @cull.setter
    def cull(self, value):
        self._cull = _CULLS[value]
        self.flag_update()

    @property
    def front_face(self):
        return 'cw' if self._front_face else 'ccw'

    @front_face.setter
    def front_face(self, value):
        self._front_face = _FRONT_FACES[value]
        self.flag_update()

    @property
    def depth_test(self):
        return bool(self._depth_test)

    @depth_test.setter
    def depth_test(self, value):
        self._depth_test = bool(value)
        self.flag_update()

    @property
    def depth_write(self):
        return bool(self._depth_write)

    @depth_write.setter
    def depth_write(self, value):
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
        call.binding_count = shader.fill(
            _host_values(shader, canvas._px), None, None)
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

    def __init__(self, **kwargs):
        self._vertices = kwargs.pop('vertices', 3)
        self._instances = kwargs.pop('instances', 1)
        self._mode = kwargs.pop('mode', 'triangles')
        if self._mode not in _TOPOLOGIES:
            raise ValueError('VkDraw: mode is one of {}'.format(
                ', '.join(_TOPOLOGIES)))
        VkInstruction.__init__(self, **kwargs)

    @property
    def vertices(self):
        return self._vertices

    @vertices.setter
    def vertices(self, unsigned int value):
        self._vertices = value
        self.flag_update()

    @property
    def instances(self):
        return self._instances

    @instances.setter
    def instances(self, unsigned int value):
        self._instances = value
        self.flag_update()

    @property
    def mode(self):
        return self._mode

    @mode.setter
    def mode(self, str value):
        if value not in _TOPOLOGIES:
            raise ValueError('VkDraw: mode is one of {}'.format(
                ', '.join(_TOPOLOGIES)))
        self._mode = value
        self.flag_update()

    cdef int vk_apply(self, VkRenderContext context) except -1:
        return context.draw_call(
            self._vertices, self._instances, _TOPOLOGIES[self._mode],
            NULL, 0, 0, NULL, 0, NULL, 0)


cdef class VkMesh(VkInstruction):
    cdef object _vertices
    cdef object _indices
    cdef tuple _fmt
    cdef str _mode
    cdef unsigned int _instances
    cdef vkgl_attribute _attributes[16]
    cdef int _attribute_count
    cdef unsigned int _stride
    cdef object _resolved_for

    def __init__(self, **kwargs):
        self._vertices = array('f', kwargs.pop('vertices', ()))
        indices = kwargs.pop('indices', None)
        self._indices = None if indices is None else array('I', indices)
        self._fmt = tuple(
            (key, int(size)) for key, size in kwargs.pop('fmt', ()))
        self._mode = kwargs.pop('mode', 'triangles')
        self._instances = kwargs.pop('instances', 1)
        self._resolved_for = None
        if self._mode not in _TOPOLOGIES:
            raise ValueError('VkMesh: mode is one of {}'.format(
                ', '.join(_TOPOLOGIES)))
        if not self._fmt or len(self._fmt) > 16 or \
                any(size < 1 or size > 4 for key, size in self._fmt):
            raise ValueError(
                'VkMesh: fmt lists what a vertex is made of: (the name or '
                'location of a shader input, 1 to 4 floats), ...')
        self._stride = 4 * sum(size for key, size in self._fmt)
        VkInstruction.__init__(self, **kwargs)

    @property
    def vertices(self):
        return self._vertices.tolist()

    @vertices.setter
    def vertices(self, value):
        self._vertices = array('f', value)
        self.flag_update()

    @property
    def indices(self):
        return None if self._indices is None else self._indices.tolist()

    @indices.setter
    def indices(self, value):
        self._indices = None if value is None else array('I', value)
        self.flag_update()

    @property
    def fmt(self):
        return self._fmt

    @property
    def mode(self):
        return self._mode

    @mode.setter
    def mode(self, str value):
        if value not in _TOPOLOGIES:
            raise ValueError('VkMesh: mode is one of {}'.format(
                ', '.join(_TOPOLOGIES)))
        self._mode = value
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
        cdef float[::1] vertices = self._vertices
        cdef unsigned int[::1] indices
        cdef unsigned int count
        if context._shader is None:
            raise RuntimeError('VkRenderContext: it has no shader')
        if self._resolved_for is not context._shader:
            self._resolve(context._shader)
        if vertices.shape[0] == 0:
            return 0
        if self._indices is not None:
            indices = self._indices
            if indices.shape[0] == 0:
                return 0
            return context.draw_call(
                indices.shape[0], self._instances, _TOPOLOGIES[self._mode],
                &vertices[0], vertices.shape[0] * 4, self._stride,
                self._attributes, self._attribute_count, &indices[0], 4)
        count = vertices.shape[0] * 4 // self._stride
        return context.draw_call(
            count, self._instances, _TOPOLOGIES[self._mode],
            &vertices[0], vertices.shape[0] * 4, self._stride,
            self._attributes, self._attribute_count, NULL, 0)
