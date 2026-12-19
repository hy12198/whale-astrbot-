import { AsyncLocalStorage } from 'node:async_hooks'

function isSendMessageUrl(value) {
  try {
    const url = value instanceof URL ? value : new URL(String(value))
    return /\/ilink\/bot\/sendmessage$/i.test(url.pathname)
  } catch {
    return false
  }
}

/**
 * Creates the Weixin API instance used for journaled text replies.
 *
 * `createWeixinApi` generates a fresh client_id for every call. iLink does not
 * deduplicate by client_id, but keeping one id across our retries is still the
 * official API's own convention and lets the journal correlate attempts. The
 * AsyncLocalStorage store carries that id and per-cycle fetch attempt count.
 */
export function createTextSender({ createWeixinApi, fetchImpl = globalThis.fetch, logger = console }) {
  if (typeof createWeixinApi !== 'function') throw new TypeError('createWeixinApi is required')
  if (typeof fetchImpl !== 'function') throw new TypeError('fetchImpl is required')

  const storage = new AsyncLocalStorage()

  async function wrappedFetch(url, options = {}) {
    const store = storage.getStore()
    let nextOptions = options
    if (store && typeof options?.body === 'string' && isSendMessageUrl(url)) {
      try {
        const body = JSON.parse(options.body)
        if (body?.msg && typeof body.msg === 'object' && body.msg.client_id !== undefined) {
          body.msg.client_id = store.clientId
          nextOptions = { ...options, body: JSON.stringify(body) }
        }
      } catch (error) {
        logger?.warn?.('[dsh-im-reply-journal] unable to rewrite client_id:', error?.message ?? String(error))
      }
    }
    if (store) store.fetchAttempts = (store.fetchAttempts ?? 0) + 1
    return fetchImpl(url, nextOptions)
  }

  const api = createWeixinApi({ fetchImpl: wrappedFetch })

  async function sendText(request, store) {
    if (!store || typeof store !== 'object') {
      return api.sendText(request)
    }
    if (!store.clientId) throw new TypeError('sendText store requires a clientId')
    if (!Number.isFinite(store.fetchAttempts)) store.fetchAttempts = 0
    return storage.run(store, () => api.sendText(request))
  }

  return { api, sendText }
}
