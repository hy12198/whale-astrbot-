# 换窗提醒（whale-compact-brief）

## 做什么

在系统提示里加一节 `[dsh-smart-compact]` 简报（`ctx_notes` / `ctx_history` / `new_context` / `get_context_remaining` 的用法），让模型知道「换窗前先写交接笔记」。

## 为什么需要

`dsh-smart-compact@0.6.3` 自带的简报 / 25·50·75% / grace / wall 提醒走 `system-prompt/assemble`，把文本追加到 `assembled.system`。DSH 0.2.2 的 `PromptPresentation` 只有 `sections` / `contexts` / `variables` 三个字段（`assembled.system` 不存在），插件的 `appendTo()` 返回 `null`，只写日志。实测本会话 12 条 `system/message` 里没有任何 `[dsh-smart-compact]` 文本，而 `engine-state.json` 的 `reminderObserved` 仍计 `briefed=1 / tiers=1 / grace=1`（计数在追加之前）。

本插件不替换 `dsh-smart-compact`，只补**简报**：用 `ctx.systemPrompt.section()`（DSH 0.2.x 支持的正式入口）注册一节静态文本，`order: 4200`（在工具段之后、`TOOLS_SDK` 之前）。

## 边界（如实说）

- 只补简报；原插件的 25/50/75% 分级提醒、grace/wall 提醒仍然不会到模型（它们依赖预算测量和原插件内部状态）。模型可以自己调 `get_context_remaining` 看预算。
- 如果以后 `dsh-smart-compact` 升级修好了自己的提醒，本插件会重复出现简报——届时删掉这个 bundle 即可。
- 这是 C-31 的临时补丁；计划表见 `docs\工作计划.md` 的 C-31 行。

## 安装 / 卸下

- 已随 `D:\whale-astrbot\dsh-plugins\whale-compact-brief` 放在仓库里，通过 DSH 的 `plugin_manager install_bundle` 安装到 profile（link）。
- 卸下：Plugin Manager 里移除该 bundle，或 `plugin_manager remove_bundle`。不会影响 `dsh-smart-compact` 本身。

## 验证

- 安装后新回合的 `system/message` 应出现 `[dsh-smart-compact]` 文本（此前为 0 条）。
- `engine-state.json` 的 `engineMounted/armedAt` 不受影响（本插件不动引擎）。
