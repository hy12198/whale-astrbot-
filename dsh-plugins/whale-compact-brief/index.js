export const name = 'whale-compact-brief'
export const inject = ['systemPrompt']

// Same intent as dsh-smart-compact's own briefing, but added as a
// PromptPresentation section (the only way text reaches the system prompt on
// DSH 0.2.x). Kept short so it costs little every turn.
const BRIEFING = [
  '[dsh-smart-compact] 本会话的上下文窗口由 dsh-smart-compact 管理：接近预算线（约 0.3×窗口）会自动无损换窗，旧内容不丢，可用 ctx_history 逐字回查。',
  '- 换窗前先把目标、已定决策、下一步、细节在哪写进 ctx_notes；新窗口先读 ctx_notes，再用 ctx_history 核对。',
  '- 长任务开始前或话题切换时：先写 ctx_notes，再调 new_context 主动换窗。',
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
