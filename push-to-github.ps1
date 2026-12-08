# 把鲸鲸新家推到 GitHub（选 B：你自己跑）
#
# 前提：
#   1. 你已经在 https://github.com/new 建好仓库，名字填 whale-astrbot
#      不要勾 README / .gitignore / license（保持空仓库）
#   2. 首次 push 会弹窗让你登录 GitHub（Git Credential Manager）
#
# 用法：右键这个文件 → 使用 PowerShell 运行；或在 pwsh 里执行
#   pwsh -NoProfile -File D:\whale-astrbot\push-to-github.ps1

$ErrorActionPreference = 'Stop'
$git = 'E:\Git\Git\bin\git.exe'
$repo = 'https://github.com/hy12198/whale-astrbot-.git'

Set-Location 'D:\whale-astrbot'
Write-Host "=== 当前提交 ===" -ForegroundColor Cyan
& $git log --oneline -1

Write-Host "=== 配置 remote ===" -ForegroundColor Cyan
& $git remote remove origin 2>$null
& $git remote add origin $repo
& $git remote -v

Write-Host "=== 推送（首次会弹登录窗口）===" -ForegroundColor Cyan
& $git push -u origin main

Write-Host "=== 完成 ===" -ForegroundColor Green
& $git log --oneline -1
Write-Host "仓库地址：https://github.com/hy12198/whale-astrbot-"


