'''
Vulkan context
==============

The Vulkan device Kivy's GL calls run on, and the surfaces they draw into.

The implementation is C++ (``kivy/lib/vkgl``), compiled into this extension.
:func:`init` creates the instance and the device once per process. A
:class:`VulkanSurface` is what OpenGL calls framebuffer 0: made on a window's
native handle (its ``CAMetalLayer`` on macOS and iOS) it presents to that
window, made without one it is an offscreen surface (what the tests use).

.. versionadded:: 3.0.0
'''

from libc.stdint cimport uintptr_t, uint32_t
from kivy.graphics.vulkan_backend cimport vkgl

__all__ = ('init', 'shutdown', 'device_name', 'VulkanSurface')


cdef bint _initialized = False


def init():
    '''Create the Vulkan instance, device and GL context. Does nothing when
    called again.

    :raises: `RuntimeError` when no usable Vulkan device is found.
    '''
    global _initialized
    if _initialized:
        return
    if not vkgl.vkgl_init():
        raise RuntimeError(
            'Vulkan: could not initialize: {}'.format(
                vkgl.vkgl_last_error().decode('utf-8', 'replace')))
    _initialized = True


def shutdown():
    '''Destroy the device and everything made on it. Every
    :class:`VulkanSurface` is dead afterwards, and :func:`init` will not
    create a second device.
    '''
    global _initialized
    if _initialized:
        vkgl.vkgl_shutdown()
        _initialized = False


def device_name():
    '''The name of the GPU, or an empty string before :func:`init`.'''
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
    out.instance_extensions = handles.instance_extensions
    out.instance_extension_count = handles.instance_extension_count
    out.device_extensions = handles.device_extensions
    out.device_extension_count = handles.device_extension_count
    return True


cdef bint vulkan_texture_info(uint32_t texture, VulkanTextureInfo *out) noexcept nogil:
    cdef vkgl.vkgl_texture_info info
    if not vkgl.vkgl_texture_info_get(texture, &info):
        return False
    out.image = info.image
    out.format = info.format
    out.layout = info.layout
    out.usage = info.usage
    out.width = info.width
    out.height = info.height
    out.levels = info.levels
    return True


cdef void vulkan_texture_set_layout(uint32_t texture, uint32_t layout) noexcept nogil:
    vkgl.vkgl_texture_set_layout(texture, layout)


cdef void vulkan_flush_pending() noexcept nogil:
    vkgl.vkgl_flush_pending()


cdef class VulkanSurface:
    '''Framebuffer 0: what Kivy draws a window's content into.

    :Parameters:
        `width`, `height`: int
            Size in pixels.
        `native_handle`: int, defaults to 0
            Address of what the platform makes a Vulkan surface on: the
            window's ``CAMetalLayer`` on macOS and iOS. Without one the
            surface is offscreen: :meth:`present` finishes the frame and
            shows nothing.

    The first surface created becomes the current one.
    '''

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
        '''Size in pixels, as last set.'''
        return self._width, self._height

    @property
    def has_window(self):
        '''True when the surface presents to a window.'''
        return bool(self._has_window)

    def make_current(self):
        '''Make this surface framebuffer 0 for the GL calls that follow.'''
        if self._surface != NULL:
            vkgl.vkgl_surface_make_current(<vkgl.vkgl_surface *>self._surface)

    def resize(self, int width, int height):
        '''Change the size, in pixels. What was drawn is lost.'''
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
        '''End the frame: submit what was drawn and, with a window, show it.

        Returns False when there is a window and the frame could not be
        shown (it has no area, for instance).
        '''
        cdef int shown
        if self._surface == NULL:
            return False
        with nogil:
            shown = vkgl.vkgl_surface_present(
                <vkgl.vkgl_surface *>self._surface)
        return bool(shown)

    def set_vsync(self, vsync):
        '''Whether :meth:`present` waits for the display. On by default.'''
        if self._surface != NULL:
            vkgl.vkgl_surface_set_vsync(
                <vkgl.vkgl_surface *>self._surface, 1 if vsync else 0)

    def capture_next_present(self):
        '''For tests: make the next :meth:`present` that shows a frame keep
        a copy of the image it hands to the display. :meth:`captured` gives
        it back.
        '''
        if self._surface != NULL:
            vkgl.vkgl_surface_capture_next_present(
                <vkgl.vkgl_surface *>self._surface)

    def captured(self):
        '''What the last captured :meth:`present` handed to the display, as
        ``(width, height, pixels)``: `pixels` is 8-bit RGBA, the rows from
        the top of the display down. ``None`` when there is none: no
        window, nothing presented since :meth:`capture_next_present`, or a
        swapchain whose images cannot be read.
        '''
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
        '''Free the surface. It cannot be used afterwards.'''
        if self._surface != NULL:
            vkgl.vkgl_surface_destroy(<vkgl.vkgl_surface *>self._surface)
            self._surface = NULL
