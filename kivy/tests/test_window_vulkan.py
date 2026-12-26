# The Vulkan window provider (kivy.core.window.window_vulkan).
#
# Four kinds of tests:
#
# * Kivy's half on a fake storage. These need no window, and are what
#   test_window_sdl3_*.py check for the SDL window.
# * Kivy's half on the storage it really runs on, the native window, with
#   the storage's events given by hand.
# * The native window: made-up events of the system through to Kivy's events,
#   the size, the image handed to the display, the clipboard.
# * More than one window at once: the provider has nothing that ties it to a
#   single one.
#
# Run with KIVY_WINDOW=vulkan KIVY_GL_BACKEND=vulkan. To keep the native
# window off the screen: KCFG_GRAPHICS_WINDOW_STATE=hidden.
from __future__ import annotations

from contextlib import contextmanager
import time
from typing import TYPE_CHECKING
from unittest import mock

import pytest

from kivy.base import EventLoop

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from types import ModuleType
    from typing import Any, Literal

    from kivy.clock import ClockBase
    from kivy.core.window._window_vulkan import _WindowVulkanStorage
    from kivy.core.window.window_vulkan import WindowVulkan
    from kivy.input.motionevent import MotionEvent

    Event = tuple[int | float | str | bytes | None, ...]

PORTRAIT = [440, 956]
LANDSCAPE = [956, 440]

# SDL's scan code of the Android back key.
SCANCODE_AC_BACK = 282

# Mac virtual key codes, for the made-up key events of the native window.
MAC_KEYS = {
    'a': 0, 'c': 8, 'e': 14, 'return': 36, 'space': 49, 'backspace': 51,
    'escape': 53, 'command': 55, 'shift': 56, 'option': 58, 'control': 59,
    'keypad1': 83, 'f1': 122, 'left': 123,
}


@pytest.fixture
def window_vulkan() -> ModuleType:
    # Not at import: importing Kivy's window package makes the window.
    from kivy.core.window import window_vulkan
    return window_vulkan


class FakeStorage:
    # Plays a fixed list of events.

    def __init__(
            self, events: Sequence[Event] = (), density: float = 1.0,
            window_size: list[int] | None = None) -> None:
        self.events: list[Event] = list(events)
        self.density: float = density
        self.window_size: list[int] | None = window_size

    def get_window_pixel_density(self) -> float:
        return self.density

    def poll(self) -> Event | Literal[False]:
        if self.events:
            return self.events.pop(0)
        return False


@contextmanager
def fake_window(
        window_vulkan: ModuleType, storage: FakeStorage,
        **attributes: object) -> Iterator[WindowVulkan]:
    # A WindowVulkan on `storage` that never ran __init__: it would open a
    # real window. (WindowVulkan is no singleton: this is an object of its
    # own, and the real window, if there is one, is not touched.)
    cls = window_vulkan.WindowVulkan
    with mock.patch.object(EventLoop, 'quit', False):
        window = cls.__new__(cls)
        window._density = storage.density
        window._size = [800, 600]
        window._do_resize_ev = None
        window._pause_loop = False
        window.initialized = True
        for name, value in attributes.items():
            setattr(window, name, value)
        window._win = storage
        yield window


# -----------------------------------------------------------------------------
# Kivy's half on a fake storage


@pytest.mark.parametrize('platform, expected', [
    ('android', 27),
    ('linux', SCANCODE_AC_BACK | (1 << 30)),
])
def test_back_key_is_escape_on_android(
        window_vulkan: ModuleType, platform: str, expected: int) -> None:
    events = [('keydown', 0, window_vulkan.SDLK_AC_BACK, SCANCODE_AC_BACK,
               None)]
    keys = []

    def on_keyboard(
            window: WindowVulkan, key: int,
            *largs: int | str | list[str] | None) -> bool:
        keys.append(key)
        return True

    def poll() -> tuple[str | int | None, ...] | Literal[False]:
        return events.pop(0) if events else False

    cls = window_vulkan.WindowVulkan
    with mock.patch.object(window_vulkan, 'platform', platform), \
            mock.patch.object(
                window_vulkan, '_WindowVulkanStorage') as storage, \
            mock.patch.object(window_vulkan.WindowBase, '__init__'), \
            mock.patch.object(EventLoop, 'quit', False):
        storage.return_value.poll.side_effect = poll
        window = cls()
        window.bind(on_keyboard=on_keyboard)
        window.mainloop()
    assert keys == [expected]


def test_update_density_schedules_resize_when_density_changes(
        window_vulkan: ModuleType) -> None:
    with fake_window(window_vulkan, FakeStorage()) as window:
        window._win.density = 1.25
        with mock.patch.object(window, '_schedule_resize') as schedule:
            window._update_density()
        assert window._density == 1.25
        schedule.assert_called_once_with()


def test_update_density_skips_resize_when_unchanged_or_uninitialized(
        window_vulkan: ModuleType) -> None:
    with fake_window(window_vulkan, FakeStorage(density=1.25)) as window:
        with mock.patch.object(window, '_schedule_resize') as schedule:
            window._update_density()
        schedule.assert_not_called()

    with fake_window(
            window_vulkan, FakeStorage(), initialized=False) as window:
        window._win.density = 2.0
        with mock.patch.object(window, '_schedule_resize') as schedule:
            window._update_density()
        assert window._density == 2.0
        schedule.assert_not_called()


def test_windowpixelsizechanged_schedules_resize_on_density_change(
        window_vulkan: ModuleType) -> None:
    storage = FakeStorage(events=[('windowpixelsizechanged', )])
    with fake_window(window_vulkan, storage) as window:
        storage.density = 2.0
        with mock.patch.object(window, '_schedule_resize') as schedule:
            window.mainloop()
        assert window._density == 2.0
        schedule.assert_called_once_with()


class PausedStorage(FakeStorage):
    # Plays its events while paused, then ends the pause on the next wait,
    # as the event filter does when the app comes back to the foreground.

    window: WindowVulkan | None = None

    def wait_event(self) -> None:
        if not self.events:
            self.window._pause_loop = False

    def poll(self) -> Event | Literal[False]:
        if self.window._pause_loop and self.events:
            return self.events.pop(0)
        return False


@contextmanager
def paused_window(
        window_vulkan: ModuleType, events: Sequence[Event],
        window_size: list[int], pause: bool = True,
) -> Iterator[tuple[WindowVulkan, mock.MagicMock, mock.MagicMock]]:
    storage = PausedStorage(events=events, window_size=window_size)
    with fake_window(
            window_vulkan, storage, _size=list(PORTRAIT)) as window, \
            mock.patch.object(window, '_update_density') as density, \
            mock.patch.object(window_vulkan, 'Clock') as clock:
        storage.window = window
        window._pause_loop = pause
        window.mainloop()
        yield window, density, clock.schedule_once


def test_resize_discarded_while_paused_is_applied_on_resume(
        window_vulkan: ModuleType) -> None:
    events = [('windowresized', *LANDSCAPE), ('windowpixelsizechanged', )]
    with paused_window(window_vulkan, events, LANDSCAPE) as (
            window, update_density, schedule_once):
        assert list(window._size) == LANDSCAPE
        update_density.assert_called_once_with()
        schedule_once.assert_called_once_with(window._do_resize, .1)


def test_resume_without_size_change_schedules_nothing(
        window_vulkan: ModuleType) -> None:
    with paused_window(window_vulkan, [], list(PORTRAIT)) as (
            window, update_density, schedule_once):
        assert list(window._size) == PORTRAIT
        update_density.assert_not_called()
        schedule_once.assert_not_called()


def test_unpaused_mainloop_does_not_read_size_back(
        window_vulkan: ModuleType) -> None:
    # The storage's size differs, but no pause ran: the resize event owns
    # this, not the check made on resume.
    with paused_window(window_vulkan, [], LANDSCAPE, pause=False) as (
            window, update_density, schedule_once):
        assert list(window._size) == PORTRAIT
        schedule_once.assert_not_called()


# -----------------------------------------------------------------------------
# Kivy's half on its real storage


class Recorder:
    # Kivy's window events, as (name, *args) in the order they came.

    NAMES: tuple[str, ...] = (
        'on_mouse_down', 'on_mouse_up', 'on_mouse_move', 'on_key_down',
        'on_key_up', 'on_textinput', 'on_resize', 'on_cursor_enter',
        'on_cursor_leave', 'on_request_close', 'on_drop_file',
        'on_drop_text')

    handlers: dict[str, Callable[..., bool]]

    def __init__(self, window: WindowVulkan) -> None:
        self.window: WindowVulkan = window
        self.events: list[tuple[Any, ...]] = []
        self.handlers = {name: self._handler(name) for name in self.NAMES}
        window.bind(**self.handlers)

    def _handler(self, name: str) -> Callable[..., bool]:
        def handler(window: WindowVulkan, *args: Any, **kwargs: Any) -> bool:
            self.events.append((name, ) + args)
            # A close that is asked for is refused: the tests go on.
            return name == 'on_request_close'
        return handler

    def release(self) -> None:
        self.window.unbind(**self.handlers)

    def named(self, *names: str) -> list[tuple[Any, ...]]:
        return [event for event in self.events if event[0] in names]


def turn(window: WindowVulkan, count: int = 2) -> None:
    # What EventLoop.mainloop() does `count` times.
    for _ in range(count):
        EventLoop.idle()
        window.mainloop()


@pytest.fixture
def window(window_vulkan: ModuleType) -> Iterator[WindowVulkan]:
    from kivy.core.window import Window
    assert isinstance(Window, window_vulkan.WindowVulkan)
    EventLoop.ensure_window()
    # Other tests leave the window turned, or with a density of their own.
    old_rotation, old_density = Window.rotation, Window._density
    Window.rotation = 0
    Window._density = Window._win.get_window_pixel_density()
    old_size = tuple(Window.system_size)
    old_modifiers = Window._modifiers
    Window._mouse_buttons_down.clear()
    recorder = Recorder(Window)
    with mock.patch.object(EventLoop, 'quit', False):
        turn(Window)
        del recorder.events[:]
        Window.recorder = recorder
        yield Window
        if tuple(Window.system_size) != old_size:
            Window.system_size = old_size
            turn(Window, 10)
    del Window.recorder
    recorder.release()
    Window.rotation, Window._density = old_rotation, old_density
    Window._modifiers = old_modifiers
    Window._mouse_buttons_down.clear()


def test_pushed_mouse_events_reach_kivy(window: WindowVulkan) -> None:
    win = window._win
    win.push('mousemotion', 30, 20)
    win.push('mousebuttondown', 30, 20, 1)
    win.push('mousemotion', 40, 25)
    win.push('mousebuttonup', 40, 25, 1)
    win.push('mousebuttondown', 5, 5, 3)
    win.push('mousebuttonup', 5, 5, 3)
    turn(window)
    assert window.recorder.named(
        'on_mouse_down', 'on_mouse_move', 'on_mouse_up') == [
        ('on_mouse_down', 30, 20, 'left', []),
        ('on_mouse_move', 40, 25, []),
        ('on_mouse_up', 40, 25, 'left', []),
        ('on_mouse_down', 5, 5, 'right', []),
        ('on_mouse_up', 5, 5, 'right', []),
    ]
    # Kivy's y goes up, in pixels.
    density = window._density
    assert tuple(window.mouse_pos) == (
        5 * density, (window.system_size[1] - 1 - 5) * density)


@pytest.mark.parametrize('mod, modifiers', [
    ('KMOD_NONE', []),
    ('KMOD_NUM', ['numlock']),
    ('KMOD_LALT', ['alt']),
])
def test_numpad_0_modifiers(
        window: WindowVulkan, window_vulkan: ModuleType, mod: str,
        modifiers: list[str]) -> None:
    # Key codes and the KMOD_* bits overlap: numpad 0 is Kivy's 256, which
    # is KMOD_LALT.
    window._win.push(
        'keydown', getattr(window_vulkan, mod), window_vulkan.SDLK_KP_0, 0,
        None)
    turn(window)
    (_, key, _, _, seen), = window.recorder.named('on_key_down')
    assert (key, sorted(seen)) == (256, modifiers)


@pytest.mark.parametrize('key, mod, expected', [
    ('SDLK_LALT', 'KMOD_LALT', (308, ['alt'])),
    ('SDLK_LCTRL', 'KMOD_LCTRL', (305, ['ctrl'])),
])
def test_modifier_key_reports_itself(
        window: WindowVulkan, window_vulkan: ModuleType, key: str, mod: str,
        expected: tuple[int, list[str]]) -> None:
    window._win.push(
        'keydown', getattr(window_vulkan, mod), getattr(window_vulkan, key),
        0, None)
    turn(window)
    (_, key, _, _, seen), = window.recorder.named('on_key_down')
    assert (key, sorted(seen)) == expected


def test_pushed_text_and_close(window: WindowVulkan) -> None:
    win = window._win
    win.push('textinput', 'héllo')
    win.push('windowclose')
    turn(window)
    assert window.recorder.named('on_textinput') == [
        ('on_textinput', 'héllo')]
    assert window.recorder.named('on_request_close') == [
        ('on_request_close', )]
    assert EventLoop.quit is False


def test_system_size_resizes_window_and_surface(window: WindowVulkan) -> None:
    win = window._win
    width, height = window.system_size
    window.system_size = (width + 40, height + 20)
    turn(window, 12)        # the resize is delayed by a tenth of a second
    assert list(win.window_size) == [width + 40, height + 20]
    assert window.recorder.named('on_resize')[-1] == (
        'on_resize', (width + 40) * window._density,
        (height + 20) * window._density)
    if win.surface is not None:
        assert tuple(win.surface.size) == tuple(win.window_pixel_size)


# -----------------------------------------------------------------------------
# The native window


@pytest.fixture
def native(window: WindowVulkan) -> WindowVulkan:
    # The window, for the tests of its native half.
    assert window._win.get_native_handle()
    return window


def send(window: WindowVulkan, *events: Event) -> None:
    # Give the system's made-up events to the native window.
    for event in events:
        if not window._win.test_event(*event):
            pytest.skip('this platform cannot make up %r' % (event[0], ))
    turn(window)


@pytest.fixture
def mac(native: WindowVulkan) -> WindowVulkan:
    from kivy.utils import platform
    if platform != 'macosx':
        pytest.skip('the key codes of this test are the Mac\'s')
    return native


def test_native_mouse(native: WindowVulkan) -> None:
    send(native,
         ('mousemove', 100, 50),
         ('mousedown', 100, 50, 1), ('mousemove', 120, 60),
         ('mouseup', 120, 60, 1),
         ('mousedown', 30, 30, 3), ('mouseup', 30, 30, 3))
    assert native.recorder.named(
        'on_mouse_down', 'on_mouse_move', 'on_mouse_up') == [
        ('on_mouse_down', 100, 50, 'left', []),
        ('on_mouse_move', 120, 60, []),
        ('on_mouse_up', 120, 60, 'left', []),
        ('on_mouse_down', 30, 30, 'right', []),
        ('on_mouse_up', 30, 30, 'right', []),
    ]


def test_native_wheel_names(native: WindowVulkan) -> None:
    # Kivy's half asks where the pointer is before it passes a wheel on, and
    # the pointer is not the test's to move: the storage is read directly.
    win = native._win
    turn(native)
    seen = []
    for x, y in ((0, 1), (0, -1), (1, 0), (-1, 0)):
        if not win.test_event('wheel', x, y):
            pytest.skip('this platform cannot make up a wheel')
        event = win.poll()
        while event and not event[0].startswith('mousewheel'):
            event = win.poll()
        seen.append(event[0] if event else None)
    assert seen == [
        'mousewheeldown', 'mousewheelup', 'mousewheelright',
        'mousewheelleft']


def test_native_keys(mac: WindowVulkan, window_vulkan: ModuleType) -> None:
    shift, command = window_vulkan.KMOD_LSHIFT, window_vulkan.KMOD_LGUI
    send(mac,
         ('keydown', 0, 0, MAC_KEYS['a'], 0, 'a'),
         ('keyup', 0, 0, MAC_KEYS['a'], 0, 'a'),
         ('keydown', 0, 0, MAC_KEYS['shift'], shift),
         ('keydown', 0, 0, MAC_KEYS['a'], shift, 'A'),
         ('keyup', 0, 0, MAC_KEYS['a'], shift, 'A'),
         ('keyup', 0, 0, MAC_KEYS['shift'], 0),
         ('keydown', 0, 0, MAC_KEYS['left'], 0, '\uf702'),
         ('keydown', 0, 0, MAC_KEYS['return'], 0, '\r'),
         ('keydown', 0, 0, MAC_KEYS['escape'], 0, '\x1b'),
         ('keydown', 0, 0, MAC_KEYS['f1'], 0, '\uf704'),
         ('keydown', 0, 0, MAC_KEYS['keypad1'], 0, '1'),
         ('keydown', 0, 0, MAC_KEYS['command'], command),
         ('keydown', 0, 0, MAC_KEYS['c'], command, 'c'),
         ('keyup', 0, 0, MAC_KEYS['c'], command, 'c'),
         ('keyup', 0, 0, MAC_KEYS['command'], 0))
    # key, scan code (a USB usage, as SDL's) and modifiers
    downs = [(key, scancode, sorted(modifiers)) for _, key, scancode, _,
             modifiers in mac.recorder.named('on_key_down')]
    assert downs == [
        (97, 4, []),
        (304, 225, ['shift']),
        (97, 4, ['shift']),         # the key, not the character it types
        (276, 80, []),
        (13, 40, []),
        (27, 41, []),
        (282, 58, []),
        (257, 89, []),
        (309, 227, ['meta']),
        (99, 6, ['meta']),
    ]
    ups = [event[1:] for event in mac.recorder.named('on_key_up')]
    assert ups == [(97, 4), (97, 4), (304, 225), (99, 6), (309, 227)]
    assert mac.modifiers == []


def test_native_text_input_only_while_keyboard_is_requested(
        mac: WindowVulkan) -> None:
    typed = (
        ('keydown', 0, 0, MAC_KEYS['a'], 0, 'a'),
        ('keyup', 0, 0, MAC_KEYS['a'], 0, 'a'),
        ('keydown', 0, 0, MAC_KEYS['e'], 0, 'é'),
        ('keyup', 0, 0, MAC_KEYS['e'], 0, 'é'),
        ('keydown', 0, 0, MAC_KEYS['return'], 0, '\r'),
        ('keyup', 0, 0, MAC_KEYS['return'], 0, '\r'),
        ('keydown', 0, 0, MAC_KEYS['backspace'], 0, '\x7f'),
        ('keyup', 0, 0, MAC_KEYS['backspace'], 0, '\x7f'))
    send(mac, *typed)
    assert mac.recorder.named('on_textinput') == []
    assert len(mac.recorder.named('on_key_down')) == 4

    from kivy.uix.widget import Widget

    def closed() -> None:
        pass

    keyboard = mac.request_keyboard(closed, Widget(), 'text')
    try:
        turn(mac)
        assert mac._win.is_keyboard_shown()
        del mac.recorder.events[:]
        send(mac, *typed)
        # Text comes besides the keys; return and backspace are keys only.
        assert mac.recorder.named('on_textinput') == [
            ('on_textinput', 'a'), ('on_textinput', 'é')]
        assert len(mac.recorder.named('on_key_down')) == 4
    finally:
        keyboard.release()
        turn(mac)
    assert not mac._win.is_keyboard_shown()


def test_native_close_button_asks_kivy(native: WindowVulkan) -> None:
    send(native, ('close', ))
    assert native.recorder.named('on_request_close') == [
        ('on_request_close', )]
    assert EventLoop.quit is False


def test_native_live_resize_draws_from_inside_the_pump(
        native: WindowVulkan) -> None:
    # While an edge of the window is dragged the system keeps the event
    # loop: the storage calls back, and Kivy draws from there.
    win = native._win
    width, height = win.window_size
    idles = []
    idle = EventLoop.idle

    def counting_idle() -> bool:
        idles.append(native._size[:])
        return idle()

    with mock.patch.object(EventLoop, 'idle', counting_idle):
        if not win.test_event('liveresize', width + 60, height + 30):
            pytest.skip('this platform cannot make up a live resize')
        native.mainloop()       # the pump, and the frame from inside it
    assert [width + 60, height + 30] in [list(size) for size in idles]
    turn(native, 12)
    assert list(win.window_size) == [width + 60, height + 30]
    assert tuple(native.system_size) == (width + 60, height + 30)
    if win.surface is not None:
        assert tuple(win.surface.size) == tuple(win.window_pixel_size)


def test_native_presents_the_frame_the_right_way_up(
        native: WindowVulkan) -> None:
    from kivy.graphics import Color, Rectangle
    from kivy.graphics.opengl import (
        GL_RGBA, GL_UNSIGNED_BYTE, glReadPixels)
    surface = native._win.surface

    width, height = (int(v) for v in native.size)
    with native.canvas:
        instructions = [
            Color(1, 0, 0, 1),
            Rectangle(pos=(0, 0), size=(40, 30)),                  # bottom
            Color(0, 1, 0, 1),
            Rectangle(pos=(width - 40, height - 30), size=(40, 30)),  # top
        ]
    try:
        surface.capture_next_present()
        native.canvas.ask_update()
        turn(native)
        shown = surface.captured()
        if shown is None:
            pytest.skip('the swapchain cannot be read back here')
        shown_width, shown_height, shown_pixels = shown
        assert (shown_width, shown_height) == (width, height)

        def at(x: int, y_from_top: int) -> tuple[int, ...]:
            offset = (y_from_top * shown_width + x) * 4
            return tuple(shown_pixels[offset:offset + 3])

        assert at(5, height - 5) == (255, 0, 0)        # bottom left
        assert at(width - 5, 5) == (0, 255, 0)         # top right
        assert at(5, 5) == at(width - 5, height - 5)   # the two others

        # And the whole of it is GL's framebuffer, first row last.
        native.dispatch('on_draw')
        drawn = bytes(glReadPixels(
            0, 0, width, height, GL_RGBA, GL_UNSIGNED_BYTE))
        row = width * 4
        flipped = b''.join(
            drawn[y * row:(y + 1) * row] for y in reversed(range(height)))
        assert flipped == shown_pixels
    finally:
        for instruction in instructions:
            native.canvas.remove(instruction)
        native.canvas.ask_update()
        turn(native)


def test_native_handle_and_metrics(native: WindowVulkan) -> None:
    win = native._win
    assert native.native_handle
    width, height = win.window_size
    pixel_width, pixel_height = win.window_pixel_size
    density = win.get_window_pixel_density()
    assert density >= 1
    assert (pixel_width, pixel_height) == (
        round(width * density), round(height * density))
    assert native._density == density
    assert native.get_system_theme() in ('light', 'dark', 'unknown')


def test_native_cursor_names(native: WindowVulkan) -> None:
    assert native.set_system_cursor('hand') is True
    assert native.set_system_cursor('no such cursor') is False
    assert native.set_system_cursor('arrow') is True


def test_clipboard_round_trip(window_vulkan: ModuleType) -> None:
    from kivy.core.window import _window_vulkan as native
    from kivy.core.clipboard.clipboard_vulkan import ClipboardVulkan

    # A clipboard of the test's own: what the user copied stays.
    native.clipboard_use_private(True)
    try:
        clipboard = ClipboardVulkan()
        assert clipboard.paste() == ''
        for text in ('Hello 1', 'kivy 😀 😁 🤣',
                     'two\nlines\tand é ü 日本語'):
            clipboard.copy(text)
            assert clipboard.paste() == text
    finally:
        native.clipboard_use_private(False)


# -----------------------------------------------------------------------------
# More than one window


def test_every_window_is_an_object_of_its_own(
        window_vulkan: ModuleType) -> None:
    cls = window_vulkan.WindowVulkan
    with mock.patch.object(window_vulkan.WindowBase, '__init__'), \
            mock.patch.object(
                window_vulkan, '_WindowVulkanStorage', FakeStorage):
        one, two = cls(), cls()
    assert one is not two
    assert one._win is not two._win
    assert one.key_map is not two.key_map


def test_touch_providers_do_not_share_their_touches(
        window_vulkan: ModuleType) -> None:
    one = window_vulkan.VulkanMotionEventProvider('vulkan', '')
    two = window_vulkan.VulkanMotionEventProvider('vulkan', '')
    one.q.appendleft(('fingerdown', 1, .5, .5, 1.))
    seen = []

    def note(etype: str, touch: MotionEvent) -> None:
        seen.append(etype)

    two.update(note)
    assert seen == []
    one.update(note)
    assert seen == ['begin']
    assert not two.touchmap


def _clear_and_show(
        storage: _WindowVulkanStorage, color: Sequence[float],
) -> tuple[tuple[int, int], tuple[int, ...], tuple[int, ...]]:
    # Fill the storage's surface with `color`; return what it then hands
    # to the display, as the colour of its first and last pixel.
    from kivy.graphics.opengl import (
        GL_COLOR_BUFFER_BIT, glClear, glClearColor)
    storage.make_current()
    glClearColor(*color)
    glClear(GL_COLOR_BUFFER_BIT)
    storage.surface.capture_next_present()
    storage.flip()
    shown = storage.surface.captured()
    if shown is None:
        pytest.skip('the swapchain cannot be read back here')
    width, height, pixels = shown
    return (width, height), tuple(pixels[:4]), tuple(pixels[-4:])


@pytest.fixture
def display(native: WindowVulkan) -> Iterator[ModuleType]:
    # The native window counted as shown by a display, though it is hidden;
    # the test makes up the refreshes. Gives the module that waits for them.
    from kivy.core.window import _window_vulkan
    storage = native._win
    assert storage.frame_sync
    if not storage.test_event('framesync', a=1):
        pytest.skip('this platform cannot make up a refresh')
    _window_vulkan.wait_frame(0)
    yield _window_vulkan
    storage.test_event('framesync', a=0)
    _window_vulkan.wait_frame(0)


def display_clock() -> ClockBase:
    # A clock of the default kind on the display of the windows, whichever
    # kind the application's own is (KIVY_CLOCK).
    from kivy.clock import Clock, ClockBase
    clock = ClockBase()
    clock.frame_source = Clock.frame_source
    return clock


def test_native_display_clocks_the_window_shown_or_not(
        native: WindowVulkan) -> None:
    # The window is hidden in a test run. It is still on a display, and that
    # display's refreshes are its frames: nothing sleeps towards maxfps.
    from kivy.clock import Clock
    from kivy.core.window import _window_vulkan
    storage = native._win
    assert storage.frame_sync
    assert _window_vulkan.frame_sync_active()
    assert Clock.frame_source is not None and Clock.frame_source.active

    _window_vulkan.wait_frame(1)        # one that had come already
    frames = [_window_vulkan.wait_frame(1) for _ in range(4)]
    if None in frames:
        pytest.skip('the display refreshes nothing (it sleeps)')
    rate = storage.get_refresh_rate()
    for (before, _), (timestamp, period) in zip(frames, frames[1:]):
        assert timestamp - before == pytest.approx(period, rel=.2)
        if rate:
            assert period == pytest.approx(1 / rate, rel=.2)

    clock = display_clock()
    clock.idle()            # the refreshes waited for above went by
    clock.idle()
    start = time.perf_counter()
    for _ in range(4):
        clock.idle()
        assert clock.frametime == pytest.approx(period, rel=.2)
    assert time.perf_counter() - start == pytest.approx(4 * period, rel=.3)


def test_native_async_loop_is_clocked_by_the_display_too(
        native: WindowVulkan) -> None:
    # An async loop cannot stay in wait_frame(): its other tasks have to
    # run. The refreshes reach it through a file descriptor.
    import asyncio
    from kivy.core.window import _window_vulkan
    storage = native._win
    assert storage.frame_sync
    rate = storage.get_refresh_rate()
    if not _window_vulkan.wait_frame(1):
        pytest.skip('the display refreshes nothing (it sleeps)')
    clock = display_clock()
    turns = 0

    async def other() -> None:
        nonlocal turns
        while True:
            await asyncio.sleep(.001)
            turns += 1

    async def run() -> tuple[list[float], float]:
        task = asyncio.ensure_future(other())
        await clock.async_idle()
        await clock.async_idle()
        start = time.perf_counter()
        dts = []
        for _ in range(6):
            await clock.async_idle()
            dts.append(clock.frametime)
        task.cancel()
        return dts, time.perf_counter() - start

    with mock.patch.object(
            _window_vulkan, 'wait_frame',
            side_effect=AssertionError('the loop must not stay in it')):
        dts, took = asyncio.run(run())
    period = 1 / rate if rate else dts[0]
    assert dts == [pytest.approx(period, rel=.2)] * 6
    assert took == pytest.approx(6 * period, rel=.3)
    # The other task ran all the while.
    assert turns > 6


def test_native_refreshes_through_a_file_descriptor(
        native: WindowVulkan, display: ModuleType) -> None:
    import select
    storage = native._win
    fd = display.frame_fileno()
    assert fd >= 0
    display.take_frame()

    def readable(timeout: float = 0) -> bool:
        return bool(select.select([fd], [], [], timeout)[0])

    assert not readable()
    assert display.take_frame() is None

    # A refresh: something to read, until it is taken.
    storage.test_event('frame', .25)
    assert readable(1)
    timestamp, period = display.take_frame()
    assert period == pytest.approx(.25)
    assert timestamp > 0
    assert not readable()
    assert display.take_frame() is None
    display.wait_frame(0)

    # An interrupt: something to read, and no refresh.
    display.interrupt_frame_wait()
    assert readable(1)
    assert display.take_frame() is None
    assert not readable()


def test_native_wait_for_a_refresh_can_be_interrupted(
        native: WindowVulkan, display: ModuleType) -> None:
    import threading
    storage = native._win

    # From another thread, while the wait goes on.
    timer = threading.Timer(.05, display.interrupt_frame_wait)
    timer.start()
    start = time.perf_counter()
    assert display.wait_frame(2) is None
    waited = time.perf_counter() - start
    timer.join()
    assert .03 < waited < 1

    # Before the wait: it is the next one that ends at once.
    display.interrupt_frame_wait()
    start = time.perf_counter()
    assert display.wait_frame(2) is None
    assert time.perf_counter() - start < .5

    # And only that one.
    storage.test_event('frame', .25, .05)
    assert display.wait_frame(2) is not None


def test_native_window_follows_its_display_whatever_vsync_says(
        native: WindowVulkan) -> None:
    # `vsync` is about handing a frame over to the display. The refreshes
    # clock the frames either way.
    from kivy.config import Config
    from kivy.core.window._window_vulkan import _WindowVulkanStorage
    old = Config.get('graphics', 'vsync')
    Config.set('graphics', 'vsync', '0')
    second = _WindowVulkanStorage()
    try:
        second.setup_window(
            None, None, 200, 120, False, False, True, 'hidden')
        assert second.frame_sync
    finally:
        Config.set('graphics', 'vsync', old)
        second.teardown_window()
        native._win.make_current()
        native.canvas.ask_update()
        turn(native)


def test_native_wait_frame(native: WindowVulkan, display: ModuleType) -> None:
    storage = native._win
    assert display.frame_sync_active()

    # A refresh that has come already.
    storage.test_event('frame', .5)
    timestamp, period = display.wait_frame(2)
    assert period == pytest.approx(.5)
    assert timestamp > 0

    # One that comes while waiting.
    storage.test_event('frame', .25, .05)
    start = time.perf_counter()
    timestamp, period = display.wait_frame(2)
    waited = time.perf_counter() - start
    assert period == pytest.approx(.25)
    assert .03 < waited < 1

    # What the system queued meanwhile is in the window's queue after.
    storage.test_event('mousedown', 12, 13, 1)
    storage.test_event('frame', .25, .02)
    assert display.wait_frame(2) is not None
    events = []
    event = storage.poll()
    while event is not False:
        events.append(event)
        event = storage.poll()
    assert ('mousebuttondown', 12, 13, 1) in events
    native._mouse_buttons_down.clear()

    # None comes: the timeout, and no more.
    start = time.perf_counter()
    assert display.wait_frame(.05) is None
    assert .04 < time.perf_counter() - start < 1


def test_native_clock_is_ticked_by_the_display(
        native: WindowVulkan, display: ModuleType) -> None:
    from kivy.clock import Clock
    storage = native._win
    source = Clock.frame_source
    assert source is not None and source.active
    clock = display_clock()
    clock._max_fps = 0.

    frames = []
    wait_frame = source.wait_frame

    def recording(timeout: float) -> tuple[float, float] | None:
        frames.append(wait_frame(timeout))
        return frames[-1]

    source.wait_frame = recording
    try:
        storage.test_event('frame', 1 / 60, .02)
        clock.idle()
        storage.test_event('frame', 1 / 60, .02)
        start = time.perf_counter()
        clock.idle()
        waited = time.perf_counter() - start
    finally:
        del source.wait_frame
    assert len(frames) == 2 and None not in frames
    assert .01 < waited < 1
    # The time between the two frames on the display, not our own.
    assert clock.frametime == frames[1][0] - frames[0][0]


def test_native_refresh_during_a_live_resize_draws_a_frame(
        native: WindowVulkan, display: ModuleType) -> None:
    from kivy.clock import Clock
    storage = native._win
    old_size = list(storage.window_size)
    seen = []

    def spy(action: str, *args: int) -> int:
        before = Clock.frames
        result = native._event_filter(action, *args)
        seen.append((action, Clock.frames - before))
        return result

    storage.set_event_filter(spy)
    try:
        storage.test_event('liveresize', 500, 300, a=1)
        turn(native)
    finally:
        storage.set_event_filter(native._event_filter)
        storage.resize_window(*old_size)
        native.canvas.ask_update()
        turn(native)
    # The system held the loop: both the new size and the refresh drew a
    # frame of their own from inside it.
    assert seen == [('windowresized', 1), ('displayframe', 1)]


def test_native_frames_are_whole_after_the_swapchain_is_replaced(
        native: WindowVulkan) -> None:
    # Replacing the swapchain, at another size or at the same, leaves the
    # frames whole. (MoltenVK 1.3.0 can leave the window's layer with
    # drawables of one pixel; that needs a frame the display never took, which
    # this does not produce by itself. The whole test suite in one run does.)
    storage = native._win
    red = (1, 0, 0, 1)
    old_size = list(storage.window_size)
    try:
        for width, height in ((320, 200), (320, 200)):
            for _ in range(3):
                _clear_and_show(storage, red)
            # The same size again replaces the swapchain too.
            storage.resize_window(width, height)
            size, start, end = _clear_and_show(storage, red)
            assert size == tuple(storage.window_pixel_size)
            assert start == end == (255, 0, 0, 255)
    finally:
        storage.resize_window(*old_size)
        native.canvas.ask_update()
        turn(native)


def test_two_native_windows_keep_their_events_and_frames_apart(
        native: WindowVulkan) -> None:
    from kivy.core.window._window_vulkan import _WindowVulkanStorage
    first = native._win
    turn(native)

    second = _WindowVulkanStorage()
    second.setup_window(
        None, None, 200, 120, False, False, True, 'hidden')
    try:
        assert list(second.window_size) == [200, 120]
        assert second.get_native_handle() != first.get_native_handle()

        # An event is read by the window it happened in, whichever window
        # runs the pump.
        if not second.test_event('mousedown', 20, 21, 3):
            pytest.skip('this platform cannot make up a mouse event')
        first.test_event('mousedown', 10, 11, 1)
        first.test_event('close')

        def drain(storage: _WindowVulkanStorage) -> list[Event]:
            events = []
            event = storage.poll()
            while event is not False:
                if event and event[0] in ('mousebuttondown', 'windowclose'):
                    events.append(event)
                event = storage.poll()
            return events

        assert drain(first) == [
            ('mousebuttondown', 10, 11, 1), ('windowclose', )]
        assert drain(second) == [('mousebuttondown', 20, 21, 3)]
        native._mouse_buttons_down.clear()

        # Each window shows what was drawn into it, in any order.
        red, blue = (1, 0, 0, 1), (0, 0, 1, 1)
        size, start, end = _clear_and_show(second, blue)
        assert (size, start, end) == (
            tuple(second.window_pixel_size), (0, 0, 255, 255),
            (0, 0, 255, 255))
        size, start, end = _clear_and_show(first, red)
        assert (size, start, end) == (
            tuple(first.window_pixel_size), (255, 0, 0, 255),
            (255, 0, 0, 255))
        size, start, end = _clear_and_show(second, blue)
        assert start == end == (0, 0, 255, 255)

        # A size is a window's own.
        second.resize_window(240, 100)
        assert list(second.window_size) == [240, 100]
        assert tuple(second.surface.size) == tuple(second.window_pixel_size)
        assert tuple(first.surface.size) == tuple(first.window_pixel_size)
    finally:
        second.teardown_window()
        first.make_current()
        native.canvas.ask_update()
        turn(native)


def test_two_kivy_windows_side_by_side(
        window: WindowVulkan, window_vulkan: ModuleType) -> None:
    # A second WindowVulkan, whole: its own storage, canvas and events.
    #
    # Stock Kivy's EventLoop knows one window, so this second one is not
    # given to it: the test turns it by hand, which is what a loop of its own
    # would do.
    from kivy.graphics import Color, Rectangle
    from kivy.graphics.opengl import (
        GL_RGBA, GL_UNSIGNED_BYTE, glReadPixels)

    first = window
    listeners = list(EventLoop.event_listeners)
    providers = list(EventLoop.input_providers)
    try:
        with mock.patch.dict(
                'os.environ', {'KCFG_GRAPHICS_WINDOW_STATE': 'hidden'}), \
                mock.patch.object(
                    window_vulkan.Config, 'get',
                    side_effect=_hidden_config(window_vulkan.Config.get)):
            second = window_vulkan.WindowVulkan(width=180, height=90)
    finally:
        # Kivy's base gave the loop to the newest window: give it back.
        EventLoop.window = first
        EventLoop.event_listeners[:] = listeners
        EventLoop.input_providers[:] = providers

    try:
        assert second is not first
        assert second._win is not first._win
        assert second.canvas is not first.canvas
        assert tuple(second.system_size) == (180, 90)
        assert tuple(first.system_size) != (180, 90)

        with second.canvas:
            Color(0, 0, 1, 1)
            Rectangle(pos=(0, 0), size=second.size)
        with first.canvas:
            marks = [Color(1, 0, 0, 1), Rectangle(pos=(0, 0), size=(8, 8))]

        def pixel(target: WindowVulkan) -> tuple[int, ...]:
            target.dispatch('on_draw')
            return tuple(glReadPixels(2, 2, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE))

        # Drawn in turn, each into its own surface.
        assert pixel(second) == (0, 0, 255, 255)
        assert pixel(first) == (255, 0, 0, 255)
        assert pixel(second) == (0, 0, 255, 255)
        second.dispatch('on_flip')
        first.dispatch('on_flip')

        # An event of the second window is the second window's.
        seen = []

        def note(
                window: WindowVulkan, x: float, y: float, button: str,
                modifiers: list[str]) -> None:
            seen.append((x, y, button))

        second.bind(on_mouse_down=note)
        second._win.push('mousebuttondown', 5, 6, 1)
        second._win.push('mousebuttonup', 5, 6, 1)
        second.mainloop()
        first.mainloop()
        assert seen == [(5, 6, 'left')]
        assert first.recorder.named('on_mouse_down') == []
    finally:
        for mark in marks:
            first.canvas.remove(mark)
        second.close()
        first.canvas.ask_update()
        turn(first)
    # Closing one window leaves the other drawing.
    assert first.initialized
    first.dispatch('on_draw')


def _hidden_config(get: Callable[..., str]) -> Callable[..., str]:
    # Config.get, but with a window that is not shown.
    def hidden_get(
            section: str, option: str, *args: Any, **kwargs: Any) -> str:
        if (section, option) == ('graphics', 'window_state'):
            return 'hidden'
        return get(section, option, *args, **kwargs)
    return hidden_get
