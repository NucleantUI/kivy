from kivy.graphics.instructions cimport Instruction, InstructionGroup, Canvas
from kivy.graphics.vulkan_backend.vkgl_direct cimport (
    vkgl_program, vkgl_target, vkgl_binding, vkgl_attribute)

cdef class VkImage
cdef class VkShader
cdef class VkCanvas
cdef class VkRenderContext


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
    cdef frozenset _wants
    cdef object _input
    cdef int _input_index
    cdef dict _blocks
    cdef dict _textures
    cdef int _content_index
    cdef bint _animated
    cdef vkgl_binding *_bindings
    cdef int _capacity
    cdef list _keep
    cdef object _users

    cdef int _reflect(self) except -1
    cdef int _find(self, name, tuple kinds) except -2
    cdef bytes _block_bytes(self, int index, dict resource, dict host)
    cdef int fill(self, dict host, VkImage content, VkImage output) except -1


cdef class VkInstruction(Instruction):
    cdef int apply(self) except -1
    cdef int vk_apply(self, VkRenderContext context) except -1


cdef class VkInstructionGroup(InstructionGroup):
    pass


cdef class VkCanvas(Canvas):
    cdef object _rect
    cdef list _post
    cdef VkImage _content
    cdef VkImage _spare_a
    cdef VkImage _spare_b
    cdef VkImage _image
    cdef object _key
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
