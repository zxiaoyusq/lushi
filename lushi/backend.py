"""Resolve the selected game's device and log source without touching other clients."""
from pathlib import Path

from .config import DATA, enable_logs


def list_mumu_instances(config):
    from .mumu import list_running_instances
    return list_running_instances(config.mumu_dir)


def open_mumu(config):
    from .mumu import MuMuDevice
    return MuMuDevice.connect(config.mumu_dir, config.mumu_index)


def arena_data_root(config, data_root=DATA) -> Path:
    if getattr(config, "backend", "windows") == "mumu":
        from .mumu_logs import mirror_install_dir
        return mirror_install_dir(config.mumu_index, data_root=data_root)
    return Path(data_root)


def deck_install(config, *, sync=False) -> str:
    if getattr(config, "backend", "windows") == "macos":
        from .config import mac_install_root
        return str(mac_install_root(config.install_dir))
    if getattr(config, "backend", "windows") != "mumu":
        return config.install_dir
    if sync:
        from .mumu_logs import MuMuLogs
        mirror = MuMuLogs(open_mumu(config))
        mirror.sync()
        return str(mirror.install_dir)
    return str(arena_data_root(config))


def enable_backend_logs(config) -> str:
    if config.backend == "mumu":
        from .mumu_logs import MuMuLogs
        mirror = MuMuLogs(open_mumu(config))
        path = mirror.enable_logs()
        return f"MuMu 实例 {config.mumu_index} 的炉石日志已配置。下次启动安卓炉石时生效。\n{path}"
    platform_name = "macOS" if config.backend == "macos" else "Windows"
    return f"日志设置已写入 {enable_logs()}。请重启 {platform_name} 炉石使设置生效。"
