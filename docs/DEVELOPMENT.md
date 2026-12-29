# 开发、打包与发版说明

本文档面向开发者与维护者，汇总源码运行、测试验收、独立便携版构建与 GitHub 发版规范。普通玩家请直接查看 [README.md](../README.md)。

## 1. 运行环境与目录结构

- **开发环境**：Windows 10 / 11，Python 3.13（项目使用系统内已安装的简体中文 WinRT OCR 语言包与微软雅黑字体）
- **核心模块**：
  - `overlay_app.py` / `ui_theme.py` / `hud_ui.py`：主面板与 PRTS 工业战术视觉系统
  - `lcu_client.py` / `runtime.py` / `mmr_estimator.py`：LCU / Live Client Data（`127.0.0.1:2999`）监听与隐藏分估算
  - `team_hud.py` / `layered_hud.py` 复用选人查询结果。Pillow 绘制 RGBA，预乘为 BGRA 后通过 UpdateLayeredWindow 呈现，失败时恢复 Tk 色键。
  - `augment_scanner.py` / `ocr_worker/` / `card_overlay.py` 负责本地 WinRT OCR 与卡下穿透徽章。
  - `playstyles.py` / `recommender.py`：173 位英雄流派体系与差异化海克斯推荐
  - `shop.py` / `shop_ui.py`：商店 CV 快筛 + WinRT OCR 上下栏语义终审与出装侧栏
  - `post_game.py` / `post_game_ui.py`：赛后多源结算解析与战犯统计弹窗
  - `bench_sniper.py` / `bench_events.py` / `bench_runtime.py` / `bench_ui.py`：海斗替补席抢英雄（默认关闭）
  - `tft_data.py` / `tft_guide.py` / `tft_scanner.py`：云顶之弈（标准 / 双人）攻略与符文识别
  - `game_version.py` / `data_engine.py` / `data_updates.py` / `cache_storage.py`：版本检测与离线快照热更新
  - `portable_update.py` / `launcher/`：便携版 GitHub Release 校验与热更新器

源码运行前可用 `pwsh -NoProfile -File ./ocr_worker/build.ps1` 编译工作进程。编译使用系统 .NET Framework 4 的 csc 和 WinMetadata，生成的 `assets/WinRTOcrWorker.exe` 不入库。缺失或启动失败时自动回退到 `winrt_ocr.ps1`。批量请求和响应都是 UTF-8 单行 JSON，`images` 为 Base64 PNG 数组，`texts` 按图片顺序保留文字和换行。

## 2. 运行回归测试

测试时请使用隔离的临时 `LOCALAPPDATA`，避免改写本机真实设置，并提前关闭占用 `F6` / `F7` / `F8` / `F10` 的程序：

```powershell
$env:PYTHONUTF8 = '1'
$env:LOCALAPPDATA = Join-Path $env:TEMP ('mayhem-tests-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $env:LOCALAPPDATA | Out-Null
pwsh -NoProfile -File ./ocr_worker/build.ps1
python -m unittest discover -v
```

- 选卡和云顶演示测试默认采集屏幕。在非输入桌面上，Windows 不提供屏幕截图，测试会读取 Tk 画布中实际绘制的演示卡片，交给原有 WinRT OCR 识别，并在日志中标明。
- 仓库内置海斗 `seq 24 / 25` 清单供回归对比，运行基线为最新海斗快照与云顶缓存。
- 单独复现云顶中文实拍 OCR 回放：

```powershell
python -m unittest tests.test_tft.TFTWinRTTests.test_public_chinese_gameplay_capture_replay -v
```

## 3. 构建独立便携版与冒烟验收

`build_portable.ps1` 在临时虚拟环境安装打包依赖，重新编译更新器与 OCR 工作进程。工作进程必须放在 `assets/` 下，旧更新器会拒绝未知的顶层文件。正式构建成功后会将旧 ZIP 移入回收站。请事先在仓库外暂存上版 ZIP，供跨版本验收使用。

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File ./build_portable.ps1
./tests/smoke_portable.ps1
./tests/smoke_portable.ps1 -FromArchive "$env:TEMP/LOL海克斯大乱斗助手_便携版_v1.9.zip"
Get-FileHash -Algorithm SHA256 './dist/LOL海克斯大乱斗助手_便携版_v1.9.1.zip'
```

## 4. Git 与 GitHub 发版规范

1. `main` 分支保持可发布状态；提交遵循 `feat:` / `fix:` / `test:` / `docs:` / `chore:` 前缀，不提交 `dist/`、临时截图或 `.write.lock`。
2. 正式发版前同步 `portable_update.py`、`build_portable.ps1`、`tests/smoke_portable.ps1`、`README.md` 与 [CHANGELOG.md](../CHANGELOG.md) 中的版本号，跑满全套单元测试。
3. 提交并打带注释标签 `vX.Y.Z`（已发布标签不移动），推送主分支与标签：

```powershell
git tag -a vX.Y.Z -m "Release vX.Y.Z"
git push --atomic origin main refs/tags/vX.Y.Z
```

4. 在 GitHub Releases 建立草稿，上传 `LOL-ARAM-Mayhem-Helper_Portable_v1.9.1.zip`，核对文件名、字节数与 SHA-256 后发布为正式版。跨版本测试从 Git 读取 v1.9 更新器源码，仅用本地 ZIP 模拟网络响应，再运行旧便携包内的更新器验证替换和重启。

## 5. 数据口径与诊断排查

- **海斗隐藏分估算**：按客户端近期海斗（队列 `2400` / `KIWI`）记录去重并剔除重开，使用平滑胜率 `(胜场 + 6) / (场次 + 12)` 结合单排段位先验估算，仅供对局参考，不读取 Riot 官方隐藏分。
- **识别诊断包**：在「演示与设置 → 保存识别诊断包」可导出最近一次选卡、选人与商店检测指标（保存于 `%LOCALAPPDATA%\ARAMMayhemHelper\诊断`；低完整性环境下回退至 `LocalLow`）。
