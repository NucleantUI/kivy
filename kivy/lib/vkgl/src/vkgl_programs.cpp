/*
 * vkgl_programs.cpp - shaders and programs.
 *
 * glCompileShader checks a stage on its own; glLinkProgram translates both
 * stages against one set of locations (vkgl_glsl.cpp), compiles them to
 * SPIR-V with shaderc, and lays out the uniform block glUniform* writes into.
 */

#include "vkgl_internal.h"

#include <algorithm>
#include <set>

#include <shaderc/shaderc.h>

namespace vkgl {

/* MARK: - Shaders */

GLuint Context::createShader(GLenum type) {
    GLSLStage stage;
    switch (type) {
    case GL_VERTEX_SHADER: stage = GLSLStage::Vertex; break;
    case GL_FRAGMENT_SHADER: stage = GLSLStage::Fragment; break;
    default:
        setError(GL_INVALID_ENUM);
        return 0;
    }
    const GLuint name = nextName++;
    Shader *shader = new Shader();
    shader->stage = stage;
    shaders[name].reset(shader);
    return name;
}

void Context::shaderSource(GLuint name, GLsizei count, const GLchar *const *strings, const GLint *lengths) {
    auto found = shaders.find(name);
    if (found == shaders.end() || count < 0) return setError(GL_INVALID_VALUE);
    std::string source;
    for (GLsizei index = 0; index < count; index++) {
        const GLchar *string = strings ? strings[index] : nullptr;
        if (!string) continue;
        if (lengths && lengths[index] >= 0) {
            source.append(string, (size_t)lengths[index]);
        } else {
            source.append(string);
        }
    }
    found->second->source = source;
}

void Context::compileShader(GLuint name) {
    auto found = shaders.find(name);
    if (found == shaders.end()) return setError(GL_INVALID_VALUE);
    Shader &shader = *found->second;
    shader.compiled = false;
    shader.hasParsed = false;
    GLSLShaderSource parsed;
    std::string message;
    if (!parsed.parse(shader.source, message)) {
        shader.infoLog = "ERROR: " + message;
        return;
    }
    const std::string glsl = glslTranslate(GLSLInterface::single(parsed), parsed, shader.stage);
    std::vector<uint32_t> spirv;
    if (compileSPIRV(glsl, shader.stage, spirv)) {
        shader.parsed = parsed;
        shader.hasParsed = true;
        shader.compiled = true;
        shader.infoLog.clear();
    } else {
        shader.infoLog = shaderError.empty() ? "compilation failed" : shaderError;
    }
}

bool Context::compileSPIRV(const std::string &glsl, GLSLStage stage, std::vector<uint32_t> &out) {
    /* By the whole text: the same shader is compiled once however many
       programs and widgets use it. */
    const std::string key = (stage == GLSLStage::Vertex ? "v" : "f") + glsl;
    auto cached = spirvCache.find(key);
    if (cached != spirvCache.end()) {
        out = cached->second;
        return true;
    }

    shaderc_compile_options_t options = shaderc_compile_options_initialize();
    shaderc_compile_options_set_target_env(options, shaderc_target_env_vulkan, shaderc_env_version_vulkan_1_2);
    shaderc_compile_options_set_target_spirv(options, shaderc_spirv_version_1_5);
    shaderc_compile_options_set_optimization_level(options, shaderc_optimization_level_performance);
    shaderc_compilation_result_t result = shaderc_compile_into_spv(
        (shaderc_compiler_t)shaderCompiler, glsl.c_str(), glsl.size(),
        stage == GLSLStage::Vertex ? shaderc_vertex_shader : shaderc_fragment_shader,
        stage == GLSLStage::Vertex ? "kivy.vert" : "kivy.frag", "main", options);
    shaderc_compile_options_release(options);

    bool ok = false;
    if (shaderc_result_get_compilation_status(result) != shaderc_compilation_status_success) {
        const char *message = shaderc_result_get_error_message(result);
        shaderError = message ? message : "unknown error";
    } else {
        const size_t length = shaderc_result_get_length(result);
        const char *bytes = shaderc_result_get_bytes(result);
        if (length > 0 && bytes) {
            out.resize(length / sizeof(uint32_t));
            std::memcpy(out.data(), bytes, out.size() * sizeof(uint32_t));
            spirvCache[key] = out;
            shaderError.clear();
            ok = true;
        } else {
            shaderError = "the compiler produced nothing";
        }
    }
    shaderc_result_release(result);
    return ok;
}

bool Context::shaderIsAttached(GLuint shader) {
    for (const auto &entry : programs) {
        const std::vector<GLuint> &attached = entry.second->shaders;
        if (std::find(attached.begin(), attached.end(), shader) != attached.end()) return true;
    }
    return false;
}

void Context::deleteShader(GLuint name) {
    if (name == 0) return;
    auto found = shaders.find(name);
    if (found == shaders.end()) return setError(GL_INVALID_VALUE);
    if (shaderIsAttached(name)) {
        found->second->deletePending = true;
    } else {
        shaders.erase(found);
    }
}

bool Context::getShader(GLuint name, GLenum pname, GLint *out) {
    auto found = shaders.find(name);
    if (found == shaders.end()) {
        setError(GL_INVALID_VALUE);
        return false;
    }
    const Shader &shader = *found->second;
    switch (pname) {
    case GL_SHADER_TYPE: *out = shader.stage == GLSLStage::Vertex ? GL_VERTEX_SHADER : GL_FRAGMENT_SHADER; return true;
    case GL_COMPILE_STATUS: *out = shader.compiled; return true;
    case GL_DELETE_STATUS: *out = shader.deletePending; return true;
    case GL_INFO_LOG_LENGTH: *out = shader.infoLog.empty() ? 0 : (GLint)shader.infoLog.size() + 1; return true;
    case GL_SHADER_SOURCE_LENGTH: *out = shader.source.empty() ? 0 : (GLint)shader.source.size() + 1; return true;
    default:
        setError(GL_INVALID_ENUM);
        return false;
    }
}

/* MARK: - Programs */

GLuint Context::createProgram() {
    const GLuint name = nextName++;
    programs[name].reset(new Program());
    return name;
}

void Context::attachShader(GLuint programName, GLuint shaderName) {
    auto found = programs.find(programName);
    if (found == programs.end() || shaders.find(shaderName) == shaders.end()) return setError(GL_INVALID_VALUE);
    std::vector<GLuint> &attached = found->second->shaders;
    if (std::find(attached.begin(), attached.end(), shaderName) != attached.end()) {
        return setError(GL_INVALID_OPERATION);
    }
    attached.push_back(shaderName);
}

void Context::detachShader(GLuint programName, GLuint shaderName) {
    auto found = programs.find(programName);
    if (found == programs.end()) return setError(GL_INVALID_VALUE);
    std::vector<GLuint> &attached = found->second->shaders;
    auto position = std::find(attached.begin(), attached.end(), shaderName);
    if (position == attached.end()) return setError(GL_INVALID_OPERATION);
    attached.erase(position);
    auto shader = shaders.find(shaderName);
    if (shader != shaders.end() && shader->second->deletePending && !shaderIsAttached(shaderName)) {
        shaders.erase(shader);
    }
}

void Context::bindAttribLocation(GLuint programName, GLuint index, const char *name) {
    auto found = programs.find(programName);
    if (found == programs.end() || index >= (GLuint)kMaxVertexAttributes) return setError(GL_INVALID_VALUE);
    found->second->boundAttributes[name ? name : ""] = (int)index;
}

static VkShaderModule makeModule(VkDevice device, const std::vector<uint32_t> &spirv) {
    VkShaderModuleCreateInfo info{};
    info.sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO;
    info.codeSize = spirv.size() * sizeof(uint32_t);
    info.pCode = spirv.data();
    VkShaderModule module = VK_NULL_HANDLE;
    if (vkCreateShaderModule(device, &info, nullptr, &module) != VK_SUCCESS) return VK_NULL_HANDLE;
    return module;
}

void Context::linkProgram(GLuint name) {
    auto found = programs.find(name);
    if (found == programs.end()) return setError(GL_INVALID_VALUE);
    Program &program = *found->second;
    program.linked = false;

    const GLSLShaderSource *vertex = nullptr;
    const GLSLShaderSource *fragment = nullptr;
    for (GLuint shaderName : program.shaders) {
        auto shader = shaders.find(shaderName);
        if (shader == shaders.end() || !shader->second->hasParsed) continue;
        if (shader->second->stage == GLSLStage::Vertex && !vertex) vertex = &shader->second->parsed;
        if (shader->second->stage == GLSLStage::Fragment && !fragment) fragment = &shader->second->parsed;
    }
    if (!vertex || !fragment) {
        program.infoLog = "a compiled vertex and fragment shader must be attached";
        return;
    }

    /* Attribute locations: glBindAttribLocation's first, then the lowest
       free ones, in declaration order. */
    const std::vector<GLSLVariable> attributes = vertex->variables(GLSLStorage::Attribute);
    std::map<std::string, int> locations;
    std::set<int> used;
    for (const GLSLVariable &attribute : attributes) {
        auto bound = program.boundAttributes.find(attribute.name);
        if (bound == program.boundAttributes.end()) continue;
        locations[attribute.name] = bound->second;
        for (int i = 0; i < attribute.locations(); i++) used.insert(bound->second + i);
    }
    for (const GLSLVariable &attribute : attributes) {
        if (locations.count(attribute.name)) continue;
        const int size = attribute.locations();
        int start = 0;
        for (;;) {
            bool taken = false;
            for (int i = 0; i < size; i++) taken = taken || used.count(start + i) > 0;
            if (!taken) break;
            start++;
        }
        locations[attribute.name] = start;
        for (int i = 0; i < size; i++) used.insert(start + i);
    }
    if (!used.empty() && *used.rbegin() >= kMaxVertexAttributes) {
        program.infoLog = "too many vertex attributes";
        return;
    }

    const GLSLInterface interface = GLSLInterface::program({vertex, fragment}, locations);
    std::vector<uint32_t> vertexSPIRV, fragmentSPIRV;
    const std::string vertexSource = glslTranslate(interface, *vertex, GLSLStage::Vertex);
    if (!compileSPIRV(vertexSource, GLSLStage::Vertex, vertexSPIRV)) {
        program.infoLog = shaderError.empty() ? "vertex shader failed to link" : shaderError;
        return;
    }
    if (!compileSPIRV(glslTranslate(interface, *fragment, GLSLStage::Fragment), GLSLStage::Fragment, fragmentSPIRV)) {
        program.infoLog = shaderError.empty() ? "fragment shader failed to link" : shaderError;
        return;
    }

    destroyPipelineObjects(program);
    program.vertexSource = vertexSource;
    program.vertexModule = makeModule(device.device, vertexSPIRV);
    program.fragmentModule = makeModule(device.device, fragmentSPIRV);
    if (program.vertexModule == VK_NULL_HANDLE || program.fragmentModule == VK_NULL_HANDLE) {
        program.infoLog = "could not create shader modules";
        return;
    }

    /* Uniforms: the block's in its order, then the samplers. */
    const GLSLBlockLayout layout(interface.blockUniforms);
    program.uniforms.clear();
    program.locations.clear();
    program.samplerUnits.clear();
    for (const GLSLBlockLayout::Member &member : layout.members) {
        program.uniforms.push_back({member.variable, (int)program.locations.size(), member.offset, member.stride, -1});
        for (int element = 0; element < member.variable.count(); element++) {
            program.locations.push_back({(int)program.uniforms.size() - 1, element});
        }
    }
    std::set<std::string> seen;
    for (const GLSLShaderSource *stage : {vertex, fragment}) {
        for (const GLSLVariable &variable : stage->variables(GLSLStorage::Uniform)) {
            if (!glslInfo(variable.type).isSampler || !seen.insert(variable.name).second) continue;
            const int binding = interface.samplerBindings.at(variable.name);
            program.uniforms.push_back({variable, (int)program.locations.size(), -1, 0, binding});
            for (int element = 0; element < variable.count(); element++) {
                program.locations.push_back({(int)program.uniforms.size() - 1, element});
            }
            program.samplerUnits[binding] = std::vector<int>((size_t)variable.count(), 0);
        }
    }
    program.blockSize = interface.blockUniforms.empty() ? 0 : layout.size;
    program.blockData.assign((size_t)program.blockSize, 0);
    program.attributes.clear();
    for (const GLSLVariable &attribute : attributes) {
        program.attributes.push_back({attribute, locations[attribute.name]});
    }

    if (!makeLayouts(program)) {
        program.infoLog = "could not create the pipeline layout";
        return;
    }
    program.linked = true;
    program.infoLog.clear();
}

/* Binding 0 the uniform block (when there is one), then one combined image
   sampler binding per sampler uniform. */
bool Context::makeLayouts(Program &program) {
    const VkShaderStageFlags stages = VK_SHADER_STAGE_VERTEX_BIT | VK_SHADER_STAGE_FRAGMENT_BIT;
    std::vector<VkDescriptorSetLayoutBinding> bindings;
    if (program.blockSize > 0) {
        bindings.push_back({0, VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER, 1, stages, nullptr});
    }
    for (const Program::Uniform &uniform : program.uniforms) {
        if (uniform.binding < 0) continue;
        bindings.push_back(
            {(uint32_t)uniform.binding, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER,
             (uint32_t)uniform.variable.count(), stages, nullptr});
    }
    VkDescriptorSetLayoutCreateInfo setInfo{};
    setInfo.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO;
    setInfo.bindingCount = (uint32_t)bindings.size();
    setInfo.pBindings = bindings.data();
    if (vkCreateDescriptorSetLayout(device.device, &setInfo, nullptr, &program.setLayout) != VK_SUCCESS) {
        program.setLayout = VK_NULL_HANDLE;
        return false;
    }
    VkPipelineLayoutCreateInfo layoutInfo{};
    layoutInfo.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO;
    layoutInfo.setLayoutCount = 1;
    layoutInfo.pSetLayouts = &program.setLayout;
    if (vkCreatePipelineLayout(device.device, &layoutInfo, nullptr, &program.pipelineLayout) != VK_SUCCESS) {
        program.pipelineLayout = VK_NULL_HANDLE;
        return false;
    }
    return true;
}

/* The vertex stage with clip space's y the other way: what draws the program
   into a picture whose first row is its top one (a target of
   vkgl_direct.cpp), where everything else here has it at the bottom. Made
   when the program is first drawn into one. */
VkShaderModule Context::turnedVertexModule(Program &program) {
    if (program.vertexModuleTurned != VK_NULL_HANDLE) return program.vertexModuleTurned;
    /* The text ends with the main() glslTranslate() writes: its last line
       becomes the turn. */
    std::string source = program.vertexSource;
    const size_t end = source.rfind('}');
    if (end == std::string::npos) return VK_NULL_HANDLE;
    source.insert(end, "    gl_Position.y = -gl_Position.y;\n");
    std::vector<uint32_t> spirv;
    if (!compileSPIRV(source, GLSLStage::Vertex, spirv)) return VK_NULL_HANDLE;
    program.vertexModuleTurned = makeModule(device.device, spirv);
    return program.vertexModuleTurned;
}

/* The program's modules, layouts and pipelines, once no recorded work can
   still use them. */
void Context::destroyPipelineObjects(Program &program) {
    const VkDevice owner = device.device;
    std::vector<VkPipeline> pipelines;
    for (const auto &entry : program.pipelines) pipelines.push_back(entry.second);
    program.pipelines.clear();
    const VkShaderModule vertex = program.vertexModule, fragment = program.fragmentModule;
    const VkShaderModule turned = program.vertexModuleTurned;
    program.vertexModuleTurned = VK_NULL_HANDLE;
    const VkDescriptorSetLayout setLayout = program.setLayout;
    const VkPipelineLayout pipelineLayout = program.pipelineLayout;
    program.vertexModule = VK_NULL_HANDLE;
    program.fragmentModule = VK_NULL_HANDLE;
    program.setLayout = VK_NULL_HANDLE;
    program.pipelineLayout = VK_NULL_HANDLE;
    if (pipelines.empty() && vertex == VK_NULL_HANDLE && fragment == VK_NULL_HANDLE && turned == VK_NULL_HANDLE &&
        setLayout == VK_NULL_HANDLE && pipelineLayout == VK_NULL_HANDLE) {
        return;
    }
    frame.retire([owner, pipelines, vertex, fragment, turned, setLayout, pipelineLayout] {
        for (VkPipeline pipeline : pipelines) vkDestroyPipeline(owner, pipeline, nullptr);
        if (vertex != VK_NULL_HANDLE) vkDestroyShaderModule(owner, vertex, nullptr);
        if (turned != VK_NULL_HANDLE) vkDestroyShaderModule(owner, turned, nullptr);
        if (fragment != VK_NULL_HANDLE) vkDestroyShaderModule(owner, fragment, nullptr);
        if (setLayout != VK_NULL_HANDLE) vkDestroyDescriptorSetLayout(owner, setLayout, nullptr);
        if (pipelineLayout != VK_NULL_HANDLE) vkDestroyPipelineLayout(owner, pipelineLayout, nullptr);
    });
}

void Context::useProgram(GLuint name) {
    if (name != 0) {
        auto found = programs.find(name);
        if (found == programs.end()) return setError(GL_INVALID_VALUE);
        if (!found->second->linked) return setError(GL_INVALID_OPERATION);
    }
    auto previous = programs.find(currentProgram);
    const GLuint previousName = currentProgram;
    currentProgram = name;
    if (previous != programs.end() && previous->second->deletePending && previousName != name) {
        removeProgram(previousName);
    }
}

void Context::deleteProgram(GLuint name) {
    if (name == 0) return;
    auto found = programs.find(name);
    if (found == programs.end()) return setError(GL_INVALID_VALUE);
    if (currentProgram == name) {
        found->second->deletePending = true;
    } else {
        removeProgram(name);
    }
}

void Context::removeProgram(GLuint name) {
    auto found = programs.find(name);
    if (found == programs.end()) return;
    std::unique_ptr<Program> program = std::move(found->second);
    programs.erase(found);
    destroyPipelineObjects(*program);
    for (GLuint shaderName : program->shaders) {
        auto shader = shaders.find(shaderName);
        if (shader != shaders.end() && shader->second->deletePending && !shaderIsAttached(shaderName)) {
            shaders.erase(shader);
        }
    }
}

std::string Context::activeName(const GLSLVariable &variable) {
    /* GL's name for an active uniform: an array's is `name[0]`. */
    return variable.arraySize < 0 ? variable.name : variable.name + "[0]";
}

bool Context::getProgram(GLuint name, GLenum pname, GLint *out) {
    auto found = programs.find(name);
    if (found == programs.end()) {
        setError(GL_INVALID_VALUE);
        return false;
    }
    const Program &program = *found->second;
    switch (pname) {
    case GL_LINK_STATUS:
    case GL_VALIDATE_STATUS: *out = program.linked; return true;
    case GL_DELETE_STATUS: *out = program.deletePending; return true;
    case GL_INFO_LOG_LENGTH: *out = program.infoLog.empty() ? 0 : (GLint)program.infoLog.size() + 1; return true;
    case GL_ATTACHED_SHADERS: *out = (GLint)program.shaders.size(); return true;
    case GL_ACTIVE_ATTRIBUTES: *out = (GLint)program.attributes.size(); return true;
    case GL_ACTIVE_ATTRIBUTE_MAX_LENGTH: {
        size_t longest = 0;
        for (const auto &attribute : program.attributes) longest = std::max(longest, attribute.variable.name.size() + 1);
        *out = (GLint)longest;
        return true;
    }
    case GL_ACTIVE_UNIFORMS: *out = (GLint)program.uniforms.size(); return true;
    case GL_ACTIVE_UNIFORM_MAX_LENGTH: {
        size_t longest = 0;
        for (const auto &uniform : program.uniforms) longest = std::max(longest, activeName(uniform.variable).size() + 1);
        *out = (GLint)longest;
        return true;
    }
    default:
        setError(GL_INVALID_ENUM);
        return false;
    }
}

GLint Context::getAttribLocation(GLuint programName, const char *name) {
    auto found = programs.find(programName);
    if (found == programs.end()) {
        setError(GL_INVALID_VALUE);
        return -1;
    }
    if (!found->second->linked) {
        setError(GL_INVALID_OPERATION);
        return -1;
    }
    for (const Program::Attribute &attribute : found->second->attributes) {
        if (attribute.variable.name == name) return attribute.location;
    }
    return -1;
}

GLint Context::getUniformLocation(GLuint programName, const char *cname) {
    auto found = programs.find(programName);
    if (found == programs.end()) {
        setError(GL_INVALID_VALUE);
        return -1;
    }
    if (!found->second->linked) {
        setError(GL_INVALID_OPERATION);
        return -1;
    }
    const std::string name = cname ? cname : "";
    std::string base = name;
    int element = 0;
    bool indexed = false;
    const size_t open = name.rfind('[');
    if (!name.empty() && name.back() == ']' && open != std::string::npos) {
        base = name.substr(0, open);
        const std::string digits = name.substr(open + 1, name.size() - open - 2);
        if (digits.empty() || !std::all_of(digits.begin(), digits.end(), [](char c) { return c >= '0' && c <= '9'; })) {
            return -1;
        }
        element = std::atoi(digits.c_str());
        indexed = true;
    }
    for (const Program::Uniform &uniform : found->second->uniforms) {
        if (uniform.variable.name != base) continue;
        if (indexed && uniform.variable.arraySize < 0 && element != 0) return -1;
        if (element >= uniform.variable.count()) return -1;
        return uniform.location + element;
    }
    return -1;
}

/* MARK: - Uniform values */

void Context::setUniform(GLint location, GLsizei count, int components, const GLfloat *floats, const GLint *ints) {
    if (location == -1) return;
    auto found = programs.find(currentProgram);
    if (found == programs.end() || !found->second->linked) return setError(GL_INVALID_OPERATION);
    Program &program = *found->second;
    if (location < 0 || (size_t)location >= program.locations.size() || count < 0) {
        return setError(GL_INVALID_OPERATION);
    }
    const int element = program.locations[location].second;
    const Program::Uniform &uniform = program.uniforms[program.locations[location].first];
    const GLSLTypeInfo &type = glslInfo(uniform.variable.type);
    if (type.columns != 1 || type.components != components) return setError(GL_INVALID_OPERATION);
    if (count != 1 && uniform.variable.arraySize < 0) return setError(GL_INVALID_OPERATION);
    const int elements = std::min((int)count, uniform.variable.count() - element);

    if (uniform.binding >= 0) {
        if (!ints) return setError(GL_INVALID_OPERATION);
        std::vector<int> &units = program.samplerUnits[uniform.binding];
        for (int index = 0; index < elements; index++) units[element + index] = ints[index];
        return;
    }
    if (uniform.offset < 0) return;
    uint8_t *block = program.blockData.data();
    for (int index = 0; index < elements; index++) {
        const int base = uniform.offset + (element + index) * uniform.stride;
        for (int component = 0; component < components; component++) {
            const int value = index * components + component;
            uint8_t *at = block + base + component * 4;
            if (type.isBool) {
                const uint32_t on = floats ? (floats[value] != 0) : (ints[value] != 0);
                std::memcpy(at, &on, 4);
            } else if (type.isInteger) {
                const int32_t v = ints ? ints[value] : (int32_t)floats[value];
                std::memcpy(at, &v, 4);
            } else {
                const float v = floats ? floats[value] : (float)ints[value];
                std::memcpy(at, &v, 4);
            }
        }
    }
}

void Context::setUniformMatrix(GLint location, GLsizei count, int size, bool transpose, const GLfloat *values) {
    if (location == -1) return;
    auto found = programs.find(currentProgram);
    if (found == programs.end() || !found->second->linked) return setError(GL_INVALID_OPERATION);
    Program &program = *found->second;
    if (location < 0 || (size_t)location >= program.locations.size() || count < 0 || !values) {
        return setError(GL_INVALID_OPERATION);
    }
    if (transpose) return setError(GL_INVALID_VALUE);
    const int element = program.locations[location].second;
    const Program::Uniform &uniform = program.uniforms[program.locations[location].first];
    if (glslInfo(uniform.variable.type).columns != size || uniform.offset < 0) return setError(GL_INVALID_OPERATION);
    const int elements = std::min((int)count, uniform.variable.count() - element);
    uint8_t *block = program.blockData.data();
    for (int index = 0; index < elements; index++) {
        const int base = uniform.offset + (element + index) * uniform.stride;
        for (int column = 0; column < size; column++) {
            /* A column is a vector, 16 bytes apart in std140. */
            std::memcpy(
                block + base + column * 16, values + index * size * size + column * size, (size_t)size * 4);
        }
    }
}

int Context::getUniform(GLuint programName, GLint location, GLfloat *out) {
    auto found = programs.find(programName);
    if (found == programs.end() || !found->second->linked || location < 0 ||
        (size_t)location >= found->second->locations.size()) {
        setError(GL_INVALID_OPERATION);
        return 0;
    }
    Program &program = *found->second;
    const int element = program.locations[location].second;
    const Program::Uniform &uniform = program.uniforms[program.locations[location].first];
    if (uniform.binding >= 0) {
        out[0] = (GLfloat)program.samplerUnits[uniform.binding][element];
        return 1;
    }
    if (uniform.offset < 0) return 0;
    const GLSLTypeInfo &type = glslInfo(uniform.variable.type);
    const int base = uniform.offset + element * uniform.stride;
    const uint8_t *block = program.blockData.data();
    int count = 0;
    for (int column = 0; column < type.columns; column++) {
        for (int row = 0; row < type.components; row++) {
            const uint8_t *at = block + base + column * 16 + row * 4;
            if (type.isBool) {
                uint32_t v;
                std::memcpy(&v, at, 4);
                out[count++] = (GLfloat)v;
            } else if (type.isInteger) {
                int32_t v;
                std::memcpy(&v, at, 4);
                out[count++] = (GLfloat)v;
            } else {
                float v;
                std::memcpy(&v, at, 4);
                out[count++] = v;
            }
        }
    }
    return count;
}

}  // namespace vkgl
