'''
Vulkan Window
=============

Window provider that needs no SDL: Kivy's frame is drawn by the Vulkan GL
backend (:mod:`kivy.graphics.vulkan_backend`) and shown in a native window
of Kivy's own.

This module is the Kivy half and is the same on every platform: it turns
the events of a *storage* into Kivy's window events. The storage is the
native half: it owns the window, its input and the surface the frame is
presented to.

More than one window
--------------------

Nothing here is tied to there being one window: each :class:`WindowVulkan`
made is a window of its own, with its own storage (native window, events,
surface). All of them draw with the one Vulkan device, so textures and
shaders are shared between them.

Storages
--------

``_window_vulkan._WindowVulkanStorage``
    A native window. Its platform code sits behind one C api, one
    implementation file per platform.
:class:`_HeadlessStorage`
    No window at all: the frame is drawn into a surface nothing is shown
    from. Chosen with ``KIVY_VULKAN_HEADLESS=1``; what the tests and CI run
    on. Events can be given to it by hand (:meth:`_HeadlessStorage.push`).
    It is on no display, so nothing paces its frames: each is made as soon
    as the loop asks for it.

What a storage's ``poll()`` returns
-----------------------------------

``False`` when its queue is empty, ``None`` for an event to skip, else a
tuple, the same ones Kivy's SDL3 window reads (key codes, scan codes and
modifier bits are SDL's numbers, which Kivy's key maps are written in)::

    ('quit',) ('windowclose',)
    ('windowresized', w, h) ('windowmoved', x, y) ('windowexposed',)
    ('windowminimized',) ('windowmaximized',) ('windowrestored',)
    ('windowshown',) ('windowhidden',)
    ('windowfocusgained',) ('windowfocuslost',)
    ('windowenter',) ('windowleave',)
    ('windowdisplaychanged', display) ('windowpixelsizechanged',)
    ('windowdisplayscalechanged',)
    ('mousemotion', x, y)
    ('mousebuttondown', x, y, button) ('mousebuttonup', x, y, button)
    ('mousewheelup' | 'down' | 'left' | 'right', x, y, None)
    ('fingerdown' | 'fingermotion' | 'fingerup', id, x, y, pressure)
    ('keydown', mod, key, scancode, None) ('keyup', mod, key, scancode, None)
    ('textinput', text) ('textedit', text, start, length)
    ('dropbegin',) ('dropfile', path) ('droptext', text) ('dropend',)

Positions are in window coordinates (points, not pixels) with the origin at
the top left; finger positions are 0-1 with the same origin. Text-editing
offsets count characters.

.. versionadded:: 3.0.0
'''

__all__ = ('WindowVulkan',)
from collections import deque
from os import environ
from os.path import join
import sys
from kivy import kivy_data_dir
from kivy.base import EventLoop
from kivy.clock import Clock
from kivy.config import Config
from kivy.core.window import WindowBase
from kivy.event import EventDispatcher
from kivy.graphics.vulkan_backend.vulkan_context import VulkanSurface
from kivy.input.motionevent import MotionEvent
from kivy.input.provider import MotionEventProvider
from kivy.logger import Logger
from kivy.resources import resource_find
from kivy.utils import platform
KMOD_NONE: int
KMOD_LSHIFT: int
KMOD_RSHIFT: int
KMOD_LCTRL: int
KMOD_RCTRL: int
KMOD_LALT: int
KMOD_RALT: int
KMOD_LGUI: int
KMOD_RGUI: int
KMOD_NUM: int
KMOD_CAPS: int
KMOD_MODE: int
SDLK_SHIFTL: int
SDLK_SHIFTR: int
SDLK_LCTRL: int
SDLK_RCTRL: int
SDLK_LALT: int
SDLK_RALT: int
SDLK_LEFT: int
SDLK_RIGHT: int
SDLK_UP: int
SDLK_DOWN: int
SDLK_HOME: int
SDLK_END: int
SDLK_PAGEUP: int
SDLK_PAGEDOWN: int
SDLK_SUPER: int
SDLK_CAPS: int
SDLK_INSERT: int
SDLK_KEYPADNUM: int
SDLK_KP_DIVIDE: int
SDLK_KP_MULTIPLY: int
SDLK_KP_MINUS: int
SDLK_KP_PLUS: int
SDLK_KP_ENTER: int
SDLK_KP_1: int
SDLK_KP_2: int
SDLK_KP_3: int
SDLK_KP_4: int
SDLK_KP_5: int
SDLK_KP_6: int
SDLK_KP_7: int
SDLK_KP_8: int
SDLK_KP_9: int
SDLK_KP_0: int
SDLK_KP_DOT: int
SDLK_F1: int
SDLK_F2: int
SDLK_F3: int
SDLK_F4: int
SDLK_F5: int
SDLK_F6: int
SDLK_F7: int
SDLK_F8: int
SDLK_F9: int
SDLK_F10: int
SDLK_F11: int
SDLK_F12: int
SDLK_F13: int
SDLK_F14: int
SDLK_F15: int
SDLK_AC_BACK: int

class _HeadlessStorage:
    '''The storage with no window.

    Also the reference for what a storage has to answer: the native one has
    the same methods.
    '''

    def __init__(self): ...

    def set_event_filter(self, event_filter): ...

    def setup_window(self, x, y, width, height, borderless, fullscreen, resizable, state): ...

    def teardown_window(self): ...

    def resize_window(self, width, height): ...

    def make_current(self): ...

    def flip(self): ...

    def push(self, *event):
        '''Queue an event, as the system would: ``push('mousemotion', 4, 2)``.
        '''

    def test_event(self, kind, x=..., y=..., a=..., b=..., text=...): ...

    def poll(self): ...

    def wait_event(self): ...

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


class VulkanMotionEvent(MotionEvent):
    def __init__(self, *args, **kwargs): ...

    def depack(self, args): ...


class VulkanMotionEventProvider(MotionEventProvider):
    '''Touches of a touch screen, as a window's storage reports them. One
    per window.'''

    def __init__(self, device, args): ...

    def update(self, dispatch_fn): ...


class WindowVulkan(WindowBase):
    gl_backends_allowed: list
    managed_textinput: bool
    def __new__(cls, **kwargs): ...

    def __init__(self, **kwargs): ...

    def create_window(self, *largs): ...

    def close(self): ...

    def on_draw(self): ...

    def clear(self): ...

    def update_viewport(self): ...

    def maximize(self): ...

    def minimize(self): ...

    def restore(self): ...

    def hide(self): ...

    def show(self): ...

    def raise_window(self): ...

    def set_title(self, title): ...

    def set_icon(self, filename): ...

    def screenshot(self, *largs, **kwargs): ...

    def flip(self): ...

    def set_system_cursor(self, cursor_name): ...

    def get_window_info(self): ...

    def grab_mouse(self): ...

    def ungrab_mouse(self): ...

    def get_system_theme(self): ...

    def mainloop(self): ...

    def do_pause(self): ...

    def request_keyboard(self, callback, target, input_type=..., keyboard_suggestions=...): ...

    def release_keyboard(self, *largs): ...

    def map_key(self, original_key, new_key): ...

    def unmap_key(self, key): ...
