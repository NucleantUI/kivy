# distutils: language = c++
# Docstrings: _skia.pyi.

from libc.stdint cimport uint32_t, uint64_t, int32_t
from libc.stdlib cimport calloc, free

from kivy.graphics.vulkan_backend.vulkan_context cimport (
    VulkanHandles, VulkanTextureInfo, vulkan_handles,
    vulkan_texture_draw_begin, vulkan_texture_draw_end,
    vulkan_texture_drawer, vulkan_texture_set_drawer, vulkan_at_shutdown)

from kivy.graphics.texture import TextureRegion

__all__ = (
    'SkiaError', 'Font', 'gpu_available', 'text_extents', 'font_metrics',
    'draw_text', 'image_size', 'draw_image', 'image_pixels', 'encode_image')


cdef extern from "skia_implem.h" nogil:
    ctypedef struct kvskia_vulkan:
        void *instance
        void *physical_device
        void *device
        void *queue
        uint32_t queue_family_index
        void *get_instance_proc_addr
        const char *const *instance_extensions
        uint32_t instance_extension_count
        const char *const *device_extensions
        uint32_t device_extension_count

    ctypedef struct kvskia_image:
        uint64_t image
        uint32_t format
        uint32_t layout
        uint32_t usage
        int32_t width
        int32_t height

    ctypedef struct kvskia_backend:
        int (*vulkan)(kvskia_vulkan *out) noexcept nogil
        int (*draw_begin)(
            uint32_t texture, int width, int height,
            kvskia_image *out) noexcept nogil
        void (*draw_end)(
            uint32_t texture, uint32_t layout, int mipmaps) noexcept nogil
        void *(*drawer)(uint32_t texture) noexcept nogil
        void (*set_drawer)(
            uint32_t texture, void *drawer,
            void (*release)(void *) noexcept nogil) noexcept nogil
        void (*at_shutdown)(void (*callback)() noexcept nogil) noexcept nogil

    void kvskia_set_backend(const kvskia_backend *backend)
    int kvskia_gpu_available()
    const char *kvskia_last_error()

    ctypedef struct kvskia_font:
        const char *path
        float size
        int hinting
        int antialias
        int underline
        int strikethrough
        float outline_width

    ctypedef struct kvskia_extents:
        int width
        int height
        int ink_top
        int ink_bottom

    ctypedef struct kvskia_text_run:
        const char *utf8
        size_t length
        float x
        float y
        float color[4]
        float outline_color[4]
        kvskia_font font

    int kvskia_text_extents(
        const kvskia_font *font, const char *utf8, size_t length,
        kvskia_extents *out)
    int kvskia_font_metrics(
        const kvskia_font *font, int *ascent, int *descent)
    int kvskia_draw_text(
        uint32_t texture, int width, int height, int mipmaps,
        const kvskia_text_run *runs, size_t count)

    int kvskia_image_size(
        const void *data, size_t length, int *width, int *height)
    int kvskia_draw_image(
        uint32_t texture, int width, int height, int mipmaps, int x, int y,
        const void *data, size_t length)
    int kvskia_image_pixels(
        const void *data, size_t length, void *out, size_t out_length)
    int kvskia_encode_image(
        const char *format, const void *pixels, int width, int height,
        int channels, int flipped, int quality, void **out,
        size_t *out_length)
    void kvskia_free(void *memory)


# The Vulkan backend is in another extension module: Skia's side is given
# these to reach it.

cdef int _backend_vulkan(kvskia_vulkan *out) noexcept nogil:
    cdef VulkanHandles handles
    if not vulkan_handles(&handles):
        return 0
    out.instance = handles.instance
    out.physical_device = handles.physical_device
    out.device = handles.device
    out.queue = handles.queue
    out.queue_family_index = handles.queue_family_index
    out.get_instance_proc_addr = handles.get_instance_proc_addr
    out.instance_extensions = handles.instance_extensions
    out.instance_extension_count = handles.instance_extension_count
    out.device_extensions = handles.device_extensions
    out.device_extension_count = handles.device_extension_count
    return 1


cdef int _backend_draw_begin(
        uint32_t texture, int width, int height,
        kvskia_image *out) noexcept nogil:
    cdef VulkanTextureInfo info
    if not vulkan_texture_draw_begin(texture, width, height, &info):
        return 0
    out.image = info.image
    out.format = info.format
    out.layout = info.layout
    out.usage = info.usage
    out.width = info.width
    out.height = info.height
    return 1


cdef void _backend_draw_end(
        uint32_t texture, uint32_t layout, int mipmaps) noexcept nogil:
    vulkan_texture_draw_end(texture, layout, mipmaps != 0)


cdef void *_backend_drawer(uint32_t texture) noexcept nogil:
    return vulkan_texture_drawer(texture)


cdef void _backend_set_drawer(
        uint32_t texture, void *drawer,
        void (*release)(void *) noexcept nogil) noexcept nogil:
    vulkan_texture_set_drawer(texture, drawer, release)


cdef void _backend_at_shutdown(void (*callback)() noexcept nogil) noexcept nogil:
    vulkan_at_shutdown(callback)


cdef void _connect_backend():
    cdef kvskia_backend backend
    backend.vulkan = _backend_vulkan
    backend.draw_begin = _backend_draw_begin
    backend.draw_end = _backend_draw_end
    backend.drawer = _backend_drawer
    backend.set_drawer = _backend_set_drawer
    backend.at_shutdown = _backend_at_shutdown
    kvskia_set_backend(&backend)


_connect_backend()


class SkiaError(Exception):
    pass


cdef object _error():
    return SkiaError(kvskia_last_error().decode('utf-8', 'replace'))


cdef class Font:
    cdef kvskia_font _font
    cdef bytes _path

    def __init__(self, path, size, hinting=2, antialias=True,
                 underline=False, strikethrough=False, outline_width=0):
        self._path = path if isinstance(path, bytes) else path.encode('utf-8')
        self._font.path = self._path
        self._font.size = size
        self._font.hinting = hinting
        self._font.antialias = bool(antialias)
        self._font.underline = bool(underline)
        self._font.strikethrough = bool(strikethrough)
        self._font.outline_width = outline_width or 0


def gpu_available():
    return bool(kvskia_gpu_available())


def text_extents(Font font not None, text):
    cdef bytes utf8 = text if isinstance(text, bytes) else text.encode('utf-8')
    cdef kvskia_extents extents
    if not kvskia_text_extents(&font._font, utf8, len(utf8), &extents):
        raise _error()
    return extents.width, extents.height, extents.ink_top, extents.ink_bottom


def font_metrics(Font font not None):
    cdef int ascent = 0, descent = 0
    if not kvskia_font_metrics(&font._font, &ascent, &descent):
        raise _error()
    return ascent, descent


cdef tuple _whole(texture):
    # The texture `texture` is a part of, and where in it. A texture with
    # mipmaps whose size is not a power of two is a region of one that is.
    cdef int x = 0, y = 0
    while isinstance(texture, TextureRegion):
        x += texture.x
        y += texture.y
        texture = texture.owner
    return texture, x, y


cdef kvskia_text_run *_native_runs(
        list runs, list kept, int left, int top) except NULL:
    # `kept` holds each run's bytes for as long as the result points into
    # them; the caller frees the result.
    cdef size_t count = len(runs), index
    cdef kvskia_text_run *native
    cdef kvskia_text_run *run
    cdef Font font
    cdef bytes utf8
    native = <kvskia_text_run *>calloc(count + 1, sizeof(kvskia_text_run))
    if native == NULL:
        raise MemoryError()
    try:
        for index in range(count):
            text, x, y, color, outline_color, font = runs[index]
            utf8 = text if isinstance(text, bytes) else text.encode('utf-8')
            kept.append(utf8)
            run = &native[index]
            run.utf8 = utf8
            run.length = len(utf8)
            run.x = left + x
            run.y = top + y
            for channel in range(4):
                run.color[channel] = color[channel]
                run.outline_color[channel] = outline_color[channel]
            run.font = font._font
    except BaseException:
        free(native)
        raise
    return native


def draw_text(texture, list runs not None):
    cdef list kept = []
    cdef kvskia_text_run *native
    cdef int drawn
    whole, x, y = _whole(texture)
    if not whole.id:
        return False
    native = _native_runs(runs, kept, x, y)
    drawn = kvskia_draw_text(
        whole.id, whole.width, whole.height, bool(whole.mipmap), native,
        len(runs))
    free(native)
    if not drawn:
        raise _error()
    return True


def image_size(const unsigned char[::1] data not None):
    cdef int width = 0, height = 0
    if data.shape[0] == 0:
        return None
    if not kvskia_image_size(&data[0], data.shape[0], &width, &height):
        return None
    return width, height


def draw_image(texture, const unsigned char[::1] data not None):
    whole, x, y = _whole(texture)
    if not whole.id:
        return False
    if data.shape[0] == 0 or not kvskia_draw_image(
            whole.id, whole.width, whole.height, bool(whole.mipmap), x, y,
            &data[0], data.shape[0]):
        raise _error()
    return True


def image_pixels(const unsigned char[::1] data not None, int width,
                 int height):
    cdef bytearray pixels = bytearray(<Py_ssize_t>width * height * 4)
    cdef unsigned char[::1] out = pixels
    if data.shape[0] == 0 or out.shape[0] == 0:
        return None
    if not kvskia_image_pixels(
            &data[0], data.shape[0], &out[0], out.shape[0]):
        return None
    return bytes(pixels)


def encode_image(fmt, const unsigned char[::1] pixels not None, int width,
                 int height, int channels=4, flipped=False, int quality=90):
    cdef bytes name = fmt if isinstance(fmt, bytes) else fmt.encode('utf-8')
    cdef void *encoded = NULL
    cdef size_t length = 0
    if width <= 0 or height <= 0 or channels not in (3, 4) or \
            pixels.shape[0] < <Py_ssize_t>width * height * channels:
        raise ValueError(
            'pixels do not hold a {}x{} image of {} channels'.format(
                width, height, channels))
    if not kvskia_encode_image(
            name, &pixels[0], width, height, channels, bool(flipped),
            quality, &encoded, &length):
        raise _error()
    try:
        return (<char *>encoded)[:length]
    finally:
        kvskia_free(encoded)
