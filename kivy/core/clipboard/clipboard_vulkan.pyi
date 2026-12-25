'''
Clipboard Vulkan: the system's clipboard through the native code of the
Vulkan window (:mod:`kivy.core.window.window_vulkan`), for a Kivy built
without SDL.

It needs no window: it also works beside the headless one.

.. versionadded:: 3.0.0
'''

__all__ = ('ClipboardVulkan',)
from kivy.core.clipboard import ClipboardBase
from kivy.core.window._window_vulkan import clipboard_get_text, clipboard_has_text, clipboard_set_text

class ClipboardVulkan(ClipboardBase):
    def get(self, mimetype=...): ...

    def put(self, data=..., mimetype=...): ...

    def get_types(self): ...
