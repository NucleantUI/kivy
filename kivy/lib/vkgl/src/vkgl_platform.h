/*
 * vkgl_platform.h - what differs between platforms, and nothing else.
 *
 * Everything in the library but this is plain Vulkan. One file per platform
 * answers the five questions below, and setup.py compiles the one for the
 * platform being built:
 *
 *   vkgl_platform_apple.cpp    macOS and iOS: MoltenVK, a CAMetalLayer
 *
 * A new platform is a new file (where its Vulkan drivers are, a Win32,
 * Wayland, X11 or Android surface and, usually, nothing for the other
 * three), its surface's part of the Vulkan headers below, its row in
 * setup.py and its row in tools/build_vulkan_dependencies.py.
 */

#ifndef VKGL_PLATFORM_H
#define VKGL_PLATFORM_H

#include <string>
#include <vector>

/* The part of the Vulkan headers that is the platform's own. */
#if defined(__APPLE__)
#define VK_USE_PLATFORM_METAL_EXT 1
#endif

/* Vulkan, through volk: no Vulkan library is linked. Every vk* function is
   a pointer, filled from the driver that loadDriver() opens when the device
   is made. In a namespace, so that the pointers are never taken for the
   functions of the same names a driver exports. */
#define VOLK_NAMESPACE 1
#include <volk/volk.h>

namespace vkgl {
namespace platform {

/* Opens the Vulkan driver to draw with and returns its
   vkGetInstanceProcAddr, which every other function is asked from. `driver`
   is what KIVY_VULKAN_DRIVER says:

     ""              the platform's own (MoltenVK on Apple)
     "swiftshader"   SwiftShader: Vulkan on the CPU, where there is no GPU
     anything else   the path of a Vulkan library

   nullptr when it cannot be opened, and `error` says why. The driver stays
   open for as long as the process lives. */
PFN_vkGetInstanceProcAddr loadDriver(const std::string &driver, std::string &error);

/* The instance extension a window surface needs beside VK_KHR_surface. */
const char *surfaceExtension();

/* Settings for this platform's own driver, given through
   VK_EXT_layer_settings when the instance offers that (another driver
   ignores what is not addressed to it). What a setting points to has to
   outlive the call (static storage). May add none. */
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
