from libc.stdint cimport uint32_t

from kivy.graphics.instructions cimport Instruction, InstructionGroup, Canvas
from kivy.graphics.texture cimport Texture
from kivy.graphics.vulkan_backend.vkgl_direct cimport (
    vkgl_program, vkgl_target, vkgl_binding, vkgl_attribute)

cdef class ShaderBuffer
cdef class VkImage
cdef class VkShader
cdef class VkCanvas
cdef class VkRenderContext


# What the host knows at a draw, as the blocks take it.
cdef struct HostValues:
    float time_info[4]
    float res[4]
    float mouse_info[4]
    float projection[16]
    float modelview[16]
    float opacity


# One member of a block that the host writes: which of its values, and
# where. A vector is `count` floats; a matrix is `vectors` of `width` floats,
# `stride` bytes apart.
cdef struct HostMember:
    int resource
    int what
    int offset
    int count
    int vectors
    int width
    int stride
    bint row_major
    bint active


# What the content of a canvas was drawn with.
cdef struct CanvasKey:
    int px[4]
    int viewport[4]
    int has_context
    double projection[16]
    double modelview[16]
    double opacity


cdef class ShaderBuffer:
    cdef char *_data
    cdef Py_ssize_t _size
    cdef Py_ssize_t _capacity
    cdef Py_ssize_t _position
    cdef int _exports
    cdef bint _locked
    cdef dict _resource

    cdef int _reserve(self, Py_ssize_t capacity) except -1
    cdef int _resize(self, Py_ssize_t size) except -1
    cdef char *_room(
        self, Py_ssize_t alignment, Py_ssize_t size) except NULL
    cdef int _pack_list(self, object values, int kind) except -1


cdef class VkImage:
    cdef object __weakref__
    cdef vkgl_target *_target
    cdef int _width
    cdef int _height


cdef class VkShader:
    cdef object __weakref__
    cdef vkgl_program *_program
    cdef bint _compute
    cdef bint _fullscreen
    cdef tuple _resources
    cdef tuple _local_size
    cdef uint32_t _local[3]
    cdef int _resource_count
    cdef int *_kinds
    cdef int *_counts
    cdef HostMember *_members
    cdef int _member_count
    cdef int _wants
    cdef bint _stale
    cdef object _input
    cdef object _input_given
    cdef int _input_index
    cdef dict _blocks
    cdef list _data
    cdef list _host_buffers
    cdef list _samplers
    cdef list _copies
    cdef int _content_index
    cdef int _content_slot
    cdef bint _animated
    cdef vkgl_binding *_bindings
    cdef int _capacity
    cdef object _users

    cdef int _reflect(self) except -1
    cdef int _find(self, name, tuple kinds) except -2
    cdef int _plan(self) except -1
    cdef void _changed(self)
    cdef int _repack(self) except -1
    cdef void _write_host(self, const HostValues *host) noexcept
    cdef VkImage _upright(self, int index, int element, Texture texture)
    cdef int fill(
        self, const int *px, VkImage content, VkImage output) except -1


cdef class VkInstruction(Instruction):
    cdef int apply(self) except -1
    cdef int vk_apply(self, VkRenderContext context) except -1


cdef class VkInstructionGroup(InstructionGroup):
    pass


cdef class VkCanvas(Canvas):
    cdef tuple _rect
    cdef double _rect_values[4]
    cdef list _post
    cdef VkImage _content
    cdef VkImage _spare_a
    cdef VkImage _spare_b
    cdef VkImage _image
    cdef CanvasKey _key
    cdef bint _has_key
    cdef bint _passes_dirty
    cdef int _px[4]
    cdef object _clock_event

    cdef int apply(self) except -1
    cdef int draw_content(self) except -1
    cdef bint _place(self, int *px, int *viewport) except -1
    cdef int _render_content(self) except -1
    cdef int _run_passes(self) except -1
    cdef int _run_pass(
        self, VkShader shader, VkImage source, VkImage destination,
        int vertices, int instances) except -1
    cdef bint _is_animated(self)
    cdef void _animate(self)
    cdef void _touch(self)
    cdef bint _uses(self, VkShader shader)
    cdef void _shader_changed(self, VkShader shader)
    cdef void _watch_clock(self)


cdef class VkRenderContext(VkCanvas):
    cdef VkShader _shader
    cdef object _blend_name
    cdef int _blend
    cdef int _blend_factors[6]
    cdef int _cull
    cdef int _front_face
    cdef bint _depth_test
    cdef bint _depth_write

    cdef int draw_content(self) except -1
    cdef int draw_call(
        self, unsigned int count, unsigned int instances, int topology,
        const void *vertices, size_t vertices_size, unsigned int stride,
        const vkgl_attribute *attributes, int attribute_count,
        const void *indices, int index_size) except -1


cdef VkRenderContext getActiveVkContext()
