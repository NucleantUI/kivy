# The Clock paced by a frame source (Clock.frame_source), the display a
# window is on, and by nothing else: it has no sleep of its own. Every kind
# of clock, in a loop of its own and in an async one.

from __future__ import annotations

import asyncio
import os
import threading
import time as real_time
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Any, NoReturn, TypeVar

    from kivy.clock import (
        ClockBase, ClockBaseBehavior, ClockBaseFreeInterruptAll,
        ClockBaseFreeInterruptOnly, ClockBaseInterrupt, ClockEvent)

    AnyClock = TypeVar('AnyClock', bound=ClockBaseBehavior)
    InterruptingClock = (
        ClockBaseInterrupt | ClockBaseFreeInterruptAll
        | ClockBaseFreeInterruptOnly)

PERIOD = 1 / 60


class FakeDisplay:
    # A display refreshing every `period`; `wait_frame` moves the time on to
    # the next refresh, as waiting for it would.

    def __init__(self, time: FakeTime, period: float = PERIOD) -> None:
        self.time: FakeTime = time
        self.period: float = period
        self.active: bool = True
        self.silent: bool = False
        self.waits: int = 0
        self.timeouts: list[float] = []
        self.frames: list[tuple[float, float]] = []
        self.interrupts: int = 0
        # Called in the middle of a wait: what another thread does then.
        self.meanwhile: Callable[[], object] | None = None
        self.interrupted: bool = False

    def wait_frame(self, timeout: float) -> tuple[float, float] | None:
        self.waits += 1
        self.timeouts.append(timeout)
        if self.meanwhile is not None:
            meanwhile, self.meanwhile = self.meanwhile, None
            meanwhile()
        if self.interrupted:
            self.interrupted = False
            return None
        # Refreshes fall on whole multiples of the period.
        count = int(self.time.now / self.period + 1e-9) + 1
        refresh = count * self.period
        if self.silent or refresh - self.time.now > timeout + 1e-9:
            self.time.now += timeout
            return None
        self.time.now = refresh
        frame = (1000. + (count + 1) * self.period, self.period)
        self.frames.append(frame)
        return frame

    def interrupt(self) -> None:
        self.interrupts += 1
        self.interrupted = True


class FakeTime:
    def __init__(self) -> None:
        self.now: float = 0.

    def __call__(self) -> float:
        return self.now


def make_clock(cls: type[AnyClock], **kwargs: Any) -> AnyClock:
    time = FakeTime()
    clock = cls(**kwargs)
    clock.time = time
    clock._last_tick = time.now
    clock._max_fps = 60.
    # An event counts as due from this long before its time on.
    clock.clock_resolution = .0005
    clock.fake_time = time
    return clock


@pytest.fixture
def clock() -> ClockBase:
    from kivy.clock import ClockBase
    return make_clock(ClockBase)


def test_the_clock_has_no_sleep() -> None:
    import kivy.clock
    from kivy.clock import ClockBase, ClockBaseInterrupt, \
        ClockBaseFreeInterruptAll, ClockBaseFreeInterruptOnly
    for cls in (ClockBase, ClockBaseInterrupt, ClockBaseFreeInterruptAll,
                ClockBaseFreeInterruptOnly):
        assert not hasattr(cls, 'usleep')
    assert not hasattr(kivy.clock, '_usleep')


def test_without_a_display_nothing_is_waited_for(clock: ClockBase) -> None:
    # No window yet, or one that is on no display.
    clock.fake_time.now += .003         # the frame takes this long to make
    clock.idle()
    clock.fake_time.now += .004
    clock.idle()
    assert clock.fake_time.now == pytest.approx(.007)
    assert clock.frametime == pytest.approx(.004)


def test_the_display_paces_the_frames(clock: ClockBase) -> None:
    display = clock.frame_source = FakeDisplay(clock.fake_time)
    clock.idle()
    dts = []
    for work in (.001, .004, .009, .002):
        clock.fake_time.now += work     # the frame takes this long to make
        clock.idle()
        dts.append(clock.frametime)
    # However long each frame took, a refresh apart.
    assert dts == [pytest.approx(PERIOD)] * 4
    assert display.waits == 5
    assert clock.fake_time.now == pytest.approx(5 * PERIOD)


def test_a_slow_frame_is_a_whole_number_of_refreshes(clock: ClockBase) -> None:
    clock.frame_source = FakeDisplay(clock.fake_time)
    clock.idle()
    clock.idle()
    clock.fake_time.now += .040         # two refreshes go by
    clock.idle()
    assert clock.frametime == pytest.approx(3 * PERIOD)


def test_first_frame_and_a_pause_use_the_measured_time(
        clock: ClockBase) -> None:
    clock.frame_source = FakeDisplay(clock.fake_time)
    clock.fake_time.now += .005
    clock.idle()
    # Nothing to take the difference from yet.
    assert clock.frametime == pytest.approx(clock.fake_time.now)

    clock.idle()
    assert clock.frametime == pytest.approx(PERIOD)
    # The display's clock and ours part (the machine slept, say).
    clock.frame_source.frames.clear()
    before = clock.fake_time.now
    clock.fake_time.now += 5.

    def far_off(timeout: float) -> tuple[float, float]:
        return 9999., PERIOD

    clock.frame_source.wait_frame = far_off
    clock.idle()
    assert clock.frametime == pytest.approx(clock.fake_time.now - before)


def test_maxfps_below_the_display_skips_refreshes(clock: ClockBase) -> None:
    display = clock.frame_source = FakeDisplay(clock.fake_time, 1 / 120)
    clock._max_fps = 60.
    clock.idle()
    waits = display.waits
    for _ in range(5):
        clock.idle()
        assert clock.frametime == pytest.approx(1 / 60)
    assert display.waits - waits == 10

    clock._max_fps = 30.
    clock.idle()
    clock.idle()
    assert clock.frametime == pytest.approx(1 / 30)

    # 0: every refresh.
    clock._max_fps = 0.
    clock.idle()
    clock.idle()
    assert clock.frametime == pytest.approx(1 / 120)


def test_maxfps_above_the_display_gives_the_display_s_rate(
        clock: ClockBase) -> None:
    clock.frame_source = FakeDisplay(clock.fake_time)
    clock._max_fps = 240.
    clock.idle()
    clock.idle()
    assert clock.frametime == pytest.approx(PERIOD)


def test_a_source_that_is_not_active_is_not_waited_for(
        clock: ClockBase) -> None:
    # No window follows a display (the last one was closed).
    display = clock.frame_source = FakeDisplay(clock.fake_time)
    display.active = False
    clock.idle()
    clock.fake_time.now += .002
    clock.idle()
    assert display.waits == 0
    assert clock.frametime == pytest.approx(.002)

    # One does again: the display takes over, with nothing left of before.
    display.active = True
    clock.idle()
    assert display.waits == 1
    clock.idle()
    assert clock.frametime == pytest.approx(PERIOD)


def test_no_refresh_in_time_and_the_frame_is_made_anyway(
        clock: ClockBase) -> None:
    display = clock.frame_source = FakeDisplay(clock.fake_time)
    clock.idle()
    display.silent = True
    before = clock.fake_time.now
    clock.idle()
    assert display.waits == 2
    # The display sleeps: the wait is the pause, and nothing on top of it.
    assert clock.fake_time.now - before == pytest.approx(
        clock.FRAME_SOURCE_TIMEOUT)
    assert clock.frametime == pytest.approx(clock.FRAME_SOURCE_TIMEOUT)

    # It wakes: its refreshes pace the frames again.
    display.silent = False
    clock.idle()
    clock.idle()
    assert clock.frametime == pytest.approx(PERIOD)


# -----------------------------------------------------------------------------
# The clocks that call an event when it is due, not at the next frame


@pytest.fixture(params=['interrupt', 'free_all', 'free_only'])
def interrupting(
        request: pytest.FixtureRequest) -> Iterator[InterruptingClock]:
    from kivy.clock import ClockBaseInterrupt, ClockBaseFreeInterruptAll, \
        ClockBaseFreeInterruptOnly
    clock = make_clock({
        'interrupt': ClockBaseInterrupt,
        'free_all': ClockBaseFreeInterruptAll,
        'free_only': ClockBaseFreeInterruptOnly}[request.param])
    clock.kind = request.param
    clock.start_clock()
    yield clock
    clock.stop_clock()


def schedule(
        clock: InterruptingClock, callback: Callable[[float], None],
        timeout: float) -> ClockEvent:
    # The kind of event the clock ends its wait for.
    if clock.kind == 'interrupt':
        return clock.schedule_once(callback, timeout)
    return clock.schedule_once_free(callback, timeout)


def test_interrupting_clocks_wait_for_the_display_too(
        interrupting: InterruptingClock) -> None:
    clock = interrupting
    display = clock.frame_source = FakeDisplay(clock.fake_time)
    clock.tick()
    for _ in range(3):
        clock.fake_time.now += .002
        clock.tick()
        assert clock.frametime == pytest.approx(PERIOD)
    assert display.timeouts == [clock.FRAME_SOURCE_TIMEOUT] * 4
    assert display.interrupts == 0


def test_interrupting_clocks_without_a_display_wait_for_nothing(
        interrupting: InterruptingClock) -> None:
    clock = interrupting
    called = []
    schedule(clock, called.append, .5)
    clock.fake_time.now += .003
    clock.tick()
    clock.fake_time.now += .004
    clock.tick()
    assert clock.fake_time.now == pytest.approx(.007)
    assert called == []


def test_an_event_due_before_the_refresh_ends_the_wait(
        interrupting: InterruptingClock) -> None:
    clock = interrupting
    display = clock.frame_source = FakeDisplay(clock.fake_time)
    clock.tick()                        # at the first refresh
    start = clock.fake_time.now
    called = []

    def note(dt: float) -> None:
        called.append(clock.fake_time.now)

    schedule(clock, note, .005)

    clock.tick()
    # The wait was for the event, not for the display.
    assert display.timeouts[-1] < .005 or clock.kind == 'free_only'
    assert len(called) == 1
    assert called[0] - start == pytest.approx(
        .005, abs=clock.get_resolution())
    assert called[0] - start < PERIOD - .005

    if clock.kind == 'free_only':
        # Called between two frames: the frame itself was made at the
        # refresh.
        assert clock.fake_time.now == pytest.approx(start + PERIOD)
        assert clock.frametime == pytest.approx(PERIOD)
    else:
        # The frame was made then and there; the next one is at the
        # refresh again.
        assert clock.fake_time.now == called[0]
        clock.tick()
        assert clock.fake_time.now == pytest.approx(start + PERIOD)


def test_an_event_for_now_is_not_waited_with(
        interrupting: InterruptingClock) -> None:
    clock = interrupting
    display = clock.frame_source = FakeDisplay(clock.fake_time)
    clock.tick()
    start = clock.fake_time.now
    called = []
    schedule(clock, called.append, 0)
    clock.tick()
    assert display.timeouts[1] == 0
    assert len(called) == 1
    if clock.kind != 'free_only':
        assert clock.fake_time.now == start


def test_scheduling_from_another_thread_interrupts_the_wait(
        interrupting: InterruptingClock) -> None:
    clock = interrupting
    display = clock.frame_source = FakeDisplay(clock.fake_time)
    clock.tick()
    start = clock.fake_time.now
    called = []

    # Nothing is waited for at this moment: nothing to interrupt.
    schedule(clock, called.append, 0)
    assert display.interrupts == 0
    clock.tick()
    assert len(called) == 1
    del called[:]
    clock.tick()
    start = clock.fake_time.now

    # During the wait for the next refresh.
    def at_once() -> None:
        schedule(clock, called.append, 0)

    display.meanwhile = at_once
    clock.tick()
    assert display.interrupts == 1
    assert len(called) == 1
    if clock.kind != 'free_only':
        # The frame did not wait for the refresh.
        assert clock.fake_time.now == start

    # One that is due after the wait ends by itself interrupts nothing.
    def later() -> None:
        schedule(clock, called.append, 5)

    display.meanwhile = later
    clock.tick()
    assert display.interrupts == 1


def test_free_only_keeps_its_frames_at_the_refreshes() -> None:
    from kivy.clock import ClockBaseFreeInterruptOnly
    clock = make_clock(ClockBaseFreeInterruptOnly)
    clock.start_clock()
    try:
        clock.frame_source = FakeDisplay(clock.fake_time)
        clock.tick()
        called = []

        def note(dt: float) -> None:
            called.append(clock.fake_time.now)

        event = clock.schedule_interval_free(note, .004)
        ticks = []
        for _ in range(3):
            clock.tick()
            ticks.append(clock.fake_time.now)
            assert clock.frametime == pytest.approx(PERIOD)
        event.cancel()
        assert ticks == [pytest.approx((n + 2) * PERIOD) for n in range(3)]
        # Four milliseconds apart, give or take the clock's resolution,
        # whatever the frames do.
        assert len(called) >= 9
        steps = [b - a for a, b in zip(called, called[1:])]
        assert max(steps) < .004 + 2 * clock.get_resolution()
    finally:
        clock.stop_clock()


# -----------------------------------------------------------------------------
# An async loop: it has other tasks to run while it waits


class PipeDisplay:
    # A display whose refreshes come from a thread, in real time, and are
    # told through a file descriptor.

    reader: int
    writer: int
    thread: threading.Thread

    def __init__(self, period: float = .01) -> None:
        self.period: float = period
        self.active: bool = True
        self.reader, self.writer = os.pipe()
        os.set_blocking(self.reader, False)
        self.lock: threading.Lock = threading.Lock()
        self.frame: tuple[float, float] | None = None
        self.count: int = 0
        self.taken: list[tuple[float, float]] = []
        self.interrupts: int = 0
        self.stopped: threading.Event = threading.Event()
        self.silent: bool = False
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self) -> None:
        start = real_time.perf_counter()
        while not self.stopped.is_set():
            self.count += 1
            pause = start + self.count * self.period - real_time.perf_counter()
            if pause > 0 and self.stopped.wait(pause):
                break
            if self.silent:
                continue
            with self.lock:
                self.frame = (1000. + self.count * self.period, self.period)
                os.write(self.writer, b'x')

    def close(self) -> None:
        self.stopped.set()
        self.thread.join()
        os.close(self.reader)
        os.close(self.writer)

    def wait_frame(self, timeout: float) -> NoReturn:
        raise AssertionError('an async loop must not stay in wait_frame()')

    def fileno(self) -> int:
        return self.reader

    def take_frame(self) -> tuple[float, float] | None:
        with self.lock:
            try:
                os.read(self.reader, 64)
            except BlockingIOError:
                pass
            frame, self.frame = self.frame, None
        if frame is not None:
            self.taken.append(frame)
        return frame

    def interrupt(self) -> None:
        self.interrupts += 1
        os.write(self.writer, b'x')


@pytest.fixture
def pipe_display() -> Iterator[PipeDisplay]:
    display = PipeDisplay()
    yield display
    display.close()


def real_clock(cls: type[AnyClock]) -> AnyClock:
    clock = cls()
    clock._max_fps = 0.
    return clock


def test_async_frames_start_at_refreshes_and_other_tasks_run(
        pipe_display: PipeDisplay) -> None:
    from kivy.clock import ClockBase
    clock = real_clock(ClockBase)
    clock.frame_source = pipe_display
    turns = 0

    async def other() -> None:
        nonlocal turns
        while True:
            await asyncio.sleep(0)
            turns += 1

    async def run() -> tuple[list[float], float]:
        task = asyncio.ensure_future(other())
        await clock.async_idle()
        start = real_time.perf_counter()
        dts = []
        for _ in range(6):
            await clock.async_idle()
            dts.append(clock.frametime)
        task.cancel()
        return dts, real_time.perf_counter() - start

    dts, took = asyncio.run(run())
    # A refresh apart on the display's clock, and as long as that takes.
    assert dts == [pytest.approx(pipe_display.period)] * 6
    assert took == pytest.approx(6 * pipe_display.period, abs=.03)
    assert turns > 6


def test_async_no_refresh_in_time_and_the_frame_is_made_anyway(
        pipe_display: PipeDisplay) -> None:
    from kivy.clock import ClockBase
    clock = real_clock(ClockBase)
    clock.FRAME_SOURCE_TIMEOUT = .05
    clock.frame_source = pipe_display

    async def run() -> float:
        await clock.async_idle()
        pipe_display.silent = True
        await asyncio.sleep(2 * pipe_display.period)
        pipe_display.take_frame()
        start = real_time.perf_counter()
        await clock.async_idle()
        return real_time.perf_counter() - start

    assert asyncio.run(run()) == pytest.approx(.05, abs=.03)


def test_async_without_a_display_only_the_other_tasks_get_their_turn() -> None:
    from kivy.clock import ClockBase
    clock = real_clock(ClockBase)
    clock._max_fps = 60.
    turns = 0

    async def other() -> None:
        nonlocal turns
        while True:
            await asyncio.sleep(0)
            turns += 1

    async def run() -> float:
        task = asyncio.ensure_future(other())
        start = real_time.perf_counter()
        for _ in range(20):
            await clock.async_idle()
        task.cancel()
        return real_time.perf_counter() - start

    # Twenty frames at 60 a second would be a third of a second.
    assert asyncio.run(run()) < .1
    assert turns >= 19


@pytest.mark.parametrize('kind', ['interrupt', 'free_all', 'free_only'])
def test_async_event_scheduled_by_another_task_ends_the_wait(
        kind: str) -> None:
    from kivy.clock import ClockBaseInterrupt, ClockBaseFreeInterruptAll, \
        ClockBaseFreeInterruptOnly
    clock = real_clock({
        'interrupt': ClockBaseInterrupt,
        'free_all': ClockBaseFreeInterruptAll,
        'free_only': ClockBaseFreeInterruptOnly}[kind])
    clock.kind = kind
    # A slow display: a quarter of a second from refresh to refresh.
    display = PipeDisplay(period=.25)
    clock.FRAME_SOURCE_TIMEOUT = 2.
    clock.frame_source = display
    clock.start_clock()
    called = []

    def note(dt: float) -> None:
        called.append(real_time.perf_counter())

    async def other() -> None:
        await asyncio.sleep(.02)
        schedule(clock, note, 0)

    async def run() -> tuple[float, float]:
        await clock.async_tick()        # at a refresh
        start = real_time.perf_counter()
        task = asyncio.ensure_future(other())
        await clock.async_tick()
        await task
        return start, real_time.perf_counter()

    try:
        start, end = asyncio.run(run())
    finally:
        clock.stop_clock()
        display.close()
    assert display.interrupts == 1
    # Called when it was scheduled, long before the next refresh.
    assert len(called) == 1
    assert called[0] - start < .15
    if kind == 'free_only':
        assert end - start == pytest.approx(.25, abs=.05)
    else:
        assert end - start < .15
