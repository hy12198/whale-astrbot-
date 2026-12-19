import { classifySendFailure } from './classify.mjs'

/**
 * Owns the durable Weixin text outbox.
 *
 * `sendInitial` runs in the normal reply path: it persists the reply before the
 * first network call, keeps the outcome, and rethrows the original error so the
 * upstream bridge keeps its existing failure diagnostics. `runPendingOnce` is
 * the background half that resumes rows after a temporary network failure or
 * after DSH restarts.
 */
export function createReplyRetryManager({
  journals,
  textSender,
  credentials,
  logger = console,
  baseDelayMs = 2_000,
  maxDelayMs = 10 * 60_000,
  maxAttempts = 30,
  pollIntervalMs = 2_000,
  now = () => Date.now(),
} = {}) {
  if (!journals) throw new TypeError('journals is required')
  if (!textSender || typeof textSender.sendText !== 'function') throw new TypeError('textSender is required')

  let timer = null
  let stopped = false
  let tickRunning = false
  const activeControllers = new Set()

  function backoff(attempts) {
    const exponent = Math.max(0, Math.min(30, (Number(attempts) || 1) - 1))
    return Math.min(maxDelayMs, baseDelayMs * 2 ** exponent)
  }

  function failureLog(entry, error, outcome) {
    return `[dsh-im-reply-journal] bot=${entry.botId} entry=${entry.id} outcome=${outcome} attempts=${entry.attempts} error=${error?.code ?? error?.name ?? 'unknown'}: ${error?.message ?? String(error)}`
  }

  function recordFailure({ journal, entry, error, store, signal }) {
    const fetchAttempts = store?.fetchAttempts ?? 0
    const classification = classifySendFailure(error, { signal, fetchAttempts })
    if (classification.kind === 'retryable' && entry.attempts < maxAttempts) {
      const delay = backoff(entry.attempts)
      const nextAttemptAt = now() + delay
      journal.markPending(entry.id, {
        error,
        outcome: classification.outcome,
        fetchAttempts,
        nextAttemptAt,
      })
      logger?.warn?.(`${failureLog(entry, error, classification.outcome)}; retry in ${delay}ms`)
      return 'pending'
    }
    if (classification.kind === 'retryable') {
      journal.markDead(entry.id, { error, outcome: 'exhausted', fetchAttempts })
      logger?.error?.(`${failureLog(entry, error, 'exhausted')}`)
      return 'dead'
    }
    const outcome = classification.kind === 'uncertain' ? 'uncertain' : classification.outcome
    journal.markDead(entry.id, { error, outcome, fetchAttempts })
    logger?.error?.(`${failureLog(entry, error, outcome)}; not retrying`)
    return 'dead'
  }

  async function resolveToken(entry) {
    if (!credentials || typeof credentials.resolve !== 'function') {
      throw Object.assign(new Error('credentials service is unavailable'), { code: 'credentials-unavailable' })
    }
    if (!entry.tokenRef) {
      throw Object.assign(new Error('journal entry has no tokenRef'), { code: 'token-ref-missing' })
    }
    const credential = await credentials.resolve(entry.tokenRef)
    const token = typeof credential?.value === 'string' ? credential.value.trim() : ''
    if (!token) {
      throw Object.assign(new Error('Weixin credential is empty'), { code: 'credential-unavailable' })
    }
    return token
  }

  function duplicateOutcome(entry) {
    if (entry.status === 'sent') {
      const ids = Array.isArray(entry.providerMessageIds) && entry.providerMessageIds.length
        ? entry.providerMessageIds.map(String)
        : [entry.clientId]
      return { providerMessageIds: ids, deduplicated: true }
    }
    if (entry.status === 'pending') {
      // Our background worker will deliver the row. Answer the retry with the
      // stable id so the host stops retrying instead of sending a second entry.
      return { providerMessageIds: [entry.clientId], queued: true, deduplicated: true }
    }
    // `dead` must never be turned into another automatic send: its outcome may
    // be unknown (dup risk) or was already rejected by the provider.
    const error = new Error(
      entry.lastError?.message ?? 'this reply already failed and will not be resent automatically',
    )
    error.code = entry.lastError?.code ?? entry.outcome ?? 'reply-journal-dead'
    throw error
  }

  async function sendInitial({ journal, bot, request }) {
    if (!journal) throw new TypeError('journal is required')
    const duplicate = journal.findDuplicate?.({
      toUserId: request.toUserId,
      contextToken: request.contextToken,
      text: request.text,
    })
    if (duplicate) {
      const outcome = duplicateOutcome(duplicate)
      logger?.info?.(
        `[dsh-im-reply-journal] coalesced a retried reply into entry=${duplicate.id} status=${duplicate.status}`,
      )
      return outcome
    }
    const entry = journal.create({
      toUserId: request.toUserId,
      baseUrl: request.baseUrl,
      text: request.text,
      contextToken: request.contextToken,
      runId: request.runId,
      tokenRef: bot?.tokenRef ?? null,
    })
    const store = { clientId: entry.clientId, fetchAttempts: 0 }
    try {
      const result = await textSender.sendText(request, store)
      journal.markSent(entry.id, { providerMessageIds: [entry.clientId], fetchAttempts: store.fetchAttempts })
      return { ...(result && typeof result === 'object' ? result : {}), providerMessageIds: [entry.clientId] }
    } catch (error) {
      recordFailure({ journal, entry, error, store, signal: request.signal })
      throw error
    }
  }

  async function backgroundAttempt(journal, entry) {
    const store = { clientId: entry.clientId, fetchAttempts: 0 }
    let token
    try {
      token = await resolveToken(entry)
    } catch (error) {
      if (entry.attempts >= maxAttempts) {
        journal.markDead(entry.id, { error, outcome: 'exhausted', fetchAttempts: 0 })
        logger?.error?.(`${failureLog(entry, error, 'exhausted')}`)
        return 'dead'
      }
      const delay = backoff(entry.attempts)
      journal.markPending(entry.id, {
        error,
        outcome: 'credential-unavailable',
        fetchAttempts: 0,
        nextAttemptAt: now() + delay,
      })
      logger?.warn?.(`${failureLog(entry, error, 'credential-unavailable')}; retry in ${delay}ms`)
      return 'pending'
    }

    const controller = new AbortController()
    activeControllers.add(controller)
    try {
      const result = await textSender.sendText({
        baseUrl: entry.baseUrl,
        token,
        toUserId: entry.toUserId,
        text: entry.text,
        ...(entry.contextToken ? { contextToken: entry.contextToken } : {}),
        ...(entry.runId ? { runId: entry.runId } : {}),
        signal: controller.signal,
      }, store)
      journal.markSent(entry.id, { providerMessageIds: [entry.clientId], fetchAttempts: store.fetchAttempts })
      logger?.info?.(`[dsh-im-reply-journal] recovered bot=${entry.botId} entry=${entry.id} after ${entry.attempts} attempt(s); weixin client_id=${entry.clientId}`)
      return 'sent'
    } catch (error) {
      if (controller.signal.aborted && stopped && store.fetchAttempts === 0) {
        // We stopped before a request was made. Keep the row retryable.
        journal.markPending(entry.id, {
          error,
          outcome: 'stopped-before-send',
          fetchAttempts: 0,
          nextAttemptAt: now(),
        })
        return 'pending'
      }
      return recordFailure({ journal, entry, error, store, signal: controller.signal })
    } finally {
      activeControllers.delete(controller)
    }
  }

  async function runPendingOnce() {
    if (stopped || tickRunning) return { attempted: 0, sent: 0, pending: 0, dead: 0 }
    tickRunning = true
    let attempted = 0
    let sent = 0
    let pending = 0
    let dead = 0
    const blocked = new Set()
    try {
      for (const item of journals.pending()) {
        if (stopped) break
        const { journal, entry } = item
        const recipient = `${journal.botId}|${entry.toUserId}`
        if (blocked.has(recipient)) continue
        const current = journal.find(entry.id)
        if (!current || current.status !== 'pending' || current.inFlight === true) continue
        if (Number.isFinite(current.nextAttemptAt) && current.nextAttemptAt > now()) continue
        const started = journal.beginAttempt(current.id, now())
        if (!started) continue
        attempted += 1
        const outcome = await backgroundAttempt(journal, started)
        if (outcome === 'sent') sent += 1
        else if (outcome === 'dead') dead += 1
        else {
          pending += 1
          blocked.add(recipient)
        }
      }
    } finally {
      tickRunning = false
    }
    return { attempted, sent, pending, dead }
  }

  function start() {
    if (stopped || timer) return
    journals.loadAll()
    timer = setInterval(() => {
      void runPendingOnce().catch((error) => {
        logger?.warn?.(`[dsh-im-reply-journal] background scan failed: ${error?.message ?? String(error)}`)
      })
    }, pollIntervalMs)
    timer.unref?.()
    const pending = journals.pending().length
    logger?.info?.(`[dsh-im-reply-journal] retry worker started; pending=${pending}`)
    void runPendingOnce().catch((error) => {
      logger?.warn?.(`[dsh-im-reply-journal] initial scan failed: ${error?.message ?? String(error)}`)
    })
  }

  function stop() {
    stopped = true
    if (timer) clearInterval(timer)
    timer = null
    for (const controller of activeControllers) controller.abort()
  }

  return {
    sendInitial,
    runPendingOnce,
    start,
    stop,
    get running() { return timer !== null },
    // Exposed for focused tests and diagnostics.
    _internal: {
      backoff,
      recordFailure,
      resolveToken,
    },
  }
}
