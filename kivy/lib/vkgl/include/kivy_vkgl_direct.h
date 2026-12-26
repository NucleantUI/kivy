/*
 * kivy_vkgl_direct.h - drawing with Vulkan itself, beside the GL calls.
 *
 * kivy_vkgl.h is GLES2 on Vulkan, for the Kivy that is there. This is for
 * what is written for Vulkan (kivy/graphics/vk_instructions.pyx): a shader
 * arrives as SPIR-V, the words of a .spv file, and a draw says what a Vulkan
 * draw says. Both ways record into the same command buffer, in the order
 * they are called, and draw into the same thing: what GL has bound
 * (framebuffer 0 of the current surface, a framebuffer object) or the
 * target that target_begin() put in its place.
 *
 * What holds for everything here, whatever is drawn into:
 *
 *   - Vulkan's own conventions. Clip space y = -1 is the top of the
 *     picture and depth runs 0...1; a target's first row is the top row of
 *     its picture, so a uv of (0, 0) is its top left. GL keeps its own in
 *     the same pictures: what GL draws into a target is turned over in its
 *     vertex stage, and a draw of this part into what GL stores (last row
 *     on top) goes through a viewport turned over.
 *   - A program is read out of its SPIR-V: its stages, vertex inputs,
 *     blocks with their members, samplers and images, with the names the
 *     module kept. Nothing about a shader is told twice.
 *   - Values are given with the draw (vkgl_binding), and a block is its
 *     bytes: the program holds no state.
 *
 * Everything is reached through one table, vkgl_direct_table() of
 * kivy_vkgl.h: the library is compiled into one extension, and this header
 * has types only, so that any other extension can include it.
 *
 * Main thread only. A function that returns 0 or NULL for a failure leaves
 * the reason in last_error().
 */

#ifndef KIVY_VKGL_DIRECT_H
#define KIVY_VKGL_DIRECT_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Shaders: a vertex and a fragment stage, or a compute stage. */
typedef struct vkgl_program vkgl_program;

/* An image to draw into, to write from a compute shader and to sample:
   RGBA8, with a depth and stencil buffer when asked. */
typedef struct vkgl_target vkgl_target;

/* MARK: - Programs */

/* The words of one .spv file. */
typedef struct vkgl_module {
    const uint32_t *words;
    size_t word_count;
    /* Of the module's entry points, use the one of this name only; NULL
       for all of them (one module can hold a vertex and a fragment one). */
    const char *entry;
} vkgl_module;

/* What a resource is. */
enum {
    /* A vertex input, at `location`. */
    VKGL_INPUT = 0,
    /* A uniform buffer: `size` bytes. */
    VKGL_UNIFORM_BLOCK = 1,
    /* A storage buffer: `size` bytes, then elements of `stride` bytes when
       it ends in an array without a length. */
    VKGL_STORAGE_BLOCK = 2,
    /* The push constants: `size` bytes. */
    VKGL_PUSH_CONSTANTS = 3,
    /* An image with its sampler. */
    VKGL_SAMPLER = 4,
    /* An image a compute shader writes. */
    VKGL_STORAGE_IMAGE = 5
};

/* One thing a program's SPIR-V declares. The strings live as long as the
   program, and are "" where the module kept no name. */
typedef struct vkgl_resource {
    int kind;
    /* The variable's name, and for a block its type's. */
    const char *name;
    const char *type_name;
    /* Descriptors. */
    int set;
    int binding;
    /* Inputs: the location, and the VkFormat the shader reads there. */
    int location;
    int format;
    /* Elements of an array of samplers; locations a matrix input takes. */
    int count;
    /* Blocks. */
    int size;
    int stride;
} vkgl_resource;

/* What a member of a block is made of. */
enum {
    VKGL_FLOAT = 0,
    VKGL_INT = 1,
    VKGL_UINT = 2,
    VKGL_BOOL = 3,
    /* Not numbers: the elements of an array of structures without a
       length. Written as bytes. */
    VKGL_BYTES = 4
};

/* A member of a block, at any depth: `value.color`, `lights[2].position`. */
typedef struct vkgl_member {
    /* The index of its block among the resources. */
    int resource;
    const char *name;
    int offset;
    int base;
    /* 1 to 4 scalars; a matrix has `columns` of them. */
    int rows;
    int columns;
    /* Elements of an array; 1 for none, 0 for an array without a length. */
    int count;
    int array_stride;
    int matrix_stride;
    int row_major;
} vkgl_member;

/* MARK: - Draws */

/* What one resource of the program gets for a draw or a dispatch. A block
   left out is zeros, a sampler left out a transparent pixel. */
typedef struct vkgl_binding {
    /* The index of the resource. */
    int resource;
    /* Of an array of samplers. */
    int element;
    /* Blocks and push constants: their bytes. */
    const void *data;
    size_t size;
    /* Samplers: a GL texture, sampled the way its parameters say... */
    uint32_t texture;
    /* ...or a target (linear, clamped to its edges), which is also what a
       storage image takes. */
    vkgl_target *target;
} vkgl_binding;

/* Where one vertex input is read in the vertices. */
typedef struct vkgl_attribute {
    uint32_t location;
    /* A VkFormat. */
    uint32_t format;
    uint32_t offset;
} vkgl_attribute;

/* The part of what is drawn into that clip space covers. */
enum {
    /* GL's viewport: where Kivy draws. Kivy's scissor and stencil clip. */
    VKGL_AREA_VIEWPORT = 0,
    /* `rect`, in the pixels GL's viewport is given in (x, y of the bottom
       left corner, width, height). Kivy's scissor and stencil clip. */
    VKGL_AREA_RECT = 1,
    /* All of it; nothing clips. */
    VKGL_AREA_TARGET = 2
};

typedef struct vkgl_draw_call {
    vkgl_program *program;
    const vkgl_binding *bindings;
    int binding_count;

    /* The vertices, interleaved, `vertex_stride` bytes each; none for a
       program without vertex inputs. */
    const void *vertices;
    size_t vertices_size;
    uint32_t vertex_stride;
    const vkgl_attribute *attributes;
    int attribute_count;
    /* 16 or 32-bit indices (`index_size` 2 or 4), or none (0). */
    const void *indices;
    int index_size;
    /* How many indices, or vertices without indices. */
    uint32_t count;
    uint32_t instances;
    /* A VkPrimitiveTopology. */
    int topology;

    int area;
    int rect[4];

    /* 0 writes what the shader gives. Else VkBlendFactor of the source
       and destination colour, their VkBlendOp, then the same for alpha. */
    int blend;
    int blend_factors[6];
    /* VkCullModeFlags and VkFrontFace. */
    int cull;
    int front_face;
    /* Against the depth buffer of what is drawn into, when it has one;
       `depth_compare` is a VkCompareOp. */
    int depth_test;
    int depth_write;
    int depth_compare;
} vkgl_draw_call;

/* MARK: - The functions */

typedef struct vkgl_direct_api {
    const char *(*last_error)(void);

    /* A program from the entry points of `modules`: a vertex and a
       fragment one, or a compute one. A fragment one alone gets a vertex
       stage of the library's: one triangle over everything, which gives
       a uv at location 0 ((0, 0) at the top left) and white at location
       1. NULL on failure. */
    vkgl_program *(*program_create)(const vkgl_module *modules, int count);
    void (*program_destroy)(vkgl_program *program);
    /* 1 for a compute program. */
    int (*program_is_compute)(vkgl_program *program);
    /* 1 when the vertex stage is the library's own: three vertices cover
       everything. */
    int (*program_is_fullscreen)(vkgl_program *program);
    /* The local size of a compute program. */
    void (*program_local_size)(vkgl_program *program, uint32_t out[3]);
    int (*program_resource_count)(vkgl_program *program);
    const vkgl_resource *(*program_resource)(vkgl_program *program, int index);
    int (*program_member_count)(vkgl_program *program);
    const vkgl_member *(*program_member)(vkgl_program *program, int index);

    /* Draws into what is current. 1 when recorded. */
    int (*draw)(const vkgl_draw_call *call);
    /* Runs a compute program over `groups`. 1 when recorded. */
    int (*dispatch)(vkgl_program *program, const vkgl_binding *bindings, int binding_count, const uint32_t groups[3]);

    /* A target of `width` x `height` pixels, cleared to transparent. NULL
       on failure. */
    vkgl_target *(*target_create)(int width, int height, int depth_stencil);
    void (*target_destroy)(vkgl_target *target);
    void (*target_size)(vkgl_target *target, int *width, int *height);
    /* Every pixel to `color` (premultiplied RGBA), and the depth and
       stencil buffers to their start. */
    void (*target_clear)(vkgl_target *target, const float color[4]);
    /* What follows, GL's draws too, goes into `target` instead of what GL
       has bound, until target_end(). The target stands for the rectangle
       whose bottom left corner is (`x`, `y`) in the pixels GL's viewport
       is given in: what would have been drawn there lands in the target,
       at the same place of the picture. Nests. 1 on success. */
    int (*target_begin)(vkgl_target *target, int x, int y);
    void (*target_end)(vkgl_target *target);
    /* The pixels, RGBA, the top row first: width * height * 4 bytes. 1 on
       success. */
    int (*target_read)(vkgl_target *target, void *pixels);

    /* What is current, as a rectangle (x, y of its bottom left corner,
       width, height) in the pixels GL's viewport is given in, and that
       viewport. 0 when there is nothing to draw into. */
    int (*current_rect)(int out[4]);
    void (*current_viewport)(int out[4]);

    /* Lays a target, as the picture it is, over the rectangle `rect` of what
       is current (as current_rect gives one): premultiplied colour, times
       the 4 floats of `tint` (NULL for none), honouring the scissor and the
       stencil GL has set. 1 on success. */
    int (*blit)(vkgl_target *target, const int rect[4], const float tint[4]);

    /* Lays a GL texture over the whole of a target, in place of what it
       held: the place (x, y) of the target, (0, 0) at the start of its
       first row and (1, 1) at the end of its last, reads the texture at
       (x, y) * place[0..1] + place[2..3]. That turns over the rows of a
       texture stored the other way round, and takes a region out of a
       larger one. Sampled the way the texture's parameters say. 1 on
       success. */
    int (*copy_texture)(vkgl_target *target, uint32_t texture, const float place[4]);

    /* SPIR-V from its assembly text. `*words` is to be given back to
       release_words(). 1 on success. */
    int (*assemble)(const char *text, size_t length, uint32_t **words, size_t *word_count);
    void (*release_words)(uint32_t *words);
} vkgl_direct_api;

#ifdef __cplusplus
}
#endif

#endif /* KIVY_VKGL_DIRECT_H */
