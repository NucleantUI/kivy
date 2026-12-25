/*
 * vkgl_glsl.cpp - GLSL ES 1.00 to Vulkan GLSL 450.
 *
 * Kivy's shaders are GLSL ES 1.00: `attribute`, `varying`, loose uniforms,
 * `gl_FragColor`, `texture2D`, no `#version`. Vulkan takes SPIR-V from GLSL
 * 450, where every input and output has a location and every uniform lives
 * in a block or is a bound sampler. This rewrites the declarations and leaves
 * the code that uses them alone:
 *
 *   attribute T a;        ->  layout(location = n) in T a;
 *   varying T v;          ->  layout(location = n) out/in T v;   (by name, so
 *                             both stages agree)
 *   uniform sampler2D s;  ->  layout(set = 0, binding = n) uniform sampler2D s;
 *   uniform T u;          ->  a member of one std140 block at binding 0,
 *                             holding every plain uniform of the program in
 *                             the same order in both stages, so its offsets
 *                             are the same in both.
 *
 * The vertex stage's `main` is wrapped so GL's clip-space depth (-w...w)
 * lands in Vulkan's (0...w). Nothing is flipped in y: GL's window row 0 and
 * the image's row 0 are both the first row in memory, so a GL-convention
 * scene rendered unchanged comes out in GL's memory order, which is what
 * Kivy's Fbo textures and glReadPixels expect.
 *
 * Known limits: declarations in both arms of an `#if` are both collected,
 * and uniforms of struct type are not handled.
 */

#include "vkgl_internal.h"

#include <algorithm>
#include <cctype>
#include <cstdlib>

namespace vkgl {

static const GLSLTypeInfo kTypes[] = {
    {"float", 1, 1, false, false, false, GL_FLOAT},
    {"vec2", 2, 1, false, false, false, GL_FLOAT_VEC2},
    {"vec3", 3, 1, false, false, false, GL_FLOAT_VEC3},
    {"vec4", 4, 1, false, false, false, GL_FLOAT_VEC4},
    {"int", 1, 1, true, false, false, GL_INT},
    {"ivec2", 2, 1, true, false, false, GL_INT_VEC2},
    {"ivec3", 3, 1, true, false, false, GL_INT_VEC3},
    {"ivec4", 4, 1, true, false, false, GL_INT_VEC4},
    {"bool", 1, 1, false, true, false, GL_BOOL},
    {"bvec2", 2, 1, false, true, false, GL_BOOL_VEC2},
    {"bvec3", 3, 1, false, true, false, GL_BOOL_VEC3},
    {"bvec4", 4, 1, false, true, false, GL_BOOL_VEC4},
    {"mat2", 2, 2, false, false, false, GL_FLOAT_MAT2},
    {"mat3", 3, 3, false, false, false, GL_FLOAT_MAT3},
    {"mat4", 4, 4, false, false, false, GL_FLOAT_MAT4},
    {"sampler2D", 1, 1, true, false, true, GL_SAMPLER_2D},
    {"samplerCube", 1, 1, true, false, true, GL_SAMPLER_CUBE},
};

const GLSLTypeInfo &glslInfo(GLSLType type) { return kTypes[(int)type]; }

bool glslParseType(const std::string &name, GLSLType *out) {
    for (size_t index = 0; index < sizeof(kTypes) / sizeof(kTypes[0]); index++) {
        if (name == kTypes[index].name) {
            *out = (GLSLType)index;
            return true;
        }
    }
    return false;
}

std::string GLSLVariable::declaration() const {
    std::string out = std::string(glslInfo(type).name) + " " + name;
    if (arraySize >= 0) out += "[" + std::to_string(arraySize) + "]";
    return out;
}

/* MARK: - Parsing */

static bool isSpace(char c) { return c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '\f' || c == '\v'; }

/* Comments as spaces (newlines kept), so nothing in one is mistaken for a
   declaration and line numbers in errors still match. */
static std::string blankingComments(const std::string &source) {
    std::string out;
    out.reserve(source.size());
    const size_t count = source.size();
    size_t i = 0;
    while (i < count) {
        const char next = i + 1 < count ? source[i + 1] : '\0';
        if (source[i] == '/' && next == '/') {
            while (i < count && source[i] != '\n') {
                out.push_back(' ');
                i++;
            }
        } else if (source[i] == '/' && next == '*') {
            out += "  ";
            i += 2;
            while (i < count && !(source[i] == '*' && i + 1 < count && source[i + 1] == '/')) {
                out.push_back(source[i] == '\n' ? '\n' : ' ');
                i++;
            }
            if (i < count) {
                out += "  ";
                i += 2;
            }
        } else {
            out.push_back(source[i]);
            i++;
        }
    }
    return out;
}

/* Without any `#version` line, and without `#extension` lines for what GLSL
   450 has built in (GLSL ES 1.00's GL_OES_standard_derivatives). */
static std::string removingDirectives(const std::string &source) {
    std::string out;
    out.reserve(source.size());
    size_t start = 0;
    while (start <= source.size()) {
        size_t end = source.find('\n', start);
        if (end == std::string::npos) end = source.size();
        const std::string line = source.substr(start, end - start);
        size_t first = 0;
        while (first < line.size() && (line[first] == ' ' || line[first] == '\t')) first++;
        const bool version = line.compare(first, 8, "#version") == 0;
        const bool builtIn = line.compare(first, 10, "#extension") == 0 &&
                             line.find("GL_OES_standard_derivatives") != std::string::npos;
        if (!version && !builtIn) out += line;
        if (end < source.size()) out.push_back('\n');
        start = end + 1;
    }
    return out;
}

/* The statement text[begin, end) (its `;` included) as an attribute, varying
   or uniform declaration. Returns 1 when it is one, 0 when it isn't, -1 with
   `error` set when it is one of a type not handled. */
static int parseDeclaration(
    const std::string &text, size_t begin, size_t end, GLSLDeclaration *out, std::string &error) {
    /* Words of the statement, without the `;`. Leading whitespace may hold
       newlines left by preprocessor lines. */
    std::vector<std::string> words;
    size_t i = begin;
    const size_t last = end - 1;
    while (i < last) {
        while (i < last && isSpace(text[i])) i++;
        const size_t wordStart = i;
        while (i < last && !isSpace(text[i])) i++;
        if (i > wordStart) words.push_back(text.substr(wordStart, i - wordStart));
    }
    size_t position = 0;
    if (position < words.size() && words[position] == "invariant") position++;
    if (position >= words.size()) return 0;
    GLSLStorage storage;
    if (words[position] == "attribute") {
        storage = GLSLStorage::Attribute;
    } else if (words[position] == "varying") {
        storage = GLSLStorage::Varying;
    } else if (words[position] == "uniform") {
        storage = GLSLStorage::Uniform;
    } else {
        return 0;
    }
    position++;
    if (position < words.size() &&
        (words[position] == "lowp" || words[position] == "mediump" || words[position] == "highp")) {
        position++;
    }
    if (position >= words.size()) return 0;
    GLSLType type;
    if (!glslParseType(words[position], &type)) {
        error = "unsupported type '" + words[position] + "' for attribute, varying or uniform";
        return -1;
    }
    position++;

    /* The declarators: `a, b[3], c`. */
    std::string joined;
    for (; position < words.size(); position++) joined += words[position];
    out->storage = storage;
    out->variables.clear();
    size_t start = 0;
    while (start <= joined.size()) {
        size_t comma = joined.find(',', start);
        if (comma == std::string::npos) comma = joined.size();
        const std::string declarator = joined.substr(start, comma - start);
        if (!declarator.empty()) {
            GLSLVariable variable;
            variable.type = type;
            const size_t open = declarator.find('[');
            const size_t close = declarator.find(']');
            if (open != std::string::npos && close != std::string::npos && close > open) {
                variable.name = declarator.substr(0, open);
                const int size = std::atoi(declarator.substr(open + 1, close - open - 1).c_str());
                variable.arraySize = size > 0 ? size : 1;
            } else {
                variable.name = declarator;
            }
            out->variables.push_back(variable);
        }
        start = comma + 1;
    }
    /* Start the range at the first word, not at the whitespace before it. */
    size_t first = begin;
    while (first < end && isSpace(text[first])) first++;
    out->begin = first;
    out->end = end;
    return 1;
}

bool GLSLShaderSource::parse(const std::string &source, std::string &error) {
    text = removingDirectives(blankingComments(source));
    declarations.clear();
    int depth = 0;
    size_t statementStart = 0;
    size_t index = 0;
    bool atLineStart = true;
    while (index < text.size()) {
        const char c = text[index];
        if (atLineStart && c == '#') {
            /* A preprocessor line is never part of a statement. */
            size_t end = text.find('\n', index);
            if (end == std::string::npos) end = text.size();
            index = end;
            if (depth == 0) statementStart = index;
            continue;
        }
        if (c == '\n') {
            atLineStart = true;
        } else if (!isSpace(c)) {
            atLineStart = false;
        }
        if (c == '{') {
            depth++;
        } else if (c == '}') {
            depth--;
            if (depth == 0) statementStart = index + 1;
        } else if (c == ';' && depth == 0) {
            const size_t end = index + 1;
            GLSLDeclaration declaration;
            const int result = parseDeclaration(text, statementStart, end, &declaration, error);
            if (result < 0) return false;
            if (result > 0) declarations.push_back(declaration);
            statementStart = end;
        }
        index++;
    }
    return true;
}

std::vector<GLSLVariable> GLSLShaderSource::variables(GLSLStorage storage) const {
    std::vector<GLSLVariable> out;
    for (const GLSLDeclaration &declaration : declarations) {
        if (declaration.storage != storage) continue;
        out.insert(out.end(), declaration.variables.begin(), declaration.variables.end());
    }
    return out;
}

/* MARK: - Interface */

GLSLInterface GLSLInterface::single(const GLSLShaderSource &shader) {
    std::map<std::string, int> attributes;
    int next = 0;
    for (const GLSLVariable &attribute : shader.variables(GLSLStorage::Attribute)) {
        attributes[attribute.name] = next;
        next += attribute.locations();
    }
    return program({&shader}, attributes);
}

GLSLInterface GLSLInterface::program(
    const std::vector<const GLSLShaderSource *> &stages, const std::map<std::string, int> &attributes) {
    GLSLInterface interface;
    interface.attributeLocations = attributes;
    int nextVarying = 0;
    int nextSampler = 1;
    for (const GLSLShaderSource *stage : stages) {
        for (const GLSLVariable &varying : stage->variables(GLSLStorage::Varying)) {
            if (interface.varyingLocations.count(varying.name)) continue;
            interface.varyingLocations[varying.name] = nextVarying;
            nextVarying += varying.locations();
        }
        for (const GLSLVariable &uniform : stage->variables(GLSLStorage::Uniform)) {
            if (glslInfo(uniform.type).isSampler) {
                if (!interface.samplerBindings.count(uniform.name)) {
                    interface.samplerBindings[uniform.name] = nextSampler++;
                }
            } else {
                const bool known = std::any_of(
                    interface.blockUniforms.begin(), interface.blockUniforms.end(),
                    [&uniform](const GLSLVariable &other) { return other.name == uniform.name; });
                if (!known) interface.blockUniforms.push_back(uniform);
            }
        }
    }
    return interface;
}

/* MARK: - Translation */

static std::string uniformBlock(const std::vector<GLSLVariable> &uniforms) {
    std::string members;
    for (size_t index = 0; index < uniforms.size(); index++) {
        if (index > 0) members += " ";
        members += uniforms[index].declaration() + ";";
    }
    return "layout(std140, set = 0, binding = 0) uniform KivyUniforms { " + members + " };";
}

static int lookup(const std::map<std::string, int> &table, const std::string &name, int fallback) {
    auto found = table.find(name);
    return found == table.end() ? fallback : found->second;
}

std::string glslTranslate(const GLSLInterface &interface, const GLSLShaderSource &shader, GLSLStage stage) {
    std::string body = shader.text;

    /* The block goes where the stage's first plain uniform was declared. */
    size_t firstUniform = std::string::npos;
    for (const GLSLDeclaration &declaration : shader.declarations) {
        if (declaration.storage != GLSLStorage::Uniform) continue;
        const bool plain = std::any_of(
            declaration.variables.begin(), declaration.variables.end(),
            [](const GLSLVariable &variable) { return !glslInfo(variable.type).isSampler; });
        if (plain) {
            firstUniform = declaration.begin;
            break;
        }
    }

    /* Replace back to front, so earlier ranges stay valid. */
    for (auto declaration = shader.declarations.rbegin(); declaration != shader.declarations.rend(); ++declaration) {
        std::vector<std::string> lines;
        for (const GLSLVariable &variable : declaration->variables) {
            switch (declaration->storage) {
            case GLSLStorage::Attribute:
                lines.push_back(
                    "layout(location = " + std::to_string(lookup(interface.attributeLocations, variable.name, 0)) +
                    ") in " + variable.declaration() + ";");
                break;
            case GLSLStorage::Varying:
                lines.push_back(
                    "layout(location = " + std::to_string(lookup(interface.varyingLocations, variable.name, 0)) +
                    ") " + (stage == GLSLStage::Vertex ? "out " : "in ") + variable.declaration() + ";");
                break;
            case GLSLStorage::Uniform:
                if (glslInfo(variable.type).isSampler) {
                    lines.push_back(
                        "layout(set = 0, binding = " +
                        std::to_string(lookup(interface.samplerBindings, variable.name, 1)) + ") uniform " +
                        variable.declaration() + ";");
                }
                /* Else it is in the block. */
                break;
            }
        }
        if (declaration->begin == firstUniform && !interface.blockUniforms.empty()) {
            lines.insert(lines.begin(), uniformBlock(interface.blockUniforms));
        }
        std::string replacement;
        for (size_t index = 0; index < lines.size(); index++) {
            if (index > 0) replacement += " ";
            replacement += lines[index];
        }
        body.replace(declaration->begin, declaration->end - declaration->begin, replacement);
    }

    std::string out = "#version 450\n";
    out += "#define texture2D texture\n";
    out += "#define texture2DProj textureProj\n";
    out += "#define textureCube texture\n";
    if (stage == GLSLStage::Vertex) {
        out += "#define main kivy_main\n";
        out += "#line 1\n";
        out += body;
        out += "\n#undef main\n";
        out += "void main() {\n";
        out += "    gl_PointSize = 1.0;\n";
        out += "    kivy_main();\n";
        out += "    gl_Position.z = (gl_Position.z + gl_Position.w) * 0.5;\n";
        out += "}\n";
    } else {
        if (body.find("gl_FragData") != std::string::npos) {
            out += "layout(location = 0) out vec4 kivy_FragData[1];\n";
            out += "#define gl_FragData kivy_FragData\n";
        } else {
            out += "layout(location = 0) out vec4 kivy_FragColor;\n";
            out += "#define gl_FragColor kivy_FragColor\n";
        }
        out += "#line 1\n";
        out += body;
    }
    return out;
}

/* MARK: - Block layout */

GLSLBlockLayout::GLSLBlockLayout(const std::vector<GLSLVariable> &uniforms) {
    int offset = 0;
    for (const GLSLVariable &uniform : uniforms) {
        const GLSLTypeInfo &info = glslInfo(uniform.type);
        /* std140 base alignment and size of one value. */
        int alignment, valueSize;
        if (info.columns > 1) {
            alignment = 16;
            valueSize = 16 * info.columns;
        } else if (info.components == 1) {
            alignment = 4;
            valueSize = 4;
        } else if (info.components == 2) {
            alignment = 8;
            valueSize = 8;
        } else if (info.components == 3) {
            alignment = 16;
            valueSize = 12;
        } else {
            alignment = 16;
            valueSize = 16;
        }
        int stride = valueSize;
        if (uniform.arraySize >= 0) {
            alignment = std::max(alignment, 16);
            stride = (valueSize + 15) / 16 * 16;
            valueSize = stride * uniform.count();
        }
        offset = (offset + alignment - 1) / alignment * alignment;
        members.push_back({uniform, offset, stride});
        offset += valueSize;
    }
    size = std::max(16, (offset + 15) / 16 * 16);
}

}  // namespace vkgl
