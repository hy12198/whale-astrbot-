import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { pathToFileURL } from 'node:url'

import { resolveDshImDir, loadWeixinModules } from './helpers.mjs'

test('the installed dsh-im exposes the modules the journal wrapper needs', async () => {
  const dir = resolveDshImDir()
  const pkg = JSON.parse(fs.readFileSync(path.join(dir, 'package.json'), 'utf8'))
  assert.equal(pkg.name, '@xmanrui/dsh-im')
  const { createWeixinApi, WeixinRuntime } = await loadWeixinModules()
  assert.equal(typeof createWeixinApi, 'function')
  assert.equal(typeof WeixinRuntime, 'function')
  const weixin = await import(pathToFileURL(path.join(dir, 'plugin-src', 'host', 'channels', 'weixin', 'index.mjs')).href)
  assert.equal(typeof weixin.apply, 'function')
  const host = await import(pathToFileURL(path.join(dir, 'lib', 'index.js')).href)
  assert.equal(typeof host.createImHostPlugin, 'function')
})

test('this bundle exports a Cordis Host plugin', async () => {
  const plugin = await import('../index.js')
  assert.equal(typeof plugin.apply, 'function')
  assert.equal(typeof plugin.name, 'string')
  assert.ok(Array.isArray(plugin.inject))
  assert.ok(plugin.inject.includes('credentials'))
})
