import fs from 'node:fs'
import path from 'node:path'
import { homedir } from 'node:os'
import { createRequire } from 'node:module'
import { pathToFileURL } from 'node:url'

import { ReplyJournalManager } from './lib/journal.mjs'
import { createTextSender } from './lib/sender.mjs'
import { createReplyRetryManager } from './lib/retry-manager.mjs'
import { shouldJournalText } from './lib/classify.mjs'

export const name = 'whale-dsh-im'
export const inject = ['connection', 'credentials', 'typertGateway']

function candidatePackageDirs(config = {}) {
  const dirs = []
  if (typeof config.dshImPackageDir === 'string' && config.dshImPackageDir) dirs.push(config.dshImPackageDir)
  if (typeof process.env.DSH_IM_PACKAGE_DIR === 'string' && process.env.DSH_IM_PACKAGE_DIR) {
    dirs.push(process.env.DSH_IM_PACKAGE_DIR)
  }
  if (typeof process.env.DSH_PROFILE_DIR === 'string' && process.env.DSH_PROFILE_DIR) {
    dirs.push(path.join(process.env.DSH_PROFILE_DIR, 'node_modules', '@xmanrui', 'dsh-im'))
  }
  const dshHome = config.dshHome ?? process.env.DSH_HOME ?? path.join(homedir(), '.dsh')
  const profile = process.env.DSH_PROFILE ?? 'desktop'
  dirs.push(path.join(dshHome, 'profiles', profile, 'node_modules', '@xmanrui', 'dsh-im'))
  dirs.push(path.join(process.cwd(), 'node_modules', '@xmanrui', 'dsh-im'))
  return [...new Set(dirs)]
}

function resolveDshImPackageDir(config) {
  const candidates = candidatePackageDirs(config)
  for (const dir of candidates) {
    try {
      const pkg = JSON.parse(fs.readFileSync(path.join(dir, 'package.json'), 'utf8'))
      if (pkg?.name === '@xmanrui/dsh-im') return dir
    } catch { /* try the next candidate */ }
  }
  try {
    const require = createRequire(import.meta.url)
    const packageJson = require.resolve('@xmanrui/dsh-im/package.json')
    const dir = path.dirname(packageJson)
    const pkg = JSON.parse(fs.readFileSync(packageJson, 'utf8'))
    if (pkg?.name === '@xmanrui/dsh-im') return dir
  } catch { /* fall through to the diagnostic below */ }
  throw new Error(`Unable to locate @xmanrui/dsh-im. Checked: ${candidates.join('; ')}`)
}

function resolveWeixinAccountsDir(config = {}) {
  const dshHome = path.resolve(config.dshHome ?? process.env.DSH_HOME ?? path.join(homedir(), '.dsh'))
  const root = path.resolve(config.dataDir ?? path.join(dshHome, 'integrations', 'dsh-weixin'))
  return path.resolve(config.accountsDir ?? path.join(root, 'accounts'))
}

function createScopedWeixinApi({ baseApi, manager, journal, bot }) {
  if (!baseApi || typeof baseApi.sendText !== 'function') {
    throw new TypeError('Weixin base API is required')
  }
  const sendText = async (request) => {
    if (!bot.botId || !bot.tokenRef || !shouldJournalText(request?.text)) {
      return baseApi.sendText(request)
    }
    return manager.sendInitial({ journal, bot, request })
  }
  return new Proxy(baseApi, {
    get(target, property) {
      if (property === 'sendText') return sendText
      const value = Reflect.get(target, property, target)
      return typeof value === 'function' ? value.bind(target) : value
    },
  })
}

function createJournaledRuntime({ WeixinRuntime, manager, journals, logger }) {
  return class JournaledWeixinRuntime extends WeixinRuntime {
    constructor(options) {
      const botId = typeof options?.config?.botId === 'string' ? options.config.botId : null
      const tokenRef = typeof options?.config?.tokenRef === 'string' ? options.config.tokenRef : null
      if (!botId) {
        logger?.error?.('[whale-dsh-im] Weixin runtime has no botId; continuing without the reply journal')
        super(options)
        return
      }
      const journal = journals.forBot(botId)
      const scopedApi = createScopedWeixinApi({
        baseApi: options.api,
        manager,
        journal,
        bot: { botId, tokenRef },
      })
      super({ ...options, api: scopedApi })
    }
  }
}

export async function apply(ctx, config = {}) {
  const logger = typeof ctx?.logger === 'function' ? ctx.logger('whale-dsh-im') : (ctx?.logger ?? console)
  const packageDir = resolveDshImPackageDir(config)
  const packageJson = JSON.parse(fs.readFileSync(path.join(packageDir, 'package.json'), 'utf8'))
  if (packageJson?.name !== '@xmanrui/dsh-im') {
    throw new Error(`Resolved ${packageJson?.name ?? 'unknown package'} instead of @xmanrui/dsh-im at ${packageDir}`)
  }
  logger?.info?.(`[whale-dsh-im] loading durable Weixin reply journal over @xmanrui/dsh-im@${packageJson.version} (${packageDir})`)

  const { createImHostPlugin } = await import(pathToFileURL(path.join(packageDir, 'lib', 'index.js')).href)
  const weixinChannel = await import(pathToFileURL(path.join(packageDir, 'plugin-src', 'host', 'channels', 'weixin', 'index.mjs')).href)
  const { createWeixinApi } = await import(pathToFileURL(path.join(packageDir, 'src', 'channels', 'weixin', 'weixin-api.mjs')).href)
  const { WeixinRuntime } = await import(pathToFileURL(path.join(packageDir, 'src', 'channels', 'weixin', 'weixin-runtime.mjs')).href)

  const accountsDir = resolveWeixinAccountsDir(config)
  const journals = new ReplyJournalManager({ accountsDir, logger })
  const textSender = createTextSender({ createWeixinApi, logger })
  const retryManager = createReplyRetryManager({
    journals,
    textSender,
    credentials: ctx?.credentials,
    logger,
  })
  const JournaledRuntime = createJournaledRuntime({ WeixinRuntime, manager: retryManager, journals, logger })

  if (typeof ctx?.effect === 'function') {
    ctx.effect(() => {
      retryManager.start()
      return () => retryManager.stop()
    })
  } else {
    retryManager.start()
  }

  const inner = createImHostPlugin({
    applyWeixin: async (weixinCtx, weixinConfig = {}) => {
      if (weixinConfig?.internals?.Runtime && weixinConfig.internals.Runtime !== JournaledRuntime) {
        logger?.warn?.('[whale-dsh-im] replacing an existing weixin internals.Runtime; the journal takes precedence')
      }
      return weixinChannel.apply(weixinCtx, {
        ...weixinConfig,
        internals: {
          ...(weixinConfig.internals ?? {}),
          Runtime: JournaledRuntime,
        },
      })
    },
  })

  return inner.apply(ctx, config)
}
