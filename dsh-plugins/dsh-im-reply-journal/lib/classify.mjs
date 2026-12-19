/**
 * A text reply may be retried automatically only when iLink's own API said
 * `network-error`: the HTTP request completed without receiving any response.
 * Any other outcome either did reach the provider or cannot be proven not to
 * have reached it; those rows stop instead of risking a duplicate.
 */
export function classifySendFailure(error, { signal, fetchAttempts = 0 } = {}) {
  const code = typeof error?.code === 'string' ? error.code : ''
  if (code === 'network-error') {
    return { kind: 'retryable', outcome: 'network-error', retryable: true }
  }
  if (signal?.aborted || error?.name === 'AbortError' || code === 'ABORT_ERR') {
    if (fetchAttempts === 0) {
      return { kind: 'retryable', outcome: 'aborted-before-send', retryable: true }
    }
    return { kind: 'uncertain', outcome: 'aborted-during-send', retryable: false }
  }
  if (code === 'timeout' || code === 'invalid-response') {
    return { kind: 'uncertain', outcome: code, retryable: false }
  }
  if (code === 'http-error' || code === 'send-rejected') {
    return { kind: 'dead', outcome: code, retryable: false }
  }
  return { kind: 'uncertain', outcome: code || 'unknown', retryable: false }
}

export function shouldJournalText(text) {
  if (typeof text !== 'string' || !text.trim()) return false
  // The bridge sends this fixed diagnostic after a failed delivery. Retrying it
  // in a loop would produce noise and could arrive after the recovered answer.
  if (text.includes('错误码：') && text.includes('；参考号：')) return false
  if (text.includes('微信发送诊断：')) return false
  if (text.includes('CHANNEL_DELIVERY_UNCERTAIN')) return false
  return true
}
