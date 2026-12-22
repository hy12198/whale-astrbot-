import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { ReplyJournalManager, journalFileFor } from '../lib/journal.mjs'
import { createTextSender } from '../lib/sender.mjs'
import { createReplyRetryManager } from '../lib/retry-manager.mjs'
import { shouldJournalText } from '../lib/classify.mjs'
import { loadWeixinModules, mockFetchFromPlan, silentLogger, textRequest } from './helpers.mjs'

function tempAccounts() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'dsh-im-reply-journal-test-'))
}

function readJournal(accountsDir, botId) {
  return JSON.parse(fs.readFileSync(journalFileFor(accountsDir, botId), 'utf8'))
}

async function makeManager({ accountsDir, plan, baseDelayMs = 0, credentials = { resolve: async () => ({ value: 'test-token' }) } }) {
  const { createWeixinApi } = await loadWeixinModules()
  const logger = silentLogger()
  const journals = new ReplyJournalManager({ accountsDir, logger })
  const mock = mockFetchFromPlan(plan)
  const textSender = createTextSender({ createWeixinApi, fetchImpl: mock.fetchImpl, logger })
  const manager = createReplyRetryManager({
    journals,
    textSender,
    credentials,
    logger,
    baseDelayMs,
    pollIntervalMs: 1000,
  })
  return { manager, journals, mock, logger }
}

test('diagnostic failure notices are not journaled as replies', () => {
  assert.equal(shouldJournalText('这是一条正常的最终回复。'), true)
  assert.equal(shouldJournalText('回复已经生成，但微信发送失败。\n\n错误码：CHANNEL_DELIVERY_UNCERTAIN；参考号：MF-D2C76973'), false)
  assert.equal(shouldJournalText('微信发送诊断：endpoint=sendmessage'), false)
  assert.equal(shouldJournalText('   '), false)
})

test('3 network failures then recovery: the final answer is delivered once, with one client_id', async () => {
  const accountsDir = tempAccounts()
  try {
    const { manager, journals, mock } = await makeManager({
      accountsDir,
      plan: ['network-error', 'network-error', 'network-error', 'ok'],
    })
    const journal = journals.forBot('bot-test')
    let thrown = null
    try {
      await manager.sendInitial({
        journal,
        bot: { botId: 'bot-test', tokenRef: 'TOKEN_REF_1' },
        request: textRequest(),
      })
    } catch (error) {
      thrown = error
    }
    assert.equal(thrown?.code, 'network-error')
    assert.equal(mock.calls.length, 3, 'the official API retries network-error twice (3 HTTP calls total)')

    let entry = readJournal(accountsDir, 'bot-test').entries[0]
    assert.equal(entry.status, 'pending')
    assert.equal(entry.inFlight, false)
    assert.equal(entry.lastOutcome, 'network-error')
    assert.ok(entry.nextAttemptAt > 0)
    assert.equal(entry.attempts, 1)

    const firstIds = new Set(mock.calls.map((call) => call.body?.msg?.client_id))
    assert.deepEqual([...firstIds], [entry.clientId])

    const result = await manager.runPendingOnce()
    assert.equal(result.sent, 1)
    assert.equal(mock.calls.length, 4)
    assert.equal(mock.calls[3].body?.msg?.client_id, entry.clientId, 'the retry keeps the same client_id')
    assert.equal(mock.calls.filter((call) => call.body?.msg?.client_id === entry.clientId).length, 4)

    entry = readJournal(accountsDir, 'bot-test').entries[0]
    assert.equal(entry.status, 'sent')
    assert.equal(entry.outcome, 'sent')
    assert.equal(entry.lastError, null)
    assert.equal(entry.attempts, 2)
    assert.equal(entry.totalFetchAttempts, 4)
    assert.deepEqual(entry.providerMessageIds, [entry.clientId])
  } finally {
    fs.rmSync(accountsDir, { recursive: true, force: true })
  }
})

test('a retried delivery of the same reply is coalesced into one journal row and one message', async () => {
  const accountsDir = tempAccounts()
  try {
    const { manager, journals, mock } = await makeManager({
      accountsDir,
      plan: ['network-error', 'network-error', 'network-error', 'ok'],
    })
    const journal = journals.forBot('bot-dup')
    const request = textRequest({ text: 'one final answer, retried by the host' })
    const bot = { botId: 'bot-dup', tokenRef: 'TOKEN_REF_D' }

    await assert.rejects(
      () => manager.sendInitial({ journal, bot, request }),
      (error) => error?.code === 'network-error',
    )
    assert.equal(readJournal(accountsDir, 'bot-dup').entries.length, 1)
    assert.equal(mock.calls.length, 3)

    // The host retries the same reply after the failure: no new row, no new HTTP call.
    const queued = await manager.sendInitial({ journal, bot, request })
    assert.equal(queued.deduplicated, true)
    assert.equal(queued.queued, true)
    assert.equal(readJournal(accountsDir, 'bot-dup').entries.length, 1)
    assert.equal(mock.calls.length, 3, 'the retry must not call iLink again')

    const result = await manager.runPendingOnce()
    assert.equal(result.sent, 1)
    assert.equal(mock.calls.length, 4)
    const [entry] = readJournal(accountsDir, 'bot-dup').entries
    assert.equal(entry.status, 'sent')

    // A retry that arrives after the row was delivered returns the same receipt.
    const again = await manager.sendInitial({ journal, bot, request })
    assert.equal(again.deduplicated, true)
    assert.deepEqual(again.providerMessageIds, [entry.clientId])
    assert.equal(readJournal(accountsDir, 'bot-dup').entries.length, 1)
    assert.equal(mock.calls.length, 4, 'an already sent reply is never sent again')
  } finally {
    fs.rmSync(accountsDir, { recursive: true, force: true })
  }
})

test('the same answer delivered for two inbound tokens is coalesced into one message (C-32)', async () => {
  const accountsDir = tempAccounts()
  try {
    const { manager, journals, mock } = await makeManager({
      accountsDir,
      plan: ['ok', 'ok'],
    })
    const journal = journals.forBot('bot-ctx')
    const bot = { botId: 'bot-ctx', tokenRef: 'TOKEN_REF_C' }
    const first = await manager.sendInitial({
      journal,
      bot,
      request: textRequest({ text: 'same words', contextToken: 'ctx-1' }),
    })
    const second = await manager.sendInitial({
      journal,
      bot,
      request: textRequest({ text: 'same words', contextToken: 'ctx-2' }),
    })
    assert.equal(second.deduplicated, true)
    assert.deepEqual(second.providerMessageIds, first.providerMessageIds)
    assert.equal(readJournal(accountsDir, 'bot-ctx').entries.length, 1)
    assert.equal(mock.calls.length, 1, 'the second inbound token must not call iLink again')
  } finally {
    fs.rmSync(accountsDir, { recursive: true, force: true })
  }
})

test('a pending reply is coalesced across inbound tokens within 2 minutes (C-32)', async () => {
  const accountsDir = tempAccounts()
  try {
    const { manager, journals, mock } = await makeManager({
      accountsDir,
      plan: ['network-error', 'network-error', 'network-error', 'ok'],
    })
    const journal = journals.forBot('bot-ctx-pending')
    const bot = { botId: 'bot-ctx-pending', tokenRef: 'TOKEN_REF_C2' }
    await assert.rejects(
      () => manager.sendInitial({
        journal,
        bot,
        request: textRequest({ text: 'same words', contextToken: 'ctx-1' }),
      }),
      (error) => error?.code === 'network-error',
    )
    const second = await manager.sendInitial({
      journal,
      bot,
      request: textRequest({ text: 'same words', contextToken: 'ctx-2' }),
    })
    assert.equal(second.deduplicated, true)
    assert.equal(second.queued, true)
    assert.equal(readJournal(accountsDir, 'bot-ctx-pending').entries.length, 1)
    assert.equal(mock.calls.length, 3)
  } finally {
    fs.rmSync(accountsDir, { recursive: true, force: true })
  }
})

test('the same text for a different inbound token after 2 minutes is a new reply (C-32)', async () => {
  const accountsDir = tempAccounts()
  try {
    const { manager, journals, mock } = await makeManager({
      accountsDir,
      plan: ['ok', 'ok'],
    })
    const journal = journals.forBot('bot-ctx-old')
    const bot = { botId: 'bot-ctx-old', tokenRef: 'TOKEN_REF_C3' }
    await manager.sendInitial({
      journal,
      bot,
      request: textRequest({ text: 'same words', contextToken: 'ctx-1' }),
    })
    journal.entries[0].createdAt -= 5 * 60_000
    const second = await manager.sendInitial({
      journal,
      bot,
      request: textRequest({ text: 'same words', contextToken: 'ctx-2' }),
    })
    assert.equal(second.deduplicated, undefined)
    assert.equal(readJournal(accountsDir, 'bot-ctx-old').entries.length, 2)
    assert.equal(mock.calls.length, 2)
  } finally {
    fs.rmSync(accountsDir, { recursive: true, force: true })
  }
})

test('a retry of a dead row is refused instead of being sent again', async () => {
  const accountsDir = tempAccounts()
  try {
    const { manager, journals, mock } = await makeManager({
      accountsDir,
      plan: ['invalid-response'],
    })
    const journal = journals.forBot('bot-dead')
    const request = textRequest({ text: 'uncertain text' })
    const bot = { botId: 'bot-dead', tokenRef: 'TOKEN_REF_E' }
    await assert.rejects(
      () => manager.sendInitial({ journal, bot, request }),
      (error) => error?.code === 'invalid-response',
    )
    assert.equal(readJournal(accountsDir, 'bot-dead').entries.length, 1)

    await assert.rejects(
      () => manager.sendInitial({ journal, bot, request }),
      (error) => error?.code === 'invalid-response',
    )
    assert.equal(readJournal(accountsDir, 'bot-dead').entries.length, 1)
    assert.equal(mock.calls.length, 1, 'a dead row is never flipped back into a send')
  } finally {
    fs.rmSync(accountsDir, { recursive: true, force: true })
  }
})

test('a pending row survives a DSH restart and is delivered once by the new process', async () => {
  const accountsDir = tempAccounts()
  try {
    const first = await makeManager({
      accountsDir,
      plan: ['network-error', 'network-error', 'network-error'],
    })
    const journal = first.journals.forBot('bot-restart')
    await assert.rejects(
      () => first.manager.sendInitial({
        journal,
        bot: { botId: 'bot-restart', tokenRef: 'TOKEN_REF_2' },
        request: textRequest({ text: 'restart recovery' }),
      }),
      (error) => error?.code === 'network-error',
    )
    const pending = readJournal(accountsDir, 'bot-restart').entries[0]
    assert.equal(pending.status, 'pending')

    // New process: new manager, new API instance, same journal file.
    const second = await makeManager({ accountsDir, plan: ['ok'] })
    second.journals.loadAll()
    const result = await second.manager.runPendingOnce()
    assert.equal(result.attempted, 1)
    assert.equal(result.sent, 1)
    assert.equal(second.mock.calls.length, 1)
    assert.equal(second.mock.calls[0].body?.msg?.client_id, pending.clientId)

    const entry = readJournal(accountsDir, 'bot-restart').entries[0]
    assert.equal(entry.status, 'sent')
    assert.equal(entry.attempts, 2)
    assert.equal(entry.totalFetchAttempts, 4)
    assert.equal(entry.sentAt !== null, true)
  } finally {
    fs.rmSync(accountsDir, { recursive: true, force: true })
  }
})

test('an uncertain invalid response becomes dead and is never retried automatically', async () => {
  const accountsDir = tempAccounts()
  try {
    const { manager, journals, mock } = await makeManager({
      accountsDir,
      plan: ['invalid-response'],
    })
    const journal = journals.forBot('bot-uncertain')
    await assert.rejects(
      () => manager.sendInitial({
        journal,
        bot: { botId: 'bot-uncertain', tokenRef: 'TOKEN_REF_3' },
        request: textRequest({ text: 'possibly delivered' }),
      }),
      (error) => error?.code === 'invalid-response',
    )
    let entry = readJournal(accountsDir, 'bot-uncertain').entries[0]
    assert.equal(entry.status, 'dead')
    assert.equal(entry.outcome, 'uncertain')
    assert.equal(entry.nextAttemptAt, null)

    const before = mock.calls.length
    const result = await manager.runPendingOnce()
    assert.equal(result.attempted, 0)
    assert.equal(mock.calls.length, before, 'dead rows are not retried')

    entry = readJournal(accountsDir, 'bot-uncertain').entries[0]
    assert.equal(entry.status, 'dead')
  } finally {
    fs.rmSync(accountsDir, { recursive: true, force: true })
  }
})

test('a provider rejection becomes dead and is not retried', async () => {
  const accountsDir = tempAccounts()
  try {
    const { manager, journals, mock } = await makeManager({ accountsDir, plan: ['send-rejected'] })
    const journal = journals.forBot('bot-rejected')
    await assert.rejects(
      () => manager.sendInitial({
        journal,
        bot: { botId: 'bot-rejected', tokenRef: 'TOKEN_REF_4' },
        request: textRequest({ text: 'rejected text' }),
      }),
      (error) => error?.code === 'send-rejected',
    )
    const result = await manager.runPendingOnce()
    assert.equal(result.attempted, 0)
    assert.equal(mock.calls.length, 1)
    const entry = readJournal(accountsDir, 'bot-rejected').entries[0]
    assert.equal(entry.status, 'dead')
    assert.equal(entry.outcome, 'send-rejected')
  } finally {
    fs.rmSync(accountsDir, { recursive: true, force: true })
  }
})

test('an in-flight row from a previous process becomes dead/uncertain instead of being resent', () => {
  const accountsDir = tempAccounts()
  try {
    const file = journalFileFor(accountsDir, 'bot-inflight')
    fs.mkdirSync(path.dirname(file), { recursive: true })
    fs.writeFileSync(file, JSON.stringify({
      version: 1,
      botId: 'bot-inflight',
      entries: [{
        id: 'entry-1',
        clientId: 'dsh-weixin-entry-1',
        botId: 'bot-inflight',
        toUserId: 'user',
        text: 'uncertain after crash',
        status: 'pending',
        inFlight: true,
        attempts: 1,
        createdAt: Date.now(),
        updatedAt: new Date().toISOString(),
      }],
    }, null, 2), 'utf8')

    const journal = new ReplyJournalManager({ accountsDir, logger: silentLogger() }).forBot('bot-inflight')
    assert.equal(journal.entries.length, 1)
    const entry = journal.entries[0]
    assert.equal(entry.status, 'dead')
    assert.equal(entry.outcome, 'uncertain')
    assert.equal(entry.inFlight, false)
    assert.equal(entry.lastOutcome, 'process-restarted')
    assert.equal(readJournal(accountsDir, 'bot-inflight').entries[0].status, 'dead')
  } finally {
    fs.rmSync(accountsDir, { recursive: true, force: true })
  }
})

test('an abort before any request stays pending and can be retried later', async () => {
  const accountsDir = tempAccounts()
  try {
    const { manager, journals, mock } = await makeManager({ accountsDir, plan: ['ok'] })
    const controller = new AbortController()
    controller.abort()
    const journal = journals.forBot('bot-abort')
    await assert.rejects(
      () => manager.sendInitial({
        journal,
        bot: { botId: 'bot-abort', tokenRef: 'TOKEN_REF_5' },
        request: textRequest({ text: 'aborted before send', signal: controller.signal }),
      }),
    )
    let entry = readJournal(accountsDir, 'bot-abort').entries[0]
    assert.equal(entry.status, 'pending')
    assert.equal(entry.lastOutcome, 'aborted-before-send')
    assert.equal(mock.calls.length, 0)

    const result = await manager.runPendingOnce()
    assert.equal(result.sent, 1)
    entry = readJournal(accountsDir, 'bot-abort').entries[0]
    assert.equal(entry.status, 'sent')
    assert.equal(mock.calls.length, 1)
  } finally {
    fs.rmSync(accountsDir, { recursive: true, force: true })
  }
})
