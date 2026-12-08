"""Assemble an offline Apple Silicon .app from an official CPython runtime and wheels.

Build with Python 3.10+ and the build environment's packaging, tomli (3.10),
Zig and uv. --prepare downloads hash-checked release inputs and compiles the
native launcher. The default action additionally needs compiled CPython 3.11
Darwin modules and writes the .app directly to a Unix-mode-preserving ZIP.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path, PurePosixPath
import plistlib
import posixpath
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
from urllib.parse import urlsplit
from urllib.request import urlopen
import zipfile

try:
    import tomllib
except ImportError:
    import tomli as tomllib
from packaging.tags import compatible_tags, cpython_tags, mac_platforms
from packaging.utils import parse_wheel_filename

from build_client import inputs, sha256
from macos_cross import MODULES, verify_extension

REPO = Path(__file__).resolve().parents[1]
STAGE = REPO / "build/macos-portable"
CONTENTS = "LushiLocal.app/Contents/"
RESOURCES = CONTENTS + "Resources/"
PYTHON_RELEASE = "https://github.com/astral-sh/python-build-standalone/releases/download/20261201/cpython-3.11.18%2B20261201-aarch64-apple-darwin-install_only.tar.gz"
PYTHON_HASH = "653584400c79b3c1049634c07c37cf84c4068667aa9557f3e9cf3c045cd19bce"


def download(url, digest, destination):
    if destination.is_file() and sha256(destination) == digest:
        return destination
    temporary = destination.with_suffix(destination.suffix + ".part")
    with urlopen(url, timeout=60) as response, temporary.open("wb") as out:
        shutil.copyfileobj(response, out)
    if sha256(temporary) != digest:
        raise ValueError(f"Checksum mismatch: {destination.name}")
    temporary.replace(destination)
    return destination


def resolve_wheels():
    lock = STAGE / "pylock.toml"
    subprocess.run(["uv", "pip", "compile", "--quiet", "--python-platform", "aarch64-apple-darwin",
                    "--python-version", "3.11.18", "--only-binary", ":all:", "--default-index",
                    "https://pypi.org/simple", "--output-file", str(lock), str(REPO / "requirements-macos.txt")],
                   check=True)
    with lock.open("rb") as stream:
        packages = tomllib.load(stream)["packages"]
    platforms = list(mac_platforms((14, 0), "arm64"))
    tags = [*cpython_tags((3, 11), ["cp311"], platforms), *compatible_tags((3, 11), "cp311", platforms)]
    ranks = {tag: index for index, tag in enumerate(tags)}
    cache = STAGE / "wheels"
    cache.mkdir(exist_ok=True)
    downloads = []
    for package in packages:
        compatible = []
        for wheel in package["wheels"]:
            parsed = urlsplit(wheel["url"])
            if parsed.scheme != "https" or parsed.hostname != "files.pythonhosted.org":
                raise ValueError("Wheel must be hosted by PyPI")
            name = PurePosixPath(parsed.path).name
            matching = parse_wheel_filename(name)[3] & ranks.keys()
            if matching:
                compatible.append((min(ranks[t] for t in matching), name, wheel))
        if not compatible:
            raise RuntimeError(f"No macOS 14 arm64 CPython 3.11 wheel for {package['name']}")
        _, name, wheel = min(compatible)
        downloads.append((wheel["url"], wheel["hashes"]["sha256"], cache / name))
    with ThreadPoolExecutor(max_workers=4) as executor:
        return list(executor.map(lambda args: download(*args), downloads))


def checked_path(name):
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts or "\\" in name:
        raise ValueError(f"Invalid archive member: {name}")
    return path.as_posix()


class AppArchive:
    def __init__(self, archive):
        self.archive = archive
        self.names = set()

    def write(self, name, data, mode=stat.S_IFREG | 0o644):
        name = checked_path(name)
        if not name.startswith(CONTENTS) or name in self.names:
            raise ValueError(f"Unexpected or duplicate app path: {name}")
        if stat.S_ISLNK(mode):
            target = data.decode("utf-8")
            parent = posixpath.dirname(name)
            resolved = posixpath.normpath(posixpath.join(parent, target))
            if not resolved.startswith(RESOURCES):
                raise ValueError(f"Link escapes resources: {name}")
        self.names.add(name)
        entry = zipfile.ZipInfo(name)
        entry.create_system = 3
        entry.external_attr = mode << 16
        entry.compress_type = zipfile.ZIP_DEFLATED
        self.archive.writestr(entry, data, compresslevel=5)

    def add_runtime(self, runtime):
        with tarfile.open(runtime, "r:gz") as tar:
            for member in tar:
                if member.isdir():
                    continue
                name = checked_path(member.name)
                if not name.startswith("python/"):
                    raise ValueError(name)
                if member.issym():
                    self.write(RESOURCES + name, member.linkname.encode(), stat.S_IFLNK | 0o777)
                elif member.isfile():
                    self.write(RESOURCES + name, tar.extractfile(member).read(), stat.S_IFREG | (member.mode & 0o777))
                else:
                    raise ValueError(f"Unsupported runtime member: {name}")

    def add_wheel(self, archive):
        python = RESOURCES + "python/"
        site = python + "lib/python3.11/site-packages/"
        with zipfile.ZipFile(archive) as wheel:
            for member in wheel.infolist():
                if member.is_dir():
                    continue
                name = checked_path(member.filename)
                parts = PurePosixPath(name).parts
                where = site
                if parts[0].endswith(".data"):
                    scheme = {"purelib": site, "platlib": site, "data": python,
                              "headers": python + "include/", "scripts": python + "bin/"}
                    where = scheme[parts[1]]
                    name = "/".join(parts[2:])
                mode = member.external_attr >> 16
                kind = stat.S_IFLNK if stat.S_ISLNK(mode) else stat.S_IFREG
                self.write(where + name, wheel.read(member), kind | (mode & 0o777 or 0o644))


def prepare():
    STAGE.mkdir(parents=True, exist_ok=True)
    runtime = download(PYTHON_RELEASE, PYTHON_HASH, STAGE / "python-arm64.tar.gz")
    wheels = resolve_wheels()
    import ziglang
    zig = Path(ziglang.__file__).parent / ("zig.exe" if sys.platform == "win32" else "zig")
    launcher = STAGE / "LushiLocal"
    subprocess.run([str(zig), "cc", "-target", "aarch64-macos.14.0", "-O2", "-fno-ident",
                    str(REPO / "tools/mac_launcher.c"), "-o", str(launcher)], check=True)
    check_arm64(launcher)
    return runtime, wheels, launcher


def check_arm64(path):
    with path.open("rb") as stream:
        magic, cpu = struct.unpack("<II", stream.read(8))
    if magic != 0xfeedfacf or cpu != 0x0100000c:
        raise ValueError(f"Expected a native ARM64 Mach-O: {path.name}")


def assemble(native_dir, runtime, wheels, launcher):
    plan = inputs()
    release = STAGE / ("LushiLocal-" + plan["version"] + "-macOS-arm64.zip")
    partial = release.with_suffix(".zip.part")
    info = {
        "CFBundleInfoDictionaryVersion": "6.0", "CFBundleExecutable": "LushiLocal",
        "CFBundleName": "LushiLocal", "CFBundleDisplayName": "炉石本地托管",
        "CFBundleIdentifier": "com.lushilocal.controller", "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": plan["version"], "CFBundleVersion": plan["version"],
        "LSMinimumSystemVersion": "14.0", "NSHighResolutionCapable": True,
    }
    manifest = json.loads((native_dir.parent / "native-manifest.json").read_text(encoding="utf-8"))
    if manifest["build"]["runtime"] != PYTHON_HASH or set(manifest["modules"]) != set(MODULES):
        raise ValueError("Native build manifest does not match this runtime and client module set")
    extensions = []
    for name in MODULES:
        extension = native_dir / (name + ".cpython-311-darwin.so")
        record = manifest["modules"][name]
        if (record["filename"] != extension.name or record["sha256"] != sha256(extension)
                or record["source_sha256"] != sha256(REPO / "lushi" / (name + ".py"))):
            raise ValueError(f"Stale or invalid native module: {name}")
        verify_extension(extension, name)
        extensions.append(extension)
    with zipfile.ZipFile(partial, "w") as archive:
        app = AppArchive(archive)
        app.write(CONTENTS + "Info.plist", plistlib.dumps(info))
        app.write(CONTENTS + "MacOS/LushiLocal", launcher.read_bytes(), stat.S_IFREG | 0o755)
        app.add_runtime(runtime)
        for wheel in wheels:
            app.add_wheel(wheel)
        app.write(RESOURCES + "run.py", (REPO / "run.py").read_bytes())
        app.write(RESOURCES + "lushi/__init__.py", (REPO / "lushi/__init__.py").read_bytes())
        for extension in extensions:
            app.write(RESOURCES + "lushi/" + extension.name, extension.read_bytes(), stat.S_IFREG | 0o755)
        app.write(RESOURCES + "runtime/cards.json", plan["cards"].read_bytes())
        app.write(RESOURCES + "license-config.json", json.dumps(plan["public_config"]).encode())
    with zipfile.ZipFile(partial) as verify:
        bad = verify.testzip()
        if bad is not None:
            raise ValueError(f"Invalid ZIP checksum at {bad}")
        for part in ("bin/python3.11", "lib/tcl9.0/init.tcl", "lib/tk9.0/tk.tcl",
                     "lib/python3.11/lib-dynload/_tkinter.cpython-311-darwin.so",
                     "lib/python3.11/site-packages/Quartz/__init__.py",
                     "lib/python3.11/site-packages/AppKit/__init__.py",
                     "lib/python3.11/site-packages/pip/_vendor/certifi/cacert.pem"):
            verify.getinfo(RESOURCES + "python/" + part)
    partial.replace(release)
    release.with_suffix(".zip.sha256").write_text(sha256(release) + "  " + release.name + "\n", encoding="ascii")
    return release


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--native-dir", type=Path, default=REPO / "build/macos-cross/native")
    arguments = parser.parse_args()
    runtime, wheels, launcher = prepare()
    if arguments.prepare:
        print(f"Verified runtime, launcher and {len(wheels)} wheels")
    else:
        print(assemble(arguments.native_dir, runtime, wheels, launcher))
