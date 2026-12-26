# What other extensions may cimport from the Vulkan backend. No C header is
# pulled in here on purpose: see vkgl.pxd.

from libc.stdint cimport uint32_t, uint64_t, int32_t

# The Vulkan objects, for whoever shares the device (Skia).
cdef struct VulkanHandles:
    void *instance
    void *physical_device
    void *device
    void *queue
    uint32_t queue_family_index
    uint32_t api_version
    # vkGetInstanceProcAddr of the Vulkan library in use.
    void *get_instance_proc_addr
    const char *const *instance_extensions
    uint32_t instance_extension_count
    const char *const *device_extensions
    uint32_t device_extension_count

# The VkImage behind a GL texture.
cdef struct VulkanTextureInfo:
    uint64_t image
    uint32_t format
    uint32_t layout
    uint32_t usage
    int32_t width
    int32_t height
    int32_t levels

# The GLES2 function called `name`, or NULL.
cdef void *vulkan_get_proc_address(const char *name) noexcept nogil
# False until init() succeeded.
cdef bint vulkan_handles(VulkanHandles *out) noexcept nogil
# False when the texture doesn't exist or has no image yet.
cdef bint vulkan_texture_info(uint32_t texture, VulkanTextureInfo *out) noexcept nogil
cdef void vulkan_texture_set_layout(uint32_t texture, uint32_t layout) noexcept nogil
# Submits what the GL side has recorded and waits for it.
cdef void vulkan_flush_pending() noexcept nogil

# Drawing into a texture's image from outside, on the same queue (Skia). See
# kivy_vkgl.h, "Drawing into a texture from outside".
cdef bint vulkan_texture_draw_begin(
    uint32_t texture, int width, int height,
    VulkanTextureInfo *out) noexcept nogil
cdef void vulkan_texture_draw_end(
    uint32_t texture, uint32_t layout, bint mipmaps) noexcept nogil
cdef void *vulkan_texture_drawer(uint32_t texture) noexcept nogil
cdef void vulkan_texture_set_drawer(
    uint32_t texture, void *drawer,
    void (*release)(void *) noexcept nogil) noexcept nogil
# Called once before the device is destroyed.
cdef void vulkan_at_shutdown(void (*callback)() noexcept nogil) noexcept nogil

# The functions that draw with Vulkan itself: a const vkgl_direct_api *,
# whose type vkgl_direct.pxd has.
cdef const void *vulkan_direct_table() noexcept nogil


cdef class VulkanSurface:
    cdef void *_surface
    cdef int _width
    cdef int _height
    cdef bint _has_window

    cdef void _create(self, void *native_handle, int width, int height) except *
