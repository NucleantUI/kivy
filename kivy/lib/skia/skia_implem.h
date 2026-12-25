/*
 * skia_implem.h - what Kivy's `skia` text and image providers ask Skia for.
 *
 * Text is measured and drawn, images are decoded and drawn, by Skia (Ganesh
 * on Vulkan) straight into the VkImage behind a Kivy texture: the Vulkan
 * backend (kivy/lib/vkgl) owns the device and the image, Skia shares both.
 * No pixel goes through Python.
 *
 * Vulkan only. There is no other way to draw: without the Vulkan backend,
 * drawing fails.
 *
 * The Vulkan backend lives in another extension module, so it is reached
 * through the functions kvskia_set_backend() is given, never linked.
 *
 * What is drawn is the texture's pixel rows, first row at the top: the order
 * Kivy's image data comes in. A texture Kivy flips for that
 * (Texture.flip_vertical(), as it does for its images and text) shows
 * upright.
 *
 * Skia's pixels are premultiplied by their alpha and Kivy blends textures as
 * straight alpha, so every draw ends by dividing the color by the alpha.
 * Where text leaves a texel empty it still gets the text's color, at alpha
 * 0: sampled between texels, the text keeps its color to the edge.
 *
 * Main thread only.
 */

#ifndef KIVY_SKIA_IMPLEM_H
#define KIVY_SKIA_IMPLEM_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* MARK: - The Vulkan backend */

/* The Vulkan objects Skia makes its context on. */
typedef struct kvskia_vulkan {
    void *instance;
    void *physical_device;
    void *device;
    void *queue;
    uint32_t queue_family_index;
    /* vkGetInstanceProcAddr. */
    void *get_instance_proc_addr;
    const char *const *instance_extensions;
    uint32_t instance_extension_count;
    const char *const *device_extensions;
    uint32_t device_extension_count;
} kvskia_vulkan;

/* The image behind a texture, one level. */
typedef struct kvskia_image {
    uint64_t image;
    uint32_t format;
    uint32_t layout;
    uint32_t usage;
    int32_t width;
    int32_t height;
} kvskia_image;

/* The backend's side of a draw: kivy_vkgl.h, "Drawing into a texture from
   outside". Each returns nonzero on success where it returns an int. */
typedef struct kvskia_backend {
    int (*vulkan)(kvskia_vulkan *out);
    int (*draw_begin)(uint32_t texture, int width, int height, kvskia_image *out);
    void (*draw_end)(uint32_t texture, uint32_t layout, int mipmaps);
    void *(*drawer)(uint32_t texture);
    void (*set_drawer)(uint32_t texture, void *drawer, void (*release)(void *));
    void (*at_shutdown)(void (*callback)(void));
} kvskia_backend;

/* Before anything is drawn. */
void kvskia_set_backend(const kvskia_backend *backend);

/* 1 when Skia has a context on the backend's device (made at the first call
   that needs it). */
int kvskia_gpu_available(void);

/* Why the last call that failed did. Never NULL. */
const char *kvskia_last_error(void);

/* MARK: - Text */

typedef struct kvskia_font {
    /* The font file, utf-8. */
    const char *path;
    float size;
    /* 0 none, 1 slight, 2 normal, 3 full. */
    int hinting;
    int antialias;
    int underline;
    int strikethrough;
    /* An outline grows what is measured and drawn by its width on every
       side. */
    float outline_width;
} kvskia_font;

typedef struct kvskia_extents {
    /* The advance and the line's height (ascent + descent). */
    int width;
    int height;
    /* Where the ink is in that line box: its first and one past its last
       row, from the top. Equal when there is none. */
    int ink_top;
    int ink_bottom;
} kvskia_extents;

int kvskia_text_extents(const kvskia_font *font, const char *utf8, size_t length, kvskia_extents *out);

/* Both positive, in whole pixels. */
int kvskia_font_metrics(const kvskia_font *font, int *ascent, int *descent);

typedef struct kvskia_text_run {
    const char *utf8;
    size_t length;
    /* The top left of the run's line box, in the texture's rows. */
    float x;
    float y;
    /* Straight alpha. */
    float color[4];
    float outline_color[4];
    kvskia_font font;
} kvskia_text_run;

/* Clears texture `texture` (given storage of width x height if it has none)
   and draws `runs` into it. */
int kvskia_draw_text(
    uint32_t texture, int width, int height, int mipmaps, const kvskia_text_run *runs, size_t count);

/* MARK: - Images */

/* The size of the encoded image `data`, as it is shown (a photo's
   orientation applied). */
int kvskia_image_size(const void *data, size_t length, int *width, int *height);

/* Clears texture `texture` (width x height) and writes the decoded image
   into it, its top left at (x, y). */
int kvskia_draw_image(
    uint32_t texture, int width, int height, int mipmaps, int x, int y, const void *data, size_t length);

/* The decoded image as RGBA bytes, straight alpha, first row first, into
   `out` (width * height * 4 bytes, of kvskia_image_size). */
int kvskia_image_pixels(const void *data, size_t length, void *out, size_t out_length);

/* `pixels` encoded as `format`: "png", "jpg" / "jpeg" or "webp" (`quality`
   0-100 for the lossy ones). The pixels are `channels` bytes each, 3 (RGB)
   or 4 (RGBA, straight alpha), rows packed, first row first; with `flipped`
   the last row is the image's first. `*out` receives the encoded bytes, to
   be given back to kvskia_free(). */
int kvskia_encode_image(
    const char *format, const void *pixels, int width, int height, int channels, int flipped, int quality,
    void **out, size_t *out_length);

void kvskia_free(void *memory);

#ifdef __cplusplus
}
#endif

#endif /* KIVY_SKIA_IMPLEM_H */
