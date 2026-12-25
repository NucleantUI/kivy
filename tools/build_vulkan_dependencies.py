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
# They are meant to be built here, from the upstream sources in ``UPSTREAM``.
# **That part is not written yet.** Until it is, ``--nucleant`` reuses the
# libraries NucleantVulkan has already built from those same tags. It is a
# shortcut for development and nothing else may come to depend on it:
#
# ``--nucleant release``
#     the archives of NucleantVulkan's release: downloaded, checked against
#     the pinned sha256, kept in ``$KIVY_DEPS_ROOT/download``.
# ``--nucleant PATH``
#     a NucleantVulkan checkout (or the directory holding one), to try
#     libraries built locally.
#
# The headers never come from there: they are the ones a library ships with,
# when it ships any (Apple's frameworks do), else those of the upstream tag.
#
# ::
#
#     python tools/build_vulkan_dependencies.py --nucleant release
#     python tools/build_vulkan_dependencies.py --nucleant ../NucleantVulkan
#     python tools/build_vulkan_dependencies.py --nucleant release --platform ios
#     python tools/build_vulkan_dependencies.py --nucleant release \
#         --platform android --arch arm64-v8a
#     python tools/build_vulkan_dependencies.py --list
#
# ``KIVY_DEPS_ROOT`` (default ``./kivy-dependencies`` in the Kivy checkout) is
# read from the environment when ``--deps-root`` is not given.
#
# To add a platform or an architecture: add its row to ``PLATFORMS`` (and,
# for the shortcut, its archives to ``NUCLEANT_ARCHIVES``). ``setup.py``
# (``determine_vulkan_flags``) reads the same layout.

import argparse
import fnmatch
import hashlib
import os
import platform as host
import plistlib
import shutil
import stat
import sys
import tarfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

# -----------------------------------------------------------------------------
# What is installed

#: The upstream sources the libraries are built from: (repository, tag).
#: This is what the build written here has to use; the NucleantVulkan
#: libraries behind ``--nucleant`` were built from the same tags.
UPSTREAM = {
    'MoltenVK': ('https://github.com/KhronosGroup/MoltenVK', 'v1.3.0'),
    'shaderc': ('https://github.com/google/shaderc', 'v2024.3'),
    'Vulkan-Loader': (
        'https://github.com/KhronosGroup/Vulkan-Loader', 'v1.4.334'),
    'Vulkan-Headers': (
        'https://github.com/KhronosGroup/Vulkan-Headers', 'v1.4.334'),
}

#: Development shortcut (``--nucleant release``): the NucleantVulkan release
#: holding libraries already built from ``UPSTREAM``.
NUCLEANT_RELEASE_URL = (
    'https://github.com/NucleantUI/NucleantVulkan/releases/download/0.1.7/')

#: Its archives -> sha256. From ``releasedVulkan`` in NucleantVulkan's
#: ``Package.swift``, which its release workflow writes.
NUCLEANT_ARCHIVES = {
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
    directories: tuple
    #: Upstream source archive of the tag in ``UPSTREAM``.
    url: str
    sha256: str
    #: Where ``directories`` sit inside that archive.
    archive_root: str


HEADERS = (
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

    def describe(self):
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

    def describe(self):
        return '{}-<platform>-<arch>.artifactbundle ({})'.format(
            self.name, self.files)


@dataclass(frozen=True)
class Platform:
    libraries: tuple
    #: What ``--arch`` accepts. Empty when one binary serves every
    #: architecture (Apple's universal binaries).
    archs: tuple = ()
    #: Library directory in ``dist``, as ``setup.py`` expects it for this
    #: platform. ``{arch}`` is replaced.
    lib_dir: str = 'lib'
    #: Where a NucleantVulkan checkout keeps this platform's bundles.
    #: ``{arch}`` is replaced. Empty: a checkout has none.
    checkout_dir: str = ''
    notes: str = ''


#: One row per platform. This is the only place platforms differ.
PLATFORMS = {
    'macos': Platform(
        libraries=(
            # A bare dylib and not the framework: an extension module links
            # it by path. It exports the vk* symbols itself; Apple has no
            # Vulkan loader.
            XCFramework('MoltenVK_lib', binary='lib/libMoltenVK.dylib'),
            # A static archive inside a framework, under the name -l finds.
            XCFramework(
                'shaderc', binary='lib/libshaderc_combined.a',
                headers='shaderc'),
        )),
    'ios': Platform(
        libraries=(
            XCFramework('MoltenVK', slice_platform='ios'),
            XCFramework('shaderc', headers='shaderc', slice_platform='ios'),
        ),
        notes='Device and simulator slices are both in the xcframeworks.'),
    'android': Platform(
        archs=('arm64-v8a', 'x86_64'),
        lib_dir='libs/{arch}',
        checkout_dir='Dependencies/android/{arch}',
        libraries=(
            Bundle('shaderc', files='*shaderc_shared*'),
        ),
        notes='The Vulkan loader (libvulkan.so) is part of Android and of '
              'the NDK; nothing is fetched for it.'),
    'linux': Platform(
        archs=('x86_64', 'aarch64'),
        libraries=(
            Bundle('vulkan-loader', files='*vulkan*'),
            Bundle('shaderc', files='*shaderc_shared*'),
        )),
    'windows': Platform(
        archs=('x86_64',),
        checkout_dir='Dependencies/windows',
        libraries=(
            Bundle('vulkan-loader', files='*vulkan*'),
            Bundle('shaderc', files='*shaderc_shared*'),
        ),
        notes='Import libraries go to dist/lib, DLLs to dist/bin.'),
}


# -----------------------------------------------------------------------------
# Helpers

class DependencyError(Exception):
    pass


def log(message):
    print('[vulkan-deps] {}'.format(message), flush=True)


def host_platform():
    if sys.platform == 'darwin':
        return 'macos'
    if sys.platform == 'win32':
        return 'windows'
    if sys.platform.startswith('linux'):
        return 'linux'
    return None


def host_arch():
    machine = host.machine().lower()
    return {'amd64': 'x86_64', 'arm64': 'aarch64'}.get(machine, machine)


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as fd:
        for chunk in iter(lambda: fd.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def download(url, sha256, cache_dir):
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


def inside(root, path):
    # ``path`` made absolute, refused if it leaves ``root``.
    root = os.path.abspath(root)
    path = os.path.normpath(os.path.join(root, path))
    if path != root and not path.startswith(root + os.sep):
        raise DependencyError('archive entry leaves its directory: ' + path)
    return Path(path)


def unpack_zip(archive, sha256, cache_dir):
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


def copy_file(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    # Through links: frameworks reach their binary by one.
    shutil.copyfile(source, target)
    shutil.copymode(source, target)


def replace_tree(source, target):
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
    copied: list

    def note(self, path):
        self.copied.append(path)


def install_headers(job):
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
        count = 0
        with tarfile.open(archive) as tar:
            for member in tar:
                if not member.isfile() or \
                        not member.name.startswith(prefixes):
                    continue
                relative = member.name[len(headers.archive_root) + 1:]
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


def locate_xcframework(job, library):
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


def install_xcframework(job, library):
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


def locate_bundle(job, library):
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


def install_bundle(job, library):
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


def install(job):
    install_headers(job)
    for library in job.platform.libraries:
        if isinstance(library, XCFramework):
            install_xcframework(job, library)
        else:
            install_bundle(job, library)


# -----------------------------------------------------------------------------
# Command line

def print_platforms():
    for name, platform in PLATFORMS.items():
        archs = ', '.join(platform.archs) or 'universal'
        print('{} ({})'.format(name, archs))
        for library in platform.libraries:
            print('    ' + library.describe())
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


def resolve_archs(platform_name, platform, asked):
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
    if len(platform.archs) == 1:
        return list(platform.archs)
    if platform_name == host_platform():
        if host_arch() not in platform.archs:
            raise DependencyError(
                'no prebuilt {} libraries for {} (there are: {})'.format(
                    platform_name, host_arch(), ', '.join(platform.archs)))
        return [host_arch()]
    if '{arch}' in platform.lib_dir:
        # Each architecture has its own directory: take them all.
        return list(platform.archs)
    raise DependencyError(
        '{} libraries of every architecture share dist/{}: pick one with '
        '--arch ({})'.format(
            platform_name, platform.lib_dir, ', '.join(platform.archs)))


def main(argv=None):
    kivy_root = Path(__file__).resolve().parent.parent

    parser = argparse.ArgumentParser(
        description='Fetch what the Kivy Vulkan backend is built against.')
    parser.add_argument(
        '--platform', choices=sorted(PLATFORMS),
        help='target platform (default: this machine\'s)')
    parser.add_argument(
        '--arch', action='append', default=[],
        help='target architecture, may be repeated (default: this '
             'machine\'s, or every one when each has its own directory)')
    parser.add_argument(
        '--deps-root', default=os.environ.get('KIVY_DEPS_ROOT'),
        help='where dist/ is made (default: $KIVY_DEPS_ROOT, else '
             'kivy-dependencies in the Kivy checkout)')
    parser.add_argument(
        '--nucleant', metavar='release|PATH',
        help='development shortcut: reuse the libraries NucleantVulkan '
             'built, from its release ("release") or from a checkout (PATH)')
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

        if not args.nucleant:
            raise DependencyError(
                'building the libraries from source is not written yet '
                '(to build: {}).\nUntil then, reuse the ones NucleantVulkan '
                'built: --nucleant release, or --nucleant PATH for a '
                'checkout.'.format(', '.join(
                    '{} {}'.format(name, tag)
                    for name, (_, tag) in UPSTREAM.items())))

        checkout = None
        if args.nucleant != 'release':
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
                checkout=checkout, copied=[])
            log('{}{}, libraries from {}'.format(
                platform_name, ' ' + arch if arch else '',
                checkout or NUCLEANT_RELEASE_URL))
            install(job)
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
