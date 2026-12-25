/*
 * vkgl_platform.h - what differs between platforms, and nothing else.
 *
 * Everything in the library but this is plain Vulkan. One file per platform
 * answers the four questions below, and setup.py compiles the one for the
 * platform being built:
 *
 *   vkgl_platform_apple.cpp    macOS and iOS: MoltenVK, a CAMetalLayer
 *
 * A new platform is a new file (a Win32, Wayland, X11 or Android surface
 * and, usually, nothing for the other three), its row in setup.py and its
 * row in tools/build_vulkan_dependencies.py.
 */

#ifndef VKGL_PLATFORM_H
#define VKGL_PLATFORM_H

#include <vector>

#include <vulkan/vulkan.h>

namespace vkgl {
namespace platform {

/* The instance extension a window surface needs beside VK_KHR_surface. */
const char *surfaceExtension();

/* Settings for this platform's Vulkan implementation, given to it through
   VK_EXT_layer_settings when the instance offers that. What a setting
   points to has to outlive the call (static storage). May add none. */
void layerSettings(std::vector<VkLayerSettingEXT> &settings);

/* A surface on the window's native handle: what vkgl_surface_create was
   given (a CAMetalLayer on Apple). */
VkResult createSurface(VkInstance instance, void *nativeHandle, VkSurfaceKHR *surface);

/* Called around each group of Vulkan calls that may leave platform
   objects to be released (see Scope). scopeEnter's result is handed back
   to scopeLeave. Both may do nothing. */
void *scopeEnter();
void scopeLeave(void *token);

/* scopeEnter / scopeLeave for a C++ scope. On Apple this is an autorelease
   pool: MoltenVK leaves autoreleased Metal objects behind, and Python's
   main loop drains nothing. It is kept to single calls and never held
   across a return to Python. */
struct Scope {
    Scope() : token(scopeEnter()) {}
    ~Scope() { scopeLeave(token); }
    Scope(const Scope &) = delete;
    Scope &operator=(const Scope &) = delete;

private:
    void *token;
};

} /* namespace platform */
} /* namespace vkgl */

#endif /* VKGL_PLATFORM_H */
