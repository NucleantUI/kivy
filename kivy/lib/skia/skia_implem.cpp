/*
 * skia_implem.cpp - see skia_implem.h.
 */

#include "skia_implem.h"

#include "include/codec/SkCodec.h"
#include "include/codec/SkEncodedOrigin.h"
#include "include/core/SkCanvas.h"
#include "include/core/SkM44.h"
#include "include/core/SkRect.h"
#include "include/core/SkShader.h"
#include "include/core/SkColorSpace.h"
#include "include/core/SkData.h"
#include "include/core/SkFont.h"
#include "include/core/SkFontMetrics.h"
#include "include/core/SkFontMgr.h"
#include "include/core/SkImage.h"
#include "include/core/SkPaint.h"
#include "include/core/SkPixmap.h"
#include "include/core/SkStream.h"
#include "include/core/SkString.h"
#include "include/core/SkSurface.h"
#include "include/core/SkTypeface.h"
#include "include/effects/SkRuntimeEffect.h"
#include "include/encode/SkJpegEncoder.h"
#include "include/encode/SkPngEncoder.h"
#include "include/encode/SkWebpEncoder.h"
#include "include/gpu/MutableTextureState.h"
#include "include/gpu/ganesh/GrBackendSurface.h"
#include "include/gpu/ganesh/GrDirectContext.h"
#include "include/gpu/ganesh/SkSurfaceGanesh.h"
#include "include/gpu/ganesh/vk/GrVkBackendSurface.h"
#include "include/gpu/ganesh/vk/GrVkDirectContext.h"
#include "include/gpu/ganesh/vk/GrVkTypes.h"
#include "include/gpu/vk/VulkanBackendContext.h"
#include "include/gpu/vk/VulkanExtensions.h"
#include "include/gpu/vk/VulkanMutableTextureState.h"
#include "include/ports/SkFontMgr_empty.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>
#include <unordered_map>
#include <unordered_set>

namespace {

/* MARK: - State */

std::string g_error;

bool fail(const std::string &message) {
    g_error = message;
    return false;
}

kvskia_backend g_backend{};
bool g_hasBackend = false;

/* Skia's context on the backend's Vulkan device. */
struct Gpu {
    sk_sp<GrDirectContext> context;
    skgpu::VulkanExtensions extensions;
    uint32_t queueFamily = 0;
};

Gpu *g_gpu = nullptr;
/* The device is there and Skia could not use it: not tried again. */
bool g_gpuFailed = false;

/* What the backend keeps with a texture's image: that image as a Skia
   surface. The backend releases it (releaseDrawer) before it destroys the
   image. */
struct Drawer {
    sk_sp<SkSurface> surface;
    GrBackendTexture target;
};

std::unordered_set<Drawer *> &drawers() {
    static std::unordered_set<Drawer *> set;
    return set;
}

void releaseDrawer(void *pointer) {
    Drawer *drawer = static_cast<Drawer *>(pointer);
    drawers().erase(drawer);
    drawer->surface.reset();
    if (g_gpu) {
        /* Ganesh keeps its view and framebuffer of the image until the work
           that used them is done; the image is destroyed right after this
           returns. */
        g_gpu->context->flushAndSubmit(GrSyncCpu::kYes);
        g_gpu->context->performDeferredCleanup(std::chrono::milliseconds(0));
    }
    delete drawer;
}

/* The backend is about to destroy its device. */
void shutdownGpu() {
    if (!g_gpu) return;
    for (Drawer *drawer : drawers()) drawer->surface.reset();
    g_gpu->context->flushAndSubmit(GrSyncCpu::kYes);
    g_gpu->context->releaseResourcesAndAbandonContext();
    delete g_gpu;
    g_gpu = nullptr;
}

Gpu *gpu() {
    if (g_gpu) return g_gpu;
    if (!g_hasBackend) {
        fail("Skia was given no Vulkan backend to draw into");
        return nullptr;
    }
    if (g_gpuFailed) return nullptr;

    kvskia_vulkan vulkan{};
    if (!g_backend.vulkan(&vulkan)) {
        /* Not a failure to remember: the backend may not be up yet. */
        fail("the Vulkan backend is not up");
        return nullptr;
    }
    VkInstance instance = static_cast<VkInstance>(vulkan.instance);
    VkPhysicalDevice physicalDevice = static_cast<VkPhysicalDevice>(vulkan.physical_device);
    VkDevice device = static_cast<VkDevice>(vulkan.device);
    VkQueue queue = static_cast<VkQueue>(vulkan.queue);
    auto getInstanceProc = reinterpret_cast<PFN_vkGetInstanceProcAddr>(vulkan.get_instance_proc_addr);
    if (!instance || !physicalDevice || !device || !queue || !getInstanceProc) {
        g_gpuFailed = true;
        fail("the Vulkan backend gave no device");
        return nullptr;
    }
    auto getDeviceProc =
        reinterpret_cast<PFN_vkGetDeviceProcAddr>(getInstanceProc(instance, "vkGetDeviceProcAddr"));
    if (!getDeviceProc) {
        g_gpuFailed = true;
        fail("vkGetDeviceProcAddr was not found");
        return nullptr;
    }
    skgpu::VulkanGetProc getProc =
        [getInstanceProc, getDeviceProc](const char *name, VkInstance instance, VkDevice device) {
            if (device != VK_NULL_HANDLE) return getDeviceProc(device, name);
            return getInstanceProc(instance, name);
        };

    Gpu *made = new Gpu();
    made->queueFamily = vulkan.queue_family_index;
    /* Skia has to be told exactly what the device was made with. */
    made->extensions.init(
        getProc, instance, physicalDevice, vulkan.instance_extension_count, vulkan.instance_extensions,
        vulkan.device_extension_count, vulkan.device_extensions);

    skgpu::VulkanBackendContext backend;
    backend.fInstance = instance;
    backend.fPhysicalDevice = physicalDevice;
    backend.fDevice = device;
    backend.fQueue = queue;
    backend.fGraphicsQueueIndex = vulkan.queue_family_index;
    /* 1.1 is Skia's minimum, and all it is allowed here: what it would use
       of later versions the device was not asked for. */
    backend.fMaxAPIVersion = VK_API_VERSION_1_1;
    backend.fVkExtensions = &made->extensions;
    backend.fGetProc = getProc;
    /* No device features: none are assumed. */

    made->context = GrDirectContexts::MakeVulkan(backend);
    if (!made->context) {
        delete made;
        g_gpuFailed = true;
        fail("Skia could not make its context on the Vulkan device");
        return nullptr;
    }
    g_gpu = made;
    g_backend.at_shutdown(shutdownGpu);
    return g_gpu;
}

/* MARK: - Drawing into a texture */

/* Skia's pixels are premultiplied by alpha; Kivy blends its textures as
   straight alpha. What was drawn (`ink`, premultiplied) is put into the
   texture through this, with kSrc: the color divided by the alpha, and
   where there is no ink `fill` at alpha 0. A texel beside the ink then
   holds the ink's color too, and a texture sampled between its texels (a
   label drawn half a pixel off, scaled or turned) keeps its color to the
   edge in place of fading to black. */
sk_sp<SkRuntimeEffect> straightAlpha() {
    static sk_sp<SkRuntimeEffect> effect;
    static bool tried = false;
    if (!tried) {
        tried = true;
        effect = SkRuntimeEffect::MakeForShader(SkString(
            "uniform shader ink;"
            "uniform half3 fill;"
            "half4 main(float2 at) {"
            "    half4 color = ink.eval(at);"
            "    return color.a > 0.0 ? half4(color.rgb / color.a, color.a) : half4(fill, 0.0);"
            "}")).effect;
    }
    return effect;
}

/* Begins a draw into `texture` and returns its surface; endDraw follows. */
Drawer *beginDraw(uint32_t texture, int width, int height) {
    Gpu *gpu = ::gpu();
    if (!gpu) return nullptr;

    kvskia_image image{};
    if (!g_backend.draw_begin(texture, width, height, &image)) {
        fail("no texture " + std::to_string(texture) + " to draw into");
        return nullptr;
    }
    Drawer *drawer = static_cast<Drawer *>(g_backend.drawer(texture));
    if (!drawer) {
        GrVkImageInfo info;
        info.fImage = (VkImage)image.image;
        info.fImageTiling = VK_IMAGE_TILING_OPTIMAL;
        info.fImageLayout = (VkImageLayout)image.layout;
        info.fFormat = (VkFormat)image.format;
        info.fImageUsageFlags = image.usage;
        info.fSampleCount = 1;
        info.fLevelCount = 1;
        /* The family that owns it: the image is not shared between queues. */
        info.fCurrentQueueFamily = gpu->queueFamily;
        info.fSharingMode = VK_SHARING_MODE_EXCLUSIVE;

        drawer = new Drawer();
        drawer->target = GrBackendTextures::MakeVk(image.width, image.height, info);
        SkSurfaceProps properties;
        drawer->surface = SkSurfaces::WrapBackendTexture(
            gpu->context.get(), drawer->target, kTopLeft_GrSurfaceOrigin, 1, kRGBA_8888_SkColorType, nullptr,
            &properties);
        if (!drawer->surface) {
            delete drawer;
            g_backend.draw_end(texture, image.layout, 0);
            fail("Skia could not wrap the image of texture " + std::to_string(texture));
            return nullptr;
        }
        drawers().insert(drawer);
        g_backend.set_drawer(texture, drawer, releaseDrawer);
    }
    /* Where the backend left the image since Skia last saw it. */
    GrBackendTextures::SetVkImageLayout(&drawer->target, (VkImageLayout)image.layout);
    return drawer;
}

bool endDraw(uint32_t texture, Drawer *drawer, bool mipmaps) {
    const VkImageLayout layout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL;
    skgpu::MutableTextureState state = skgpu::MutableTextureStates::MakeVulkan(layout, VK_QUEUE_FAMILY_IGNORED);
    g_gpu->context->flush(drawer->surface.get(), GrFlushInfo(), &state);
    /* On the backend's queue, after what it submitted in draw_begin and
       before what it records next. */
    bool submitted = g_gpu->context->submit(GrSyncCpu::kNo);
    g_backend.draw_end(texture, (uint32_t)layout, mipmaps ? 1 : 0);
    return submitted || fail("Skia could not submit its drawing");
}

/* MARK: - Fonts */

sk_sp<SkFontMgr> fontManager() {
    /* FreeType on every platform: Kivy names fonts by their file, and the
       same file then gives the same text everywhere. */
    static sk_sp<SkFontMgr> manager = SkFontMgr_New_Custom_Empty();
    return manager;
}

bool makeFont(const kvskia_font &spec, SkFont *out) {
    static std::unordered_map<std::string, sk_sp<SkTypeface>> typefaces;
    if (!spec.path || !spec.path[0]) return fail("no font file given");
    sk_sp<SkTypeface> typeface;
    auto found = typefaces.find(spec.path);
    if (found != typefaces.end()) {
        typeface = found->second;
    } else {
        typeface = fontManager()->makeFromFile(spec.path, 0);
        if (!typeface) return fail(std::string("cannot read the font ") + spec.path);
        typefaces.emplace(spec.path, typeface);
    }
    SkFont font(typeface, std::max(1.0f, spec.size));
    font.setEdging(spec.antialias ? SkFont::Edging::kAntiAlias : SkFont::Edging::kAlias);
    switch (spec.hinting) {
        case 0: font.setHinting(SkFontHinting::kNone); break;
        case 1: font.setHinting(SkFontHinting::kSlight); break;
        case 3: font.setHinting(SkFontHinting::kFull); break;
        default: font.setHinting(SkFontHinting::kNormal); break;
    }
    *out = font;
    return true;
}

/* Whole pixels, both positive. */
void ascentDescent(const SkFont &font, float *ascent, float *descent) {
    SkFontMetrics metrics;
    font.getMetrics(&metrics);
    *ascent = std::ceil(-metrics.fAscent);
    *descent = std::ceil(metrics.fDescent);
}

SkColor4f colorOf(const float rgba[4]) { return SkColor4f{rgba[0], rgba[1], rgba[2], rgba[3]}; }

/* Draws `run` and returns its box: what its extents measure. */
SkRect drawRun(SkCanvas *canvas, const kvskia_text_run &run) {
    SkFont font;
    if (!run.utf8 || !makeFont(run.font, &font)) return SkRect::MakeEmpty();
    float ascent, descent;
    ascentDescent(font, &ascent, &descent);
    const bool antialias = run.font.antialias != 0;
    const float outline = std::round(std::max(0.0f, run.font.outline_width));
    const float x = run.x + outline;
    const float baseline = run.y + outline + ascent;
    const SkColor4f color = colorOf(run.color);

    if (outline > 0) {
        /* As the SDL provider: the outline in its own color at the text's
           alpha, the text over it. */
        SkPaint paint;
        paint.setColor4f(SkColor4f{run.outline_color[0], run.outline_color[1], run.outline_color[2], color.fA});
        paint.setStyle(SkPaint::kStrokeAndFill_Style);
        paint.setStrokeWidth(2 * outline);
        paint.setStrokeJoin(SkPaint::kRound_Join);
        paint.setAntiAlias(antialias);
        canvas->drawSimpleText(run.utf8, run.length, SkTextEncoding::kUTF8, x, baseline, font, paint);
    }
    SkPaint paint;
    paint.setColor4f(color);
    paint.setAntiAlias(antialias);
    canvas->drawSimpleText(run.utf8, run.length, SkTextEncoding::kUTF8, x, baseline, font, paint);

    const float advance = font.measureText(run.utf8, run.length, SkTextEncoding::kUTF8);
    const SkRect box =
        SkRect::MakeXYWH(run.x, run.y, std::ceil(advance) + 2 * outline, ascent + descent + 2 * outline);
    if (!run.font.underline && !run.font.strikethrough) return box;
    SkFontMetrics metrics;
    font.getMetrics(&metrics);
    const float fallback = std::max(1.0f, run.font.size / 14);
    /* Whole rows, as SDL_ttf draws them. */
    auto bar = [&](float position, float thickness) {
        SkPaint rect;
        rect.setColor4f(color);
        rect.setAntiAlias(false);
        canvas->drawRect(
            SkRect::MakeXYWH(x, std::round(baseline + position), advance, std::max(1.0f, std::round(thickness))),
            rect);
    };
    if (run.font.underline) {
        const bool hasThickness = metrics.fFlags & SkFontMetrics::kUnderlineThicknessIsValid_Flag;
        const bool hasPosition = metrics.fFlags & SkFontMetrics::kUnderlinePositionIsValid_Flag;
        const float thickness = hasThickness ? metrics.fUnderlineThickness : fallback;
        bar(hasPosition ? metrics.fUnderlinePosition : thickness, thickness);
    }
    if (run.font.strikethrough) {
        const bool hasThickness = metrics.fFlags & SkFontMetrics::kStrikeoutThicknessIsValid_Flag;
        const bool hasPosition = metrics.fFlags & SkFontMetrics::kStrikeoutPositionIsValid_Flag;
        const float thickness = hasThickness ? metrics.fStrikeoutThickness : fallback;
        bar(hasPosition ? metrics.fStrikeoutPosition : -ascent * 0.3f, thickness);
    }
    return box;
}

/* MARK: - Images */

std::unique_ptr<SkCodec> codecOf(const void *data, size_t length) {
    if (!data || !length) {
        fail("no image data");
        return nullptr;
    }
    /* Not copied: the codec does not outlive the call it is made in. */
    std::unique_ptr<SkCodec> codec = SkCodec::MakeFromData(SkData::MakeWithoutCopy(data, length));
    if (!codec) fail("not an image Skia can decode");
    return codec;
}

/* The decoded image as straight-alpha RGBA, upright. */
sk_sp<SkImage> decode(SkCodec &codec) {
    SkImageInfo info = codec.getInfo()
                           .makeColorType(kRGBA_8888_SkColorType)
                           .makeAlphaType(kUnpremul_SkAlphaType)
                           .makeColorSpace(nullptr);
    auto [image, result] = codec.getImage(info);
    /* A truncated file still gives the rows it holds. */
    if (!image || (result != SkCodec::kSuccess && result != SkCodec::kIncompleteInput)) {
        fail(std::string("Skia could not decode the image: ") + SkCodec::ResultToString(result));
        return nullptr;
    }
    return image;
}

}  // namespace

/* MARK: - The C api */

extern "C" {

void kvskia_set_backend(const kvskia_backend *backend) {
    g_hasBackend = backend && backend->vulkan && backend->draw_begin && backend->draw_end && backend->drawer &&
                   backend->set_drawer && backend->at_shutdown;
    if (g_hasBackend) g_backend = *backend;
}

int kvskia_gpu_available(void) { return gpu() ? 1 : 0; }

const char *kvskia_last_error(void) { return g_error.c_str(); }

int kvskia_text_extents(const kvskia_font *spec, const char *utf8, size_t length, kvskia_extents *out) {
    SkFont font;
    if (!spec || !out || !makeFont(*spec, &font)) return 0;
    float ascent, descent;
    ascentDescent(font, &ascent, &descent);
    const float outline = std::round(std::max(0.0f, spec->outline_width));
    SkRect ink = SkRect::MakeEmpty();
    float advance = 0;
    if (utf8 && length) advance = font.measureText(utf8, length, SkTextEncoding::kUTF8, &ink);
    out->width = (int)(std::ceil(advance) + 2 * outline);
    out->height = (int)(ascent + descent + 2 * outline);
    if (ink.isEmpty()) {
        out->ink_top = out->ink_bottom = 0;
    } else {
        /* The baseline is one outline and one ascent below the top. */
        out->ink_top = (int)std::floor(ascent + ink.fTop);
        out->ink_bottom = (int)std::ceil(ascent + ink.fBottom + 2 * outline);
    }
    return 1;
}

int kvskia_font_metrics(const kvskia_font *spec, int *ascent, int *descent) {
    SkFont font;
    if (!spec || !makeFont(*spec, &font)) return 0;
    float up, down;
    ascentDescent(font, &up, &down);
    if (ascent) *ascent = (int)up;
    if (descent) *descent = (int)down;
    return 1;
}

int kvskia_draw_text(
    uint32_t texture, int width, int height, int mipmaps, const kvskia_text_run *runs, size_t count) {
    sk_sp<SkRuntimeEffect> straight = straightAlpha();
    if (!straight) return fail("Skia could not compile its straight alpha shader");
    Drawer *drawer = beginDraw(texture, width, height);
    if (!drawer) return 0;

    /* The runs are blended together off screen, premultiplied as Skia
       draws. */
    sk_sp<SkSurface> scratch = SkSurfaces::RenderTarget(
        g_gpu->context.get(), skgpu::Budgeted::kYes,
        SkImageInfo::Make(width, height, kRGBA_8888_SkColorType, kPremul_SkAlphaType));
    if (!scratch) {
        endDraw(texture, drawer, false);
        return fail("Skia could not make the surface the text is drawn on");
    }
    scratch->getCanvas()->clear(SK_ColorTRANSPARENT);
    std::vector<SkRect> boxes(count);
    for (size_t index = 0; index < count; index++) boxes[index] = drawRun(scratch->getCanvas(), runs[index]);
    sk_sp<SkShader> ink = scratch->makeImageSnapshot()->makeShader(SkSamplingOptions());

    /* Then put into the texture in place of what it held: all of it, and
       each run's box again with that run's own color around its ink (the
       outline's, when it has one), as the SDL provider's runs come. */
    SkCanvas *canvas = drawer->surface->getCanvas();
    int saved = canvas->save();
    canvas->resetMatrix();
    auto put = [&](const SkRect &where, const float *fill) {
        SkRuntimeShaderBuilder builder(straight);
        builder.child("ink") = ink;
        builder.uniform("fill") = SkV3{fill[0], fill[1], fill[2]};
        SkPaint paint;
        paint.setShader(builder.makeShader());
        paint.setBlendMode(SkBlendMode::kSrc);
        canvas->drawRect(where, paint);
    };
    const float none[3] = {0, 0, 0};
    put(SkRect::MakeIWH(width, height), none);
    for (size_t index = 0; index < count; index++) {
        if (boxes[index].isEmpty()) continue;
        put(boxes[index], runs[index].font.outline_width >= 0.5f ? runs[index].outline_color : runs[index].color);
    }
    canvas->restoreToCount(saved);

    return endDraw(texture, drawer, mipmaps != 0) ? 1 : 0;
}

int kvskia_image_size(const void *data, size_t length, int *width, int *height) {
    std::unique_ptr<SkCodec> codec = codecOf(data, length);
    if (!codec) return 0;
    SkISize size = codec->dimensions();
    if (SkEncodedOriginSwapsWidthHeight(codec->getOrigin())) size = {size.height(), size.width()};
    if (width) *width = size.width();
    if (height) *height = size.height();
    return 1;
}

int kvskia_draw_image(
    uint32_t texture, int width, int height, int mipmaps, int x, int y, const void *data, size_t length) {
    std::unique_ptr<SkCodec> codec = codecOf(data, length);
    if (!codec) return 0;
    sk_sp<SkImage> image = decode(*codec);
    SkPixmap pixels;
    if (!image || !image->peekPixels(&pixels)) return 0;

    Drawer *drawer = beginDraw(texture, width, height);
    if (!drawer) return 0;
    SkCanvas *canvas = drawer->surface->getCanvas();
    canvas->clear(SK_ColorTRANSPARENT);
    /* The pixels are straight alpha and have to arrive as they are: handed
       over as if premultiplied, Skia copies them without touching them. */
    bool written = canvas->writePixels(
        pixels.info().makeAlphaType(kPremul_SkAlphaType), pixels.addr(), pixels.rowBytes(), x, y);
    bool ended = endDraw(texture, drawer, mipmaps != 0);
    if (!written) return fail("Skia could not write the image into the texture");
    return ended ? 1 : 0;
}

int kvskia_image_pixels(const void *data, size_t length, void *out, size_t out_length) {
    std::unique_ptr<SkCodec> codec = codecOf(data, length);
    if (!codec || !out) return 0;
    sk_sp<SkImage> image = decode(*codec);
    if (!image) return 0;
    const size_t rowBytes = (size_t)image->width() * 4;
    if (out_length != rowBytes * (size_t)image->height()) return fail("wrong size for the image's pixels");
    SkImageInfo info =
        SkImageInfo::Make(image->width(), image->height(), kRGBA_8888_SkColorType, kUnpremul_SkAlphaType);
    if (!image->readPixels(nullptr, info, out, rowBytes, 0, 0)) {
        return fail("Skia could not read the decoded pixels");
    }
    return 1;
}

int kvskia_encode_image(
    const char *format, const void *pixels, int width, int height, int channels, int flipped, int quality,
    void **out, size_t *out_length) {
    if (!format || !pixels || !out || !out_length || width <= 0 || height <= 0 || (channels != 3 && channels != 4)) {
        return fail("nothing to encode");
    }
    /* Skia has no 3-byte pixels, and the first row has to come first. */
    const size_t rowBytes = (size_t)width * 4;
    std::vector<uint8_t> rgba(rowBytes * (size_t)height);
    const uint8_t *source = static_cast<const uint8_t *>(pixels);
    for (int y = 0; y < height; y++) {
        const uint8_t *from = source + (size_t)(flipped ? height - 1 - y : y) * (size_t)width * (size_t)channels;
        uint8_t *to = rgba.data() + (size_t)y * rowBytes;
        if (channels == 4) {
            memcpy(to, from, rowBytes);
            continue;
        }
        for (int x = 0; x < width; x++) {
            to[x * 4] = from[x * 3];
            to[x * 4 + 1] = from[x * 3 + 1];
            to[x * 4 + 2] = from[x * 3 + 2];
            to[x * 4 + 3] = 255;
        }
    }
    SkPixmap pixmap(
        SkImageInfo::Make(
            width, height, kRGBA_8888_SkColorType, channels == 4 ? kUnpremul_SkAlphaType : kOpaque_SkAlphaType),
        rgba.data(), rowBytes);
    quality = std::clamp(quality, 0, 100);

    const std::string name = format;
    SkDynamicMemoryWStream stream;
    bool encoded;
    if (name == "png") {
        encoded = SkPngEncoder::Encode(&stream, pixmap, SkPngEncoder::Options());
    } else if (name == "jpg" || name == "jpeg" || name == "jpe") {
        SkJpegEncoder::Options options;
        options.fQuality = quality;
        encoded = SkJpegEncoder::Encode(&stream, pixmap, options);
    } else if (name == "webp") {
        SkWebpEncoder::Options options;
        options.fQuality = (float)quality;
        encoded = SkWebpEncoder::Encode(&stream, pixmap, options);
    } else {
        return fail("Skia encodes png, jpg and webp, not " + name);
    }
    if (!encoded || stream.bytesWritten() == 0) return fail("Skia could not encode the image as " + name);

    void *memory = malloc(stream.bytesWritten());
    if (!memory) return fail("out of memory");
    *out_length = stream.bytesWritten();
    stream.copyTo(memory);
    *out = memory;
    return 1;
}

void kvskia_free(void *memory) { free(memory); }

}  // extern "C"
