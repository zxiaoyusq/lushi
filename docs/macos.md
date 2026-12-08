# Apple 芯片 Mac 预览版

目标系统为 M 系列 Mac、macOS 14 或更新版本，使用战网安装的 macOS 炉石客户端和简体中文游戏界面。控制台接入休闲、标准天梯、狂野天梯和普通竞技场，使用与 Windows 版相同的卡牌资料、合法动作核对和战绩记录。

## 首次使用

1. 完整解压 [Mac 预览版 ZIP](../dist/LushiLocal-macOS-arm64-preview-0.3.3.zip)，把 `LushiLocal.app` 移到「应用程序」，再打开。包内自带运行环境、中文 OCR 模型和卡牌库。
2. 从战网启动炉石并登录。在控制台确认「运行设备」为「macOS 客户端」。若未找到游戏，在「设置」中选择包含 `Hearthstone.app` 的文件夹，例如 `/Applications/Hearthstone`。
3. 点「启用游戏日志」，完全退出并重新打开炉石。进入套牌页，在控制台刷新卡组。
4. 先点「只读观察」。第一次读取画面时，按系统提示允许屏幕录制。若系统要求重新启动，请重新打开控制台。对战时还需要「辅助功能」权限以操作鼠标，以及「输入监控」权限以响应全局 F8。[Apple 辅助功能权限说明](https://support.apple.com/zh-cn/guide/mac-help/mh43185/mac)
5. 在「授权激活」页复制这台 Mac 的设备编号，向发行方获取并导入对应的 `.lushi-license`。已签发的全期离线凭证可用到授权到期。更换电脑后，发行方可按原授权的剩余期限签发新设备凭证。
6. 选择模式和游戏中已有的卡组，例如「休闲对战」与「快攻瞎」，把目标局数设为 1，点「开始对战」。运行时保持游戏窗口可见。可随时按 **F8** 或点控制台「停止」。键盘顶排控制媒体时，请按 **Fn + F8**。

程序在 `~/Library/Application Support/LushiLocal/` 保存设置和授权，战绩及诊断截图保存在其中的 `runtime/`。游戏日志配置位于 `~/Library/Preferences/Blizzard/Hearthstone/log.config`，启用日志时会保留此前的配置。

## 验证范围

开发机运行 Windows。自动化测试覆盖 macOS 安装与日志目录、离线授权的设备识别、中文图像识别、Retina 坐标、窗口失焦或被遮挡、鼠标拖动中止，以及只读模式对输入的限制。Mac 实机的系统权限弹窗、游戏窗口截图和从匹配到结算的完整一局均待验证。这个预览包尚未办理 Apple Developer ID 签名和公证。

本次全量回归通过 2,075 项。交付的 ZIP 内含 24 个 ARM64 客户端模块，已核对启动器的本地签名、应用资源清单和嵌入依赖，完整解压校验通过。下载后可用 `shasum -a 256 LushiLocal-macOS-arm64-preview-0.3.3.zip` 核验文件。[预览包 SHA-256](../dist/LushiLocal-macOS-arm64-preview-0.3.3.zip.sha256)

在目标 Mac 上可用随包程序进行自检。第一条命令会实际加载本机 OCR、卡牌库及验签模块，写出 `~/Library/Application Support/LushiLocal/bundle-check.json`。第二条会打开并关闭控制台。两项都可以在启动炉石前运行。

```sh
/Applications/LushiLocal.app/Contents/MacOS/LushiLocal --bundle-check
/Applications/LushiLocal.app/Contents/MacOS/LushiLocal --smoke-test
```

## 在 Mac 上从源码启动

可用带 Tk 的 ARM64 Python 3.11 在项目根目录运行以下命令。[Python 的 macOS 安装说明](https://docs.python.org/3/using/mac.html)

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements-macos.txt
.venv/bin/python run.py
```

运行 `.venv/bin/python run.py --smoke-test` 检查控制台。配置好游戏目录后，`.venv/bin/python -m lushi diagnose` 会保存一次只读诊断截图和场景识别结果。
