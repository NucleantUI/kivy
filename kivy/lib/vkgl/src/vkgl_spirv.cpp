/*
 * vkgl_spirv.cpp - what a SPIR-V module declares.
 *
 * A program of the direct part is told once, by its SPIR-V: this reads the
 * module's entry points (stage, name, what they read and write by location)
 * and its resources (blocks with every member's place, push constants,
 * samplers, storage images), with the names OpName and OpMemberName left
 * in it. Everything read is before the first function, so the code is
 * never walked.
 *
 * What is refused, with a reason: a module that is not SPIR-V, and
 * resources there is nothing to bind to yet (separate images and samplers,
 * images that are not 2D, arrays of blocks).
 */

#include "vkgl_direct.h"

#include <algorithm>

namespace vkgl {

namespace {

/* The numbers of the SPIR-V specification that are read here. */
constexpr uint32_t kMagic = 0x07230203u;

enum : uint32_t {
    OpName = 5,
    OpMemberName = 6,
    OpEntryPoint = 15,
    OpExecutionMode = 16,
    OpTypeBool = 20,
    OpTypeInt = 21,
    OpTypeFloat = 22,
    OpTypeVector = 23,
    OpTypeMatrix = 24,
    OpTypeImage = 25,
    OpTypeSampler = 26,
    OpTypeSampledImage = 27,
    OpTypeArray = 28,
    OpTypeRuntimeArray = 29,
    OpTypeStruct = 30,
    OpTypePointer = 32,
    OpConstant = 43,
    OpFunction = 54,
    OpVariable = 59,
    OpDecorate = 71,
    OpMemberDecorate = 72,
};

enum : uint32_t {
    DecorationBlock = 2,
    DecorationBufferBlock = 3,
    DecorationRowMajor = 4,
    DecorationArrayStride = 6,
    DecorationMatrixStride = 7,
    DecorationBuiltIn = 11,
    DecorationLocation = 30,
    DecorationBinding = 33,
    DecorationDescriptorSet = 34,
    DecorationOffset = 35,
};

enum : uint32_t {
    StorageUniformConstant = 0,
    StorageInput = 1,
    StorageUniform = 2,
    StorageOutput = 3,
    StoragePushConstant = 9,
    StorageStorageBuffer = 12,
};

enum : uint32_t {
    ModelVertex = 0,
    ModelFragment = 4,
    ModelGLCompute = 5,
};

constexpr uint32_t kModeLocalSize = 17;
constexpr uint32_t kDim2D = 1;
/* Elements of an array of structures that get members of their own. */
constexpr int kMaxFlattenedElements = 64;

/* What is known of one id. */
struct Id {
    uint32_t op = 0;
    /* The instruction that makes it, its first word included. */
    const uint32_t *words = nullptr;
    uint32_t count = 0;
    std::string name;
    std::map<uint32_t, std::string> memberNames;
    std::map<uint32_t, uint32_t> decorations;
    std::map<uint32_t, std::map<uint32_t, uint32_t>> memberDecorations;

    bool has(uint32_t decoration) const { return decorations.count(decoration) != 0; }
    uint32_t get(uint32_t decoration, uint32_t otherwise) const {
        auto found = decorations.find(decoration);
        return found == decorations.end() ? otherwise : found->second;
    }
    uint32_t word(uint32_t index) const { return index < count ? words[index] : 0; }
};

/* A literal string: bytes in little-endian words, ended by a zero. */
std::string readString(const uint32_t *words, uint32_t count, uint32_t *used) {
    std::string out;
    for (uint32_t index = 0; index < count; index++) {
        for (int byte = 0; byte < 4; byte++) {
            const char character = (char)((words[index] >> (8 * byte)) & 0xFF);
            if (character == 0) {
                if (used) *used = index + 1;
                return out;
            }
            out.push_back(character);
        }
    }
    if (used) *used = count;
    return out;
}

struct Reader {
    std::vector<Id> ids;
    std::string error;

    const Id &at(uint32_t id) const {
        static const Id kNone;
        return id < ids.size() ? ids[id] : kNone;
    }

    /* A scalar, a vector or a matrix: what it is made of, and the bits of
       its scalars. */
    bool numeric(uint32_t type, SpirvMember *out, int *width) const {
        const Id &id = at(type);
        switch (id.op) {
        case OpTypeBool:
            out->base = VKGL_BOOL;
            *width = 32;
            return true;
        case OpTypeInt:
            out->base = id.word(3) ? VKGL_INT : VKGL_UINT;
            *width = (int)id.word(2);
            return true;
        case OpTypeFloat:
            out->base = VKGL_FLOAT;
            *width = (int)id.word(2);
            return true;
        case OpTypeVector:
            if (!numeric(id.word(2), out, width)) return false;
            out->rows = (int)id.word(3);
            return true;
        case OpTypeMatrix:
            if (!numeric(id.word(2), out, width)) return false;
            out->columns = (int)id.word(3);
            return true;
        default: return false;
        }
    }

    /* The length of an array type; 0 when it is not a plain constant. */
    int arrayLength(const Id &array) const {
        const Id &length = at(array.word(3));
        return length.op == OpConstant ? (int)length.word(3) : 0;
    }

    /* The members of structure `type`, placed from `base`, into `out`,
       their names after `prefix`. The size of what has a length is
       `*size`; an array without one at the end sets `*stride`. */
    void flatten(uint32_t type, int base, const std::string &prefix, SpirvResource &out, int *size, int depth) const {
        const Id &structure = at(type);
        if (structure.op != OpTypeStruct || depth > 8) return;
        for (uint32_t index = 0; index + 2 < structure.count; index++) {
            const uint32_t memberType = structure.words[index + 2];
            std::string name;
            auto named = structure.memberNames.find(index);
            name = named != structure.memberNames.end() && !named->second.empty() ? named->second
                                                                                    : "m" + std::to_string(index);
            std::map<uint32_t, uint32_t> decorations;
            auto decorated = structure.memberDecorations.find(index);
            if (decorated != structure.memberDecorations.end()) decorations = decorated->second;
            auto decoration = [&decorations](uint32_t which, uint32_t otherwise) {
                auto found = decorations.find(which);
                return found == decorations.end() ? otherwise : found->second;
            };
            const int offset = base + (int)decoration(DecorationOffset, 0);

            SpirvMember member;
            member.name = prefix + name;
            member.offset = offset;
            member.matrixStride = (int)decoration(DecorationMatrixStride, 0);
            member.rowMajor = decorations.count(DecorationRowMajor) != 0;

            /* What one element is, under any array. */
            uint32_t element = memberType;
            const Id &outer = at(memberType);
            bool isArray = false;
            if (outer.op == OpTypeArray) {
                isArray = true;
                member.count = std::max(1, arrayLength(outer));
                member.arrayStride = (int)outer.get(DecorationArrayStride, 0);
                element = outer.word(2);
            } else if (outer.op == OpTypeRuntimeArray) {
                isArray = true;
                member.count = 0;
                member.arrayStride = (int)outer.get(DecorationArrayStride, 0);
                element = outer.word(2);
            }

            int width = 32;
            if (numeric(element, &member, &width)) {
                const int scalar = std::max(1, width / 8);
                int elementSize = member.rows * scalar;
                if (member.columns > 1) {
                    const int stride = member.matrixStride > 0 ? member.matrixStride : member.rows * scalar;
                    member.matrixStride = stride;
                    const int vectors = member.rowMajor ? member.rows : member.columns;
                    const int length = member.rowMajor ? member.columns : member.rows;
                    elementSize = (vectors - 1) * stride + length * scalar;
                }
                if (isArray && member.arrayStride <= 0) member.arrayStride = elementSize;
                member.size = !isArray ? elementSize : member.count * member.arrayStride;
                if (member.count == 0) {
                    out.stride = member.arrayStride;
                    *size = std::max(*size, offset);
                } else {
                    *size = std::max(*size, offset + member.size);
                }
                out.members.push_back(member);
            } else if (at(element).op == OpTypeStruct) {
                if (!isArray) {
                    flatten(element, offset, member.name + ".", out, size, depth + 1);
                } else if (member.count == 0) {
                    /* Elements of a structure, as many as the buffer holds:
                       given as bytes. */
                    member.base = VKGL_BYTES;
                    out.stride = member.arrayStride;
                    *size = std::max(*size, offset);
                    out.members.push_back(member);
                } else {
                    const int elements = std::min(member.count, kMaxFlattenedElements);
                    for (int item = 0; item < elements; item++) {
                        flatten(
                            element, offset + item * member.arrayStride,
                            member.name + "[" + std::to_string(item) + "].", out, size, depth + 1);
                    }
                    *size = std::max(*size, offset + member.count * member.arrayStride);
                }
            }
        }
    }

    /* A variable an entry point reads or writes by location. */
    bool interfaceVariable(const Id &variable, SpirvResource *out) const {
        if (variable.has(DecorationBuiltIn) || !variable.has(DecorationLocation)) return false;
        const Id &pointer = at(variable.word(1));
        SpirvMember shape;
        int width = 32;
        if (!numeric(pointer.word(3), &shape, &width) || width != 32) return false;
        static const int kFloat[4] = {
            VK_FORMAT_R32_SFLOAT, VK_FORMAT_R32G32_SFLOAT, VK_FORMAT_R32G32B32_SFLOAT, VK_FORMAT_R32G32B32A32_SFLOAT};
        static const int kInt[4] = {
            VK_FORMAT_R32_SINT, VK_FORMAT_R32G32_SINT, VK_FORMAT_R32G32B32_SINT, VK_FORMAT_R32G32B32A32_SINT};
        static const int kUint[4] = {
            VK_FORMAT_R32_UINT, VK_FORMAT_R32G32_UINT, VK_FORMAT_R32G32B32_UINT, VK_FORMAT_R32G32B32A32_UINT};
        if (shape.rows < 1 || shape.rows > 4) return false;
        out->kind = VKGL_INPUT;
        out->name = variable.name;
        out->location = (int)variable.get(DecorationLocation, 0);
        out->format = (shape.base == VKGL_FLOAT ? kFloat : shape.base == VKGL_INT ? kInt : kUint)[shape.rows - 1];
        out->count = shape.columns;
        return true;
    }

    /* A variable that takes a descriptor or is the push constants; true
       when `out` was filled, false for one that is neither (and for an
       error, which sets `error`). */
    bool resourceVariable(const Id &variable, SpirvResource *out) {
        const uint32_t storage = variable.word(3);
        const Id &pointer = at(variable.word(1));
        uint32_t type = pointer.word(3);
        const std::string label = variable.name.empty() ? "a resource" : "\"" + variable.name + "\"";

        out->name = variable.name;
        out->set = (int)variable.get(DecorationDescriptorSet, 0);
        out->binding = (int)variable.get(DecorationBinding, 0);

        if (storage == StorageUniformConstant) {
            if (at(type).op == OpTypeArray) {
                out->count = std::max(1, arrayLength(at(type)));
                type = at(type).word(2);
            }
            const Id &what = at(type);
            if (what.op == OpTypeSampledImage) {
                if (at(what.word(2)).word(3) != kDim2D) {
                    error = label + " is not a 2D image: only those are sampled";
                    return false;
                }
                out->kind = VKGL_SAMPLER;
                return true;
            }
            if (what.op == OpTypeImage) {
                if (what.word(7) != 2) {
                    error = label + " is an image without its sampler: only combined image samplers are sampled";
                    return false;
                }
                if (what.word(3) != kDim2D || out->count != 1) {
                    error = label + " is not one 2D image: only that is written";
                    return false;
                }
                out->kind = VKGL_STORAGE_IMAGE;
                return true;
            }
            if (what.op == OpTypeSampler) {
                error = label + " is a sampler without its image: only combined image samplers are sampled";
                return false;
            }
            return false;
        }

        bool isBlock = false;
        if (storage == StorageUniform || storage == StorageStorageBuffer) {
            if (at(type).op != OpTypeStruct) {
                error = label + " is an array of blocks: one block per binding is what is bound";
                return false;
            }
            out->kind = storage == StorageStorageBuffer || at(type).has(DecorationBufferBlock) ? VKGL_STORAGE_BLOCK
                                                                                               : VKGL_UNIFORM_BLOCK;
            isBlock = true;
        } else if (storage == StoragePushConstant) {
            if (at(type).op != OpTypeStruct) return false;
            out->kind = VKGL_PUSH_CONSTANTS;
            out->set = -1;
            out->binding = -1;
            isBlock = true;
        }
        if (!isBlock) return false;

        out->typeName = at(type).name;
        int size = 0;
        flatten(type, 0, "", *out, &size, 0);
        /* A uniform buffer is bound whole, in the 16 bytes std140 counts in;
           push constants in the 4 Vulkan does. */
        if (out->kind == VKGL_UNIFORM_BLOCK) size = (size + 15) / 16 * 16;
        if (out->kind == VKGL_PUSH_CONSTANTS) size = (size + 3) / 4 * 4;
        out->size = size;
        return true;
    }
};

}  // namespace

bool SpirvModule::parse(const uint32_t *words, size_t count, std::string &error) {
    entries.clear();
    resources.clear();
    if (!words || count < 5) {
        error = "not SPIR-V: shorter than its header";
        return false;
    }
    if (words[0] != kMagic) {
        error = words[0] == 0x03022307u ? "SPIR-V in the other byte order" : "not SPIR-V: the first word is not its magic number";
        return false;
    }
    const uint32_t bound = words[3];
    if (bound == 0 || bound > 4u * 1024 * 1024) {
        error = "not SPIR-V: the id bound makes no sense";
        return false;
    }

    Reader reader;
    reader.ids.resize(bound);
    struct RawEntry {
        uint32_t model;
        uint32_t function;
        std::string name;
        std::vector<uint32_t> reads;
    };
    std::vector<RawEntry> rawEntries;
    std::map<uint32_t, std::vector<uint32_t>> localSizes;
    std::vector<uint32_t> variables;

    size_t position = 5;
    while (position < count) {
        const uint32_t first = words[position];
        const uint32_t length = first >> 16;
        const uint32_t op = first & 0xFFFFu;
        if (length == 0 || position + length > count) {
            error = "not SPIR-V: an instruction runs past the end";
            return false;
        }
        const uint32_t *w = words + position;
        if (op == OpFunction) break;

        auto idAt = [&](uint32_t index) -> Id * {
            if (index >= length || w[index] >= bound) return nullptr;
            return &reader.ids[w[index]];
        };
        switch (op) {
        case OpName:
            if (Id *id = idAt(1)) id->name = readString(w + 2, length - 2, nullptr);
            break;
        case OpMemberName:
            if (length > 3) {
                if (Id *id = idAt(1)) id->memberNames[w[2]] = readString(w + 3, length - 3, nullptr);
            }
            break;
        case OpDecorate:
            if (length > 2) {
                if (Id *id = idAt(1)) id->decorations[w[2]] = length > 3 ? w[3] : 1;
            }
            break;
        case OpMemberDecorate:
            if (length > 3) {
                if (Id *id = idAt(1)) id->memberDecorations[w[2]][w[3]] = length > 4 ? w[4] : 1;
            }
            break;
        case OpEntryPoint:
            if (length > 3) {
                RawEntry entry;
                entry.model = w[1];
                entry.function = w[2];
                uint32_t used = 0;
                entry.name = readString(w + 3, length - 3, &used);
                for (uint32_t index = 3 + used; index < length; index++) entry.reads.push_back(w[index]);
                rawEntries.push_back(entry);
            }
            break;
        case OpExecutionMode:
            if (length > 5 && w[2] == kModeLocalSize) localSizes[w[1]] = {w[3], w[4], w[5]};
            break;
        case OpTypeBool:
        case OpTypeInt:
        case OpTypeFloat:
        case OpTypeVector:
        case OpTypeMatrix:
        case OpTypeImage:
        case OpTypeSampler:
        case OpTypeSampledImage:
        case OpTypeArray:
        case OpTypeRuntimeArray:
        case OpTypeStruct:
        case OpTypePointer:
            if (Id *id = idAt(1)) {
                id->op = op;
                id->words = w;
                id->count = length;
            }
            break;
        case OpConstant:
        case OpVariable:
            if (Id *id = idAt(2)) {
                id->op = op;
                id->words = w;
                id->count = length;
                if (op == OpVariable) variables.push_back(w[2]);
            }
            break;
        default: break;
        }
        position += length;
    }

    for (const RawEntry &raw : rawEntries) {
        SpirvEntry entry;
        if (raw.model == ModelVertex) {
            entry.stage = VK_SHADER_STAGE_VERTEX_BIT;
        } else if (raw.model == ModelFragment) {
            entry.stage = VK_SHADER_STAGE_FRAGMENT_BIT;
        } else if (raw.model == ModelGLCompute) {
            entry.stage = VK_SHADER_STAGE_COMPUTE_BIT;
        } else {
            error = "entry point \"" + raw.name + "\" is not a vertex, a fragment or a compute one";
            return false;
        }
        entry.name = raw.name;
        auto size = localSizes.find(raw.function);
        if (size != localSizes.end()) {
            for (int axis = 0; axis < 3; axis++) entry.localSize[axis] = std::max<uint32_t>(1, size->second[axis]);
        }
        for (uint32_t variableId : raw.reads) {
            const Id &variable = reader.at(variableId);
            if (variable.op != OpVariable) continue;
            const uint32_t storage = variable.word(3);
            if (storage != StorageInput && storage != StorageOutput) continue;
            SpirvResource resource;
            if (!reader.interfaceVariable(variable, &resource)) continue;
            (storage == StorageInput ? entry.inputs : entry.outputs).push_back(resource);
        }
        auto byLocation = [](const SpirvResource &a, const SpirvResource &b) { return a.location < b.location; };
        std::sort(entry.inputs.begin(), entry.inputs.end(), byLocation);
        std::sort(entry.outputs.begin(), entry.outputs.end(), byLocation);
        entries.push_back(entry);
    }
    if (entries.empty()) {
        error = "the module has no entry point";
        return false;
    }

    for (uint32_t variableId : variables) {
        SpirvResource resource;
        reader.error.clear();
        if (reader.resourceVariable(reader.at(variableId), &resource)) {
            resources.push_back(resource);
        } else if (!reader.error.empty()) {
            error = reader.error;
            return false;
        }
    }
    return true;
}

}  // namespace vkgl
