"""
CGL/Vulkan: GL backend implementation on Vulkan.

The functions are Kivy's own (``kivy/lib/vkgl``): OpenGL ES 2 implemented on
Vulkan, living in :mod:`kivy.graphics.vulkan_backend.vulkan_context`.
"""


def is_backend_supported() -> bool: ...


def init_backend() -> None: ...
