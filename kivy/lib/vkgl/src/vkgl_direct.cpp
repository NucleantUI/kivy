/*
 * vkgl_direct.cpp - programs from SPIR-V, targets, the draw and the dispatch.
 *
 * The direct part (kivy_vkgl_direct.h) beside the GL one. It shares what
 * the GL calls record with: the device, the frame's one command buffer,
 * its arena and descriptor pools, and what is drawn into
 * (Context::currentTarget). A draw of this part and a draw of GL's follow
 * each other in the command buffer in the order they were called.
 *
 * Two kinds of picture meet here, and each draw is turned to the one it
 * lands in:
 *
 *   - what GL has bound is stored GL's way, the first row at the bottom;
 *   - a target is stored Vulkan's way, the first row at the top.
 *
 * A draw of this part goes through a viewport of negative height into the
 * first kind, a draw of GL's into the second (vkgl_draw.cpp), so that both
 * keep their own conventions wherever they draw.
 */

#include "vkgl_direct.h"

#include <shaderc/shaderc.h>

#include <algorithm>

using namespace vkgl;

/* MARK: - The objects */

struct vkgl_program {
    bool compute = false;
    /* The vertex stage is kFullscreenVertex. */
    bool fullscreen = false;
    struct Stage {
        VkShaderStageFlagBits stage;
        VkShaderModule module;
        std::string entry;
    };
    std::vector<Stage> stages;
    std::vector<VkShaderModule> modules;
    /* The vertex inputs, then what takes a descriptor and the push
       constants; beside each, the stages that see it. */
    std::vector<SpirvResource> resources;
    std::vector<VkShaderStageFlags> resourceStages;
    /* The same as the C api gives them: they point into `resources`. */
    std::vector<vkgl_resource> publicResources;
    std::vector<vkgl_member> publicMembers;
    uint32_t localSize[3] = {1, 1, 1};
    /* By set number. A number no resource has gets an empty layout. */
    std::vector<VkDescriptorSetLayout> setLayouts;
    std::vector<bool> setUsed;
    VkPipelineLayout pipelineLayout = VK_NULL_HANDLE;
    VkShaderStageFlags pushStages = 0;
    uint32_t pushSize = 0;
    /* By the state they were made for. */
    std::unordered_map<std::string, VkPipeline> pipelines;
    VkPipeline computePipeline = VK_NULL_HANDLE;
};

struct vkgl_target {
    Image *color = nullptr;
    Image *depthStencil = nullptr;
    VkRenderPass renderPass = VK_NULL_HANDLE;
    VkFramebuffer framebuffer = VK_NULL_HANDLE;
    int width = 0;
    int height = 0;
    /* While it stands in for what GL has bound. */
    int originX = 0;
    int originY = 0;
    GLuint boundFramebuffer = 0;
    GLenum savedSourceAlpha = GL_ONE;
    GLenum savedDestinationAlpha = GL_ONE;
    bool savedScissorTest = false;
    GLint savedScissorBox[4] = {0, 0, 0, 0};
};

namespace {

/* MARK: - Small things */

int fail(const std::string &message) {
    setLastError(message);
    return 0;
}

template <typename T> bool contains(const std::vector<T *> &all, const T *one) {
    return one && std::find(all.begin(), all.end(), one) != all.end();
}

bool isDescriptor(int kind) {
    return kind == VKGL_UNIFORM_BLOCK || kind == VKGL_STORAGE_BLOCK || kind == VKGL_SAMPLER ||
           kind == VKGL_STORAGE_IMAGE;
}

VkDescriptorType descriptorType(int kind) {
    switch (kind) {
    case VKGL_UNIFORM_BLOCK: return VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER;
    case VKGL_STORAGE_BLOCK: return VK_DESCRIPTOR_TYPE_STORAGE_BUFFER;
    case VKGL_STORAGE_IMAGE: return VK_DESCRIPTOR_TYPE_STORAGE_IMAGE;
    default: return VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER;
    }
}

const char *stageName(VkShaderStageFlagBits stage) {
    switch (stage) {
    case VK_SHADER_STAGE_VERTEX_BIT: return "vertex";
    case VK_SHADER_STAGE_FRAGMENT_BIT: return "fragment";
    default: return "compute";
    }
}

std::string labelOf(const SpirvResource &resource) {
    if (!resource.name.empty()) return "\"" + resource.name + "\"";
    if (resource.kind == VKGL_PUSH_CONSTANTS) return "the push constants";
    if (resource.kind == VKGL_INPUT) return "location " + std::to_string(resource.location);
    return "set " + std::to_string(resource.set) + " binding " + std::to_string(resource.binding);
}

/* MARK: - SPIR-V of our own */

/* SPIR-V from its assembly: the assembler shaderc carries. Version 1.0,
   which every Vulkan takes. */
bool assembleText(Context &ctx, const char *text, size_t length, std::vector<uint32_t> &out, std::string &error) {
    shaderc_compile_options_t options = shaderc_compile_options_initialize();
    shaderc_compile_options_set_target_env(options, shaderc_target_env_vulkan, shaderc_env_version_vulkan_1_0);
    shaderc_compilation_result_t result =
        shaderc_assemble_into_spv((shaderc_compiler_t)ctx.shaderCompiler, text, length, options);
    shaderc_compile_options_release(options);
    bool ok = false;
    if (shaderc_result_get_compilation_status(result) != shaderc_compilation_status_success) {
        const char *message = shaderc_result_get_error_message(result);
        error = message && *message ? message : "the assembly could not be read";
    } else {
        const size_t bytes = shaderc_result_get_length(result);
        out.resize(bytes / sizeof(uint32_t));
        if (!out.empty()) std::memcpy(out.data(), shaderc_result_get_bytes(result), out.size() * sizeof(uint32_t));
        ok = !out.empty();
        if (!ok) error = "the assembler produced nothing";
    }
    shaderc_result_release(result);
    return ok;
}

/* A triangle over everything from the vertex index alone: uv at location 0
   ((0, 0) at the top left), white at location 1. The vertex stage of a
   fragment shader that comes without one. */
const char kFullscreenVertex[] = R"(
               OpCapability Shader
               OpMemoryModel Logical GLSL450
               OpEntryPoint Vertex %main "main" %position %uv %color %vertex_index
               OpName %main "main"
               OpName %uv "uv"
               OpName %color "color"
               OpDecorate %position BuiltIn Position
               OpDecorate %vertex_index BuiltIn VertexIndex
               OpDecorate %uv Location 0
               OpDecorate %color Location 1
       %void = OpTypeVoid
   %function = OpTypeFunction %void
      %float = OpTypeFloat 32
        %int = OpTypeInt 32 1
    %v2float = OpTypeVector %float 2
    %v4float = OpTypeVector %float 4
 %out_v4float = OpTypePointer Output %v4float
 %out_v2float = OpTypePointer Output %v2float
     %in_int = OpTypePointer Input %int
   %position = OpVariable %out_v4float Output
         %uv = OpVariable %out_v2float Output
      %color = OpVariable %out_v4float Output
%vertex_index = OpVariable %in_int Input
      %int_1 = OpConstant %int 1
      %int_2 = OpConstant %int 2
    %float_0 = OpConstant %float 0
    %float_1 = OpConstant %float 1
    %float_2 = OpConstant %float 2
      %white = OpConstantComposite %v4float %float_1 %float_1 %float_1 %float_1
       %main = OpFunction %void None %function
      %entry = OpLabel
      %index = OpLoad %int %vertex_index
    %shifted = OpShiftLeftLogical %int %index %int_1
         %ix = OpBitwiseAnd %int %shifted %int_2
         %iy = OpBitwiseAnd %int %index %int_2
          %u = OpConvertSToF %float %ix
          %v = OpConvertSToF %float %iy
      %where = OpCompositeConstruct %v2float %u %v
         %x2 = OpFMul %float %u %float_2
          %x = OpFSub %float %x2 %float_1
         %y2 = OpFMul %float %v %float_2
          %y = OpFSub %float %y2 %float_1
      %place = OpCompositeConstruct %v4float %x %y %float_0 %float_1
               OpStore %position %place
               OpStore %uv %where
               OpStore %color %white
               OpReturn
               OpFunctionEnd
)";

/* The image at uv, times a tint: how a target is drawn as it is. */
const char kBlitFragment[] = R"(
               OpCapability Shader
               OpMemoryModel Logical GLSL450
               OpEntryPoint Fragment %main "main" %uv %result
               OpExecutionMode %main OriginUpperLeft
               OpName %main "main"
               OpName %image "image"
               OpName %Tint "Tint"
               OpMemberName %Tint 0 "tint"
               OpMemberName %Tint 1 "place"
               OpName %constants "constants"
               OpDecorate %uv Location 0
               OpDecorate %result Location 0
               OpDecorate %image DescriptorSet 0
               OpDecorate %image Binding 0
               OpDecorate %Tint Block
               OpMemberDecorate %Tint 0 Offset 0
               OpMemberDecorate %Tint 1 Offset 16
       %void = OpTypeVoid
   %function = OpTypeFunction %void
      %float = OpTypeFloat 32
        %int = OpTypeInt 32 1
    %v2float = OpTypeVector %float 2
    %v4float = OpTypeVector %float 4
    %image2d = OpTypeImage %float 2D 0 0 0 1 Unknown
    %sampled = OpTypeSampledImage %image2d
 %in_sampled = OpTypePointer UniformConstant %sampled
      %image = OpVariable %in_sampled UniformConstant
       %Tint = OpTypeStruct %v4float %v4float
    %in_tint = OpTypePointer PushConstant %Tint
  %constants = OpVariable %in_tint PushConstant
 %in_v2float = OpTypePointer Input %v2float
         %uv = OpVariable %in_v2float Input
%out_v4float = OpTypePointer Output %v4float
     %result = OpVariable %out_v4float Output
      %int_0 = OpConstant %int 0
      %int_1 = OpConstant %int 1
 %pc_v4float = OpTypePointer PushConstant %v4float
       %main = OpFunction %void None %function
      %entry = OpLabel
     %loaded = OpLoad %sampled %image
      %where = OpLoad %v2float %uv
   %place_at = OpAccessChain %pc_v4float %constants %int_1
      %place = OpLoad %v4float %place_at
      %scale = OpVectorShuffle %v2float %place %place 0 1
      %shift = OpVectorShuffle %v2float %place %place 2 3
     %scaled = OpFMul %v2float %where %scale
     %placed = OpFAdd %v2float %scaled %shift
      %texel = OpImageSampleImplicitLod %v4float %loaded %placed
    %tint_at = OpAccessChain %pc_v4float %constants %int_0
       %tint = OpLoad %v4float %tint_at
      %mixed = OpFMul %v4float %texel %tint
               OpStore %result %mixed
               OpReturn
               OpFunctionEnd
)";

const std::vector<uint32_t> *fullscreenVertex(Context &ctx, std::string &error) {
    if (ctx.fullscreenVertex.empty() &&
        !assembleText(ctx, kFullscreenVertex, sizeof(kFullscreenVertex) - 1, ctx.fullscreenVertex, error)) {
        return nullptr;
    }
    return &ctx.fullscreenVertex;
}

/* MARK: - Programs */

void destroyProgramObjects(Context &ctx, vkgl_program &program) {
    const VkDevice owner = ctx.device.device;
    std::vector<VkPipeline> pipelines;
    for (const auto &entry : program.pipelines) pipelines.push_back(entry.second);
    if (program.computePipeline != VK_NULL_HANDLE) pipelines.push_back(program.computePipeline);
    const std::vector<VkShaderModule> modules = program.modules;
    const std::vector<VkDescriptorSetLayout> setLayouts = program.setLayouts;
    const VkPipelineLayout pipelineLayout = program.pipelineLayout;
    program.pipelines.clear();
    program.computePipeline = VK_NULL_HANDLE;
    program.modules.clear();
    program.setLayouts.clear();
    program.pipelineLayout = VK_NULL_HANDLE;
    ctx.frame.retire([owner, pipelines, modules, setLayouts, pipelineLayout] {
        for (VkPipeline pipeline : pipelines) vkDestroyPipeline(owner, pipeline, nullptr);
        for (VkShaderModule module : modules) vkDestroyShaderModule(owner, module, nullptr);
        for (VkDescriptorSetLayout layout : setLayouts) {
            if (layout != VK_NULL_HANDLE) vkDestroyDescriptorSetLayout(owner, layout, nullptr);
        }
        if (pipelineLayout != VK_NULL_HANDLE) vkDestroyPipelineLayout(owner, pipelineLayout, nullptr);
    });
}

/* Puts `resource`, seen by `stages`, among the program's: on its own, or
   into the one that has its place already. */
bool addResource(vkgl_program &program, const SpirvResource &resource, VkShaderStageFlags stages, std::string &error) {
    for (size_t index = 0; index < program.resources.size(); index++) {
        SpirvResource &existing = program.resources[index];
        const bool bothPush = existing.kind == VKGL_PUSH_CONSTANTS && resource.kind == VKGL_PUSH_CONSTANTS;
        const bool samePlace = isDescriptor(existing.kind) && isDescriptor(resource.kind) &&
                               existing.set == resource.set && existing.binding == resource.binding;
        if (!bothPush && !samePlace) continue;
        if (existing.kind != resource.kind || existing.count != resource.count) {
            error = "the stages disagree on what " + labelOf(resource) + " is";
            return false;
        }
        program.resourceStages[index] |= stages;
        if (existing.name.empty()) existing.name = resource.name;
        if (existing.typeName.empty()) existing.typeName = resource.typeName;
        existing.size = std::max(existing.size, resource.size);
        existing.stride = std::max(existing.stride, resource.stride);
        for (const SpirvMember &member : resource.members) {
            const bool known = std::any_of(
                existing.members.begin(), existing.members.end(),
                [&member](const SpirvMember &other) { return other.name == member.name; });
            if (!known) existing.members.push_back(member);
        }
        return true;
    }
    program.resources.push_back(resource);
    program.resourceStages.push_back(stages);
    return true;
}

bool makeLayouts(Context &ctx, vkgl_program &program, std::string &error) {
    int highestSet = -1;
    for (const SpirvResource &resource : program.resources) {
        if (isDescriptor(resource.kind)) highestSet = std::max(highestSet, resource.set);
    }
    if (highestSet >= 8) {
        error = "descriptor set " + std::to_string(highestSet) + ": sets 0 to 7 are what is bound";
        return false;
    }
    program.setLayouts.assign((size_t)(highestSet + 1), VK_NULL_HANDLE);
    program.setUsed.assign((size_t)(highestSet + 1), false);
    for (int set = 0; set <= highestSet; set++) {
        std::vector<VkDescriptorSetLayoutBinding> bindings;
        for (size_t index = 0; index < program.resources.size(); index++) {
            const SpirvResource &resource = program.resources[index];
            if (!isDescriptor(resource.kind) || resource.set != set) continue;
            bindings.push_back(
                {(uint32_t)resource.binding, descriptorType(resource.kind), (uint32_t)resource.count,
                 program.resourceStages[index], nullptr});
        }
        program.setUsed[(size_t)set] = !bindings.empty();
        VkDescriptorSetLayoutCreateInfo info{};
        info.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO;
        info.bindingCount = (uint32_t)bindings.size();
        info.pBindings = bindings.data();
        if (vkCreateDescriptorSetLayout(ctx.device.device, &info, nullptr, &program.setLayouts[(size_t)set]) !=
            VK_SUCCESS) {
            program.setLayouts[(size_t)set] = VK_NULL_HANDLE;
            error = "the descriptor set layout could not be made";
            return false;
        }
    }

    VkPushConstantRange range{};
    for (size_t index = 0; index < program.resources.size(); index++) {
        if (program.resources[index].kind != VKGL_PUSH_CONSTANTS) continue;
        program.pushStages = program.resourceStages[index];
        program.pushSize = (uint32_t)program.resources[index].size;
    }
    if (program.pushSize > ctx.device.properties.limits.maxPushConstantsSize) {
        error = "the push constants take " + std::to_string(program.pushSize) + " bytes, more than the device has";
        return false;
    }
    range.stageFlags = program.pushStages;
    range.size = program.pushSize;
    VkPipelineLayoutCreateInfo info{};
    info.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO;
    info.setLayoutCount = (uint32_t)program.setLayouts.size();
    info.pSetLayouts = program.setLayouts.data();
    info.pushConstantRangeCount = program.pushSize > 0 ? 1 : 0;
    info.pPushConstantRanges = &range;
    if (vkCreatePipelineLayout(ctx.device.device, &info, nullptr, &program.pipelineLayout) != VK_SUCCESS) {
        program.pipelineLayout = VK_NULL_HANDLE;
        error = "the pipeline layout could not be made";
        return false;
    }
    return true;
}

void publish(vkgl_program &program) {
    program.publicResources.clear();
    program.publicMembers.clear();
    for (size_t index = 0; index < program.resources.size(); index++) {
        const SpirvResource &resource = program.resources[index];
        vkgl_resource out{};
        out.kind = resource.kind;
        out.name = resource.name.c_str();
        out.type_name = resource.typeName.c_str();
        out.set = resource.set;
        out.binding = resource.binding;
        out.location = resource.location;
        out.format = resource.format;
        out.count = resource.count;
        out.size = resource.size;
        out.stride = resource.stride;
        program.publicResources.push_back(out);
        for (const SpirvMember &member : resource.members) {
            vkgl_member item{};
            item.resource = (int)index;
            item.name = member.name.c_str();
            item.offset = member.offset;
            item.base = member.base;
            item.rows = member.rows;
            item.columns = member.columns;
            item.count = member.count;
            item.array_stride = member.arrayStride;
            item.matrix_stride = member.matrixStride;
            item.row_major = member.rowMajor ? 1 : 0;
            program.publicMembers.push_back(item);
        }
    }
}

vkgl_program *programCreate(const vkgl_module *modules, int count) {
    Context *context = g_context;
    if (!context) return fail("Vulkan is not initialized"), nullptr;
    Context &ctx = *context;
    if (!modules || count <= 0) return fail("a program needs SPIR-V"), nullptr;

    std::string error;
    struct Source {
        const uint32_t *words;
        size_t wordCount;
        SpirvModule reflected;
    };
    std::vector<Source> sources((size_t)count);
    /* Which source, and which of its entry points, each stage comes from. */
    struct Chosen {
        int source = -1;
        int entry = -1;
    };
    Chosen vertex, fragment, compute;
    for (int index = 0; index < count; index++) {
        Source &source = sources[(size_t)index];
        source.words = modules[index].words;
        source.wordCount = modules[index].word_count;
        if (!source.reflected.parse(source.words, source.wordCount, error)) return fail(error), nullptr;
        bool any = false;
        for (size_t entryIndex = 0; entryIndex < source.reflected.entries.size(); entryIndex++) {
            const SpirvEntry &entry = source.reflected.entries[entryIndex];
            if (modules[index].entry && *modules[index].entry && entry.name != modules[index].entry) continue;
            Chosen &slot = entry.stage == VK_SHADER_STAGE_VERTEX_BIT     ? vertex
                           : entry.stage == VK_SHADER_STAGE_FRAGMENT_BIT ? fragment
                                                                         : compute;
            if (slot.source >= 0) {
                return fail(std::string("two ") + stageName(entry.stage) + " entry points: say which by its name"),
                       nullptr;
            }
            slot.source = index;
            slot.entry = (int)entryIndex;
            any = true;
        }
        if (!any) {
            return fail("no entry point called \"" + std::string(modules[index].entry ? modules[index].entry : "") + "\""),
                   nullptr;
        }
    }
    if (compute.source >= 0 && (vertex.source >= 0 || fragment.source >= 0)) {
        return fail("a compute stage draws nothing: it is a program of its own"), nullptr;
    }
    if (compute.source < 0 && fragment.source < 0) {
        return fail("a vertex stage needs a fragment stage"), nullptr;
    }

    /* A fragment stage alone: ours goes in front of it. */
    SpirvModule ownVertex;
    const std::vector<uint32_t> *ownWords = nullptr;
    if (compute.source < 0 && vertex.source < 0) {
        ownWords = fullscreenVertex(ctx, error);
        if (!ownWords || !ownVertex.parse(ownWords->data(), ownWords->size(), error)) return fail(error), nullptr;
        const SpirvEntry &entry = sources[(size_t)fragment.source].reflected.entries[(size_t)fragment.entry];
        for (const SpirvResource &input : entry.inputs) {
            const bool given = (input.location == 0 && input.format == VK_FORMAT_R32G32_SFLOAT) ||
                               (input.location == 1 && input.format == VK_FORMAT_R32G32B32A32_SFLOAT);
            if (!given) {
                return fail(
                           "the fragment stage reads " + labelOf(input) +
                           ", which only a vertex stage of its own can give: without one it gets a uv "
                           "(2 floats) at location 0 and a color (4 floats) at location 1"),
                       nullptr;
            }
        }
    }

    std::unique_ptr<vkgl_program> program(new vkgl_program());
    program->compute = compute.source >= 0;

    /* One VkShaderModule per source that is used. */
    std::vector<VkShaderModule> made((size_t)count, VK_NULL_HANDLE);
    auto moduleFor = [&](const uint32_t *words, size_t wordCount) -> VkShaderModule {
        VkShaderModuleCreateInfo info{};
        info.sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO;
        info.codeSize = wordCount * sizeof(uint32_t);
        info.pCode = words;
        VkShaderModule module = VK_NULL_HANDLE;
        if (vkCreateShaderModule(ctx.device.device, &info, nullptr, &module) != VK_SUCCESS) return VK_NULL_HANDLE;
        program->modules.push_back(module);
        return module;
    };
    auto addStage = [&](const Chosen &chosen) -> bool {
        Source &source = sources[(size_t)chosen.source];
        if (made[(size_t)chosen.source] == VK_NULL_HANDLE) {
            made[(size_t)chosen.source] = moduleFor(source.words, source.wordCount);
        }
        if (made[(size_t)chosen.source] == VK_NULL_HANDLE) return false;
        const SpirvEntry &entry = source.reflected.entries[(size_t)chosen.entry];
        program->stages.push_back({entry.stage, made[(size_t)chosen.source], entry.name});
        return true;
    };
    bool ok = true;
    if (program->compute) {
        ok = addStage(compute);
        if (ok) {
            const SpirvEntry &entry = sources[(size_t)compute.source].reflected.entries[(size_t)compute.entry];
            for (int axis = 0; axis < 3; axis++) program->localSize[axis] = entry.localSize[axis];
        }
    } else {
        if (vertex.source >= 0) {
            ok = addStage(vertex);
        } else {
            const VkShaderModule module = moduleFor(ownWords->data(), ownWords->size());
            ok = module != VK_NULL_HANDLE;
            program->fullscreen = true;
            if (ok) program->stages.push_back({VK_SHADER_STAGE_VERTEX_BIT, module, ownVertex.entries[0].name});
        }
        ok = ok && addStage(fragment);
    }
    if (!ok) {
        destroyProgramObjects(ctx, *program);
        return fail("the shader module could not be made"), nullptr;
    }

    /* The vertex inputs first, then what each source declares. A source's
       resources are seen by every stage taken from it. */
    if (vertex.source >= 0) {
        const SpirvEntry &entry = sources[(size_t)vertex.source].reflected.entries[(size_t)vertex.entry];
        for (const SpirvResource &input : entry.inputs) {
            program->resources.push_back(input);
            program->resourceStages.push_back(VK_SHADER_STAGE_VERTEX_BIT);
        }
    }
    for (int index = 0; index < count && ok; index++) {
        VkShaderStageFlags stages = 0;
        for (const Chosen *chosen : {&vertex, &fragment, &compute}) {
            if (chosen->source != index) continue;
            stages |= sources[(size_t)index].reflected.entries[(size_t)chosen->entry].stage;
        }
        if (stages == 0) continue;
        for (const SpirvResource &resource : sources[(size_t)index].reflected.resources) {
            if (!addResource(*program, resource, stages, error)) {
                ok = false;
                break;
            }
        }
    }
    if (!ok || !makeLayouts(ctx, *program, error)) {
        destroyProgramObjects(ctx, *program);
        return fail(error), nullptr;
    }
    publish(*program);
    ctx.directPrograms.push_back(program.get());
    return program.release();
}

void programDestroy(vkgl_program *program) {
    Context *ctx = g_context;
    if (!ctx || !contains(ctx->directPrograms, program)) return;
    ctx->directPrograms.erase(std::find(ctx->directPrograms.begin(), ctx->directPrograms.end(), program));
    if (ctx->blitProgram == program) ctx->blitProgram = nullptr;
    destroyProgramObjects(*ctx, *program);
    delete program;
}

vkgl_program *known(vkgl_program *program) {
    return g_context && contains(g_context->directPrograms, program) ? program : nullptr;
}

int programIsCompute(vkgl_program *program) { return known(program) && program->compute ? 1 : 0; }

int programIsFullscreen(vkgl_program *program) { return known(program) && program->fullscreen ? 1 : 0; }

void programLocalSize(vkgl_program *program, uint32_t out[3]) {
    for (int axis = 0; axis < 3; axis++) out[axis] = known(program) ? program->localSize[axis] : 1;
}

int programResourceCount(vkgl_program *program) {
    return known(program) ? (int)program->publicResources.size() : 0;
}

const vkgl_resource *programResource(vkgl_program *program, int index) {
    if (!known(program) || index < 0 || index >= (int)program->publicResources.size()) return nullptr;
    return &program->publicResources[(size_t)index];
}

int programMemberCount(vkgl_program *program) { return known(program) ? (int)program->publicMembers.size() : 0; }

const vkgl_member *programMember(vkgl_program *program, int index) {
    if (!known(program) || index < 0 || index >= (int)program->publicMembers.size()) return nullptr;
    return &program->publicMembers[(size_t)index];
}

/* MARK: - What a draw or a dispatch is given */

const vkgl_binding *findBinding(const vkgl_binding *bindings, int count, int resource, int element) {
    for (int index = 0; bindings && index < count; index++) {
        if (bindings[index].resource == resource && bindings[index].element == element) return &bindings[index];
    }
    return nullptr;
}

/* How a target is sampled. */
const Texture &targetSampling() {
    static Texture sampling;
    sampling.minFilter = GL_LINEAR;
    sampling.magFilter = GL_LINEAR;
    sampling.wrapS = GL_CLAMP_TO_EDGE;
    sampling.wrapT = GL_CLAMP_TO_EDGE;
    return sampling;
}

struct BoundImage {
    int resource;
    int element;
    Image *image;
    /* VK_NULL_HANDLE for an image that is written. */
    VkSampler sampler;
    VkImageLayout layout;
};

/* The image of every sampler and storage image of the program. */
bool gatherImages(
    Context &ctx, vkgl_program &program, const vkgl_binding *bindings, int count, std::vector<BoundImage> &out) {
    static const Texture kUnset;
    for (size_t index = 0; index < program.resources.size(); index++) {
        const SpirvResource &resource = program.resources[index];
        if (resource.kind == VKGL_SAMPLER) {
            for (int element = 0; element < resource.count; element++) {
                const vkgl_binding *binding = findBinding(bindings, count, (int)index, element);
                Image *image = nullptr;
                VkSampler sampler = VK_NULL_HANDLE;
                if (binding && binding->target) {
                    if (!contains(ctx.directTargets, binding->target)) {
                        return fail(labelOf(resource) + " is given a target that is gone") != 0;
                    }
                    image = binding->target->color;
                    sampler = ctx.samplerFor(targetSampling(), 1);
                } else if (binding && binding->texture) {
                    auto found = ctx.textures.find(binding->texture);
                    if (found != ctx.textures.end() && found->second->image) {
                        image = found->second->image;
                        sampler = ctx.samplerFor(*found->second, image->levels);
                    }
                }
                if (!image) {
                    image = ctx.blankTexture();
                    sampler = image ? ctx.samplerFor(kUnset, image->levels) : VK_NULL_HANDLE;
                }
                if (!image || sampler == VK_NULL_HANDLE) return fail("out of memory for a sampler") != 0;
                out.push_back({(int)index, element, image, sampler, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL});
            }
        } else if (resource.kind == VKGL_STORAGE_IMAGE) {
            const vkgl_binding *binding = findBinding(bindings, count, (int)index, 0);
            if (!binding || !contains(ctx.directTargets, binding->target)) {
                return fail(labelOf(resource) + " is an image the shader writes: it needs a target") != 0;
            }
            out.push_back({(int)index, 0, binding->target->color, VK_NULL_HANDLE, VK_IMAGE_LAYOUT_GENERAL});
        }
    }
    for (const BoundImage &written : out) {
        if (written.sampler != VK_NULL_HANDLE) continue;
        for (const BoundImage &other : out) {
            if (&other != &written && other.image == written.image) {
                return fail(
                           labelOf(program.resources[(size_t)written.resource]) +
                           " is written and read in the same pass: that takes two targets") != 0;
            }
        }
    }
    return true;
}

/* A descriptor set per set number in use, with the blocks' bytes (in the
   arena) and the images. */
bool writeSets(
    Context &ctx, vkgl_program &program, const vkgl_binding *bindings, int count,
    const std::vector<BoundImage> &images, std::vector<VkDescriptorSet> &sets) {
    sets.assign(program.setLayouts.size(), VK_NULL_HANDLE);
    for (size_t set = 0; set < sets.size(); set++) {
        if (!program.setUsed[set]) continue;
        sets[set] = ctx.frame.allocateSet(program.setLayouts[set]);
        if (sets[set] == VK_NULL_HANDLE) return fail("out of descriptor sets") != 0;
    }
    std::vector<VkDescriptorBufferInfo> bufferInfos;
    std::vector<VkDescriptorImageInfo> imageInfos;
    bufferInfos.reserve(program.resources.size());
    imageInfos.reserve(images.size());
    std::vector<VkWriteDescriptorSet> writes;
    const VkPhysicalDeviceLimits &limits = ctx.device.properties.limits;

    for (size_t index = 0; index < program.resources.size(); index++) {
        const SpirvResource &resource = program.resources[index];
        if (resource.kind != VKGL_UNIFORM_BLOCK && resource.kind != VKGL_STORAGE_BLOCK) continue;
        const vkgl_binding *binding = findBinding(bindings, count, (int)index, 0);
        const size_t given = binding && binding->data ? binding->size : 0;
        const bool uniform = resource.kind == VKGL_UNIFORM_BLOCK;
        size_t range;
        if (uniform) {
            /* Bound whole, whatever was given. */
            range = (size_t)std::max(resource.size, 16);
            if (range > limits.maxUniformBufferRange) {
                return fail(labelOf(resource) + " is larger than a uniform buffer can be") != 0;
            }
        } else {
            /* As long as what was given: the length of an array at its end
               is what fits. With nothing given, one element of zeros. */
            range = given >= (size_t)resource.size && given > 0 ? given : (size_t)(resource.size + resource.stride);
            if (range == 0) range = 16;
        }
        const VkDeviceSize alignment = std::max<VkDeviceSize>(
            16, uniform ? limits.minUniformBufferOffsetAlignment : limits.minStorageBufferOffsetAlignment);
        ArenaSlot slot;
        if (!ctx.frame.arena.allocate(range, alignment, &slot)) return fail("out of memory for a block") != 0;
        std::memset(slot.pointer, 0, range);
        if (given > 0) std::memcpy(slot.pointer, binding->data, std::min(given, range));
        bufferInfos.push_back({slot.buffer, slot.offset, (VkDeviceSize)range});
        VkWriteDescriptorSet write{};
        write.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET;
        write.dstSet = sets[(size_t)resource.set];
        write.dstBinding = (uint32_t)resource.binding;
        write.descriptorCount = 1;
        write.descriptorType = descriptorType(resource.kind);
        write.pBufferInfo = &bufferInfos.back();
        writes.push_back(write);
    }
    for (const BoundImage &entry : images) {
        const SpirvResource &resource = program.resources[(size_t)entry.resource];
        imageInfos.push_back({entry.sampler, entry.image->view, entry.layout});
        VkWriteDescriptorSet write{};
        write.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET;
        write.dstSet = sets[(size_t)resource.set];
        write.dstBinding = (uint32_t)resource.binding;
        write.dstArrayElement = (uint32_t)entry.element;
        write.descriptorCount = 1;
        write.descriptorType = descriptorType(resource.kind);
        write.pImageInfo = &imageInfos.back();
        writes.push_back(write);
    }
    if (!writes.empty()) {
        vkUpdateDescriptorSets(ctx.device.device, (uint32_t)writes.size(), writes.data(), 0, nullptr);
    }
    return true;
}

/* Binds the sets and gives the push constants, after the pipeline. */
void bindValues(
    Context &ctx, vkgl_program &program, VkPipelineBindPoint point, const std::vector<VkDescriptorSet> &sets,
    const vkgl_binding *bindings, int count) {
    const VkCommandBuffer cmd = ctx.frame.commandBuffer;
    for (size_t set = 0; set < sets.size(); set++) {
        if (sets[set] == VK_NULL_HANDLE) continue;
        vkCmdBindDescriptorSets(cmd, point, program.pipelineLayout, (uint32_t)set, 1, &sets[set], 0, nullptr);
    }
    if (program.pushSize == 0) return;
    std::vector<uint8_t> bytes(program.pushSize, 0);
    for (size_t index = 0; index < program.resources.size(); index++) {
        if (program.resources[index].kind != VKGL_PUSH_CONSTANTS) continue;
        const vkgl_binding *binding = findBinding(bindings, count, (int)index, 0);
        if (binding && binding->data) {
            std::memcpy(bytes.data(), binding->data, std::min(binding->size, bytes.size()));
        }
    }
    vkCmdPushConstants(cmd, program.pipelineLayout, program.pushStages, 0, program.pushSize, bytes.data());
}

/* MARK: - The draw */

/* The viewport and the scissor of a draw into `target`; false when nothing
   of the area is in it. `turned` is for a picture stored GL's way, last row
   on top: the viewport is turned over, so that clip space's top is the top
   of the picture there too. (MoltenVK draws nothing through such a viewport
   that reaches above the image, so what must not depend on where it is
   turns its rows over itself: blit().) */
bool resolveArea(
    Context &ctx, const RenderTarget &target, int area, const int *rect, bool turned, VkViewport *viewport,
    VkRect2D *scissor) {
    const int targetWidth = target.color->width, targetHeight = target.color->height;
    /* In GL's rows, which count from the bottom of the picture. */
    int x = 0, y = 0, width = targetWidth, height = targetHeight;
    int x0 = 0, y0 = 0, x1 = targetWidth, y1 = targetHeight;
    if (area != VKGL_AREA_TARGET) {
        const GLint *box = area == VKGL_AREA_RECT ? rect : ctx.viewport;
        x = box[0] - target.originX;
        y = box[1] - target.originY;
        width = box[2];
        height = box[3];
        VkRect2D clip;
        if (!ctx.clipRect(target, &clip)) return false;
        x0 = clip.offset.x;
        y0 = clip.offset.y;
        x1 = x0 + (int)clip.extent.width;
        y1 = y0 + (int)clip.extent.height;
    }
    if (width <= 0 || height <= 0) return false;
    /* The rows of the image the area takes, and clip space's top (y = -1)
       at the first of them, or at the last when turned over. */
    const int top = target.topDown ? targetHeight - (y + height) : y;
    viewport->x = (float)x;
    viewport->width = (float)width;
    viewport->y = turned ? (float)(top + height) : (float)top;
    viewport->height = turned ? -(float)height : (float)height;
    viewport->minDepth = 0;
    viewport->maxDepth = 1;
    x0 = std::max(x0, x);
    y0 = std::max(y0, top);
    x1 = std::min(x1, x + width);
    y1 = std::min(y1, top + height);
    if (x1 <= x0 || y1 <= y0) return false;
    scissor->offset = {x0, y0};
    scissor->extent = {(uint32_t)(x1 - x0), (uint32_t)(y1 - y0)};
    return true;
}

VkPipeline drawPipeline(
    Context &ctx, vkgl_program &program, const RenderTarget &target, const vkgl_draw_call &call,
    const std::vector<VkVertexInputAttributeDescription> &attributes, bool useStencil, bool turned) {
    const bool useDepth = call.depth_test && target.depthStencil != nullptr;
    /* A viewport turned over turns every triangle over with it. */
    const bool clockwise = (call.front_face == VK_FRONT_FACE_CLOCKWISE) != turned;

    std::vector<uint64_t> numbers = {
        (uint64_t)target.renderPass,
        (uint64_t)call.topology,
        (uint64_t)(call.blend != 0),
        (uint64_t)call.cull,
        (uint64_t)clockwise,
        (uint64_t)useDepth,
        (uint64_t)(useDepth && call.depth_write),
        (uint64_t)(useDepth ? call.depth_compare : 0),
        (uint64_t)useStencil,
        (uint64_t)call.vertex_stride,
    };
    if (call.blend) {
        for (int factor : call.blend_factors) numbers.push_back((uint64_t)factor);
    }
    if (useStencil) {
        numbers.insert(
            numbers.end(),
            {ctx.stencilFront.function, ctx.stencilFront.fail, ctx.stencilFront.depthFail, ctx.stencilFront.pass,
             ctx.stencilBack.function, ctx.stencilBack.fail, ctx.stencilBack.depthFail, ctx.stencilBack.pass});
    }
    for (const VkVertexInputAttributeDescription &attribute : attributes) {
        numbers.insert(numbers.end(), {attribute.location, (uint64_t)attribute.format, attribute.offset});
    }
    const std::string key((const char *)numbers.data(), numbers.size() * sizeof(uint64_t));
    auto found = program.pipelines.find(key);
    if (found != program.pipelines.end()) return found->second;

    std::vector<VkPipelineShaderStageCreateInfo> stages;
    for (const vkgl_program::Stage &stage : program.stages) {
        VkPipelineShaderStageCreateInfo info{};
        info.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO;
        info.stage = stage.stage;
        info.module = stage.module;
        info.pName = stage.entry.c_str();
        stages.push_back(info);
    }

    VkVertexInputBindingDescription binding{0, call.vertex_stride, VK_VERTEX_INPUT_RATE_VERTEX};
    VkPipelineVertexInputStateCreateInfo vertexInput{};
    vertexInput.sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO;
    vertexInput.vertexBindingDescriptionCount = attributes.empty() ? 0 : 1;
    vertexInput.pVertexBindingDescriptions = &binding;
    vertexInput.vertexAttributeDescriptionCount = (uint32_t)attributes.size();
    vertexInput.pVertexAttributeDescriptions = attributes.data();

    VkPipelineInputAssemblyStateCreateInfo assembly{};
    assembly.sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO;
    assembly.topology = (VkPrimitiveTopology)call.topology;

    VkPipelineViewportStateCreateInfo viewportState{};
    viewportState.sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO;
    viewportState.viewportCount = 1;
    viewportState.scissorCount = 1;

    VkPipelineRasterizationStateCreateInfo raster{};
    raster.sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO;
    raster.polygonMode = VK_POLYGON_MODE_FILL;
    raster.lineWidth = 1;
    raster.cullMode = (VkCullModeFlags)call.cull;
    raster.frontFace = clockwise ? VK_FRONT_FACE_CLOCKWISE : VK_FRONT_FACE_COUNTER_CLOCKWISE;

    VkPipelineMultisampleStateCreateInfo multisample{};
    multisample.sType = VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO;
    multisample.rasterizationSamples = VK_SAMPLE_COUNT_1_BIT;

    /* Kivy's stencil, as GL has it: what clips Kivy's own draws clips
       these. Masks and reference are set at each draw. */
    auto stencilState = [](const StencilFace &face) {
        VkStencilOpState state{};
        state.failOp = vulkanStencilOp(face.fail);
        state.passOp = vulkanStencilOp(face.pass);
        state.depthFailOp = vulkanStencilOp(face.depthFail);
        state.compareOp = vulkanCompareOp(face.function);
        state.compareMask = 0xFF;
        state.writeMask = 0xFF;
        return state;
    };
    VkPipelineDepthStencilStateCreateInfo depthStencil{};
    depthStencil.sType = VK_STRUCTURE_TYPE_PIPELINE_DEPTH_STENCIL_STATE_CREATE_INFO;
    depthStencil.depthTestEnable = useDepth;
    depthStencil.depthWriteEnable = useDepth && call.depth_write;
    depthStencil.depthCompareOp = useDepth ? (VkCompareOp)call.depth_compare : VK_COMPARE_OP_ALWAYS;
    depthStencil.stencilTestEnable = useStencil;
    depthStencil.front = stencilState(ctx.stencilFront);
    depthStencil.back = stencilState(ctx.stencilBack);
    depthStencil.maxDepthBounds = 1;

    VkPipelineColorBlendAttachmentState blendAttachment{};
    blendAttachment.blendEnable = call.blend != 0;
    if (call.blend) {
        blendAttachment.srcColorBlendFactor = (VkBlendFactor)call.blend_factors[0];
        blendAttachment.dstColorBlendFactor = (VkBlendFactor)call.blend_factors[1];
        blendAttachment.colorBlendOp = (VkBlendOp)call.blend_factors[2];
        blendAttachment.srcAlphaBlendFactor = (VkBlendFactor)call.blend_factors[3];
        blendAttachment.dstAlphaBlendFactor = (VkBlendFactor)call.blend_factors[4];
        blendAttachment.alphaBlendOp = (VkBlendOp)call.blend_factors[5];
    }
    blendAttachment.colorWriteMask = VK_COLOR_COMPONENT_R_BIT | VK_COLOR_COMPONENT_G_BIT | VK_COLOR_COMPONENT_B_BIT |
                                     VK_COLOR_COMPONENT_A_BIT;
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
    info.stageCount = (uint32_t)stages.size();
    info.pStages = stages.data();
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
    VkPipeline pipeline = VK_NULL_HANDLE;
    if (vkCreateGraphicsPipelines(ctx.device.device, VK_NULL_HANDLE, 1, &info, nullptr, &pipeline) != VK_SUCCESS) {
        return VK_NULL_HANDLE;
    }
    program.pipelines[key] = pipeline;
    return pipeline;
}

/* `asStored`: the program places the rows of the picture itself, whichever
   way the target is stored. */
int drawInto(const vkgl_draw_call *call, bool asStored) {
    Context *context = g_context;
    if (!context) return fail("Vulkan is not initialized");
    Context &ctx = *context;
    if (!call || !contains(ctx.directPrograms, call->program)) return fail("draw: not a program");
    vkgl_program &program = *call->program;
    if (program.compute) return fail("draw: a compute program is run, not drawn");
    if (call->count == 0 || call->instances == 0) return 1;
    if (call->topology < 0 || call->topology > VK_PRIMITIVE_TOPOLOGY_TRIANGLE_FAN) {
        return fail("draw: not a topology");
    }
    RenderTarget target;
    if (!ctx.currentTarget(&target)) return fail("draw: there is nothing to draw into");
    const bool turned = !target.topDown && !asStored;
    VkViewport viewport;
    VkRect2D scissor;
    if (!resolveArea(ctx, target, call->area, call->rect, turned, &viewport, &scissor)) return 1;

    std::vector<BoundImage> images;
    if (!gatherImages(ctx, program, call->bindings, call->binding_count, images)) return 0;
    bool needsTransition = false;
    for (const BoundImage &entry : images) {
        if (entry.image == target.color || entry.image == target.depthStencil) {
            return fail(
                "draw: " + labelOf(program.resources[(size_t)entry.resource]) + " is what is being drawn into");
        }
        if (entry.image->layout != entry.layout || entry.layout == VK_IMAGE_LAYOUT_GENERAL) needsTransition = true;
    }
    if (needsTransition) {
        ctx.frame.endPass();
        for (const BoundImage &entry : images) ctx.frame.transition(*entry.image, entry.layout);
    }

    /* The vertices: one interleaved buffer, read where the caller says. */
    std::vector<VkVertexInputAttributeDescription> attributes;
    for (const SpirvResource &resource : program.resources) {
        if (resource.kind != VKGL_INPUT) continue;
        for (int column = 0; column < resource.count; column++) {
            const uint32_t location = (uint32_t)(resource.location + column);
            const vkgl_attribute *given = nullptr;
            for (int index = 0; call->attributes && index < call->attribute_count; index++) {
                if (call->attributes[index].location == location) given = &call->attributes[index];
            }
            if (!given) {
                return fail(
                    "draw: the shader reads location " + std::to_string(location) +
                    (resource.name.empty() ? "" : " (\"" + resource.name + "\")") + ", which the vertices do not give");
            }
            attributes.push_back({location, 0, (VkFormat)given->format, given->offset});
        }
    }
    ArenaSlot vertexSlot;
    size_t vertexCount = 0;
    if (!attributes.empty()) {
        if (!call->vertices || call->vertex_stride == 0) return fail("draw: the shader reads vertices, and none came");
        vertexCount = call->vertices_size / call->vertex_stride;
        if (!ctx.frame.arena.upload(call->vertices, call->vertices_size, 16, &vertexSlot)) {
            return fail("draw: out of memory for the vertices");
        }
    }

    ArenaSlot indexSlot;
    VkIndexType indexType = VK_INDEX_TYPE_UINT16;
    if (call->index_size != 0) {
        if (!call->indices || (call->index_size != 2 && call->index_size != 4)) return fail("draw: not indices");
        /* As 32 bits: to see that each has a vertex, and because Metal
           takes 0xFFFF in 16 bits for a strip's restart. */
        std::vector<uint32_t> indices(call->count);
        uint32_t highest = 0;
        for (uint32_t index = 0; index < call->count; index++) {
            if (call->index_size == 2) {
                uint16_t value;
                std::memcpy(&value, (const uint8_t *)call->indices + (size_t)index * 2, 2);
                indices[index] = value;
            } else {
                std::memcpy(&indices[index], (const uint8_t *)call->indices + (size_t)index * 4, 4);
            }
            highest = std::max(highest, indices[index]);
        }
        if (!attributes.empty() && highest >= vertexCount) return fail("draw: an index has no vertex");
        if (highest < 0xFFFFu) {
            std::vector<uint16_t> shorts(indices.begin(), indices.end());
            if (!ctx.frame.arena.upload(shorts.data(), shorts.size() * 2, 4, &indexSlot)) {
                return fail("draw: out of memory for the indices");
            }
        } else {
            indexType = VK_INDEX_TYPE_UINT32;
            if (!ctx.frame.arena.upload(indices.data(), indices.size() * 4, 4, &indexSlot)) {
                return fail("draw: out of memory for the indices");
            }
        }
    } else if (!attributes.empty() && call->count > vertexCount) {
        return fail("draw: more vertices are drawn than came");
    }

    std::vector<VkDescriptorSet> sets;
    if (!writeSets(ctx, program, call->bindings, call->binding_count, images, sets)) return 0;

    const bool useStencil = call->area != VKGL_AREA_TARGET && ctx.stencilTest && target.depthStencil != nullptr;
    const VkPipeline pipeline = drawPipeline(ctx, program, target, *call, attributes, useStencil, turned);
    if (pipeline == VK_NULL_HANDLE) return fail("draw: the pipeline could not be made");

    ctx.frame.beginPass(target);
    const VkCommandBuffer cmd = ctx.frame.commandBuffer;
    vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pipeline);
    bindValues(ctx, program, VK_PIPELINE_BIND_POINT_GRAPHICS, sets, call->bindings, call->binding_count);
    if (!attributes.empty()) vkCmdBindVertexBuffers(cmd, 0, 1, &vertexSlot.buffer, &vertexSlot.offset);
    vkCmdSetViewport(cmd, 0, 1, &viewport);
    vkCmdSetScissor(cmd, 0, 1, &scissor);
    vkCmdSetStencilCompareMask(cmd, VK_STENCIL_FACE_FRONT_BIT, ctx.stencilFront.valueMask);
    vkCmdSetStencilCompareMask(cmd, VK_STENCIL_FACE_BACK_BIT, ctx.stencilBack.valueMask);
    vkCmdSetStencilWriteMask(cmd, VK_STENCIL_FACE_FRONT_BIT, ctx.stencilFront.writeMask);
    vkCmdSetStencilWriteMask(cmd, VK_STENCIL_FACE_BACK_BIT, ctx.stencilBack.writeMask);
    vkCmdSetStencilReference(cmd, VK_STENCIL_FACE_FRONT_BIT, (uint32_t)ctx.stencilFront.reference);
    vkCmdSetStencilReference(cmd, VK_STENCIL_FACE_BACK_BIT, (uint32_t)ctx.stencilBack.reference);
    const float blendConstants[4] = {0, 0, 0, 0};
    vkCmdSetBlendConstants(cmd, blendConstants);
    if (call->index_size != 0) {
        vkCmdBindIndexBuffer(cmd, indexSlot.buffer, indexSlot.offset, indexType);
        vkCmdDrawIndexed(cmd, call->count, call->instances, 0, 0, 0);
    } else {
        vkCmdDraw(cmd, call->count, call->instances, 0, 0);
    }
    return 1;
}

int draw(const vkgl_draw_call *call) { return drawInto(call, false); }

/* MARK: - The dispatch */

int dispatch(vkgl_program *programPointer, const vkgl_binding *bindings, int bindingCount, const uint32_t groups[3]) {
    Context *context = g_context;
    if (!context) return fail("Vulkan is not initialized");
    Context &ctx = *context;
    if (!contains(ctx.directPrograms, programPointer)) return fail("dispatch: not a program");
    vkgl_program &program = *programPointer;
    if (!program.compute) return fail("dispatch: not a compute program");
    if (!groups || groups[0] == 0 || groups[1] == 0 || groups[2] == 0) return 1;
    if (!ctx.device.hasCompute) return fail("dispatch: the device's queue runs no compute shaders");

    std::vector<BoundImage> images;
    if (!gatherImages(ctx, program, bindings, bindingCount, images)) return 0;
    if (program.computePipeline == VK_NULL_HANDLE) {
        VkComputePipelineCreateInfo info{};
        info.sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO;
        info.stage.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO;
        info.stage.stage = VK_SHADER_STAGE_COMPUTE_BIT;
        info.stage.module = program.stages[0].module;
        info.stage.pName = program.stages[0].entry.c_str();
        info.layout = program.pipelineLayout;
        if (vkCreateComputePipelines(
                ctx.device.device, VK_NULL_HANDLE, 1, &info, nullptr, &program.computePipeline) != VK_SUCCESS) {
            program.computePipeline = VK_NULL_HANDLE;
            return fail("dispatch: the pipeline could not be made");
        }
    }
    std::vector<VkDescriptorSet> sets;
    if (!writeSets(ctx, program, bindings, bindingCount, images, sets)) return 0;

    ctx.frame.endPass();
    const VkCommandBuffer cmd = ctx.frame.begin();
    for (const BoundImage &entry : images) ctx.frame.transition(*entry.image, entry.layout);
    vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, program.computePipeline);
    bindValues(ctx, program, VK_PIPELINE_BIND_POINT_COMPUTE, sets, bindings, bindingCount);
    vkCmdDispatch(cmd, groups[0], groups[1], groups[2]);
    return 1;
}

/* MARK: - Targets */

void fillRenderTarget(const vkgl_target &target, RenderTarget *out) {
    out->color = target.color;
    out->depthStencil = target.depthStencil;
    out->framebuffer = target.framebuffer;
    out->renderPass = target.renderPass;
    out->topDown = true;
    out->originX = target.originX;
    out->originY = target.originY;
}

void targetClear(vkgl_target *target, const float color[4]) {
    Context *ctx = g_context;
    if (!ctx || !contains(ctx->directTargets, target)) return;
    RenderTarget renderTarget;
    fillRenderTarget(*target, &renderTarget);
    VkClearAttachment attachments[2]{};
    attachments[0].aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
    for (int index = 0; index < 4; index++) attachments[0].clearValue.color.float32[index] = color ? color[index] : 0;
    attachments[1].aspectMask = VK_IMAGE_ASPECT_DEPTH_BIT | VK_IMAGE_ASPECT_STENCIL_BIT;
    attachments[1].clearValue.depthStencil = {1.0f, 0};
    VkClearRect rect{};
    rect.rect.extent = {(uint32_t)target->width, (uint32_t)target->height};
    rect.layerCount = 1;
    ctx->frame.beginPass(renderTarget);
    vkCmdClearAttachments(ctx->frame.commandBuffer, target->depthStencil ? 2 : 1, attachments, 1, &rect);
}

void releaseTarget(Context &ctx, vkgl_target *target) {
    if (ctx.frame.passFramebuffer == target->framebuffer) ctx.frame.endPass();
    const VkDevice owner = ctx.device.device;
    const VkFramebuffer framebuffer = target->framebuffer;
    if (framebuffer != VK_NULL_HANDLE) {
        ctx.frame.retire([owner, framebuffer] { vkDestroyFramebuffer(owner, framebuffer, nullptr); });
    }
    ctx.retireImage(target->color);
    ctx.retireImage(target->depthStencil);
    delete target;
}

vkgl_target *targetCreate(int width, int height, int depthStencil) {
    Context *context = g_context;
    if (!context) return fail("Vulkan is not initialized"), nullptr;
    Context &ctx = *context;
    if (width < 1 || height < 1 || width > kMaxTextureSize || height > kMaxTextureSize) {
        return fail(
                   "a target of " + std::to_string(width) + " x " + std::to_string(height) + " pixels: 1 to " +
                   std::to_string(kMaxTextureSize) + " is what there is"),
               nullptr;
    }
    std::unique_ptr<vkgl_target> target(new vkgl_target());
    target->width = width;
    target->height = height;
    /* Written by compute shaders too. */
    target->color = Image::create(
        ctx.device, width, height, kColorFormat, 1, kColorUsage | VK_IMAGE_USAGE_STORAGE_BIT,
        VK_IMAGE_ASPECT_COLOR_BIT);
    if (target->color && depthStencil) target->depthStencil = ctx.makeDepthStencilImage(width, height);
    if (target->color && (!depthStencil || target->depthStencil)) {
        target->renderPass = ctx.frame.renderPass(
            target->color->format, target->depthStencil ? target->depthStencil->format : VK_FORMAT_UNDEFINED);
    }
    if (target->renderPass != VK_NULL_HANDLE) {
        target->framebuffer = ctx.makeVkFramebuffer(target->renderPass, *target->color, target->depthStencil);
    }
    if (target->framebuffer == VK_NULL_HANDLE) {
        releaseTarget(ctx, target.release());
        return fail("out of memory for a target"), nullptr;
    }
    ctx.directTargets.push_back(target.get());
    targetClear(target.get(), nullptr);
    return target.release();
}

void targetDestroy(vkgl_target *target) {
    Context *ctx = g_context;
    if (!ctx || !contains(ctx->directTargets, target)) return;
    ctx->directTargets.erase(std::find(ctx->directTargets.begin(), ctx->directTargets.end(), target));
    auto begun = std::find(ctx->targetStack.begin(), ctx->targetStack.end(), target);
    if (begun != ctx->targetStack.end()) ctx->targetStack.erase(begun);
    releaseTarget(*ctx, target);
}

void targetSize(vkgl_target *target, int *width, int *height) {
    const bool there = g_context && contains(g_context->directTargets, target);
    if (width) *width = there ? target->width : 0;
    if (height) *height = there ? target->height : 0;
}

int targetBegin(vkgl_target *target, int x, int y) {
    Context *ctx = g_context;
    if (!ctx || !contains(ctx->directTargets, target)) return fail("not a target");
    if (contains(ctx->targetStack, target)) return fail("the target is being drawn into already");
    target->originX = x;
    target->originY = y;
    target->boundFramebuffer = ctx->boundFramebuffer;
    /* Kivy blends alpha by adding it up, which is right over an opaque
       window and wrong in a picture that is itself laid over something:
       here alpha is covered like the colours are, so that the target ends
       up holding premultiplied colour with the coverage it has. */
    target->savedSourceAlpha = ctx->blendSourceAlpha;
    target->savedDestinationAlpha = ctx->blendDestinationAlpha;
    ctx->blendSourceAlpha = GL_ONE;
    ctx->blendDestinationAlpha = GL_ONE_MINUS_SRC_ALPHA;
    /* What clips the place the target is shown at does not clip the picture
       itself: it starts with no scissor. */
    target->savedScissorTest = ctx->scissorTest;
    for (int i = 0; i < 4; i++) target->savedScissorBox[i] = ctx->scissorBox[i];
    ctx->scissorTest = false;
    ctx->targetStack.push_back(target);
    return 1;
}

void targetEnd(vkgl_target *target) {
    Context *ctx = g_context;
    if (!ctx) return;
    auto begun = std::find(ctx->targetStack.begin(), ctx->targetStack.end(), target);
    if (begun == ctx->targetStack.end()) return;
    ctx->targetStack.erase(begun);
    ctx->blendSourceAlpha = target->savedSourceAlpha;
    ctx->blendDestinationAlpha = target->savedDestinationAlpha;
    ctx->scissorTest = target->savedScissorTest;
    for (int i = 0; i < 4; i++) ctx->scissorBox[i] = target->savedScissorBox[i];
}

int targetRead(vkgl_target *target, void *pixels) {
    Context *context = g_context;
    if (!context || !contains(context->directTargets, target)) return fail("not a target");
    if (!pixels) return fail("nowhere to read the target into");
    Context &ctx = *context;
    Image &image = *target->color;
    const VkDeviceSize byteCount = (VkDeviceSize)image.width * image.height * 4;
    ArenaSlot slot;
    if (!ctx.frame.arena.allocate(byteCount, 4, &slot)) return fail("out of memory to read the target");
    ctx.frame.endPass();
    const VkCommandBuffer cmd = ctx.frame.begin();
    ctx.frame.transition(image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL);
    VkBufferImageCopy region{};
    region.bufferOffset = slot.offset;
    region.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1};
    region.imageExtent = {(uint32_t)image.width, (uint32_t)image.height, 1};
    vkCmdCopyImageToBuffer(cmd, image.image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, slot.buffer, 1, &region);
    VkBufferMemoryBarrier barrier{};
    barrier.sType = VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER;
    barrier.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
    barrier.dstAccessMask = VK_ACCESS_HOST_READ_BIT;
    barrier.srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
    barrier.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
    barrier.buffer = slot.buffer;
    barrier.offset = slot.offset;
    barrier.size = byteCount;
    vkCmdPipelineBarrier(
        cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0, 0, nullptr, 1, &barrier, 0, nullptr);
    /* Waits; the arena is only rewound, so the copy is still there. */
    ctx.frame.submit();
    std::memcpy(pixels, slot.pointer, (size_t)byteCount);
    return 1;
}

int currentRect(int out[4]) {
    RenderTarget target;
    const bool there = g_context && g_context->currentTarget(&target);
    out[0] = there ? target.originX : 0;
    out[1] = there ? target.originY : 0;
    out[2] = there ? target.color->width : 0;
    out[3] = there ? target.color->height : 0;
    return there ? 1 : 0;
}

void currentViewport(int out[4]) {
    for (int index = 0; index < 4; index++) out[index] = g_context ? (int)g_context->viewport[index] : 0;
}

/* MARK: - What the library lends */

vkgl_program *blitProgram() {
    Context *ctx = g_context;
    if (!ctx) return fail("Vulkan is not initialized"), nullptr;
    if (ctx->blitProgram) return ctx->blitProgram;
    std::string error;
    std::vector<uint32_t> fragment;
    if (!assembleText(*ctx, kBlitFragment, sizeof(kBlitFragment) - 1, fragment, error)) return fail(error), nullptr;
    const vkgl_module module = {fragment.data(), fragment.size(), nullptr};
    ctx->blitProgram = programCreate(&module, 1);
    return ctx->blitProgram;
}

int blit(vkgl_target *image, const int rect[4], const float tint[4]) {
    Context *ctx = g_context;
    if (!ctx || !contains(ctx->directTargets, image)) return fail("blit: not a target");
    if (!rect) return fail("blit: nowhere to lay the target");
    vkgl_program *program = blitProgram();
    if (!program) return 0;
    RenderTarget target;
    if (!ctx->currentTarget(&target)) return fail("blit: there is nothing to draw into");
    /* The tint, then where the picture is read: as it is into a picture
       stored the same way, its rows turned over into one stored GL's way. */
    float constants[8] = {1, 1, 1, 1, 1, 1, 0, 0};
    for (int index = 0; tint && index < 4; index++) constants[index] = tint[index];
    if (!target.topDown) {
        constants[5] = -1;
        constants[7] = 1;
    }
    /* Its resources: the sampler "image", then the push constants. */
    vkgl_binding bindings[2]{};
    bindings[0].resource = 0;
    bindings[0].target = image;
    bindings[1].resource = 1;
    bindings[1].data = constants;
    bindings[1].size = sizeof(constants);
    vkgl_draw_call call{};
    call.program = program;
    call.bindings = bindings;
    call.binding_count = 2;
    call.count = 3;
    call.instances = 1;
    call.topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST;
    call.area = VKGL_AREA_RECT;
    for (int index = 0; index < 4; index++) call.rect[index] = rect[index];
    /* Premultiplied colour over what is there. */
    call.blend = 1;
    call.blend_factors[0] = call.blend_factors[3] = VK_BLEND_FACTOR_ONE;
    call.blend_factors[1] = call.blend_factors[4] = VK_BLEND_FACTOR_ONE_MINUS_SRC_ALPHA;
    call.blend_factors[2] = call.blend_factors[5] = VK_BLEND_OP_ADD;
    return drawInto(&call, true);
}

int copyTexture(vkgl_target *image, uint32_t texture, const float place[4]) {
    Context *ctx = g_context;
    if (!ctx || !contains(ctx->directTargets, image)) return fail("copy_texture: not a target");
    if (!place) return fail("copy_texture: nowhere to read the texture at");
    vkgl_program *program = blitProgram();
    if (!program) return 0;
    if (!targetBegin(image, 0, 0)) return 0;
    /* No tint, then where the texture is read. */
    const float constants[8] = {1, 1, 1, 1, place[0], place[1], place[2], place[3]};
    vkgl_binding bindings[2]{};
    bindings[0].resource = 0;
    bindings[0].texture = texture;
    bindings[1].resource = 1;
    bindings[1].data = constants;
    bindings[1].size = sizeof(constants);
    vkgl_draw_call call{};
    call.program = program;
    call.bindings = bindings;
    call.binding_count = 2;
    call.count = 3;
    call.instances = 1;
    call.topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST;
    call.area = VKGL_AREA_TARGET;
    /* Nothing is blended: every pixel of the target is written. */
    const int done = drawInto(&call, true);
    targetEnd(image);
    return done;
}

int assemble(const char *text, size_t length, uint32_t **words, size_t *wordCount) {
    Context *ctx = g_context;
    if (!ctx) return fail("Vulkan is not initialized");
    if (!text || !words || !wordCount) return fail("nothing to assemble");
    std::vector<uint32_t> out;
    std::string error;
    if (!assembleText(*ctx, text, length, out, error)) return fail(error);
    *words = new uint32_t[out.size()];
    std::memcpy(*words, out.data(), out.size() * sizeof(uint32_t));
    *wordCount = out.size();
    return 1;
}

void releaseWords(uint32_t *words) { delete[] words; }

const char *lastErrorText() { return lastError().c_str(); }

const vkgl_direct_api kApi = {
    lastErrorText,
    programCreate,
    programDestroy,
    programIsCompute,
    programIsFullscreen,
    programLocalSize,
    programResourceCount,
    programResource,
    programMemberCount,
    programMember,
    draw,
    dispatch,
    targetCreate,
    targetDestroy,
    targetSize,
    targetClear,
    targetBegin,
    targetEnd,
    targetRead,
    currentRect,
    currentViewport,
    blit,
    copyTexture,
    assemble,
    releaseWords,
};

}  // namespace

namespace vkgl {

bool directTarget(Context &ctx, RenderTarget *out) {
    if (ctx.targetStack.empty()) return false;
    const vkgl_target *target = ctx.targetStack.back();
    /* GL binding a framebuffer of its own since (a Kivy Fbo among what is
       drawn into the target) draws into that one, until it is unbound. */
    if (target->boundFramebuffer != ctx.boundFramebuffer) return false;
    fillRenderTarget(*target, out);
    return true;
}

void directDestroyAll(Context &ctx) {
    ctx.targetStack.clear();
    while (!ctx.directTargets.empty()) {
        vkgl_target *target = ctx.directTargets.back();
        ctx.directTargets.pop_back();
        releaseTarget(ctx, target);
    }
    while (!ctx.directPrograms.empty()) {
        vkgl_program *program = ctx.directPrograms.back();
        ctx.directPrograms.pop_back();
        destroyProgramObjects(ctx, *program);
        delete program;
    }
    ctx.blitProgram = nullptr;
}

}  // namespace vkgl

extern "C" const void *vkgl_direct_table(void) { return &kApi; }
