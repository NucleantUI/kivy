#!/usr/bin/env python3
# Vulkan backend dependencies
# ===========================
#
# Fills ``$KIVY_DEPS_ROOT/dist`` with what the Vulkan backend (``USE_VULKAN``)
# is built against: the Vulkan and shaderc headers, a Vulkan library and
# shaderc. One script for every platform; what differs between them is in the
# ``PLATFORMS`` table below and nowhere else.
#
# Where the libraries come from
# -----------------------------
#
# They are built here, from the upstream sources in ``UPSTREAM``, under
# ``$KIVY_DEPS_ROOT/build`` (sources and build trees; ``--clean`` removes a
# library's tree once it is installed). Needs git, cmake and ninja, and on
# Apple's platforms Xcode.
#
# ``--nucleant`` is a shortcut for development and nothing may come to depend
# on it: it reuses libraries NucleantVulkan has already built from the same
# tags, in place of building them.
#
# ``--nucleant release``
#     the archives of NucleantVulkan's release: downloaded, checked against
#     the pinned sha256, kept in ``$KIVY_DEPS_ROOT/download``.
# ``--nucleant PATH``
#     a NucleantVulkan checkout (or the directory holding one), to try
#     libraries built locally.
#
# ::
#
#     python tools/build_vulkan_dependencies.py
#     python tools/build_vulkan_dependencies.py --only shaderc --arch x86_64
#     python tools/build_vulkan_dependencies.py --only swiftshader
#     python tools/build_vulkan_dependencies.py --platform ios
#     python tools/build_vulkan_dependencies.py --platform android \
#         --arch arm64-v8a
#     python tools/build_vulkan_dependencies.py --nucleant release
#     python tools/build_vulkan_dependencies.py --list
#
# ``KIVY_DEPS_ROOT`` (default ``./kivy-dependencies`` in the Kivy checkout) is
# read from the environment when ``--deps-root`` is not given.
#
# SwiftShader, Vulkan on the CPU, is what Kivy draws with where there is no
# GPU (``KIVY_VULKAN_DRIVER=swiftshader``): on a build machine, to run the
# tests. It is a long build and nothing else needs it, so it is only built
# when ``--only swiftshader`` asks for it.
#
# To add a platform or an architecture: add its row to ``PLATFORMS`` (and,
# for the shortcut, its archives to ``NUCLEANT_ARCHIVES``). ``setup.py``
# (``determine_vulkan_flags``) reads the same layout.

from __future__ import annotations

import argparse
import ast
import fnmatch
import hashlib
import os
import platform as host
import plistlib
import shutil
import stat
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

# -----------------------------------------------------------------------------
# What is installed

#: The upstream sources the libraries are built from: (repository, tag or
#: commit).
#: The NucleantVulkan libraries behind ``--nucleant`` were built from the
#: same tags.
UPSTREAM: dict[str, tuple[str, str]] = {
    'MoltenVK': ('https://github.com/KhronosGroup/MoltenVK', 'v1.3.0'),
    'shaderc': ('https://github.com/google/shaderc', 'v2024.3'),
    'Vulkan-Loader': (
        'https://github.com/KhronosGroup/Vulkan-Loader', 'v1.4.334'),
    'Vulkan-Headers': (
        'https://github.com/KhronosGroup/Vulkan-Headers', 'v1.4.334'),
    # It has no releases: the commit Skia m144 (build_skia_dependencies.py)
    # pins and tests against.
    'SwiftShader': (
        'https://swiftshader.googlesource.com/SwiftShader',
        '498a6f760dea6cdda0302406c49b8fbb09b9af92'),
}

#: Development shortcut (``--nucleant release``): the NucleantVulkan release
#: holding libraries already built from ``UPSTREAM``.
NUCLEANT_RELEASE_URL = (
    'https://github.com/NucleantUI/NucleantVulkan/releases/download/0.1.7/')

#: Its archives -> sha256. From ``releasedVulkan`` in NucleantVulkan's
#: ``Package.swift``, which its release workflow writes.
NUCLEANT_ARCHIVES: dict[str, str] = {
    'MoltenVK.xcframework.zip':
        '190a6954a509dd1d955e55c78eb9f382bf418f74901e4f0c1292204c4e39ddb5',
    'MoltenVK_lib.xcframework.zip':
        'b2438e61f014e20f1b41108ea6e9d8b22e32dc58b4c6c5e460de9104183144a3',
    'shaderc.xcframework.zip':
        '15510b802b756ffbaff6d337b7e4d95d3b4a9467ab46f68e62f269c3019e51b9',
    'shaderc-android-arm64-v8a.artifactbundle.zip':
        '6b512d52a42541fff8145a177fd14860f80a23f68ee89e35a67aa81b69326bdd',
    'shaderc-android-x86_64.artifactbundle.zip':
        '00e6d0b6799d30c8bd6be167ffb0702006f127ef91917438a3a28751339afce1',
    'shaderc-linux-aarch64.artifactbundle.zip':
        '0f46bd571a0081af799af6296bba516d44edac3afbf094104b00059c4d54ccd3',
    'shaderc-linux-x86_64.artifactbundle.zip':
        '9c4634069e74786727dae5948ecb953be0213f5f5ee6c5304aa5311364d61811',
    'shaderc-windows-x86_64.artifactbundle.zip':
        '6b06903bf0846021fd9de2eca99e4db3f1a86f2b3d595655feffb19a5050460e',
    'vulkan-loader-linux-aarch64.artifactbundle.zip':
        '0345ba5011154d12fc516f5caed5bff4ad9b5b167a55c67abb56fcbf65d36f26',
    'vulkan-loader-linux-x86_64.artifactbundle.zip':
        '213e965facabfc3f3b491400c0b94e18ad27073456cef89c3762a39bcfd51ef6',
    'vulkan-loader-windows-x86_64.artifactbundle.zip':
        '2998de541152fc98ff1881ad10894723c25b1caac3ea4d92ebc14a816223feaa',
}


@dataclass(frozen=True)
class Headers:
    # Headers that no library of the platform brings itself. They do not
    # depend on the platform and always come from upstream.

    #: Directories copied into ``dist/include``.
    directories: tuple[str, ...]
    #: Upstream source archive of the tag in ``UPSTREAM``.
    url: str
    sha256: str
    #: Where ``directories`` sit inside that archive.
    archive_root: str
    #: Files of ``archive_root`` itself, in place of whole directories: they
    #: go into the one directory named.
    files: tuple[str, ...] = ()


HEADERS: tuple[Headers, ...] = (
    Headers(
        directories=('vulkan', 'vk_video'),
        url='https://github.com/KhronosGroup/Vulkan-Headers/archive/refs/'
            'tags/v1.4.334.tar.gz',
        sha256='f6b858ed8ff5747a32e7840ba20c565c6477c5c1c171bfc25195ef1730b34'
               '9cc',
        archive_root='Vulkan-Headers-1.4.334/include'),
    Headers(
        directories=('shaderc',),
        url='https://github.com/google/shaderc/archive/refs/tags/'
            'v2024.3.tar.gz',
        sha256='d5c68b5de5d4c7859d9699054493e0a42a2a5eb21b425d63f7b7dd543db0d'
               '708',
        archive_root='shaderc-2024.3/libshaderc/include'),
    # The vk* functions as pointers, filled from whichever Vulkan library
    # is loaded when Kivy starts (kivy/lib/vkgl). Not newer than the Vulkan
    # headers above: it names every function of its own version.
    Headers(
        directories=('volk',),
        url='https://github.com/zeux/volk/archive/refs/tags/'
            'vulkan-sdk-1.4.328.1.tar.gz',
        sha256='8d6a4092d5de62d0c6290394cf81cf7a99e36875934b1b75d595e76d08fca'
               'dd1',
        archive_root='volk-vulkan-sdk-1.4.328.1',
        files=('volk.h', 'volk.c')),
)


@dataclass(frozen=True)
class XCFramework:
    # An Apple ``<name>.xcframework``.
    #
    # With ``binary``, the library of the slice for ``slice_platform`` is
    # copied to that path in ``dist``. Without, the whole xcframework goes to
    # ``dist/Frameworks``, where Kivy's iOS build takes its frameworks from.
    #
    # With ``headers``, the slice's own ``Headers`` fill that directory of
    # ``dist/include``, in place of the ones ``HEADERS`` lists under the same
    # name: a build of a library and its headers stay together.

    name: str
    binary: str = ''
    headers: str = ''
    slice_platform: str = 'macos'

    def describe(self) -> str:
        text = '{0}.xcframework -> Frameworks/{0}.xcframework'.format(
            self.name)
        if self.binary:
            text = '{}.xcframework ({} slice) -> {}'.format(
                self.name, self.slice_platform, self.binary)
        if self.headers:
            text += ', its headers -> include/' + self.headers
        return text


@dataclass(frozen=True)
class Bundle:
    # A ``<name>-<platform>-<arch>.artifactbundle``: ``lib/`` and, on
    # Windows, ``bin/``. Its ``lib`` goes to the platform's library directory
    # and its ``bin`` to ``dist/bin``.

    name: str
    #: Which files are this library's. A checkout keeps every library of a
    #: platform in one directory, so the bundle has to say which are its own.
    files: str

    def describe(self) -> str:
        return '{}-<platform>-<arch>.artifactbundle ({})'.format(
            self.name, self.files)


@dataclass(frozen=True)
class CMakeBuild:
    # A library built from ``UPSTREAM[source]`` with cmake and ninja.

    #: Shown, and what ``--only`` names.
    name: str
    source: str
    #: The ninja targets to build.
    targets: tuple[str, ...]
    #: ``-D`` options, on top of the platform's own.
    options: tuple[str, ...] = ()
    #: Paths of the source's ``DEPS`` file to fetch into it (the others are
    #: for its tests).
    deps: tuple[str, ...] = ()
    #: (pattern in the build tree, directory in ``dist``): what is copied.
    #: ``{lib}`` in the directory is the platform's library directory.
    outputs: tuple[tuple[str, str], ...] = ()
    #: (directory in the source tree, directory in ``dist/include``).
    headers: tuple[tuple[str, str], ...] = ()
    #: Built without being asked for. False: only when ``--only`` names it.
    default: bool = True
    #: Its cmake takes one architecture at a time: a universal macOS
    #: library is then built once for each and joined with lipo.
    one_arch: bool = False

    def describe(self) -> str:
        return '{} from {} {} (cmake: {}){}'.format(
            self.name, self.source, UPSTREAM[self.source][1][:12],
            ', '.join(self.targets),
            '' if self.default else ', only with --only ' + self.name)


@dataclass(frozen=True)
class MoltenVKBuild:
    # MoltenVK, built by its own scripts: ``fetchDependencies`` (which
    # builds what it depends on) and ``make``, both over Xcode.

    name: str
    #: What ``fetchDependencies`` and ``make`` are given.
    fetch_flags: tuple[str, ...]
    make_targets: tuple[str, ...]
    #: (path in MoltenVK's ``Package/Release``, path in ``dist``); a
    #: directory (an xcframework) is copied whole.
    outputs: tuple[tuple[str, str], ...]
    source: str = 'MoltenVK'

    def describe(self) -> str:
        return '{} from {} {} (make {})'.format(
            self.name, self.source, UPSTREAM[self.source][1],
            ' '.join(self.make_targets))


#: shaderc as one static archive (itself, glslang and SPIRV-Tools), for
#: Apple's platforms where it is linked into the extension.
SHADERC_OPTIONS: tuple[str, ...] = (
    'SHADERC_SKIP_TESTS=ON', 'SHADERC_SKIP_EXAMPLES=ON',
    'SHADERC_SKIP_COPYRIGHT_CHECK=ON', 'SHADERC_ENABLE_WERROR_COMPILE=OFF',
    'ENABLE_GLSLANG_BINARIES=OFF', 'SPIRV_SKIP_EXECUTABLES=ON',
    'SPIRV_WERROR=OFF',
)
SHADERC_DEPS: tuple[str, ...] = (
    'third_party/glslang', 'third_party/spirv-headers',
    'third_party/spirv-tools')
SHADERC_STATIC = CMakeBuild(
    name='shaderc', source='shaderc', targets=('shaderc_combined',),
    options=SHADERC_OPTIONS, deps=SHADERC_DEPS,
    outputs=(('libshaderc/libshaderc_combined.a', '{lib}'),),
    headers=(('libshaderc/include/shaderc', 'shaderc'),))
SHADERC_SHARED = CMakeBuild(
    name='shaderc', source='shaderc', targets=('shaderc_shared',),
    options=SHADERC_OPTIONS, deps=SHADERC_DEPS,
    outputs=(
        ('libshaderc/*shaderc_shared*.so*', '{lib}'),
        ('libshaderc/*shaderc_shared*.lib', '{lib}'),
        ('libshaderc/*shaderc_shared*.dll', 'bin')),
    headers=(('libshaderc/include/shaderc', 'shaderc'),))
VULKAN_LOADER = CMakeBuild(
    name='vulkan-loader', source='Vulkan-Loader', targets=('vulkan',),
    options=(
        'UPDATE_DEPS=ON', 'BUILD_TESTS=OFF', 'BUILD_WERROR=OFF'),
    outputs=(
        ('loader/libvulkan.so*', '{lib}'),
        ('loader/vulkan-1.lib', '{lib}'),
        ('loader/vulkan-1.dll', 'bin')))

#: Vulkan on the CPU. Its JIT is the LLVM in its own tree, which is what
#: makes the build long.
SWIFTSHADER = CMakeBuild(
    name='swiftshader', source='SwiftShader', targets=('vk_swiftshader',),
    options=(
        'SWIFTSHADER_BUILD_TESTS=OFF', 'SWIFTSHADER_BUILD_BENCHMARKS=OFF',
        'SWIFTSHADER_WARNINGS_AS_ERRORS=OFF', 'REACTOR_BACKEND=LLVM'),
    outputs=(
        ('libvk_swiftshader.dylib', '{lib}'),
        ('libvk_swiftshader.so', '{lib}'),
        ('vk_swiftshader.dll', 'bin')),
    default=False, one_arch=True)


@dataclass(frozen=True)
class Platform:
    libraries: tuple[XCFramework | Bundle, ...]
    #: How the same libraries are built from source, in order.
    builds: tuple[CMakeBuild | MoltenVKBuild, ...] = ()
    #: ``-D`` options every cmake build of the platform is given. ``{arch}``,
    #: ``{ndk}`` and ``{archs}`` (every architecture asked for, joined with
    #: ``;``) are replaced.
    cmake_options: tuple[str, ...] = ()
    #: The platform can only be built on these hosts.
    hosts: tuple[str, ...] = ('macos', 'linux', 'windows')
    #: What ``--arch`` accepts. Empty when one binary serves every
    #: architecture.
    archs: tuple[str, ...] = ()
    #: The one taken when ``--arch`` is not given, where it is not this
    #: machine's.
    default_arch: str = ''
    #: Library directory in ``dist``, as ``setup.py`` expects it for this
    #: platform. ``{arch}`` is replaced.
    lib_dir: str = 'lib'
    #: Where a NucleantVulkan checkout keeps this platform's bundles.
    #: ``{arch}`` is replaced. Empty: a checkout has none.
    checkout_dir: str = ''
    notes: str = ''


#: One row per platform. This is the only place platforms differ.
#: The oldest macOS the libraries run on: MoltenVK's own minimum.
MACOS_DEPLOYMENT_TARGET = '10.15'

PLATFORMS: dict[str, Platform] = {
    'macos': Platform(
        # One binary for both, unless --arch asks for one of them (a
        # quicker build to develop with).
        archs=('universal', 'x86_64', 'arm64'),
        default_arch='universal',
        hosts=('macos',),
        libraries=(
            # A bare dylib and not the framework: an extension module links
            # it by path. It exports the vk* symbols itself; Apple has no
            # Vulkan loader.
            XCFramework('MoltenVK_lib', binary='lib/libMoltenVK.dylib'),
            # A static archive inside a framework, under the name -l finds.
            XCFramework(
                'shaderc', binary='lib/libshaderc_combined.a',
                headers='shaderc'),
        ),
        builds=(
            MoltenVKBuild(
                name='moltenvk', fetch_flags=('--macos',),
                make_targets=('macos',),
                outputs=((
                    'MoltenVK/dynamic/dylib/macOS/libMoltenVK.dylib',
                    'lib/libMoltenVK.dylib'),)),
            SHADERC_STATIC,
            SWIFTSHADER,
        ),
        cmake_options=(
            'CMAKE_OSX_ARCHITECTURES={archs}',
            'CMAKE_OSX_DEPLOYMENT_TARGET=' + MACOS_DEPLOYMENT_TARGET,
        )),
    'ios': Platform(
        hosts=('macos',),
        libraries=(
            XCFramework('MoltenVK', slice_platform='ios'),
            XCFramework('shaderc', headers='shaderc', slice_platform='ios'),
        ),
        builds=(
            MoltenVKBuild(
                name='moltenvk', fetch_flags=('--ios', '--iossim'),
                make_targets=('ios', 'iossim'),
                outputs=((
                    'MoltenVK/static/MoltenVK.xcframework',
                    'Frameworks/MoltenVK.xcframework'),)),
            # shaderc for iOS is not built here yet: it takes a build per
            # slice and making the xcframework of them.
        ),
        notes='Device and simulator slices are both in the xcframeworks.'),
    'android': Platform(
        archs=('arm64-v8a', 'x86_64'),
        lib_dir='libs/{arch}',
        checkout_dir='Dependencies/android/{arch}',
        libraries=(
            Bundle('shaderc', files='*shaderc_shared*'),
        ),
        builds=(SHADERC_SHARED,),
        cmake_options=(
            'CMAKE_TOOLCHAIN_FILE={ndk}/build/cmake/android.toolchain.cmake',
            'ANDROID_ABI={arch}', 'ANDROID_PLATFORM=android-26',
            'ANDROID_STL=c++_static',
        ),
        notes='The Vulkan loader (libvulkan.so) is part of Android and of '
              'the NDK; nothing is fetched for it. Building needs '
              'ANDROID_NDK_HOME.'),
    'linux': Platform(
        archs=('x86_64', 'aarch64'),
        hosts=('linux',),
        libraries=(
            Bundle('vulkan-loader', files='*vulkan*'),
            Bundle('shaderc', files='*shaderc_shared*'),
        ),
        builds=(VULKAN_LOADER, SHADERC_SHARED, SWIFTSHADER),
        cmake_options=('CMAKE_POSITION_INDEPENDENT_CODE=ON',)),
    'windows': Platform(
        archs=('x86_64',),
        hosts=('windows',),
        checkout_dir='Dependencies/windows',
        libraries=(
            Bundle('vulkan-loader', files='*vulkan*'),
            Bundle('shaderc', files='*shaderc_shared*'),
        ),
        builds=(VULKAN_LOADER, SHADERC_SHARED, SWIFTSHADER),
        notes='Import libraries go to dist/lib, DLLs to dist/bin.'),
}

#: Room a build tree may take, in GiB: nothing is started with less free.
BUILD_NEEDS_GIB = 3


# -----------------------------------------------------------------------------
# Helpers

class DependencyError(Exception):
    pass


#: What starts each line printed; build_skia_dependencies.py, which shares
#: the helpers below, sets its own.
LOG_NAME = 'vulkan-deps'


def log(message: str) -> None:
    print('[{}] {}'.format(LOG_NAME, message), flush=True)


def host_platform() -> str | None:
    if sys.platform == 'darwin':
        return 'macos'
    if sys.platform == 'win32':
        return 'windows'
    if sys.platform.startswith('linux'):
        return 'linux'
    return None


def host_arch() -> str:
    machine = host.machine().lower()
    return {'amd64': 'x86_64', 'arm64': 'aarch64'}.get(machine, machine)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as fd:
        while chunk := fd.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, sha256: str, cache_dir: Path) -> Path:
    # Returns the path of ``url`` in ``cache_dir``, downloading it unless a
    # copy with the right checksum is already there.
    target = cache_dir / url.rsplit('/', 1)[1]
    if target.exists() and sha256_of(target) == sha256:
        return target

    cache_dir.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + '.part')
    log('downloading {}'.format(url))
    request = urllib.request.Request(
        url, headers={'User-Agent': 'kivy-build'})
    with urllib.request.urlopen(request) as response, \
            open(partial, 'wb') as fd:
        shutil.copyfileobj(response, fd)

    found = sha256_of(partial)
    if found != sha256:
        partial.unlink()
        raise DependencyError(
            'checksum mismatch for {}\n  expected {}\n  found    {}'.format(
                url, sha256, found))
    partial.replace(target)
    return target


def inside(root: str | Path, path: str | Path) -> Path:
    # ``path`` made absolute, refused if it leaves ``root``.
    root = os.path.abspath(root)
    path = os.path.normpath(os.path.join(root, path))
    if path != root and not path.startswith(root + os.sep):
        raise DependencyError('archive entry leaves its directory: ' + path)
    return Path(path)


def unpack_zip(archive: Path, sha256: str, cache_dir: Path) -> Path:
    # Unpacks ``archive`` beside itself and returns the directory.
    #
    # ``zipfile`` writes a symbolic link as a file holding the link's target.
    # A macOS framework is made of links (``Versions/Current``), so they are
    # recreated here.
    root = cache_dir / archive.name[:-len('.zip')]
    # Beside the directory, not in it: an xcframework is copied whole.
    marker = cache_dir / (root.name + '.unpacked')
    if marker.exists() and marker.read_text() == sha256:
        return root
    if root.exists():
        shutil.rmtree(root)

    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            target = inside(cache_dir, info.filename)
            mode = info.external_attr >> 16
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if stat.S_ISLNK(mode):
                link = zf.read(info).decode('utf-8')
                inside(cache_dir, target.parent / link)
                os.symlink(link, target)
                continue
            with zf.open(info) as src, open(target, 'wb') as dst:
                shutil.copyfileobj(src, dst)
            if mode & 0o111:
                target.chmod(0o755)

    if not root.is_dir():
        raise DependencyError(
            '{} does not hold {}'.format(archive.name, root.name))
    marker.write_text(sha256)
    return root


def copy_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    # Through links: frameworks reach their binary by one.
    shutil.copyfile(source, target)
    shutil.copymode(source, target)


def replace_tree(source: Path, target: Path) -> None:
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target, symlinks=True)


# -----------------------------------------------------------------------------
# Steps

@dataclass
class Job:
    platform_name: str
    platform: Platform
    arch: str             # '' on platforms without architectures
    dist: Path
    cache: Path
    checkout: Path | None  # None: NucleantVulkan's release archives
    copied: list[Path]
    build_root: Path | None = None   # sources and build trees
    only: tuple[str, ...] = ()  # names of the builds to make; empty: all
    clean: bool = False
    jobs: int = 0

    @property
    def lib_dir(self) -> Path:
        return self.dist / self.platform.lib_dir.format(arch=self.arch)

    def note(self, path: Path) -> None:
        self.copied.append(path)


def install_headers(job: Job, brought: set[str] | None = None) -> None:
    # ``brought``: the header directories that come another way. By
    # default, those the platform's prebuilt libraries carry.
    if brought is None:
        brought = {
            library.headers for library in job.platform.libraries
            if isinstance(library, XCFramework) and library.headers}

    for headers in HEADERS:
        directories = [
            name for name in headers.directories if name not in brought]
        if not directories:
            continue
        targets = [job.dist / 'include' / name for name in directories]

        archive = download(headers.url, headers.sha256, job.cache)
        for target in targets:
            if target.exists():
                shutil.rmtree(target)
        prefixes = tuple(
            '{}/{}/'.format(headers.archive_root, name)
            for name in directories)
        wanted = {
            '{}/{}'.format(headers.archive_root, name): name
            for name in headers.files}
        count = 0
        with tarfile.open(archive) as tar:
            for member in tar:
                if not member.isfile():
                    continue
                if member.name in wanted:
                    relative = '{}/{}'.format(
                        directories[0], wanted[member.name])
                elif not headers.files and \
                        member.name.startswith(prefixes):
                    relative = member.name[len(headers.archive_root) + 1:]
                else:
                    continue
                target = inside(job.dist / 'include', relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tar.extractfile(member)
                if src is None:
                    continue
                with src, open(target, 'wb') as dst:
                    shutil.copyfileobj(src, dst)
                count += 1
        if not count:
            raise DependencyError(
                '{} holds nothing under {}'.format(
                    archive.name, headers.archive_root))
        for target in targets:
            job.note(target)


def locate_xcframework(job: Job, library: XCFramework) -> Path:
    name = library.name + '.xcframework'
    if job.checkout is not None:
        root = job.checkout / 'Dependencies' / 'macos' / name
        if not root.is_dir():
            raise DependencyError('missing: {}'.format(root))
        return root
    archive_name = name + '.zip'
    sha256 = NUCLEANT_ARCHIVES[archive_name]
    archive = download(NUCLEANT_RELEASE_URL + archive_name, sha256, job.cache)
    return unpack_zip(archive, sha256, job.cache)


def install_xcframework(job: Job, library: XCFramework) -> None:
    root = locate_xcframework(job, library)

    # The slice by what Info.plist says, not by its directory's name.
    with open(root / 'Info.plist', 'rb') as fd:
        slices = plistlib.load(fd)['AvailableLibraries']
    for entry in slices:
        if entry.get('SupportedPlatform') == library.slice_platform \
                and 'SupportedPlatformVariant' not in entry:
            break
    else:
        raise DependencyError(
            '{} has no {} slice'.format(root.name, library.slice_platform))
    slice_root = root / entry['LibraryIdentifier']

    if library.binary:
        source = slice_root / entry['BinaryPath']
        if not source.exists():
            raise DependencyError('missing: {}'.format(source))
        target = job.dist / library.binary
        copy_file(source, target)
    else:
        target = job.dist / 'Frameworks' / root.name
        replace_tree(root, target)
    job.note(target)

    if library.headers:
        source = slice_root / entry['LibraryPath'] / 'Headers'
        if not source.is_dir():
            raise DependencyError('missing: {}'.format(source))
        target = job.dist / 'include' / library.headers
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Files, not links: Headers is a link inside a macOS framework.
        shutil.copytree(source, target)
        job.note(target)


def locate_bundle(job: Job, library: Bundle) -> Path:
    if job.checkout is not None:
        if not job.platform.checkout_dir:
            raise DependencyError(
                'a NucleantVulkan checkout holds no prebuilt {} libraries; '
                'use --nucleant release'.format(job.platform_name))
        root = job.checkout / job.platform.checkout_dir.format(arch=job.arch)
        if not root.is_dir():
            raise DependencyError('missing: {}'.format(root))
        return root
    archive_name = '{}-{}-{}.artifactbundle.zip'.format(
        library.name, job.platform_name, job.arch)
    sha256 = NUCLEANT_ARCHIVES.get(archive_name)
    if sha256 is None:
        raise DependencyError(
            'no archive {} (add it to NUCLEANT_ARCHIVES)'.format(
                archive_name))
    archive = download(NUCLEANT_RELEASE_URL + archive_name, sha256, job.cache)
    return unpack_zip(archive, sha256, job.cache)


def install_bundle(job: Job, library: Bundle) -> None:
    root = locate_bundle(job, library)
    lib_dir = job.dist / job.platform.lib_dir.format(arch=job.arch)
    count = 0
    for sub, target_dir in (('lib', lib_dir), ('bin', job.dist / 'bin')):
        if not (root / sub).is_dir():
            continue
        for source in sorted((root / sub).iterdir()):
            if source.is_dir() or \
                    not fnmatch.fnmatch(source.name, library.files):
                continue
            target = target_dir / source.name
            copy_file(source, target)
            job.note(target)
            count += 1
    if not count:
        raise DependencyError(
            'nothing matching {} in {}'.format(library.files, root))


def install(job: Job) -> None:
    install_headers(job)
    for library in job.platform.libraries:
        if isinstance(library, XCFramework):
            install_xcframework(job, library)
        else:
            install_bundle(job, library)


# -----------------------------------------------------------------------------
# Building from source

def run(command: Sequence[str | Path], cwd: Path, log_path: Path,
        env: Mapping[str, str] | None = None) -> None:
    # Runs ``command``, its output into ``log_path``; the end of it is shown
    # when the command fails.
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log('  $ {}'.format(' '.join(str(part) for part in command)))
    with open(log_path, 'ab') as fd:
        fd.write('\n$ {}\n'.format(
            ' '.join(str(part) for part in command)).encode())
        fd.flush()
        try:
            result = subprocess.run(
                [str(part) for part in command], cwd=str(cwd), env=env,
                stdout=fd, stderr=subprocess.STDOUT)
        except FileNotFoundError:
            raise DependencyError(
                '{} is needed and was not found'.format(command[0]))
    if result.returncode != 0:
        with open(log_path, 'rb') as fd:
            tail = fd.read().decode('utf-8', 'replace').splitlines()[-40:]
        raise DependencyError(
            '{} failed ({}). The end of {}:\n{}'.format(
                command[0], result.returncode, log_path, '\n'.join(tail)))


def need_room(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(path).free / (1 << 30)
    if free < BUILD_NEEDS_GIB:
        raise DependencyError(
            'only {:.1f} GiB free in {}: a build tree may take {} GiB'.format(
                free, path, BUILD_NEEDS_GIB))


def fetch_source(url: str, ref: str, target: Path, log_path: Path) -> None:
    # ``url`` at ``ref`` (a tag or a commit) in ``target``, without history.
    marker = target / '.kivy-fetched'
    wanted = '{}@{}'.format(url, ref)
    if marker.exists() and marker.read_text() == wanted:
        return
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    log('fetching {} {}'.format(url, ref))
    run(['git', 'init', '-q'], target, log_path)
    run(['git', 'remote', 'add', 'origin', url], target, log_path)
    run(['git', 'fetch', '-q', '--depth', '1', 'origin', ref], target,
        log_path)
    run(['git', 'checkout', '-q', 'FETCH_HEAD'], target, log_path)
    marker.write_text(wanted)


def read_deps(path: Path) -> dict[str, tuple[str, str]]:
    # {path: (url, revision)} of a ``DEPS`` file: Python syntax, a ``vars``
    # dict and a ``deps`` dict whose values join strings and ``Var('name')``.
    # Read, not run.
    tree = ast.parse(path.read_text())
    tables: dict[str, ast.expr] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name):
            tables[node.targets[0].id] = node.value
    variables = ast.literal_eval(tables['vars']) if 'vars' in tables else {}

    def value(node: ast.expr | None) -> str:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return value(node.left) + value(node.right)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == 'Var' and len(node.args) == 1:
            return str(variables[value(node.args[0])])
        raise DependencyError('{}: not understood'.format(path))

    found: dict[str, tuple[str, str]] = {}
    if 'deps' in tables and isinstance(tables['deps'], ast.Dict):
        for key, node in zip(tables['deps'].keys, tables['deps'].values):
            try:
                url, _, revision = value(node).rpartition('@')
            except DependencyError:
                continue    # a dependency in another form: not one of ours
            found[value(key)] = (url, revision)
    return found


def copy_outputs(
        job: Job, root: Path, outputs: Sequence[tuple[str, str]]) -> int:
    count = 0
    for pattern, directory in outputs:
        directory = directory.format(
            lib=job.platform.lib_dir.format(arch=job.arch))
        for source in sorted(root.glob(pattern)):
            target = job.dist / directory / source.name
            if source.is_dir():
                replace_tree(source, target)
            elif source.is_symlink():
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.is_symlink() or target.exists():
                    target.unlink()
                os.symlink(os.readlink(source), target)
            else:
                copy_file(source, target)
            job.note(target)
            count += 1
    return count


def cmake_archs(job: Job) -> str:
    if job.arch == 'universal':
        return 'x86_64;arm64'
    return job.arch


def build_cmake(job: Job, build: CMakeBuild) -> None:
    url, ref = UPSTREAM[build.source]
    root = job.build_root / build.source
    source = root / 'src'
    log_path = root / 'build.log'
    need_room(root)

    fetch_source(url, ref, source, log_path)
    if build.deps:
        pinned = read_deps(source / 'DEPS')
        for path in build.deps:
            if path not in pinned:
                raise DependencyError(
                    '{} is not in the DEPS of {} {}'.format(
                        path, build.source, ref))
            fetch_source(
                pinned[path][0], pinned[path][1], source / path, log_path)

    if '{ndk}' in ''.join(job.platform.cmake_options) \
            and not os.environ.get('ANDROID_NDK_HOME'):
        raise DependencyError('ANDROID_NDK_HOME is not set')

    # One tree for every architecture asked for, unless the build's cmake
    # takes them one at a time.
    archs = [cmake_archs(job)]
    if build.one_arch:
        archs = archs[0].split(';')
    trees: list[Path] = []
    for arch in archs:
        tree = root / 'build-{}-{}'.format(
            job.platform_name, arch.replace(';', '-') or 'all')
        replaced = {
            'arch': job.arch, 'archs': arch,
            'ndk': os.environ.get('ANDROID_NDK_HOME', '')}
        options = ['CMAKE_BUILD_TYPE=Release',
                   # Some of these projects still ask for a cmake older than
                   # the oldest the current one plays.
                   'CMAKE_POLICY_VERSION_MINIMUM=3.5']
        options += [option.format(**replaced)
                    for option in job.platform.cmake_options]
        options += list(build.options)

        log('building {} ({})'.format(build.name, tree))
        run(['cmake', '-S', source, '-B', tree, '-G', 'Ninja']
            + ['-D' + option for option in options], root, log_path)
        command = ['cmake', '--build', tree, '--target', *build.targets]
        if job.jobs:
            command += ['--parallel', str(job.jobs)]
        run(command, root, log_path)
        trees.append(tree)

    first = len(job.copied)
    if not copy_outputs(job, trees[0], build.outputs):
        raise DependencyError(
            '{} built nothing of {}'.format(
                build.name, ', '.join(o[0] for o in build.outputs)))
    if len(trees) > 1:
        # What was copied is the first architecture's: each file is
        # replaced by all of them in one.
        installed = {target.name: target for target in job.copied[first:]}
        for pattern, _ in build.outputs:
            for found in sorted(trees[0].glob(pattern)):
                relative = found.relative_to(trees[0])
                run(['lipo', '-create',
                     *[tree / relative for tree in trees],
                     '-output', installed[found.name]], root, log_path)
    for directory, name in build.headers:
        target = job.dist / 'include' / name
        replace_tree(source / directory, target)
        job.note(target)
    if job.clean:
        for tree in trees:
            shutil.rmtree(tree)


def build_moltenvk(job: Job, build: MoltenVKBuild) -> None:
    url, ref = UPSTREAM[build.source]
    root = job.build_root / build.source
    source = root / 'src'
    log_path = root / 'build.log'
    need_room(root)

    fetch_source(url, ref, source, log_path)
    log('building {} ({}); this one takes a while'.format(
        build.name, source))
    # Its own script: fetches what MoltenVK depends on, at the commits it
    # pins, and builds them.
    run(['./fetchDependencies', *build.fetch_flags], source, log_path)
    run(['make', *build.make_targets], source, log_path)

    package = source / 'Package' / 'Release'
    for path, destination in build.outputs:
        found = package / path
        if not found.exists():
            raise DependencyError('{} did not build {}'.format(
                build.name, found))
        target = job.dist / destination
        if found.is_dir():
            replace_tree(found, target)
        else:
            copy_file(found, target)
        job.note(target)
    if job.clean:
        for name in ('External', 'Package', 'build'):
            if (source / name).exists():
                shutil.rmtree(source / name)
        (source / '.kivy-fetched').unlink()


def build_from_source(job: Job) -> None:
    builds = [build for build in job.platform.builds
              if build.name in job.only
              or (not job.only and getattr(build, 'default', True))]
    unknown = set(job.only) - {build.name for build in job.platform.builds}
    if unknown:
        raise DependencyError(
            '{} has no build named {} (it has: {})'.format(
                job.platform_name, ', '.join(sorted(unknown)),
                ', '.join(build.name for build in job.platform.builds)))
    if not job.platform.builds:
        raise DependencyError(
            'no build is written for {} yet'.format(job.platform_name))
    if host_platform() not in job.platform.hosts:
        raise DependencyError(
            '{} libraries are built on {}, not on {}'.format(
                job.platform_name, ' or '.join(job.platform.hosts),
                host_platform()))

    # Headers of what is built come from its source; the others from the
    # upstream archives.
    brought = {name for build in job.platform.builds
               if isinstance(build, CMakeBuild)
               for _, name in build.headers}
    install_headers(job, brought)
    for build in builds:
        if isinstance(build, MoltenVKBuild):
            build_moltenvk(job, build)
        else:
            build_cmake(job, build)


# -----------------------------------------------------------------------------
# Command line

def print_platforms() -> None:
    for name, platform in PLATFORMS.items():
        archs = ', '.join(platform.archs) or 'universal'
        print('{} ({})'.format(name, archs))
        for build in platform.builds:
            print('    builds ' + build.describe())
        for library in platform.libraries:
            print('    --nucleant: ' + library.describe())
        if any(isinstance(lib, Bundle) for lib in platform.libraries):
            print('    libraries in dist/' + platform.lib_dir)
        if platform.notes:
            print('    ' + platform.notes)
    print('headers, every platform, unless a library brings its own:')
    for headers in HEADERS:
        print('    {} from {}'.format(
            ', '.join(headers.directories), headers.url))
    print('upstream sources:')
    for name, (repository, tag) in UPSTREAM.items():
        print('    {} {} ({})'.format(name, tag, repository))
    print('a build marked "only with --only" is left out unless asked for')


def resolve_archs(
        platform_name: str, platform: Platform,
        asked: Sequence[str]) -> list[str]:
    if not platform.archs:
        if asked:
            raise DependencyError(
                '{} has no --arch: its binaries are universal'.format(
                    platform_name))
        return ['']
    if asked:
        for arch in asked:
            if arch not in platform.archs:
                raise DependencyError(
                    'unknown {} architecture {} (known: {})'.format(
                        platform_name, arch, ', '.join(platform.archs)))
        if len(set(asked)) > 1 and '{arch}' not in platform.lib_dir:
            raise DependencyError(
                '{} libraries of every architecture share dist/{}: one '
                '--arch per --deps-root'.format(
                    platform_name, platform.lib_dir))
        return list(dict.fromkeys(asked))
    if platform.default_arch:
        return [platform.default_arch]
    if len(platform.archs) == 1:
        return list(platform.archs)
    if platform_name == host_platform():
        if host_arch() not in platform.archs:
            raise DependencyError(
                'no {} libraries for {} (there are: {})'.format(
                    platform_name, host_arch(), ', '.join(platform.archs)))
        return [host_arch()]
    if '{arch}' in platform.lib_dir:
        # Each architecture has its own directory: take them all.
        return list(platform.archs)
    raise DependencyError(
        '{} libraries of every architecture share dist/{}: pick one with '
        '--arch ({})'.format(
            platform_name, platform.lib_dir, ', '.join(platform.archs)))


def main(argv: Sequence[str] | None = None) -> int:
    kivy_root = Path(__file__).resolve().parent.parent

    parser = argparse.ArgumentParser(
        description='Build what the Kivy Vulkan backend is built against.')
    parser.add_argument(
        '--platform', choices=sorted(PLATFORMS),
        help='target platform (default: this machine\'s)')
    parser.add_argument(
        '--arch', action='append', default=[],
        help='target architecture, may be repeated (default: universal on '
             'macOS; elsewhere this machine\'s, or every one when each has '
             'its own directory)')
    parser.add_argument(
        '--deps-root', default=os.environ.get('KIVY_DEPS_ROOT'),
        help='where dist/ is made (default: $KIVY_DEPS_ROOT, else '
             'kivy-dependencies in the Kivy checkout)')
    parser.add_argument(
        '--nucleant', metavar='release|PATH',
        help='development shortcut: reuse the libraries NucleantVulkan '
             'built, from its release ("release") or from a checkout (PATH)')
    parser.add_argument(
        '--only', action='append', default=[], metavar='NAME',
        help='build this library only, may be repeated (see --list)')
    parser.add_argument(
        '--clean', action='store_true',
        help='remove each library\'s build tree once it is installed')
    parser.add_argument(
        '--jobs', type=int, default=0,
        help='how many compilers at once (default: the build tool\'s)')
    parser.add_argument(
        '--list', action='store_true',
        help='print what each platform takes, and exit')
    args = parser.parse_args(argv)

    if args.list:
        print_platforms()
        return 0

    try:
        platform_name = args.platform or host_platform()
        if platform_name is None:
            raise DependencyError(
                'cannot tell this machine\'s platform, pass --platform')
        platform = PLATFORMS[platform_name]

        checkout = None
        if args.nucleant and args.nucleant != 'release':
            checkout = Path(args.nucleant).expanduser().resolve()
            if (checkout / 'NucleantVulkan').is_dir():
                checkout = checkout / 'NucleantVulkan'
            if not (checkout / 'Dependencies').is_dir():
                raise DependencyError(
                    'not a NucleantVulkan checkout: {}'.format(checkout))

        deps_root = Path(
            args.deps_root or kivy_root / 'kivy-dependencies'
        ).expanduser().resolve()

        for arch in resolve_archs(platform_name, platform, args.arch):
            job = Job(
                platform_name=platform_name, platform=platform, arch=arch,
                dist=deps_root / 'dist', cache=deps_root / 'download',
                checkout=checkout, copied=[],
                build_root=deps_root / 'build', only=tuple(args.only),
                clean=args.clean, jobs=args.jobs)
            if args.nucleant:
                log('{}{}, libraries from {}'.format(
                    platform_name, ' ' + arch if arch else '',
                    checkout or NUCLEANT_RELEASE_URL))
                install(job)
            else:
                log('{}{}, libraries built from source in {}'.format(
                    platform_name, ' ' + arch if arch else '',
                    job.build_root))
                build_from_source(job)
            for path in job.copied:
                log('  ' + str(path.relative_to(deps_root)))
    except DependencyError as error:
        print('error: {}'.format(error), file=sys.stderr)
        return 1

    log('done. Build Kivy with KIVY_DEPS_ROOT={}'.format(deps_root))
    if platform.notes:
        log(platform.notes)
    return 0


if __name__ == '__main__':
    sys.exit(main())
