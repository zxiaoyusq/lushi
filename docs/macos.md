# Apple 芯片 Mac 预览版

目标系统为 M 系列 Mac、macOS 14 或更新版本，使用战网安装的 macOS 炉石客户端和简体中文游戏界面。控制台接入休闲、标准天梯、狂野天梯和普通竞技场，使用与 Windows 版相同的卡牌资料、合法动作核对和战绩记录。

## 首次使用

1. 使用源码时，按下方「在 Mac 上从源码启动」准备环境。若已取得 Mac 预览版 ZIP，完整解压后把 `LushiLocal.app` 移到「应用程序」再打开。预览包自带运行环境、中文 OCR 模型和卡牌库。以下权限按钮和点击测试需要包含本次修改的版本。
2. 从战网启动炉石并登录。在控制台确认「运行设备」为「macOS 客户端」。若未找到游戏，在「设置」中选择包含 `Hearthstone.app` 的文件夹，例如 `/Applications/Hearthstone`。
3. 点「启用游戏日志」，完全退出并重新打开炉石。进入套牌页，在控制台刷新卡组。
4. 在「运行控制」查看「系统权限」。只读观察需要屏幕录制。自动操作另需辅助功能来控制鼠标，以及输入监控来响应全局 F8。点缺失的权限或按对应的 ⌘1、⌘2、⌘3 可打开系统提示。授权后回到控制台查看结果，若系统提示重启或状态未更新，请退出并重新打开同一个应用。[Apple 辅助功能权限说明](https://support.apple.com/zh-cn/guide/mac-help/mh43185/mac)
5. 点控制台右上角的授权状态，进入「授权激活」页。复制这台 Mac 的设备编号，向发行方获取并导入对应的 `.lushi-license`。导入后有成功或失败提示，可在本页复查状态与到期时间。已签发的全期离线凭证可用到授权到期。更换电脑后，发行方可按原授权的剩余期限签发新设备凭证。
6. 可选用「测试点击（仅大厅）」或 ⌘4 验证操作。每次只尝试一次，能从「点击开始」进入游戏、关闭识别明确的启动通知，或从主菜单打开竞技模式大厅。程序会核对跳转结果并停止，不发起匹配或使用通票。
7. 选择模式和游戏中已有的卡组，例如「休闲对战」与「快攻瞎」，把目标局数设为 1，点「开始对战」。运行时保持游戏窗口可见。可随时按 **F8** 或点控制台「停止」。键盘顶排控制媒体时，请按 **Fn + F8**。

程序在 `~/Library/Application Support/LushiLocal/` 保存设置和授权，战绩及诊断截图保存在其中的 `runtime/`。游戏日志配置位于 `~/Library/Preferences/Blizzard/Hearthstone/log.config`，启用日志时会保留此前的配置。

## 验证范围

2026 年 12 月 12 日，Apple 芯片 Mac 上的本机开发版已验证三项系统权限、离线授权导入、炉石窗口截图、启动通知和大厅点击。游戏数据版本为 37201，实机读取了 `Decks.log`、`Arena.log` 和 `Power.log`。临时练习测试在同一局电脑对战中核对了换牌、出牌、攻击和结束回合。未验证真人匹配或消耗通票的流程。练习测试入口不随客户端提供。

系统权限跟随实际启动的应用。请从同一个入口启动控制台，切换到终端或另一份应用后应重新检查权限。本机开发版有独立的授权和数据目录。预览包需要单独验收，尚未办理 Apple Developer ID 签名和公证。

实测在 960 × 600 的游戏区域中，「结束回合」比旧的固定点击位置偏右。macOS 现在会在点击和重试前重新读取按钮位置，并校验仍为己方回合。若识别结果不唯一，程序会停止输入。窗口失焦、移动或点击位置被其他窗口挡住时也会暂停。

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
./start-macos.command
```

初始化后也可在访达双击 `start-macos.command`。运行 `./start-macos.command --smoke-test` 检查控制台。`.venv/bin/python -m lushi check` 会报告安装目录、客户端数据版本和本次启动的日志状态。游戏大厅可能还没有 `Power.log`。

可在控制台点「启用游戏日志」，也可在项目目录运行 `.venv/bin/python -m lushi enable-logs`。配置写入后，完全退出炉石，再从战网重新打开。

配置好游戏目录及屏幕录制权限后，`.venv/bin/python -m lushi diagnose` 会保存一次只读诊断截图和场景识别结果。
