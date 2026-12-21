# whale-bridge

鲸鲸微信桥接（重写版）。设计稿见 `D:\whale-astrbot\docs\桥接架构设计.md`。

## 分层

```
微信客户端 ←→ Driver（UIA/DB）←→ Inbox/Outbox ←→ Transport（HTTP）←→ relay
```

铁律：`services/` 只依赖接口；UIA/PyWin32 只出现在 `drivers/uia/`；`main.py` 是唯一装配点。

## 里程碑

- M0 骨架（当前）：config / clock / models / core / Fake 驱动，单测通过
- M1 Inbox：读库 + 水位 + 去重 + 合并
- M2 Transport + Outbox：发文字 + 回读确认
- M3 媒体 / 语音 / 表情包
- M4 Supervisor + 自愈 + 心跳
- M5 灰度切换 + 旧桥接退役

## 测试

```powershell
D:\whale-astrbot\venv\Scripts\python.exe -m pytest -q
```
