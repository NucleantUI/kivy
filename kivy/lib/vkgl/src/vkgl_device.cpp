/*
 * vkgl_device.cpp - the Vulkan instance and device, memory, and images.
 *
 * One instance and one device serve both a window (surface extensions, a
 * swapchain) and surfaces nothing is shown from. What is particular to a
 * platform's Vulkan comes from vkgl_platform.h.
 */

/* The vk* pointers themselves are in this file. */
#define VOLK_IMPLEMENTATION
#include "vkgl_internal.h"

#include <algorithm>
#include <atomic>

namespace vkgl {

uint64_t makeSerial() {
    static std::atomic<uint64_t> next{1};
    return next.fetch_add(1);
}

static std::string g_lastError;

void setLastError(const std::string &message) { g_lastError = message; }

const std::string &lastError() { return g_lastError; }

/* MARK: - Device */

static bool contains(const std::vector<VkExtensionProperties> &available, const char *name) {
    for (const auto &extension : available) {
        if (std::strcmp(extension.extensionName, name) == 0) return true;
    }
    return false;
}

bool Device::create(const std::string &driver, std::string &error) {
    platform::Scope scope;

    /* The driver: what an instance can be asked from it, then (below) what
       the instance and the device give. */
    PFN_vkGetInstanceProcAddr entry = platform::loadDriver(driver, error);
    if (!entry) return false;
    volkInitializeCustom(entry);
    if (!vkCreateInstance || !vkEnumerateInstanceExtensionProperties) {
        error = "the Vulkan driver creates no instance";
        return false;
    }

    /* Instance. */
    uint32_t count = 0;
    vkEnumerateInstanceExtensionProperties(nullptr, &count, nullptr);
    std::vector<VkExtensionProperties> available(count);
    vkEnumerateInstanceExtensionProperties(nullptr, &count, available.data());
    available.resize(count);

    VkInstanceCreateFlags instanceFlags = 0;
    if (contains(available, "VK_KHR_portability_enumeration")) {
        instanceExtensions.push_back("VK_KHR_portability_enumeration");
        instanceFlags |= 0x00000001; /* VK_INSTANCE_CREATE_ENUMERATE_PORTABILITY_BIT_KHR */
    }
    if (contains(available, "VK_KHR_get_physical_device_properties2")) {
        instanceExtensions.push_back("VK_KHR_get_physical_device_properties2");
    }
    hasSurfaceExtensions =
        contains(available, "VK_KHR_surface") && contains(available, platform::surfaceExtension());
    if (hasSurfaceExtensions) {
        instanceExtensions.push_back("VK_KHR_surface");
        instanceExtensions.push_back(platform::surfaceExtension());
    }

    /* What the platform's Vulkan implementation wants set, if anything. */
    std::vector<VkLayerSettingEXT> layerSettings;
    if (contains(available, "VK_EXT_layer_settings")) platform::layerSettings(layerSettings);
    const bool configurable = !layerSettings.empty();
    if (configurable) instanceExtensions.push_back("VK_EXT_layer_settings");
    VkLayerSettingsCreateInfoEXT settings{};
    settings.sType = VK_STRUCTURE_TYPE_LAYER_SETTINGS_CREATE_INFO_EXT;
    settings.settingCount = (uint32_t)layerSettings.size();
    settings.pSettings = layerSettings.data();

    for (const auto &name : instanceExtensions) instanceExtensionPointers.push_back(name.c_str());

    VkApplicationInfo application{};
    application.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO;
    application.pApplicationName = "Kivy";
    application.pEngineName = "kivy_vkgl";
    application.apiVersion = apiVersion;

    VkInstanceCreateInfo instanceInfo{};
    instanceInfo.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO;
    instanceInfo.pNext = configurable ? &settings : nullptr;
    instanceInfo.flags = instanceFlags;
    instanceInfo.pApplicationInfo = &application;
    instanceInfo.enabledExtensionCount = (uint32_t)instanceExtensionPointers.size();
    instanceInfo.ppEnabledExtensionNames = instanceExtensionPointers.data();
    VkResult result = vkCreateInstance(&instanceInfo, nullptr, &instance);
    if (result != VK_SUCCESS) {
        error = "vkCreateInstance failed (" + std::to_string((int)result) + ")";
        return false;
    }
    volkLoadInstance(instance);

    /* Physical device: the first one with a graphics queue. */
    count = 0;
    vkEnumeratePhysicalDevices(instance, &count, nullptr);
    std::vector<VkPhysicalDevice> physicalDevices(count);
    vkEnumeratePhysicalDevices(instance, &count, physicalDevices.data());
    physicalDevices.resize(count);
    bool found = false;
    for (VkPhysicalDevice candidate : physicalDevices) {
        uint32_t familyCount = 0;
        vkGetPhysicalDeviceQueueFamilyProperties(candidate, &familyCount, nullptr);
        std::vector<VkQueueFamilyProperties> families(familyCount);
        vkGetPhysicalDeviceQueueFamilyProperties(candidate, &familyCount, families.data());
        for (uint32_t index = 0; index < familyCount; index++) {
            if (families[index].queueFlags & VK_QUEUE_GRAPHICS_BIT) {
                physicalDevice = candidate;
                queueFamilyIndex = index;
                hasCompute = (families[index].queueFlags & VK_QUEUE_COMPUTE_BIT) != 0;
                found = true;
                break;
            }
        }
        if (found) break;
    }
    if (!found) {
        error = "no Vulkan device with a graphics queue";
        return false;
    }
    vkGetPhysicalDeviceProperties(physicalDevice, &properties);
    vkGetPhysicalDeviceMemoryProperties(physicalDevice, &memoryProperties);

    /* Device. */
    count = 0;
    vkEnumerateDeviceExtensionProperties(physicalDevice, nullptr, &count, nullptr);
    std::vector<VkExtensionProperties> deviceAvailable(count);
    vkEnumerateDeviceExtensionProperties(physicalDevice, nullptr, &count, deviceAvailable.data());
    deviceAvailable.resize(count);
    /* Has to be enabled when the device offers it. */
    if (contains(deviceAvailable, "VK_KHR_portability_subset")) {
        deviceExtensions.push_back("VK_KHR_portability_subset");
    }
    hasSwapchain = hasSurfaceExtensions && contains(deviceAvailable, "VK_KHR_swapchain");
    if (hasSwapchain) deviceExtensions.push_back("VK_KHR_swapchain");
    for (const auto &name : deviceExtensions) deviceExtensionPointers.push_back(name.c_str());

    float priority = 1;
    VkDeviceQueueCreateInfo queueInfo{};
    queueInfo.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO;
    queueInfo.queueFamilyIndex = queueFamilyIndex;
    queueInfo.queueCount = 1;
    queueInfo.pQueuePriorities = &priority;

    VkDeviceCreateInfo deviceInfo{};
    deviceInfo.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO;
    deviceInfo.queueCreateInfoCount = 1;
    deviceInfo.pQueueCreateInfos = &queueInfo;
    deviceInfo.enabledExtensionCount = (uint32_t)deviceExtensionPointers.size();
    deviceInfo.ppEnabledExtensionNames = deviceExtensionPointers.data();
    result = vkCreateDevice(physicalDevice, &deviceInfo, nullptr, &device);
    if (result != VK_SUCCESS) {
        error = "vkCreateDevice failed (" + std::to_string((int)result) + ")";
        return false;
    }
    /* The device's own functions, in place of the instance's that find the
       device at each call. */
    volkLoadDevice(device);
    vkGetDeviceQueue(device, queueFamilyIndex, 0, &queue);

    VkCommandPoolCreateInfo poolInfo{};
    poolInfo.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO;
    poolInfo.flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT;
    poolInfo.queueFamilyIndex = queueFamilyIndex;
    if (vkCreateCommandPool(device, &poolInfo, nullptr, &commandPool) != VK_SUCCESS) {
        error = "vkCreateCommandPool failed";
        return false;
    }

    /* GLES2's depth and stencil renderbuffers all become one combined
       format, so a depth and a stencil attachment can be one image. */
    const VkFormat candidates[] = {
        VK_FORMAT_D24_UNORM_S8_UINT, VK_FORMAT_D32_SFLOAT_S8_UINT, VK_FORMAT_D16_UNORM_S8_UINT};
    for (VkFormat candidate : candidates) {
        VkFormatProperties formatProperties{};
        vkGetPhysicalDeviceFormatProperties(physicalDevice, candidate, &formatProperties);
        if (formatProperties.optimalTilingFeatures & VK_FORMAT_FEATURE_DEPTH_STENCIL_ATTACHMENT_BIT) {
            depthStencilFormat = candidate;
            break;
        }
    }
    if (depthStencilFormat == VK_FORMAT_UNDEFINED) {
        error = "no depth/stencil format to render to";
        return false;
    }
    return true;
}

void Device::destroy() {
    platform::Scope scope;
    if (device != VK_NULL_HANDLE) {
        vkDeviceWaitIdle(device);
        if (commandPool != VK_NULL_HANDLE) vkDestroyCommandPool(device, commandPool, nullptr);
        vkDestroyDevice(device, nullptr);
    }
    if (instance != VK_NULL_HANDLE) vkDestroyInstance(instance, nullptr);
    commandPool = VK_NULL_HANDLE;
    device = VK_NULL_HANDLE;
    instance = VK_NULL_HANDLE;
}

VkDeviceMemory Device::allocate(const VkMemoryRequirements &requirements, VkMemoryPropertyFlags wanted) const {
    for (uint32_t index = 0; index < memoryProperties.memoryTypeCount; index++) {
        if ((requirements.memoryTypeBits & (1u << index)) == 0) continue;
        if ((memoryProperties.memoryTypes[index].propertyFlags & wanted) != wanted) continue;
        VkMemoryAllocateInfo info{};
        info.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO;
        info.allocationSize = requirements.size;
        info.memoryTypeIndex = index;
        VkDeviceMemory memory = VK_NULL_HANDLE;
        if (vkAllocateMemory(device, &info, nullptr, &memory) == VK_SUCCESS) return memory;
        return VK_NULL_HANDLE;
    }
    return VK_NULL_HANDLE;
}

/* MARK: - Image */

Image *Image::create(
    const Device &device, int width, int height, VkFormat format, int levels,
    VkImageUsageFlags usage, VkImageAspectFlags aspect) {
    VkImageCreateInfo info{};
    info.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO;
    info.imageType = VK_IMAGE_TYPE_2D;
    info.format = format;
    info.extent = {(uint32_t)width, (uint32_t)height, 1};
    info.mipLevels = (uint32_t)levels;
    info.arrayLayers = 1;
    info.samples = VK_SAMPLE_COUNT_1_BIT;
    info.tiling = VK_IMAGE_TILING_OPTIMAL;
    info.usage = usage;
    info.sharingMode = VK_SHARING_MODE_EXCLUSIVE;
    info.initialLayout = VK_IMAGE_LAYOUT_UNDEFINED;

    std::unique_ptr<Image> image(new Image());
    image->format = format;
    image->width = width;
    image->height = height;
    image->levels = levels;
    image->aspect = aspect;
    image->usage = usage;
    image->serial = makeSerial();

    if (vkCreateImage(device.device, &info, nullptr, &image->image) != VK_SUCCESS) return nullptr;
    VkMemoryRequirements requirements{};
    vkGetImageMemoryRequirements(device.device, image->image, &requirements);
    image->memory = device.allocate(requirements, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
    if (image->memory == VK_NULL_HANDLE ||
        vkBindImageMemory(device.device, image->image, image->memory, 0) != VK_SUCCESS) {
        vkDestroyImage(device.device, image->image, nullptr);
        if (image->memory != VK_NULL_HANDLE) vkFreeMemory(device.device, image->memory, nullptr);
        return nullptr;
    }

    VkImageViewCreateInfo viewInfo{};
    viewInfo.sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO;
    viewInfo.image = image->image;
    viewInfo.viewType = VK_IMAGE_VIEW_TYPE_2D;
    viewInfo.format = format;
    viewInfo.subresourceRange = {aspect, 0, (uint32_t)levels, 0, 1};
    if (vkCreateImageView(device.device, &viewInfo, nullptr, &image->view) != VK_SUCCESS) {
        vkDestroyImage(device.device, image->image, nullptr);
        vkFreeMemory(device.device, image->memory, nullptr);
        return nullptr;
    }
    return image.release();
}

void Image::destroy(const Device &device) {
    /* Whatever draws into the image from outside goes first. */
    if (external && releaseExternal) releaseExternal(external);
    external = nullptr;
    if (view != VK_NULL_HANDLE) vkDestroyImageView(device.device, view, nullptr);
    if (image != VK_NULL_HANDLE) vkDestroyImage(device.device, image, nullptr);
    if (memory != VK_NULL_HANDLE) vkFreeMemory(device.device, memory, nullptr);
    delete this;
}

}  // namespace vkgl
