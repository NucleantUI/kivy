from os import environ

from libc.stdint cimport uintptr_t, uint32_t
from kivy.graphics.vulkan_backend cimport vkgl

__all__ = ('init', 'shutdown', 'device_name', 'VulkanSurface')


cdef bint _initialized = False


def init():
    global _initialized
    if _initialized:
        return
    cdef bytes driver = environ.get('KIVY_VULKAN_DRIVER', '').encode('utf-8')
    if not vkgl.vkgl_init(driver):
        raise RuntimeError(
            'Vulkan: could not initialize: {}'.format(
                vkgl.vkgl_last_error().decode('utf-8', 'replace')))
    _initialized = True


def shutdown():
    global _initialized
    if _initialized:
        vkgl.vkgl_shutdown()
        _initialized = False


def device_name():
    return vkgl.vkgl_device_name().decode('utf-8', 'replace')


cdef void *vulkan_get_proc_address(const char *name) noexcept nogil:
    return vkgl.vkgl_get_proc_address(name)


cdef bint vulkan_handles(VulkanHandles *out) noexcept nogil:
    cdef vkgl.vkgl_handles handles
    if not vkgl.vkgl_vulkan_handles(&handles):
        return False
    out.instance = handles.instance
    out.physical_device = handles.physical_device
    out.device = handles.device
    out.queue = handles.queue
    out.queue_family_index = handles.queue_family_index
    out.api_version = handles.api_version
    out.get_instance_proc_addr = handles.get_instance_proc_addr
    out.instance_extensions = handles.instance_extensions
    out.instance_extension_count = handles.instance_extension_count
    out.device_extensions = handles.device_extensions
    out.device_extension_count = handles.device_extension_count
    return True


cdef void _copy_texture_info(
        vkgl.vkgl_texture_info *info, VulkanTextureInfo *out) noexcept nogil:
    out.image = info.image
    out.format = info.format
    out.layout = info.layout
    out.usage = info.usage
    out.width = info.width
    out.height = info.height
    out.levels = info.levels


cdef bint vulkan_texture_info(uint32_t texture, VulkanTextureInfo *out) noexcept nogil:
    cdef vkgl.vkgl_texture_info info
    if not vkgl.vkgl_texture_info_get(texture, &info):
        return False
    _copy_texture_info(&info, out)
    return True


cdef void vulkan_texture_set_layout(uint32_t texture, uint32_t layout) noexcept nogil:
    vkgl.vkgl_texture_set_layout(texture, layout)


cdef void vulkan_flush_pending() noexcept nogil:
    vkgl.vkgl_flush_pending()


cdef bint vulkan_texture_draw_begin(
        uint32_t texture, int width, int height,
        VulkanTextureInfo *out) noexcept nogil:
    cdef vkgl.vkgl_texture_info info
    if not vkgl.vkgl_texture_draw_begin(texture, width, height, &info):
        return False
    _copy_texture_info(&info, out)
    return True


cdef void vulkan_texture_draw_end(
        uint32_t texture, uint32_t layout, bint mipmaps) noexcept nogil:
    vkgl.vkgl_texture_draw_end(texture, layout, mipmaps)


cdef void *vulkan_texture_drawer(uint32_t texture) noexcept nogil:
    return vkgl.vkgl_texture_drawer(texture)


cdef void vulkan_texture_set_drawer(
        uint32_t texture, void *drawer,
        void (*release)(void *) noexcept nogil) noexcept nogil:
    vkgl.vkgl_texture_set_drawer(texture, drawer, release)


cdef void vulkan_at_shutdown(void (*callback)() noexcept nogil) noexcept nogil:
    vkgl.vkgl_at_shutdown(callback)


cdef const void *vulkan_direct_table() noexcept nogil:
    return vkgl.vkgl_direct_table()


cdef class VulkanSurface:
    def __cinit__(self, *args, **kwargs):
        self._surface = NULL
        self._width = 0
        self._height = 0
        self._has_window = False

    def __init__(self, int width, int height, native_handle=0):
        self._create(<void *><uintptr_t>native_handle, width, height)

    cdef void _create(self, void *native_handle, int width, int height) except *:
        init()
        self._surface = vkgl.vkgl_surface_create(native_handle, width, height)
        if self._surface == NULL:
            raise RuntimeError(
                'Vulkan: could not create a surface: {}'.format(
                    vkgl.vkgl_last_error().decode('utf-8', 'replace')))
        self._width = max(1, width)
        self._height = max(1, height)
        self._has_window = native_handle != NULL

    def __dealloc__(self):
        # Not destroyed here: at interpreter exit the device may already be
        # gone, and shutdown() destroys what is left. Use destroy().
        self._surface = NULL

    @property
    def size(self):
        return self._width, self._height

    @property
    def has_window(self):
        return bool(self._has_window)

    def make_current(self):
        if self._surface != NULL:
            vkgl.vkgl_surface_make_current(<vkgl.vkgl_surface *>self._surface)

    def resize(self, int width, int height):
        if self._surface == NULL:
            return
        if not vkgl.vkgl_surface_resize(
                <vkgl.vkgl_surface *>self._surface, width, height):
            raise RuntimeError(
                'Vulkan: could not resize the surface: {}'.format(
                    vkgl.vkgl_last_error().decode('utf-8', 'replace')))
        self._width = max(1, width)
        self._height = max(1, height)

    def present(self):
        cdef int shown
        if self._surface == NULL:
            return False
        with nogil:
            shown = vkgl.vkgl_surface_present(
                <vkgl.vkgl_surface *>self._surface)
        return bool(shown)

    def set_vsync(self, vsync):
        if self._surface != NULL:
            vkgl.vkgl_surface_set_vsync(
                <vkgl.vkgl_surface *>self._surface, 1 if vsync else 0)

    def capture_next_present(self):
        if self._surface != NULL:
            vkgl.vkgl_surface_capture_next_present(
                <vkgl.vkgl_surface *>self._surface)

    def captured(self):
        cdef int width = 0, height = 0
        cdef bytearray pixels
        cdef unsigned char[::1] view
        if self._surface == NULL:
            return None
        if not vkgl.vkgl_surface_captured(
                <vkgl.vkgl_surface *>self._surface, &width, &height, NULL):
            return None
        pixels = bytearray(width * height * 4)
        view = pixels
        vkgl.vkgl_surface_captured(
            <vkgl.vkgl_surface *>self._surface, &width, &height, &view[0])
        return width, height, bytes(pixels)

    def destroy(self):
        if self._surface != NULL:
            vkgl.vkgl_surface_destroy(<vkgl.vkgl_surface *>self._surface)
            self._surface = NULL
