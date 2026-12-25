__all__ = ('_WindowVulkanStorage', 'frame_sync_active', 'wait_frame',
           'interrupt_frame_wait', 'frame_fileno', 'take_frame',
           'clipboard_has_text',
           'clipboard_get_text', 'clipboard_set_text',
           'clipboard_use_private')

from collections import deque
from libc.stdint cimport int32_t, int64_t, uintptr_t
from libc.string cimport memset

from kivy.config import Config
from kivy.graphics.vulkan_backend.vulkan_context import VulkanSurface
from kivy.logger import Logger
from kivy.utils import platform


cdef extern from "_window_vulkan_implem.h" nogil:
    ctypedef struct kvw_window:
        pass

    ctypedef enum kvw_event_type:
        KVW_EVENT_NONE
        KVW_EVENT_QUIT
        KVW_EVENT_WINDOW_CLOSE
        KVW_EVENT_WINDOW_RESIZED
        KVW_EVENT_WINDOW_MOVED
        KVW_EVENT_WINDOW_EXPOSED
        KVW_EVENT_WINDOW_MINIMIZED
        KVW_EVENT_WINDOW_MAXIMIZED
        KVW_EVENT_WINDOW_RESTORED
        KVW_EVENT_WINDOW_SHOWN
        KVW_EVENT_WINDOW_HIDDEN
        KVW_EVENT_WINDOW_FOCUS_GAINED
        KVW_EVENT_WINDOW_FOCUS_LOST
        KVW_EVENT_WINDOW_ENTER
        KVW_EVENT_WINDOW_LEAVE
        KVW_EVENT_WINDOW_DISPLAY_CHANGED
        KVW_EVENT_WINDOW_PIXEL_SIZE_CHANGED
        KVW_EVENT_WINDOW_DISPLAY_SCALE_CHANGED
        KVW_EVENT_MOUSE_MOTION
        KVW_EVENT_MOUSE_BUTTON_DOWN
        KVW_EVENT_MOUSE_BUTTON_UP
        KVW_EVENT_MOUSE_WHEEL
        KVW_EVENT_FINGER_DOWN
        KVW_EVENT_FINGER_MOTION
        KVW_EVENT_FINGER_UP
        KVW_EVENT_KEY_DOWN
        KVW_EVENT_KEY_UP
        KVW_EVENT_TEXT_INPUT
        KVW_EVENT_TEXT_EDIT
        KVW_EVENT_DROP_BEGIN
        KVW_EVENT_DROP_FILE
        KVW_EVENT_DROP_TEXT
        KVW_EVENT_DROP_END

    ctypedef struct kvw_event:
        kvw_event_type type
        double x
        double y
        int32_t a
        int32_t b
        int32_t c
        int32_t d
        int64_t id
        double pressure
        char *text

    int kvw_init()
    void kvw_pump()
    void kvw_wait(double timeout)
    void kvw_event_release(kvw_event *event)
    int kvw_key_modifiers()
    const char *kvw_system_theme()

    ctypedef enum kvw_window_state:
        KVW_STATE_VISIBLE
        KVW_STATE_HIDDEN
        KVW_STATE_MAXIMIZED
        KVW_STATE_MINIMIZED

    ctypedef enum kvw_fullscreen_mode:
        KVW_FULLSCREEN_OFF
        KVW_FULLSCREEN_ON

    ctypedef struct kvw_window_config:
        int has_position
        int x
        int y
        int width
        int height
        int resizable
        int borderless
        kvw_fullscreen_mode fullscreen
        kvw_window_state state
        const char *title

    ctypedef struct kvw_metrics:
        int width
        int height
        int pixel_width
        int pixel_height
        double density
        double display_scale
        int x
        int y

    ctypedef void (*kvw_resize_callback)(
        kvw_window *window, int width, int height, void *userdata)

    ctypedef struct kvw_frame:
        double timestamp
        double period

    ctypedef void (*kvw_frame_callback)(
        kvw_window *window, const kvw_frame *frame, void *userdata)

    int kvw_window_set_frame_sync(kvw_window *window, int enabled)
    void kvw_window_set_frame_callback(
        kvw_window *window, kvw_frame_callback callback, void *userdata)
    double kvw_window_refresh_rate(kvw_window *window)
    int kvw_frame_sync_active()
    int kvw_wait_frame(double timeout, kvw_frame *frame) nogil
    void kvw_interrupt_frame_wait() nogil
    int kvw_frame_fd()
    int kvw_take_frame(kvw_frame *frame)

    kvw_window *kvw_window_create(const kvw_window_config *config)
    void kvw_window_destroy(kvw_window *window)
    void kvw_window_set_resize_callback(
        kvw_window *window, kvw_resize_callback callback, void *userdata)
    int kvw_window_poll_event(kvw_window *window, kvw_event *event)
    void *kvw_window_surface_handle(kvw_window *window)
    void *kvw_window_native(kvw_window *window)
    void kvw_window_metrics(kvw_window *window, kvw_metrics *metrics)
    void kvw_window_mouse_position(kvw_window *window, double *x, double *y)

    void kvw_window_set_title(kvw_window *window, const char *title)
    void kvw_window_set_size(kvw_window *window, int width, int height)
    void kvw_window_set_position(kvw_window *window, int x, int y)
    void kvw_window_set_minimum_size(kvw_window *window, int width, int height)
    void kvw_window_set_borderless(kvw_window *window, int borderless)
    void kvw_window_set_fullscreen(kvw_window *window, kvw_fullscreen_mode mode)
    void kvw_window_set_always_on_top(kvw_window *window, int on_top)
    int kvw_window_set_opacity(kvw_window *window, double opacity)
    double kvw_window_get_opacity(kvw_window *window)
    void kvw_window_show(kvw_window *window)
    void kvw_window_hide(kvw_window *window)
    void kvw_window_raise(kvw_window *window)
    void kvw_window_minimize(kvw_window *window)
    void kvw_window_maximize(kvw_window *window)
    void kvw_window_restore(kvw_window *window)
    int kvw_window_set_icon(kvw_window *window, const char *path)
    void kvw_window_set_cursor_visible(kvw_window *window, int visible)
    int kvw_window_set_cursor(kvw_window *window, const char *name)
    void kvw_window_grab_mouse(kvw_window *window, int grab)
    void kvw_window_set_allow_screensaver(kvw_window *window, int allow)
    void kvw_window_set_text_input(kvw_window *window, int active)
    int kvw_window_text_input_active(kvw_window *window)

    int kvw_clipboard_has_text()
    char *kvw_clipboard_get_text()
    void kvw_clipboard_free(char *text)
    int kvw_clipboard_set_text(const char *text)
    void kvw_clipboard_use_private(int private_clipboard)

    int kvw_window_test_event(
        kvw_window *window, const char *kind, double x, double y,
        int a, int b, const char *text)


# The events that carry nothing but their name.
cdef dict _PLAIN_EVENTS = {
    <int>KVW_EVENT_QUIT: ('quit', ),
    <int>KVW_EVENT_WINDOW_CLOSE: ('windowclose', ),
    <int>KVW_EVENT_WINDOW_EXPOSED: ('windowexposed', ),
    <int>KVW_EVENT_WINDOW_MINIMIZED: ('windowminimized', ),
    <int>KVW_EVENT_WINDOW_MAXIMIZED: ('windowmaximized', ),
    <int>KVW_EVENT_WINDOW_RESTORED: ('windowrestored', ),
    <int>KVW_EVENT_WINDOW_SHOWN: ('windowshown', ),
    <int>KVW_EVENT_WINDOW_HIDDEN: ('windowhidden', ),
    <int>KVW_EVENT_WINDOW_FOCUS_GAINED: ('windowfocusgained', ),
    <int>KVW_EVENT_WINDOW_FOCUS_LOST: ('windowfocuslost', ),
    <int>KVW_EVENT_WINDOW_ENTER: ('windowenter', ),
    <int>KVW_EVENT_WINDOW_LEAVE: ('windowleave', ),
    <int>KVW_EVENT_WINDOW_PIXEL_SIZE_CHANGED: ('windowpixelsizechanged', ),
    <int>KVW_EVENT_WINDOW_DISPLAY_SCALE_CHANGED: (
        'windowdisplayscalechanged', ),
    <int>KVW_EVENT_DROP_BEGIN: ('dropbegin', ),
    <int>KVW_EVENT_DROP_END: ('dropend', ),
}

cdef dict _FINGER_EVENTS = {
    <int>KVW_EVENT_FINGER_DOWN: 'fingerdown',
    <int>KVW_EVENT_FINGER_MOTION: 'fingermotion',
    <int>KVW_EVENT_FINGER_UP: 'fingerup',
}


cdef object _event_tuple(kvw_event *event):
    # The tuple Kivy's half reads for an event, or None to skip it.
    cdef int kind = <int>event.type
    cdef bytes text = event.text if event.text != NULL else b''

    plain = _PLAIN_EVENTS.get(kind)
    if plain is not None:
        return plain

    if kind == KVW_EVENT_MOUSE_MOTION:
        return ('mousemotion', event.x, event.y)
    if kind == KVW_EVENT_MOUSE_BUTTON_DOWN:
        return ('mousebuttondown', event.x, event.y, event.a)
    if kind == KVW_EVENT_MOUSE_BUTTON_UP:
        return ('mousebuttonup', event.x, event.y, event.a)
    if kind == KVW_EVENT_MOUSE_WHEEL:
        # The names are Kivy's, from the content's point of view: a wheel
        # turned away from the user is 'down'. One axis per event.
        if event.x != 0:
            suffix = 'left' if event.x > 0 else 'right'
        elif event.y != 0:
            suffix = 'down' if event.y > 0 else 'up'
        else:
            return None
        return ('mousewheel' + suffix, event.x, event.y, None)

    if kind in _FINGER_EVENTS:
        return (_FINGER_EVENTS[kind], event.id, event.x, event.y,
                event.pressure)

    if kind == KVW_EVENT_KEY_DOWN:
        return ('keydown', event.c, event.a, event.b, None)
    if kind == KVW_EVENT_KEY_UP:
        return ('keyup', event.c, event.a, event.b, None)
    if kind == KVW_EVENT_TEXT_INPUT:
        return ('textinput', text.decode('utf-8', 'replace'))
    if kind == KVW_EVENT_TEXT_EDIT:
        return ('textedit', text.decode('utf-8', 'replace'),
                event.a, event.b)

    if kind == KVW_EVENT_WINDOW_RESIZED:
        return ('windowresized', event.a, event.b)
    if kind == KVW_EVENT_WINDOW_MOVED:
        return ('windowmoved', event.a, event.b)
    if kind == KVW_EVENT_WINDOW_DISPLAY_CHANGED:
        return ('windowdisplaychanged', event.a)

    # Kivy gives what is dropped as bytes.
    if kind == KVW_EVENT_DROP_FILE:
        return ('dropfile', text)
    if kind == KVW_EVENT_DROP_TEXT:
        return ('droptext', text)
    return None


def clipboard_has_text():
    return bool(kvw_clipboard_has_text())


def clipboard_get_text():
    cdef char *text = kvw_clipboard_get_text()
    if text == NULL:
        return ''
    try:
        return (<bytes>text).decode('utf-8', 'replace')
    finally:
        kvw_clipboard_free(text)


def clipboard_set_text(text):
    cdef bytes data
    if isinstance(text, bytes):
        data = text
    else:
        data = str(text).encode('utf-8')
    # A C string ends at its first zero.
    data = data.split(b'\x00', 1)[0]
    return bool(kvw_clipboard_set_text(data))


def clipboard_use_private(private):
    kvw_clipboard_use_private(1 if private else 0)


cdef void _on_live_resize(kvw_window *window, int width, int height,
                          void *userdata) noexcept with gil:
    # Called from inside kvw_pump() while the system holds the event loop.
    cdef _WindowVulkanStorage storage = <_WindowVulkanStorage>userdata
    try:
        storage._live_resize(width, height)
    except BaseException as error:
        # There is no Python frame above to raise into: keep it for poll().
        if storage._pending_error is None:
            storage._pending_error = error


# A refresh that came while the system held the event loop: wait_frame()
# gives it to the frame drawn from the callback.
cdef object _nested_frame = None


def frame_sync_active():
    return bool(kvw_frame_sync_active()) or _nested_frame is not None


def wait_frame(double timeout):
    global _nested_frame
    cdef kvw_frame frame
    cdef int got
    if _nested_frame is not None:
        nested, _nested_frame = _nested_frame, None
        return nested
    with nogil:
        got = kvw_wait_frame(timeout, &frame)
    if not got:
        return None
    return frame.timestamp, frame.period


def interrupt_frame_wait():
    kvw_interrupt_frame_wait()


def frame_fileno():
    return kvw_frame_fd()


def take_frame():
    cdef kvw_frame frame
    if not kvw_take_frame(&frame):
        return None
    return frame.timestamp, frame.period


cdef void _on_nested_frame(kvw_window *window, const kvw_frame *frame,
                           void *userdata) noexcept with gil:
    # Called from inside kvw_pump() while the system holds the event loop.
    global _nested_frame
    cdef _WindowVulkanStorage storage = <_WindowVulkanStorage>userdata
    _nested_frame = (frame.timestamp, frame.period)
    try:
        if storage._event_filter is not None:
            storage._event_filter('displayframe')
    except BaseException as error:
        if storage._pending_error is None:
            storage._pending_error = error
    finally:
        _nested_frame = None


cdef class _WindowVulkanStorage:
    cdef kvw_window *_window
    cdef readonly object surface
    cdef object _event_filter
    cdef object _pending_error
    cdef object _pushed
    cdef tuple _surface_size
    cdef readonly bint frame_sync

    def __cinit__(self):
        self._window = NULL
        self.surface = None
        self._event_filter = None
        self._pending_error = None
        self._pushed = deque()
        self._surface_size = (0, 0)

    def __dealloc__(self):
        if self._window != NULL:
            kvw_window_set_resize_callback(self._window, NULL, NULL)
            kvw_window_set_frame_callback(self._window, NULL, NULL)

    # -- lifetime

    def set_event_filter(self, event_filter):
        self._event_filter = event_filter

    def setup_window(self, x, y, width, height, borderless, fullscreen,
                     resizable, state):
        cdef kvw_window_config config
        cdef kvw_metrics metrics

        if self._window != NULL:
            raise RuntimeError('WindowVulkan: the window already exists')
        if not kvw_init():
            raise RuntimeError(
                'WindowVulkan: the system gave no application to open a '
                'window in')

        memset(&config, 0, sizeof(config))
        if x is not None and y is not None:
            config.has_position = 1
            config.x = int(x)
            config.y = int(y)
        config.width = max(1, int(width))
        config.height = max(1, int(height))
        config.resizable = 1 if resizable else 0
        config.borderless = 1 if borderless else 0
        config.fullscreen = (
            KVW_FULLSCREEN_ON if fullscreen in (True, 'auto')
            else KVW_FULLSCREEN_OFF)
        config.state = {
            'hidden': KVW_STATE_HIDDEN,
            'maximized': KVW_STATE_MAXIMIZED,
            'minimized': KVW_STATE_MINIMIZED,
        }.get(state, KVW_STATE_VISIBLE)
        # Kivy names the window afterwards (set_window_title).
        config.title = NULL

        self._window = kvw_window_create(&config)
        if self._window == NULL:
            raise RuntimeError('WindowVulkan: the window could not be made')
        kvw_window_set_resize_callback(
            self._window, _on_live_resize, <void *>self)
        kvw_window_set_frame_callback(
            self._window, _on_nested_frame, <void *>self)

        kvw_window_metrics(self._window, &metrics)
        self._surface_size = (
            max(1, metrics.pixel_width), max(1, metrics.pixel_height))
        self.surface = VulkanSurface(
            self._surface_size[0], self._surface_size[1],
            native_handle=<uintptr_t>kvw_window_surface_handle(self._window))
        vsync = Config.get('graphics', 'vsync', fallback='')
        if vsync not in ('', 'none'):
            try:
                self.surface.set_vsync(int(vsync) != 0)
            except ValueError:
                Logger.warning(
                    'WindowVulkan: graphics.vsync is not a number: '
                    '%r' % vsync)
        # The display's refreshes are what ticks the Clock (see
        # wait_frame), whatever `vsync` says about handing a frame over.
        self.frame_sync = self.set_frame_sync(True)
        if not self.frame_sync:
            self.teardown_window()
            raise RuntimeError(
                'WindowVulkan: this system does not tell the refreshes of '
                'the display, which are what clocks the frames')
        return metrics.width, metrics.height

    def teardown_window(self):
        # The surface first: it is made on the window's layer.
        if self.surface is not None:
            self.surface.destroy()
            self.surface = None
        if self._window != NULL:
            kvw_window_set_resize_callback(self._window, NULL, NULL)
            kvw_window_set_frame_callback(self._window, NULL, NULL)
            kvw_window_destroy(self._window)
            self._window = NULL

    cdef _sync_surface(self):
        # Bring the surface to the window's size in pixels.
        cdef kvw_metrics metrics
        if self.surface is None or self._window == NULL:
            return
        kvw_window_metrics(self._window, &metrics)
        size = (max(1, metrics.pixel_width), max(1, metrics.pixel_height))
        if size != self._surface_size:
            self._surface_size = size
            self.surface.resize(size[0], size[1])

    def resize_window(self, width, height):
        cdef kvw_metrics metrics
        if self._window == NULL:
            return
        kvw_window_metrics(self._window, &metrics)
        if (int(width), int(height)) != (metrics.width, metrics.height):
            kvw_window_set_size(self._window, int(width), int(height))
        self._sync_surface()

    def make_current(self):
        if self.surface is not None:
            self.surface.make_current()

    def flip(self):
        if self.surface is not None:
            # The density can change with no change of size in points (the
            # window dragged to another display).
            self._sync_surface()
            self.surface.present()

    cdef _live_resize(self, int width, int height):
        if self._event_filter is not None:
            self._event_filter('windowresized', width, height)

    # -- events

    def push(self, *event):
        self._pushed.append(event)

    def test_event(self, kind, x=0., y=0., a=0, b=0, text=None):
        cdef bytes c_kind = kind.encode('utf-8')
        cdef bytes c_text = text.encode('utf-8') if text is not None else b''
        if self._window == NULL:
            return False
        return bool(kvw_window_test_event(
            self._window, c_kind, x, y, a, b,
            <const char *>c_text if text is not None else NULL))

    def poll(self):
        cdef kvw_event event

        if self._pushed:
            return self._pushed.popleft()

        if self._window == NULL:
            return False
        if not kvw_window_poll_event(self._window, &event):
            # The pump is every window's: what it finds for another window
            # waits in that window's queue. The GIL is let go: during a live
            # resize the system keeps kvw_pump() for as long as the mouse is
            # held, and calls _on_live_resize from inside it.
            with nogil:
                kvw_pump()
            if self._pending_error is not None:
                error, self._pending_error = self._pending_error, None
                raise error
            # A callback from inside the pump may have closed the window.
            if self._window == NULL or not kvw_window_poll_event(
                    self._window, &event):
                return False
        try:
            return _event_tuple(&event)
        finally:
            kvw_event_release(&event)

    def wait_event(self):
        if self._pushed:
            return
        with nogil:
            kvw_wait(-1)

    def set_frame_sync(self, enabled):
        if self._window == NULL:
            return False
        return bool(kvw_window_set_frame_sync(self._window, bool(enabled)))

    def get_refresh_rate(self):
        if self._window == NULL:
            return 0.
        return kvw_window_refresh_rate(self._window)

    def get_current_key_modifiers(self):
        return kvw_key_modifiers()

    def get_relative_mouse_pos(self):
        cdef double x = 0, y = 0
        if self._window != NULL:
            kvw_window_mouse_position(self._window, &x, &y)
        return x, y

    # -- metrics

    cdef kvw_metrics _metrics(self):
        cdef kvw_metrics metrics
        memset(&metrics, 0, sizeof(metrics))
        metrics.density = 1.
        metrics.display_scale = 1.
        if self._window != NULL:
            kvw_window_metrics(self._window, &metrics)
        return metrics

    @property
    def window_size(self):
        cdef kvw_metrics metrics = self._metrics()
        return [metrics.width, metrics.height]

    @property
    def window_pixel_size(self):
        cdef kvw_metrics metrics = self._metrics()
        return metrics.pixel_width, metrics.pixel_height

    def get_window_pixel_density(self):
        return self._metrics().density

    def get_window_display_scale(self):
        return self._metrics().display_scale

    def get_window_pos(self):
        cdef kvw_metrics metrics = self._metrics()
        return metrics.x, metrics.y

    def get_window_opacity(self):
        if self._window == NULL:
            return 1.
        return kvw_window_get_opacity(self._window)

    def get_window_info(self):
        if self._window == NULL:
            return None
        # window_info is not cimported: its declarations would bring the
        # platforms' headers into this file.
        from kivy.core.window.window_info import window_info_from_native
        return window_info_from_native(
            platform, <uintptr_t>kvw_window_native(self._window))

    def get_native_handle(self):
        info = self.get_window_info()
        if info is None:
            return None
        return info.native_handle

    def get_system_theme(self):
        return kvw_system_theme().decode('utf-8')

    # -- commands

    def set_window_pos(self, x, y):
        if self._window != NULL:
            kvw_window_set_position(self._window, int(x), int(y))

    def set_window_opacity(self, opacity):
        if self._window == NULL:
            return False
        return bool(kvw_window_set_opacity(
            self._window, min(1., max(0., opacity))))

    def set_window_title(self, title):
        cdef bytes c_title = str(title).encode('utf-8')
        if self._window != NULL:
            kvw_window_set_title(self._window, c_title)

    def set_window_icon(self, filename):
        cdef bytes c_path = str(filename).encode('utf-8')
        if self._window == NULL:
            return
        if not kvw_window_set_icon(self._window, c_path):
            Logger.warning(
                'WindowVulkan: the icon could not be read: %s' % filename)

    def set_minimum_size(self, width, height):
        if self._window != NULL:
            kvw_window_set_minimum_size(
                self._window, int(width), int(height))

    def set_always_on_top(self, always_on_top):
        if self._window != NULL:
            kvw_window_set_always_on_top(
                self._window, 1 if always_on_top else 0)

    def set_allow_screensaver(self, allow_screensaver):
        if self._window != NULL:
            kvw_window_set_allow_screensaver(
                self._window, 1 if allow_screensaver else 0)

    def set_border_state(self, borderless):
        if self._window != NULL:
            kvw_window_set_borderless(self._window, 1 if borderless else 0)

    def set_fullscreen_mode(self, mode):
        if self._window != NULL:
            kvw_window_set_fullscreen(
                self._window,
                KVW_FULLSCREEN_ON if mode in (True, 'auto')
                else KVW_FULLSCREEN_OFF)

    def maximize_window(self):
        if self._window != NULL:
            kvw_window_maximize(self._window)

    def minimize_window(self):
        if self._window != NULL:
            kvw_window_minimize(self._window)

    def restore_window(self):
        if self._window != NULL:
            kvw_window_restore(self._window)

    def hide_window(self):
        if self._window != NULL:
            kvw_window_hide(self._window)

    def show_window(self):
        if self._window != NULL:
            kvw_window_show(self._window)

    def raise_window(self):
        if self._window != NULL:
            kvw_window_raise(self._window)

    def set_cursor_visible(self, visible):
        if self._window != NULL:
            kvw_window_set_cursor_visible(self._window, 1 if visible else 0)

    def set_system_cursor(self, name):
        cdef bytes c_name = str(name).encode('utf-8')
        if self._window == NULL:
            return False
        return bool(kvw_window_set_cursor(self._window, c_name))

    def grab_mouse(self, grab):
        if self._window != NULL:
            kvw_window_grab_mouse(self._window, 1 if grab else 0)

    def show_keyboard(self, system_keyboard, softinput_mode, input_type,
                      keyboard_suggestions=True):
        if self._window != NULL:
            kvw_window_set_text_input(self._window, 1)

    def hide_keyboard(self):
        if self._window != NULL:
            kvw_window_set_text_input(self._window, 0)

    def is_keyboard_shown(self):
        if self._window == NULL:
            return False
        return bool(kvw_window_text_input_active(self._window))
