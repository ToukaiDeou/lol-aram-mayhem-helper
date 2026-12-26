@echo off
chcp 65001 >nul
start "" /D "%~dp0" "E:/ComfyUI-aki-v3.2/python/pythonw.exe" "%~dp0overlay_app.py"
