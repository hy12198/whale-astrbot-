import test from 'node:test'
import assert from 'node:assert/strict'

import { createScopedWeixinApi } from '../index.js'
import { loadWeixinModules, mockFetchFromPlan } from './helpers.mjs'

function makeScoped({ fetcher, manager, bot = { botId: 'bot-1', tokenRef: 'ref-1' } }) {
  const { createWeixinApi } = fetcher.modules
  const baseApi = createWeixinApi({ fetchImpl: fetcher.fetchImpl })
  return {
    baseApi,
    scoped: createScopedWeixinApi({
      baseApi,
      manager,
      journal: { id: 'journal-1' },
      bot,
    }),
  }
}

test('the wrapper preserves the frozen official API methods used at startup', async () => {
  const modules = await loadWeixinModules()
  const fetcher = { modules, ...mockFetchFromPlan(['ok']) }
  const manager = { sendInitial: async () => ({ providerMessageIds: ['m-1'] }) }
  const { scoped } = makeScoped({ fetcher, manager })

  // Object.freeze makes each official API property non-configurable. A Proxy
  // that returns a bound function here throws a TypeError on property access.
  assert.equal(typeof scoped.notifyStart, 'function')

  const result = await scoped.getUpdates({
    baseUrl: 'https://ilinkai.weixin.qq.com/',
    token: 'test-token',
    getUpdatesBuf: '',
    signal: new AbortController().signal,
  })
  assert.equal(result.ret, 0)
  assert.equal(fetcher.calls.length, 1)
})

test('the wrapper journals text through the manager instead of the base sendText', async () => {
  const modules = await loadWeixinModules()
  const fetcher = {
    modules,
    fetchImpl: async () => { throw new Error('base sendText must not be called') },
    calls: [],
  }
  const seen = []
  const manager = {
    sendInitial: async (args) => {
      seen.push(args)
      return { providerMessageIds: ['m-1'] }
    },
  }
  const { scoped } = makeScoped({ fetcher, manager })
  const value = await scoped.sendText({ toUserId: 'u-1', text: 'final answer' })
  assert.deepEqual(value, { providerMessageIds: ['m-1'] })
  assert.equal(seen.length, 1)
  assert.equal(seen[0].request.text, 'final answer')
  assert.equal(seen[0].bot.botId, 'bot-1')
  assert.equal(seen[0].journal.id, 'journal-1')
})
