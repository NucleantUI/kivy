/*
 * _window_vulkan_implem.h - the native half of Kivy's Vulkan window.
 *
 * A window, its input and the handle a Vulkan surface is made on, with no
 * type of any platform in the api. _window_vulkan.pyx is written against
 * this header only; one file per platform implements it:
 *
 *   _window_vulkan_macos.m     AppKit: NSWindow, a CAMetalLayer-backed view
 *
 * A new platform is a new file (and its row in setup.py).
 *
 * The api is a poll model, as Kivy's loop is: kvw_pump() drains the
 * system's queue without blocking and turns what it finds into kvw_events,
 * each into the queue of the window it happened in;
 * kvw_window_poll_event() hands a window's out one by one.
 *
 * Any number of windows can exist at once. Nothing here is "the" window:
 * what is a window's takes the window, and only what is the application's
 * or the system's (the pump, the modifier keys, the theme, the clipboard)
 * does not.
 *
 * Units: positions and sizes are in window coordinates ("points"), origin
 * at the top left of the window's content, y down. Pixels are points times
 * the density. Key codes, scan codes and modifier bits are SDL's numbers:
 * Kivy's key maps are written in them.
 *
 * Everything here is called from the thread that called kvw_init(), which
 * has to be the process's main thread where the system asks for it (AppKit
 * does).
 */

#ifndef KIVY_WINDOW_VULKAN_IMPLEM_H
#define KIVY_WINDOW_VULKAN_IMPLEM_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct kvw_window kvw_window;

/* MARK: - Events */

typedef enum kvw_event_type {
    KVW_EVENT_NONE = 0,

    KVW_EVENT_QUIT,                         /* the application is asked to end:
                                               given to every window */
    KVW_EVENT_WINDOW_CLOSE,                 /* the window is asked to close */
    KVW_EVENT_WINDOW_RESIZED,               /* a, b: new width, height */
    KVW_EVENT_WINDOW_MOVED,                 /* a, b: new x, y on the screen */
    KVW_EVENT_WINDOW_EXPOSED,
    KVW_EVENT_WINDOW_MINIMIZED,
    KVW_EVENT_WINDOW_MAXIMIZED,
    KVW_EVENT_WINDOW_RESTORED,
    KVW_EVENT_WINDOW_SHOWN,
    KVW_EVENT_WINDOW_HIDDEN,
    KVW_EVENT_WINDOW_FOCUS_GAINED,
    KVW_EVENT_WINDOW_FOCUS_LOST,
    KVW_EVENT_WINDOW_ENTER,                 /* the pointer came in */
    KVW_EVENT_WINDOW_LEAVE,
    KVW_EVENT_WINDOW_DISPLAY_CHANGED,       /* a: display index */
    KVW_EVENT_WINDOW_PIXEL_SIZE_CHANGED,    /* same points, other pixels */
    KVW_EVENT_WINDOW_DISPLAY_SCALE_CHANGED,

    KVW_EVENT_MOUSE_MOTION,                 /* x, y */
    KVW_EVENT_MOUSE_BUTTON_DOWN,            /* x, y; a: button (KVW_BUTTON_*) */
    KVW_EVENT_MOUSE_BUTTON_UP,
    KVW_EVENT_MOUSE_WHEEL,                  /* x, y: amounts, SDL's signs:
                                               y > 0 away from the user,
                                               x > 0 to the right */

    KVW_EVENT_FINGER_DOWN,                  /* id; x, y in 0..1; pressure */
    KVW_EVENT_FINGER_MOTION,
    KVW_EVENT_FINGER_UP,

    KVW_EVENT_KEY_DOWN,                     /* a: key code, b: scan code,
                                               c: modifiers, d: 1 if a repeat */
    KVW_EVENT_KEY_UP,
    KVW_EVENT_TEXT_INPUT,                   /* text */
    KVW_EVENT_TEXT_EDIT,                    /* text being composed;
                                               a, b: selection start and
                                               length in it, in characters */

    KVW_EVENT_DROP_BEGIN,
    KVW_EVENT_DROP_FILE,                    /* text: the path */
    KVW_EVENT_DROP_TEXT,                    /* text */
    KVW_EVENT_DROP_END
} kvw_event_type;

enum {
    KVW_BUTTON_LEFT = 1,
    KVW_BUTTON_MIDDLE = 2,
    KVW_BUTTON_RIGHT = 3,
    KVW_BUTTON_X1 = 4,
    KVW_BUTTON_X2 = 5
};

/* SDL's KMOD_* bits. */
enum {
    KVW_MOD_LSHIFT = 0x0001,
    KVW_MOD_RSHIFT = 0x0002,
    KVW_MOD_LCTRL = 0x0040,
    KVW_MOD_RCTRL = 0x0080,
    KVW_MOD_LALT = 0x0100,
    KVW_MOD_RALT = 0x0200,
    KVW_MOD_LGUI = 0x0400,
    KVW_MOD_RGUI = 0x0800,
    KVW_MOD_NUM = 0x1000,
    KVW_MOD_CAPS = 0x2000
};

typedef struct kvw_event {
    kvw_event_type type;
    double x, y;
    int32_t a, b, c, d;
    int64_t id;
    double pressure;
    /* UTF-8, or NULL. Owned by the event: kvw_event_release() frees it. */
    char *text;
} kvw_event;

/* MARK: - Application */

/* Makes the process an application the system shows (a Dock icon, a menu
   with Quit, the front). Safe to call more than once. 0 on failure. */
int kvw_init(void);

/* Moves what the system has queued into the windows' event queues, without
   waiting. For every window at once: the system has one queue. */
void kvw_pump(void);

/* Sleeps until the system has something queued, or `timeout` seconds have
   passed (negative: no limit). Does not take anything off the queue. */
void kvw_wait(double timeout);

/* Frees what an event owns, once it is read. */
void kvw_event_release(kvw_event *event);

/* The modifiers held right now (KVW_MOD_*). */
int kvw_key_modifiers(void);

/* "light", "dark" or "unknown". */
const char *kvw_system_theme(void);

/* MARK: - Window */

typedef enum kvw_window_state {
    KVW_STATE_VISIBLE = 0,
    KVW_STATE_HIDDEN,
    KVW_STATE_MAXIMIZED,
    KVW_STATE_MINIMIZED
} kvw_window_state;

typedef enum kvw_fullscreen_mode {
    KVW_FULLSCREEN_OFF = 0,
    KVW_FULLSCREEN_ON
} kvw_fullscreen_mode;

typedef struct kvw_window_config {
    int has_position;       /* 0: the system places the window */
    int x, y;
    int width, height;
    int resizable;
    int borderless;
    kvw_fullscreen_mode fullscreen;
    kvw_window_state state;
    const char *title;      /* UTF-8 or NULL */
} kvw_window_config;

typedef struct kvw_metrics {
    int width, height;              /* content size */
    int pixel_width, pixel_height;  /* the same in pixels */
    double density;                 /* pixels per point */
    double display_scale;           /* the display's scale against 96 dpi */
    int x, y;                       /* content's top left on the screen */
} kvw_metrics;

/* While the system holds the event loop (a window being dragged to a new
   size) kvw_pump() does not return; this is called from inside it instead,
   each time the size changes, so that a frame can be drawn. */
typedef void (*kvw_resize_callback)(kvw_window *window, int width, int height, void *userdata);

kvw_window *kvw_window_create(const kvw_window_config *config);
void kvw_window_destroy(kvw_window *window);
void kvw_window_set_resize_callback(kvw_window *window, kvw_resize_callback callback, void *userdata);

/* Pops the window's oldest event into `event`. 0 when there is none. */
int kvw_window_poll_event(kvw_window *window, kvw_event *event);

/* What the Vulkan surface is made on (vkgl_surface_create's
   native_handle): a CAMetalLayer on Apple. Valid until the window is
   destroyed. */
void *kvw_window_surface_handle(kvw_window *window);

/* The system's own window object (an NSWindow on macOS). */
void *kvw_window_native(kvw_window *window);

void kvw_window_metrics(kvw_window *window, kvw_metrics *metrics);

/* The pointer, in window coordinates, wherever it is. */
void kvw_window_mouse_position(kvw_window *window, double *x, double *y);

/* MARK: - Commands */

void kvw_window_set_title(kvw_window *window, const char *title);
void kvw_window_set_size(kvw_window *window, int width, int height);
void kvw_window_set_position(kvw_window *window, int x, int y);
void kvw_window_set_minimum_size(kvw_window *window, int width, int height);
void kvw_window_set_borderless(kvw_window *window, int borderless);
void kvw_window_set_fullscreen(kvw_window *window, kvw_fullscreen_mode mode);
void kvw_window_set_always_on_top(kvw_window *window, int on_top);
/* 0 when the system could not. */
int kvw_window_set_opacity(kvw_window *window, double opacity);
double kvw_window_get_opacity(kvw_window *window);
void kvw_window_show(kvw_window *window);
void kvw_window_hide(kvw_window *window);
void kvw_window_raise(kvw_window *window);
void kvw_window_minimize(kvw_window *window);
void kvw_window_maximize(kvw_window *window);
void kvw_window_restore(kvw_window *window);
/* An image file as the application's icon. 0 if it could not be read. */
int kvw_window_set_icon(kvw_window *window, const char *path);

/* Whether the cursor shows while it is over this window. */
void kvw_window_set_cursor_visible(kvw_window *window, int visible);
/* Kivy's cursor names ("arrow", "ibeam", "hand", ...). 0 if unknown. */
int kvw_window_set_cursor(kvw_window *window, const char *name);
void kvw_window_grab_mouse(kvw_window *window, int grab);
/* The display may sleep only when no window refuses it. */
void kvw_window_set_allow_screensaver(kvw_window *window, int allow);

/* Text input: while on, keys are also given to the system's input methods
   and what they produce arrives as TEXT_INPUT / TEXT_EDIT. */
void kvw_window_set_text_input(kvw_window *window, int active);
int kvw_window_text_input_active(kvw_window *window);

/* MARK: - Clipboard */

/* The system's clipboard, as text. Needs no window and no kvw_init(). */
int kvw_clipboard_has_text(void);
/* UTF-8, to be freed with kvw_clipboard_free(); NULL when there is none. */
char *kvw_clipboard_get_text(void);
void kvw_clipboard_free(char *text);
/* 0 when the system did not take it. */
int kvw_clipboard_set_text(const char *text);
/* For tests: a clipboard of this process's own in place of the system's,
   so that a test run does not throw away what the user copied. */
void kvw_clipboard_use_private(int private_clipboard);

/* MARK: - Frames */

/* A refresh of a display a window is on. */
typedef struct kvw_frame {
    /* When the frame now to be drawn reaches the display, in seconds, on a
       clock of the display's own: only differences mean something. */
    double timestamp;
    /* From one refresh to the next, in seconds. */
    double period;
} kvw_frame;

/* A refresh that came while the system holds the event loop (a window
   dragged to a new size, a menu held open), when kvw_wait_frame() cannot
   return: called from inside kvw_pump() so that a frame can be drawn. */
typedef void (*kvw_frame_callback)(kvw_window *window, const kvw_frame *frame, void *userdata);

/* Whether the refreshes of the display the window is on count as frames.
   Off by default. It follows the window from display to display, and does
   not depend on the window being shown: a hidden or covered window is
   still on a display. 0 where the system cannot tell the refreshes. */
int kvw_window_set_frame_sync(kvw_window *window, int enabled);
void kvw_window_set_frame_callback(kvw_window *window, kvw_frame_callback callback, void *userdata);

/* Refreshes a second of the display the window is on; 0 when unknown. */
double kvw_window_refresh_rate(kvw_window *window);

/* 1 while a window with frame sync on exists: there is a display whose
   refreshes kvw_wait_frame() can wait for. */
int kvw_frame_sync_active(void);

/* Does what kvw_pump() does until a display has refreshed since the last
   call, or `timeout` seconds have passed. 1 with `frame` filled. 0 after
   the timeout (the display sleeps), when no window has frame sync on, and
   when called from inside kvw_pump() (from one of the callbacks). */
int kvw_wait_frame(double timeout, kvw_frame *frame);

/* Ends a wait for the next refresh now, with none: kvw_wait_frame()
   returns 0 (the one going on, or else the next), and kvw_frame_fd() has
   something to read. From any thread. */
void kvw_interrupt_frame_wait(void);

/* For a loop that cannot stay in kvw_wait_frame() until the next refresh,
   as it has other things to run meanwhile (an async one): a file descriptor
   that has something to read from the moment a display has refreshed, or
   kvw_interrupt_frame_wait() was called, until kvw_take_frame(). Never read
   from it. The refreshes are told by a thread of their own from the first
   call on. -1 where the system cannot. */
int kvw_frame_fd(void);

/* The refresh that came since the last call, without waiting: 1 with
   `frame` filled, 0 when there is none. Empties kvw_frame_fd(). */
int kvw_take_frame(kvw_frame *frame);

/* MARK: - Tests */

/* Sends the window a made-up system event, through the same path a real
   one takes, so the translation can be tested with no hand on the mouse.
   `kind`: "mousemove", "mousedown", "mouseup" (a: button, b: KVW_MOD_*
   held), "wheel" (x, y: amounts), "keydown", "keyup" (a: the platform's own
   virtual key code, b: KVW_MOD_* held, text: the characters it types),
   "close" (the window's close button), "liveresize" (x, y: the size the
   window is dragged to; it happens at the next kvw_pump(), from inside it,
   as when the system holds the event loop; a: 1 for a refresh of the
   display to come during it), "framesync" (a: 1 stops the refreshes of the
   window's display from being told, so that only made-up ones come; 0 ends
   that), "frame" (a refresh
   of the window's display; x: its period in seconds, y: how long from now
   it comes, 0 for at once). 0 if not supported. */
int kvw_window_test_event(kvw_window *window, const char *kind, double x, double y, int a, int b, const char *text);

#ifdef __cplusplus
}
#endif

#endif /* KIVY_WINDOW_VULKAN_IMPLEM_H */
