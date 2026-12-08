"""Build a client-only Windows onedir bundle and verify it before publication.

Run --plan to inspect inputs without building. No signing key, admin tool, local
lease, logs, or account configuration is ever a build input.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import urlsplit
import uuid
import zipfile


ROOT = Path(__file__).resolve().parent.parent
CLIENT_MODULES = ("__init__", "arena", "arena_task", "backend", "cards", "config", "core_strategy", "deck_state", "draft", "driver", "engine", "issuer",
                  "ladder_snapshot", "licensing", "logs", "mumu", "mumu_logs", "old_gods", "paladin", "policy", "standard_tactics", "state",
                  "strategy_library", "ui", "vision", "wild_tactics", "window_capture")
NATIVE_MODULES = tuple(name for name in CLIENT_MODULES if name != "__init__")
CODE_PROTECTION = "cython-aesgcm-v1"
EXCLUDES = ("license_server", "tests", "test", "pytest", "lushi.__main__", "lushi.replay", "lushi.mac_driver",
            "torch", "tensorflow", "pandas", "matplotlib", "IPython", "scipy")
SENSITIVE_NAMES = {"license.json", "owner-key.json", "owner.json", "private-key.json", "private-key.pem",
                   "auth.json", "licenses.sqlite3", "licenses.db", ".env", "client_secret.json"}
PRIVATE_MARKERS = (b"-----BEGIN PRIVATE KEY-----", b"-----BEGIN ENCRYPTED PRIVATE KEY-----",
                   b"-----BEGIN RSA PRIVATE KEY-----", b"-----BEGIN OPENSSH PRIVATE KEY-----")
MANIFEST = "build-manifest.json"
VC_RUNTIME = re.compile(r"(?:concrt|msvcp|vcruntime|vccorlib|vcomp)140(?:_[a-z0-9_]+)?\.dll")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def local_server(url):
    host = urlsplit(url).hostname
    if host.rstrip(".").split(".")[-1] == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_loopback or address.is_unspecified


def inputs(license_server_url=None):
    sys.path.insert(0, str(ROOT))
    from lushi.licensing import LicenseManager, validate_server_url
    version_text = (ROOT / "lushi/__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*[\'"]([^\'"]+)[\'"]', version_text, re.M)
    if not match or not re.fullmatch(r"[0-9A-Za-z._-]+", match[1]):
        raise RuntimeError("Invalid package version")
    files = [ROOT / "run.py", *(ROOT / f"lushi/{name}.py" for name in CLIENT_MODULES)]
    for path in files:
        if not path.is_file() or path.is_symlink():
            raise RuntimeError(f"Missing or linked client source: {path.name}")
    # This validates the compiled issuer pin; the public config is rebuilt below.
    license_config = LicenseManager()._config()
    server_url = license_config["server_url"]
    if license_server_url is not None:
        server_url = validate_server_url(license_server_url)
        if urlsplit(server_url).scheme != "https" or local_server(server_url):
            raise ValueError("--license-server-url needs a non-loopback HTTPS address")
    public = json.loads((ROOT / "license-config.json").read_text(encoding="utf-8-sig"))["public_key"]
    cards = ROOT / "runtime/cards.json"
    if not cards.is_file() or cards.is_symlink():
        raise RuntimeError("Public runtime/cards.json is required for an offline-ready client")
    data = json.loads(cards.read_text(encoding="utf-8"))
    if not isinstance(data, list) or len(data) < 1000 or any(not isinstance(c, dict) or "id" not in c for c in data):
        raise RuntimeError("Unexpected card database format")
    return {"version": match[1], "files": files, "cards": cards, "card_count": len(data),
            "public_config": {"server_url": server_url, "public_key": public},
            "issuer_pin": license_config["pin"]}


def vc_imports(directory):
    import pefile

    imports = defaultdict(set)
    for path in directory.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in (".exe", ".dll", ".pyd"):
            continue
        with pefile.PE(str(path), fast_load=True) as pe:
            if pe.FILE_HEADER.Machine != pefile.MACHINE_TYPE["IMAGE_FILE_MACHINE_AMD64"]:
                raise RuntimeError(f"Expected an x64 binary: {path.relative_to(directory)}")
            pe.parse_data_directories(directories=[1, 13])  # Imports and delay-load imports.
            entries = getattr(pe, "DIRECTORY_ENTRY_IMPORT", []) + getattr(pe, "DIRECTORY_ENTRY_DELAY_IMPORT", [])
            for entry in entries:
                name = entry.dll.decode("ascii").lower()
                if VC_RUNTIME.fullmatch(name):
                    # The bootloader needs imports beside the EXE before it sets the DLL directory.
                    runtime_dir = directory if path.parent == directory else directory / "_internal"
                    imports[runtime_dir / name].update(symbol.name or symbol.ordinal for symbol in entry.imports)
    return imports


def vc_redistributable_folders():
    configured = os.environ.get("VCToolsRedistDir")
    if configured:
        yield from sorted(Path(configured).glob("x64/Microsoft.VC*.*"))
    program_files = os.environ.get("ProgramFiles(x86)")
    if program_files:
        locator = Path(program_files) / "Microsoft Visual Studio/Installer/vswhere.exe"
        if locator.is_file():
            found = subprocess.run([str(locator), "-products", "*", "-utf8", "-property", "installationPath"],
                                   creationflags=subprocess.CREATE_NO_WINDOW, timeout=15,
                                   stdout=subprocess.PIPE, check=True, encoding="utf-8")
            for installation in found.stdout.splitlines():
                redist = Path(installation) / "VC/Redist/MSVC"
                yield from sorted(redist.glob("*/x64/Microsoft.VC*.*"), reverse=True)


def audit_vc_runtime(directory, *, stage_missing=False):
    import pefile

    imports = vc_imports(directory)
    while missing := [path for path in imports if not path.is_file()]:
        if not stage_missing:
            raise RuntimeError("Missing app-local Visual C++ DLLs: " + ", ".join(
                str(path.relative_to(directory)) for path in missing))
        folders = list(vc_redistributable_folders())
        for path in missing:
            source = next((folder / path.name for folder in folders if (folder / path.name).is_file()), None)
            if source is None:
                raise RuntimeError(f"Missing {path.name}. Supply a Visual Studio x64 redistributable "
                                   "folder on the build machine through VCToolsRedistDir.")
            shutil.copy2(source, path)
        imports = vc_imports(directory)
    for path, required in imports.items():
        with pefile.PE(str(path), fast_load=True) as pe:
            pe.parse_data_directories(directories=[0])
            exported = getattr(pe, "DIRECTORY_ENTRY_EXPORT", None)
            symbols = {value for symbol in exported.symbols for value in (symbol.name, symbol.ordinal)} if exported else set()
        if not required <= symbols:
            raise RuntimeError(f"{path.relative_to(directory)} lacks required Visual C++ exports")
    return sorted(path.relative_to(directory).as_posix() for path in imports)


def audit_native_modules(directory: Path, members: list[str]) -> list[str]:
    import pefile

    def project_member(name):
        return name.lower().replace("\\", "/").startswith(("lushi.", "lushi/"))

    leaked = [name for name in members if project_member(name)]
    for library in directory.rglob("base_library.zip"):
        with zipfile.ZipFile(library) as zipped:
            leaked.extend(name for name in zipped.namelist() if project_member(name))
    if leaked:
        raise RuntimeError(f"Project modules leaked into a Python archive: {leaked}")
    package_dir = directory / "_internal" / "lushi"
    native_files = []
    for name in NATIVE_MODULES:
        matches = list(package_dir.glob(f"{name}.cp*-win_amd64.pyd"))
        if len(matches) != 1:
            raise RuntimeError(f"Expected one compiled extension for lushi.{name}")
        path = matches[0]
        with pefile.PE(str(path), fast_load=True) as image:
            image.parse_data_directories(directories=[0])
            exports = getattr(image, "DIRECTORY_ENTRY_EXPORT", None)
            if exports is None or f"PyInit_{name}".encode("ascii") not in {s.name for s in exports.symbols}:
                raise RuntimeError(f"Invalid Python extension: {path.name}")
        native_files.append(path)
    files = {
        path for path in directory.rglob("*") if path.is_file()
        and ("lushi" in {part.lower() for part in path.relative_to(directory).parts[:-1]}
             or project_member(path.name))
    }
    if files != set(native_files):
        unexpected = sorted(str(path.relative_to(directory)) for path in files.difference(native_files))
        raise RuntimeError(f"Unexpected client source or binaries: {unexpected}")
    return [f"lushi.{name}" for name in NATIVE_MODULES]


def audit_bundle(directory: Path, *, protected=False) -> dict:
    directory = directory.resolve()
    errors = []
    for path in directory.rglob("*"):
        relative = path.relative_to(directory).as_posix()
        parts = {p.lower() for p in path.relative_to(directory).parts}
        if path.is_symlink():
            errors.append(f"Symlink: {relative}")
        if any(p in {"license_server", "tests", "owner", "private", ".git"} for p in parts):
            errors.append(f"Forbidden directory: {relative}")
        if not path.is_file():
            continue
        if path.name.lower() in SENSITIVE_NAMES or path.suffix.lower() in {".key", ".pfx", ".p12", ".sqlite3", ".db", ".lushi-license"}:
            errors.append(f"Sensitive filename: {relative}")
        if relative.startswith("runtime/") and relative != "runtime/cards.json":
            errors.append(f"Unexpected runtime state: {relative}")
        if path.suffix.lower() in {".json", ".txt", ".pem", ".key", ".env", ".yaml", ".yml"}:
            raw = path.read_bytes()
            if any(marker in raw for marker in PRIVATE_MARKERS):
                errors.append(f"Private key material: {relative}")
            if path.suffix.lower() == ".json" and re.search(rb'"(?:activation_code|private_key|admin_secret|refresh_token)"\s*:', raw):
                errors.append(f"Credential field: {relative}")
    public_path = directory / "license-config.json"
    public = json.loads(public_path.read_text(encoding="utf-8"))
    if set(public) != {"server_url", "public_key"}:
        errors.append("Public issuer config contains non-public fields")
    from PyInstaller.archive.readers import pkg_archive_contents
    modules = sorted(set(pkg_archive_contents(str(directory / "LushiLocal.exe"))))
    allowed = {"lushi", *("lushi." + name for name in CLIENT_MODULES if name != "__init__")}
    for module in modules:
        if module == "license_server" or module.startswith("license_server.") or module == "tests" or module.startswith("tests."):
            errors.append(f"Forbidden embedded module: {module}")
        if module.startswith("lushi.") and module not in allowed:
            errors.append(f"Non-whitelisted application module: {module}")
    if errors:
        raise RuntimeError("Bundle audit failed:\n" + "\n".join(errors))
    result = {"client_modules": sorted(m for m in modules if m == "lushi" or m.startswith("lushi.")),
              "archive_entries": len(modules), "sensitive_file_scan": "passed",
              "admin_modules": "absent", "lease_cache": "absent", "architecture": "Windows x64",
              "app_local_vc_runtime": audit_vc_runtime(directory)}
    if protected:
        result["native_modules"] = audit_native_modules(directory, modules)
    return result


def file_manifest(directory: Path):
    return {path.relative_to(directory).as_posix(): {"sha256": sha256(path), "bytes": path.stat().st_size}
            for path in sorted(directory.rglob("*")) if path.is_file() and path.name != MANIFEST}


def verify(directory: Path):
    directory = directory.resolve()
    record = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    actual = file_manifest(directory)
    if actual != record["files"]:
        missing = sorted(set(record["files"]) - set(actual))
        extra = sorted(set(actual) - set(record["files"]))
        changed = sorted(k for k in set(actual) & set(record["files"]) if actual[k] != record["files"][k])
        raise RuntimeError(f"Manifest mismatch; missing={missing}, extra={extra}, changed={changed}")
    protected = record.get("code_protection") == CODE_PROTECTION
    audit = audit_bundle(directory, protected=protected)
    check = json.loads((directory / "bundle-check.json").read_text(encoding="utf-8"))
    if not check.get("ok") or not check.get("frozen"):
        raise RuntimeError("Frozen executable self-check is missing or failed")
    if protected and sorted(check["checks"].get("native_modules", [])) != sorted(audit["native_modules"]):
        raise RuntimeError("Frozen executable did not load every native client module")
    return {"verified": str(directory), "files": len(actual), "sha256_manifest": sha256(directory / MANIFEST)}


def archive_client(directory):
    archive = directory.with_name(directory.name + ".zip")
    temporary = archive.with_name(archive.name + "." + uuid.uuid4().hex + ".tmp")
    checksum = archive.with_name(archive.name + ".sha256")
    try:
        with zipfile.ZipFile(temporary, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zipped:
            for path in sorted(directory.rglob("*")):
                if path.is_file():
                    zipped.write(path, path.relative_to(directory).as_posix())
        with zipfile.ZipFile(temporary) as zipped:
            if failed := zipped.testzip():
                raise RuntimeError(f"ZIP checksum validation failed: {failed}")
        digest = sha256(temporary)
        temporary.rename(archive)
    finally:
        temporary.unlink(missing_ok=True)
    with checksum.open("x", encoding="ascii") as destination:
        destination.write(f"{digest}  {archive.name}\n")
    return {"zip": str(archive), "sha256": digest, "checksum": str(checksum)}


def native_spec(stage, work, hook, compiled):
    from PyInstaller.building import makespec

    # Analyze Python sources for their dependency graph, then remove that
    # bytecode before making the runtime archive. Native binaries are inputs
    # to Analysis so PyInstaller also collects their native dependencies.
    spec_path = Path(makespec.main(
        [str(stage / "run.py")], name="LushiLocal", onefile=False, console=False, noupx=True,
        specpath=str(work), pathex=[str(stage)], runtime_hooks=[str(hook)], shorthand_manifest=None,
        binaries=[(str(path), "lushi") for path in compiled], excludes=list(EXCLUDES),
        hiddenimports=["onnxruntime.capi.onnxruntime_pybind11_state",
                       *(f"lushi.{module}" for module in NATIVE_MODULES)],
        collect_all=["rapidocr_onnxruntime"], collect_binaries=["onnxruntime", "cv2"],
        collect_data=["onnxruntime", "cv2"],
        copy_metadata=["rapidocr_onnxruntime", "onnxruntime", "opencv-python", "cryptography", "numpy", "Pillow"],
    ))
    spec = spec_path.read_text(encoding="utf-8")
    marker = "pyz = PYZ(a.pure)"
    if spec.count(marker) != 1:
        raise RuntimeError("PyInstaller spec format changed; cannot safely remove client bytecode")
    spec_path.write_text(spec.replace(marker, "a.pure[:] = [row for row in a.pure if not row[0].startswith('lushi.')]\n"
                                     + marker), encoding="utf-8")
    return spec_path


def build(license_server_url=None):
    if sys.platform != "win32":
        raise RuntimeError("Build the Windows client on Windows")
    details = inputs(license_server_url)
    build_id = f"lushi-local-{details['version']}-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
    work = ROOT / "build" / build_id
    stage = work / "source"
    destination = ROOT / "dist" / build_id
    for path in (work, destination):
        if not path.resolve().is_relative_to(ROOT.resolve()):
            raise RuntimeError("Build output escapes the workspace")
    stage.mkdir(parents=True, exist_ok=False)
    (stage / "lushi").mkdir()
    source_hashes = {}
    for path in details["files"]:
        relative = path.relative_to(ROOT)
        shutil.copy2(path, stage / relative)
        source_hashes[relative.as_posix()] = sha256(path)
    hook = stage / "windowed_streams.py"
    hook.write_text("import os, sys\nif sys.stdout is None: sys.stdout = open(os.devnull, 'w', encoding='utf-8')\n"
                    "if sys.stderr is None: sys.stderr = open(os.devnull, 'w', encoding='utf-8')\n", encoding="utf-8")
    from tools.build_client_native import compile_modules

    print(f"Compiling {len(NATIVE_MODULES)} native extensions for {build_id}", flush=True)
    compiled = compile_modules(stage, work, NATIVE_MODULES)
    spec_path = native_spec(stage, work, hook, compiled)
    command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--distpath", str(work / "out"),
               "--workpath", str(work / "pyinstaller"), "--log-level", "WARN", str(spec_path)]
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(stage)
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PYINSTALLER_CONFIG_DIR"] = str(work / "cache")
    flags = subprocess.CREATE_NO_WINDOW
    print(f"Building {build_id}", flush=True)
    with (work / "build.log").open("w", encoding="utf-8") as log:
        result = subprocess.run(command, cwd=stage, env=environment, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=flags, timeout=900)
    if result.returncode:
        raise RuntimeError(f"PyInstaller failed; see {work / 'build.log'}")
    output = work / "out/LushiLocal"
    audit_vc_runtime(output, stage_missing=True)
    (output / "license-config.json").write_text(json.dumps(details["public_config"], indent=2), encoding="utf-8")
    (output / "runtime").mkdir(exist_ok=True)
    shutil.copy2(details["cards"], output / "runtime/cards.json")
    activation_instructions = (
        "本包的联网激活连接同一台电脑上的授权服务。异机使用下方离线授权流程。\n"
        if local_server(details["public_config"]["server_url"]) else
        "也可在「授权激活」页输入发行方给出的激活码，联网激活当前电脑。\n"
    )
    (output / "使用说明.txt").write_text(
        "炉石本地托管客户端\n\n"
        "适用于带系统媒体组件的 Windows 10/11 x64。把 ZIP 完整解压到可写目录，双击 LushiLocal.exe。\n"
        "包内附带 Python、OCR 模型、公开卡牌库和应用所需的 Visual C++ DLL。\n"
        "Windows 模式使用已安装并登录的国服炉石客户端。在设置中选择对应的游戏安装目录。\n"
        "安卓模式需要同机的 MuMu 12 和模拟器中的炉石。选择已运行的实例后启用游戏日志，并重启对应的炉石。\n"
        "首次在「授权激活」页复制设备编号给发行方。收到此设备的 .lushi-license 后点击「导入离线授权」。\n"
        + activation_instructions +
        "本机授权有效期以控制台“授权激活”页为准。运行中按 F8 停止。\n"
        "本机租约和运行记录保存在 runtime。bundle-check.json 记录 OCR、依赖和签名自检结果。\n"
        "build-manifest.json 保存原始发行文件的 SHA-256，用于核验文件完整性。\n",
        encoding="utf-8")
    audit = audit_bundle(output, protected=True)
    print("Running frozen OCR / cryptography self-check (no UI)", flush=True)
    check_environment = os.environ.copy()
    for key in ("PYTHONPATH", "PYTHONHOME", "TCL_LIBRARY", "TK_LIBRARY", "TCLLIBPATH", "VIRTUAL_ENV", "CONDA_PREFIX"):
        check_environment.pop(key, None)
    windows = Path(os.environ["SystemRoot"])
    check_environment["PATH"] = os.pathsep.join((str(windows / "System32"), str(windows)))
    checked = subprocess.run([str(output / "LushiLocal.exe"), "--bundle-check", "--check-output", str(output / "bundle-check.json")],
                             cwd=output, env=check_environment, creationflags=flags, timeout=180)
    if checked.returncode or not (output / "bundle-check.json").is_file():
        raise RuntimeError(f"Frozen bundle check failed; inspect {output / 'bundle-check.json'}")
    check = json.loads((output / "bundle-check.json").read_text(encoding="utf-8"))
    if not check.get("ok") or not check.get("frozen"):
        raise RuntimeError(f"Frozen bundle check failed: {check.get('error', 'no success result')}")
    # Re-audit after execution to ensure even self-check did not emit a local lease.
    audit_bundle(output, protected=True)
    manifest = {"schema": 1, "build_id": build_id, "version": details["version"],
                "built_at_utc": datetime.now(timezone.utc).isoformat(), "python": sys.version.split()[0],
                "distribution": "Windows onedir windowed local client", "issuer_public_key_sha256": details["issuer_pin"],
                "source_sha256": source_hashes, "audit": audit, "self_check": "bundle-check.json",
                "code_protection": CODE_PROTECTION,
                "dependencies": {name: importlib.metadata.version(name) for name in
                                  ("pyinstaller", "pyinstaller-hooks-contrib", "Cython", "ziglang", "Pillow", "numpy", "rapidocr_onnxruntime",
                                   "onnxruntime", "opencv-python", "cryptography")}, "files": file_manifest(output)}
    (output / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    verify(output)
    # Both resolved paths are checked before moving the generated directory.
    if not output.resolve().is_relative_to(work.resolve()) or not destination.resolve().is_relative_to(ROOT.resolve()):
        raise RuntimeError("Unexpected final build paths")
    destination.parent.mkdir(exist_ok=True)
    output.rename(destination)
    result = verify(destination)
    result.update(archive_client(destination))
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return destination


def main():
    parser = argparse.ArgumentParser(description="Build the client-only Windows distribution")
    parser.add_argument("--plan", action="store_true", help="Validate inputs and show the whitelist without building")
    parser.add_argument("--verify", type=Path, help="Verify a pristine distribution against its manifest")
    parser.add_argument("--license-server-url", help="Public HTTPS endpoint for recipient activation")
    args = parser.parse_args()
    if args.verify:
        if args.license_server_url is not None:
            parser.error("--license-server-url applies to builds and --plan")
        print(json.dumps(verify(args.verify), ensure_ascii=False))
    elif args.plan:
        value = inputs(args.license_server_url)
        print(json.dumps({"version": value["version"], "client_files": [p.relative_to(ROOT).as_posix() for p in value["files"]],
                          "code_protection": CODE_PROTECTION, "native_modules": NATIVE_MODULES,
                          "excluded": EXCLUDES, "public_card_count": value["card_count"],
                          "issuer_public_key_sha256": value["issuer_pin"], "license_server_url": value["public_config"]["server_url"],
                          "local_activation_only": local_server(value["public_config"]["server_url"]),
                          "build_executed": False}, ensure_ascii=False, indent=2))
    else:
        build(args.license_server_url)


if __name__ == "__main__":
    main()
