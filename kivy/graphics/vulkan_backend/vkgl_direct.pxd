# The types of kivy_vkgl_direct.h, the part of kivy/lib/vkgl that draws with
# Vulkan itself. Types only, so any extension may cimport this: the functions
# come as the table vulkan_context.vulkan_direct_table() returns.

from libc.stdint cimport uint32_t

cdef extern from "kivy_vkgl_direct.h" nogil:
    ctypedef struct vkgl_program:
        pass

    ctypedef struct vkgl_target:
        pass

    ctypedef struct vkgl_module:
        const uint32_t *words
        size_t word_count
        const char *entry

    cdef enum:
        VKGL_INPUT
        VKGL_UNIFORM_BLOCK
        VKGL_STORAGE_BLOCK
        VKGL_PUSH_CONSTANTS
        VKGL_SAMPLER
        VKGL_STORAGE_IMAGE

    ctypedef struct vkgl_resource:
        int kind
        const char *name
        const char *type_name
        int set
        int binding
        int location
        int format
        int count
        int size
        int stride

    cdef enum:
        VKGL_FLOAT
        VKGL_INT
        VKGL_UINT
        VKGL_BOOL
        VKGL_BYTES

    ctypedef struct vkgl_member:
        int resource
        const char *name
        int offset
        int base
        int rows
        int columns
        int count
        int array_stride
        int matrix_stride
        int row_major

    ctypedef struct vkgl_binding:
        int resource
        int element
        const void *data
        size_t size
        uint32_t texture
        vkgl_target *target

    ctypedef struct vkgl_attribute:
        uint32_t location
        uint32_t format
        uint32_t offset

    cdef enum:
        VKGL_AREA_VIEWPORT
        VKGL_AREA_RECT
        VKGL_AREA_TARGET

    ctypedef struct vkgl_draw_call:
        vkgl_program *program
        const vkgl_binding *bindings
        int binding_count
        const void *vertices
        size_t vertices_size
        uint32_t vertex_stride
        const vkgl_attribute *attributes
        int attribute_count
        const void *indices
        int index_size
        uint32_t count
        uint32_t instances
        int topology
        int area
        int rect[4]
        int blend
        int blend_factors[6]
        int cull
        int front_face
        int depth_test
        int depth_write
        int depth_compare

    ctypedef struct vkgl_direct_api:
        const char *(*last_error)()
        vkgl_program *(*program_create)(const vkgl_module *modules, int count)
        void (*program_destroy)(vkgl_program *program)
        int (*program_is_compute)(vkgl_program *program)
        int (*program_is_fullscreen)(vkgl_program *program)
        void (*program_local_size)(vkgl_program *program, uint32_t *out)
        int (*program_resource_count)(vkgl_program *program)
        const vkgl_resource *(*program_resource)(
            vkgl_program *program, int index)
        int (*program_member_count)(vkgl_program *program)
        const vkgl_member *(*program_member)(vkgl_program *program, int index)
        int (*draw)(const vkgl_draw_call *call)
        int (*dispatch)(
            vkgl_program *program, const vkgl_binding *bindings,
            int binding_count, const uint32_t *groups)
        vkgl_target *(*target_create)(int width, int height, int depth_stencil)
        void (*target_destroy)(vkgl_target *target)
        void (*target_size)(vkgl_target *target, int *width, int *height)
        void (*target_clear)(vkgl_target *target, const float *color)
        int (*target_begin)(vkgl_target *target, int x, int y)
        void (*target_end)(vkgl_target *target)
        int (*target_read)(vkgl_target *target, void *pixels)
        int (*current_rect)(int *out)
        void (*current_viewport)(int *out)
        int (*blit)(vkgl_target *target, const int *rect, const float *tint)
        int (*copy_texture)(
            vkgl_target *target, uint32_t texture, const float *place)
        int (*assemble)(
            const char *text, size_t length, uint32_t **words,
            size_t *word_count)
        void (*release_words)(uint32_t *words)
