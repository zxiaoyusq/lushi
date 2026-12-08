# Repository Guidelines

## 项目结构

`run.py` 启动 Windows 上的 Tkinter 控制台。`lushi/` 包含客户端，`engine.py` 编排流程，`logs.py` 与 `state.py` 维护战局，`vision.py` 与 `driver.py` 负责识别和输入，`policy.py` 与 `arena.py` 负责决策和竞技场流程。`license_server/` 提供授权服务，`tools/` 存放构建和授权管理脚本，`docs/` 记录架构和验收。测试及其截图、日志和状态样本位于 `tests/` 与 `tests/fixtures/`。

## 本地运行、测试与构建

在仓库根目录用 Windows PowerShell 执行。需要 Python 3.10 或以上版本。

```powershell
python -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r requirements-dev.txt
& $py run.py
& $py -m pytest -q
& $py run.py --smoke-test
& $py -m pip install -r requirements-build.txt
& $py tools\build_client.py --plan
& $py tools\build_client.py
```

## 如果任务可以并行，就尽量使用子Agent加速任务
