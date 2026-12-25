# The Clock paced by a frame source (Clock.frame_source), the display a
# window is on, and by nothing else: it has no sleep of its own.

import pytest

PERIOD = 1 / 60


class FakeDisplay:
    # A display refreshing every `period`; `wait_frame` moves the time on to
    # the next refresh, as waiting for it would.

    def __init__(self, time, period=PERIOD):
        self.time = time
        self.period = period
        self.active = True
        self.silent = False
        self.waits = 0
        self.frames = []

    def wait_frame(self, timeout):
        self.waits += 1
        if self.silent:
            self.time.now += timeout
            return None
        # Refreshes fall on whole multiples of the period.
        count = int(self.time.now / self.period + 1e-9) + 1
        self.time.now = count * self.period
        frame = (1000. + (count + 1) * self.period, self.period)
        self.frames.append(frame)
        return frame


class FakeTime:
    def __init__(self):
        self.now = 0.
        self.slept = 0.

    def __call__(self):
        return self.now

    def usleep(self, microseconds):
        self.slept += microseconds / 1000000.
        self.now += microseconds / 1000000.


@pytest.fixture
def clock():
    from kivy.clock import ClockBase
    time = FakeTime()
    clock = ClockBase()
    clock.time = time
    clock.usleep = time.usleep
    clock._last_tick = clock._frame_deadline = time.now
    clock._max_fps = 60.
    clock.fake_time = time
    return clock


def test_without_a_display_nothing_is_waited_for(clock):
    # No window yet, or one that is on no display.
    clock.fake_time.now += .003         # the frame takes this long to make
    clock.idle()
    clock.fake_time.now += .004
    clock.idle()
    assert clock.fake_time.slept == 0
    assert clock.fake_time.now == pytest.approx(.007)
    assert clock.frametime == pytest.approx(.004)


def test_the_display_paces_the_frames(clock):
    display = clock.frame_source = FakeDisplay(clock.fake_time)
    clock.idle()
    dts = []
    for work in (.001, .004, .009, .002):
        clock.fake_time.now += work     # the frame takes this long to make
        clock.idle()
        dts.append(clock.frametime)
    assert clock.fake_time.slept == 0
    # However long each frame took, a refresh apart.
    assert dts == [pytest.approx(PERIOD)] * 4
    assert display.waits == 5


def test_a_slow_frame_is_a_whole_number_of_refreshes(clock):
    clock.frame_source = FakeDisplay(clock.fake_time)
    clock.idle()
    clock.idle()
    clock.fake_time.now += .040         # two refreshes go by
    clock.idle()
    assert clock.frametime == pytest.approx(3 * PERIOD)


def test_first_frame_and_a_pause_use_the_measured_time(clock):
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
    clock.frame_source.wait_frame = lambda timeout: (9999., PERIOD)
    clock.idle()
    assert clock.frametime == pytest.approx(clock.fake_time.now - before)


def test_maxfps_below_the_display_skips_refreshes(clock):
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


def test_maxfps_above_the_display_gives_the_display_s_rate(clock):
    clock.frame_source = FakeDisplay(clock.fake_time)
    clock._max_fps = 240.
    clock.idle()
    clock.idle()
    assert clock.frametime == pytest.approx(PERIOD)
    assert clock.fake_time.slept == 0


def test_a_source_that_is_not_active_is_not_waited_for(clock):
    # No window follows a display (the last one was closed).
    display = clock.frame_source = FakeDisplay(clock.fake_time)
    display.active = False
    clock.idle()
    clock.fake_time.now += .002
    clock.idle()
    assert display.waits == 0
    assert clock.fake_time.slept == 0
    assert clock.frametime == pytest.approx(.002)

    # One does again: the display takes over, with nothing left of before.
    display.active = True
    clock.idle()
    assert display.waits == 1
    clock.idle()
    assert clock.frametime == pytest.approx(PERIOD)


def test_no_refresh_in_time_and_the_frame_is_made_anyway(clock):
    display = clock.frame_source = FakeDisplay(clock.fake_time)
    clock.idle()
    display.silent = True
    before = clock.fake_time.now
    clock.idle()
    assert display.waits == 2
    # The display sleeps. The wait was the pause: no sleep on top of it.
    assert clock.fake_time.slept == 0
    assert clock.fake_time.now - before == pytest.approx(
        clock.FRAME_SOURCE_TIMEOUT)
    assert clock.frametime == pytest.approx(clock.FRAME_SOURCE_TIMEOUT)

    # It wakes: its refreshes pace the frames again.
    display.silent = False
    clock.idle()
    clock.idle()
    assert clock.frametime == pytest.approx(PERIOD)
    assert clock.fake_time.slept == 0
