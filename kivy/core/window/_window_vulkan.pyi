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

from typing import Literal, Protocol

from kivy.core.window import Keyboard
from kivy.core.window.window_info import WindowInfoiOS, WindowInfomacOS

_EventValue = int | float | str | bytes | None
_Event = tuple[str, *tuple[_EventValue, ...]]


class _EventFilter(Protocol):
    def __call__(self, action: str, *largs: int) -> object: ...


def frame_sync_active() -> bool:
    '''Whether there is a display to wait for: a window with
    :attr:`_WindowVulkanStorage.frame_sync` exists. The window does not have
    to be shown: hidden, minimized or covered, it is still on a display, and
    that display's refreshes are its frames.
    '''


def wait_frame(timeout: float) -> tuple[float, float] | None:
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


def interrupt_frame_wait() -> None:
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


def take_frame() -> tuple[float, float] | None:
    '''The refresh that came since the last call, as :func:`wait_frame`
    returns it, or ``None``. Does not wait, and runs none of the system's
    events. Empties :func:`frame_fileno`.
    '''


def clipboard_has_text() -> bool:
    '''Whether the system's clipboard holds text.'''


def clipboard_get_text() -> str:
    '''The text of the system's clipboard; ``''`` when it holds none.'''


def clipboard_set_text(text: str | bytes) -> bool:
    '''Put `text` (str, or UTF-8 bytes) on the system's clipboard. False
    when the system did not take it.
    '''


def clipboard_use_private(private: bool) -> None:
    '''For tests: use a clipboard of this process's own in place of the
    system's, so that a test run does not throw away what the user copied.
    '''


class _WindowVulkanStorage:
    '''A native window and the surface its frames go to.'''

    def set_event_filter(self, event_filter: _EventFilter | None) -> None: ...

    def setup_window(
        self, x: float | None, y: float | None, width: float,
        height: float, borderless: bool, fullscreen: bool | str,
        resizable: bool, state: str | None,
    ) -> tuple[int, int]: ...

    def teardown_window(self) -> None: ...

    def resize_window(self, width: float, height: float) -> None:
        '''Make the window `width` by `height`; the surface follows.

        Also what Kivy's half calls once the system has resized the window
        itself, in which case only the surface is left to do.
        '''

    def make_current(self) -> None:
        '''Make this window's surface the one GL's framebuffer 0 is: to be
        called before the window is drawn, as another window may have been
        drawn since.
        '''

    def flip(self) -> None: ...

    def push(self, *event: _EventValue) -> None:
        '''Queue an event by hand, ahead of the system's: for tests.'''

    def test_event(
        self, kind: str, x: float = ..., y: float = ..., a: int = ...,
        b: int = ..., text: str | None = ...,
    ) -> bool:
        '''Send the window a made-up event of the system, through the path a
        real one takes: for tests. See ``kvw_window_test_event``. Returns
        False where the platform cannot.
        '''

    def poll(self) -> _Event | Literal[False] | None: ...

    def wait_event(self) -> None: ...

    @property
    def frame_sync(self) -> bool:
        '''Whether the refreshes of the display the window is on are counted
        as frames (see :func:`wait_frame`). On for every window: they are
        what clocks the frames, whatever ``[graphics] vsync`` says about
        handing a frame over to the display. A system that cannot tell them
        has no window.
        '''

    def set_frame_sync(self, enabled: bool) -> bool:
        '''Start or stop counting the display's refreshes as frames. False
        where the system cannot tell them.
        '''

    def get_refresh_rate(self) -> float:
        '''Refreshes a second of the display the window is on; 0 when not
        known.
        '''

    def get_current_key_modifiers(self) -> int: ...

    def get_relative_mouse_pos(self) -> tuple[float, float]: ...

    @property
    def window_size(self) -> list[int]: ...

    @property
    def window_pixel_size(self) -> tuple[int, int]: ...

    def get_window_pixel_density(self) -> float: ...

    def get_window_display_scale(self) -> float: ...

    def get_window_pos(self) -> tuple[int, int]: ...

    def get_window_opacity(self) -> float: ...

    def get_window_info(self) -> WindowInfomacOS | WindowInfoiOS | None: ...

    def get_native_handle(self) -> int | None: ...

    def get_system_theme(self) -> str: ...

    def set_window_pos(self, x: float, y: float) -> None: ...

    def set_window_opacity(self, opacity: float) -> bool: ...

    def set_window_title(self, title: str) -> None: ...

    def set_window_icon(self, filename: str) -> None: ...

    def set_minimum_size(self, width: float, height: float) -> None: ...

    def set_always_on_top(self, always_on_top: bool) -> None: ...

    def set_allow_screensaver(self, allow_screensaver: bool) -> None: ...

    def set_border_state(self, borderless: bool) -> None: ...

    def set_fullscreen_mode(self, mode: bool | str) -> None: ...

    def maximize_window(self) -> None: ...

    def minimize_window(self) -> None: ...

    def restore_window(self) -> None: ...

    def hide_window(self) -> None: ...

    def show_window(self) -> None: ...

    def raise_window(self) -> None: ...

    def set_cursor_visible(self, visible: bool) -> None: ...

    def set_system_cursor(self, name: str) -> bool: ...

    def grab_mouse(self, grab: bool) -> None: ...

    def show_keyboard(
        self, system_keyboard: Keyboard, softinput_mode: str,
        input_type: str, keyboard_suggestions: bool = ...,
    ) -> None: ...

    def hide_keyboard(self) -> None: ...

    def is_keyboard_shown(self) -> bool: ...
