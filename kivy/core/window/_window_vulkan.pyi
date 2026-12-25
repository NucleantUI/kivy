'''
Native storage of the Vulkan window
===================================

The native half of :mod:`kivy.core.window.window_vulkan`: a window of the
system, its input, and the surface Kivy's frame is presented to.

Nothing of a platform is named in this file. It is written against the C api
of ``_window_vulkan_implem.h``, which has one implementation file per
platform (``_window_vulkan_macos.m``, ...), and it reaches Vulkan only
through :class:`~kivy.graphics.vulkan_backend.vulkan_context.VulkanSurface`.

A storage is one window, and any number of them can exist at once: each has
its own events and its own surface. Only what is the system's is shared (the
pump, the modifier keys, the clipboard) and the Vulkan device, so that a
texture or a shader made for one window draws in every other.

What :meth:`_WindowVulkanStorage.poll` returns is described in
:mod:`~kivy.core.window.window_vulkan`.
'''

__all__ = ('_WindowVulkanStorage', 'frame_sync_active', 'wait_frame',
           'interrupt_frame_wait', 'frame_fileno', 'take_frame',
           'clipboard_has_text',
           'clipboard_get_text', 'clipboard_set_text',
           'clipboard_use_private')


def frame_sync_active():
    '''Whether there is a display to wait for: a window with
    :attr:`_WindowVulkanStorage.frame_sync` exists. The window does not have
    to be shown: hidden, minimized or covered, it is still on a display, and
    that display's refreshes are its frames.
    '''


def wait_frame(timeout: float):
    '''Run the system's events, as :meth:`_WindowVulkanStorage.poll` does,
    until a display has refreshed since the last call.

    Returns ``(timestamp, period)``, in seconds: when the frame now to be
    drawn reaches the display, on a clock of the display's own, and the time
    from one refresh to the next. ``None`` when no refresh came within
    `timeout` seconds (the display sleeps), or no window follows a display.

    It is what :attr:`kivy.clock.ClockBaseBehavior.frame_source` waits on.
    A refresh that comes while the system holds the event loop (a window
    being dragged to a new size) is given to the window's event filter as
    ``'displayframe'`` instead, and to the call made from there.
    '''


def interrupt_frame_wait():
    '''End a wait for the next refresh now, with none: :func:`wait_frame`
    returns ``None`` (the call going on, or else the next one), and
    :func:`frame_fileno` has something to read. From any thread.
    '''


def frame_fileno() -> int:
    '''A file descriptor that has something to read from the moment a
    display has refreshed, or :func:`interrupt_frame_wait` was called, until
    :func:`take_frame`. It is only to be waited on, never read from.

    For a loop that cannot stay in :func:`wait_frame` as it has other things
    to run meanwhile: an async one. The refreshes are told by a thread of
    their own from the first call on. ``-1`` where the system cannot.
    '''


def take_frame():
    '''The refresh that came since the last call, as :func:`wait_frame`
    returns it, or ``None``. Does not wait, and runs none of the system's
    events. Empties :func:`frame_fileno`.
    '''


def clipboard_has_text():
    '''Whether the system's clipboard holds text.'''


def clipboard_get_text():
    '''The text of the system's clipboard; ``''`` when it holds none.'''


def clipboard_set_text(text):
    '''Put `text` (str, or UTF-8 bytes) on the system's clipboard. False
    when the system did not take it.
    '''


def clipboard_use_private(private):
    '''For tests: use a clipboard of this process's own in place of the
    system's, so that a test run does not throw away what the user copied.
    '''


class _WindowVulkanStorage:
    '''A native window and the surface its frames go to.'''

    def set_event_filter(self, event_filter): ...

    def setup_window(self, x, y, width, height, borderless, fullscreen, resizable, state): ...

    def teardown_window(self): ...

    def resize_window(self, width, height):
        '''Make the window `width` by `height`; the surface follows.

        Also what Kivy's half calls once the system has resized the window
        itself, in which case only the surface is left to do.
        '''

    def make_current(self):
        '''Make this window's surface the one GL's framebuffer 0 is: to be
        called before the window is drawn, as another window may have been
        drawn since.
        '''

    def flip(self): ...

    def push(self, *event):
        '''Queue an event by hand, ahead of the system's: for tests.'''

    def test_event(self, kind, x=..., y=..., a=..., b=..., text=...):
        '''Send the window a made-up event of the system, through the path a
        real one takes: for tests. See ``kvw_window_test_event``. Returns
        False where the platform cannot.
        '''

    def poll(self): ...

    def wait_event(self): ...

    @property
    def frame_sync(self):
        '''Whether the refreshes of the display the window is on are counted
        as frames (see :func:`wait_frame`). On for every window: they are
        what clocks the frames, whatever ``[graphics] vsync`` says about
        handing a frame over to the display. A system that cannot tell them
        has no window.
        '''

    def set_frame_sync(self, enabled):
        '''Start or stop counting the display's refreshes as frames. False
        where the system cannot tell them.
        '''

    def get_refresh_rate(self):
        '''Refreshes a second of the display the window is on; 0 when not
        known.
        '''

    def get_current_key_modifiers(self): ...

    def get_relative_mouse_pos(self): ...

    @property
    def window_size(self): ...

    @property
    def window_pixel_size(self): ...

    def get_window_pixel_density(self): ...

    def get_window_display_scale(self): ...

    def get_window_pos(self): ...

    def get_window_opacity(self): ...

    def get_window_info(self): ...

    def get_native_handle(self): ...

    def get_system_theme(self): ...

    def set_window_pos(self, x, y): ...

    def set_window_opacity(self, opacity): ...

    def set_window_title(self, title): ...

    def set_window_icon(self, filename): ...

    def set_minimum_size(self, width, height): ...

    def set_always_on_top(self, always_on_top): ...

    def set_allow_screensaver(self, allow_screensaver): ...

    def set_border_state(self, borderless): ...

    def set_fullscreen_mode(self, mode): ...

    def maximize_window(self): ...

    def minimize_window(self): ...

    def restore_window(self): ...

    def hide_window(self): ...

    def show_window(self): ...

    def raise_window(self): ...

    def set_cursor_visible(self, visible): ...

    def set_system_cursor(self, name): ...

    def grab_mouse(self, grab): ...

    def show_keyboard(self, system_keyboard, softinput_mode, input_type, keyboard_suggestions=...): ...

    def hide_keyboard(self): ...

    def is_keyboard_shown(self): ...
