/*
 * vkgl_images.cpp - textures, renderbuffers and framebuffers, and the calls
 * that write or read their pixels: glTexImage2D and friends, glClear,
 * glReadPixels.
 *
 * Every color image is RGBA8. GL's other upload formats (RGB, BGRA,
 * luminance, alpha, ...) are converted on the way in, which keeps sampling,
 * rendering into a texture (Kivy's Fbo) and reading back the same for all of
 * them.
 */

#include "vkgl_internal.h"

#include <algorithm>

namespace vkgl {

static VkImageSubresourceLayers colorLayers(int level) {
    return {VK_IMAGE_ASPECT_COLOR_BIT, (uint32_t)level, 0, 1};
}

/* MARK: - Textures */

void Context::texImage2D(
    GLenum target, GLint level, GLint internalFormat, GLsizei width, GLsizei height, GLint border,
    GLenum format, GLenum type, const void *pixels) {
    if (target != GL_TEXTURE_2D) return setError(GL_INVALID_ENUM);
    Texture *texture = boundTexture();
    if (!texture) return setError(GL_INVALID_OPERATION);
    if (width < 0 || height < 0 || level < 0 || border != 0 || width > kMaxTextureSize || height > kMaxTextureSize) {
        return setError(GL_INVALID_VALUE);
    }

    std::vector<uint8_t> rgba;
    if (level > 0) {
        /* Only into a chain glGenerateMipmap made. */
        Image *image = texture->image;
        if (!image || level >= image->levels || width != std::max(1, image->width >> level) ||
            height != std::max(1, image->height >> level)) {
            return;
        }
        if (pixels && unpackRGBA(pixels, width, height, format, type, rgba)) {
            upload(rgba.data(), *image, level, 0, 0, width, height);
        }
        return;
    }

    texture->internalFormat = (GLenum)internalFormat;
    if (width == 0 || height == 0) {
        retireImage(texture->image);
        texture->image = nullptr;
        return;
    }
    if (!texture->image || texture->image->width != width || texture->image->height != height ||
        texture->image->levels != 1) {
        retireImage(texture->image);
        texture->image = Image::create(device, width, height, kColorFormat, 1, kColorUsage, VK_IMAGE_ASPECT_COLOR_BIT);
        if (!texture->image) return setError(GL_OUT_OF_MEMORY);
    }
    Image &image = *texture->image;
    if (pixels) {
        if (!unpackRGBA(pixels, width, height, format, type, rgba)) return setError(GL_INVALID_ENUM);
        upload(rgba.data(), image, 0, 0, 0, width, height);
    } else {
        /* A texture specified without pixels starts transparent black, not
           with whatever the allocation held. */
        frame.endPass();
        VkCommandBuffer cmd = frame.begin();
        frame.transition(image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL);
        VkClearColorValue color{};
        VkImageSubresourceRange range{VK_IMAGE_ASPECT_COLOR_BIT, 0, (uint32_t)image.levels, 0, 1};
        vkCmdClearColorImage(cmd, image.image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, &color, 1, &range);
    }
}

void Context::texSubImage2D(
    GLenum target, GLint level, GLint x, GLint y, GLsizei width, GLsizei height, GLenum format, GLenum type,
    const void *pixels) {
    if (target != GL_TEXTURE_2D) return setError(GL_INVALID_ENUM);
    Texture *texture = boundTexture();
    Image *image = texture ? texture->image : nullptr;
    if (!image || level < 0 || level >= image->levels) return setError(GL_INVALID_OPERATION);
    const int levelWidth = std::max(1, image->width >> level);
    const int levelHeight = std::max(1, image->height >> level);
    if (x < 0 || y < 0 || width < 0 || height < 0 || x + width > levelWidth || y + height > levelHeight) {
        return setError(GL_INVALID_VALUE);
    }
    if (!pixels || width == 0 || height == 0) return;
    std::vector<uint8_t> rgba;
    if (!unpackRGBA(pixels, width, height, format, type, rgba)) return setError(GL_INVALID_ENUM);
    upload(rgba.data(), *image, level, x, y, width, height);
}

void Context::texParameter(GLenum target, GLenum pname, GLint value) {
    if (target != GL_TEXTURE_2D) return setError(GL_INVALID_ENUM);
    Texture *texture = boundTexture();
    if (!texture) return setError(GL_INVALID_OPERATION);
    switch (pname) {
    case GL_TEXTURE_MIN_FILTER: texture->minFilter = (GLenum)value; break;
    case GL_TEXTURE_MAG_FILTER: texture->magFilter = (GLenum)value; break;
    case GL_TEXTURE_WRAP_S: texture->wrapS = (GLenum)value; break;
    case GL_TEXTURE_WRAP_T: texture->wrapT = (GLenum)value; break;
    default: setError(GL_INVALID_ENUM); break;
    }
}

bool Context::getTexParameter(GLenum target, GLenum pname, GLint *out) {
    Texture *texture = boundTexture();
    if (target != GL_TEXTURE_2D || !texture) {
        setError(GL_INVALID_ENUM);
        return false;
    }
    switch (pname) {
    case GL_TEXTURE_MIN_FILTER: *out = (GLint)texture->minFilter; return true;
    case GL_TEXTURE_MAG_FILTER: *out = (GLint)texture->magFilter; return true;
    case GL_TEXTURE_WRAP_S: *out = (GLint)texture->wrapS; return true;
    case GL_TEXTURE_WRAP_T: *out = (GLint)texture->wrapT; return true;
    default:
        setError(GL_INVALID_ENUM);
        return false;
    }
}

/* One level of a color image from one transfer layout to the other. */
static void levelBarrier(VkCommandBuffer cmd, const Image &image, int level, VkImageLayout from, VkImageLayout to) {
    VkImageMemoryBarrier barrier{};
    barrier.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER;
    barrier.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
    barrier.dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
    barrier.oldLayout = from;
    barrier.newLayout = to;
    barrier.srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
    barrier.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
    barrier.image = image.image;
    barrier.subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, (uint32_t)level, 1, 0, 1};
    vkCmdPipelineBarrier(
        cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 0, nullptr, 0, nullptr, 1, &barrier);
}

/* The texture's full chain from its level 0, in a new image when it doesn't
   have one yet. */
void Context::generateMipmap(GLenum target) {
    if (target != GL_TEXTURE_2D) return setError(GL_INVALID_ENUM);
    Texture *texture = boundTexture();
    if (!texture || !texture->image) return setError(GL_INVALID_OPERATION);
    generateMipmapOf(*texture);
}

void Context::generateMipmapOf(Texture &owner) {
    Texture *texture = &owner;
    Image *source = texture->image;
    int levels = 1;
    while ((std::max(source->width, source->height) >> levels) > 0) levels++;
    if (levels <= 1) return;

    Image *image = source;
    if (source->levels != levels) {
        image = Image::create(
            device, source->width, source->height, kColorFormat, levels, kColorUsage, VK_IMAGE_ASPECT_COLOR_BIT);
        if (!image) return setError(GL_OUT_OF_MEMORY);
    }
    frame.endPass();
    VkCommandBuffer cmd = frame.begin();
    if (image != source) {
        frame.transition(*source, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL);
        frame.transition(*image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL);
        VkImageCopy region{};
        region.srcSubresource = colorLayers(0);
        region.dstSubresource = colorLayers(0);
        region.extent = {(uint32_t)source->width, (uint32_t)source->height, 1};
        vkCmdCopyImage(
            cmd, source->image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, image->image,
            VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &region);
        /* Whatever drew into the old image from outside draws into nothing
           now; it is released with it. */
        retireImage(source);
        texture->image = image;
    } else {
        frame.transition(*image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL);
    }
    /* Each level from the one above it: that one goes to TRANSFER_SRC, the
       rest of the chain stays TRANSFER_DST. */
    for (int level = 1; level < levels; level++) {
        levelBarrier(
            cmd, *image, level - 1, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL);
        VkImageBlit blit{};
        blit.srcSubresource = colorLayers(level - 1);
        blit.dstSubresource = colorLayers(level);
        blit.srcOffsets[1] = {std::max(1, image->width >> (level - 1)), std::max(1, image->height >> (level - 1)), 1};
        blit.dstOffsets[1] = {std::max(1, image->width >> level), std::max(1, image->height >> level), 1};
        vkCmdBlitImage(
            cmd, image->image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, image->image,
            VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &blit, VK_FILTER_LINEAR);
    }
    /* The last level is still TRANSFER_DST; bring it level with the rest. */
    levelBarrier(cmd, *image, levels - 1, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL);
    image->layout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
}

/* MARK: - Drawing from outside */

Image *Context::beginExternalDraw(GLuint name, int width, int height) {
    auto found = textures.find(name);
    if (found == textures.end()) return nullptr;
    Texture &texture = *found->second;
    if (!texture.image || texture.image->levels != 1) {
        if (texture.image) {
            width = texture.image->width;
            height = texture.image->height;
        }
        if (width <= 0 || height <= 0 || width > kMaxTextureSize || height > kMaxTextureSize) return nullptr;
        Image *image = Image::create(device, width, height, kColorFormat, 1, kColorUsage, VK_IMAGE_ASPECT_COLOR_BIT);
        if (!image) return nullptr;
        retireImage(texture.image);
        texture.image = image;
    }
    /* What was recorded so far (an upload into this texture, a pass that
       renders into it) is on the queue ahead of what comes from outside. */
    frame.submit();
    return texture.image;
}

void Context::endExternalDraw(GLuint name, VkImageLayout layout, bool mipmaps) {
    auto found = textures.find(name);
    if (found == textures.end() || !found->second->image) return;
    Texture &texture = *found->second;
    texture.image->layout = layout;
    if (mipmaps) generateMipmapOf(texture);
}

/* Tightly packed RGBA8 rows into `image`, recorded in the frame. */
bool Context::upload(const uint8_t *rgba, Image &image, int level, int x, int y, int width, int height) {
    ArenaSlot staging;
    if (!frame.arena.upload(rgba, (size_t)width * height * 4, 4, &staging)) {
        setError(GL_OUT_OF_MEMORY);
        return false;
    }
    frame.endPass();
    VkCommandBuffer cmd = frame.begin();
    frame.transition(image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL);
    VkBufferImageCopy region{};
    region.bufferOffset = staging.offset;
    region.imageSubresource = colorLayers(level);
    region.imageOffset = {x, y, 0};
    region.imageExtent = {(uint32_t)width, (uint32_t)height, 1};
    vkCmdCopyBufferToImage(cmd, staging.buffer, image.image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &region);
    return true;
}

/* MARK: - Pixel formats */

/* GL client pixels, as glTexImage2D reads them (unpack alignment and row
   length included), as tightly packed RGBA8. false for a format/type pair
   GLES2 doesn't have. */
bool Context::unpackRGBA(
    const void *pixels, int width, int height, GLenum format, GLenum type, std::vector<uint8_t> &out) {
    enum Kind { RGBA, BGRA, RGB, BGR, Luminance, Red, Alpha, LuminanceAlpha, RG, Short565, Short4444, Short5551 };
    Kind kind;
    int bytesPerPixel;
    if (type == GL_UNSIGNED_BYTE) {
        switch (format) {
        case GL_RGBA: kind = RGBA; bytesPerPixel = 4; break;
        case GL_BGRA: kind = BGRA; bytesPerPixel = 4; break;
        case GL_RGB: kind = RGB; bytesPerPixel = 3; break;
        case GL_BGR: kind = BGR; bytesPerPixel = 3; break;
        case GL_LUMINANCE_ALPHA: kind = LuminanceAlpha; bytesPerPixel = 2; break;
        case GL_RG: kind = RG; bytesPerPixel = 2; break;
        case GL_LUMINANCE: kind = Luminance; bytesPerPixel = 1; break;
        case GL_ALPHA: kind = Alpha; bytesPerPixel = 1; break;
        case GL_RED: kind = Red; bytesPerPixel = 1; break;
        default: return false;
        }
    } else if (format == GL_RGB && type == GL_UNSIGNED_SHORT_5_6_5) {
        kind = Short565;
        bytesPerPixel = 2;
    } else if (format == GL_RGBA && type == GL_UNSIGNED_SHORT_4_4_4_4) {
        kind = Short4444;
        bytesPerPixel = 2;
    } else if (format == GL_RGBA && type == GL_UNSIGNED_SHORT_5_5_5_1) {
        kind = Short5551;
        bytesPerPixel = 2;
    } else {
        return false;
    }

    const int rowPixels = unpackRowLength > 0 ? unpackRowLength : width;
    const size_t rowBytes = ((size_t)rowPixels * bytesPerPixel + unpackAlignment - 1) / unpackAlignment * unpackAlignment;
    const uint8_t *source = (const uint8_t *)pixels;
    out.assign((size_t)width * height * 4, 255);
    for (int row = 0; row < height; row++) {
        const uint8_t *s = source + (size_t)row * rowBytes;
        uint8_t *d = out.data() + (size_t)row * width * 4;
        switch (kind) {
        case RGBA:
            std::memcpy(d, s, (size_t)width * 4);
            break;
        case BGRA:
            for (int i = 0; i < width; i++) {
                d[i * 4] = s[i * 4 + 2];
                d[i * 4 + 1] = s[i * 4 + 1];
                d[i * 4 + 2] = s[i * 4];
                d[i * 4 + 3] = s[i * 4 + 3];
            }
            break;
        case RGB:
            for (int i = 0; i < width; i++) {
                d[i * 4] = s[i * 3];
                d[i * 4 + 1] = s[i * 3 + 1];
                d[i * 4 + 2] = s[i * 3 + 2];
            }
            break;
        case BGR:
            for (int i = 0; i < width; i++) {
                d[i * 4] = s[i * 3 + 2];
                d[i * 4 + 1] = s[i * 3 + 1];
                d[i * 4 + 2] = s[i * 3];
            }
            break;
        case Luminance:
            for (int i = 0; i < width; i++) {
                d[i * 4] = d[i * 4 + 1] = d[i * 4 + 2] = s[i];
            }
            break;
        case Red:
            for (int i = 0; i < width; i++) {
                d[i * 4] = s[i];
                d[i * 4 + 1] = 0;
                d[i * 4 + 2] = 0;
            }
            break;
        case Alpha:
            for (int i = 0; i < width; i++) {
                d[i * 4] = d[i * 4 + 1] = d[i * 4 + 2] = 0;
                d[i * 4 + 3] = s[i];
            }
            break;
        case LuminanceAlpha:
            for (int i = 0; i < width; i++) {
                d[i * 4] = d[i * 4 + 1] = d[i * 4 + 2] = s[i * 2];
                d[i * 4 + 3] = s[i * 2 + 1];
            }
            break;
        case RG:
            for (int i = 0; i < width; i++) {
                d[i * 4] = s[i * 2];
                d[i * 4 + 1] = s[i * 2 + 1];
                d[i * 4 + 2] = 0;
            }
            break;
        default:
            for (int i = 0; i < width; i++) {
                uint16_t v;
                std::memcpy(&v, s + i * 2, 2);
                unsigned r, g, b, a;
                if (kind == Short565) {
                    r = (v >> 11) * 255 / 31;
                    g = ((v >> 5) & 63) * 255 / 63;
                    b = (v & 31) * 255 / 31;
                    a = 255;
                } else if (kind == Short4444) {
                    r = (v >> 12) * 17;
                    g = ((v >> 8) & 15) * 17;
                    b = ((v >> 4) & 15) * 17;
                    a = (v & 15) * 17;
                } else {
                    r = (v >> 11) * 255 / 31;
                    g = ((v >> 6) & 31) * 255 / 31;
                    b = ((v >> 1) & 31) * 255 / 31;
                    a = (v & 1) * 255;
                }
                d[i * 4] = (uint8_t)r;
                d[i * 4 + 1] = (uint8_t)g;
                d[i * 4 + 2] = (uint8_t)b;
                d[i * 4 + 3] = (uint8_t)a;
            }
            break;
        }
    }
    return true;
}

/* MARK: - Samplers */

VkSampler Context::samplerFor(const Texture &texture, int levels) {
    const std::string key = std::to_string(texture.minFilter) + "-" + std::to_string(texture.magFilter) + "-" +
                            std::to_string(texture.wrapS) + "-" + std::to_string(texture.wrapT) + "-" +
                            std::to_string(levels);
    auto found = samplers.find(key);
    if (found != samplers.end()) return found->second;

    auto filter = [](GLenum value) {
        switch (value) {
        case GL_NEAREST:
        case GL_NEAREST_MIPMAP_NEAREST:
        case GL_NEAREST_MIPMAP_LINEAR: return VK_FILTER_NEAREST;
        default: return VK_FILTER_LINEAR;
        }
    };
    auto wrap = [](GLenum value) {
        switch (value) {
        case GL_CLAMP_TO_EDGE: return VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE;
        case GL_MIRRORED_REPEAT: return VK_SAMPLER_ADDRESS_MODE_MIRRORED_REPEAT;
        default: return VK_SAMPLER_ADDRESS_MODE_REPEAT;
        }
    };
    const GLenum minFilter = texture.minFilter;
    const bool mipmapped = minFilter == GL_NEAREST_MIPMAP_NEAREST || minFilter == GL_LINEAR_MIPMAP_NEAREST ||
                           minFilter == GL_NEAREST_MIPMAP_LINEAR || minFilter == GL_LINEAR_MIPMAP_LINEAR;
    VkSamplerCreateInfo info{};
    info.sType = VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO;
    info.magFilter = filter(texture.magFilter);
    info.minFilter = filter(minFilter);
    info.mipmapMode = (minFilter == GL_NEAREST_MIPMAP_LINEAR || minFilter == GL_LINEAR_MIPMAP_LINEAR)
                          ? VK_SAMPLER_MIPMAP_MODE_LINEAR
                          : VK_SAMPLER_MIPMAP_MODE_NEAREST;
    info.addressModeU = wrap(texture.wrapS);
    info.addressModeV = wrap(texture.wrapT);
    info.addressModeW = VK_SAMPLER_ADDRESS_MODE_REPEAT;
    info.minLod = 0;
    /* Without mipmap filtering, or without a chain, GL samples level 0.
       Vulkan picks min vs mag filter after clamping the LOD, so a cap of 0
       would always magnify; 0.25 still minifies, and nearest mip selection
       rounds it to level 0 (ANGLE does the same). */
    info.maxLod = mipmapped ? (float)(levels - 1) : 0.25f;
    if (!mipmapped) info.mipmapMode = VK_SAMPLER_MIPMAP_MODE_NEAREST;
    VkSampler sampler = VK_NULL_HANDLE;
    if (vkCreateSampler(device.device, &info, nullptr, &sampler) != VK_SUCCESS) return VK_NULL_HANDLE;
    samplers[key] = sampler;
    return sampler;
}

/* What an unbound or unspecified texture samples: GL's incomplete texture,
   opaque black. */
Image *Context::blankTexture() {
    if (blankImage) return blankImage;
    Image *image = Image::create(device, 1, 1, kColorFormat, 1, kColorUsage, VK_IMAGE_ASPECT_COLOR_BIT);
    if (!image) return nullptr;
    const uint8_t black[4] = {0, 0, 0, 255};
    upload(black, *image, 0, 0, 0, 1, 1);
    blankImage = image;
    return image;
}

/* MARK: - Renderbuffers */

Image *Context::makeDepthStencilImage(int width, int height) {
    return Image::create(
        device, width, height, device.depthStencilFormat, 1, VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT,
        VK_IMAGE_ASPECT_DEPTH_BIT | VK_IMAGE_ASPECT_STENCIL_BIT);
}

void Context::renderbufferStorage(GLenum target, GLenum internalFormat, GLsizei width, GLsizei height) {
    if (target != GL_RENDERBUFFER) return setError(GL_INVALID_ENUM);
    auto found = renderbuffers.find(boundRenderbuffer);
    if (found == renderbuffers.end()) return setError(GL_INVALID_OPERATION);
    if (width < 0 || height < 0 || width > kMaxTextureSize || height > kMaxTextureSize) {
        return setError(GL_INVALID_VALUE);
    }
    Renderbuffer &renderbuffer = *found->second;
    retireImage(renderbuffer.image);
    renderbuffer.image = nullptr;
    renderbuffer.internalFormat = internalFormat;
    if (width == 0 || height == 0) return;
    switch (internalFormat) {
    case GL_DEPTH_COMPONENT16:
    case GL_STENCIL_INDEX8:
    case GL_DEPTH24_STENCIL8_OES:
        renderbuffer.image = makeDepthStencilImage(width, height);
        break;
    case GL_RGBA4:
    case GL_RGB565:
    case GL_RGB5_A1:
    case GL_RGBA8:
    case GL_RGB8:
        renderbuffer.image =
            Image::create(device, width, height, kColorFormat, 1, kColorUsage, VK_IMAGE_ASPECT_COLOR_BIT);
        break;
    default:
        return setError(GL_INVALID_ENUM);
    }
    if (!renderbuffer.image) setError(GL_OUT_OF_MEMORY);
}

bool Context::getRenderbufferParameter(GLenum pname, GLint *out) {
    auto found = renderbuffers.find(boundRenderbuffer);
    if (found == renderbuffers.end()) {
        setError(GL_INVALID_OPERATION);
        return false;
    }
    const Renderbuffer &renderbuffer = *found->second;
    const Image *image = renderbuffer.image;
    const bool depthStencil = image && image->isDepthStencil();
    switch (pname) {
    case GL_RENDERBUFFER_WIDTH: *out = image ? image->width : 0; return true;
    case GL_RENDERBUFFER_HEIGHT: *out = image ? image->height : 0; return true;
    case GL_RENDERBUFFER_INTERNAL_FORMAT: *out = (GLint)renderbuffer.internalFormat; return true;
    case GL_RENDERBUFFER_RED_SIZE:
    case GL_RENDERBUFFER_GREEN_SIZE:
    case GL_RENDERBUFFER_BLUE_SIZE:
    case GL_RENDERBUFFER_ALPHA_SIZE: *out = (depthStencil || !image) ? 0 : 8; return true;
    case GL_RENDERBUFFER_DEPTH_SIZE: *out = depthStencil ? 24 : 0; return true;
    case GL_RENDERBUFFER_STENCIL_SIZE: *out = depthStencil ? 8 : 0; return true;
    default:
        setError(GL_INVALID_ENUM);
        return false;
    }
}

/* MARK: - Framebuffers */

void Context::framebufferTexture2D(GLenum target, GLenum attachment, GLenum textureTarget, GLuint texture, GLint) {
    if (target != GL_FRAMEBUFFER) return setError(GL_INVALID_ENUM);
    auto found = framebuffers.find(boundFramebuffer);
    if (found == framebuffers.end()) return setError(GL_INVALID_OPERATION);
    if (texture != 0 && textureTarget != GL_TEXTURE_2D) return setError(GL_INVALID_ENUM);
    Attachment value;
    if (texture != 0) {
        value.kind = Attachment::TextureKind;
        value.name = texture;
    }
    Framebuffer &framebuffer = *found->second;
    switch (attachment) {
    case GL_COLOR_ATTACHMENT0: framebuffer.color = value; break;
    case GL_DEPTH_ATTACHMENT: framebuffer.depth = value; break;
    case GL_STENCIL_ATTACHMENT: framebuffer.stencil = value; break;
    default: setError(GL_INVALID_ENUM); break;
    }
}

void Context::framebufferRenderbuffer(GLenum target, GLenum attachment, GLenum, GLuint renderbuffer) {
    if (target != GL_FRAMEBUFFER) return setError(GL_INVALID_ENUM);
    auto found = framebuffers.find(boundFramebuffer);
    if (found == framebuffers.end()) return setError(GL_INVALID_OPERATION);
    Attachment value;
    if (renderbuffer != 0) {
        value.kind = Attachment::RenderbufferKind;
        value.name = renderbuffer;
    }
    Framebuffer &framebuffer = *found->second;
    switch (attachment) {
    case GL_COLOR_ATTACHMENT0: framebuffer.color = value; break;
    case GL_DEPTH_ATTACHMENT: framebuffer.depth = value; break;
    case GL_STENCIL_ATTACHMENT: framebuffer.stencil = value; break;
    case GL_DEPTH_STENCIL_ATTACHMENT:
        framebuffer.depth = value;
        framebuffer.stencil = value;
        break;
    default: setError(GL_INVALID_ENUM); break;
    }
}

bool Context::getFramebufferAttachmentParameter(GLenum attachment, GLenum pname, GLint *out) {
    auto found = framebuffers.find(boundFramebuffer);
    if (found == framebuffers.end()) {
        setError(GL_INVALID_OPERATION);
        return false;
    }
    const Framebuffer &framebuffer = *found->second;
    const Attachment *value;
    switch (attachment) {
    case GL_COLOR_ATTACHMENT0: value = &framebuffer.color; break;
    case GL_DEPTH_ATTACHMENT: value = &framebuffer.depth; break;
    case GL_STENCIL_ATTACHMENT: value = &framebuffer.stencil; break;
    default:
        setError(GL_INVALID_ENUM);
        return false;
    }
    switch (pname) {
    case GL_FRAMEBUFFER_ATTACHMENT_OBJECT_TYPE:
        *out = value->kind == Attachment::TextureKind
                   ? GL_TEXTURE
                   : (value->kind == Attachment::RenderbufferKind ? GL_RENDERBUFFER : GL_NONE);
        return true;
    case GL_FRAMEBUFFER_ATTACHMENT_OBJECT_NAME:
        *out = (GLint)value->name;
        return true;
    case GL_FRAMEBUFFER_ATTACHMENT_TEXTURE_LEVEL:
    case GL_FRAMEBUFFER_ATTACHMENT_TEXTURE_CUBE_MAP_FACE:
        *out = 0;
        return true;
    default:
        setError(GL_INVALID_ENUM);
        return false;
    }
}

Image *Context::imageOf(const Attachment &attachment) {
    if (attachment.kind == Attachment::TextureKind) {
        auto found = textures.find(attachment.name);
        return found == textures.end() ? nullptr : found->second->image;
    }
    if (attachment.kind == Attachment::RenderbufferKind) {
        auto found = renderbuffers.find(attachment.name);
        return found == renderbuffers.end() ? nullptr : found->second->image;
    }
    return nullptr;
}

GLenum Context::checkFramebufferStatus(GLenum target) {
    if (target != GL_FRAMEBUFFER) {
        setError(GL_INVALID_ENUM);
        return 0;
    }
    auto found = framebuffers.find(boundFramebuffer);
    if (boundFramebuffer == 0 || found == framebuffers.end()) return GL_FRAMEBUFFER_COMPLETE;
    const Framebuffer &framebuffer = *found->second;
    if (framebuffer.color.kind == Attachment::None && framebuffer.depth.kind == Attachment::None &&
        framebuffer.stencil.kind == Attachment::None) {
        return GL_FRAMEBUFFER_INCOMPLETE_MISSING_ATTACHMENT;
    }
    Image *color = imageOf(framebuffer.color);
    if (!color || color->isDepthStencil()) {
        return framebuffer.color.kind == Attachment::None ? GL_FRAMEBUFFER_UNSUPPORTED
                                                          : GL_FRAMEBUFFER_INCOMPLETE_ATTACHMENT;
    }
    Image *depthStencil = imageOf(framebuffer.depth);
    if (!depthStencil) depthStencil = imageOf(framebuffer.stencil);
    if (depthStencil) {
        if (!depthStencil->isDepthStencil()) return GL_FRAMEBUFFER_INCOMPLETE_ATTACHMENT;
        if (depthStencil->width != color->width || depthStencil->height != color->height) {
            return GL_FRAMEBUFFER_INCOMPLETE_DIMENSIONS;
        }
    }
    return GL_FRAMEBUFFER_COMPLETE;
}

VkFramebuffer Context::makeVkFramebuffer(VkRenderPass pass, Image &color, Image *depthStencil) {
    VkImageView views[2] = {color.view, depthStencil ? depthStencil->view : VK_NULL_HANDLE};
    VkFramebufferCreateInfo info{};
    info.sType = VK_STRUCTURE_TYPE_FRAMEBUFFER_CREATE_INFO;
    info.renderPass = pass;
    info.attachmentCount = depthStencil ? 2 : 1;
    info.pAttachments = views;
    info.width = (uint32_t)color.width;
    info.height = (uint32_t)color.height;
    info.layers = 1;
    VkFramebuffer framebuffer = VK_NULL_HANDLE;
    if (vkCreateFramebuffer(device.device, &info, nullptr, &framebuffer) != VK_SUCCESS) return VK_NULL_HANDLE;
    return framebuffer;
}

/* The bound framebuffer, ready to render into; or the target of the direct
   part that stands in for it. */
bool Context::currentTarget(RenderTarget *out) {
    if (directTarget(*this, out)) return true;
    if (boundFramebuffer == 0) {
        if (!surface || !surface->color || !surface->depthStencil) return false;
        VkRenderPass pass = frame.renderPass(surface->color->format, surface->depthStencil->format);
        if (pass == VK_NULL_HANDLE) return false;
        if (surface->vkFramebuffer == VK_NULL_HANDLE) {
            surface->vkFramebuffer = makeVkFramebuffer(pass, *surface->color, surface->depthStencil);
        }
        if (surface->vkFramebuffer == VK_NULL_HANDLE) return false;
        out->color = surface->color;
        out->depthStencil = surface->depthStencil;
        out->framebuffer = surface->vkFramebuffer;
        out->renderPass = pass;
        return true;
    }
    if (checkFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) return false;
    auto found = framebuffers.find(boundFramebuffer);
    if (found == framebuffers.end()) return false;
    Framebuffer &framebuffer = *found->second;
    Image *color = imageOf(framebuffer.color);
    if (!color) return false;
    Image *depthStencil = imageOf(framebuffer.depth);
    if (!depthStencil) depthStencil = imageOf(framebuffer.stencil);
    VkRenderPass pass = frame.renderPass(color->format, depthStencil ? depthStencil->format : VK_FORMAT_UNDEFINED);
    if (pass == VK_NULL_HANDLE) return false;
    const uint64_t images[2] = {color->serial, depthStencil ? depthStencil->serial : 0};
    if (framebuffer.vkFramebuffer == VK_NULL_HANDLE || framebuffer.builtFor[0] != images[0] ||
        framebuffer.builtFor[1] != images[1]) {
        if (framebuffer.vkFramebuffer != VK_NULL_HANDLE) {
            const VkFramebuffer old = framebuffer.vkFramebuffer;
            const VkDevice owner = device.device;
            if (frame.passFramebuffer == old) frame.endPass();
            frame.retire([owner, old] { vkDestroyFramebuffer(owner, old, nullptr); });
        }
        framebuffer.vkFramebuffer = makeVkFramebuffer(pass, *color, depthStencil);
        framebuffer.builtFor[0] = images[0];
        framebuffer.builtFor[1] = images[1];
    }
    if (framebuffer.vkFramebuffer == VK_NULL_HANDLE) return false;
    out->color = color;
    out->depthStencil = depthStencil;
    out->framebuffer = framebuffer.vkFramebuffer;
    out->renderPass = pass;
    return true;
}

/* MARK: - Clear */

void Context::clear(GLbitfield mask) {
    RenderTarget target;
    if (!currentTarget(&target)) return setError(GL_INVALID_FRAMEBUFFER_OPERATION);
    VkClearAttachment attachments[2]{};
    uint32_t count = 0;
    if (mask & GL_COLOR_BUFFER_BIT) {
        VkClearAttachment &attachment = attachments[count++];
        attachment.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
        attachment.colorAttachment = 0;
        for (int i = 0; i < 4; i++) attachment.clearValue.color.float32[i] = clearColor[i];
    }
    if (target.depthStencil) {
        VkImageAspectFlags aspect = 0;
        if (mask & GL_DEPTH_BUFFER_BIT) aspect |= VK_IMAGE_ASPECT_DEPTH_BIT;
        if (mask & GL_STENCIL_BUFFER_BIT) aspect |= VK_IMAGE_ASPECT_STENCIL_BIT;
        if (aspect != 0) {
            VkClearAttachment &attachment = attachments[count++];
            attachment.aspectMask = aspect;
            attachment.clearValue.depthStencil = {1.0f, (uint32_t)clearStencil};
        }
    }
    VkClearRect clearRect{};
    if (count == 0 || !clipRect(target, &clearRect.rect)) return;
    clearRect.layerCount = 1;
    frame.beginPass(target);
    vkCmdClearAttachments(frame.commandBuffer, count, attachments, 1, &clearRect);
}

/* The scissor box when the test is on, else the whole target, cut to the
   target. GL's window y and the image's y count the same rows, so no flip,
   but for a target of the direct part, whose rows run the other way. */
bool Context::clipRect(const RenderTarget &target, VkRect2D *out) {
    const int height = target.color->height;
    int x0 = 0, y0 = 0, x1 = target.color->width, y1 = height;
    if (scissorTest) {
        const int left = (int)scissorBox[0] - target.originX, bottom = (int)scissorBox[1] - target.originY;
        const int right = left + (int)scissorBox[2], top = bottom + (int)scissorBox[3];
        x0 = std::max(x0, left);
        x1 = std::min(x1, right);
        y0 = std::max(y0, target.topDown ? height - top : bottom);
        y1 = std::min(y1, target.topDown ? height - bottom : top);
    }
    if (x1 <= x0 || y1 <= y0) return false;
    out->offset = {x0, y0};
    out->extent = {(uint32_t)(x1 - x0), (uint32_t)(y1 - y0)};
    return true;
}

/* MARK: - Read back */

void Context::readPixels(
    GLint x, GLint y, GLsizei width, GLsizei height, GLenum format, GLenum type, void *pixels) {
    if (width < 0 || height < 0) return setError(GL_INVALID_VALUE);
    if (type != GL_UNSIGNED_BYTE || (format != GL_RGBA && format != GL_RGB)) return setError(GL_INVALID_OPERATION);
    RenderTarget target;
    if (!currentTarget(&target)) return setError(GL_INVALID_FRAMEBUFFER_OPERATION);
    if (!pixels || width == 0 || height == 0) return;
    Image &image = *target.color;
    /* In the target's own pixels, GL's rows counting from the bottom. */
    x -= target.originX;
    y -= target.originY;
    const int x0 = std::max(0, (int)x), y0 = std::max(0, (int)y);
    const int x1 = std::min(image.width, (int)x + (int)width), y1 = std::min(image.height, (int)y + (int)height);
    if (x1 <= x0 || y1 <= y0) return;
    const int copyWidth = x1 - x0, copyHeight = y1 - y0;
    const VkDeviceSize byteCount = (VkDeviceSize)copyWidth * copyHeight * 4;

    ArenaSlot slot;
    if (!frame.arena.allocate(byteCount, 4, &slot)) return setError(GL_OUT_OF_MEMORY);
    frame.endPass();
    VkCommandBuffer cmd = frame.begin();
    frame.transition(image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL);
    VkBufferImageCopy region{};
    region.bufferOffset = slot.offset;
    region.imageSubresource = colorLayers(0);
    region.imageOffset = {x0, target.topDown ? image.height - y1 : y0, 0};
    region.imageExtent = {(uint32_t)copyWidth, (uint32_t)copyHeight, 1};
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
    frame.submit();

    const int components = format == GL_RGBA ? 4 : 3;
    const size_t rowBytes = ((size_t)width * components + packAlignment - 1) / packAlignment * packAlignment;
    const uint8_t *source = slot.pointer;
    uint8_t *destination = (uint8_t *)pixels;
    for (int row = 0; row < copyHeight; row++) {
        /* GL's row `y0 + row`: the copy has it last when the target's rows
           run from the top. */
        const uint8_t *s = source + (size_t)(target.topDown ? copyHeight - 1 - row : row) * copyWidth * 4;
        uint8_t *d = destination + (size_t)(y0 - y + row) * rowBytes + (size_t)(x0 - x) * components;
        if (components == 4) {
            std::memcpy(d, s, (size_t)copyWidth * 4);
        } else {
            for (int i = 0; i < copyWidth; i++) {
                d[i * 3] = s[i * 4];
                d[i * 3 + 1] = s[i * 4 + 1];
                d[i * 3 + 2] = s[i * 4 + 2];
            }
        }
    }
}

}  // namespace vkgl
