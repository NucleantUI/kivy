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

__all__ = ('WindowVulkan', )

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

HEADLESS = environ.get('KIVY_VULKAN_HEADLESS', '0').lower() not in (
    '', '0', 'false', 'no')

if not HEADLESS:
    # An ImportError here makes Kivy go on to its next window provider.
    from kivy.core.window._window_vulkan import _WindowVulkanStorage


# SDL's modifier bits and key codes: Kivy's key handling is written in them,
# so every storage delivers them, whatever the platform calls its keys.
KMOD_NONE = 0x0000
KMOD_LSHIFT = 0x0001
KMOD_RSHIFT = 0x0002
KMOD_LCTRL = 0x0040
KMOD_RCTRL = 0x0080
KMOD_LALT = 0x0100
KMOD_RALT = 0x0200
KMOD_LGUI = 0x0400
KMOD_RGUI = 0x0800
KMOD_NUM = 0x1000
KMOD_CAPS = 0x2000
KMOD_MODE = 0x4000

SDLK_SHIFTL = 1073742049
SDLK_SHIFTR = 1073742053
SDLK_LCTRL = 1073742048
SDLK_RCTRL = 1073742052
SDLK_LALT = 1073742050
SDLK_RALT = 1073742054
SDLK_LEFT = 1073741904
SDLK_RIGHT = 1073741903
SDLK_UP = 1073741906
SDLK_DOWN = 1073741905
SDLK_HOME = 1073741898
SDLK_END = 1073741901
SDLK_PAGEUP = 1073741899
SDLK_PAGEDOWN = 1073741902
SDLK_SUPER = 1073742051
SDLK_CAPS = 1073741881
SDLK_INSERT = 1073741897
SDLK_KEYPADNUM = 1073741907
SDLK_KP_DIVIDE = 1073741908
SDLK_KP_MULTIPLY = 1073741909
SDLK_KP_MINUS = 1073741910
SDLK_KP_PLUS = 1073741911
SDLK_KP_ENTER = 1073741912
SDLK_KP_1 = 1073741913
SDLK_KP_2 = 1073741914
SDLK_KP_3 = 1073741915
SDLK_KP_4 = 1073741916
SDLK_KP_5 = 1073741917
SDLK_KP_6 = 1073741918
SDLK_KP_7 = 1073741919
SDLK_KP_8 = 1073741920
SDLK_KP_9 = 1073741921
SDLK_KP_0 = 1073741922
SDLK_KP_DOT = 1073741923
SDLK_F1 = 1073741882
SDLK_F2 = 1073741883
SDLK_F3 = 1073741884
SDLK_F4 = 1073741885
SDLK_F5 = 1073741886
SDLK_F6 = 1073741887
SDLK_F7 = 1073741888
SDLK_F8 = 1073741889
SDLK_F9 = 1073741890
SDLK_F10 = 1073741891
SDLK_F11 = 1073741892
SDLK_F12 = 1073741893
SDLK_F13 = 1073741894
SDLK_F14 = 1073741895
SDLK_F15 = 1073741896
SDLK_AC_BACK = 1073742106


class _HeadlessStorage:
    '''The storage with no window.

    Also the reference for what a storage has to answer: the native one has
    the same methods.
    '''

    def __init__(self):
        self.surface = None
        self._size = [0, 0]
        self._pos = (0, 0)
        self._opacity = 1.
        self._events = deque()
        self._event_filter = None
        self._keyboard_shown = False

    # -- lifetime

    def set_event_filter(self, event_filter):
        # A native storage calls it for what cannot wait for poll():
        # ('windowresized', w, h) while the system holds the event loop
        # during a live resize, and the app_* actions on mobile.
        self._event_filter = event_filter

    def setup_window(self, x, y, width, height, borderless, fullscreen,
                     resizable, state, gl_backend):
        self._size = [int(width), int(height)]
        if gl_backend == 'vulkan':
            self.surface = VulkanSurface(*self.window_pixel_size)
        return tuple(self._size)

    def teardown_window(self):
        if self.surface is not None:
            self.surface.destroy()
            self.surface = None

    def resize_window(self, width, height):
        size = [int(width), int(height)]
        if size == self._size:
            return
        self._size = size
        if self.surface is not None:
            self.surface.resize(*self.window_pixel_size)

    def make_current(self):
        if self.surface is not None:
            self.surface.make_current()

    def flip(self):
        if self.surface is not None:
            self.surface.present()

    # -- events

    def push(self, *event):
        '''Queue an event, as the system would: ``push('mousemotion', 4, 2)``.
        '''
        self._events.append(event)

    def test_event(self, kind, x=0., y=0., a=0, b=0, text=None):
        # There is no system to make an event of.
        return False

    def poll(self):
        if not self._events:
            return False
        return self._events.popleft()

    def wait_event(self):
        pass

    def get_current_key_modifiers(self):
        return KMOD_NONE

    def get_relative_mouse_pos(self):
        return 0, 0

    # -- metrics

    @property
    def window_size(self):
        return list(self._size)

    @property
    def window_pixel_size(self):
        density = self.get_window_pixel_density()
        return int(self._size[0] * density), int(self._size[1] * density)

    def get_window_pixel_density(self):
        return 1.

    def get_window_display_scale(self):
        return 1.

    def get_window_pos(self):
        return self._pos

    def get_window_opacity(self):
        return self._opacity

    def get_window_info(self):
        return None

    def get_native_handle(self):
        return None

    def get_system_theme(self):
        return 'unknown'

    # -- commands

    def set_window_pos(self, x, y):
        self._pos = (x, y)

    def set_window_opacity(self, opacity):
        self._opacity = min(1., max(0., opacity))
        return True

    def set_window_title(self, title):
        pass

    def set_window_icon(self, filename):
        pass

    def set_minimum_size(self, width, height):
        pass

    def set_always_on_top(self, always_on_top):
        pass

    def set_allow_screensaver(self, allow_screensaver):
        pass

    def set_border_state(self, borderless):
        pass

    def set_fullscreen_mode(self, mode):
        pass

    def maximize_window(self):
        pass

    def minimize_window(self):
        pass

    def restore_window(self):
        pass

    def hide_window(self):
        pass

    def show_window(self):
        pass

    def raise_window(self):
        pass

    def set_cursor_visible(self, visible):
        pass

    def set_system_cursor(self, name):
        return False

    def grab_mouse(self, grab):
        pass

    def show_keyboard(self, system_keyboard, softinput_mode, input_type,
                      keyboard_suggestions=True):
        self._keyboard_shown = True

    def hide_keyboard(self):
        self._keyboard_shown = False

    def is_keyboard_shown(self):
        return self._keyboard_shown


def _make_storage():
    return _HeadlessStorage() if HEADLESS else _WindowVulkanStorage()



class VulkanMotionEvent(MotionEvent):

    def __init__(self, *args, **kwargs):
        kwargs.setdefault('is_touch', True)
        kwargs.setdefault('type_id', 'touch')
        super().__init__(*args, **kwargs)
        self.profile = ('pos', 'pressure')

    def depack(self, args):
        self.sx, self.sy, self.pressure = args
        super().depack(args)


class VulkanMotionEventProvider(MotionEventProvider):
    '''Touches of a touch screen, as a window's storage reports them. One
    per window.'''

    def __init__(self, device, args):
        super().__init__(device, args)
        self.win = None
        self.q = deque()
        self.touchmap = {}

    def update(self, dispatch_fn):
        touchmap = self.touchmap
        while True:
            try:
                value = self.q.pop()
            except IndexError:
                return

            action, fid, x, y, pressure = value
            y = 1 - y
            if fid not in touchmap:
                touchmap[fid] = me = VulkanMotionEvent(
                    'vulkan', fid, (x, y, pressure))
            else:
                me = touchmap[fid]
                me.move((x, y, pressure))
            if action == 'fingerdown':
                dispatch_fn('begin', me)
            elif action == 'fingerup':
                me.update_time_end()
                dispatch_fn('end', me)
                del touchmap[fid]
            else:
                dispatch_fn('update', me)


class WindowVulkan(WindowBase):

    gl_backends_allowed = ['vulkan', 'mock']

    managed_textinput = True

    _do_resize_ev = None

    #: Platforms whose touches come from a touch screen. Elsewhere the
    #: mouse is what Kivy listens to.
    _touch_platforms = ('ios', 'android')

    def __new__(cls, **kwargs):
        # Not WindowBase's, which hands back the one window it has made:
        # every WindowVulkan is a window of its own.
        return EventDispatcher.__new__(cls)

    def __init__(self, **kwargs):
        self._motion_provider = None
        self._pause_loop = False
        self._cursor_entered = False
        self._drop_pos = None
        self._first_flip_done = False
        self._vulkan_keyboard = None
        self._win = _make_storage()
        self._mouse_x = self._mouse_y = -1
        self._mouse_buttons_down = set()
        self.command_keys = {
            27: 'escape',
            9: 'tab',
            8: 'backspace',
            13: 'enter',
            127: 'del',
            271: 'enter',
            273: 'up',
            274: 'down',
            275: 'right',
            276: 'left',
            278: 'home',
            279: 'end',
            280: 'pgup',
            281: 'pgdown'}
        self.key_map = {
            SDLK_LEFT: 276, SDLK_RIGHT: 275, SDLK_UP: 273,
            SDLK_DOWN: 274, SDLK_HOME: 278, SDLK_END: 279,
            SDLK_PAGEDOWN: 281, SDLK_PAGEUP: 280, SDLK_SHIFTR: 303,
            SDLK_SHIFTL: 304, SDLK_SUPER: 309, SDLK_LCTRL: 305,
            SDLK_RCTRL: 306, SDLK_LALT: 308, SDLK_RALT: 307,
            SDLK_CAPS: 301, SDLK_INSERT: 277, SDLK_F1: 282,
            SDLK_F2: 283, SDLK_F3: 284, SDLK_F4: 285, SDLK_F5: 286,
            SDLK_F6: 287, SDLK_F7: 288, SDLK_F8: 289, SDLK_F9: 290,
            SDLK_F10: 291, SDLK_F11: 292, SDLK_F12: 293,
            SDLK_F13: 294, SDLK_F14: 295, SDLK_F15: 296,
            SDLK_KEYPADNUM: 300, SDLK_KP_DIVIDE: 267,
            SDLK_KP_MULTIPLY: 268, SDLK_KP_MINUS: 269,
            SDLK_KP_PLUS: 270, SDLK_KP_ENTER: 271,
            SDLK_KP_DOT: 266, SDLK_KP_0: 256, SDLK_KP_1: 257,
            SDLK_KP_2: 258, SDLK_KP_3: 259, SDLK_KP_4: 260,
            SDLK_KP_5: 261, SDLK_KP_6: 262, SDLK_KP_7: 263,
            SDLK_KP_8: 264, SDLK_KP_9: 265}
        if platform == 'ios':
            # The iOS keyboard sends the delete key code for backspace.
            self.key_map[127] = 8
        elif platform == 'android':
            # The back button is Kivy's escape.
            self.key_map[SDLK_AC_BACK] = 27

        super().__init__(**kwargs)

        self.bind(minimum_width=self._set_minimum_size,
                  minimum_height=self._set_minimum_size)
        self.bind(allow_screensaver=self._set_allow_screensaver)
        self.bind(always_on_top=self._set_always_on_top)

    # -------------------------------------------------------------------------
    # Creation and size

    def create_window(self, *largs):
        if not self.initialized:
            if self.position == 'custom':
                pos = self.left, self.top
            else:
                pos = None, None

            self._win.set_event_filter(self._event_filter)

            w, h = self.system_size
            resizable = Config.getboolean('graphics', 'resizable')
            state = (Config.get('graphics', 'window_state')
                     if self._is_desktop else None)
            self.system_size = self._win.setup_window(
                pos[0], pos[1], w, h, self.borderless, self.fullscreen,
                resizable, state, self.get_gl_backend_name())

            self._update_density()
            self._update_dpi()

            # never stay with a None pos, application using w.center
            # will be fired.
            self._pos = (0, 0)
            self._set_minimum_size()
            self._set_allow_screensaver()
            self._set_always_on_top()
            self._update_modifiers_state()

            if state == 'hidden':
                self._focus = False
        else:
            w, h = self.system_size
            self._win.resize_window(w, h)
            self._win.set_border_state(self.borderless)
            self._win.set_fullscreen_mode(self.fullscreen)

        super().create_window()
        self._set_cursor_state(self.show_cursor)

        if self.initialized:
            return

        if platform in self._touch_platforms:
            Logger.info('Window: auto add vulkan input provider')
            self._motion_provider = VulkanMotionEventProvider('vulkan', '')
            self._motion_provider.win = self
            EventLoop.add_input_provider(self._motion_provider)

        try:
            filename_icon = self.icon or Config.get('kivy', 'window_icon')
            if filename_icon == '':
                logo_size = 32
                if platform == 'macosx':
                    logo_size = 512
                elif platform == 'win':
                    logo_size = 64
                filename_icon = resource_find(join(
                    kivy_data_dir, 'logo',
                    'kivy-icon-{}.png'.format(logo_size)))
            self.set_icon(filename_icon)
        except Exception:
            Logger.exception('Window: cannot set icon')

    def _update_density(self):
        old_density = self._density
        self._density = self._win.get_window_pixel_density()
        if self.initialized and self._density != old_density:
            self._schedule_resize()

    def _update_dpi(self):
        if self._is_desktop:
            self.dpi = self._win.get_window_display_scale() * 96.0

    def _set_minimum_size(self, *args):
        minimum_width = self.minimum_width
        minimum_height = self.minimum_height
        if minimum_width and minimum_height:
            self._win.set_minimum_size(minimum_width, minimum_height)
        elif minimum_width or minimum_height:
            Logger.warning(
                'Both Window.minimum_width and Window.minimum_height must be '
                'bigger than 0 for the size restriction to take effect.')

    def _set_always_on_top(self, *args):
        self._win.set_always_on_top(self.always_on_top)

    def _set_allow_screensaver(self, *args):
        self._win.set_allow_screensaver(self.allow_screensaver)

    def _schedule_resize(self):
        # don't use trigger here, we want to delay the resize event
        ev = self._do_resize_ev
        if ev is None:
            ev = Clock.schedule_once(self._do_resize, .1)
            self._do_resize_ev = ev
        else:
            ev()

    def _do_resize(self, dt):
        Logger.debug('Window: Resize window to %s' % str(self.size))
        self._win.resize_window(*self._size)
        self.dispatch('on_pre_resize', *self.size)

    def _sync_size_after_pause(self):
        # A resize that arrives while paused is dropped with every other
        # event of the pause: read the size back instead.
        size = self._win.window_size
        if list(size) == list(self._size):
            return
        Logger.info(
            'WindowVulkan: Window resized while paused, %s -> %s',
            self._size, size)
        self._size = size
        self._update_density()
        self._schedule_resize()

    # -------------------------------------------------------------------------
    # Commands

    def close(self):
        # Not WindowBase.close(): it empties Kivy's texture, image and
        # shader caches because their GL objects die with the window's
        # context. Here they do not: the device outlives every window, and
        # other windows may be drawing with them.
        self.dispatch('on_close')
        self._win.teardown_window()
        self.initialized = False

    # -------------------------------------------------------------------------
    # Framebuffer 0 is the surface of the window being drawn. Another window
    # may have been drawn since this one was, so each of these names its own
    # first.

    def on_draw(self):
        self._win.make_current()
        super().on_draw()

    def clear(self):
        self._win.make_current()
        super().clear()

    def update_viewport(self):
        self._win.make_current()
        super().update_viewport()

    def maximize(self):
        if self._is_desktop:
            self._win.maximize_window()
        else:
            Logger.warning('Window: maximize() is used only on desktop OSes.')

    def minimize(self):
        if self._is_desktop:
            self._win.minimize_window()
        else:
            Logger.warning('Window: minimize() is used only on desktop OSes.')

    def restore(self):
        if self._is_desktop:
            self._win.restore_window()
        else:
            Logger.warning('Window: restore() is used only on desktop OSes.')

    def hide(self):
        if self._is_desktop:
            self._win.hide_window()
        else:
            Logger.warning('Window: hide() is used only on desktop OSes.')

    def show(self):
        if self._is_desktop:
            self._win.show_window()
        else:
            Logger.warning('Window: show() is used only on desktop OSes.')

    def raise_window(self):
        if self._is_desktop:
            self._win.raise_window()
        else:
            Logger.warning('Window: show() is used only on desktop OSes.')

    def set_title(self, title):
        self._win.set_window_title(title)

    def set_icon(self, filename):
        self._win.set_window_icon(str(filename))

    def screenshot(self, *largs, **kwargs):
        filename = super().screenshot(*largs, **kwargs)
        if filename is None:
            return

        from kivy.core.image import ImageLoader
        from kivy.graphics.opengl import (
            glReadPixels, GL_RGBA, GL_UNSIGNED_BYTE)

        fmt = filename.rsplit('.', 1)[-1].lower()
        loaders = [
            loader for loader in ImageLoader.loaders
            if loader.can_save(fmt, is_bytesio_like=False)]
        if not loaders:
            Logger.error(
                'Window: no image provider can save a .%s screenshot' % fmt)
            return

        width, height = (int(v) for v in self.size)
        # Redraw before reading: what the framebuffer holds after a present
        # is not defined on every backend. (on_draw also makes this window's
        # surface the one that is read.)
        self.on_draw()
        data = bytearray(
            glReadPixels(0, 0, width, height, GL_RGBA, GL_UNSIGNED_BYTE))
        # Opaque, like the window itself. Kept as rgba: not every provider
        # saves rgb (img_imageio makes a 32-bit bitmap context of it).
        data[3::4] = b'\xff' * (width * height)
        # GL's first row is the bottom one.
        loaders[0].save(
            filename, width, height, 'rgba', bytes(data), True, fmt)
        Logger.debug('Window: Screenshot saved at <%s>' % filename)
        return filename

    def flip(self):
        self._win.flip()
        super().flip()

        if not self._first_flip_done:
            self._first_flip_done = True
            from kivy.app import App
            app = App.get_running_app()
            if app is not None:
                app._trigger_ready_once()

    def set_system_cursor(self, cursor_name):
        return self._win.set_system_cursor(cursor_name)

    def _get_window_pos(self):
        return self._win.get_window_pos()

    def _set_window_pos(self, x, y):
        self._win.set_window_pos(x, y)

    def _get_window_opacity(self):
        return self._win.get_window_opacity()

    def _set_window_opacity(self, opacity):
        if self.opacity != opacity:
            return self._win.set_window_opacity(opacity)

    def _get_window_native_handle(self):
        return self._win.get_native_handle()

    def get_window_info(self):
        return self._win.get_window_info()

    def _set_cursor_state(self, value):
        self._win.set_cursor_visible(value)

    def grab_mouse(self):
        self._win.grab_mouse(True)

    def ungrab_mouse(self):
        self._win.grab_mouse(False)

    def get_system_theme(self):
        return self._win.get_system_theme()

    # -------------------------------------------------------------------------
    # Events

    def _event_filter(self, action, *largs):
        from kivy.app import App
        if action == 'app_terminating':
            EventLoop.quit = True

        elif action == 'app_lowmemory':
            self.dispatch('on_memorywarning')

        elif action == 'app_willenterbackground':
            from kivy.base import stopTouchApp
            app = App.get_running_app()
            if not app:
                Logger.info('WindowVulkan: No running App found, pause.')
            elif not app.dispatch('on_pause'):
                Logger.info(
                    'WindowVulkan: App doesn\'t support pause mode, stop.')
                stopTouchApp()
                return 0
            self._pause_loop = True

        elif action == 'app_didenterforeground':
            # Sent at start too; only a resume counts.
            if self._pause_loop:
                self._pause_loop = False
                app = App.get_running_app()
                if app:
                    app.dispatch('on_resume')

        elif action == 'windowresized':
            self._size = largs
            self._win.resize_window(*self._size)
            # The system holds the event loop while a window is being
            # resized: draw the frame from here. Not before the window is
            # initialized, when GL is not ready for the Clock's callbacks.
            if self.initialized:
                EventLoop.idle()

        return 0

    def _fix_mouse_pos(self, x, y):
        self.mouse_pos = (
            x * self._density,
            (self.system_size[1] - 1 - y) * self._density
        )
        return x, y

    def mainloop(self):
        # While paused (mobile), nothing runs: wait for the events the
        # filter does not handle and drop them.
        paused = self._pause_loop
        while self._pause_loop:
            self._win.wait_event()
            if not self._pause_loop:
                break
            event = self._win.poll()
            if not event:
                continue
            # A drop can arrive while paused and has to be dispatched.
            action, args = event[0], event[1:]
            if action.startswith('drop'):
                self._dispatch_drop_event(action, args)
            elif EventLoop.quit:
                return
        if paused:
            self._sync_size_after_pause()

        while True:
            event = self._win.poll()
            if event is False:
                break
            if event is None:
                continue

            action, args = event[0], event[1:]
            if action in ('windowclose', 'quit'):
                if self.dispatch('on_request_close'):
                    continue
                EventLoop.quit = True
                break

            elif action in ('fingermotion', 'fingerdown', 'fingerup'):
                # On a desktop the same gesture also arrives as the mouse,
                # which is what Kivy listens to there.
                if self._motion_provider is not None:
                    self._motion_provider.q.appendleft(event)

            elif action == 'mousemotion':
                x, y = args
                x, y = self._fix_mouse_pos(x, y)
                self._mouse_x = x
                self._mouse_y = y
                if not self._cursor_entered:
                    self._cursor_entered = True
                    self.dispatch('on_cursor_enter')
                # don't dispatch motion if no button are pressed
                if len(self._mouse_buttons_down) == 0:
                    continue
                self._mouse_meta = self.modifiers
                self.dispatch('on_mouse_move', x, y, self.modifiers)

            elif action in ('mousebuttondown', 'mousebuttonup'):
                x, y, button = args
                x, y = self._fix_mouse_pos(x, y)
                self._mouse_x = x
                self._mouse_y = y
                if not self._cursor_entered:
                    self._cursor_entered = True
                    self.dispatch('on_cursor_enter')
                btn = {
                    2: 'middle', 3: 'right', 4: 'mouse4', 5: 'mouse5',
                }.get(button, 'left')
                if action == 'mousebuttondown':
                    self._mouse_buttons_down.add(button)
                    self.dispatch('on_mouse_down', x, y, btn, self.modifiers)
                else:
                    self._mouse_buttons_down.discard(button)
                    self.dispatch('on_mouse_up', x, y, btn, self.modifiers)

            elif action.startswith('mousewheel'):
                x, y = self._win.get_relative_mouse_pos()
                if not self._collide_and_dispatch_cursor_enter(x, y):
                    # the cursor is on the title bar or on an edge
                    continue
                self._update_modifiers()
                btn = 'scrolldown'
                if action.endswith('up'):
                    btn = 'scrollup'
                elif action.endswith('right'):
                    btn = 'scrollright'
                elif action.endswith('left'):
                    btn = 'scrollleft'

                self._mouse_meta = self.modifiers
                self._mouse_btn = btn
                self._mouse_down = True
                self.dispatch(
                    'on_mouse_down',
                    self._mouse_x, self._mouse_y, btn, self.modifiers)
                self._mouse_down = False
                self.dispatch(
                    'on_mouse_up',
                    self._mouse_x, self._mouse_y, btn, self.modifiers)

            elif action.startswith('drop'):
                self._dispatch_drop_event(action, args)

            elif action == 'windowresized':
                self._size = self._win.window_size
                self._schedule_resize()

            elif action == 'windowdisplaychanged':
                Logger.info(
                    'WindowVulkan: Window is now on display %s' % args[0])
                self._update_density()
                self._update_dpi()

            elif action == 'windowpixelsizechanged':
                self._update_density()

            elif action == 'windowdisplayscalechanged':
                self._update_dpi()

            elif action == 'windowmoved':
                self.dispatch('on_move')

            elif action == 'windowrestored':
                self.dispatch('on_restore')
                self.canvas.ask_update()

            elif action == 'windowexposed':
                self.canvas.ask_update()

            elif action == 'windowminimized':
                self.dispatch('on_minimize')
                if Config.getboolean('kivy', 'pause_on_minimize'):
                    self.do_pause()

            elif action == 'windowmaximized':
                self.dispatch('on_maximize')

            elif action == 'windowhidden':
                self.dispatch('on_hide')

            elif action == 'windowshown':
                self.dispatch('on_show')

            elif action == 'windowfocusgained':
                self._focus = True
                self._update_modifiers_state()

            elif action == 'windowfocuslost':
                self._focus = False

            elif action == 'windowenter':
                x, y = self._win.get_relative_mouse_pos()
                self._collide_and_dispatch_cursor_enter(x, y)

            elif action == 'windowleave':
                self._cursor_entered = False
                self.dispatch('on_cursor_leave')

            elif action in ('keydown', 'keyup'):
                mod, key, scancode, kstr = args

                try:
                    key = self.key_map[key]
                except KeyError:
                    pass

                self._update_modifiers(mod)

                if (key not in self._modifiers and
                        key not in self.command_keys.keys()):
                    try:
                        kstr_chr = chr(key)
                        try:
                            # 'encoding' may be None when stdout is
                            # redirected
                            encoding = getattr(sys.stdout, 'encoding',
                                               'utf8') or 'utf8'
                            kstr_chr.encode(encoding)
                            kstr = kstr_chr
                        except UnicodeError:
                            pass
                    except ValueError:
                        pass

                if action == 'keyup':
                    self.dispatch('on_key_up', key, scancode)
                    continue

                # don't dispatch more key if down event is accepted
                if self.dispatch('on_key_down', key,
                                 scancode, kstr,
                                 self.modifiers):
                    continue
                self.dispatch('on_keyboard', key,
                              scancode, kstr,
                              self.modifiers)

            elif action == 'textinput':
                self.dispatch('on_textinput', args[0])

            elif action == 'textedit':
                text, start, length = args
                if text and start >= 0:
                    self.textedit_start = start
                    self.textedit_length = max(0, length)
                else:
                    self.textedit_start, self.textedit_length = None, 0
                try:
                    self.dispatch('on_textedit', text)
                finally:
                    self.textedit_start = None
                    self.textedit_length = 0

            else:
                Logger.trace('WindowVulkan: Unhandled event %s' % str(event))

    def _dispatch_drop_event(self, action, args):
        x, y = (0, 0) if self._drop_pos is None else self._drop_pos
        if action == 'dropfile':
            self.dispatch('on_drop_file', args[0], x, y)
        elif action == 'droptext':
            self.dispatch('on_drop_text', args[0], x, y)
        elif action == 'dropbegin':
            self._drop_pos = x, y = self._win.get_relative_mouse_pos()
            self._collide_and_dispatch_cursor_enter(x, y)
            self.dispatch('on_drop_begin', x, y)
        elif action == 'dropend':
            self._drop_pos = None
            self.dispatch('on_drop_end', x, y)

    def _collide_and_dispatch_cursor_enter(self, x, y):
        # x, y are relative to window left/top position
        w, h = self._win.window_size
        if 0 <= x < w and 0 <= y < h:
            self._mouse_x, self._mouse_y = self._fix_mouse_pos(x, y)
            if not self._cursor_entered:
                self._cursor_entered = True
                self.dispatch('on_cursor_enter')
            return True

    def do_pause(self):
        # desktop style pause: wait for the window to come back
        from kivy.app import App
        from kivy.base import stopTouchApp
        app = App.get_running_app()
        if not app:
            Logger.info('WindowVulkan: No running App found, pause.')
        elif not app.dispatch('on_pause'):
            Logger.info(
                'WindowVulkan: App doesn\'t support pause mode, stop.')
            stopTouchApp()
            return

        while True:
            event = self._win.poll()
            if not event:
                self._win.wait_event()
                continue

            action = event[0]
            if action in ('windowclose', 'quit'):
                EventLoop.quit = True
                break
            elif action in ('app_willenterforeground', 'windowrestored'):
                break

        if app:
            app.dispatch('on_resume')

    # -------------------------------------------------------------------------
    # Keyboard

    def _update_modifiers_state(self):
        self._update_modifiers(self._win.get_current_key_modifiers())

    def _update_modifiers(self, mods=None):
        if mods is None:
            return
        # ``mods`` is the KMOD_* bitmask. On a key down it already includes
        # the pressed key, if that is a modifier. Never compare key codes
        # with KMOD_*: they are unrelated values that overlap.
        modifiers = set()

        if mods & (KMOD_RSHIFT | KMOD_LSHIFT):
            modifiers.add('shift')
        if mods & (KMOD_RALT | KMOD_LALT | KMOD_MODE):
            modifiers.add('alt')
        if mods & (KMOD_RCTRL | KMOD_LCTRL):
            modifiers.add('ctrl')
        if mods & (KMOD_RGUI | KMOD_LGUI):
            modifiers.add('meta')
        if mods & KMOD_NUM:
            modifiers.add('numlock')
        if mods & KMOD_CAPS:
            modifiers.add('capslock')

        self._modifiers = list(modifiers)

    def request_keyboard(
            self, callback, target, input_type='text',
            keyboard_suggestions=True):
        self._vulkan_keyboard = super().request_keyboard(
            callback, target, input_type, keyboard_suggestions)
        self._win.show_keyboard(
            self._system_keyboard,
            self.softinput_mode,
            input_type,
            keyboard_suggestions,
        )
        Clock.schedule_interval(self._check_keyboard_shown, 1 / 5.)
        return self._vulkan_keyboard

    def release_keyboard(self, *largs):
        super().release_keyboard(*largs)
        self._win.hide_keyboard()
        self._vulkan_keyboard = None
        return True

    def _check_keyboard_shown(self, dt):
        if self._vulkan_keyboard is None:
            return False
        if not self._win.is_keyboard_shown():
            self._vulkan_keyboard.release()

    def map_key(self, original_key, new_key):
        self.key_map[original_key] = new_key

    def unmap_key(self, key):
        if key in self.key_map:
            del self.key_map[key]
