#!/usr/bin/env python3
# Skia for the Vulkan backend
# ===========================
#
# Builds Skia from the upstream source (``SKIA``) and fills
# ``$KIVY_DEPS_ROOT/dist`` with what ``USE_SKIA`` is built against:
#
# ``dist/<lib>/libskia.a``
#     Skia and the libraries it brings (FreeType, libpng, libjpeg-turbo,
#     libwebp, zlib, wuffs), in one static library.
# ``dist/<lib>/libskia.defines``
#     the defines it was built with, one a line. What includes Skia's
#     headers has to be compiled with the same: its classes are laid out by
#     them. ``setup.py`` reads this file.
# ``dist/include/skia``
#     its headers, laid out as in Skia's own tree (``include/core/...``).
#
# One script for every platform; what differs between them is in the
# ``PLATFORMS`` table below and nowhere else.
#
# What is built: Ganesh on Vulkan and no other GPU backend; FreeType, and
# the system's fonts on Apple; the png, jpeg, webp, gif, bmp, ico and wbmp
# decoders; the png, jpeg and webp encoders. No text shaping, SVG or PDF.
#
# Sources and build trees are under ``$KIVY_DEPS_ROOT/build/skia``. Only the
# third-party sources this configuration compiles are fetched
# (``SKIA_DEPS``), at the commits Skia's ``DEPS`` pins: Skia's own
# ``tools/git-sync-deps`` takes all of them, several GiB.
#
# Needs git and ninja, and on Apple's platforms Xcode. ``gn`` is fetched by
# Skia's own ``bin/fetch-gn``.
#
# ::
#
#     python tools/build_skia_dependencies.py
#     python tools/build_skia_dependencies.py --arch x86_64
#     python tools/build_skia_dependencies.py --platform android
#     python tools/build_skia_dependencies.py --list
#
# ``KIVY_DEPS_ROOT`` (default ``./kivy-dependencies`` in the Kivy checkout) is
# read from the environment when ``--deps-root`` is not given.

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_vulkan_dependencies as common  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Sequence

common.LOG_NAME = 'skia-deps'
log = common.log
host_platform = common.host_platform
DependencyError = common.DependencyError

# -----------------------------------------------------------------------------
# What is built

#: Upstream Skia: (repository, commit). The commit is on ``chrome/m144``.
SKIA: tuple[str, str] = (
    'https://skia.googlesource.com/skia.git',
    '2708a1b1540e59b8e3407405b0c991a5c7b69523')

#: The paths of Skia's ``DEPS`` this configuration compiles.
SKIA_DEPS: tuple[str, ...] = (
    'third_party/externals/freetype',
    'third_party/externals/libjpeg-turbo',
    'third_party/externals/libpng',
    'third_party/externals/libwebp',
    'third_party/externals/vulkan-headers',
    'third_party/externals/vulkanmemoryallocator',
    'third_party/externals/wuffs',
    'third_party/externals/zlib',
)

#: gn arguments of every platform.
GN_ARGS: tuple[str, ...] = (
    'is_official_build=true',
    'is_debug=false',

    # GPU: Ganesh on Vulkan and nothing else. No Vulkan library is linked:
    # Skia is handed the device's functions when a context is made.
    'skia_enable_ganesh=true',
    'skia_enable_graphite=false',
    'skia_use_vulkan=true',
    'skia_use_gl=false',
    'skia_use_metal=false',
    'skia_use_dawn=false',
    'skia_use_angle=false',

    # Fonts: FreeType, and a font manager that loads the files it is given.
    'skia_use_freetype=true',
    'skia_use_system_freetype2=false',
    'skia_enable_fontmgr_custom_empty=true',

    # Codecs. An official build takes the system's libraries unless told
    # otherwise; Skia's own copies keep the library whole.
    'skia_use_zlib=true',
    'skia_use_system_zlib=false',
    'skia_use_libpng_decode=true',
    'skia_use_libpng_encode=true',
    'skia_use_system_libpng=false',
    'skia_use_libjpeg_turbo_decode=true',
    'skia_use_libjpeg_turbo_encode=true',
    'skia_use_system_libjpeg_turbo=false',
    'skia_use_libwebp_decode=true',
    'skia_use_libwebp_encode=true',
    'skia_use_system_libwebp=false',
    'skia_use_wuffs=true',

    # Not built: shaping, SVG, PDF, raw photos, tracing and Skia's tools.
    'skia_use_harfbuzz=false',
    'skia_use_icu=false',
    'skia_enable_svg=false',
    'skia_use_expat=false',
    'skia_enable_pdf=false',
    'skia_enable_skottie=false',
    'skia_use_piex=false',
    'skia_use_dng_sdk=false',
    'skia_use_lua=false',
    'skia_use_perfetto=false',
    'skia_use_xps=false',
    'skia_enable_tools=false',
)

#: Skia is built without RTTI unless asked; the extension that links it is
#: built with, and a class of ours deriving from one of Skia's would not link.
RTTI = 'extra_cflags_cc=["-frtti"]'

#: A define of the library's own build, not for what uses it.
PRIVATE_DEFINES: tuple[str, ...] = ('SKIA_IMPLEMENTATION=1',)

#: Where the headers are in Skia's tree. ``include`` reaches into skcms.
HEADER_DIRECTORIES: tuple[str, ...] = ('include', 'modules/skcms')


@dataclass(frozen=True)
class Platform:
    #: gn's ``target_os``.
    target_os: str
    #: What ``--arch`` accepts -> gn's ``target_cpu``.
    cpus: dict[str, str]
    #: gn arguments on top of ``GN_ARGS``. ``{ndk}`` is replaced.
    gn_args: tuple[str, ...] = ()
    #: The platform can only be built on these hosts.
    hosts: tuple[str, ...] = ('macos', 'linux', 'windows')
    #: An ``--arch`` that means every one of ``cpus`` joined in one library
    #: (``lipo``). Empty: the platform has no such thing.
    joined: str = ''
    #: Library directory in ``dist``, as ``setup.py`` expects it for this
    #: platform. ``{arch}`` is replaced.
    lib_dir: str = 'lib'
    library: str = 'libskia.a'
    notes: str = ''


#: One row per platform. This is the only place platforms differ.
PLATFORMS: dict[str, Platform] = {
    'macos': Platform(
        target_os='mac',
        cpus={'x86_64': 'x64', 'arm64': 'arm64'},
        joined='universal',
        hosts=('macos',),
        gn_args=(RTTI,),
        notes='Runs on macOS 11 and later: Skia sets that itself.'),
    'linux': Platform(
        target_os='linux',
        cpus={'x86_64': 'x64', 'aarch64': 'arm64'},
        hosts=('linux',),
        gn_args=(
            RTTI,
            # Fonts come from the files Kivy names, not from the system's
            # configuration.
            'skia_use_fontconfig=false',
            'skia_use_x11=false',
        )),
    'windows': Platform(
        target_os='win',
        cpus={'x86_64': 'x64'},
        hosts=('windows',),
        library='skia.lib',
        gn_args=(
            # The DLL C runtime, as Python's extensions use; RTTI and
            # exceptions as MSVC spells them.
            'extra_cflags=["/MD"]',
            'extra_cflags_cc=["/GR", "/EHsc"]',
        )),
    'android': Platform(
        target_os='android',
        cpus={'arm64-v8a': 'arm64', 'x86_64': 'x64'},
        lib_dir='libs/{arch}',
        gn_args=(
            RTTI,
            'ndk="{ndk}"',
            'ndk_api=26',
        ),
        notes='Building needs ANDROID_NDK_HOME.'),
    # iOS: not written yet. It takes a build per slice (device, simulator)
    # and making an xcframework of them.
}


# -----------------------------------------------------------------------------
# Steps

@dataclass
class Job:
    platform_name: str
    platform: Platform
    #: The name the library is installed under ('' , an arch, or the
    #: platform's ``joined``) and the architectures built for it.
    arch: str
    cpus: tuple[str, ...]
    dist: Path
    build_root: Path
    clean: bool = False
    jobs: int = 0
    copied: list[Path] = field(default_factory=list)

    @property
    def lib_dir(self) -> Path:
        return self.dist / self.platform.lib_dir.format(arch=self.arch)


def fetch(source: Path, log_path: Path) -> Path:
    url, ref = SKIA
    common.fetch_source(url, ref, source, log_path)
    pinned = common.read_deps(source / 'DEPS')
    for path in SKIA_DEPS:
        if path not in pinned:
            raise DependencyError(
                '{} is not in the DEPS of Skia {}'.format(path, ref))
        common.fetch_source(
            pinned[path][0], pinned[path][1], source / path, log_path)

    gn = source / 'bin' / ('gn.exe' if sys.platform == 'win32' else 'gn')
    if not gn.exists():
        # Skia's own script: the gn its build files are written for.
        common.run([sys.executable, 'bin/fetch-gn'], source, log_path)
    return gn


def gn_arguments(job: Job, cpu: str) -> list[str]:
    ndk = os.environ.get('ANDROID_NDK_HOME', '')
    if '{ndk}' in ''.join(job.platform.gn_args) and not ndk:
        raise DependencyError('ANDROID_NDK_HOME is not set')
    args = list(GN_ARGS)
    args += [arg.format(ndk=ndk) if '{ndk}' in arg else arg
             for arg in job.platform.gn_args]
    args += ['target_os="{}"'.format(job.platform.target_os),
             'target_cpu="{}"'.format(job.platform.cpus[cpu])]
    return args


def read_defines(gn: Path, source: Path, tree: Path) -> list[str]:
    # The defines the library's own sources are compiled with, without the
    # one that says "this is Skia itself".
    result = subprocess.run(
        [str(gn), 'desc', str(tree), '//:skia', 'defines'],
        cwd=str(source), capture_output=True, text=True)
    if result.returncode != 0:
        raise DependencyError(
            'gn desc failed:\n' + result.stdout + result.stderr)
    return [line.strip() for line in result.stdout.splitlines()
            if line.strip() and line.strip() not in PRIVATE_DEFINES]


def build_one(
        job: Job, gn: Path, source: Path, cpu: str,
        log_path: Path) -> tuple[Path, list[str], Path]:
    # Returns (the library, its defines, the build tree) of one architecture.
    tree = source / 'out' / '{}-{}'.format(job.platform_name, cpu)
    log('building Skia for {} {} ({})'.format(job.platform_name, cpu, tree))
    common.run(
        [gn, 'gen', tree, '--args=' + ' '.join(gn_arguments(job, cpu))],
        source, log_path)
    command = ['ninja', '-C', tree, 'skia']
    if job.jobs:
        command += ['-j', str(job.jobs)]
    common.run(command, source, log_path)

    library = tree / job.platform.library
    if not library.exists():
        raise DependencyError('the build left no {}'.format(library))
    return library, read_defines(gn, source, tree), tree


def install_headers(job: Job, source: Path) -> None:
    root = job.dist / 'include' / 'skia'
    if root.exists():
        shutil.rmtree(root)

    def not_headers(directory: str, names: list[str]) -> list[str]:
        return [name for name in names
                if not os.path.isdir(os.path.join(directory, name))
                and not name.endswith('.h')]

    for directory in HEADER_DIRECTORIES:
        shutil.copytree(
            source / directory, root / directory, ignore=not_headers)
    job.copied.append(root)


def build(job: Job) -> None:
    if host_platform() not in job.platform.hosts:
        raise DependencyError(
            'Skia for {} is built on {}, not on {}'.format(
                job.platform_name, ' or '.join(job.platform.hosts),
                host_platform()))
    root = job.build_root / 'skia'
    source = root / 'src'
    log_path = root / 'build.log'
    common.need_room(root)

    gn = fetch(source, log_path)
    built = [build_one(job, gn, source, cpu, log_path) for cpu in job.cpus]

    target = job.lib_dir / job.platform.library
    target.parent.mkdir(parents=True, exist_ok=True)
    if len(built) == 1:
        common.copy_file(built[0][0], target)
    else:
        common.run(
            ['lipo', '-create', *[library for library, _, _ in built],
             '-output', target], root, log_path)
    job.copied.append(target)

    # Joined architectures: what holds for all of them. They differ only in
    # defines about the processor, which no header reads.
    defines = [define for define in built[0][1]
               if all(define in other for _, other, _ in built)]
    defines_path = target.with_suffix('.defines')
    defines_path.write_text('\n'.join(defines) + '\n')
    job.copied.append(defines_path)

    install_headers(job, source)
    if job.clean:
        for _, _, tree in built:
            shutil.rmtree(tree)


# -----------------------------------------------------------------------------
# Command line

def print_platforms() -> None:
    url, ref = SKIA
    print('Skia {} ({})'.format(ref, url))
    for name, platform in PLATFORMS.items():
        archs = list(platform.cpus)
        if platform.joined:
            archs.insert(0, platform.joined)
        print('{} ({})'.format(name, ', '.join(archs)))
        print('    dist/{}/{}'.format(platform.lib_dir, platform.library))
        if platform.notes:
            print('    ' + platform.notes)
    print('third-party sources fetched into it:')
    for path in SKIA_DEPS:
        print('    ' + path)


def resolve_archs(
        platform_name: str, platform: Platform,
        asked: Sequence[str]) -> list[tuple[str, tuple[str, ...]]]:
    # [(name installed under, architectures built for it)]
    def one(arch: str) -> tuple[str, tuple[str, ...]]:
        if arch == platform.joined and arch:
            return arch, tuple(platform.cpus)
        if arch not in platform.cpus:
            known = list(platform.cpus)
            if platform.joined:
                known.insert(0, platform.joined)
            raise DependencyError(
                'unknown {} architecture {} (known: {})'.format(
                    platform_name, arch, ', '.join(known)))
        return arch, (arch,)

    if asked:
        asked = list(dict.fromkeys(asked))
        if len(asked) > 1 and '{arch}' not in platform.lib_dir:
            raise DependencyError(
                '{} libraries of every architecture share dist/{}: one '
                '--arch per --deps-root{}'.format(
                    platform_name, platform.lib_dir,
                    ' (or --arch {})'.format(platform.joined)
                    if platform.joined else ''))
        return [one(arch) for arch in asked]
    if platform.joined:
        return [one(platform.joined)]
    if '{arch}' in platform.lib_dir:
        # Each architecture has its own directory: take them all.
        return [one(arch) for arch in platform.cpus]
    if len(platform.cpus) == 1:
        return [one(next(iter(platform.cpus)))]
    return [one(common.host_arch())]


def main(argv: Sequence[str] | None = None) -> int:
    kivy_root = Path(__file__).resolve().parent.parent

    parser = argparse.ArgumentParser(
        description='Build Skia for the Kivy Vulkan backend.')
    parser.add_argument(
        '--platform', choices=sorted(PLATFORMS),
        help='target platform (default: this machine\'s)')
    parser.add_argument(
        '--arch', action='append', default=[],
        help='target architecture, may be repeated where each has its own '
             'directory (default: universal on macOS; elsewhere this '
             'machine\'s, or every one)')
    parser.add_argument(
        '--deps-root', default=os.environ.get('KIVY_DEPS_ROOT'),
        help='where dist/ is made (default: $KIVY_DEPS_ROOT, else '
             'kivy-dependencies in the Kivy checkout)')
    parser.add_argument(
        '--clean', action='store_true',
        help='remove the build tree once the library is installed')
    parser.add_argument(
        '--jobs', type=int, default=0,
        help='how many compilers at once (default: ninja\'s)')
    parser.add_argument(
        '--list', action='store_true',
        help='print what each platform takes, and exit')
    args = parser.parse_args(argv)

    if args.list:
        print_platforms()
        return 0

    try:
        platform_name = args.platform or host_platform()
        if platform_name not in PLATFORMS:
            raise DependencyError(
                'no Skia build is written for {} yet (there are: {})'.format(
                    platform_name, ', '.join(PLATFORMS)))
        platform = PLATFORMS[platform_name]
        deps_root = Path(
            args.deps_root or kivy_root / 'kivy-dependencies'
        ).expanduser().resolve()

        for arch, cpus in resolve_archs(platform_name, platform, args.arch):
            job = Job(
                platform_name=platform_name, platform=platform, arch=arch,
                cpus=cpus, dist=deps_root / 'dist',
                build_root=deps_root / 'build', clean=args.clean,
                jobs=args.jobs)
            log('{} {}, built from source in {}'.format(
                platform_name, arch, job.build_root / 'skia'))
            build(job)
            for path in job.copied:
                log('  ' + str(path.relative_to(deps_root)))
    except DependencyError as error:
        print('error: {}'.format(error), file=sys.stderr)
        return 1

    log('done. Build Kivy with KIVY_DEPS_ROOT={} and USE_SKIA=1'.format(
        deps_root))
    if platform.notes:
        log(platform.notes)
    return 0


if __name__ == '__main__':
    sys.exit(main())
