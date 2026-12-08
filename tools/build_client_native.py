"""Compile client modules and protect strategy literals in the release staging tree."""
from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import zlib


STRATEGY_TABLES = {
    "ladder_snapshot": ("ENTRIES",),
    "strategy_library": (
        "STANDARD_GUIDES", "WILD_GUIDES", "PURE_PALADIN", "CTA_PALADIN", "LOCAL_GUIDES",
        "PAIRED_KEEPS", "_HIGHLANDER", "_ENGINES", "_LIST_ENGINES", "MATCHUP_SIGNALS", "ARENA_PLANS",
    ),
}


class StrategyLiterals(ast.NodeTransformer):
    def __init__(self):
        self.values = []

    def visit_Constant(self, node):
        if type(node.value) not in (str, int, float):
            return node
        index = len(self.values)
        self.values.append(node.value)
        return ast.Subscript(value=ast.Name(id="_bundle_strategy_data", ctx=ast.Load()),
                             slice=ast.Constant(index), ctx=ast.Load())

    def visit_JoinedStr(self, node):
        return node


def seal_strategy_tables(path: Path, names: tuple[str, ...]):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    tree = ast.parse(path.read_text(encoding="utf-8"), filename=path.name)
    assignments = {
        node.targets[0].id: (index, node)
        for index, node in enumerate(tree.body)
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
    }
    missing = set(names) - assignments.keys()
    if missing:
        raise RuntimeError(f"{path.name} is missing strategy tables: {', '.join(sorted(missing))}")
    tables = sorted(assignments[name] for name in names)
    pool = StrategyLiterals()
    for _, node in tables:
        node.value = pool.visit(node.value)
    aad = ("lushi." + path.stem).encode("ascii")
    key, nonce = AESGCM.generate_key(bit_length=256), os.urandom(12)
    # The client decrypts these values locally. The bundled key offers at-rest
    # protection against casual extraction, not secrecy from the running process.
    data = json.dumps(pool.values, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ciphertext = AESGCM(key).encrypt(nonce, zlib.compress(data), aad)
    loader = ast.parse(
        "from cryptography.hazmat.primitives.ciphers.aead import AESGCM as _BundleAESGCM\n"
        "from json import loads as _load_bundle_json\n"
        "from zlib import decompress as _decompress_bundle\n"
        f"_bundle_strategy_data = _load_bundle_json(_decompress_bundle(_BundleAESGCM({key!r})"
        f".decrypt({nonce!r}, {ciphertext!r}, {aad!r})))\n"
        "del _BundleAESGCM, _load_bundle_json, _decompress_bundle\n"
    ).body
    first, last = tables[0][0], tables[-1][0]
    tree.body[last + 1:last + 1] = ast.parse("del _bundle_strategy_data").body
    tree.body[first:first] = loader
    path.write_text(ast.unparse(ast.fix_missing_locations(tree)) + "\n", encoding="utf-8")


def compile_modules(stage: Path, work: Path, modules: tuple[str, ...]) -> list[Path]:
    try:
        from Cython.Build import cythonize
        from Cython.Compiler import Options
        from setuptools import Extension
        import ziglang
    except ImportError as exc:
        raise RuntimeError("Install requirements-build.txt before compiling the Windows release") from exc

    include = Path(sysconfig.get_path("include"))
    major, minor = sys.version_info[:2]
    library = Path(sys.base_prefix) / "libs" / f"python{major}{minor}.lib"
    suffix = sysconfig.get_config_var("EXT_SUFFIX")
    if not (include / "Python.h").is_file() or not library.is_file() or not suffix.endswith("-win_amd64.pyd"):
        raise RuntimeError("The native build requires Windows x64 CPython headers and import library")
    compiler = Path(ziglang.__file__).with_name("zig.exe")
    if not compiler.is_file():
        raise RuntimeError("The build environment is missing the Zig C compiler")
    for module, tables in STRATEGY_TABLES.items():
        seal_strategy_tables(stage / "lushi" / f"{module}.py", tables)

    native = work / "native"
    native.mkdir()
    original_dir = Path.cwd()
    docstrings = Options.docstrings
    try:
        os.chdir(stage)
        Options.docstrings = False
        extensions = cythonize(
            [Extension(f"lushi.{name}", [f"lushi/{name}.py"]) for name in modules],
            build_dir=str(work / "cython"),
            compiler_directives={"language_level": 3, "annotation_typing": False, "infer_types": False,
                                 "emit_code_comments": False, "embedsignature": False},
            quiet=True,
        )
    finally:
        Options.docstrings = docstrings
        os.chdir(original_dir)

    def compile_extension(extension):
        name = extension.name.split(".")[-1]
        output = native / (name + suffix)
        source = extension.sources[0]
        log_path = native / f"{name}.log"
        with log_path.open("w", encoding="utf-8") as log:
            result = subprocess.run(
                [str(compiler), "cc", "-target", "x86_64-windows-gnu", "-shared", "-O2", "-s",
                 "-DMS_WIN64", "-DNDEBUG", "-I", str(include), "-o", str(output), source, str(library)],
                cwd=stage, stdout=log, stderr=subprocess.STDOUT, timeout=480,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        if result.returncode or not output.is_file():
            raise RuntimeError(f"Native compilation failed for {name}; see {log_path}")
        return output

    with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as executor:
        return list(executor.map(compile_extension, extensions))
