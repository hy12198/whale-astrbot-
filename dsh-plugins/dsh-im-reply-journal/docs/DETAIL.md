# 微信回复补发

这个本地 bundle 是对 `@xmanrui/dsh-im` 5.14.1 的 C-21 兜底：文本回复在调用 iLink `sendmessage` 前写入持久 journal；遇到明确的 `network-error` 时保留为 `pending`，由后台按指数退避补发。DSH 重启后，仍在 `pending` 的行会继续补发。

## 启用期间发生了什么

- 本 bundle 的 patch 会禁用原来的 `xmanrui-dsh-im` 宿主行，并插入 `whale-dsh-im` 行。
- 新行复用原 bundle 的客户端界面与大部分宿主逻辑，只把微信通道的 `Runtime` 换成带 journal 的版本。它仍会创建 `dshIm` 服务和其它通道。
- 原行在 profile patch 里的 `replyTimeoutMs` 对本行不再生效；本 bundle 的行目前把 `replyTimeoutMs` 设为 `1800000`（30 分钟，沿用 C-9）。要改这个值，请改 `whale-dsh-im` 行的配置。
- 删除/禁用本 bundle 后，原 `xmanrui-dsh-im` 行会恢复，行为回到官方实现。

## 状态文件

每个微信账号一份：

```text
%DSH_HOME%\integrations\dsh-weixin\accounts\<botId>\reply-journal.json
```

状态只有三种：

- `pending`：尚未确认送达，后台会继续重试；
- `sent`：收到成功响应；
- `dead`：不再自动发送。`outcome` 会说明原因，例如 `uncertain`、`send-rejected`、`exhausted`、`process-restarted`。

`lastOutcome`、`attempts`、`totalFetchAttempts`、`lastTryFetchAttempts`、`lastError` 用于排查。一次“周期”内 iLink 官方 API 仍可能对 `network-error` 做 400ms/1200ms 两次内部重试，所以 `attempts` 不是 HTTP 次数。

## 重试边界

- 只有 iLink 明确返回 `network-error`（没有拿到任何 HTTP 响应）才自动重试。
- `timeout`、`invalid-response`、`http-error`、`send-rejected` 以及其他未知错误都直接进入 `dead`，不自动重发，避免把“可能已送达”的消息发两遍。
- 如果 DSH 在发送进行中退出，下次启动会把该行标成 `dead/uncertain`，不自动重试。
- 后台补发只会补一次“成功”；但 iLink 不按 `client_id` 去重，网络错误发生前如果服务端其实已经收到请求，仍存在官方实现同样承认的重复风险。
- 宿主在一次发送失败后会重发同一条回复；每次重发都会调用 `sendText`。因为 iLink 不按 `client_id` 去重，**同一份回复只能有一条 journal**：`sendInitial` 先按 `(toUserId, contextToken, text)` 在 10 分钟内查重——命中 `pending` 就返回“已排队”由后台补发、命中 `sent` 直接返回原回执、命中 `dead` 抛出原错误且绝不重发。2026-12-19 17:26 真实事故里宿主连试三次、各建一条并都发了出去（同一答案三条），就是缺这道查重；已修并加测试。
- **跨 contextToken 的同一答案（C-32）**：宿主对两条入站消息会各换一个 contextToken，但可能投递同一份最终答案（2026-12-22 19:33:30/31 两条同文 `sent`，token 只差 0.8s，微信收到两条）。`findDuplicate` 另加一条：同收件人 + 同文本 + 同 kind，在 **2 分钟**内若已有 `pending`/`sent` 行（contextToken 不同也算）就当作同一条回复；`dead` 不跨 token 合并（新入站允许重新尝试）；无 contextToken 的主动发送不参与。
- 失败诊断消息（含 `错误码：…；参考号：…` 或 `微信发送诊断：`）不进入 journal，避免补发循环和补发后紧跟一条过期失败提示。
- 只覆盖文本回复；图片/文件发送不在此 journal 内。

## 手动确认

`dead` 行不会自动重发。先到微信聊天里确认是否已经收到；若确认没收到，需要在 DSH 停止/重启后把该行改回 `pending`（必要时清空 `nextAttemptAt`）再启动 DSH，让后台重新处理。不要直接在运行中的 DSH 外改文件，避免与内存中的状态竞争。

## 查看状态

`tools/show-journal.mjs` 可以列出 journal（默认读取 `%DSH_HOME%` 下微信账号目录）。例如在本机用 DSH 自带 Node 运行：

```powershell
$env:ELECTRON_RUN_AS_NODE = '1'
& 'D:\DeepSeekHarness\deepseekarness\DeepSeek Harness.exe' 'D:\whale-astrbot\dsh-plugins\dsh-im-reply-journal\tools\show-journal.mjs'
```

## 兼容性与边界

- `@xmanrui/dsh-im@5.14.1` 的 `createWeixinApi()` 返回 `Object.freeze()` 过的对象。不要用 `Proxy` 改它的属性——`notifyStart` 等只读且不可配置，`get` trap 返回绑定函数会触发 Proxy 不变量错误。本 bundle 改为新建对象复制并绑定官方方法，只替换 `sendText`。如果以后升级 `dsh-im`，先跑 `test/scoped-api.test.mjs`。
- 如果 `runtime.start()` 失败，本 bundle 会把错误栈写到账号目录的 `start-error.log`；正常启动不会写这个文件。它可能帮助定位上游结构变化，但要注意文件里含 botId 和调用上下文。
- 本 bundle 针对 `@xmanrui/dsh-im@5.14.1` 的内部模块结构编写；它会直接解析已安装包里的 `lib/index.js`、`plugin-src/host/channels/weixin/index.mjs` 和 `src/channels/weixin/*.mjs`。上游若改动这些内部路径，本 bundle 会在启动时报错，原行又处于禁用状态，因此升级 `dsh-im` 前请先确认本 bundle 仍能启动，或先移除本 bundle。
- 如果上游版本后来自带持久补发，请移除本 bundle，改用上游能力并重新启用原行。
- 本地 journal 保存回复正文、目标用户和上下文 token，敏感程度与 dsh-im 自身的账号 `state.json` 相同。
