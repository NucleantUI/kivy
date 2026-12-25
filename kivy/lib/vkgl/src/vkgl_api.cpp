/*
 * vkgl_api.cpp - what the outside calls: the GLES2 functions Kivy's table
 * points at, and the C api of kivy_vkgl.h.
 *
 * Each gl function forwards to the one context. Their prototypes are
 * generated from Kivy's cgl.pxd (vkgl_gl_protos.h), so a signature here that
 * differs from the table's fails to compile.
 *
 * Not done, and reported as GL_INVALID_OPERATION when called: compressed
 * textures, glCopyTexImage2D / glCopyTexSubImage2D, glShaderBinary.
 */

#include "vkgl_internal.h"

#include <algorithm>
#include <cstdio>

using namespace vkgl;

#include "vkgl_gl_protos.h"

#define CTX_OR(value)             \
    Context *c = g_context;       \
    if (!c) return value
#define CTX          \
    Context *c = g_context; \
    if (!c) return

/* glGetShaderInfoLog and friends: as much of `string` as fits, terminated. */
static void copyString(const std::string &string, GLsizei bufSize, GLsizei *length, GLchar *out) {
    if (!out || bufSize <= 0) {
        if (length) *length = 0;
        return;
    }
    const size_t count = std::min(string.size(), (size_t)bufSize - 1);
    std::memcpy(out, string.data(), count);
    out[count] = 0;
    if (length) *length = (GLsizei)count;
}

static void unsupported(const char *name) {
    static bool reported[8] = {};
    static const char *names[8] = {};
    for (int i = 0; i < 8; i++) {
        if (names[i] == name && reported[i]) break;
        if (!names[i]) {
            names[i] = name;
            reported[i] = true;
            std::fprintf(stderr, "kivy_vkgl: %s is not implemented\n", name);
            break;
        }
    }
    if (g_context) g_context->setError(GL_INVALID_OPERATION);
}

/* MARK: - Strings, errors, queries */

static const GLubyte *vk_glGetString(GLenum name) {
    CTX_OR(nullptr);
    return c->getString(name);
}

static GLenum vk_glGetError() {
    CTX_OR(GL_NO_ERROR);
    const GLenum code = c->error;
    c->error = GL_NO_ERROR;
    return code;
}

static void vk_glGetIntegerv(GLenum pname, GLint *out) {
    CTX;
    if (!out) return;
    GLint values[4];
    const int count = c->getIntegers(pname, values);
    if (count == 0) return c->setError(GL_INVALID_ENUM);
    for (int i = 0; i < count; i++) out[i] = values[i];
}

static void vk_glGetFloatv(GLenum pname, GLfloat *out) {
    CTX;
    if (!out) return;
    GLfloat values[4];
    const int count = c->getFloats(pname, values);
    if (count == 0) return c->setError(GL_INVALID_ENUM);
    for (int i = 0; i < count; i++) out[i] = values[i];
}

static void vk_glGetBooleanv(GLenum pname, GLboolean *out) {
    CTX;
    if (!out) return;
    GLfloat values[4];
    const int count = c->getFloats(pname, values);
    if (count == 0) return c->setError(GL_INVALID_ENUM);
    for (int i = 0; i < count; i++) out[i] = values[i] != 0 ? 1 : 0;
}

static GLboolean vk_glIsEnabled(GLenum cap) {
    CTX_OR(0);
    return c->isEnabled(cap);
}

static void vk_glEnable(GLenum cap) {
    CTX;
    c->setCapability(cap, true);
}

static void vk_glDisable(GLenum cap) {
    CTX;
    c->setCapability(cap, false);
}

static void vk_glHint(GLenum, GLenum) {}

static void vk_glFlush() {}

static void vk_glFinish() {
    CTX;
    c->frame.submit();
}

/* MARK: - Buffers */

static void vk_glGenBuffers(GLsizei n, GLuint *out) {
    CTX;
    c->generate(n, out, 0);
}

static void vk_glDeleteBuffers(GLsizei n, const GLuint *names) {
    CTX;
    c->deleteBuffers(n, names);
}

static GLboolean vk_glIsBuffer(GLuint name) {
    CTX_OR(0);
    return c->buffers.count(name) ? 1 : 0;
}

static void vk_glBindBuffer(GLenum target, GLuint name) {
    CTX;
    c->bindBuffer(target, name);
}

static void vk_glBufferData(GLenum target, GLsizeiptr size, const GLvoid *data, GLenum usage) {
    CTX;
    c->bufferData(target, size, data, usage);
}

static void vk_glBufferSubData(GLenum target, GLintptr offset, GLsizeiptr size, const GLvoid *data) {
    CTX;
    c->bufferSubData(target, offset, size, data);
}

static void vk_glGetBufferParameteriv(GLenum target, GLenum pname, GLint *out) {
    CTX;
    if (!out) return;
    const GLuint name =
        target == GL_ARRAY_BUFFER ? c->arrayBuffer : (target == GL_ELEMENT_ARRAY_BUFFER ? c->elementArrayBuffer : 0);
    auto found = c->buffers.find(name);
    if (found == c->buffers.end()) return c->setError(GL_INVALID_OPERATION);
    switch (pname) {
    case GL_BUFFER_SIZE: *out = (GLint)found->second->data.size(); break;
    case GL_BUFFER_USAGE: *out = (GLint)found->second->usage; break;
    default: c->setError(GL_INVALID_ENUM); break;
    }
}

/* MARK: - Vertex attributes */

static void vk_glVertexAttribPointer(
    GLuint index, GLint size, GLenum type, GLboolean normalized, GLsizei stride, const void *pointer) {
    CTX;
    c->vertexAttribPointer(index, size, type, normalized, stride, pointer);
}

static void vk_glEnableVertexAttribArray(GLuint index) {
    CTX;
    if (index >= (GLuint)kMaxVertexAttributes) return c->setError(GL_INVALID_VALUE);
    c->vertexAttributes[index].enabled = true;
}

static void vk_glDisableVertexAttribArray(GLuint index) {
    CTX;
    if (index >= (GLuint)kMaxVertexAttributes) return c->setError(GL_INVALID_VALUE);
    c->vertexAttributes[index].enabled = false;
}

static void setCurrentAttribute(GLuint index, GLfloat x, GLfloat y, GLfloat z, GLfloat w) {
    CTX;
    if (index >= (GLuint)kMaxVertexAttributes) return c->setError(GL_INVALID_VALUE);
    float *current = c->vertexAttributes[index].current;
    current[0] = x;
    current[1] = y;
    current[2] = z;
    current[3] = w;
}

static void vk_glVertexAttrib1f(GLuint index, GLfloat x) { setCurrentAttribute(index, x, 0, 0, 1); }
static void vk_glVertexAttrib2f(GLuint index, GLfloat x, GLfloat y) { setCurrentAttribute(index, x, y, 0, 1); }
static void vk_glVertexAttrib3f(GLuint index, GLfloat x, GLfloat y, GLfloat z) {
    setCurrentAttribute(index, x, y, z, 1);
}
static void vk_glVertexAttrib4f(GLuint index, GLfloat x, GLfloat y, GLfloat z, GLfloat w) {
    setCurrentAttribute(index, x, y, z, w);
}

static bool vertexAttribValue(const VertexAttribute &attribute, GLenum pname, GLint *out) {
    switch (pname) {
    case GL_VERTEX_ATTRIB_ARRAY_ENABLED: *out = attribute.enabled; return true;
    case GL_VERTEX_ATTRIB_ARRAY_SIZE: *out = attribute.size; return true;
    case GL_VERTEX_ATTRIB_ARRAY_STRIDE: *out = attribute.stride; return true;
    case GL_VERTEX_ATTRIB_ARRAY_TYPE: *out = (GLint)attribute.type; return true;
    case GL_VERTEX_ATTRIB_ARRAY_NORMALIZED: *out = attribute.normalized; return true;
    case GL_VERTEX_ATTRIB_ARRAY_BUFFER_BINDING: *out = (GLint)attribute.buffer; return true;
    default: return false;
    }
}

static void vk_glGetVertexAttribfv(GLuint index, GLenum pname, GLfloat *out) {
    CTX;
    if (!out || index >= (GLuint)kMaxVertexAttributes) return;
    const VertexAttribute &attribute = c->vertexAttributes[index];
    GLint value;
    if (pname == GL_CURRENT_VERTEX_ATTRIB) {
        for (int i = 0; i < 4; i++) out[i] = attribute.current[i];
    } else if (vertexAttribValue(attribute, pname, &value)) {
        *out = (GLfloat)value;
    } else {
        c->setError(GL_INVALID_ENUM);
    }
}

static void vk_glGetVertexAttribiv(GLuint index, GLenum pname, GLint *out) {
    CTX;
    if (!out || index >= (GLuint)kMaxVertexAttributes) return;
    const VertexAttribute &attribute = c->vertexAttributes[index];
    if (pname == GL_CURRENT_VERTEX_ATTRIB) {
        for (int i = 0; i < 4; i++) out[i] = (GLint)attribute.current[i];
    } else if (!vertexAttribValue(attribute, pname, out)) {
        c->setError(GL_INVALID_ENUM);
    }
}

/* MARK: - Textures */

static void vk_glGenTextures(GLsizei n, GLuint *out) {
    CTX;
    c->generate(n, out, 1);
}

static void vk_glDeleteTextures(GLsizei n, const GLuint *names) {
    CTX;
    c->deleteTextures(n, names);
}

static GLboolean vk_glIsTexture(GLuint name) {
    CTX_OR(0);
    return c->textures.count(name) ? 1 : 0;
}

static void vk_glActiveTexture(GLenum unit) {
    CTX;
    const int index = (int)unit - GL_TEXTURE0;
    if (index < 0 || index >= kMaxTextureUnits) return c->setError(GL_INVALID_ENUM);
    c->activeTexture = index;
}

static void vk_glBindTexture(GLenum target, GLuint name) {
    CTX;
    c->bindTexture(target, name);
}

static void vk_glTexImage2D(
    GLenum target, GLint level, GLint internalFormat, GLsizei width, GLsizei height, GLint border, GLenum format,
    GLenum type, const void *pixels) {
    CTX;
    c->texImage2D(target, level, internalFormat, width, height, border, format, type, pixels);
}

static void vk_glTexSubImage2D(
    GLenum target, GLint level, GLint x, GLint y, GLsizei width, GLsizei height, GLenum format, GLenum type,
    const GLvoid *pixels) {
    CTX;
    c->texSubImage2D(target, level, x, y, width, height, format, type, pixels);
}

static void vk_glTexParameteri(GLenum target, GLenum pname, GLint value) {
    CTX;
    c->texParameter(target, pname, value);
}

static void vk_glTexParameterf(GLenum target, GLenum pname, GLfloat value) {
    CTX;
    c->texParameter(target, pname, (GLint)value);
}

static void vk_glGetTexParameteriv(GLenum target, GLenum pname, GLint *out) {
    CTX;
    GLint value;
    if (c->getTexParameter(target, pname, &value) && out) *out = value;
}

static void vk_glGetTexParameterfv(GLenum target, GLenum pname, GLfloat *out) {
    CTX;
    GLint value;
    if (c->getTexParameter(target, pname, &value) && out) *out = (GLfloat)value;
}

static void vk_glGenerateMipmap(GLenum target) {
    CTX;
    c->generateMipmap(target);
}

static void vk_glPixelStorei(GLenum pname, GLint value) {
    CTX;
    c->pixelStore(pname, value);
}

static void vk_glCompressedTexImage2D(GLenum, GLint, GLenum, GLsizei, GLsizei, GLint, GLsizei, const GLvoid *) {
    unsupported("glCompressedTexImage2D");
}

static void vk_glCompressedTexSubImage2D(
    GLenum, GLint, GLint, GLint, GLsizei, GLsizei, GLenum, GLsizei, const GLvoid *) {
    unsupported("glCompressedTexSubImage2D");
}

static void vk_glCopyTexImage2D(GLenum, GLint, GLenum, GLint, GLint, GLsizei, GLsizei, GLint) {
    unsupported("glCopyTexImage2D");
}

static void vk_glCopyTexSubImage2D(GLenum, GLint, GLint, GLint, GLint, GLint, GLsizei, GLsizei) {
    unsupported("glCopyTexSubImage2D");
}

/* MARK: - Framebuffers and renderbuffers */

static void vk_glGenFramebuffers(GLsizei n, GLuint *out) {
    CTX;
    c->generate(n, out, 2);
}

static void vk_glDeleteFramebuffers(GLsizei n, const GLuint *names) {
    CTX;
    c->deleteFramebuffers(n, names);
}

static GLboolean vk_glIsFramebuffer(GLuint name) {
    CTX_OR(0);
    return c->framebuffers.count(name) ? 1 : 0;
}

static void vk_glBindFramebuffer(GLenum target, GLuint name) {
    CTX;
    c->bindFramebuffer(target, name);
}

static void vk_glFramebufferTexture2D(
    GLenum target, GLenum attachment, GLenum textureTarget, GLuint texture, GLint level) {
    CTX;
    c->framebufferTexture2D(target, attachment, textureTarget, texture, level);
}

static void vk_glFramebufferRenderbuffer(
    GLenum target, GLenum attachment, GLenum renderbufferTarget, GLuint renderbuffer) {
    CTX;
    c->framebufferRenderbuffer(target, attachment, renderbufferTarget, renderbuffer);
}

static GLenum vk_glCheckFramebufferStatus(GLenum target) {
    CTX_OR(0);
    return c->checkFramebufferStatus(target);
}

static void vk_glGetFramebufferAttachmentParameteriv(GLenum, GLenum attachment, GLenum pname, GLint *out) {
    CTX;
    GLint value;
    if (c->getFramebufferAttachmentParameter(attachment, pname, &value) && out) *out = value;
}

static void vk_glGenRenderbuffers(GLsizei n, GLuint *out) {
    CTX;
    c->generate(n, out, 3);
}

static void vk_glDeleteRenderbuffers(GLsizei n, const GLuint *names) {
    CTX;
    c->deleteRenderbuffers(n, names);
}

static GLboolean vk_glIsRenderbuffer(GLuint name) {
    CTX_OR(0);
    return c->renderbuffers.count(name) ? 1 : 0;
}

static void vk_glBindRenderbuffer(GLenum target, GLuint name) {
    CTX;
    c->bindRenderbuffer(target, name);
}

static void vk_glRenderbufferStorage(GLenum target, GLenum internalFormat, GLsizei width, GLsizei height) {
    CTX;
    c->renderbufferStorage(target, internalFormat, width, height);
}

static void vk_glGetRenderbufferParameteriv(GLenum, GLenum pname, GLint *out) {
    CTX;
    GLint value;
    if (c->getRenderbufferParameter(pname, &value) && out) *out = value;
}

/* MARK: - Shaders and programs */

static GLuint vk_glCreateShader(GLenum type) {
    CTX_OR(0);
    return c->createShader(type);
}

static void vk_glShaderSource(GLuint name, GLsizei count, const GLchar *const *strings, const GLint *lengths) {
    CTX;
    c->shaderSource(name, count, strings, lengths);
}

static void vk_glCompileShader(GLuint name) {
    CTX;
    c->compileShader(name);
}

static void vk_glDeleteShader(GLuint name) {
    CTX;
    c->deleteShader(name);
}

static GLboolean vk_glIsShader(GLuint name) {
    CTX_OR(0);
    return c->shaders.count(name) ? 1 : 0;
}

static void vk_glGetShaderiv(GLuint name, GLenum pname, GLint *out) {
    CTX;
    GLint value;
    if (c->getShader(name, pname, &value) && out) *out = value;
}

static void vk_glGetShaderInfoLog(GLuint name, GLsizei bufSize, GLsizei *length, char *out) {
    CTX;
    auto found = c->shaders.find(name);
    if (found == c->shaders.end()) return c->setError(GL_INVALID_VALUE);
    copyString(found->second->infoLog, bufSize, length, out);
}

static void vk_glGetShaderSource(GLuint name, GLsizei bufSize, GLsizei *length, GLchar *out) {
    CTX;
    auto found = c->shaders.find(name);
    if (found == c->shaders.end()) return c->setError(GL_INVALID_VALUE);
    copyString(found->second->source, bufSize, length, out);
}

static void vk_glShaderBinary(GLsizei, const GLuint *, GLenum, const void *, GLsizei) {
    unsupported("glShaderBinary");
}

static GLuint vk_glCreateProgram() {
    CTX_OR(0);
    return c->createProgram();
}

static void vk_glDeleteProgram(GLuint name) {
    CTX;
    c->deleteProgram(name);
}

static GLboolean vk_glIsProgram(GLuint name) {
    CTX_OR(0);
    return c->programs.count(name) ? 1 : 0;
}

static void vk_glAttachShader(GLuint program, GLuint shader) {
    CTX;
    c->attachShader(program, shader);
}

static void vk_glDetachShader(GLuint program, GLuint shader) {
    CTX;
    c->detachShader(program, shader);
}

static void vk_glBindAttribLocation(GLuint program, GLuint index, const char *name) {
    CTX;
    c->bindAttribLocation(program, index, name);
}

static void vk_glLinkProgram(GLuint name) {
    CTX;
    c->linkProgram(name);
}

static void vk_glValidateProgram(GLuint) {}

static void vk_glUseProgram(GLuint name) {
    CTX;
    c->useProgram(name);
}

static void vk_glGetProgramiv(GLuint name, GLenum pname, GLint *out) {
    CTX;
    GLint value;
    if (c->getProgram(name, pname, &value) && out) *out = value;
}

static void vk_glGetProgramInfoLog(GLuint name, GLsizei bufSize, GLsizei *length, GLchar *out) {
    CTX;
    auto found = c->programs.find(name);
    if (found == c->programs.end()) return c->setError(GL_INVALID_VALUE);
    copyString(found->second->infoLog, bufSize, length, out);
}

static void vk_glGetAttachedShaders(GLuint name, GLsizei maxCount, GLsizei *count, GLuint *out) {
    CTX;
    if (count) *count = 0;
    auto found = c->programs.find(name);
    if (found == c->programs.end()) return c->setError(GL_INVALID_VALUE);
    const std::vector<GLuint> &attached = found->second->shaders;
    const size_t limit = std::min(attached.size(), (size_t)std::max(0, (int)maxCount));
    for (size_t i = 0; i < limit && out; i++) out[i] = attached[i];
    if (count) *count = (GLsizei)limit;
}

static GLint vk_glGetAttribLocation(GLuint program, const GLchar *name) {
    CTX_OR(-1);
    return c->getAttribLocation(program, name ? name : "");
}

static GLint vk_glGetUniformLocation(GLuint program, const char *name) {
    CTX_OR(-1);
    return c->getUniformLocation(program, name);
}

static void vk_glGetActiveAttrib(
    GLuint name, GLuint index, GLsizei bufSize, GLsizei *length, GLint *size, GLenum *type, GLchar *out) {
    CTX;
    auto found = c->programs.find(name);
    if (found == c->programs.end() || index >= found->second->attributes.size()) {
        return c->setError(GL_INVALID_VALUE);
    }
    const GLSLVariable &attribute = found->second->attributes[index].variable;
    if (size) *size = attribute.count();
    if (type) *type = glslInfo(attribute.type).glType;
    copyString(attribute.name, bufSize, length, out);
}

static void vk_glGetActiveUniform(
    GLuint name, GLuint index, GLsizei bufSize, GLsizei *length, GLint *size, GLenum *type, GLchar *out) {
    CTX;
    auto found = c->programs.find(name);
    if (found == c->programs.end() || index >= found->second->uniforms.size()) {
        return c->setError(GL_INVALID_VALUE);
    }
    const GLSLVariable &uniform = found->second->uniforms[index].variable;
    if (size) *size = uniform.count();
    if (type) *type = glslInfo(uniform.type).glType;
    copyString(c->activeName(uniform), bufSize, length, out);
}

static void vk_glGetUniformfv(GLuint program, GLint location, GLfloat *out) {
    CTX;
    GLfloat values[16];
    const int count = c->getUniform(program, location, values);
    for (int i = 0; i < count && out; i++) out[i] = values[i];
}

static void vk_glGetUniformiv(GLuint program, GLint location, GLint *out) {
    CTX;
    GLfloat values[16];
    const int count = c->getUniform(program, location, values);
    for (int i = 0; i < count && out; i++) out[i] = (GLint)values[i];
}

/* MARK: - Uniforms */

static void vk_glUniform1f(GLint location, GLfloat x) {
    CTX;
    c->setUniform(location, 1, 1, &x, nullptr);
}

static void vk_glUniform2f(GLint location, GLfloat x, GLfloat y) {
    CTX;
    const GLfloat values[2] = {x, y};
    c->setUniform(location, 1, 2, values, nullptr);
}

static void vk_glUniform3f(GLint location, GLfloat x, GLfloat y, GLfloat z) {
    CTX;
    const GLfloat values[3] = {x, y, z};
    c->setUniform(location, 1, 3, values, nullptr);
}

static void vk_glUniform4f(GLint location, GLfloat x, GLfloat y, GLfloat z, GLfloat w) {
    CTX;
    const GLfloat values[4] = {x, y, z, w};
    c->setUniform(location, 1, 4, values, nullptr);
}

static void vk_glUniform1i(GLint location, GLint x) {
    CTX;
    c->setUniform(location, 1, 1, nullptr, &x);
}

static void vk_glUniform2i(GLint location, GLint x, GLint y) {
    CTX;
    const GLint values[2] = {x, y};
    c->setUniform(location, 1, 2, nullptr, values);
}

static void vk_glUniform3i(GLint location, GLint x, GLint y, GLint z) {
    CTX;
    const GLint values[3] = {x, y, z};
    c->setUniform(location, 1, 3, nullptr, values);
}

static void vk_glUniform4i(GLint location, GLint x, GLint y, GLint z, GLint w) {
    CTX;
    const GLint values[4] = {x, y, z, w};
    c->setUniform(location, 1, 4, nullptr, values);
}

static void vk_glUniform1fv(GLint location, GLsizei count, const GLfloat *v) {
    CTX;
    if (v) c->setUniform(location, count, 1, v, nullptr);
}

static void vk_glUniform2fv(GLint location, GLsizei count, const GLfloat *v) {
    CTX;
    if (v) c->setUniform(location, count, 2, v, nullptr);
}

static void vk_glUniform3fv(GLint location, GLsizei count, const GLfloat *v) {
    CTX;
    if (v) c->setUniform(location, count, 3, v, nullptr);
}

static void vk_glUniform4fv(GLint location, GLsizei count, const GLfloat *v) {
    CTX;
    if (v) c->setUniform(location, count, 4, v, nullptr);
}

static void vk_glUniform1iv(GLint location, GLsizei count, const GLint *v) {
    CTX;
    if (v) c->setUniform(location, count, 1, nullptr, v);
}

static void vk_glUniform2iv(GLint location, GLsizei count, const GLint *v) {
    CTX;
    if (v) c->setUniform(location, count, 2, nullptr, v);
}

static void vk_glUniform3iv(GLint location, GLsizei count, const GLint *v) {
    CTX;
    if (v) c->setUniform(location, count, 3, nullptr, v);
}

static void vk_glUniform4iv(GLint location, GLsizei count, const GLint *v) {
    CTX;
    if (v) c->setUniform(location, count, 4, nullptr, v);
}

static void vk_glUniformMatrix4fv(GLint location, GLsizei count, GLboolean transpose, const GLfloat *v) {
    CTX;
    c->setUniformMatrix(location, count, 4, transpose != 0, v);
}

/* MARK: - Fixed-function state */

static void vk_glViewport(GLint x, GLint y, GLsizei width, GLsizei height) {
    CTX;
    if (width < 0 || height < 0) return c->setError(GL_INVALID_VALUE);
    c->viewport[0] = x;
    c->viewport[1] = y;
    c->viewport[2] = width;
    c->viewport[3] = height;
}

static void vk_glScissor(GLint x, GLint y, GLsizei width, GLsizei height) {
    CTX;
    if (width < 0 || height < 0) return c->setError(GL_INVALID_VALUE);
    c->scissorBox[0] = x;
    c->scissorBox[1] = y;
    c->scissorBox[2] = width;
    c->scissorBox[3] = height;
}

static void vk_glClearColor(GLclampf r, GLclampf g, GLclampf b, GLclampf a) {
    CTX;
    c->clearColor[0] = r;
    c->clearColor[1] = g;
    c->clearColor[2] = b;
    c->clearColor[3] = a;
}

static void vk_glClearStencil(GLint s) {
    CTX;
    c->clearStencil = s;
}

static void vk_glClear(GLbitfield mask) {
    CTX;
    c->clear(mask);
}

static void vk_glColorMask(GLboolean r, GLboolean g, GLboolean b, GLboolean a) {
    CTX;
    c->colorMask[0] = r != 0;
    c->colorMask[1] = g != 0;
    c->colorMask[2] = b != 0;
    c->colorMask[3] = a != 0;
}

static void vk_glBlendFunc(GLenum source, GLenum destination) {
    CTX;
    c->blendSourceRGB = c->blendSourceAlpha = source;
    c->blendDestinationRGB = c->blendDestinationAlpha = destination;
}

static void vk_glBlendFuncSeparate(GLenum sourceRGB, GLenum destinationRGB, GLenum sourceAlpha, GLenum destinationAlpha) {
    CTX;
    c->blendSourceRGB = sourceRGB;
    c->blendDestinationRGB = destinationRGB;
    c->blendSourceAlpha = sourceAlpha;
    c->blendDestinationAlpha = destinationAlpha;
}

static void vk_glBlendEquation(GLenum mode) {
    CTX;
    c->blendEquationRGB = c->blendEquationAlpha = mode;
}

static void vk_glBlendEquationSeparate(GLenum rgb, GLenum alpha) {
    CTX;
    c->blendEquationRGB = rgb;
    c->blendEquationAlpha = alpha;
}

static void vk_glBlendColor(GLclampf r, GLclampf g, GLclampf b, GLclampf a) {
    CTX;
    c->blendColor[0] = r;
    c->blendColor[1] = g;
    c->blendColor[2] = b;
    c->blendColor[3] = a;
}

static void vk_glDepthFunc(GLenum function) {
    CTX;
    c->depthFunc = function;
}

static void vk_glDepthMask(GLboolean flag) {
    CTX;
    c->depthMask = flag != 0;
}

static void vk_glStencilFunc(GLenum function, GLint reference, GLuint mask) {
    CTX;
    c->setStencilFunc(GL_FRONT_AND_BACK, function, reference, mask);
}

static void vk_glStencilFuncSeparate(GLenum face, GLenum function, GLint reference, GLuint mask) {
    CTX;
    c->setStencilFunc(face, function, reference, mask);
}

static void vk_glStencilOp(GLenum fail, GLenum depthFail, GLenum pass) {
    CTX;
    c->setStencilOp(GL_FRONT_AND_BACK, fail, depthFail, pass);
}

static void vk_glStencilOpSeparate(GLenum face, GLenum fail, GLenum depthFail, GLenum pass) {
    CTX;
    c->setStencilOp(face, fail, depthFail, pass);
}

static void vk_glStencilMask(GLuint mask) {
    CTX;
    c->setStencilMask(GL_FRONT_AND_BACK, mask);
}

static void vk_glStencilMaskSeparate(GLenum face, GLuint mask) {
    CTX;
    c->setStencilMask(face, mask);
}

static void vk_glCullFace(GLenum mode) {
    CTX;
    c->cullFaceMode = mode;
}

static void vk_glFrontFace(GLenum mode) {
    CTX;
    c->frontFace = mode;
}

static void vk_glLineWidth(GLfloat width) {
    CTX;
    c->lineWidth = width;
}

static void vk_glPolygonOffset(GLfloat, GLfloat) {}

static void vk_glSampleCoverage(GLclampf, GLboolean) {}

/* MARK: - Drawing and reading */

static void vk_glDrawArrays(GLenum mode, GLint first, GLsizei count) {
    CTX;
    c->drawArrays(mode, first, count);
}

static void vk_glDrawElements(GLenum mode, GLsizei count, GLenum type, const GLvoid *indices) {
    CTX;
    c->drawElements(mode, count, type, indices);
}

static void vk_glReadPixels(
    GLint x, GLint y, GLsizei width, GLsizei height, GLenum format, GLenum type, GLvoid *pixels) {
    CTX;
    c->readPixels(x, y, width, height, format, type, pixels);
}

/* MARK: - The C api */

extern "C" {

int vkgl_init(const char *driver) {
    static bool attempted = false;
    static bool succeeded = false;
    if (attempted) return succeeded && g_context ? 1 : 0;
    attempted = true;
    Context *context = new Context();
    std::string message;
    if (!context->create(driver ? driver : "", message)) {
        setLastError(message);
        context->destroy();
        delete context;
        return 0;
    }
    g_context = context;
    succeeded = true;
    return 1;
}

/* vkgl_at_shutdown's callbacks. */
static std::vector<void (*)(void)> &shutdownCallbacks() {
    static std::vector<void (*)(void)> callbacks;
    return callbacks;
}

void vkgl_at_shutdown(void (*callback)(void)) {
    if (callback) shutdownCallbacks().push_back(callback);
}

void vkgl_shutdown(void) {
    if (!g_context) return;
    Context *context = g_context;
    /* Whoever shares the device goes first: what it holds was made on it. */
    context->frame.submit();
    std::vector<void (*)(void)> callbacks;
    callbacks.swap(shutdownCallbacks());
    for (auto callback : callbacks) callback();
    context->destroy();
    g_context = nullptr;
    delete context;
}

const char *vkgl_last_error(void) { return lastError().c_str(); }

const char *vkgl_device_name(void) { return g_context ? g_context->device.properties.deviceName : ""; }

void *vkgl_get_proc_address(const char *name) {
    if (!name) return nullptr;
    for (const VkglProc &proc : kVkglProcs) {
        if (std::strcmp(proc.name, name) == 0) return reinterpret_cast<void *>(proc.function);
    }
    return nullptr;
}

vkgl_surface *vkgl_surface_create(void *native_handle, int width, int height) {
    if (!g_context) {
        setLastError("vkgl_init was not called");
        return nullptr;
    }
    return g_context->createSurface(native_handle, width, height);
}

int vkgl_surface_resize(vkgl_surface *surface, int width, int height) {
    if (!g_context || !surface) return 0;
    return g_context->resizeSurface(*surface, width, height) ? 1 : 0;
}

void vkgl_surface_make_current(vkgl_surface *surface) {
    if (g_context) g_context->makeCurrent(surface);
}

int vkgl_surface_present(vkgl_surface *surface) {
    if (!g_context || !surface) return 0;
    return g_context->present(*surface) ? 1 : 0;
}

void vkgl_surface_set_vsync(vkgl_surface *surface, int vsync) {
    if (!surface || surface->vsync == (vsync != 0)) return;
    surface->vsync = vsync != 0;
    surface->swapchainStale = true;
}

void vkgl_surface_capture_next_present(vkgl_surface *surface) {
    if (!surface) return;
    surface->captureNext = true;
    surface->captured.clear();
    surface->capturedWidth = surface->capturedHeight = 0;
}

int vkgl_surface_captured(vkgl_surface *surface, int *width, int *height, void *pixels) {
    if (!surface || surface->captured.empty()) return 0;
    if (width) *width = surface->capturedWidth;
    if (height) *height = surface->capturedHeight;
    if (pixels) std::memcpy(pixels, surface->captured.data(), surface->captured.size());
    return 1;
}

void vkgl_surface_destroy(vkgl_surface *surface) {
    if (g_context) g_context->destroySurface(surface);
}

int vkgl_vulkan_handles(vkgl_handles *out) {
    if (!g_context || !out) return 0;
    const Device &device = g_context->device;
    out->instance = device.instance;
    out->physical_device = device.physicalDevice;
    out->device = device.device;
    out->queue = device.queue;
    out->queue_family_index = device.queueFamilyIndex;
    out->api_version = device.apiVersion;
    out->get_instance_proc_addr = (void *)vkGetInstanceProcAddr;
    out->instance_extensions = device.instanceExtensionPointers.data();
    out->instance_extension_count = (uint32_t)device.instanceExtensionPointers.size();
    out->device_extensions = device.deviceExtensionPointers.data();
    out->device_extension_count = (uint32_t)device.deviceExtensionPointers.size();
    return 1;
}

static Image *imageOfTexture(uint32_t name) {
    if (!g_context) return nullptr;
    auto found = g_context->textures.find(name);
    return found == g_context->textures.end() ? nullptr : found->second->image;
}

static void fillTextureInfo(const Image &image, vkgl_texture_info *out) {
    out->image = (uint64_t)image.image;
    out->format = (uint32_t)image.format;
    out->layout = (uint32_t)image.layout;
    out->usage = (uint32_t)image.usage;
    out->width = image.width;
    out->height = image.height;
    out->levels = image.levels;
}

int vkgl_texture_info_get(uint32_t name, vkgl_texture_info *out) {
    Image *image = imageOfTexture(name);
    if (!image || !out) return 0;
    fillTextureInfo(*image, out);
    return 1;
}

void vkgl_texture_set_layout(uint32_t name, uint32_t layout) {
    Image *image = imageOfTexture(name);
    if (image) image->layout = (VkImageLayout)layout;
}

void vkgl_flush_pending(void) {
    if (g_context) g_context->frame.submit();
}

int vkgl_texture_draw_begin(uint32_t name, int width, int height, vkgl_texture_info *out) {
    if (!g_context || !out) return 0;
    Image *image = g_context->beginExternalDraw(name, width, height);
    if (!image) return 0;
    fillTextureInfo(*image, out);
    return 1;
}

void vkgl_texture_draw_end(uint32_t name, uint32_t layout, int mipmaps) {
    if (g_context) g_context->endExternalDraw(name, (VkImageLayout)layout, mipmaps != 0);
}

void *vkgl_texture_drawer(uint32_t name) {
    Image *image = imageOfTexture(name);
    return image ? image->external : nullptr;
}

void vkgl_texture_set_drawer(uint32_t name, void *drawer, void (*release)(void *)) {
    Image *image = imageOfTexture(name);
    if (!image) {
        if (drawer && release) release(drawer);
        return;
    }
    if (image->external && image->releaseExternal && image->external != drawer) {
        image->releaseExternal(image->external);
    }
    image->external = drawer;
    image->releaseExternal = release;
}

}  /* extern "C" */
