/*
 * vkgl_draw.cpp - glDrawArrays and glDrawElements.
 *
 * A draw gathers what GL has as state into what Vulkan wants as objects:
 *
 *   - a pipeline for (program, render pass, topology, vertex layout, blend,
 *     depth, stencil, cull), made on first use and kept with the program;
 *   - the vertex buffers' bytes, streamed into the frame's arena, one binding
 *     per attribute location (an attribute that isn't an array is a constant,
 *     fed per instance);
 *   - a descriptor set with the program's uniform block and its textures;
 *   - indices: triangle fans and line loops become lists and strips (Metal
 *     has neither), and 16-bit indices are used only below 0xFFFF, which
 *     Metal treats as a strip restart and can't be told not to.
 *
 * Viewport, scissor, stencil masks and reference, and the blend color are
 * dynamic state, so they don't multiply pipelines.
 */

#include "vkgl_internal.h"

#include <algorithm>

namespace vkgl {

/* MARK: - GL to Vulkan */

static bool topologyFor(GLenum mode, VkPrimitiveTopology *out) {
    switch (mode) {
    case GL_POINTS: *out = VK_PRIMITIVE_TOPOLOGY_POINT_LIST; return true;
    case GL_LINES: *out = VK_PRIMITIVE_TOPOLOGY_LINE_LIST; return true;
    case GL_LINE_STRIP:
    case GL_LINE_LOOP: *out = VK_PRIMITIVE_TOPOLOGY_LINE_STRIP; return true;
    case GL_TRIANGLES:
    case GL_TRIANGLE_FAN: *out = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST; return true;
    case GL_TRIANGLE_STRIP: *out = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_STRIP; return true;
    default: return false;
    }
}

/* A fan as a triangle list, a loop as a strip that returns to its start. */
static void convertIndices(std::vector<uint32_t> &indices, GLenum mode) {
    if (mode == GL_TRIANGLE_FAN) {
        std::vector<uint32_t> out;
        if (indices.size() >= 3) {
            out.reserve((indices.size() - 2) * 3);
            for (size_t i = 1; i + 1 < indices.size(); i++) {
                out.push_back(indices[0]);
                out.push_back(indices[i]);
                out.push_back(indices[i + 1]);
            }
        }
        indices.swap(out);
    } else if (mode == GL_LINE_LOOP) {
        if (indices.size() >= 2) {
            indices.push_back(indices[0]);
        } else {
            indices.clear();
        }
    }
}

static int componentSize(GLenum type) {
    switch (type) {
    case GL_BYTE:
    case GL_UNSIGNED_BYTE: return 1;
    case GL_SHORT:
    case GL_UNSIGNED_SHORT: return 2;
    default: return 4;
    }
}

static VkFormat vertexFormat(int size, GLenum type, bool normalized) {
    static const VkFormat kFloat[4] = {
        VK_FORMAT_R32_SFLOAT, VK_FORMAT_R32G32_SFLOAT, VK_FORMAT_R32G32B32_SFLOAT, VK_FORMAT_R32G32B32A32_SFLOAT};
    static const VkFormat kUByteNorm[4] = {
        VK_FORMAT_R8_UNORM, VK_FORMAT_R8G8_UNORM, VK_FORMAT_R8G8B8_UNORM, VK_FORMAT_R8G8B8A8_UNORM};
    static const VkFormat kUByte[4] = {
        VK_FORMAT_R8_USCALED, VK_FORMAT_R8G8_USCALED, VK_FORMAT_R8G8B8_USCALED, VK_FORMAT_R8G8B8A8_USCALED};
    static const VkFormat kByteNorm[4] = {
        VK_FORMAT_R8_SNORM, VK_FORMAT_R8G8_SNORM, VK_FORMAT_R8G8B8_SNORM, VK_FORMAT_R8G8B8A8_SNORM};
    static const VkFormat kByte[4] = {
        VK_FORMAT_R8_SSCALED, VK_FORMAT_R8G8_SSCALED, VK_FORMAT_R8G8B8_SSCALED, VK_FORMAT_R8G8B8A8_SSCALED};
    static const VkFormat kUShortNorm[4] = {
        VK_FORMAT_R16_UNORM, VK_FORMAT_R16G16_UNORM, VK_FORMAT_R16G16B16_UNORM, VK_FORMAT_R16G16B16A16_UNORM};
    static const VkFormat kUShort[4] = {
        VK_FORMAT_R16_USCALED, VK_FORMAT_R16G16_USCALED, VK_FORMAT_R16G16B16_USCALED, VK_FORMAT_R16G16B16A16_USCALED};
    static const VkFormat kShortNorm[4] = {
        VK_FORMAT_R16_SNORM, VK_FORMAT_R16G16_SNORM, VK_FORMAT_R16G16B16_SNORM, VK_FORMAT_R16G16B16A16_SNORM};
    static const VkFormat kShort[4] = {
        VK_FORMAT_R16_SSCALED, VK_FORMAT_R16G16_SSCALED, VK_FORMAT_R16G16B16_SSCALED, VK_FORMAT_R16G16B16A16_SSCALED};
    if (size < 1 || size > 4) return VK_FORMAT_UNDEFINED;
    const VkFormat *formats;
    switch (type) {
    case GL_FLOAT: formats = kFloat; break;
    case GL_UNSIGNED_BYTE: formats = normalized ? kUByteNorm : kUByte; break;
    case GL_BYTE: formats = normalized ? kByteNorm : kByte; break;
    case GL_UNSIGNED_SHORT: formats = normalized ? kUShortNorm : kUShort; break;
    case GL_SHORT: formats = normalized ? kShortNorm : kShort; break;
    default: return VK_FORMAT_UNDEFINED;
    }
    return formats[size - 1];
}

static VkBlendFactor blendFactor(GLenum value) {
    switch (value) {
    case GL_ZERO: return VK_BLEND_FACTOR_ZERO;
    case GL_ONE: return VK_BLEND_FACTOR_ONE;
    case GL_SRC_COLOR: return VK_BLEND_FACTOR_SRC_COLOR;
    case GL_ONE_MINUS_SRC_COLOR: return VK_BLEND_FACTOR_ONE_MINUS_SRC_COLOR;
    case GL_SRC_ALPHA: return VK_BLEND_FACTOR_SRC_ALPHA;
    case GL_ONE_MINUS_SRC_ALPHA: return VK_BLEND_FACTOR_ONE_MINUS_SRC_ALPHA;
    case GL_DST_ALPHA: return VK_BLEND_FACTOR_DST_ALPHA;
    case GL_ONE_MINUS_DST_ALPHA: return VK_BLEND_FACTOR_ONE_MINUS_DST_ALPHA;
    case GL_DST_COLOR: return VK_BLEND_FACTOR_DST_COLOR;
    case GL_ONE_MINUS_DST_COLOR: return VK_BLEND_FACTOR_ONE_MINUS_DST_COLOR;
    case GL_SRC_ALPHA_SATURATE: return VK_BLEND_FACTOR_SRC_ALPHA_SATURATE;
    case 0x8001: return VK_BLEND_FACTOR_CONSTANT_COLOR;
    case 0x8002: return VK_BLEND_FACTOR_ONE_MINUS_CONSTANT_COLOR;
    case 0x8003: return VK_BLEND_FACTOR_CONSTANT_ALPHA;
    case 0x8004: return VK_BLEND_FACTOR_ONE_MINUS_CONSTANT_ALPHA;
    default: return VK_BLEND_FACTOR_ONE;
    }
}

static VkBlendOp blendOp(GLenum value) {
    switch (value) {
    case GL_FUNC_SUBTRACT: return VK_BLEND_OP_SUBTRACT;
    case GL_FUNC_REVERSE_SUBTRACT: return VK_BLEND_OP_REVERSE_SUBTRACT;
    case 0x8007: return VK_BLEND_OP_MIN;
    case 0x8008: return VK_BLEND_OP_MAX;
    default: return VK_BLEND_OP_ADD;
    }
}

/* GL_NEVER...GL_ALWAYS are in VkCompareOp's order. */
VkCompareOp vulkanCompareOp(GLenum value) {
    if (value >= GL_NEVER && value <= GL_ALWAYS) return (VkCompareOp)(value - GL_NEVER);
    return VK_COMPARE_OP_ALWAYS;
}

VkStencilOp vulkanStencilOp(GLenum value) {
    switch (value) {
    case GL_ZERO: return VK_STENCIL_OP_ZERO;
    case GL_REPLACE: return VK_STENCIL_OP_REPLACE;
    case GL_INCR: return VK_STENCIL_OP_INCREMENT_AND_CLAMP;
    case GL_DECR: return VK_STENCIL_OP_DECREMENT_AND_CLAMP;
    case GL_INVERT: return VK_STENCIL_OP_INVERT;
    case GL_INCR_WRAP: return VK_STENCIL_OP_INCREMENT_AND_WRAP;
    case GL_DECR_WRAP: return VK_STENCIL_OP_DECREMENT_AND_WRAP;
    default: return VK_STENCIL_OP_KEEP;
    }
}

/* MARK: - Entry points */

void Context::drawArrays(GLenum mode, GLint first, GLsizei count) {
    if (first < 0 || count < 0) return setError(GL_INVALID_VALUE);
    if (count == 0) return;
    if (mode == GL_TRIANGLE_FAN || mode == GL_LINE_LOOP) {
        std::vector<uint32_t> indices((size_t)count);
        for (GLsizei i = 0; i < count; i++) indices[i] = (uint32_t)(first + i);
        convertIndices(indices, mode);
        draw(mode, &indices, 0, 0);
    } else {
        draw(mode, nullptr, count, first);
    }
}

void Context::drawElements(GLenum mode, GLsizei count, GLenum type, const void *offsetPointer) {
    if (count < 0) return setError(GL_INVALID_VALUE);
    if (count == 0) return;
    auto found = buffers.find(elementArrayBuffer);
    /* Client-side index arrays: Kivy always has an element buffer. */
    if (found == buffers.end()) return setError(GL_INVALID_OPERATION);
    const std::vector<uint8_t> &data = found->second->data;
    const size_t offset = (size_t)offsetPointer;
    size_t size;
    switch (type) {
    case GL_UNSIGNED_BYTE: size = 1; break;
    case GL_UNSIGNED_SHORT: size = 2; break;
    case GL_UNSIGNED_INT: size = 4; break;
    default: return setError(GL_INVALID_ENUM);
    }
    if (offset > data.size() || (size_t)count * size > data.size() - offset) return setError(GL_INVALID_OPERATION);
    std::vector<uint32_t> indices((size_t)count);
    const uint8_t *bytes = data.data() + offset;
    for (GLsizei i = 0; i < count; i++) {
        if (size == 1) {
            indices[i] = bytes[i];
        } else if (size == 2) {
            uint16_t v;
            std::memcpy(&v, bytes + (size_t)i * 2, 2);
            indices[i] = v;
        } else {
            std::memcpy(&indices[i], bytes + (size_t)i * 4, 4);
        }
    }
    convertIndices(indices, mode);
    draw(mode, &indices, 0, 0);
}

/* MARK: - The draw */

void Context::draw(GLenum mode, const std::vector<uint32_t> *indices, int vertexCount, int firstVertex) {
    VkPrimitiveTopology topology;
    if (!topologyFor(mode, &topology)) return setError(GL_INVALID_ENUM);
    if (indices && indices->empty()) return;
    auto foundProgram = programs.find(currentProgram);
    if (foundProgram == programs.end() || !foundProgram->second->linked ||
        foundProgram->second->pipelineLayout == VK_NULL_HANDLE) {
        return setError(GL_INVALID_OPERATION);
    }
    Program &program = *foundProgram->second;
    RenderTarget target;
    if (!currentTarget(&target)) return setError(GL_INVALID_FRAMEBUFFER_OPERATION);
    VkRect2D scissor;
    if (!clipRect(target, &scissor)) return;

    /* Sampled images go to SHADER_READ_ONLY outside the render pass. */
    struct Sampled {
        int binding;
        int element;
        Image *image;
        VkSampler sampler;
    };
    std::vector<Sampled> images;
    static const Texture kDefaultTexture;
    for (const Program::Uniform &uniform : program.uniforms) {
        if (uniform.binding < 0) continue;
        const std::vector<int> &units = program.samplerUnits[uniform.binding];
        for (size_t element = 0; element < units.size(); element++) {
            const int unit = units[element];
            const Texture *texture = nullptr;
            if (unit >= 0 && unit < kMaxTextureUnits) {
                auto found = textures.find(textureUnits[unit]);
                if (found != textures.end()) texture = found->second.get();
            }
            Image *image = texture && texture->image ? texture->image : blankTexture();
            if (!image) return setError(GL_OUT_OF_MEMORY);
            const VkSampler sampler = samplerFor(texture ? *texture : kDefaultTexture, image->levels);
            if (sampler == VK_NULL_HANDLE) return setError(GL_OUT_OF_MEMORY);
            images.push_back({uniform.binding, (int)element, image, sampler});
        }
    }
    auto isAttachment = [&target](const Image *image) { return image == target.color || image == target.depthStencil; };
    const bool needsTransition = std::any_of(images.begin(), images.end(), [&](const Sampled &entry) {
        return entry.image->layout != VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL && !isAttachment(entry.image);
    });
    if (needsTransition) {
        frame.endPass();
        for (const Sampled &entry : images) {
            if (!isAttachment(entry.image)) frame.transition(*entry.image, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL);
        }
    }

    /* Vertex inputs, one binding per location. `inputs` is four numbers per
       binding: location, format, stride, per instance. */
    std::vector<uint32_t> inputs;
    struct Bound {
        uint32_t binding;
        VkBuffer buffer;
        VkDeviceSize offset;
    };
    std::vector<Bound> vertexBuffers;
    for (const Program::Attribute &attribute : program.attributes) {
        for (int column = 0; column < attribute.variable.locations(); column++) {
            const int location = attribute.location + column;
            if (location >= kMaxVertexAttributes) continue;
            const VertexAttribute &state = vertexAttributes[location];
            if (state.enabled) {
                auto foundBuffer = buffers.find(state.buffer);
                if (foundBuffer == buffers.end()) return setError(GL_INVALID_OPERATION);
                const VkFormat format = vertexFormat(state.size, state.type, state.normalized);
                if (format == VK_FORMAT_UNDEFINED) return setError(GL_INVALID_ENUM);
                /* The buffer's bytes in the arena, once per frame per version. */
                const Buffer &buffer = *foundBuffer->second;
                ArenaSlot uploaded;
                auto cached = frame.uploadedBuffers.find(buffer.version);
                if (cached != frame.uploadedBuffers.end()) {
                    uploaded = cached->second;
                } else {
                    if (!frame.arena.upload(buffer.data.data(), buffer.data.size(), 16, &uploaded)) {
                        return setError(GL_OUT_OF_MEMORY);
                    }
                    frame.uploadedBuffers[buffer.version] = uploaded;
                }
                const int stride = state.stride != 0 ? state.stride : state.size * componentSize(state.type);
                inputs.insert(inputs.end(), {(uint32_t)location, (uint32_t)format, (uint32_t)stride, 0u});
                vertexBuffers.push_back({(uint32_t)location, uploaded.buffer, uploaded.offset + state.offset});
            } else {
                ArenaSlot uploaded;
                if (!frame.arena.upload(state.current, 16, 16, &uploaded)) return setError(GL_OUT_OF_MEMORY);
                inputs.insert(inputs.end(), {(uint32_t)location, (uint32_t)VK_FORMAT_R32G32B32A32_SFLOAT, 16u, 1u});
                vertexBuffers.push_back({(uint32_t)location, uploaded.buffer, uploaded.offset});
            }
        }
    }

    /* The descriptor set: the uniform block as it is now, and the textures. */
    const VkDescriptorSet set = frame.allocateSet(program.setLayout);
    if (set == VK_NULL_HANDLE) return setError(GL_OUT_OF_MEMORY);
    VkDescriptorBufferInfo bufferInfo{};
    std::vector<VkDescriptorImageInfo> imageInfos(images.size());
    std::vector<VkWriteDescriptorSet> writes;
    if (program.blockSize > 0) {
        const VkDeviceSize alignment =
            std::max<VkDeviceSize>(16, device.properties.limits.minUniformBufferOffsetAlignment);
        ArenaSlot uploaded;
        if (!frame.arena.upload(program.blockData.data(), (size_t)program.blockSize, alignment, &uploaded)) {
            return setError(GL_OUT_OF_MEMORY);
        }
        bufferInfo = {uploaded.buffer, uploaded.offset, (VkDeviceSize)program.blockSize};
        VkWriteDescriptorSet write{};
        write.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET;
        write.dstSet = set;
        write.dstBinding = 0;
        write.descriptorCount = 1;
        write.descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER;
        write.pBufferInfo = &bufferInfo;
        writes.push_back(write);
    }
    for (size_t index = 0; index < images.size(); index++) {
        imageInfos[index] = {images[index].sampler, images[index].image->view, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL};
        VkWriteDescriptorSet write{};
        write.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET;
        write.dstSet = set;
        write.dstBinding = (uint32_t)images[index].binding;
        write.dstArrayElement = (uint32_t)images[index].element;
        write.descriptorCount = 1;
        write.descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER;
        write.pImageInfo = &imageInfos[index];
        writes.push_back(write);
    }
    if (!writes.empty()) vkUpdateDescriptorSets(device.device, (uint32_t)writes.size(), writes.data(), 0, nullptr);

    const VkPipeline pipeline = pipelineFor(program, target, topology, inputs);
    if (pipeline == VK_NULL_HANDLE) return setError(GL_OUT_OF_MEMORY);

    ArenaSlot indexSlot;
    VkIndexType indexType = VK_INDEX_TYPE_UINT16;
    if (indices) {
        const uint32_t highest = *std::max_element(indices->begin(), indices->end());
        if (highest < 0xFFFFu) {
            std::vector<uint16_t> shorts(indices->size());
            for (size_t i = 0; i < indices->size(); i++) shorts[i] = (uint16_t)(*indices)[i];
            if (!frame.arena.upload(shorts.data(), shorts.size() * 2, 4, &indexSlot)) return setError(GL_OUT_OF_MEMORY);
        } else {
            indexType = VK_INDEX_TYPE_UINT32;
            if (!frame.arena.upload(indices->data(), indices->size() * 4, 4, &indexSlot)) {
                return setError(GL_OUT_OF_MEMORY);
            }
        }
    }

    frame.beginPass(target);
    const VkCommandBuffer cmd = frame.commandBuffer;
    vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pipeline);
    vkCmdBindDescriptorSets(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, program.pipelineLayout, 0, 1, &set, 0, nullptr);
    for (const Bound &entry : vertexBuffers) {
        vkCmdBindVertexBuffers(cmd, entry.binding, 1, &entry.buffer, &entry.offset);
    }
    /* No flip: see vkgl_glsl.cpp. Into a target of the direct part, whose
       rows run the other way, the vertex stage is the one turned over
       (pipelineFor), and the viewport is where its rows are. */
    VkViewport vkViewport{};
    const float viewportY = (float)(viewport[1] - target.originY);
    const float viewportHeight = (float)std::max(1, (int)viewport[3]);
    vkViewport.x = (float)(viewport[0] - target.originX);
    vkViewport.y = target.topDown ? (float)target.color->height - viewportY - viewportHeight : viewportY;
    vkViewport.width = (float)std::max(1, (int)viewport[2]);
    vkViewport.height = viewportHeight;
    vkViewport.minDepth = 0;
    vkViewport.maxDepth = 1;
    vkCmdSetViewport(cmd, 0, 1, &vkViewport);
    vkCmdSetScissor(cmd, 0, 1, &scissor);
    vkCmdSetStencilCompareMask(cmd, VK_STENCIL_FACE_FRONT_BIT, stencilFront.valueMask);
    vkCmdSetStencilCompareMask(cmd, VK_STENCIL_FACE_BACK_BIT, stencilBack.valueMask);
    vkCmdSetStencilWriteMask(cmd, VK_STENCIL_FACE_FRONT_BIT, stencilFront.writeMask);
    vkCmdSetStencilWriteMask(cmd, VK_STENCIL_FACE_BACK_BIT, stencilBack.writeMask);
    vkCmdSetStencilReference(cmd, VK_STENCIL_FACE_FRONT_BIT, (uint32_t)stencilFront.reference);
    vkCmdSetStencilReference(cmd, VK_STENCIL_FACE_BACK_BIT, (uint32_t)stencilBack.reference);
    vkCmdSetBlendConstants(cmd, blendColor);

    if (indices) {
        vkCmdBindIndexBuffer(cmd, indexSlot.buffer, indexSlot.offset, indexType);
        vkCmdDrawIndexed(cmd, (uint32_t)indices->size(), 1, 0, 0, 0);
    } else {
        vkCmdDraw(cmd, (uint32_t)vertexCount, 1, (uint32_t)firstVertex, 0);
    }
}

/* MARK: - Pipelines */

VkPipeline Context::pipelineFor(
    Program &program, const RenderTarget &target, VkPrimitiveTopology topology, const std::vector<uint32_t> &inputs) {
    const bool hasDepthStencil = target.depthStencil != nullptr;
    const bool useDepth = depthTest && hasDepthStencil;
    const bool useStencil = stencilTest && hasDepthStencil;

    /* The key: every number the pipeline is made from. Render passes are
       per format pair and never destroyed, so their handles can be in it. */
    std::vector<uint64_t> numbers = {
        (uint64_t)target.renderPass,
        (uint64_t)topology,
        (uint64_t)blend,
        (uint64_t)((colorMask[0] ? 1 : 0) | (colorMask[1] ? 2 : 0) | (colorMask[2] ? 4 : 0) | (colorMask[3] ? 8 : 0)),
        (uint64_t)useDepth,
        (uint64_t)(depthMask && useDepth),
        (uint64_t)(useDepth ? depthFunc : (GLenum)GL_ALWAYS),
        (uint64_t)useStencil,
        (uint64_t)(cullFace ? cullFaceMode : (GLenum)GL_NONE),
        (uint64_t)frontFace,
        (uint64_t)target.topDown,
    };
    if (blend) {
        numbers.insert(
            numbers.end(), {blendSourceRGB, blendDestinationRGB, blendSourceAlpha, blendDestinationAlpha,
                            blendEquationRGB, blendEquationAlpha});
    }
    if (useStencil) {
        numbers.insert(
            numbers.end(), {stencilFront.function, stencilFront.fail, stencilFront.depthFail, stencilFront.pass,
                            stencilBack.function, stencilBack.fail, stencilBack.depthFail, stencilBack.pass});
    }
    numbers.insert(numbers.end(), inputs.begin(), inputs.end());
    const std::string key((const char *)numbers.data(), numbers.size() * sizeof(uint64_t));
    auto found = program.pipelines.find(key);
    if (found != program.pipelines.end()) return found->second;

    VkPipelineShaderStageCreateInfo stages[2]{};
    stages[0].sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO;
    stages[0].stage = VK_SHADER_STAGE_VERTEX_BIT;
    stages[0].module = target.topDown ? turnedVertexModule(program) : program.vertexModule;
    if (stages[0].module == VK_NULL_HANDLE) return VK_NULL_HANDLE;
    stages[0].pName = "main";
    stages[1].sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO;
    stages[1].stage = VK_SHADER_STAGE_FRAGMENT_BIT;
    stages[1].module = program.fragmentModule;
    stages[1].pName = "main";

    std::vector<VkVertexInputBindingDescription> bindings;
    std::vector<VkVertexInputAttributeDescription> attributes;
    for (size_t i = 0; i + 3 < inputs.size(); i += 4) {
        bindings.push_back(
            {inputs[i], inputs[i + 2], inputs[i + 3] ? VK_VERTEX_INPUT_RATE_INSTANCE : VK_VERTEX_INPUT_RATE_VERTEX});
        attributes.push_back({inputs[i], inputs[i], (VkFormat)inputs[i + 1], 0});
    }
    VkPipelineVertexInputStateCreateInfo vertexInput{};
    vertexInput.sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO;
    vertexInput.vertexBindingDescriptionCount = (uint32_t)bindings.size();
    vertexInput.pVertexBindingDescriptions = bindings.data();
    vertexInput.vertexAttributeDescriptionCount = (uint32_t)attributes.size();
    vertexInput.pVertexAttributeDescriptions = attributes.data();

    VkPipelineInputAssemblyStateCreateInfo assembly{};
    assembly.sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO;
    assembly.topology = topology;

    VkPipelineViewportStateCreateInfo viewportState{};
    viewportState.sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO;
    viewportState.viewportCount = 1;
    viewportState.scissorCount = 1;

    VkPipelineRasterizationStateCreateInfo raster{};
    raster.sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO;
    raster.polygonMode = VK_POLYGON_MODE_FILL;
    raster.lineWidth = 1;
    raster.cullMode = VK_CULL_MODE_NONE;
    if (cullFace) {
        switch (cullFaceMode) {
        case GL_FRONT: raster.cullMode = VK_CULL_MODE_FRONT_BIT; break;
        case GL_FRONT_AND_BACK: raster.cullMode = VK_CULL_MODE_FRONT_AND_BACK; break;
        default: raster.cullMode = VK_CULL_MODE_BACK_BIT; break;
        }
    }
    /* The image is drawn upside down from Vulkan's point of view (no y
       flip), which reverses every triangle's winding; the viewport turned
       over for a target of the direct part reverses it back. */
    raster.frontFace = (frontFace == GL_CCW) != target.topDown ? VK_FRONT_FACE_CLOCKWISE
                                                               : VK_FRONT_FACE_COUNTER_CLOCKWISE;

    VkPipelineMultisampleStateCreateInfo multisample{};
    multisample.sType = VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO;
    multisample.rasterizationSamples = VK_SAMPLE_COUNT_1_BIT;

    auto stencilState = [](const StencilFace &face) {
        VkStencilOpState state{};
        state.failOp = vulkanStencilOp(face.fail);
        state.passOp = vulkanStencilOp(face.pass);
        state.depthFailOp = vulkanStencilOp(face.depthFail);
        state.compareOp = vulkanCompareOp(face.function);
        /* Dynamic; set at each draw. */
        state.compareMask = 0xFF;
        state.writeMask = 0xFF;
        state.reference = 0;
        return state;
    };
    VkPipelineDepthStencilStateCreateInfo depthStencil{};
    depthStencil.sType = VK_STRUCTURE_TYPE_PIPELINE_DEPTH_STENCIL_STATE_CREATE_INFO;
    depthStencil.depthTestEnable = useDepth;
    depthStencil.depthWriteEnable = depthMask && useDepth;
    depthStencil.depthCompareOp = useDepth ? vulkanCompareOp(depthFunc) : VK_COMPARE_OP_ALWAYS;
    depthStencil.stencilTestEnable = useStencil;
    depthStencil.front = stencilState(stencilFront);
    depthStencil.back = stencilState(stencilBack);
    depthStencil.maxDepthBounds = 1;

    VkPipelineColorBlendAttachmentState blendAttachment{};
    blendAttachment.blendEnable = blend;
    if (blend) {
        blendAttachment.srcColorBlendFactor = blendFactor(blendSourceRGB);
        blendAttachment.dstColorBlendFactor = blendFactor(blendDestinationRGB);
        blendAttachment.colorBlendOp = blendOp(blendEquationRGB);
        blendAttachment.srcAlphaBlendFactor = blendFactor(blendSourceAlpha);
        blendAttachment.dstAlphaBlendFactor = blendFactor(blendDestinationAlpha);
        blendAttachment.alphaBlendOp = blendOp(blendEquationAlpha);
    }
    blendAttachment.colorWriteMask =
        (colorMask[0] ? VK_COLOR_COMPONENT_R_BIT : 0) | (colorMask[1] ? VK_COLOR_COMPONENT_G_BIT : 0) |
        (colorMask[2] ? VK_COLOR_COMPONENT_B_BIT : 0) | (colorMask[3] ? VK_COLOR_COMPONENT_A_BIT : 0);
    VkPipelineColorBlendStateCreateInfo colorBlend{};
    colorBlend.sType = VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO;
    colorBlend.attachmentCount = 1;
    colorBlend.pAttachments = &blendAttachment;

    const VkDynamicState dynamicStates[] = {
        VK_DYNAMIC_STATE_VIEWPORT,
        VK_DYNAMIC_STATE_SCISSOR,
        VK_DYNAMIC_STATE_BLEND_CONSTANTS,
        VK_DYNAMIC_STATE_STENCIL_COMPARE_MASK,
        VK_DYNAMIC_STATE_STENCIL_WRITE_MASK,
        VK_DYNAMIC_STATE_STENCIL_REFERENCE,
    };
    VkPipelineDynamicStateCreateInfo dynamic{};
    dynamic.sType = VK_STRUCTURE_TYPE_PIPELINE_DYNAMIC_STATE_CREATE_INFO;
    dynamic.dynamicStateCount = sizeof(dynamicStates) / sizeof(dynamicStates[0]);
    dynamic.pDynamicStates = dynamicStates;

    VkGraphicsPipelineCreateInfo info{};
    info.sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO;
    info.stageCount = 2;
    info.pStages = stages;
    info.pVertexInputState = &vertexInput;
    info.pInputAssemblyState = &assembly;
    info.pViewportState = &viewportState;
    info.pRasterizationState = &raster;
    info.pMultisampleState = &multisample;
    info.pDepthStencilState = &depthStencil;
    info.pColorBlendState = &colorBlend;
    info.pDynamicState = &dynamic;
    info.layout = program.pipelineLayout;
    info.renderPass = target.renderPass;
    info.subpass = 0;
    VkPipeline pipeline = VK_NULL_HANDLE;
    if (vkCreateGraphicsPipelines(device.device, VK_NULL_HANDLE, 1, &info, nullptr, &pipeline) != VK_SUCCESS) {
        return VK_NULL_HANDLE;
    }
    program.pipelines[key] = pipeline;
    return pipeline;
}

}  // namespace vkgl
