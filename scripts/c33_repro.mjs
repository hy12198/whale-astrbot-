// C-33 复现：微信插件卸载时 abort 运行中的 ask 信号，会让在飞回合的最终答案被静默丢掉。
//
// 直接加载 profile 里已安装的 @xmanrui/dsh-im（不改包），用最小的假 harness/state/api
// 驱动 WeixinHarnessBridge：
//   A 组（在飞时 abort）：ask 收到 abort → 以 AbortError 结束；"引擎回合"稍后仍产出答案；
//                         断言 sendText 调用数 = 0、status.messagesReplied = 0。
//   B 组（不 abort，对照）：ask 正常返回答案；断言 sendText 调用 1 次。
//
// 用法（node 不在 PATH 上，用 DSH 自带的）：
//   & "C:\Users\Administrator\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin\node.exe" scripts\c33_repro.mjs
// 退出码 0 = 复现成立。

import path from 'node:path'
import { pathToFileURL } from 'node:url'

const pkgDir = process.env.DSH_IM_PACKAGE_DIR
  || 'C:/Users/Administrator/.dsh/profiles/desktop/node_modules/@xmanrui/dsh-im'
const { WeixinHarnessBridge } = await import(
  pathToFileURL(path.join(pkgDir, 'src/channels/weixin/weixin-bridge.mjs')).href
)

const OWNER = 'owner'
const BASE_URL = 'http://127.0.0.1:1'

function makeMessage(id, text) {
  return {
    message_id: id,
    message_type: 1,
    from_user_id: OWNER,
    context_token: `ctx-${id}`,
    seq: 1,
    item_list: [{ type: 1, text_item: { text } }],
  }
}

function makeState() {
  const seen = new Set()
  return {
    hasSeen: (id) => seen.has(id),
    markSeen: async (id) => { seen.add(id) },
    sessionFor: () => null,
    setSession: async () => true,
    clearSession: async () => {},
    rememberContextToken: async () => {},
    rememberOutboundMessage: async () => {},
    takePendingTitle: async () => null,
    ensureSessionRing: async () => undefined,
    appendRing: async () => {},
    // 让 C-33 复现不依赖 deferred delivery 注册（enabled=false 时不会跟踪）。
    deferredEntries: async () => [],
    putDeferred: async () => {},
    patchDeferred: async () => {},
    removeDeferred: async () => {},
  }
}

async function run({ abortDuringAsk }) {
  const sends = []
  const api = {
    sendText: async (request) => {
      sends.push(request)
      return { msg_id: `sent-${sends.length}` }
    },
    // 没有 getConfig / sendTyping：#startTyping 直接跳过“正在输入”。
  }

  let askCalled = null
  const turn = { finished: false, answer: null }
  const harness = {
    canChooseSessionId: false,
    sessionExists: async () => true,
    createSession: async () => 'session-c33',
    currentReplyContent: () => null,
    ask: (sessionId, prompt, options) => new Promise((resolve, reject) => {
      askCalled = { sessionId, prompt, hasSignal: Boolean(options?.signal) }
      const finishTurn = () => {
        // 引擎回合不受调用方 abort 取消：稍后照样产出最终答案。
        setTimeout(() => {
          turn.finished = true
          turn.answer = '最终答案：C-33'
        }, 20)
      }
      if (!options?.signal) {
        finishTurn()
        setTimeout(() => resolve(turn.answer ?? '最终答案：C-33'), 40)
        return
      }
      if (abortDuringAsk) {
        options.signal.addEventListener('abort', () => {
          finishTurn()
          reject(Object.assign(new Error('The operation was aborted'), {
            name: 'AbortError', code: 'ABORT_ERR',
          }))
        }, { once: true })
      } else {
        finishTurn()
        setTimeout(() => resolve('最终答案：C-33'), 40)
      }
    }),
  }

  const controller = new AbortController()
  const bridge = new WeixinHarnessBridge({
    api,
    baseUrl: BASE_URL,
    token: 'token-c33',
    ownerUserId: OWNER,
    harness,
    state: makeState(),
    logger: { info: () => {}, warn: () => {}, error: () => {}, debug: () => {} },
    replyTimeoutMs: 60_000,
    signal: controller.signal,
  })

  const handled = bridge.accept(makeMessage(abortDuringAsk ? 'm-abort' : 'm-ok', '你好'))
  // 等 ask 真正被调用。
  for (let i = 0; i < 400 && !askCalled; i += 1) await new Promise((r) => setTimeout(r, 5))
  if (!askCalled) throw new Error('ask() was never called')
  if (abortDuringAsk) controller.abort()
  await handled.catch(() => undefined)
  // 等“引擎回合”收尾与可能的延迟发送。
  await new Promise((r) => setTimeout(r, 150))
  return { sends, status: bridge.status, askCalled, turn }
}

const aborted = await run({ abortDuringAsk: true })
const control = await run({ abortDuringAsk: false })

console.log('A（在飞 abort）：', JSON.stringify({
  askCalled: aborted.askCalled,
  turnFinished: aborted.turn.finished,
  turnAnswer: aborted.turn.answer,
  sendTextCalls: aborted.sends.length,
  messagesReplied: aborted.status.messagesReplied,
}))
console.log('B（对照，不 abort）：', JSON.stringify({
  askCalled: control.askCalled,
  turnFinished: control.turn.finished,
  turnAnswer: control.turn.answer,
  sendTextCalls: control.sends.length,
  messagesReplied: control.status.messagesReplied,
}))

const reproduced = aborted.askCalled?.hasSignal === true
  && aborted.turn.finished === true
  && aborted.turn.answer === '最终答案：C-33'
  && aborted.sends.length === 0
  && aborted.status.messagesReplied === 0
  && control.sends.length === 1
  && control.status.messagesReplied === 1

console.log(reproduced ? 'C-33 REPRODUCED' : 'C-33 NOT REPRODUCED')
process.exitCode = reproduced ? 0 : 1
