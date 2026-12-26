/*
 * vkgl_context.cpp - the GL context: object names, bindings, buffers,
 * fixed-function state and the queries about them.
 *
 * Buffers stay on the CPU. Kivy rewrites its vertex buffers constantly and
 * draws small batches, so a buffer's bytes are streamed into the frame's
 * arena when a draw uses them (once per frame per version of the buffer).
 */

#include "vkgl_internal.h"

#include <shaderc/shaderc.h>

namespace vkgl {

Context *g_context = nullptr;

bool Context::create(const std::string &driver, std::string &message) {
    if (!device.create(driver, message)) return false;
    if (!frame.create(device, message)) return false;
    shaderCompiler = shaderc_compiler_initialize();
    if (!shaderCompiler) {
        message = "shaderc_compiler_initialize failed";
        return false;
    }
    return true;
}

void Context::destroy() {
    if (device.device == VK_NULL_HANDLE) {
        device.destroy();
        return;
    }
    frame.submit();
    vkDeviceWaitIdle(device.device);

    directDestroyAll(*this);
    while (!surfaces.empty()) destroySurface(surfaces.back());
    for (auto &entry : programs) destroyPipelineObjects(*entry.second);
    programs.clear();
    shaders.clear();
    for (auto &entry : textures) {
        if (entry.second->image) entry.second->image->destroy(device);
    }
    textures.clear();
    for (auto &entry : renderbuffers) {
        if (entry.second->image) entry.second->image->destroy(device);
    }
    renderbuffers.clear();
    for (auto &entry : framebuffers) {
        if (entry.second->vkFramebuffer != VK_NULL_HANDLE) {
            vkDestroyFramebuffer(device.device, entry.second->vkFramebuffer, nullptr);
        }
    }
    framebuffers.clear();
    buffers.clear();
    if (blankImage) blankImage->destroy(device);
    blankImage = nullptr;
    for (auto &entry : samplers) vkDestroySampler(device.device, entry.second, nullptr);
    samplers.clear();
    if (shaderCompiler) shaderc_compiler_release((shaderc_compiler_t)shaderCompiler);
    shaderCompiler = nullptr;

    frame.destroy();
    device.destroy();
}

void Context::retireImage(Image *image) {
    if (!image) return;
    const Device *owner = &device;
    frame.retire([image, owner] { image->destroy(*owner); });
}

/* MARK: - Names */

/* kind: 0 buffer, 1 texture, 2 framebuffer, 3 renderbuffer. */
void Context::generate(GLsizei count, GLuint *out, int kind) {
    if (!out || count <= 0) return;
    for (GLsizei index = 0; index < count; index++) {
        const GLuint name = nextName++;
        switch (kind) {
        case 0: buffers[name].reset(new Buffer()); break;
        case 1: textures[name].reset(new Texture()); break;
        case 2: framebuffers[name].reset(new Framebuffer()); break;
        default: renderbuffers[name].reset(new Renderbuffer()); break;
        }
        out[index] = name;
    }
}

void Context::deleteBuffers(GLsizei n, const GLuint *names) {
    if (!names || n <= 0) return;
    for (GLsizei index = 0; index < n; index++) {
        const GLuint name = names[index];
        if (name == 0) continue;
        buffers.erase(name);
        if (arrayBuffer == name) arrayBuffer = 0;
        if (elementArrayBuffer == name) elementArrayBuffer = 0;
        for (VertexAttribute &attribute : vertexAttributes) {
            if (attribute.buffer == name) attribute.buffer = 0;
        }
    }
}

void Context::deleteTextures(GLsizei n, const GLuint *names) {
    if (!names || n <= 0) return;
    for (GLsizei index = 0; index < n; index++) {
        const GLuint name = names[index];
        if (name == 0) continue;
        auto found = textures.find(name);
        if (found != textures.end()) {
            retireImage(found->second->image);
            textures.erase(found);
        }
        for (GLuint &unit : textureUnits) {
            if (unit == name) unit = 0;
        }
    }
}

void Context::deleteRenderbuffers(GLsizei n, const GLuint *names) {
    if (!names || n <= 0) return;
    for (GLsizei index = 0; index < n; index++) {
        const GLuint name = names[index];
        if (name == 0) continue;
        auto found = renderbuffers.find(name);
        if (found != renderbuffers.end()) {
            retireImage(found->second->image);
            renderbuffers.erase(found);
        }
        if (boundRenderbuffer == name) boundRenderbuffer = 0;
    }
}

void Context::deleteFramebuffers(GLsizei n, const GLuint *names) {
    if (!names || n <= 0) return;
    for (GLsizei index = 0; index < n; index++) {
        const GLuint name = names[index];
        if (name == 0) continue;
        auto found = framebuffers.find(name);
        if (found != framebuffers.end()) {
            const VkFramebuffer vk = found->second->vkFramebuffer;
            if (vk != VK_NULL_HANDLE) {
                const VkDevice owner = device.device;
                /* The pass into it, if it is the open one, ends first. */
                if (frame.passFramebuffer == vk) frame.endPass();
                frame.retire([owner, vk] { vkDestroyFramebuffer(owner, vk, nullptr); });
            }
            framebuffers.erase(found);
        }
        if (boundFramebuffer == name) bindFramebuffer(GL_FRAMEBUFFER, 0);
    }
}

/* MARK: - Binding */

void Context::bindBuffer(GLenum target, GLuint name) {
    if (target != GL_ARRAY_BUFFER && target != GL_ELEMENT_ARRAY_BUFFER) return setError(GL_INVALID_ENUM);
    if (name != 0 && buffers.find(name) == buffers.end()) buffers[name].reset(new Buffer());
    if (target == GL_ARRAY_BUFFER) {
        arrayBuffer = name;
    } else {
        elementArrayBuffer = name;
    }
}

void Context::bindTexture(GLenum target, GLuint name) {
    if (target != GL_TEXTURE_2D) return setError(GL_INVALID_ENUM);
    if (name != 0 && textures.find(name) == textures.end()) textures[name].reset(new Texture());
    textureUnits[activeTexture] = name;
}

void Context::bindFramebuffer(GLenum target, GLuint name) {
    if (target != GL_FRAMEBUFFER) return setError(GL_INVALID_ENUM);
    if (name != 0 && framebuffers.find(name) == framebuffers.end()) framebuffers[name].reset(new Framebuffer());
    boundFramebuffer = name;
}

void Context::bindRenderbuffer(GLenum target, GLuint name) {
    if (target != GL_RENDERBUFFER) return setError(GL_INVALID_ENUM);
    if (name != 0 && renderbuffers.find(name) == renderbuffers.end()) renderbuffers[name].reset(new Renderbuffer());
    boundRenderbuffer = name;
}

Texture *Context::boundTexture() {
    auto found = textures.find(textureUnits[activeTexture]);
    return found == textures.end() ? nullptr : found->second.get();
}

/* MARK: - Buffers */

Buffer *Context::bufferFor(GLenum target) {
    GLuint name;
    switch (target) {
    case GL_ARRAY_BUFFER: name = arrayBuffer; break;
    case GL_ELEMENT_ARRAY_BUFFER: name = elementArrayBuffer; break;
    default:
        setError(GL_INVALID_ENUM);
        return nullptr;
    }
    auto found = buffers.find(name);
    if (found == buffers.end()) {
        setError(GL_INVALID_OPERATION);
        return nullptr;
    }
    return found->second.get();
}

void Context::bufferData(GLenum target, GLsizeiptr size, const void *data, GLenum usage) {
    Buffer *buffer = bufferFor(target);
    if (!buffer) return;
    if (size < 0) return setError(GL_INVALID_VALUE);
    if (data) {
        const uint8_t *bytes = (const uint8_t *)data;
        buffer->data.assign(bytes, bytes + size);
    } else {
        buffer->data.assign((size_t)size, 0);
    }
    buffer->usage = usage;
    buffer->version = makeSerial();
}

void Context::bufferSubData(GLenum target, GLintptr offset, GLsizeiptr size, const void *data) {
    Buffer *buffer = bufferFor(target);
    if (!buffer) return;
    if (offset < 0 || size < 0 || (size_t)offset + (size_t)size > buffer->data.size()) {
        return setError(GL_INVALID_VALUE);
    }
    if (!data || size == 0) return;
    std::memcpy(buffer->data.data() + offset, data, (size_t)size);
    buffer->version = makeSerial();
}

/* MARK: - Vertex attributes */

void Context::vertexAttribPointer(
    GLuint index, GLint size, GLenum type, GLboolean normalized, GLsizei stride, const void *pointer) {
    if (index >= (GLuint)kMaxVertexAttributes || size < 1 || size > 4 || stride < 0) {
        return setError(GL_INVALID_VALUE);
    }
    VertexAttribute &attribute = vertexAttributes[index];
    attribute.size = size;
    attribute.type = type;
    attribute.normalized = normalized != 0;
    attribute.stride = stride;
    attribute.offset = (size_t)pointer;
    attribute.buffer = arrayBuffer;
}

/* MARK: - Capabilities */

void Context::setCapability(GLenum cap, bool on) {
    switch (cap) {
    case GL_BLEND: blend = on; break;
    case GL_SCISSOR_TEST: scissorTest = on; break;
    case GL_DEPTH_TEST: depthTest = on; break;
    case GL_STENCIL_TEST: stencilTest = on; break;
    case GL_CULL_FACE: cullFace = on; break;
    case GL_DITHER: dither = on; break;
    case GL_POLYGON_OFFSET_FILL: polygonOffsetFill = on; break;
    case GL_SAMPLE_ALPHA_TO_COVERAGE:
    case GL_SAMPLE_COVERAGE: break;
    default: setError(GL_INVALID_ENUM); break;
    }
}

GLboolean Context::isEnabled(GLenum cap) {
    switch (cap) {
    case GL_BLEND: return blend;
    case GL_SCISSOR_TEST: return scissorTest;
    case GL_DEPTH_TEST: return depthTest;
    case GL_STENCIL_TEST: return stencilTest;
    case GL_CULL_FACE: return cullFace;
    case GL_DITHER: return dither;
    case GL_POLYGON_OFFSET_FILL: return polygonOffsetFill;
    default:
        setError(GL_INVALID_ENUM);
        return 0;
    }
}

void Context::pixelStore(GLenum pname, GLint value) {
    const bool alignment = value == 1 || value == 2 || value == 4 || value == 8;
    switch (pname) {
    case GL_UNPACK_ALIGNMENT:
        if (!alignment) return setError(GL_INVALID_VALUE);
        unpackAlignment = value;
        break;
    case GL_PACK_ALIGNMENT:
        if (!alignment) return setError(GL_INVALID_VALUE);
        packAlignment = value;
        break;
    case GL_UNPACK_ROW_LENGTH:
        if (value < 0) return setError(GL_INVALID_VALUE);
        unpackRowLength = value;
        break;
    default: setError(GL_INVALID_ENUM); break;
    }
}

void Context::setStencilFunc(GLenum face, GLenum function, GLint reference, GLuint mask) {
    if (face == GL_FRONT || face == GL_FRONT_AND_BACK) {
        stencilFront.function = function;
        stencilFront.reference = reference;
        stencilFront.valueMask = mask;
    }
    if (face == GL_BACK || face == GL_FRONT_AND_BACK) {
        stencilBack.function = function;
        stencilBack.reference = reference;
        stencilBack.valueMask = mask;
    }
}

void Context::setStencilOp(GLenum face, GLenum fail, GLenum depthFail, GLenum pass) {
    if (face == GL_FRONT || face == GL_FRONT_AND_BACK) {
        stencilFront.fail = fail;
        stencilFront.depthFail = depthFail;
        stencilFront.pass = pass;
    }
    if (face == GL_BACK || face == GL_FRONT_AND_BACK) {
        stencilBack.fail = fail;
        stencilBack.depthFail = depthFail;
        stencilBack.pass = pass;
    }
}

void Context::setStencilMask(GLenum face, GLuint mask) {
    if (face == GL_FRONT || face == GL_FRONT_AND_BACK) stencilFront.writeMask = mask;
    if (face == GL_BACK || face == GL_FRONT_AND_BACK) stencilBack.writeMask = mask;
}

/* MARK: - Queries */

int Context::getIntegers(GLenum pname, GLint *out) {
    auto one = [out](GLint value) {
        out[0] = value;
        return 1;
    };
    switch (pname) {
    case GL_VIEWPORT:
        for (int i = 0; i < 4; i++) out[i] = viewport[i];
        return 4;
    case GL_SCISSOR_BOX:
        for (int i = 0; i < 4; i++) out[i] = scissorBox[i];
        return 4;
    case GL_FRAMEBUFFER_BINDING: return one((GLint)boundFramebuffer);
    case GL_RENDERBUFFER_BINDING: return one((GLint)boundRenderbuffer);
    case GL_CURRENT_PROGRAM: return one((GLint)currentProgram);
    case GL_ARRAY_BUFFER_BINDING: return one((GLint)arrayBuffer);
    case GL_ELEMENT_ARRAY_BUFFER_BINDING: return one((GLint)elementArrayBuffer);
    case GL_TEXTURE_BINDING_2D: return one((GLint)textureUnits[activeTexture]);
    case GL_ACTIVE_TEXTURE: return one(GL_TEXTURE0 + activeTexture);
    case GL_MAX_TEXTURE_SIZE:
    case GL_MAX_RENDERBUFFER_SIZE:
    case GL_MAX_CUBE_MAP_TEXTURE_SIZE: return one(kMaxTextureSize);
    case GL_MAX_VIEWPORT_DIMS:
        out[0] = out[1] = kMaxTextureSize;
        return 2;
    case GL_MAX_TEXTURE_IMAGE_UNITS:
    case GL_MAX_COMBINED_TEXTURE_IMAGE_UNITS:
    case GL_MAX_VERTEX_TEXTURE_IMAGE_UNITS: return one(kMaxTextureUnits);
    case GL_MAX_VERTEX_ATTRIBS: return one(kMaxVertexAttributes);
    case GL_MAX_VERTEX_UNIFORM_VECTORS:
    case GL_MAX_FRAGMENT_UNIFORM_VECTORS: return one(256);
    case GL_MAX_VARYING_VECTORS: return one(15);
    case GL_RED_BITS:
    case GL_GREEN_BITS:
    case GL_BLUE_BITS:
    case GL_ALPHA_BITS:
    case GL_STENCIL_BITS: return one(8);
    case GL_DEPTH_BITS: return one(24);
    case GL_SUBPIXEL_BITS: return one(4);
    case GL_SAMPLES:
    case GL_SAMPLE_BUFFERS: return one(0);
    case GL_UNPACK_ALIGNMENT: return one(unpackAlignment);
    case GL_PACK_ALIGNMENT: return one(packAlignment);
    case GL_UNPACK_ROW_LENGTH: return one(unpackRowLength);
    case GL_NUM_COMPRESSED_TEXTURE_FORMATS:
    case GL_NUM_SHADER_BINARY_FORMATS: return one(0);
    case GL_BLEND: return one(blend);
    case GL_SCISSOR_TEST: return one(scissorTest);
    case GL_DEPTH_TEST: return one(depthTest);
    case GL_STENCIL_TEST: return one(stencilTest);
    case GL_CULL_FACE: return one(cullFace);
    case GL_DITHER: return one(dither);
    case GL_BLEND_SRC_RGB: return one((GLint)blendSourceRGB);
    case GL_BLEND_SRC_ALPHA: return one((GLint)blendSourceAlpha);
    case GL_BLEND_DST_RGB: return one((GLint)blendDestinationRGB);
    case GL_BLEND_DST_ALPHA: return one((GLint)blendDestinationAlpha);
    case GL_BLEND_EQUATION_RGB: return one((GLint)blendEquationRGB);
    case GL_BLEND_EQUATION_ALPHA: return one((GLint)blendEquationAlpha);
    case GL_DEPTH_FUNC: return one((GLint)depthFunc);
    case GL_DEPTH_WRITEMASK: return one(depthMask);
    case GL_COLOR_WRITEMASK:
        for (int i = 0; i < 4; i++) out[i] = colorMask[i];
        return 4;
    case GL_STENCIL_FUNC: return one((GLint)stencilFront.function);
    case GL_STENCIL_REF: return one(stencilFront.reference);
    case GL_STENCIL_VALUE_MASK: return one((GLint)stencilFront.valueMask);
    case GL_STENCIL_WRITEMASK: return one((GLint)stencilFront.writeMask);
    case GL_STENCIL_FAIL: return one((GLint)stencilFront.fail);
    case GL_STENCIL_PASS_DEPTH_FAIL: return one((GLint)stencilFront.depthFail);
    case GL_STENCIL_PASS_DEPTH_PASS: return one((GLint)stencilFront.pass);
    case GL_STENCIL_BACK_FUNC: return one((GLint)stencilBack.function);
    case GL_STENCIL_BACK_REF: return one(stencilBack.reference);
    case GL_STENCIL_BACK_VALUE_MASK: return one((GLint)stencilBack.valueMask);
    case GL_STENCIL_BACK_WRITEMASK: return one((GLint)stencilBack.writeMask);
    case GL_STENCIL_BACK_FAIL: return one((GLint)stencilBack.fail);
    case GL_STENCIL_BACK_PASS_DEPTH_FAIL: return one((GLint)stencilBack.depthFail);
    case GL_STENCIL_BACK_PASS_DEPTH_PASS: return one((GLint)stencilBack.pass);
    case GL_STENCIL_CLEAR_VALUE: return one(clearStencil);
    case GL_CULL_FACE_MODE: return one((GLint)cullFaceMode);
    case GL_FRONT_FACE: return one((GLint)frontFace);
    case GL_IMPLEMENTATION_COLOR_READ_FORMAT: return one(GL_RGBA);
    case GL_IMPLEMENTATION_COLOR_READ_TYPE: return one(GL_UNSIGNED_BYTE);
    case GL_GENERATE_MIPMAP_HINT: return one(GL_DONT_CARE);
    case GL_SHADER_COMPILER: return one(1);
    default: return 0;
    }
}

int Context::getFloats(GLenum pname, GLfloat *out) {
    switch (pname) {
    case GL_COLOR_CLEAR_VALUE:
        for (int i = 0; i < 4; i++) out[i] = clearColor[i];
        return 4;
    case GL_BLEND_COLOR:
        for (int i = 0; i < 4; i++) out[i] = blendColor[i];
        return 4;
    case GL_LINE_WIDTH:
        out[0] = lineWidth;
        return 1;
    case GL_ALIASED_LINE_WIDTH_RANGE:
        out[0] = 1;
        out[1] = 1;
        return 2;
    case GL_ALIASED_POINT_SIZE_RANGE:
        out[0] = 1;
        out[1] = 64;
        return 2;
    case GL_DEPTH_RANGE:
        out[0] = 0;
        out[1] = 1;
        return 2;
    case GL_DEPTH_CLEAR_VALUE:
        out[0] = 1;
        return 1;
    default: {
        GLint values[4];
        const int count = getIntegers(pname, values);
        for (int i = 0; i < count; i++) out[i] = (GLfloat)values[i];
        return count;
    }
    }
}

const GLubyte *Context::getString(GLenum name) {
    switch (name) {
    case GL_VENDOR: return (const GLubyte *)"Kivy";
    case GL_RENDERER: {
        /* Kept for the process: the pointer has to stay valid. */
        static std::string renderer;
        renderer = std::string("Kivy GLES2 on Vulkan (") + device.properties.deviceName + ")";
        return (const GLubyte *)renderer.c_str();
    }
    case GL_VERSION: return (const GLubyte *)"OpenGL ES 2.0 Kivy Vulkan";
    case GL_SHADING_LANGUAGE_VERSION: return (const GLubyte *)"OpenGL ES GLSL ES 1.00";
    case GL_EXTENSIONS:
        return (const GLubyte *)"GL_EXT_bgra GL_EXT_texture_format_BGRA8888 GL_OES_texture_npot "
                                "GL_ARB_texture_non_power_of_two GL_OES_element_index_uint "
                                "GL_OES_packed_depth_stencil GL_OES_rgb8_rgba8 GL_EXT_unpack_subimage "
                                "GL_OES_standard_derivatives";
    default:
        setError(GL_INVALID_ENUM);
        return nullptr;
    }
}

}  // namespace vkgl
