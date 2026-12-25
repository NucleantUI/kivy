/*
 * _window_vulkan_macos.m - macOS implementation of _window_vulkan_implem.h.
 *
 * AppKit, driven as a poll: kvw_pump() takes what the system has queued and
 * sends it through NSApp, whose handlers (the view, the window's delegate,
 * the application's delegate below) translate it and append to the event
 * queue. Nothing here calls [NSApp run].
 *
 * Compiled with ARC (-fobjc-arc). A kvw_window is a retained KVWWindowState.
 */

#import <Cocoa/Cocoa.h>
#import <IOKit/pwr_mgt/IOPMLib.h>
#import <QuartzCore/CADisplayLink.h>
#import <QuartzCore/CAMetalLayer.h>

#include <fcntl.h>
#include <math.h>
#include <os/lock.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "_window_vulkan_implem.h"

/* MARK: - Event queue */

/* One per window: an event belongs to the window it happened in, and each
   is read by its own Kivy window. */
typedef struct kvw_queue {
    kvw_event *events;
    size_t count, capacity, head;
    int closed; /* the window is gone: what still arrives is dropped */
} kvw_queue;

static void kvw_push(kvw_queue *queue, kvw_event event) {
    if (!queue || queue->closed) {
        free(event.text);
        return;
    }
    if (queue->head == queue->count) queue->head = queue->count = 0;
    if (queue->count == queue->capacity) {
        size_t capacity = queue->capacity ? queue->capacity * 2 : 64;
        kvw_event *grown = realloc(queue->events, capacity * sizeof(kvw_event));
        if (!grown) {
            free(event.text);
            return;
        }
        queue->events = grown;
        queue->capacity = capacity;
    }
    queue->events[queue->count++] = event;
}

static int kvw_pop(kvw_queue *queue, kvw_event *event) {
    if (!queue || queue->head == queue->count) return 0;
    *event = queue->events[queue->head++];
    return 1;
}

static void kvw_queue_close(kvw_queue *queue) {
    for (size_t index = queue->head; index < queue->count; index++) free(queue->events[index].text);
    free(queue->events);
    queue->events = NULL;
    queue->count = queue->capacity = queue->head = 0;
    queue->closed = 1;
}

static void kvw_push_type(kvw_queue *queue, kvw_event_type type) {
    kvw_event event = {0};
    event.type = type;
    kvw_push(queue, event);
}

static void kvw_push_size(kvw_queue *queue, kvw_event_type type, int a, int b) {
    kvw_event event = {0};
    event.type = type;
    event.a = a;
    event.b = b;
    kvw_push(queue, event);
}

static void kvw_push_text(kvw_queue *queue, kvw_event_type type, NSString *text, int a, int b) {
    kvw_event event = {0};
    event.type = type;
    event.a = a;
    event.b = b;
    const char *utf8 = text.UTF8String;
    event.text = strdup(utf8 ? utf8 : "");
    kvw_push(queue, event);
}

/* MARK: - Keys */

/* The Mac's virtual key codes (kVK_*, what -[NSEvent keyCode] gives) as SDL
   scan codes, which are USB HID usages. 0: no such key. */
static const uint8_t kScancodes[128] = {
    [0x00] = 4,   [0x01] = 22,  [0x02] = 7,   [0x03] = 9,   /* A S D F */
    [0x04] = 11,  [0x05] = 10,  [0x06] = 29,  [0x07] = 27,  /* H G Z X */
    [0x08] = 6,   [0x09] = 25,  [0x0A] = 100, [0x0B] = 5,   /* C V section B */
    [0x0C] = 20,  [0x0D] = 26,  [0x0E] = 8,   [0x0F] = 21,  /* Q W E R */
    [0x10] = 28,  [0x11] = 23,  [0x12] = 30,  [0x13] = 31,  /* Y T 1 2 */
    [0x14] = 32,  [0x15] = 33,  [0x16] = 35,  [0x17] = 34,  /* 3 4 6 5 */
    [0x18] = 46,  [0x19] = 38,  [0x1A] = 36,  [0x1B] = 45,  /* = 9 7 - */
    [0x1C] = 37,  [0x1D] = 39,  [0x1E] = 48,  [0x1F] = 18,  /* 8 0 ] O */
    [0x20] = 24,  [0x21] = 47,  [0x22] = 12,  [0x23] = 19,  /* U [ I P */
    [0x24] = 40,  [0x25] = 15,  [0x26] = 13,  [0x27] = 52,  /* return L J ' */
    [0x28] = 14,  [0x29] = 51,  [0x2A] = 49,  [0x2B] = 54,  /* K ; \ , */
    [0x2C] = 56,  [0x2D] = 17,  [0x2E] = 16,  [0x2F] = 55,  /* / N M . */
    [0x30] = 43,  [0x31] = 44,  [0x32] = 53,  [0x33] = 42,  /* tab space ` backspace */
    [0x35] = 41,                                            /* escape */
    [0x36] = 231, [0x37] = 227, [0x38] = 225, [0x39] = 57,  /* rcmd lcmd lshift caps */
    [0x3A] = 226, [0x3B] = 224, [0x3C] = 229, [0x3D] = 230, /* lalt lctrl rshift ralt */
    [0x3E] = 228,                                           /* rctrl */
    [0x40] = 108, [0x41] = 99,  [0x43] = 85,  [0x45] = 87,  /* F17 kp. kp* kp+ */
    [0x47] = 83,  [0x48] = 128, [0x49] = 129, [0x4A] = 127, /* clear vol+ vol- mute */
    [0x4B] = 84,  [0x4C] = 88,  [0x4E] = 86,  [0x4F] = 109, /* kp/ kpenter kp- F18 */
    [0x50] = 110, [0x51] = 103, [0x52] = 98,  [0x53] = 89,  /* F19 kp= kp0 kp1 */
    [0x54] = 90,  [0x55] = 91,  [0x56] = 92,  [0x57] = 93,  /* kp2 kp3 kp4 kp5 */
    [0x58] = 94,  [0x59] = 95,  [0x5A] = 111, [0x5B] = 96,  /* kp6 kp7 F20 kp8 */
    [0x5C] = 97,                                            /* kp9 */
    [0x60] = 62,  [0x61] = 63,  [0x62] = 64,  [0x63] = 60,  /* F5 F6 F7 F3 */
    [0x64] = 65,  [0x65] = 66,  [0x67] = 68,  [0x69] = 104, /* F8 F9 F11 F13 */
    [0x6A] = 107, [0x6B] = 105, [0x6D] = 67,  [0x6F] = 69,  /* F16 F14 F10 F12 */
    [0x71] = 106, [0x72] = 73,  [0x73] = 74,  [0x74] = 75,  /* F15 help(insert) home pgup */
    [0x75] = 76,  [0x76] = 61,  [0x77] = 77,  [0x78] = 59,  /* delete F4 end F2 */
    [0x79] = 78,  [0x7A] = 58,  [0x7B] = 80,  [0x7C] = 79,  /* pgdn F1 left right */
    [0x7D] = 81,  [0x7E] = 82,                              /* down up */
};

static int kvw_scancode(unsigned short keyCode) {
    return keyCode < 128 ? kScancodes[keyCode] : 0;
}

/* A scan code as SDL's key code when the key types no character. */
#define KVW_SCANCODE_TO_KEY(scancode) ((scancode) | (1 << 30))

/* Keys that type a character: letters, digits, punctuation. */
static BOOL kvw_scancode_types(int scancode) {
    return (scancode >= 4 && scancode <= 39) || (scancode >= 45 && scancode <= 56) || scancode == 100;
}

/* SDL's key code: the character the key types on this layout with nothing
   held, a fixed code for the keys that edit, else the scan code marked as
   one. */
static int kvw_keycode(NSEvent *event, int scancode) {
    switch (scancode) {
    case 40: return 13;   /* return */
    case 41: return 27;   /* escape */
    case 42: return 8;    /* backspace */
    case 43: return 9;    /* tab */
    case 44: return 32;   /* space */
    case 76: return 127;  /* forward delete */
    default: break;
    }
    if (kvw_scancode_types(scancode) && event.type != NSEventTypeFlagsChanged) {
        NSString *characters = nil;
        @try {
            if (@available(macOS 10.15, *)) characters = [event charactersByApplyingModifiers:0];
            if (characters.length == 0) characters = event.charactersIgnoringModifiers;
        } @catch (NSException *exception) {
            characters = nil;
        }
        characters = characters.lowercaseString;
        if (characters.length > 0) {
            UTF32Char scalar = 0;
            [characters getBytes:&scalar maxLength:sizeof(scalar) usedLength:NULL
                        encoding:NSUTF32LittleEndianStringEncoding options:0
                           range:[characters rangeOfComposedCharacterSequenceAtIndex:0] remainingRange:NULL];
            /* With control held some layouts answer the control character. */
            if (scalar >= 0x01 && scalar <= 0x1A) scalar += 0x60;
            if (scalar >= 0x20 && !(scalar >= 0xF700 && scalar <= 0xF8FF)) return (int)scalar;
        }
    }
    return scancode ? KVW_SCANCODE_TO_KEY(scancode) : 0;
}

/* The left and right bits AppKit keeps below its documented flags
   (NX_DEVICE*KEYMASK of IOLLEvent.h). */
enum {
    KVWDeviceLeftControl = 0x0001,
    KVWDeviceLeftShift = 0x0002,
    KVWDeviceRightShift = 0x0004,
    KVWDeviceLeftCommand = 0x0008,
    KVWDeviceRightCommand = 0x0010,
    KVWDeviceLeftOption = 0x0020,
    KVWDeviceRightOption = 0x0040,
    KVWDeviceRightControl = 0x2000,
};

static int kvw_side(NSUInteger flags, NSUInteger generic, NSUInteger left, NSUInteger right, int leftMod, int rightMod) {
    if (!(flags & generic)) return 0;
    int mod = 0;
    if (flags & left) mod |= leftMod;
    if (flags & right) mod |= rightMod;
    /* Held, but the event does not say on which side. */
    return mod ? mod : leftMod;
}

static int kvw_mods(NSEventModifierFlags flags) {
    int mod = 0;
    mod |= kvw_side(flags, NSEventModifierFlagShift, KVWDeviceLeftShift, KVWDeviceRightShift, KVW_MOD_LSHIFT, KVW_MOD_RSHIFT);
    mod |= kvw_side(flags, NSEventModifierFlagControl, KVWDeviceLeftControl, KVWDeviceRightControl, KVW_MOD_LCTRL, KVW_MOD_RCTRL);
    mod |= kvw_side(flags, NSEventModifierFlagOption, KVWDeviceLeftOption, KVWDeviceRightOption, KVW_MOD_LALT, KVW_MOD_RALT);
    mod |= kvw_side(flags, NSEventModifierFlagCommand, KVWDeviceLeftCommand, KVWDeviceRightCommand, KVW_MOD_LGUI, KVW_MOD_RGUI);
    if (flags & NSEventModifierFlagCapsLock) mod |= KVW_MOD_CAPS;
    return mod;
}

static NSEventModifierFlags kvw_flags_from_mods(int mod) {
    NSEventModifierFlags flags = 0;
    if (mod & KVW_MOD_LSHIFT) flags |= NSEventModifierFlagShift | KVWDeviceLeftShift;
    if (mod & KVW_MOD_RSHIFT) flags |= NSEventModifierFlagShift | KVWDeviceRightShift;
    if (mod & KVW_MOD_LCTRL) flags |= NSEventModifierFlagControl | KVWDeviceLeftControl;
    if (mod & KVW_MOD_RCTRL) flags |= NSEventModifierFlagControl | KVWDeviceRightControl;
    if (mod & KVW_MOD_LALT) flags |= NSEventModifierFlagOption | KVWDeviceLeftOption;
    if (mod & KVW_MOD_RALT) flags |= NSEventModifierFlagOption | KVWDeviceRightOption;
    if (mod & KVW_MOD_LGUI) flags |= NSEventModifierFlagCommand | KVWDeviceLeftCommand;
    if (mod & KVW_MOD_RGUI) flags |= NSEventModifierFlagCommand | KVWDeviceRightCommand;
    if (mod & KVW_MOD_CAPS) flags |= NSEventModifierFlagCapsLock;
    return flags;
}

static void kvw_push_key(kvw_queue *queue, kvw_event_type type, int keycode, int scancode, int mod, BOOL repeat) {
    kvw_event event = {0};
    event.type = type;
    event.a = keycode;
    event.b = scancode;
    event.c = mod;
    event.d = repeat ? 1 : 0;
    kvw_push(queue, event);
}

/* Not control characters, nor the private-use ones AppKit gives the arrows
   and function keys. */
static NSString *kvw_printable(NSString *string) {
    NSMutableString *printable = [NSMutableString string];
    [string enumerateSubstringsInRange:NSMakeRange(0, string.length)
                               options:NSStringEnumerationByComposedCharacterSequences
                            usingBlock:^(NSString *substring, NSRange range, NSRange enclosing, BOOL *stop) {
        unichar first = [substring characterAtIndex:0];
        if (first < 0x20 || first == 0x7F || (first >= 0xF700 && first <= 0xF8FF)) return;
        [printable appendString:substring];
    }];
    return printable;
}

/* How many characters (code points) the first `utf16` units of `string`
   are. */
static int kvw_character_count(NSString *string, NSUInteger utf16) {
    if (utf16 > string.length) utf16 = string.length;
    NSUInteger count = 0;
    for (NSUInteger index = 0; index < utf16; count++) {
        index += CFStringIsSurrogateHighCharacter([string characterAtIndex:index]) ? 2 : 1;
    }
    return (int)count;
}

/* MARK: - View */

@class KVWWindowState;

@interface KVWView : NSView <NSTextInputClient>
@property(nonatomic, weak) KVWWindowState *state;
@property(nonatomic, strong) NSCursor *cursor;
@property(nonatomic) BOOL textInputActive;
@end

@interface KVWWindow : NSWindow
@end

@interface KVWWindowState : NSObject <NSWindowDelegate>
@property(nonatomic, strong) KVWWindow *window;
@property(nonatomic, strong) KVWView *view;
@property(nonatomic) kvw_resize_callback resizeCallback;
@property(nonatomic) void *resizeUserdata;
@property(nonatomic) BOOL zoomed;
@property(nonatomic) BOOL resizable; /* when it has a border */
/* The cursor is not shown over this window. [NSCursor hide] is the whole
   system's, so it is held only while the pointer is in here. */
@property(nonatomic) BOOL cursorHidden;
@property(nonatomic) BOOL pointerInside;
@property(nonatomic) BOOL holdsCursorHidden;
@property(nonatomic) BOOL blocksScreensaver;
@property(nonatomic) NSSize reportedSize;
@property(nonatomic) BOOL testLiveResize;
/* The display's refreshes as frames. The link is the CADisplayLink of the
   screen the window is on (linkedScreen); it keeps this object alive until
   it is invalidated. */
@property(nonatomic) BOOL frameSync;
@property(nonatomic, strong) id displayLink;
@property(nonatomic, strong) NSScreen *linkedScreen;
/* A second link of the same screen, on the teller's thread (see
   kvw_frame_fd()). */
@property(nonatomic, strong) id toldLink;
@property(nonatomic) kvw_frame_callback frameCallback;
@property(nonatomic) void *frameUserdata;
@property(nonatomic) BOOL testTicks;
@property(nonatomic) BOOL testTickInLiveResize;
- (kvw_queue *)queue;
- (void)applyCursorVisibility;
- (BOOL)isMaximized;
- (void)sizeChanged;
- (void)backingChanged;
- (void)setContentSizeKeepingTopLeft:(NSSize)size;
- (void)testLiveResizeTo:(NSSize)size;
- (BOOL)ticks;
- (void)followScreen;
- (void)refreshed:(kvw_frame)frame;
@end

/* Application-defined events this file posts to itself. */
enum { KVW_SUBTYPE_TEST_LIVE_RESIZE = 0x4b56, KVW_SUBTYPE_WAKE = 0x4b57 };

/* The last refresh of a display, until kvw_wait_frame() has given it. */
static kvw_frame g_frame;
static BOOL g_frame_ticked = NO;
/* The refresh a frame was last made for: two windows on one display are told
   each of its refreshes twice. */
static double g_frame_taken = 0;
/* kvw_wait_frame() is waiting in the system's queue. */
static BOOL g_waiting_frame = NO;
/* An event is being handled: a loop of the system's own may be running. */
static BOOL g_dispatching = NO;
static BOOL g_in_frame_callback = NO;
/* kvw_interrupt_frame_wait() was called. */
static atomic_bool g_wait_interrupted = false;

/* Makes a wait in the system's queue return. From any thread. */
static void kvw_post_wake(void) {
    @autoreleasepool {
        NSEvent *wake = [NSEvent otherEventWithType:NSEventTypeApplicationDefined
                                           location:NSZeroPoint
                                      modifierFlags:0
                                          timestamp:0
                                       windowNumber:0
                                            context:nil
                                            subtype:KVW_SUBTYPE_WAKE
                                              data1:0
                                              data2:0];
        [NSApp postEvent:wake atStart:YES];
    }
}

/* MARK: - Refreshes told without waiting */

/* For a loop that cannot stay in kvw_wait_frame() (see kvw_frame_fd()): a
   thread of its own, the teller's, takes the refreshes from a second link
   of each screen and says so through a pipe. The main thread's links are
   of no use for that: they tell nothing while its run loop does not run. */
@interface KVWRefreshTeller : NSObject
- (void)fired:(CADisplayLink *)link API_AVAILABLE(macos(14.0));
@end

static KVWRefreshTeller *g_teller = nil;
static CFRunLoopRef g_teller_loop = NULL;
static int g_told_fds[2] = {-1, -1};
/* Guards the three below and what is in the pipe. */
static os_unfair_lock g_told_lock = OS_UNFAIR_LOCK_INIT;
/* The last refresh told, until kvw_take_frame() has given it. */
static kvw_frame g_told_frame;
static BOOL g_told_new = NO;
/* The refresh a frame was last made for (see g_frame_taken). */
static double g_told_taken = 0;

static void kvw_told_signal(void) {
    char byte = 1;
    if (g_told_fds[1] >= 0) (void)write(g_told_fds[1], &byte, 1);
}

static void kvw_tell(kvw_frame frame) {
    if (g_told_fds[1] < 0) return;
    os_unfair_lock_lock(&g_told_lock);
    /* Told already, by another window on the same display. */
    double told = g_told_new ? g_told_frame.timestamp : g_told_taken;
    if (frame.timestamp > told + frame.period / 4) {
        g_told_frame = frame;
        g_told_new = YES;
        kvw_told_signal();
    }
    os_unfair_lock_unlock(&g_told_lock);
}

/* Runs `block` on the teller's thread and waits for it: the links on that
   thread's run loop are only touched there. */
static void kvw_on_teller(void (^block)(void)) {
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    CFRunLoopPerformBlock(g_teller_loop, kCFRunLoopDefaultMode, ^{
        @autoreleasepool {
            block();
        }
        dispatch_semaphore_signal(done);
    });
    CFRunLoopWakeUp(g_teller_loop);
    dispatch_semaphore_wait(done, DISPATCH_TIME_FOREVER);
}

@implementation KVWRefreshTeller
- (void)fired:(CADisplayLink *)link {
    @autoreleasepool {
        kvw_frame frame;
        frame.timestamp = link.targetTimestamp;
        frame.period = link.targetTimestamp - link.timestamp;
        if (frame.period <= 0) frame.period = link.duration;
        kvw_tell(frame);
    }
}
@end

@implementation KVWWindow

/* A window with no title bar refuses both unless told otherwise. */
- (BOOL)canBecomeKeyWindow { return YES; }
- (BOOL)canBecomeMainWindow { return YES; }

@end

@implementation KVWView {
    NSString *_markedText;
    NSTrackingArea *_trackingArea;
}

- (instancetype)initWithFrame:(NSRect)frame {
    self = [super initWithFrame:frame];
    if (self) {
        self.wantsLayer = YES;
        self.layerContentsRedrawPolicy = NSViewLayerContentsRedrawDuringViewResize;
        self.layerContentsPlacement = NSViewLayerContentsPlacementTopLeft;
        [self registerForDraggedTypes:@[NSPasteboardTypeFileURL, NSPasteboardTypeString]];
    }
    return self;
}

- (CALayer *)makeBackingLayer {
    CAMetalLayer *layer = [CAMetalLayer layer];
    layer.opaque = YES;
    return layer;
}

- (BOOL)wantsUpdateLayer { return YES; }
- (BOOL)isOpaque { return YES; }
/* Origin at the top left, as every position in the api. */
- (BOOL)isFlipped { return YES; }
- (BOOL)acceptsFirstResponder { return YES; }
- (BOOL)acceptsFirstMouse:(NSEvent *)event { return YES; }

- (void)viewDidChangeBackingProperties {
    [super viewDidChangeBackingProperties];
    [self.state backingChanged];
}

- (void)updateTrackingAreas {
    [super updateTrackingAreas];
    if (_trackingArea) [self removeTrackingArea:_trackingArea];
    _trackingArea = [[NSTrackingArea alloc]
        initWithRect:self.bounds
             options:NSTrackingMouseEnteredAndExited | NSTrackingMouseMoved | NSTrackingActiveAlways |
                     NSTrackingInVisibleRect | NSTrackingCursorUpdate
               owner:self
            userInfo:nil];
    [self addTrackingArea:_trackingArea];
}

- (void)cursorUpdate:(NSEvent *)event {
    [(self.cursor ?: [NSCursor arrowCursor]) set];
}

- (void)resetCursorRects {
    [super resetCursorRects];
    [self addCursorRect:self.bounds cursor:(self.cursor ?: [NSCursor arrowCursor])];
}

/* MARK: Mouse */

- (void)pushMouse:(kvw_event_type)type event:(NSEvent *)nsEvent button:(int)button {
    NSPoint point = [self convertPoint:nsEvent.locationInWindow fromView:nil];
    kvw_event event = {0};
    event.type = type;
    event.x = point.x;
    event.y = point.y;
    event.a = button;
    kvw_push(self.state.queue, event);
}

static int kvw_button(NSEvent *event) {
    switch (event.buttonNumber) {
    case 0: return KVW_BUTTON_LEFT;
    case 1: return KVW_BUTTON_RIGHT;
    case 2: return KVW_BUTTON_MIDDLE;
    default: return (int)event.buttonNumber + 1;
    }
}

- (void)mouseDown:(NSEvent *)event { [self pushMouse:KVW_EVENT_MOUSE_BUTTON_DOWN event:event button:KVW_BUTTON_LEFT]; }
- (void)mouseUp:(NSEvent *)event { [self pushMouse:KVW_EVENT_MOUSE_BUTTON_UP event:event button:KVW_BUTTON_LEFT]; }
- (void)rightMouseDown:(NSEvent *)event { [self pushMouse:KVW_EVENT_MOUSE_BUTTON_DOWN event:event button:KVW_BUTTON_RIGHT]; }
- (void)rightMouseUp:(NSEvent *)event { [self pushMouse:KVW_EVENT_MOUSE_BUTTON_UP event:event button:KVW_BUTTON_RIGHT]; }
- (void)otherMouseDown:(NSEvent *)event { [self pushMouse:KVW_EVENT_MOUSE_BUTTON_DOWN event:event button:kvw_button(event)]; }
- (void)otherMouseUp:(NSEvent *)event { [self pushMouse:KVW_EVENT_MOUSE_BUTTON_UP event:event button:kvw_button(event)]; }
- (void)mouseMoved:(NSEvent *)event { [self pushMouse:KVW_EVENT_MOUSE_MOTION event:event button:0]; }
- (void)mouseDragged:(NSEvent *)event { [self pushMouse:KVW_EVENT_MOUSE_MOTION event:event button:0]; }
- (void)rightMouseDragged:(NSEvent *)event { [self pushMouse:KVW_EVENT_MOUSE_MOTION event:event button:0]; }
- (void)otherMouseDragged:(NSEvent *)event { [self pushMouse:KVW_EVENT_MOUSE_MOTION event:event button:0]; }
- (void)mouseEntered:(NSEvent *)event {
    self.state.pointerInside = YES;
    [self.state applyCursorVisibility];
    kvw_push_type(self.state.queue, KVW_EVENT_WINDOW_ENTER);
}

- (void)mouseExited:(NSEvent *)event {
    self.state.pointerInside = NO;
    [self.state applyCursorVisibility];
    kvw_push_type(self.state.queue, KVW_EVENT_WINDOW_LEAVE);
}

- (void)scrollWheel:(NSEvent *)nsEvent {
    /* SDL's signs: its x is the opposite of AppKit's. */
    double x = nsEvent.scrollingDeltaX == 0 ? 0 : -nsEvent.scrollingDeltaX;
    double y = nsEvent.scrollingDeltaY;
    /* A trackpad reports points, a wheel lines: bring the first near the
       second, as SDL does. */
    if (nsEvent.hasPreciseScrollingDeltas) {
        x *= 0.1;
        y *= 0.1;
    }
    if (x == 0 && y == 0) return;
    kvw_event event = {0};
    event.type = KVW_EVENT_MOUSE_WHEEL;
    event.x = x;
    event.y = y;
    kvw_push(self.state.queue, event);
}

/* MARK: Keys */

- (void)keyDown:(NSEvent *)event {
    int scancode = kvw_scancode(event.keyCode);
    kvw_push_key(self.state.queue, KVW_EVENT_KEY_DOWN, kvw_keycode(event, scancode), scancode, kvw_mods(event.modifierFlags), event.isARepeat);
    /* What the key types, dead keys and input methods included, comes back
       through NSTextInputClient below. */
    if (self.textInputActive) [self interpretKeyEvents:@[event]];
}

- (void)keyUp:(NSEvent *)event {
    int scancode = kvw_scancode(event.keyCode);
    kvw_push_key(self.state.queue, KVW_EVENT_KEY_UP, kvw_keycode(event, scancode), scancode, kvw_mods(event.modifierFlags), NO);
}

/* A modifier went down or up: AppKit says only that the flags changed. */
- (void)flagsChanged:(NSEvent *)event {
    int scancode = kvw_scancode(event.keyCode);
    if (!scancode) return;
    NSUInteger flags = event.modifierFlags;
    NSUInteger device = 0, generic = 0;
    switch (event.keyCode) {
    case 0x38: device = KVWDeviceLeftShift; generic = NSEventModifierFlagShift; break;
    case 0x3C: device = KVWDeviceRightShift; generic = NSEventModifierFlagShift; break;
    case 0x3B: device = KVWDeviceLeftControl; generic = NSEventModifierFlagControl; break;
    case 0x3E: device = KVWDeviceRightControl; generic = NSEventModifierFlagControl; break;
    case 0x3A: device = KVWDeviceLeftOption; generic = NSEventModifierFlagOption; break;
    case 0x3D: device = KVWDeviceRightOption; generic = NSEventModifierFlagOption; break;
    case 0x37: device = KVWDeviceLeftCommand; generic = NSEventModifierFlagCommand; break;
    case 0x36: device = KVWDeviceRightCommand; generic = NSEventModifierFlagCommand; break;
    case 0x39: {
        /* Caps lock is a switch: one press, whichever way it went. */
        int mod = kvw_mods(flags);
        kvw_push_key(self.state.queue, KVW_EVENT_KEY_DOWN, KVW_SCANCODE_TO_KEY(scancode), scancode, mod, NO);
        kvw_push_key(self.state.queue, KVW_EVENT_KEY_UP, KVW_SCANCODE_TO_KEY(scancode), scancode, mod, NO);
        return;
    }
    default: return;
    }
    const NSUInteger sides = KVWDeviceLeftShift | KVWDeviceRightShift | KVWDeviceLeftControl |
        KVWDeviceRightControl | KVWDeviceLeftOption | KVWDeviceRightOption | KVWDeviceLeftCommand |
        KVWDeviceRightCommand;
    BOOL down = (flags & sides) ? (flags & device) != 0 : (flags & generic) != 0;
    kvw_push_key(self.state.queue, down ? KVW_EVENT_KEY_DOWN : KVW_EVENT_KEY_UP, KVW_SCANCODE_TO_KEY(scancode), scancode, kvw_mods(flags), NO);
}

/* MARK: NSTextInputClient */

- (void)insertText:(id)string replacementRange:(NSRange)replacementRange {
    NSString *text = [string isKindOfClass:[NSAttributedString class]] ? [string string] : string;
    if (_markedText) {
        _markedText = nil;
        kvw_push_text(self.state.queue, KVW_EVENT_TEXT_EDIT, @"", 0, 0);
    }
    text = kvw_printable(text);
    if (text.length) kvw_push_text(self.state.queue, KVW_EVENT_TEXT_INPUT, text, 0, 0);
}

- (void)setMarkedText:(id)string selectedRange:(NSRange)selectedRange replacementRange:(NSRange)replacementRange {
    NSString *text = [string isKindOfClass:[NSAttributedString class]] ? [string string] : string;
    _markedText = text.length ? [text copy] : nil;
    int start = kvw_character_count(text, selectedRange.location);
    int end = kvw_character_count(text, selectedRange.location + selectedRange.length);
    kvw_push_text(self.state.queue, KVW_EVENT_TEXT_EDIT, text, start, end - start);
}

- (void)unmarkText {
    if (!_markedText) return;
    _markedText = nil;
    kvw_push_text(self.state.queue, KVW_EVENT_TEXT_EDIT, @"", 0, 0);
}

- (BOOL)hasMarkedText { return _markedText != nil; }
- (NSRange)markedRange { return _markedText ? NSMakeRange(0, _markedText.length) : NSMakeRange(NSNotFound, 0); }
- (NSRange)selectedRange { return NSMakeRange(NSNotFound, 0); }
- (NSArray<NSAttributedStringKey> *)validAttributesForMarkedText { return @[]; }
- (NSAttributedString *)attributedSubstringForProposedRange:(NSRange)range actualRange:(NSRangePointer)actualRange { return nil; }
- (NSUInteger)characterIndexForPoint:(NSPoint)point { return 0; }

/* Where the input method puts its candidates: by the window's lower left
   until Kivy says where the text is. */
- (NSRect)firstRectForCharacterRange:(NSRange)range actualRange:(NSRangePointer)actualRange {
    NSRect frame = self.window.frame;
    return NSMakeRect(frame.origin.x, frame.origin.y, 0, 0);
}

/* The keys that are commands (arrows, return, ...) already went out as key
   events; answering here keeps AppKit from beeping at them. */
- (void)doCommandBySelector:(SEL)selector {
}

/* MARK: Drop */

- (NSDragOperation)draggingEntered:(id<NSDraggingInfo>)sender { return NSDragOperationCopy; }

- (BOOL)performDragOperation:(id<NSDraggingInfo>)sender {
    NSPasteboard *pasteboard = sender.draggingPasteboard;
    kvw_push_type(self.state.queue, KVW_EVENT_DROP_BEGIN);
    NSArray<NSURL *> *urls = [pasteboard readObjectsForClasses:@[[NSURL class]]
                                                       options:@{NSPasteboardURLReadingFileURLsOnlyKey: @YES}];
    for (NSURL *url in urls) kvw_push_text(self.state.queue, KVW_EVENT_DROP_FILE, url.path, 0, 0);
    if (urls.count == 0) {
        NSString *text = [pasteboard stringForType:NSPasteboardTypeString];
        if (text) kvw_push_text(self.state.queue, KVW_EVENT_DROP_TEXT, text, 0, 0);
    }
    kvw_push_type(self.state.queue, KVW_EVENT_DROP_END);
    return YES;
}

@end

/* MARK: - Window state */

@implementation KVWWindowState {
    kvw_queue _queue;
}

- (kvw_queue *)queue { return &_queue; }

- (void)dealloc { kvw_queue_close(&_queue); }

- (CAMetalLayer *)metalLayer { return (CAMetalLayer *)self.view.layer; }

- (void)applyCursorVisibility {
    BOOL hide = self.cursorHidden && self.pointerInside;
    if (hide == self.holdsCursorHidden) return;
    /* [NSCursor hide] counts: one unhide for each hide. */
    if (hide) {
        [NSCursor hide];
    } else {
        [NSCursor unhide];
    }
    self.holdsCursorHidden = hide;
}

- (void)backingChanged {
    CGFloat scale = self.window.backingScaleFactor;
    if (scale <= 0) return;
    if ([self metalLayer].contentsScale == scale) return;
    [self metalLayer].contentsScale = scale;
    kvw_push_type(self.queue, KVW_EVENT_WINDOW_PIXEL_SIZE_CHANGED);
    kvw_push_type(self.queue, KVW_EVENT_WINDOW_DISPLAY_SCALE_CHANGED);
}

/* -isZoomed alone says YES for every window that cannot be resized (one
   with no border is one) and for a full screen one. */
- (BOOL)isMaximized {
    NSWindowStyleMask style = self.window.styleMask;
    if (!(style & NSWindowStyleMaskResizable) || (style & NSWindowStyleMaskFullScreen)) return NO;
    return self.window.isZoomed;
}

/* The top left corner stays where it is, as for a window sized by hand. */
- (void)setContentSizeKeepingTopLeft:(NSSize)size {
    NSRect content = [self.window contentRectForFrameRect:self.window.frame];
    content.origin.y += content.size.height - size.height;
    content.size = size;
    [self.window setFrame:[self.window frameRectForContentRect:content] display:YES];
}

/* Whether the refreshes of a display are this window's frames: those of the
   screen it is on, whether the window is shown, hidden or covered. */
- (BOOL)ticks {
    return self.testTicks || self.displayLink != nil;
}

/* Takes the refreshes of the screen the window is on now (the main one's
   while it is on none). The screen's link and not the view's: a view's stops
   while its window is hidden or covered, and the display is what clocks
   Kivy whatever the window shows. */
- (void)followScreen {
    if (@available(macOS 14.0, *)) {
        NSScreen *screen = nil;
        if (self.frameSync) screen = self.window.screen ?: NSScreen.mainScreen ?: NSScreen.screens.firstObject;
        BOOL told = screen != nil && g_teller != nil;
        if (screen == self.linkedScreen && (self.displayLink != nil) == (screen != nil) &&
            (self.toldLink != nil) == told)
            return;
        [(CADisplayLink *)self.displayLink invalidate];
        self.displayLink = nil;
        CADisplayLink *old = self.toldLink;
        self.toldLink = nil;
        if (old) kvw_on_teller(^{ [old invalidate]; });
        self.linkedScreen = screen;
        if (!screen) return;
        CADisplayLink *link = [screen displayLinkWithTarget:self selector:@selector(displayLinkFired:)];
        /* A test makes up the refreshes itself. */
        link.paused = self.testTicks;
        /* The common modes: also while the system tracks the mouse. */
        [link addToRunLoop:NSRunLoop.mainRunLoop forMode:NSRunLoopCommonModes];
        self.displayLink = link;
        if (told) {
            CADisplayLink *second = [screen displayLinkWithTarget:g_teller selector:@selector(fired:)];
            second.paused = self.testTicks;
            kvw_on_teller(^{ [second addToRunLoop:NSRunLoop.currentRunLoop forMode:NSDefaultRunLoopMode]; });
            self.toldLink = second;
        }
    }
}

/* Displays were added, removed or set up differently. */
- (void)screensChanged:(NSNotification *)notification {
    self.linkedScreen = nil;
    [self followScreen];
}

- (void)displayLinkFired:(CADisplayLink *)link API_AVAILABLE(macos(14.0)) {
    kvw_frame frame;
    frame.timestamp = link.targetTimestamp;
    frame.period = link.targetTimestamp - link.timestamp;
    if (frame.period <= 0) frame.period = link.duration;
    /* Told already, by another window on the same display. */
    double told = g_frame_ticked ? g_frame.timestamp : g_frame_taken;
    if (frame.timestamp <= told + frame.period / 4) return;
    [self refreshed:frame];
}

- (void)refreshed:(kvw_frame)frame {
    kvw_tell(frame);
    g_frame = frame;
    g_frame_ticked = YES;
    if (g_dispatching) {
        /* The system holds the loop: nobody is waiting for this one. */
        if (self.frameCallback && !g_in_frame_callback) {
            g_in_frame_callback = YES;
            g_frame_ticked = NO;
            g_frame_taken = frame.timestamp;
            self.frameCallback((__bridge kvw_window *)self, &frame, self.frameUserdata);
            g_in_frame_callback = NO;
        }
    } else if (g_waiting_frame) {
        /* Nothing else makes the wait in the system's queue return. */
        kvw_post_wake();
    }
}

/* What a drag of the window's edge does, with no hand on the mouse. */
- (void)testLiveResizeTo:(NSSize)size {
    self.testLiveResize = YES;
    [self setContentSizeKeepingTopLeft:size];
    if (self.testTickInLiveResize) {
        self.testTickInLiveResize = NO;
        kvw_frame frame = {CACurrentMediaTime() + 1.0 / 60, 1.0 / 60};
        [self refreshed:frame];
    }
    self.testLiveResize = NO;
    [self windowDidEndLiveResize:[NSNotification notificationWithName:NSWindowDidEndLiveResizeNotification
                                                               object:self.window]];
}

- (void)sizeChanged {
    NSSize size = self.view.bounds.size;
    /* On its way to or from full screen the view can be without area for a
       moment: nothing to draw into, and no size to give. */
    if (size.width < 1 || size.height < 1) return;
    BOOL live = self.view.inLiveResize || self.testLiveResize;
    BOOL zoomed = [self isMaximized] && !live;
    if (zoomed != self.zoomed) {
        self.zoomed = zoomed;
        kvw_push_type(self.queue, zoomed ? KVW_EVENT_WINDOW_MAXIMIZED : KVW_EVENT_WINDOW_RESTORED);
    }
    if (NSEqualSizes(size, self.reportedSize)) return;
    self.reportedSize = size;
    /* Dragged by hand, the system does not return to kvw_pump() until the
       button is let go: the callback is how frames get drawn meanwhile. */
    if (live && self.resizeCallback) {
        self.resizeCallback((__bridge kvw_window *)self, (int)size.width, (int)size.height, self.resizeUserdata);
    } else {
        kvw_push_size(self.queue, KVW_EVENT_WINDOW_RESIZED, (int)size.width, (int)size.height);
    }
}

- (void)windowDidResize:(NSNotification *)notification { [self sizeChanged]; }

- (void)windowDidEndLiveResize:(NSNotification *)notification {
    /* The size Kivy heard through the callback, once more through the
       queue, so that its own bookkeeping ends on it. */
    NSSize size = self.view.bounds.size;
    kvw_push_size(self.queue, KVW_EVENT_WINDOW_RESIZED, (int)size.width, (int)size.height);
}

- (void)windowDidMove:(NSNotification *)notification {
    kvw_metrics metrics;
    kvw_window_metrics((__bridge kvw_window *)self, &metrics);
    kvw_push_size(self.queue, KVW_EVENT_WINDOW_MOVED, metrics.x, metrics.y);
}

- (BOOL)windowShouldClose:(NSWindow *)sender {
    /* Kivy decides (on_request_close), and closes the window itself. */
    kvw_push_type(self.queue, KVW_EVENT_WINDOW_CLOSE);
    return NO;
}

- (void)windowDidBecomeKey:(NSNotification *)notification { kvw_push_type(self.queue, KVW_EVENT_WINDOW_FOCUS_GAINED); }
- (void)windowDidResignKey:(NSNotification *)notification { kvw_push_type(self.queue, KVW_EVENT_WINDOW_FOCUS_LOST); }
- (void)windowDidMiniaturize:(NSNotification *)notification { kvw_push_type(self.queue, KVW_EVENT_WINDOW_MINIMIZED); }

- (void)windowDidDeminiaturize:(NSNotification *)notification {
    kvw_push_type(self.queue, KVW_EVENT_WINDOW_RESTORED);
    kvw_push_type(self.queue, KVW_EVENT_WINDOW_EXPOSED);
}

- (void)windowDidChangeScreen:(NSNotification *)notification {
    NSUInteger index = self.window.screen ? [NSScreen.screens indexOfObject:self.window.screen] : 0;
    kvw_push_size(self.queue, KVW_EVENT_WINDOW_DISPLAY_CHANGED, index == NSNotFound ? 0 : (int)index, 0);
    [self backingChanged];
    [self followScreen];
}

- (void)windowDidChangeOcclusionState:(NSNotification *)notification {
    if (self.window.occlusionState & NSWindowOcclusionStateVisible) kvw_push_type(self.queue, KVW_EVENT_WINDOW_EXPOSED);
}

@end

static KVWWindowState *kvw_state(kvw_window *window) { return (__bridge KVWWindowState *)(void *)window; }

/* The windows that exist, in no order. Not retained: kvw_window_destroy
   takes a window out. */
static NSHashTable<KVWWindowState *> *kvw_windows(void) {
    static NSHashTable<KVWWindowState *> *windows = nil;
    if (!windows) windows = [NSHashTable weakObjectsHashTable];
    return windows;
}

/* MARK: - Application */

@interface KVWApplicationDelegate : NSObject <NSApplicationDelegate>
@end

@implementation KVWApplicationDelegate

/* Quit from the menu, the Dock or the system: Kivy decides, as for a
   window's close button. */
- (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication *)sender {
    for (KVWWindowState *state in kvw_windows()) kvw_push_type(state.queue, KVW_EVENT_QUIT);
    return NSTerminateCancel;
}

- (BOOL)applicationSupportsSecureRestorableState:(NSApplication *)application { return YES; }

@end

static KVWApplicationDelegate *g_delegate = nil;
static BOOL g_initialized = NO;
static BOOL g_pumping = NO;
static IOPMAssertionID g_screensaver_assertion = kIOPMNullAssertionID;

static void kvw_make_menu(void) {
    NSString *name = NSProcessInfo.processInfo.processName;
    NSMenu *bar = [[NSMenu alloc] init];

    NSMenuItem *applicationItem = [bar addItemWithTitle:@"" action:nil keyEquivalent:@""];
    NSMenu *application = [[NSMenu alloc] init];
    [application addItemWithTitle:[@"Hide " stringByAppendingString:name] action:@selector(hide:) keyEquivalent:@"h"];
    NSMenuItem *others = [application addItemWithTitle:@"Hide Others"
                                                action:@selector(hideOtherApplications:)
                                         keyEquivalent:@"h"];
    others.keyEquivalentModifierMask = NSEventModifierFlagOption | NSEventModifierFlagCommand;
    [application addItemWithTitle:@"Show All" action:@selector(unhideAllApplications:) keyEquivalent:@""];
    [application addItem:[NSMenuItem separatorItem]];
    [application addItemWithTitle:[@"Quit " stringByAppendingString:name] action:@selector(terminate:) keyEquivalent:@"q"];
    applicationItem.submenu = application;

    NSMenuItem *windowItem = [bar addItemWithTitle:@"" action:nil keyEquivalent:@""];
    NSMenu *window = [[NSMenu alloc] initWithTitle:@"Window"];
    [window addItemWithTitle:@"Close" action:@selector(performClose:) keyEquivalent:@"w"];
    [window addItemWithTitle:@"Minimize" action:@selector(performMiniaturize:) keyEquivalent:@"m"];
    [window addItemWithTitle:@"Zoom" action:@selector(performZoom:) keyEquivalent:@""];
    NSMenuItem *fullscreen = [window addItemWithTitle:@"Toggle Full Screen"
                                               action:@selector(toggleFullScreen:)
                                        keyEquivalent:@"f"];
    fullscreen.keyEquivalentModifierMask = NSEventModifierFlagControl | NSEventModifierFlagCommand;
    windowItem.submenu = window;

    NSApp.mainMenu = bar;
    NSApp.windowsMenu = window;
}

int kvw_init(void) {
    @autoreleasepool {
        if (g_initialized) return 1;
        g_initialized = YES;
        [NSApplication sharedApplication];
        /* Inside somebody else's application (Kivy embedded in one) the
           delegate, the menu and the launch are theirs. */
        if (NSApp.delegate || NSRunningApplication.currentApplication.finishedLaunching) return 1;
        g_delegate = [[KVWApplicationDelegate alloc] init];
        NSApp.delegate = g_delegate;
        /* A process started as `python main.py` is no bundle: without this
           it has no Dock icon, no menu and its windows never come forward. */
        [NSApp setActivationPolicy:NSApplicationActivationPolicyRegular];
        kvw_make_menu();
        [NSApp finishLaunching];
        return 1;
    }
}

/* Hands one event of the system's queue on. */
static void kvw_dispatch(NSEvent *event) {
    if (event.type == NSEventTypeApplicationDefined && event.subtype == KVW_SUBTYPE_WAKE) return;
    g_dispatching = YES;
    if (event.type == NSEventTypeApplicationDefined && event.subtype == KVW_SUBTYPE_TEST_LIVE_RESIZE) {
        id delegate = event.window.delegate;
        if ([delegate isKindOfClass:[KVWWindowState class]]) {
            [(KVWWindowState *)delegate testLiveResizeTo:NSMakeSize(event.data1, event.data2)];
        }
    } else if (event.type == NSEventTypeKeyUp && (event.modifierFlags & NSEventModifierFlagCommand)) {
        /* NSApp drops the key-up of a key let go while command is held. */
        [NSApp.keyWindow sendEvent:event];
    } else {
        [NSApp sendEvent:event];
    }
    g_dispatching = NO;
}

void kvw_pump(void) {
    /* Already inside AppKit (a frame drawn from a callback): what is queued
       will be taken when the outer call goes on. */
    if (g_pumping) return;
    g_pumping = YES;
    @autoreleasepool {
        for (;;) {
            NSEvent *event = [NSApp nextEventMatchingMask:NSEventMaskAny
                                                untilDate:nil
                                                   inMode:NSDefaultRunLoopMode
                                                  dequeue:YES];
            if (!event) break;
            kvw_dispatch(event);
        }
    }
    g_pumping = NO;
}

int kvw_frame_sync_active(void) {
    for (KVWWindowState *state in kvw_windows()) {
        if ([state ticks]) return 1;
    }
    return 0;
}

int kvw_wait_frame(double timeout, kvw_frame *frame) {
    if (g_pumping) return 0;
    /* A refresh from before, whose frame is already on the display: too
       late to draw for. */
    if (g_frame_ticked && g_frame.timestamp < CACurrentMediaTime()) g_frame_ticked = NO;
    if (!g_frame_ticked) {
        if (!kvw_frame_sync_active()) return 0;
        g_pumping = YES;
        g_waiting_frame = YES;
        @autoreleasepool {
            NSDate *until = [NSDate dateWithTimeIntervalSinceNow:timeout < 0 ? 0 : timeout];
            while (!g_frame_ticked && !atomic_load(&g_wait_interrupted)) {
                NSEvent *event = [NSApp nextEventMatchingMask:NSEventMaskAny
                                                    untilDate:until
                                                       inMode:NSDefaultRunLoopMode
                                                      dequeue:YES];
                if (!event) break;
                kvw_dispatch(event);
                /* The window may just have been hidden or closed. */
                if (!kvw_frame_sync_active()) break;
            }
        }
        g_waiting_frame = NO;
        g_pumping = NO;
    }
    atomic_store(&g_wait_interrupted, false);
    if (!g_frame_ticked) return 0;
    g_frame_ticked = NO;
    g_frame_taken = g_frame.timestamp;
    if (frame) *frame = g_frame;
    return 1;
}

void kvw_interrupt_frame_wait(void) {
    atomic_store(&g_wait_interrupted, true);
    kvw_told_signal();
    kvw_post_wake();
}

int kvw_frame_fd(void) {
    if (@available(macOS 14.0, *)) {
        if (!g_teller) {
            if (pipe(g_told_fds) != 0) {
                g_told_fds[0] = g_told_fds[1] = -1;
                return -1;
            }
            for (int end = 0; end < 2; end++) {
                fcntl(g_told_fds[end], F_SETFL, fcntl(g_told_fds[end], F_GETFL) | O_NONBLOCK);
                fcntl(g_told_fds[end], F_SETFD, FD_CLOEXEC);
            }
            dispatch_semaphore_t started = dispatch_semaphore_create(0);
            NSThread *thread = [[NSThread alloc] initWithBlock:^{
                @autoreleasepool {
                    g_teller_loop = (CFRunLoopRef)CFRetain(CFRunLoopGetCurrent());
                    /* Something to wait on while no link is there. */
                    [NSRunLoop.currentRunLoop addPort:[NSMachPort port] forMode:NSDefaultRunLoopMode];
                }
                dispatch_semaphore_signal(started);
                while (true) CFRunLoopRun();
            }];
            thread.name = @"Kivy display refreshes";
            thread.qualityOfService = NSQualityOfServiceUserInteractive;
            [thread start];
            dispatch_semaphore_wait(started, DISPATCH_TIME_FOREVER);
            g_teller = [KVWRefreshTeller new];
            for (KVWWindowState *state in kvw_windows()) [state followScreen];
        }
        return g_told_fds[0];
    }
    return -1;
}

int kvw_take_frame(kvw_frame *frame) {
    int got = 0;
    atomic_store(&g_wait_interrupted, false);
    if (g_told_fds[0] < 0) return 0;
    os_unfair_lock_lock(&g_told_lock);
    char bytes[64];
    while (read(g_told_fds[0], bytes, sizeof bytes) > 0) {
    }
    if (g_told_new) {
        g_told_new = NO;
        g_told_taken = g_told_frame.timestamp;
        /* One whose frame is on the display already is too late to draw
           for. */
        if (g_told_frame.timestamp >= CACurrentMediaTime()) {
            if (frame) *frame = g_told_frame;
            got = 1;
        }
    }
    os_unfair_lock_unlock(&g_told_lock);
    return got;
}

void kvw_wait(double timeout) {
    if (g_pumping) return;
    @autoreleasepool {
        NSDate *until = timeout < 0 ? [NSDate distantFuture] : [NSDate dateWithTimeIntervalSinceNow:timeout];
        [NSApp nextEventMatchingMask:NSEventMaskAny untilDate:until inMode:NSDefaultRunLoopMode dequeue:NO];
    }
}

int kvw_window_poll_event(kvw_window *window, kvw_event *event) {
    if (!window) return 0;
    return kvw_pop(kvw_state(window).queue, event);
}

void kvw_event_release(kvw_event *event) {
    free(event->text);
    event->text = NULL;
}

int kvw_key_modifiers(void) {
    return kvw_mods([NSEvent modifierFlags]);
}

const char *kvw_system_theme(void) {
    @autoreleasepool {
        if (!NSApp) return "unknown";
        NSAppearanceName name = [NSApp.effectiveAppearance
            bestMatchFromAppearancesWithNames:@[NSAppearanceNameAqua, NSAppearanceNameDarkAqua]];
        if ([name isEqualToString:NSAppearanceNameDarkAqua]) return "dark";
        if ([name isEqualToString:NSAppearanceNameAqua]) return "light";
        return "unknown";
    }
}

/* The display stays awake for as long as one window asks for it. */
static void kvw_update_screensaver(void) {
    BOOL block = NO;
    for (KVWWindowState *state in kvw_windows()) block = block || state.blocksScreensaver;
    if (!block) {
        if (g_screensaver_assertion != kIOPMNullAssertionID) {
            IOPMAssertionRelease(g_screensaver_assertion);
            g_screensaver_assertion = kIOPMNullAssertionID;
        }
    } else if (g_screensaver_assertion == kIOPMNullAssertionID) {
        IOPMAssertionCreateWithName(
            kIOPMAssertionTypePreventUserIdleDisplaySleep, kIOPMAssertionLevelOn,
            CFSTR("Kivy window"), &g_screensaver_assertion);
    }
}

void kvw_window_set_allow_screensaver(kvw_window *window, int allow) {
    kvw_state(window).blocksScreensaver = !allow;
    kvw_update_screensaver();
}

/* MARK: - Window */

static NSWindowStyleMask kvw_style(int borderless, int resizable) {
    if (borderless) return NSWindowStyleMaskBorderless;
    NSWindowStyleMask style = NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable;
    if (resizable) style |= NSWindowStyleMaskResizable;
    return style;
}

/* The height that turns AppKit's y (up, from the primary screen's bottom)
   into the api's (down, from its top). */
static CGFloat kvw_primary_height(void) {
    NSScreen *primary = NSScreen.screens.firstObject;
    return primary ? primary.frame.size.height : 0;
}

kvw_window *kvw_window_create(const kvw_window_config *config) {
    @autoreleasepool {
        if (!kvw_init()) return NULL;

        NSRect content = NSMakeRect(0, 0, MAX(1, config->width), MAX(1, config->height));
        KVWWindow *window = [[KVWWindow alloc] initWithContentRect:content
                                                         styleMask:kvw_style(config->borderless, config->resizable)
                                                           backing:NSBackingStoreBuffered
                                                             defer:NO];
        if (!window) return NULL;
        /* ARC owns it; AppKit's own release on close would be one too many. */
        window.releasedWhenClosed = NO;
        /* Not acceptsMouseMovedEvents: the view's tracking area gives the
           moves, also while another application is in front, and with both
           every move would come twice. */
        window.collectionBehavior |= NSWindowCollectionBehaviorFullScreenPrimary;
        window.restorable = NO;
        if (config->title) window.title = [NSString stringWithUTF8String:config->title] ?: @"";

        KVWWindowState *state = [[KVWWindowState alloc] init];
        KVWView *view = [[KVWView alloc] initWithFrame:content];
        view.state = state;
        state.window = window;
        state.view = view;
        state.resizable = config->resizable != 0;
        state.reportedSize = content.size;
        window.contentView = view;
        window.delegate = state;
        [window makeFirstResponder:view];
        [state metalLayer].contentsScale = window.backingScaleFactor;

        [kvw_windows() addObject:state];
        kvw_window *handle = (kvw_window *)CFBridgingRetain(state);
        if (config->has_position) {
            kvw_window_set_position(handle, config->x, config->y);
        } else {
            [window center];
        }

        if (config->fullscreen != KVW_FULLSCREEN_OFF) kvw_window_set_fullscreen(handle, config->fullscreen);
        switch (config->state) {
        case KVW_STATE_HIDDEN: break;
        case KVW_STATE_MINIMIZED:
            [window miniaturize:nil];
            break;
        case KVW_STATE_MAXIMIZED:
            kvw_window_show(handle);
            kvw_window_maximize(handle);
            break;
        default:
            kvw_window_show(handle);
            break;
        }
        return handle;
    }
}

void kvw_window_destroy(kvw_window *window) {
    if (!window) return;
    @autoreleasepool {
        KVWWindowState *state = CFBridgingRelease(window);
        [kvw_windows() removeObject:state];
        state.cursorHidden = NO;
        [state applyCursorVisibility];
        state.blocksScreensaver = NO;
        kvw_update_screensaver();
        state.resizeCallback = NULL;
        state.frameCallback = NULL;
        state.testTicks = NO;
        kvw_window_set_frame_sync(window, 0);
        kvw_queue_close(state.queue);
        state.window.delegate = nil;
        [state.window orderOut:nil];
        [state.window close];
        state.view.state = nil;
    }
}

void kvw_window_set_resize_callback(kvw_window *window, kvw_resize_callback callback, void *userdata) {
    KVWWindowState *state = kvw_state(window);
    state.resizeCallback = callback;
    state.resizeUserdata = userdata;
}

/* A window clocked by its display is at work at every refresh, shown or
   not, and says so. Without it the system stretches the waits of a process
   that has had no window on screen for a while (App Nap): a wait of a few
   milliseconds for the layer's next drawable then takes seconds. */
static id g_frame_activity = nil;

static void kvw_update_frame_activity(void) {
    BOOL clocked = NO;
    for (KVWWindowState *state in kvw_windows()) clocked = clocked || state.frameSync;
    if (clocked && !g_frame_activity) {
        g_frame_activity = [NSProcessInfo.processInfo
            beginActivityWithOptions:NSActivityUserInitiatedAllowingIdleSystemSleep
                              reason:@"Kivy draws a frame at each refresh of the display"];
    } else if (!clocked && g_frame_activity) {
        [NSProcessInfo.processInfo endActivity:g_frame_activity];
        g_frame_activity = nil;
    }
}

int kvw_window_set_frame_sync(kvw_window *window, int enabled) {
    KVWWindowState *state = kvw_state(window);
    if (@available(macOS 14.0, *)) {
        BOOL wanted = enabled != 0;
        if (wanted != state.frameSync) {
            state.frameSync = wanted;
            kvw_update_frame_activity();
            NSNotificationCenter *center = NSNotificationCenter.defaultCenter;
            if (wanted) {
                [center addObserver:state
                           selector:@selector(screensChanged:)
                               name:NSApplicationDidChangeScreenParametersNotification
                             object:nil];
            } else {
                [center removeObserver:state name:NSApplicationDidChangeScreenParametersNotification object:nil];
            }
        }
        [state followScreen];
        return 1;
    }
    return 0;
}

void kvw_window_set_frame_callback(kvw_window *window, kvw_frame_callback callback, void *userdata) {
    KVWWindowState *state = kvw_state(window);
    state.frameCallback = callback;
    state.frameUserdata = userdata;
}

double kvw_window_refresh_rate(kvw_window *window) {
    NSScreen *screen = kvw_state(window).window.screen ?: NSScreen.mainScreen;
    if (!screen) return 0;
    if (@available(macOS 12.0, *)) return (double)screen.maximumFramesPerSecond;
    CGDirectDisplayID display = [screen.deviceDescription[@"NSScreenNumber"] unsignedIntValue];
    CGDisplayModeRef mode = CGDisplayCopyDisplayMode(display);
    if (!mode) return 0;
    double rate = CGDisplayModeGetRefreshRate(mode);
    CGDisplayModeRelease(mode);
    return rate;
}

void *kvw_window_surface_handle(kvw_window *window) {
    return (__bridge void *)[kvw_state(window) metalLayer];
}

void *kvw_window_native(kvw_window *window) {
    return (__bridge void *)kvw_state(window).window;
}

void kvw_window_metrics(kvw_window *window, kvw_metrics *metrics) {
    @autoreleasepool {
        KVWWindowState *state = kvw_state(window);
        NSSize size = state.view.bounds.size;
        /* Without area for a moment (see -sizeChanged): the size it had. */
        if (size.width < 1 || size.height < 1) size = state.reportedSize;
        CGFloat scale = state.window.backingScaleFactor;
        if (scale <= 0) scale = 1.0;
        NSRect content = [state.window contentRectForFrameRect:state.window.frame];
        metrics->width = (int)size.width;
        metrics->height = (int)size.height;
        metrics->pixel_width = (int)lround(size.width * scale);
        metrics->pixel_height = (int)lround(size.height * scale);
        metrics->density = scale;
        metrics->display_scale = scale;
        metrics->x = (int)content.origin.x;
        metrics->y = (int)(kvw_primary_height() - (content.origin.y + content.size.height));
    }
}

void kvw_window_mouse_position(kvw_window *window, double *x, double *y) {
    @autoreleasepool {
        KVWWindowState *state = kvw_state(window);
        NSPoint point = [state.view convertPoint:state.window.mouseLocationOutsideOfEventStream fromView:nil];
        *x = point.x;
        *y = point.y;
    }
}

/* MARK: - Commands */

void kvw_window_set_title(kvw_window *window, const char *title) {
    @autoreleasepool {
        kvw_state(window).window.title = (title ? [NSString stringWithUTF8String:title] : nil) ?: @"";
    }
}

void kvw_window_set_size(kvw_window *window, int width, int height) {
    @autoreleasepool {
        KVWWindowState *state = kvw_state(window);
        /* The minimum holds for a size given by the program too; AppKit
           alone applies it to the user's drags only. */
        NSSize minimum = state.window.contentMinSize;
        NSSize size = NSMakeSize(MAX(MAX(1, width), minimum.width), MAX(MAX(1, height), minimum.height));
        if (NSEqualSizes(size, state.view.bounds.size)) return;
        /* Said by Kivy, so nothing to tell it. */
        state.reportedSize = size;
        [state setContentSizeKeepingTopLeft:size];
        state.reportedSize = state.view.bounds.size;
    }
}

void kvw_window_set_position(kvw_window *window, int x, int y) {
    @autoreleasepool {
        KVWWindowState *state = kvw_state(window);
        NSRect content = [state.window contentRectForFrameRect:state.window.frame];
        content.origin.x = x;
        content.origin.y = kvw_primary_height() - y - content.size.height;
        [state.window setFrameOrigin:[state.window frameRectForContentRect:content].origin];
    }
}

void kvw_window_set_minimum_size(kvw_window *window, int width, int height) {
    kvw_state(window).window.contentMinSize = NSMakeSize(MAX(0, width), MAX(0, height));
}

void kvw_window_set_borderless(kvw_window *window, int borderless) {
    @autoreleasepool {
        KVWWindowState *state = kvw_state(window);
        NSWindowStyleMask current = state.window.styleMask;
        if (current & NSWindowStyleMaskFullScreen) return;
        BOOL isBorderless = !(current & NSWindowStyleMaskTitled);
        if (isBorderless == (borderless != 0)) return;
        NSRect content = [state.window contentRectForFrameRect:state.window.frame];
        state.window.styleMask = kvw_style(borderless, state.resizable);
        [state.window setFrame:[state.window frameRectForContentRect:content] display:YES];
        [state.window makeFirstResponder:state.view];
    }
}

void kvw_window_set_fullscreen(kvw_window *window, kvw_fullscreen_mode mode) {
    @autoreleasepool {
        KVWWindowState *state = kvw_state(window);
        BOOL isFullscreen = (state.window.styleMask & NSWindowStyleMaskFullScreen) != 0;
        if (isFullscreen != (mode != KVW_FULLSCREEN_OFF)) [state.window toggleFullScreen:nil];
    }
}

void kvw_window_set_always_on_top(kvw_window *window, int on_top) {
    kvw_state(window).window.level = on_top ? NSFloatingWindowLevel : NSNormalWindowLevel;
}

int kvw_window_set_opacity(kvw_window *window, double opacity) {
    kvw_state(window).window.alphaValue = MIN(1.0, MAX(0.0, opacity));
    return 1;
}

double kvw_window_get_opacity(kvw_window *window) {
    return kvw_state(window).window.alphaValue;
}

void kvw_window_show(kvw_window *window) {
    @autoreleasepool {
        KVWWindowState *state = kvw_state(window);
        if (state.window.isVisible) return;
        [state.window makeKeyAndOrderFront:nil];
        [NSApp activateIgnoringOtherApps:YES];
        kvw_push_type(state.queue, KVW_EVENT_WINDOW_SHOWN);
    }
}

void kvw_window_hide(kvw_window *window) {
    @autoreleasepool {
        KVWWindowState *state = kvw_state(window);
        if (!state.window.isVisible) return;
        [state.window orderOut:nil];
        kvw_push_type(state.queue, KVW_EVENT_WINDOW_HIDDEN);
    }
}

void kvw_window_raise(kvw_window *window) {
    @autoreleasepool {
        [kvw_state(window).window makeKeyAndOrderFront:nil];
        [NSApp activateIgnoringOtherApps:YES];
    }
}

void kvw_window_minimize(kvw_window *window) {
    @autoreleasepool {
        [kvw_state(window).window miniaturize:nil];
    }
}

void kvw_window_maximize(kvw_window *window) {
    @autoreleasepool {
        KVWWindowState *state = kvw_state(window);
        if (![state isMaximized]) [state.window zoom:nil];
    }
}

void kvw_window_restore(kvw_window *window) {
    @autoreleasepool {
        KVWWindowState *state = kvw_state(window);
        if (state.window.isMiniaturized) {
            [state.window deminiaturize:nil];
        } else if ([state isMaximized]) {
            [state.window zoom:nil];
        }
    }
}

int kvw_window_set_icon(kvw_window *window, const char *path) {
    @autoreleasepool {
        if (!path) return 0;
        NSString *file = [NSString stringWithUTF8String:path];
        NSImage *image = file ? [[NSImage alloc] initWithContentsOfFile:file] : nil;
        if (!image) return 0;
        NSApp.applicationIconImage = image;
        return 1;
    }
}

void kvw_window_set_cursor_visible(kvw_window *window, int visible) {
    @autoreleasepool {
        KVWWindowState *state = kvw_state(window);
        state.cursorHidden = !visible;
        /* Asked where the pointer is: no enter or leave comes for a window
           made, or shown, under it. */
        NSPoint point = [state.view convertPoint:state.window.mouseLocationOutsideOfEventStream fromView:nil];
        state.pointerInside = state.window.isVisible && NSPointInRect(point, state.view.bounds);
        [state applyCursorVisibility];
    }
}

int kvw_window_set_cursor(kvw_window *window, const char *name) {
    @autoreleasepool {
        if (!name) return 0;
        NSCursor *cursor = nil;
        if (!strcmp(name, "arrow") || !strcmp(name, "wait") || !strcmp(name, "wait_arrow")) {
            cursor = [NSCursor arrowCursor];
        } else if (!strcmp(name, "ibeam")) {
            cursor = [NSCursor IBeamCursor];
        } else if (!strcmp(name, "crosshair")) {
            cursor = [NSCursor crosshairCursor];
        } else if (!strcmp(name, "hand")) {
            cursor = [NSCursor pointingHandCursor];
        } else if (!strcmp(name, "no")) {
            cursor = [NSCursor operationNotAllowedCursor];
        } else if (!strcmp(name, "size_we")) {
            cursor = [NSCursor resizeLeftRightCursor];
        } else if (!strcmp(name, "size_ns")) {
            cursor = [NSCursor resizeUpDownCursor];
        } else if (!strcmp(name, "size_all")) {
            cursor = [NSCursor openHandCursor];
        } else if (!strcmp(name, "size_nwse") || !strcmp(name, "size_nesw")) {
            /* AppKit has no public diagonal cursor before macOS 15. */
            cursor = [NSCursor crosshairCursor];
        } else {
            return 0;
        }
        KVWWindowState *state = kvw_state(window);
        state.view.cursor = cursor;
        [state.window invalidateCursorRectsForView:state.view];
        [cursor set];
        return 1;
    }
}

void kvw_window_grab_mouse(kvw_window *window, int grab) {
    /* AppKit cannot keep the pointer inside a window. */
}

void kvw_window_set_text_input(kvw_window *window, int active) {
    @autoreleasepool {
        KVWWindowState *state = kvw_state(window);
        if (state.view.textInputActive == (active != 0)) return;
        state.view.textInputActive = active != 0;
        if (!active) {
            [state.view unmarkText];
            [state.view.inputContext discardMarkedText];
        }
    }
}

int kvw_window_text_input_active(kvw_window *window) {
    return kvw_state(window).view.textInputActive ? 1 : 0;
}

/* MARK: - Clipboard */

static NSPasteboard *g_private_pasteboard = nil;

static NSPasteboard *kvw_pasteboard(void) { return g_private_pasteboard ?: NSPasteboard.generalPasteboard; }

void kvw_clipboard_use_private(int private_clipboard) {
    @autoreleasepool {
        if (private_clipboard) {
            if (!g_private_pasteboard) g_private_pasteboard = [NSPasteboard pasteboardWithUniqueName];
        } else if (g_private_pasteboard) {
            [g_private_pasteboard releaseGlobally];
            g_private_pasteboard = nil;
        }
    }
}

int kvw_clipboard_has_text(void) {
    @autoreleasepool {
        return [kvw_pasteboard() availableTypeFromArray:@[NSPasteboardTypeString]] != nil;
    }
}

char *kvw_clipboard_get_text(void) {
    @autoreleasepool {
        NSString *text = [kvw_pasteboard() stringForType:NSPasteboardTypeString];
        const char *utf8 = text.UTF8String;
        return utf8 ? strdup(utf8) : NULL;
    }
}

void kvw_clipboard_free(char *text) { free(text); }

int kvw_clipboard_set_text(const char *text) {
    @autoreleasepool {
        NSString *string = text ? [NSString stringWithUTF8String:text] : nil;
        if (!string) return 0;
        NSPasteboard *pasteboard = kvw_pasteboard();
        [pasteboard clearContents];
        return [pasteboard setString:string forType:NSPasteboardTypeString] ? 1 : 0;
    }
}

/* MARK: - Tests */

int kvw_window_test_event(kvw_window *window, const char *kind, double x, double y, int a, int b, const char *text) {
    @autoreleasepool {
        KVWWindowState *state = kvw_state(window);
        NSWindow *nsWindow = state.window;
        NSTimeInterval now = NSProcessInfo.processInfo.systemUptime;

        if (!strcmp(kind, "close")) {
            [nsWindow performClose:nil];
            return 1;
        }

        if (!strcmp(kind, "framesync")) {
            /* The display's own refreshes stop: the test's are the only
               ones. */
            state.testTicks = a != 0;
            if (@available(macOS 14.0, *)) {
                BOOL paused = state.testTicks;
                ((CADisplayLink *)state.displayLink).paused = paused;
                CADisplayLink *second = state.toldLink;
                if (second) kvw_on_teller(^{ second.paused = paused; });
            }
            g_frame_ticked = NO;
            g_frame_taken = 0;
            os_unfair_lock_lock(&g_told_lock);
            g_told_new = NO;
            g_told_taken = 0;
            os_unfair_lock_unlock(&g_told_lock);
            return 1;
        }

        if (!strcmp(kind, "frame")) {
            double period = x > 0 ? x : 1.0 / 60;
            if (y <= 0) {
                kvw_frame frame = {CACurrentMediaTime() + period, period};
                [state refreshed:frame];
            } else {
                /* On the main loop, as a display link's: it comes while
                   kvw_wait_frame() waits. */
                __weak KVWWindowState *weak = state;
                CFRunLoopTimerRef timer = CFRunLoopTimerCreateWithHandler(
                    NULL, CFAbsoluteTimeGetCurrent() + y, 0, 0, 0, ^(CFRunLoopTimerRef fired) {
                        kvw_frame frame = {CACurrentMediaTime() + period, period};
                        [weak refreshed:frame];
                    });
                CFRunLoopAddTimer(CFRunLoopGetMain(), timer, kCFRunLoopCommonModes);
                CFRelease(timer);
            }
            return 1;
        }

        if (!strcmp(kind, "liveresize")) {
            state.testTickInLiveResize = a != 0;
            /* Through the system's queue: it has to happen inside
               kvw_pump(), as a real one does. */
            NSEvent *event = [NSEvent otherEventWithType:NSEventTypeApplicationDefined
                                                location:NSZeroPoint
                                           modifierFlags:0
                                               timestamp:now
                                            windowNumber:nsWindow.windowNumber
                                                 context:nil
                                                 subtype:KVW_SUBTYPE_TEST_LIVE_RESIZE
                                                   data1:(NSInteger)x
                                                   data2:(NSInteger)y];
            if (!event) return 0;
            [NSApp postEvent:event atStart:NO];
            return 1;
        }

        if (!strcmp(kind, "wheel")) {
            CGEventRef cg = CGEventCreateScrollWheelEvent(NULL, kCGScrollEventUnitLine, 2, (int32_t)y, (int32_t)x);
            if (!cg) return 0;
            NSEvent *event = [NSEvent eventWithCGEvent:cg];
            CFRelease(cg);
            if (!event) return 0;
            [state.view scrollWheel:event];
            return 1;
        }

        if (!strncmp(kind, "mouse", 5)) {
            NSEventType type;
            BOOL right = a == KVW_BUTTON_RIGHT;
            if (!strcmp(kind, "mousemove")) {
                type = NSEventTypeMouseMoved;
            } else if (!strcmp(kind, "mousedown")) {
                type = right ? NSEventTypeRightMouseDown : NSEventTypeLeftMouseDown;
            } else if (!strcmp(kind, "mouseup")) {
                type = right ? NSEventTypeRightMouseUp : NSEventTypeLeftMouseUp;
            } else {
                return 0;
            }
            NSEvent *event = [NSEvent mouseEventWithType:type
                                                location:[state.view convertPoint:NSMakePoint(x, y) toView:nil]
                                           modifierFlags:kvw_flags_from_mods(b)
                                               timestamp:now
                                            windowNumber:nsWindow.windowNumber
                                                 context:nil
                                             eventNumber:0
                                              clickCount:1
                                                pressure:type == NSEventTypeMouseMoved ? 0 : 1];
            if (!event) return 0;
            /* To the view, not through the window: a window that is hidden
               or behind another (a test run in the background) would not
               pass it on, and moves come from the view's tracking area. */
            switch (type) {
            case NSEventTypeLeftMouseDown: [state.view mouseDown:event]; break;
            case NSEventTypeLeftMouseUp: [state.view mouseUp:event]; break;
            case NSEventTypeRightMouseDown: [state.view rightMouseDown:event]; break;
            case NSEventTypeRightMouseUp: [state.view rightMouseUp:event]; break;
            default: [state.view mouseMoved:event]; break;
            }
            return 1;
        }

        if (!strcmp(kind, "keydown") || !strcmp(kind, "keyup")) {
            BOOL down = !strcmp(kind, "keydown");
            int scancode = kvw_scancode((unsigned short)a);
            BOOL modifier = scancode >= 224 || scancode == 57;
            NSString *characters = text ? [NSString stringWithUTF8String:text] : @"";
            NSEvent *event = [NSEvent keyEventWithType:modifier ? NSEventTypeFlagsChanged
                                                                : (down ? NSEventTypeKeyDown : NSEventTypeKeyUp)
                                              location:NSZeroPoint
                                         modifierFlags:kvw_flags_from_mods(b)
                                             timestamp:now
                                          windowNumber:nsWindow.windowNumber
                                               context:nil
                                            characters:modifier ? @"" : (characters ?: @"")
                           charactersIgnoringModifiers:modifier ? @"" : (characters ?: @"")
                                             isARepeat:NO
                                               keyCode:(unsigned short)a];
            if (!event) return 0;
            /* To the view, not through the window: a window that is not key
               (a test run in the background) would not pass keys on. */
            if (modifier) {
                [state.view flagsChanged:event];
            } else if (down) {
                [state.view keyDown:event];
            } else {
                [state.view keyUp:event];
            }
            return 1;
        }
        return 0;
    }
}
