"""Build signed ARM64 CPython extensions using the target runtime headers, Zig and LLVM LLD."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tarfile

from build_client import NATIVE_MODULES, ROOT
from build_client_native import STRATEGY_TABLES, seal_strategy_tables


WORK = ROOT / "build" / "macos-cross"
MODULES = tuple(sorted((set(NATIVE_MODULES) | {"mac_driver"}) - {"mumu", "mumu_logs", "window_capture"}))
SUFFIX = ".cpython-311-darwin.so"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def extract_headers(runtime, include):
    """Use the headers shipped with the same distribution as the embedded interpreter."""
    prefix = "python/include/python3.11/"
    with tarfile.open(runtime) as archive:
        for member in archive:
            if not member.isfile() or not member.name.startswith(prefix) or not member.name.endswith(".h"):
                continue
            relative = Path(member.name[len(prefix):])
            if relative.is_absolute() or relative.drive or ".." in relative.parts:
                raise ValueError(f"Invalid header path in runtime archive: {relative}")
            destination = include / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as source, destination.open("wb") as target:
                shutil.copyfileobj(source, target)
    version = (include / "patchlevel.h").read_text("ascii")
    if '#define PY_VERSION ' not in version or '"3.11.' not in version or not (include / "pyconfig.h").is_file():
        raise RuntimeError("The archive must contain configured CPython 3.11 Darwin headers")


def check_signature(binary, offset, size):
    magic, length, count = struct.unpack_from(">III", binary, offset)
    if magic != 0xFADE0CC0 or length > size or offset + size != len(binary):
        raise ValueError("Malformed embedded signature")
    for index in range(count):
        slot, relative = struct.unpack_from(">II", binary, offset + 12 + index * 8)
        if slot != 0:
            continue
        start = offset + relative
        fields = struct.unpack_from(">9I4B", binary, start)
        magic, length, _, flags, hashes, _, _, pages, limit, width, algorithm, _, shift = fields
        if (magic != 0xFADE0C02 or not flags & 2 or algorithm != 2 or width != 32
                or limit != offset or start + length > len(binary) or hashes + pages * width > length):
            raise ValueError("Invalid SHA-256 ad-hoc code directory")
        block_size = 1 << shift
        if pages != (limit + block_size - 1) // block_size:
            raise ValueError("Ad-hoc signature does not cover all code pages")
        for page in range(pages):
            begin = page * block_size
            expected = hashlib.sha256(binary[begin:min(begin + block_size, limit)]).digest()
            place = start + hashes + page * width
            if binary[place:place + width] != expected:
                raise ValueError("Ad-hoc signature has an invalid page hash")
        return
    raise ValueError("Missing code directory")


def verify_extension(path, name):
    binary = path.read_bytes()
    magic, cpu, _, kind, count = struct.unpack_from("<5I", binary)
    if (magic, cpu, kind) != (0xFEEDFACF, 0x0100000C, 8):
        raise ValueError(f"{path} is not an ARM64 Mach-O bundle")
    signature_ok = exported = target_ok = False
    pos = 32
    for _ in range(count):
        command, size = struct.unpack_from("<II", binary, pos)
        if command == 0x1D:  # LC_CODE_SIGNATURE
            check_signature(binary, *struct.unpack_from("<II", binary, pos + 8))
            signature_ok = True
        elif command == 0x32:  # LC_BUILD_VERSION
            target_ok = struct.unpack_from("<II", binary, pos + 8) == (1, 14 << 16)
        elif command == 2:  # LC_SYMTAB
            symbols, entries, strings, _ = struct.unpack_from("<4I", binary, pos + 8)
            for i in range(entries):
                number, flags = struct.unpack_from("<IB", binary, symbols + 16*i)
                if flags == 0x0F and binary.startswith(f"_PyInit_{name}\0".encode(), strings + number):
                    exported = True
        pos += size
    if not all((signature_ok, exported, target_ok)):
        raise ValueError(f"Missing module export, deployment target or code signature: {path}")


def build(runtime, linker, jobs):
    import Cython
    from Cython.Build import cythonize
    from Cython.Compiler import Options
    from setuptools import Extension
    import ziglang

    include, stage, native = WORK / "include", WORK / "stage", WORK / "native"
    for directory in (include, stage / "lushi", native, WORK / "objects"):
        directory.mkdir(parents=True, exist_ok=True)
    zig_root = Path(ziglang.__file__).parent
    zig = zig_root / ("zig.exe" if os.name == "nt" else "zig")
    manifest = WORK / "native-manifest.json"
    previous = json.loads(manifest.read_text("utf-8")) if manifest.is_file() else {}
    fingerprint = {
        "tool": digest(Path(__file__)), "runtime": digest(runtime), "linker": digest(linker),
        "zig": subprocess.check_output([zig, "version"], text=True).strip(), "cython": Cython.__version__,
        "strategy_protection": digest(Path(__file__).with_name("build_client_native.py")),
    }
    cached = previous.get("modules", {}) if previous.get("build") == fingerprint else {}
    extract_headers(runtime, include)
    (stage / "lushi" / "__init__.py").write_text("", encoding="utf-8")
    rows, changed = {}, []
    for name in MODULES:
        source = ROOT / "lushi" / (name + ".py")
        output = native / (name + SUFFIX)
        source_bytes = source.read_bytes()
        source_hash = hashlib.sha256(source_bytes).hexdigest()
        prior = cached.get(name, {})
        if output.is_file() and prior.get("source_sha256") == source_hash and prior.get("sha256") == digest(output):
            verify_extension(output, name)
            rows[name] = prior
            continue
        copy = stage / "lushi" / source.name
        copy.write_bytes(source_bytes)
        if name in STRATEGY_TABLES:
            seal_strategy_tables(copy, STRATEGY_TABLES[name])
        rows[name] = {"source_sha256": source_hash, "filename": output.name}
        changed.append(name)
    old = Path.cwd()
    try:
        os.chdir(stage)
        Options.docstrings = False
        extensions = cythonize(
            [Extension("lushi." + name, [f"lushi/{name}.py"]) for name in changed],
            build_dir=str(WORK / "generated"), force=True, quiet=True,
            compiler_directives={"language_level": 3, "annotation_typing": False, "infer_types": False,
                                 "emit_code_comments": False, "embedsignature": False},
        )
    finally:
        os.chdir(old)

    def compile_one(extension):
        name = extension.name.split(".")[-1]
        output = native / (name + SUFFIX)
        obj = WORK / "objects" / (name + ".o")
        temporary = obj.with_suffix(".so")
        subprocess.run([zig, "cc", "-target", "aarch64-macos.14.0", "-O2", "-fPIC", "-fvisibility=hidden",
                        "-DNDEBUG", "-I", include, "-c", extension.sources[0], "-o", obj], check=True, cwd=stage)
        subprocess.run([linker, "-flavor", "darwin", "-arch", "arm64", "-bundle", "-platform_version",
                        "macos", "14.0", "14.0", "-undefined", "dynamic_lookup", "-adhoc_codesign",
                        "-x", "-exported_symbol", "_PyInit_" + name, "-o", temporary, obj,
                        "-L", zig_root / "lib/libc/darwin", "-lSystem"], check=True)
        verify_extension(temporary, name)
        temporary.replace(output)
        rows[name]["sha256"] = digest(output)
        print(f"Verified {output.name}", flush=True)

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        list(pool.map(compile_one, extensions))
    if any(rows[n]["source_sha256"] != digest(ROOT / "lushi" / (n + ".py")) for n in MODULES):
        raise RuntimeError("A module changed during compilation; rerun before packaging")
    pending = manifest.with_suffix(".tmp")
    pending.write_text(json.dumps({"build": fingerprint, "modules": rows}, indent=2, sort_keys=True) + "\n",
                       encoding="utf-8")
    pending.replace(manifest)
    print(f"{len(rows)} checked extensions in {native}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True, help="Verified target python-install_only archive")
    parser.add_argument("--linker", type=Path, required=True, help="LLVM lld executable with the Darwin backend")
    parser.add_argument("--jobs", type=int, default=4, choices=range(1, 17))
    arguments = parser.parse_args()
    build(arguments.runtime.resolve(), arguments.linker.resolve(), arguments.jobs)
