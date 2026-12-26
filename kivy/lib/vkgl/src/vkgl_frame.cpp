/*
 * vkgl_frame.cpp - recording.
 *
 * GL calls are recorded into one command buffer, begun by the first call
 * that needs it. It is submitted by glFinish, glReadPixels and present, and
 * each submit waits for its fence. So between submits nothing is in flight:
 * the arena that vertex data, uniforms and uploads were streamed into is
 * rewound, the descriptor pools are reset, and what was deleted meanwhile is
 * destroyed.
 *
 * Render passes are opened lazily, by the first draw or clear into a
 * framebuffer, and closed when something else needs the command buffer
 * (another framebuffer, an upload, a read back). They load and store, so
 * closing and reopening one loses nothing. Layouts are tracked per image and
 * changed with explicit barriers between passes.
 */

#include "vkgl_internal.h"

#include <algorithm>
#include <cstdio>

namespace vkgl {

/* MARK: - Arena */

bool StreamArena::allocate(VkDeviceSize size, VkDeviceSize alignment, ArenaSlot *out) {
    if (size == 0) size = 1;
    if (alignment == 0) alignment = 16;
    for (;;) {
        if (current < chunks.size()) {
            Chunk &chunk = chunks[current];
            VkDeviceSize offset = (used + alignment - 1) / alignment * alignment;
            if (offset + size <= chunk.size) {
                out->buffer = chunk.buffer;
                out->offset = offset;
                out->pointer = chunk.mapped + offset;
                used = offset + size;
                return true;
            }
            current++;
            used = 0;
            continue;
        }

        Chunk chunk;
        chunk.size = std::max(kChunkSize, size);
        VkBufferCreateInfo info{};
        info.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO;
        info.size = chunk.size;
        info.usage = VK_BUFFER_USAGE_VERTEX_BUFFER_BIT | VK_BUFFER_USAGE_INDEX_BUFFER_BIT |
                     VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT | VK_BUFFER_USAGE_STORAGE_BUFFER_BIT |
                     VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT;
        info.sharingMode = VK_SHARING_MODE_EXCLUSIVE;
        if (vkCreateBuffer(device->device, &info, nullptr, &chunk.buffer) != VK_SUCCESS) return false;
        VkMemoryRequirements requirements{};
        vkGetBufferMemoryRequirements(device->device, chunk.buffer, &requirements);
        chunk.memory = device->allocate(
            requirements, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
        void *mapped = nullptr;
        if (chunk.memory == VK_NULL_HANDLE ||
            vkBindBufferMemory(device->device, chunk.buffer, chunk.memory, 0) != VK_SUCCESS ||
            vkMapMemory(device->device, chunk.memory, 0, VK_WHOLE_SIZE, 0, &mapped) != VK_SUCCESS) {
            vkDestroyBuffer(device->device, chunk.buffer, nullptr);
            if (chunk.memory != VK_NULL_HANDLE) vkFreeMemory(device->device, chunk.memory, nullptr);
            return false;
        }
        chunk.mapped = (uint8_t *)mapped;
        chunks.push_back(chunk);
        current = chunks.size() - 1;
        used = 0;
    }
}

bool StreamArena::upload(const void *bytes, size_t size, VkDeviceSize alignment, ArenaSlot *out) {
    if (!allocate(size, alignment, out)) return false;
    if (size > 0) std::memcpy(out->pointer, bytes, size);
    return true;
}

void StreamArena::reset() {
    current = 0;
    used = 0;
}

void StreamArena::destroy() {
    for (Chunk &chunk : chunks) {
        vkUnmapMemory(device->device, chunk.memory);
        vkDestroyBuffer(device->device, chunk.buffer, nullptr);
        vkFreeMemory(device->device, chunk.memory, nullptr);
    }
    chunks.clear();
    reset();
}

/* MARK: - Frame */

bool Frame::create(const Device &owner, std::string &error) {
    device = &owner;
    arena.device = &owner;

    VkCommandBufferAllocateInfo allocation{};
    allocation.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO;
    allocation.commandPool = owner.commandPool;
    allocation.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY;
    allocation.commandBufferCount = 1;
    if (vkAllocateCommandBuffers(owner.device, &allocation, &commandBuffer) != VK_SUCCESS) {
        error = "vkAllocateCommandBuffers failed";
        return false;
    }
    VkFenceCreateInfo fenceInfo{};
    fenceInfo.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO;
    if (vkCreateFence(owner.device, &fenceInfo, nullptr, &fence) != VK_SUCCESS) {
        error = "vkCreateFence failed";
        return false;
    }
    return true;
}

void Frame::destroy() {
    if (!device || device->device == VK_NULL_HANDLE) return;
    submit();
    for (auto &entry : renderPasses) vkDestroyRenderPass(device->device, entry.second, nullptr);
    renderPasses.clear();
    for (VkDescriptorPool pool : pools) vkDestroyDescriptorPool(device->device, pool, nullptr);
    pools.clear();
    arena.destroy();
    if (fence != VK_NULL_HANDLE) vkDestroyFence(device->device, fence, nullptr);
    fence = VK_NULL_HANDLE;
    /* The command buffer goes with the device's pool. */
    commandBuffer = VK_NULL_HANDLE;
}

VkCommandBuffer Frame::begin() {
    if (!recording) {
        vkResetCommandBuffer(commandBuffer, 0);
        VkCommandBufferBeginInfo info{};
        info.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO;
        info.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
        vkBeginCommandBuffer(commandBuffer, &info);
        recording = true;
    }
    return commandBuffer;
}

void Frame::submit(const SubmitSync *sync) {
    if (recording) {
        platform::Scope scope;
        endPass();
        vkEndCommandBuffer(commandBuffer);
        recording = false;

        VkPipelineStageFlags waitStage = VK_PIPELINE_STAGE_TRANSFER_BIT;
        VkSubmitInfo info{};
        info.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO;
        info.commandBufferCount = 1;
        info.pCommandBuffers = &commandBuffer;
        if (sync && sync->wait != VK_NULL_HANDLE) {
            info.waitSemaphoreCount = 1;
            info.pWaitSemaphores = &sync->wait;
            info.pWaitDstStageMask = &waitStage;
        }
        if (sync && sync->signal != VK_NULL_HANDLE) {
            info.signalSemaphoreCount = 1;
            info.pSignalSemaphores = &sync->signal;
        }
        VkResult result = vkQueueSubmit(device->queue, 1, &info, fence);
        if (result == VK_SUCCESS) {
            vkWaitForFences(device->device, 1, &fence, VK_TRUE, UINT64_MAX);
            vkResetFences(device->device, 1, &fence);
        } else {
            std::fprintf(stderr, "kivy_vkgl: vkQueueSubmit failed (%d)\n", (int)result);
        }
    }

    /* Nothing is in flight now. */
    arena.reset();
    for (size_t index = 0; index <= currentPool && index < pools.size(); index++) {
        vkResetDescriptorPool(device->device, pools[index], 0);
    }
    currentPool = 0;
    uploadedBuffers.clear();
    /* A release may retire more (it runs now: nothing is recording). */
    std::vector<std::function<void()>> releases;
    releases.swap(retired);
    for (auto &release : releases) release();
}

void Frame::retire(std::function<void()> release) {
    if (recording) {
        retired.push_back(std::move(release));
    } else {
        release();
    }
}

void Frame::beginPass(const RenderTarget &target) {
    if (passFramebuffer == target.framebuffer && passFramebuffer != VK_NULL_HANDLE) return;
    endPass();
    VkCommandBuffer cmd = begin();
    transition(*target.color, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL);
    if (target.depthStencil) {
        transition(*target.depthStencil, VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL);
    }
    VkRenderPassBeginInfo info{};
    info.sType = VK_STRUCTURE_TYPE_RENDER_PASS_BEGIN_INFO;
    info.renderPass = target.renderPass;
    info.framebuffer = target.framebuffer;
    info.renderArea.extent = {(uint32_t)target.color->width, (uint32_t)target.color->height};
    vkCmdBeginRenderPass(cmd, &info, VK_SUBPASS_CONTENTS_INLINE);
    passFramebuffer = target.framebuffer;
}

void Frame::endPass() {
    if (passFramebuffer == VK_NULL_HANDLE) return;
    vkCmdEndRenderPass(commandBuffer);
    passFramebuffer = VK_NULL_HANDLE;
}

VkRenderPass Frame::renderPass(VkFormat color, VkFormat depthStencil) {
    const auto key = std::make_pair((int)color, (int)depthStencil);
    auto found = renderPasses.find(key);
    if (found != renderPasses.end()) return found->second;

    /* Load and store everything: a pass can be closed and reopened at any
       draw. The images are in their attachment layouts on both sides; the
       barriers are ours (transition). */
    VkAttachmentDescription attachments[2]{};
    attachments[0].format = color;
    attachments[0].samples = VK_SAMPLE_COUNT_1_BIT;
    attachments[0].loadOp = VK_ATTACHMENT_LOAD_OP_LOAD;
    attachments[0].storeOp = VK_ATTACHMENT_STORE_OP_STORE;
    attachments[0].stencilLoadOp = VK_ATTACHMENT_LOAD_OP_DONT_CARE;
    attachments[0].stencilStoreOp = VK_ATTACHMENT_STORE_OP_DONT_CARE;
    attachments[0].initialLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL;
    attachments[0].finalLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL;
    attachments[1].format = depthStencil;
    attachments[1].samples = VK_SAMPLE_COUNT_1_BIT;
    attachments[1].loadOp = VK_ATTACHMENT_LOAD_OP_LOAD;
    attachments[1].storeOp = VK_ATTACHMENT_STORE_OP_STORE;
    attachments[1].stencilLoadOp = VK_ATTACHMENT_LOAD_OP_LOAD;
    attachments[1].stencilStoreOp = VK_ATTACHMENT_STORE_OP_STORE;
    attachments[1].initialLayout = VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL;
    attachments[1].finalLayout = VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL;

    const bool hasDepthStencil = depthStencil != VK_FORMAT_UNDEFINED;
    VkAttachmentReference colorReference{0, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL};
    VkAttachmentReference depthReference{1, VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL};
    VkSubpassDescription subpass{};
    subpass.pipelineBindPoint = VK_PIPELINE_BIND_POINT_GRAPHICS;
    subpass.colorAttachmentCount = 1;
    subpass.pColorAttachments = &colorReference;
    subpass.pDepthStencilAttachment = hasDepthStencil ? &depthReference : nullptr;

    VkRenderPassCreateInfo info{};
    info.sType = VK_STRUCTURE_TYPE_RENDER_PASS_CREATE_INFO;
    info.attachmentCount = hasDepthStencil ? 2 : 1;
    info.pAttachments = attachments;
    info.subpassCount = 1;
    info.pSubpasses = &subpass;
    VkRenderPass pass = VK_NULL_HANDLE;
    if (vkCreateRenderPass(device->device, &info, nullptr, &pass) != VK_SUCCESS) return VK_NULL_HANDLE;
    renderPasses[key] = pass;
    return pass;
}

/* What a layout is used for: the accesses and the stages they happen in. */
static void layoutUse(VkImageLayout layout, VkAccessFlags *access, VkPipelineStageFlags *stage) {
    switch (layout) {
    case VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL:
        *access = VK_ACCESS_TRANSFER_WRITE_BIT;
        *stage = VK_PIPELINE_STAGE_TRANSFER_BIT;
        break;
    case VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL:
        *access = VK_ACCESS_TRANSFER_READ_BIT;
        *stage = VK_PIPELINE_STAGE_TRANSFER_BIT;
        break;
    case VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL:
        *access = VK_ACCESS_SHADER_READ_BIT;
        *stage = VK_PIPELINE_STAGE_VERTEX_SHADER_BIT | VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT |
                 VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT;
        break;
    case VK_IMAGE_LAYOUT_GENERAL:
        /* An image a shader of the direct part writes. */
        *access = VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT;
        *stage = VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT | VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT;
        break;
    case VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL:
        *access = VK_ACCESS_COLOR_ATTACHMENT_READ_BIT | VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT;
        *stage = VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT;
        break;
    case VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL:
        *access = VK_ACCESS_DEPTH_STENCIL_ATTACHMENT_READ_BIT | VK_ACCESS_DEPTH_STENCIL_ATTACHMENT_WRITE_BIT;
        *stage = VK_PIPELINE_STAGE_EARLY_FRAGMENT_TESTS_BIT | VK_PIPELINE_STAGE_LATE_FRAGMENT_TESTS_BIT;
        break;
    default:
        *access = 0;
        *stage = VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT;
        break;
    }
}

void Frame::transition(Image &image, VkImageLayout layout) {
    /* Reading twice needs nothing in between; anything else that follows a
       write does, even in the same layout. */
    if (image.layout == layout && layout == VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL) return;
    VkCommandBuffer cmd = begin();
    VkImageMemoryBarrier barrier{};
    barrier.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER;
    VkPipelineStageFlags sourceStage, destinationStage;
    layoutUse(image.layout, &barrier.srcAccessMask, &sourceStage);
    layoutUse(layout, &barrier.dstAccessMask, &destinationStage);
    barrier.oldLayout = image.layout;
    barrier.newLayout = layout;
    barrier.srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
    barrier.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
    barrier.image = image.image;
    barrier.subresourceRange = {image.aspect, 0, (uint32_t)image.levels, 0, 1};
    vkCmdPipelineBarrier(cmd, sourceStage, destinationStage, 0, 0, nullptr, 0, nullptr, 1, &barrier);
    image.layout = layout;
}

VkDescriptorSet Frame::allocateSet(VkDescriptorSetLayout layout) {
    for (;;) {
        if (currentPool < pools.size()) {
            VkDescriptorSetAllocateInfo info{};
            info.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO;
            info.descriptorPool = pools[currentPool];
            info.descriptorSetCount = 1;
            info.pSetLayouts = &layout;
            VkDescriptorSet set = VK_NULL_HANDLE;
            if (vkAllocateDescriptorSets(device->device, &info, &set) == VK_SUCCESS) return set;
            /* Full: on to the next pool. */
            currentPool++;
            continue;
        }
        /* The last two are the direct part's. */
        VkDescriptorPoolSize sizes[4] = {
            {VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, 1024},
            {VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 4096},
            {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 256},
            {VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 256},
        };
        VkDescriptorPoolCreateInfo info{};
        info.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO;
        info.maxSets = 1024;
        info.poolSizeCount = 4;
        info.pPoolSizes = sizes;
        VkDescriptorPool pool = VK_NULL_HANDLE;
        if (vkCreateDescriptorPool(device->device, &info, nullptr, &pool) != VK_SUCCESS) return VK_NULL_HANDLE;
        pools.push_back(pool);
        currentPool = pools.size() - 1;
    }
}

}  // namespace vkgl
