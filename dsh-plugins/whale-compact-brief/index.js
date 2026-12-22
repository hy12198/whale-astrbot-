export const name = 'whale-compact-brief'
export const inject = ['systemPrompt']

// Same intent as dsh-smart-compact's own briefing, but added as a
// PromptPresentation section (the only way text reaches the system prompt on
// DSH 0.2.x). Kept short so it costs little every turn.
const BRIEFING = [
  '[dsh-smart-compact] 本会话的上下文窗口由 dsh-smart-compact 管理：thresholdRatio=0.9，但受 256k 回答预留限制，实际在约 78.4 万 tok（usable wall 792,576 − 8192）强制无损换窗，旧内容不丢，可用 ctx_history 逐字回查。',
  '- 换窗前先把目标、已定决策、下一步、细节在哪写进 ctx_notes；新窗口先读 ctx_notes，再用 ctx_history 核对。',
  '- 长任务开始前或话题切换时：先写 ctx_notes，再调 new_context 主动换窗。',
  '- 若连续出现 2 次非本插件的 LLM 摘要压缩，会自动强制一次无损换窗兜底（trigger=foreign-insurance）。',
  '- get_context_remaining 可随时看剩余预算。',
].join('\n')

export function apply(ctx) {
  ctx.systemPrompt.section({
    name: 'whale-compact-brief',
    order: 4200,
    text: BRIEFING,
    interpolate: false,
  })
}
