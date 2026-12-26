# The C api of kivy/lib/vkgl. Only vulkan_context.pyx cimports this: the
# library is compiled into that extension, so its symbols exist nowhere else.
# Other extensions go through the cdef functions vulkan_context.pxd declares.

from libc.stdint cimport uint32_t, uint64_t, int32_t

cdef extern from "kivy_vkgl.h" nogil:
    ctypedef struct vkgl_surface:
        pass

    ctypedef struct vkgl_handles:
        void *instance
        void *physical_device
        void *device
        void *queue
        uint32_t queue_family_index
        uint32_t api_version
        void *get_instance_proc_addr
        const char *const *instance_extensions
        uint32_t instance_extension_count
        const char *const *device_extensions
        uint32_t device_extension_count

    ctypedef struct vkgl_texture_info:
        uint64_t image
        uint32_t format
        uint32_t layout
        uint32_t usage
        int32_t width
        int32_t height
        int32_t levels

    int vkgl_init(const char *driver)
    void vkgl_shutdown()
    const char *vkgl_last_error()
    const char *vkgl_device_name()
    void *vkgl_get_proc_address(const char *name)

    vkgl_surface *vkgl_surface_create(void *native_handle, int width, int height)
    int vkgl_surface_resize(vkgl_surface *surface, int width, int height)
    void vkgl_surface_make_current(vkgl_surface *surface)
    int vkgl_surface_present(vkgl_surface *surface)
    void vkgl_surface_set_vsync(vkgl_surface *surface, int vsync)
    void vkgl_surface_capture_next_present(vkgl_surface *surface)
    int vkgl_surface_captured(
        vkgl_surface *surface, int *width, int *height, void *pixels)
    void vkgl_surface_destroy(vkgl_surface *surface)

    int vkgl_vulkan_handles(vkgl_handles *out)
    int vkgl_texture_info_get(uint32_t name, vkgl_texture_info *out)
    void vkgl_texture_set_layout(uint32_t name, uint32_t layout)
    void vkgl_flush_pending()

    int vkgl_texture_draw_begin(
        uint32_t name, int width, int height, vkgl_texture_info *out)
    void vkgl_texture_draw_end(uint32_t name, uint32_t layout, int mipmaps)
    void *vkgl_texture_drawer(uint32_t name)
    void vkgl_texture_set_drawer(
        uint32_t name, void *drawer, void (*release)(void *) noexcept nogil)
    void vkgl_at_shutdown(void (*callback)() noexcept nogil)

    const void *vkgl_direct_table()
