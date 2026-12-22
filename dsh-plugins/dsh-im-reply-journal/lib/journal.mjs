import fs from 'node:fs'
import path from 'node:path'
import { randomUUID } from 'node:crypto'

export const JOURNAL_VERSION = 1

export function journalFileFor(accountsDir, botId) {
  return path.join(accountsDir, botId, 'reply-journal.json')
}

function nowIso() {
  return new Date().toISOString()
}

function validEntry(value) {
  return Boolean(
    value
    && typeof value === 'object'
    && typeof value.id === 'string' && value.id
    && typeof value.botId === 'string' && value.botId
    && typeof value.toUserId === 'string' && value.toUserId
    && typeof value.text === 'string'
    && typeof value.status === 'string',
  )
}

function sanitizeError(error) {
  return {
    code: typeof error?.code === 'string' ? error.code
      : (typeof error?.name === 'string' ? error.name : 'Error'),
    message: String(error?.message ?? error).slice(0, 1000),
    ...(Number.isFinite(Number(error?.status)) ? { status: Number(error.status) } : {}),
    ...(typeof error?.providerCode === 'string' ? { providerCode: error.providerCode } : {}),
  }
}

function writeAtomic(file, data) {
  fs.mkdirSync(path.dirname(file), { recursive: true })
  const temporary = `${file}.${process.pid}.${Date.now()}.${Math.random().toString(16).slice(2)}.tmp`
  fs.writeFileSync(temporary, JSON.stringify(data, null, 2), 'utf8')
  try {
    fs.renameSync(temporary, file)
  } catch (error) {
    try { fs.unlinkSync(temporary) } catch { /* best effort */ }
    throw error
  }
}

/**
 * Durable per-bot outbox for Weixin text replies.
 *
 * Status is deliberately one of pending/sent/dead. A row that was in flight when
 * the previous DSH process died is converted to dead/uncertain on load: iLink
 * does not deduplicate by client_id, so retrying such a row automatically could
 * deliver the same reply twice.
 */
export class ReplyJournal {
  constructor({ botId, file, logger = console }) {
    this.botId = botId
    this.file = file
    this.logger = logger
    this.entries = []
    this.lastSaveError = null
    this.load()
  }

  load() {
    if (!fs.existsSync(this.file)) return
    try {
      const raw = JSON.parse(fs.readFileSync(this.file, 'utf8'))
      const rows = Array.isArray(raw?.entries) ? raw.entries.filter(validEntry) : []
      this.entries = rows
      let changed = false
      for (const entry of this.entries) {
        if (entry.inFlight === true) {
          entry.inFlight = false
          entry.status = 'dead'
          entry.outcome = 'uncertain'
          entry.nextAttemptAt = null
          entry.lastOutcome = 'process-restarted'
          entry.lastError = {
            code: 'process-restarted',
            message: 'DSH restarted while this send was in flight; the result is unknown and it was not retried automatically.',
          }
          entry.updatedAt = nowIso()
          changed = true
        }
      }
      if (changed) this.save()
    } catch (error) {
      this.logger?.warn?.(`[dsh-im-reply-journal] unable to read ${this.file}; starting with an empty journal: ${error.message}`)
      try {
        fs.renameSync(this.file, `${this.file}.corrupt-${Date.now()}`)
      } catch { /* the original file is left in place if it cannot be moved */ }
      this.entries = []
    }
  }

  save() {
    try {
      writeAtomic(this.file, {
        version: JOURNAL_VERSION,
        botId: this.botId,
        updatedAt: nowIso(),
        entries: this.entries,
      })
      this.lastSaveError = null
      return true
    } catch (error) {
      this.lastSaveError = error
      this.logger?.error?.(`[dsh-im-reply-journal] unable to persist ${this.file}: ${error.message}`)
      return false
    }
  }

  find(id) {
    return this.entries.find((entry) => entry.id === id) ?? null
  }

  /**
   * Find a recent entry for the same logical reply.
   *
   * The host retries a failed reply delivery on its own, and iLink does not
   * deduplicate by client_id: a second entry for the same reply would be a
   * second message to the user (observed 2026-12-19: one final answer became
   * three sent entries). Replies are tied to one inbound message through
   * `contextToken`, so that combination is coalesced within `withinMs`.
   *
   * Two inbound messages each carry their own contextToken, and the host can
   * deliver the *same* final answer once per inbound token (observed 2026-12-22
   * 19:33:30/31: two sent entries, same text, tokens 0.8s apart -> the user got
   * the same answer twice; C-32). So within `crossTokenWindowMs` an already
   * pending/sent entry for the same recipient and exact text also counts as the
   * same reply, even when its contextToken differs. Dead entries never coalesce
   * across tokens: a fresh inbound may legitimately get a new attempt. Proactive
   * sends without a context token are left alone.
   */
  findDuplicate({
    toUserId,
    contextToken,
    text,
    kind = 'text',
    withinMs = 10 * 60_000,
    crossTokenWindowMs = 2 * 60_000,
    now = Date.now(),
  } = {}) {
    if (typeof toUserId !== 'string' || !toUserId) return null
    if (typeof contextToken !== 'string' || !contextToken) return null
    if (typeof text !== 'string' || !text) return null
    const floor = Number(now) - withinMs
    const crossFloor = Number(now) - Math.min(crossTokenWindowMs, withinMs)
    let crossToken = null
    for (let index = this.entries.length - 1; index >= 0; index -= 1) {
      const entry = this.entries[index]
      if (entry.kind !== kind) continue
      if (entry.toUserId !== toUserId) continue
      if (entry.text !== text) continue
      const createdAt = Number(entry.createdAt ?? 0)
      if (createdAt < floor) continue
      if (entry.contextToken === contextToken) return entry
      if (crossToken) continue
      if (typeof entry.contextToken !== 'string' || !entry.contextToken) continue
      if (entry.status !== 'pending' && entry.status !== 'sent') continue
      if (createdAt < crossFloor) continue
      crossToken = entry
    }
    return crossToken
  }

  pending() {
    return this.entries.filter((entry) => entry.status === 'pending')
  }

  create({
    toUserId,
    baseUrl,
    text,
    contextToken,
    runId,
    tokenRef,
    kind = 'text',
  }) {
    const id = randomUUID()
    const now = Date.now()
    const entry = {
      id,
      clientId: `dsh-weixin-${id}`,
      botId: this.botId,
      kind,
      toUserId,
      baseUrl,
      text,
      ...(contextToken ? { contextToken } : {}),
      ...(runId ? { runId } : {}),
      tokenRef,
      status: 'pending',
      inFlight: true,
      attempts: 1,
      totalFetchAttempts: 0,
      lastTryFetchAttempts: 0,
      createdAt: now,
      updatedAt: now,
      nextAttemptAt: null,
      lastOutcome: null,
      lastError: null,
      outcome: null,
      sentAt: null,
      providerMessageIds: [],
    }
    this.entries.push(entry)
    this.save()
    return entry
  }

  beginAttempt(id, now = Date.now()) {
    const entry = this.find(id)
    if (!entry || entry.status !== 'pending' || entry.inFlight === true) return null
    entry.inFlight = true
    entry.attempts += 1
    entry.nextAttemptAt = null
    entry.updatedAt = nowIso()
    this.save()
    return entry
  }

  markSent(id, { providerMessageIds = [], fetchAttempts = 0 } = {}) {
    const entry = this.find(id)
    if (!entry) return null
    entry.status = 'sent'
    entry.inFlight = false
    entry.outcome = 'sent'
    entry.lastOutcome = 'sent'
    entry.lastError = null
    entry.nextAttemptAt = null
    entry.providerMessageIds = [...new Set(providerMessageIds.filter(Boolean).map(String))]
    entry.totalFetchAttempts += Math.max(0, Number(fetchAttempts) || 0)
    entry.lastTryFetchAttempts = Math.max(0, Number(fetchAttempts) || 0)
    entry.sentAt = nowIso()
    entry.updatedAt = nowIso()
    this.save()
    return entry
  }

  markPending(id, { error, outcome = 'network-error', fetchAttempts = 0, nextAttemptAt = null } = {}) {
    const entry = this.find(id)
    if (!entry) return null
    entry.status = 'pending'
    entry.inFlight = false
    entry.outcome = null
    entry.lastOutcome = outcome
    entry.lastError = error ? sanitizeError(error) : null
    entry.nextAttemptAt = Number.isFinite(nextAttemptAt) ? nextAttemptAt : null
    entry.totalFetchAttempts += Math.max(0, Number(fetchAttempts) || 0)
    entry.lastTryFetchAttempts = Math.max(0, Number(fetchAttempts) || 0)
    entry.updatedAt = nowIso()
    this.save()
    return entry
  }

  markDead(id, { error, outcome = 'uncertain', fetchAttempts = 0 } = {}) {
    const entry = this.find(id)
    if (!entry) return null
    entry.status = 'dead'
    entry.inFlight = false
    entry.outcome = outcome
    entry.lastOutcome = outcome
    entry.lastError = error ? sanitizeError(error) : null
    entry.nextAttemptAt = null
    entry.totalFetchAttempts += Math.max(0, Number(fetchAttempts) || 0)
    entry.lastTryFetchAttempts = Math.max(0, Number(fetchAttempts) || 0)
    entry.updatedAt = nowIso()
    this.save()
    return entry
  }
}

export class ReplyJournalManager {
  constructor({ accountsDir, logger = console }) {
    this.accountsDir = accountsDir
    this.logger = logger
    this.journals = new Map()
  }

  loadAll() {
    let names = []
    try {
      names = fs.readdirSync(this.accountsDir)
    } catch {
      return
    }
    for (const name of names) {
      try {
        const full = path.join(this.accountsDir, name)
        if (!fs.statSync(full).isDirectory()) continue
        this.forBot(name)
      } catch { /* a changing account directory is not fatal */ }
    }
  }

  forBot(botId) {
    const existing = this.journals.get(botId)
    if (existing) return existing
    const journal = new ReplyJournal({
      botId,
      file: journalFileFor(this.accountsDir, botId),
      logger: this.logger,
    })
    this.journals.set(botId, journal)
    return journal
  }

  allJournals() {
    return [...this.journals.values()]
  }

  pending() {
    const rows = []
    for (const journal of this.journals.values()) {
      for (const entry of journal.pending()) rows.push({ journal, entry })
    }
    rows.sort((left, right) => (left.entry.createdAt ?? 0) - (right.entry.createdAt ?? 0))
    return rows
  }
}
