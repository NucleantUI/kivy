# Ellipse, and the circles and ellipses of Line, drawn by their shaders: the
# pixels they give. Each scene is drawn into an Fbo and read back.

from __future__ import annotations

from math import cos, radians, sin
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Sequence
    from types import TracebackType

    ExitArg = type[BaseException] | BaseException | TracebackType | None

WIDTH, HEIGHT = 320, 240

SOLID = '''
$HEADER$
void main (void) {
    gl_FragColor = vec4(0.0, 1.0, 1.0, 1.0);
}
'''


class Scene:
    # An Fbo cleared to black, and its pixels by Kivy's coordinates (from the
    # bottom left).

    def __init__(self) -> None:
        from kivy.graphics import ClearBuffers, ClearColor, Fbo
        self.fbo: Fbo = Fbo(size=(WIDTH, HEIGHT), with_stencilbuffer=True)
        with self.fbo:
            ClearColor(0, 0, 0, 1)
            ClearBuffers(clear_stencil=True)
        self.data: bytes = b''

    def __enter__(self) -> None:
        return self.fbo.__enter__()

    def __exit__(self, *args: ExitArg) -> None:
        return self.fbo.__exit__(*args)

    def draw(self) -> None:
        self.fbo.draw()
        self.data = self.fbo.pixels

    def pixel(self, x: int, y: int) -> tuple[int, ...]:
        offset = (y * WIDTH + x) * 4
        return tuple(self.data[offset:offset + 4])

    def rgb(self, x: int, y: int) -> tuple[int, ...]:
        return self.pixel(x, y)[:3]


# Half of a color's range: a device rounds it either way.
ORANGE = ((255, 127, 0), (255, 128, 0))


@pytest.fixture
def scene() -> Scene:
    from kivy.base import EventLoop
    EventLoop.ensure_window()
    return Scene()


def near(
        found: Sequence[int], expected: Sequence[int],
        tolerance: int) -> bool:
    return all(abs(a - b) <= tolerance for a, b in zip(found, expected))


def test_ellipses(scene: Scene) -> None:
    from kivy.graphics import (
        Color, Ellipse, Rectangle, RenderContext, StencilPop, StencilPush,
        StencilUnUse, StencilUse)
    from kivy.graphics.texture import Texture
    rgb, pixel = scene.rgb, scene.pixel
    with scene:
        Color(1, 0, 0, 1)
        Ellipse(pos=(5, 140), size=(90, 90))
        Color(0, 1, 0, 1)
        Ellipse(pos=(100, 140), size=(90, 90), angle_start=0, angle_end=90)
        Color(0, 0, 1, 1)
        Ellipse(pos=(195, 140), size=(90, 90), angle_start=0, angle_end=270)
        Color(1, 1, 0, 1)
        Ellipse(pos=(290, 140), size=(25, 90))

        # Textured: the texture's four texels in its four quarters.
        tex = Texture.create(size=(2, 2), colorfmt='rgba')
        tex.blit_buffer(bytes([255, 0, 0, 255, 0, 255, 0, 255,
                               0, 0, 255, 255, 255, 255, 255, 255]),
                        colorfmt='rgba', bufferfmt='ubyte')
        tex.mag_filter = 'nearest'
        Color(1, 1, 1, 1)
        Ellipse(pos=(5, 10), size=(60, 60), texture=tex)

        # As a stencil mask: the rectangle shows through the circle only.
        StencilPush()
        Ellipse(pos=(80, 10), size=(60, 60))
        StencilUse()
        Color(1, 0, 1, 1)
        Rectangle(pos=(80, 10), size=(60, 60))
        StencilUnUse()
        Ellipse(pos=(80, 10), size=(60, 60))
        StencilPop()

        # Explicit segments: Kivy's polygon, a diamond.
        Color(1, 0.5, 0, 1)
        Ellipse(pos=(230, 10), size=(60, 60), segments=4)

    # In a context with its own shader, that shader fills the ellipse.
    context = RenderContext(
        use_parent_projection=True, use_parent_modelview=True)
    context.shader.fs = SOLID
    with context:
        Ellipse(pos=(155, 10), size=(60, 60))
    scene.fbo.add(context)
    scene.draw()

    # Full circle: center filled, box corner empty, the diagonal edge
    # antialiased.
    assert rgb(50, 185) == (255, 0, 0)
    assert rgb(7, 142) == (0, 0, 0)
    edge = [pixel(15 + i, 213 + j)[0] for i in range(6) for j in range(6)]
    assert any(0 < v < 255 for v in edge), edge
    # Quarter, 0..90: the top right only (Kivy's angles: clockwise from the
    # top).
    assert rgb(160, 200) == (0, 255, 0)
    assert rgb(130, 200) == (0, 0, 0)
    assert rgb(160, 165) == (0, 0, 0)
    # 0..270, past half way: all but the top left quarter.
    assert rgb(220, 200) == (0, 0, 0)
    assert rgb(260, 200) == (0, 0, 255)
    assert rgb(260, 165) == (0, 0, 255)
    assert rgb(220, 165) == (0, 0, 255)
    # Stretched: tall and narrow.
    assert rgb(302, 185) == (255, 255, 0)
    assert rgb(301, 225) == (255, 255, 0)
    assert rgb(292, 143) == (0, 0, 0)
    # Textured.
    assert rgb(25, 30) == (255, 0, 0) and rgb(45, 30) == (0, 255, 0)
    assert rgb(25, 50) == (0, 0, 255) and rgb(45, 50) == (255, 255, 255)
    assert rgb(7, 12) == (0, 0, 0)
    # Stencil: through the circle, not its box's corner.
    assert rgb(110, 40) == (255, 0, 255)
    assert rgb(83, 13) == (0, 0, 0)
    # Own shader: its color, still round.
    assert rgb(185, 40) == (0, 255, 255)
    assert rgb(158, 13) == (0, 0, 0)
    # Diamond: the box's corner region is out, though a circle would cover
    # it.
    assert rgb(260, 40) in ORANGE
    assert rgb(241, 21) == (0, 0, 0)


def test_rings(scene: Scene) -> None:
    from kivy.graphics import Color, Line, RenderContext, SmoothLine
    rgb, pixel = scene.rgb, scene.pixel
    with scene:
        # Full ring, width 4: the stroke is 4 each side of the circle.
        Color(1, 0, 0, 1)
        full = Line(circle=(45, 190, 35), width=4)
        # Quarter arcs from the top, clockwise: the caps at the top end.
        Color(0, 1, 0, 1)
        Line(circle=(130, 190, 35, 0, 90), width=4, cap='none')
        Color(0, 0, 1, 1)
        Line(circle=(215, 190, 35, 0, 90), width=4, cap='square')
        Color(1, 1, 0, 1)
        Line(circle=(290, 190, 25, 0, 90), width=4, cap='round')

        # Width 1: a one pixel line; and dashed, along the circle.
        Color(1, 1, 1, 1)
        Line(circle=(40.5, 110.5, 30))
        Line(circle=(110.5, 110.5, 30), dash_length=8, dash_offset=8)
        # An ellipse, and an ellipse's arc closed through the center.
        Color(1, 0, 1, 1)
        Line(ellipse=(150, 80, 80, 50), width=3)
        Color(0, 1, 0, 1)
        Line(ellipse=(245, 80, 70, 60, 0, 90), width=2, close=True,
             close_mode='center-connected')

        # Half a circle closed by its chord.
        Color(1, 1, 1, 1)
        Line(circle=(40, 40, 30, 0, 180), width=2, close=True)
        # Half transparent: one layer everywhere, no overlaps.
        Color(1, 1, 1, 0.5)
        Line(circle=(110, 40, 25), width=6)
        Color(1, 1, 1, 1)
        SmoothLine(circle=(170, 40, 25), width=2)
        # Explicit segments: Kivy's polygon, a diamond.
        Color(1, 0.5, 0, 1)
        Line(circle=(230, 40, 25, 0, 360, 4), width=2)

    # In a context with its own shader, that shader draws the polyline.
    context = RenderContext(
        use_parent_projection=True, use_parent_modelview=True)
    context.shader.fs = SOLID
    with context:
        Line(circle=(290, 40, 22), width=2)
    scene.fbo.add(context)
    scene.draw()

    # Full ring: on it, inside and outside it, and the edge antialiased.
    assert rgb(45, 225) == (255, 0, 0)
    assert rgb(45, 190) == (0, 0, 0)
    assert rgb(45, 218) == (0, 0, 0)
    assert rgb(45, 231) == (0, 0, 0)
    edge = [pixel(68 + i, 213 + j)[0] for i in range(6) for j in range(6)]
    assert any(0 < v < 255 for v in edge), edge
    # Caps at the arc's start, the top: none stops there, square goes on 4
    # past it with corners, round 4 past it, round.
    assert rgb(154, 214) == (0, 255, 0)
    assert rgb(133, 225) == (0, 255, 0) and rgb(126, 225) == (0, 0, 0)
    assert rgb(212, 225) == (0, 0, 255) and rgb(212, 228) == (0, 0, 255)
    assert rgb(209, 225) == (0, 0, 0)
    assert rgb(287, 215) == (255, 255, 0) and rgb(286, 218) == (0, 0, 0)
    # The arcs' other ends, the right: past them, nothing.
    assert rgb(165, 191) == (0, 255, 0) and rgb(165, 187) == (0, 0, 0)
    # Width 1: one pixel, solid where it is on the pixel's center.
    assert rgb(70, 110) == (255, 255, 255)
    assert rgb(72, 110) == (0, 0, 0) and rgb(40, 110) == (0, 0, 0)
    on = [pixel(int(110.5 + 30 * sin(radians(a))),
                int(110.5 + 30 * cos(radians(a))))[0] > 128
          for a in range(0, 360, 2)]
    assert 0.3 < on.count(True) / len(on) < 0.7, on
    # Dashes are runs, not noise.
    assert sum(1 for i in range(len(on)) if on[i] != on[i - 1]) < 40, on
    # Ellipse: top, right, at 45 degrees on it, not its center.
    assert rgb(190, 129) == (255, 0, 255) and rgb(229, 105) == (255, 0, 255)
    assert rgb(218, 122) == (255, 0, 255) and rgb(190, 105) == (0, 0, 0)
    # The pie's outline: both radii and the arc; not inside, not the other
    # side.
    assert rgb(280, 125) == (0, 255, 0) and rgb(297, 110) == (0, 255, 0)
    assert rgb(304, 131) == (0, 255, 0)
    assert rgb(290, 120) == (0, 0, 0) and rgb(270, 120) == (0, 0, 0)
    # Chord: the half circle's straight side; inside it empty.
    assert rgb(40, 40) == (255, 255, 255) and rgb(69, 40) == (255, 255, 255)
    assert rgb(55, 40) == (0, 0, 0) and rgb(25, 40) == (0, 0, 0)
    # Half transparent: the same everywhere around it.
    values = [pixel(int(110 + 25 * sin(radians(a))),
                    int(40 + 25 * cos(radians(a))))[0]
              for a in range(0, 360, 15)]
    assert all(120 <= v <= 136 for v in values), values
    # SmoothLine.
    assert pixel(170, 65)[0] > 200 and rgb(170, 40) == (0, 0, 0)
    # Diamond: the circle at 45 degrees is outside it; its edge is lit.
    assert rgb(247, 57) == (0, 0, 0) and rgb(242, 52) in ORANGE
    # Own shader: its color, as a polyline.
    assert any(rgb(290, y) == (0, 255, 255) for y in range(60, 64))
    # Points are still made, when asked for.
    assert len(full.points) == 2 * 183
    assert full.circle == (45, 190, 35, 0, 360, 183)


def test_flat_and_scaled_rings(scene: Scene) -> None:
    from kivy.graphics import Color, Line, PopMatrix, PushMatrix, Scale
    pixel = scene.pixel
    with scene:
        Color(1, 1, 1, 1)
        # Flatter than the stroke is wide at the tips.
        Line(ellipse=(10, 200, 300, 20), width=3)
        # An arc on a flat ellipse: it comes back around behind its end.
        Line(ellipse=(10, 150, 300, 40, 30, 250), width=5, cap='round')
        Line(ellipse=(10, 100, 150, 40, 200, 340), width=6, cap='square')
        Line(ellipse=(170, 60, 20, 120), width=2)
        # Scaled 3 times: width 1 stays one pixel, width 2 grows to 12.
        PushMatrix()
        Scale(3, 3, 1)
        Line(circle=(20, 20, 12))
        Line(circle=(45, 20, 10), width=2)
        PopMatrix()
    scene.draw()

    def lit(x: int, y: int) -> bool:
        return pixel(x, y)[0] > 128

    def on(cx: int, cy: int, rx: int, ry: int, a: int) -> tuple[int, int]:
        return int(cx + rx * sin(radians(a))), int(cy + ry * cos(radians(a)))

    # The flat ring: its top, its tip, not its middle.
    assert lit(160, 219) and lit(11, 210) and not lit(160, 210)
    # The arc: on it, round past its end at 250 degrees, and nothing in its
    # gap (from 250 round to 30), though that is behind the end's normal.
    assert lit(*on(160, 170, 150, 20, 120))
    assert lit(*on(160, 170, 150, 20, 200))
    assert lit(*on(160, 170, 150, 20, 252))
    for a in (275, 290, 310, 330, 350, 10):
        assert not lit(*on(160, 170, 150, 20, a)), a
    # Square caps at 200 and 340 degrees, nothing between them over the top.
    assert lit(*on(85, 120, 75, 20, 270))
    assert not lit(*on(85, 120, 75, 20, 0))
    assert not lit(*on(85, 120, 75, 20, 160))
    # Tall and narrow.
    assert lit(180, 179) and lit(170, 120) and not lit(180, 120)
    # Scaled: a one pixel line (it falls between two pixels: half each, one
    # pixel's worth in all), and a 12 pixel one.
    thin = [pixel(x, 60)[0] for x in range(88, 98)]
    assert 200 <= sum(thin) <= 330 and sum(1 for v in thin if v) <= 3, thin
    thick = [lit(x, 60) for x in range(97, 125)]
    assert 11 <= thick.count(True) <= 13, thick


def test_transforms_state_and_callbacks(scene: Scene) -> None:
    from kivy.graphics import (
        ApplyContextMatrix, Callback, ChangeState, Color, LoadIdentity,
        MatrixInstruction, PopMatrix, PopState, PushMatrix, PushState,
        Rectangle, Scale, Translate)
    from kivy.graphics.context_instructions import Transform
    from kivy.graphics.opengl import GL_BLEND, glDisable
    from kivy.graphics.transformation import Matrix
    pixel = scene.pixel
    calls = []

    def plain(instruction: Callback) -> None:
        calls.append('plain')

    def reset(instruction: Callback) -> bool:
        calls.append('reset')
        glDisable(GL_BLEND)
        return True

    with scene:
        # Scale from the origin: (10, 10) 20x20 -> (20, 20) 40x40.
        PushMatrix()
        Scale(2, 2, 1, origin=(0, 0))
        Color(1, 0, 0, 1)
        Rectangle(pos=(10, 10), size=(20, 20))
        PopMatrix()

        # A matrix of its own: moved right by 100.
        PushMatrix()
        MatrixInstruction().matrix = Matrix().translate(100, 0, 0)
        Color(0, 1, 0, 1)
        Rectangle(pos=(0, 0), size=(20, 20))
        PopMatrix()

        # Transform: built, reset, built again.
        PushMatrix()
        t = Transform()
        t.translate(500, 0, 0)
        t.identity()
        t.translate(140, 0, 0)
        Color(0, 0, 1, 1)
        Rectangle(pos=(0, 0), size=(20, 20))
        PopMatrix()

        # LoadIdentity drops the Translate before it.
        PushMatrix()
        Translate(1000, 0)
        LoadIdentity()
        Color(1, 1, 1, 1)
        Rectangle(pos=(170, 0), size=(20, 20))
        PopMatrix()

        # ApplyContextMatrix: the modelview times itself, (110, 60) twice.
        PushMatrix()
        Translate(110, 60)
        ApplyContextMatrix(
            target_stack='modelview_mat', source_stack='modelview_mat')
        Color(1, 1, 0, 1)
        Rectangle(pos=(0, 0), size=(20, 20))
        PopMatrix()

        # State stack: color changed, then restored.
        Color(1, 0, 1, 1)
        PushState('color')
        ChangeState(color=(0, 1, 1, 1))
        Rectangle(pos=(0, 200), size=(20, 20))
        PopState('color')
        Rectangle(pos=(30, 200), size=(20, 20))

        # Callbacks run in the draw; reset_context brings blending back.
        Callback(plain)
        Color(1, 0, 0, 1)
        Rectangle(pos=(260, 180), size=(40, 40))
        Callback(reset, reset_context=True)
        Color(0, 0, 1, 0.5)
        Rectangle(pos=(260, 180), size=(40, 40))
    scene.draw()

    assert pixel(50, 50) == (255, 0, 0, 255)                # scaled
    assert pixel(15, 15)[:3] == (0, 0, 0)
    assert pixel(110, 10) == (0, 255, 0, 255)               # matrix
    assert pixel(150, 10) == (0, 0, 255, 255)               # transform
    assert pixel(180, 10) == (255, 255, 255, 255)           # identity
    assert pixel(230, 130) == (255, 255, 0, 255)            # applied twice
    assert pixel(120, 70)[:3] == (0, 0, 0)
    assert pixel(10, 210) == (0, 255, 255, 255)             # changed
    assert pixel(40, 210) == (255, 0, 255, 255)             # popped
    assert near(pixel(280, 200), (128, 0, 127, 255), 2)     # blended
    assert 'plain' in calls and 'reset' in calls
