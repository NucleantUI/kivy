/*
 * vkgl_platform_apple.cpp - macOS and iOS (see vkgl_platform.h).
 *
 * Vulkan is MoltenVK, linked directly: it exports the vk* functions itself,
 * there is no Vulkan loader on Apple platforms. A window's surface is made
 * on its CAMetalLayer.
 *
 * Plain C++: the two things needed from Objective-C are runtime functions.
 */

#ifndef VK_USE_PLATFORM_METAL_EXT
#define VK_USE_PLATFORM_METAL_EXT 1
#endif

#include "vkgl_platform.h"

#include <cstdlib>

extern "C" {
void *objc_autoreleasePoolPush(void);
void objc_autoreleasePoolPop(void *);
}

namespace vkgl {
namespace platform {

const char *surfaceExtension() { return "VK_EXT_metal_surface"; }

void layerSettings(std::vector<VkLayerSettingEXT> &settings) {
    /* Never bind descriptors through Metal argument buffers. On Apple
       silicon MoltenVK would, and an image imported from elsewhere is then
       not made resident for sampling; a handful of textures per set gains
       nothing from them. */
    static const int32_t never = 0; /* MVK_CONFIG_USE_METAL_ARGUMENT_BUFFERS_NEVER */
    VkLayerSettingEXT setting{};
    setting.pLayerName = "MoltenVK";
    setting.pSettingName = "MVK_CONFIG_USE_METAL_ARGUMENT_BUFFERS";
    setting.type = VK_LAYER_SETTING_TYPE_INT32_EXT;
    setting.valueCount = 1;
    setting.pValues = &never;
    settings.push_back(setting);

    /* MoltenVK logs every instance, device and pipeline at "info". Keep
       warnings and errors, unless the environment asks for something. */
    if (!std::getenv("MVK_CONFIG_LOG_LEVEL")) {
        static const int32_t warnings = 2; /* MVK_CONFIG_LOG_LEVEL_WARNING */
        VkLayerSettingEXT logLevel{};
        logLevel.pLayerName = "MoltenVK";
        logLevel.pSettingName = "MVK_CONFIG_LOG_LEVEL";
        logLevel.type = VK_LAYER_SETTING_TYPE_INT32_EXT;
        logLevel.valueCount = 1;
        logLevel.pValues = &warnings;
        settings.push_back(logLevel);
    }
}

VkResult createSurface(VkInstance instance, void *nativeHandle, VkSurfaceKHR *surface) {
    VkMetalSurfaceCreateInfoEXT info{};
    info.sType = VK_STRUCTURE_TYPE_METAL_SURFACE_CREATE_INFO_EXT;
    info.pLayer = (const CAMetalLayer *)nativeHandle;
    return vkCreateMetalSurfaceEXT(instance, &info, nullptr, surface);
}

void *scopeEnter() { return objc_autoreleasePoolPush(); }

void scopeLeave(void *token) { objc_autoreleasePoolPop(token); }

} /* namespace platform */
} /* namespace vkgl */
