/*
 * vkgl_direct.h - what the sources of the direct part share.
 *
 *   SpirvModule   what a SPIR-V module declares     vkgl_spirv.cpp
 *   programs, targets, the draw, the dispatch       vkgl_direct.cpp
 *
 * See kivy_vkgl_direct.h for what the part is.
 */

#ifndef VKGL_DIRECT_H
#define VKGL_DIRECT_H

#include "vkgl_internal.h"

#include "kivy_vkgl_direct.h"

namespace vkgl {

/* A member of a block: vkgl_member with its own storage. */
struct SpirvMember {
    std::string name;
    int offset = 0;
    int base = VKGL_FLOAT;
    int rows = 1;
    int columns = 1;
    int count = 1;
    int arrayStride = 0;
    int matrixStride = 0;
    bool rowMajor = false;
    /* Bytes it takes in the block; 0 for an array without a length. */
    int size = 0;
};

/* vkgl_resource with its own storage, and the members of a block. */
struct SpirvResource {
    int kind = VKGL_INPUT;
    std::string name;
    std::string typeName;
    int set = 0;
    int binding = 0;
    int location = 0;
    int format = 0;
    int count = 1;
    int size = 0;
    int stride = 0;
    std::vector<SpirvMember> members;
};

struct SpirvEntry {
    VkShaderStageFlagBits stage = VK_SHADER_STAGE_VERTEX_BIT;
    std::string name;
    /* What the stage reads and writes by location (kind VKGL_INPUT). */
    std::vector<SpirvResource> inputs;
    std::vector<SpirvResource> outputs;
    uint32_t localSize[3] = {1, 1, 1};
};

/* What a module says about itself. */
struct SpirvModule {
    std::vector<SpirvEntry> entries;
    /* Blocks, push constants, samplers and storage images. */
    std::vector<SpirvResource> resources;

    /* false, with `error` set, for what is not SPIR-V or declares
       something the direct part does not draw with. */
    bool parse(const uint32_t *words, size_t count, std::string &error);
};

}  // namespace vkgl

#endif /* VKGL_DIRECT_H */
