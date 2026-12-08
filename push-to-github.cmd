@echo off
chcp 65001 >nul
cd /d D:\whale-astrbot
echo ========================================
echo  推送鲸鲸新家到 GitHub
echo ========================================
echo.
pwsh -NoProfile -ExecutionPolicy Bypass -File "D:\whale-astrbot\push-to-github.ps1"
echo.
echo ========================================
echo  结束。按任意键关闭窗口。
echo ========================================
pause >nul
