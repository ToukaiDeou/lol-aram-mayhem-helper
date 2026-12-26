# 仓库维护

- 用 PowerShell 7 和指定 Python，勿往共享 Python 安装依赖。测试使用独立临时 LOCALAPPDATA。
- 每次迭代按功能提交，发布前在 main 更新 README.md、CHANGELOG.md，核对离线清单、对象和历史回归样本，运行全套测试。
- 正式版从干净提交创建带注释的 vX.Y 标签，再运行 build_portable.ps1 和 tests/smoke_portable.ps1。不要移动已发布标签。
- 不提交 dist/。成功发布后默认只留当前便携目录和 ZIP，打包失败时保留上个可用包。详见 README.md「版本与 Git 维护规范」。
