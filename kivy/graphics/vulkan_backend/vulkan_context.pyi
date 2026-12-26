'''
Vulkan context
==============

The Vulkan device Kivy's GL calls run on, and the surfaces they draw into.

The implementation is C++ (``kivy/lib/vkgl``), compiled into this extension.
No Vulkan library is linked: :func:`init` opens a Vulkan driver and
creates the instance and the device on it, once per process. A
:class:`VulkanSurface` is what OpenGL calls framebuffer 0: made on a window's
native handle (its ``CAMetalLayer`` on macOS and iOS) it presents to that
window, made without one it is an offscreen surface (what the tests use).

.. versionadded:: 3.0.0
'''

__all__ = ('init', 'shutdown', 'device_name', 'VulkanSurface')


def init() -> None:
    '''Create the Vulkan instance, device and GL context. Does nothing when
    called again.

    The environment variable ``KIVY_VULKAN_DRIVER`` names the Vulkan driver
    to draw with:

    * not set: the platform's own (MoltenVK on macOS and iOS);
    * ``swiftshader``: SwiftShader, Vulkan on the CPU, for a machine with no
      GPU (``tools/build_vulkan_dependencies.py --only swiftshader`` builds
      it);
    * anything else: the path of a Vulkan library.

    :raises: `RuntimeError` when the driver cannot be opened or has no
        usable device.
    '''


def shutdown() -> None:
    '''Destroy the device and everything made on it. Every
    :class:`VulkanSurface` is dead afterwards, and :func:`init` will not
    create a second device.
    '''


def device_name() -> str:
    '''The name of the device the driver draws with (the GPU's, or
    SwiftShader's), or an empty string before :func:`init`.'''


class VulkanSurface:
    '''Framebuffer 0: what Kivy draws a window's content into.

    :Parameters:
        `width`, `height`: int
            Size in pixels.
        `native_handle`: int, defaults to 0
            Address of what the platform makes a Vulkan surface on: the
            window's ``CAMetalLayer`` on macOS and iOS. Without one the
            surface is offscreen: :meth:`present` finishes the frame and
            shows nothing.

    The first surface created becomes the current one.
    '''

    def __init__(
        self, width: int, height: int, native_handle: int = ...,
    ) -> None: ...

    @property
    def size(self) -> tuple[int, int]:
        '''Size in pixels, as last set.'''

    @property
    def has_window(self) -> bool:
        '''True when the surface presents to a window.'''

    def make_current(self) -> None:
        '''Make this surface framebuffer 0 for the GL calls that follow.'''

    def resize(self, width: int, height: int) -> None:
        '''Change the size, in pixels. What was drawn is lost.'''

    def present(self) -> bool:
        '''End the frame: submit what was drawn and, with a window, show it.

        Returns False when there is a window and the frame could not be
        shown (it has no area, for instance).
        '''

    def set_vsync(self, vsync: bool) -> None:
        '''Whether :meth:`present` waits for the display. On by default.'''

    def capture_next_present(self) -> None:
        '''For tests: make the next :meth:`present` that shows a frame keep
        a copy of the image it hands to the display. :meth:`captured` gives
        it back.
        '''

    def captured(self) -> tuple[int, int, bytes] | None:
        '''What the last captured :meth:`present` handed to the display, as
        ``(width, height, pixels)``: `pixels` is 8-bit RGBA, the rows from
        the top of the display down. ``None`` when there is none: no
        window, nothing presented since :meth:`capture_next_present`, or a
        swapchain whose images cannot be read.
        '''

    def destroy(self) -> None:
        '''Free the surface. It cannot be used afterwards.'''
