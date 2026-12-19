import fs from 'node:fs'
import path from 'node:path'
import { homedir } from 'node:os'
import { pathToFileURL } from 'node:url'

export function resolveDshImDir() {
  const candidates = []
  if (process.env.DSH_IM_PACKAGE_DIR) candidates.push(process.env.DSH_IM_PACKAGE_DIR)
  if (process.env.DSH_PROFILE_DIR) candidates.push(path.join(process.env.DSH_PROFILE_DIR, 'node_modules', '@xmanrui', 'dsh-im'))
  const home = process.env.DSH_HOME || path.join(homedir(), '.dsh')
  candidates.push(path.join(home, 'profiles', process.env.DSH_PROFILE || 'desktop', 'node_modules', '@xmanrui', 'dsh-im'))
  for (const dir of candidates) {
    try {
      const pkg = JSON.parse(fs.readFileSync(path.join(dir, 'package.json'), 'utf8'))
      if (pkg?.name === '@xmanrui/dsh-im') return dir
    } catch { /* try the next candidate */ }
  }
  throw new Error(`@xmanrui/dsh-im is not installed under: ${candidates.join('; ')}`)
}

export async function loadWeixinModules() {
  const dir = resolveDshImDir()
  const api = await import(pathToFileURL(path.join(dir, 'src', 'channels', 'weixin', 'weixin-api.mjs')).href)
  const runtime = await import(pathToFileURL(path.join(dir, 'src', 'channels', 'weixin', 'weixin-runtime.mjs')).href)
  return { dir, ...api, ...runtime }
}

export function silentLogger() {
  const entries = []
  const push = (level) => (...args) => entries.push({ level, text: args.map(String).join(' ') })
  return {
    entries,
    info: push('info'),
    warn: push('warn'),
    error: push('error'),
    debug: push('debug'),
    log: push('log'),
  }
}

export function mockFetchFromPlan(plan) {
  const calls = []
  let index = 0
  async function fetchImpl(url, options = {}) {
    const call = { url: String(url), options, body: null }
    try { call.body = typeof options.body === 'string' ? JSON.parse(options.body) : null } catch { /* diagnostic only */ }
    calls.push(call)
    const outcome = plan[Math.min(index, plan.length - 1)]
    index += 1
    if (outcome === 'network-error') throw new TypeError('simulated network down')
    if (outcome === 'invalid-response') {
      return new Response('not-json', { status: 200, headers: { 'content-type': 'application/json' } })
    }
    if (outcome === 'send-rejected') {
      return new Response(JSON.stringify({ ret: -1 }), { status: 200, headers: { 'content-type': 'application/json' } })
    }
    return new Response(JSON.stringify({ ret: 0, message_id: `provider-${calls.length}` }), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    })
  }
  return { fetchImpl, calls }
}

export function textRequest(overrides = {}) {
  return {
    baseUrl: 'https://ilinkai.weixin.qq.com/',
    token: 'test-token',
    toUserId: 'test-user',
    text: 'final answer',
    contextToken: 'test-context-token',
    runId: 'run-1',
    signal: new AbortController().signal,
    ...overrides,
  }
}
