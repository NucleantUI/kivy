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

The storage
-----------

``_window_vulkan._WindowVulkanStorage``: a native window. Its platform code
sits behind one C api, one implementation file per platform. There is no
other storage: a platform without that file has no Vulkan window.

What the storage's ``poll()`` returns
-------------------------------------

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
