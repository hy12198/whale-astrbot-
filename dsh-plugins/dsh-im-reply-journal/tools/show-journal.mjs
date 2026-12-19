import fs from 'node:fs'
import path from 'node:path'
import { homedir } from 'node:os'

const dshHome = process.env.DSH_HOME || path.join(homedir(), '.dsh')
const accountsDir = process.argv[2] || path.join(dshHome, 'integrations', 'dsh-weixin', 'accounts')
const asJson = process.argv.includes('--json')

function readEntries(file) {
  try {
    const parsed = JSON.parse(fs.readFileSync(file, 'utf8'))
    return Array.isArray(parsed?.entries) ? parsed.entries : []
  } catch {
    return []
  }
}

let bots = []
try {
  bots = fs.readdirSync(accountsDir)
} catch (error) {
  console.error(`no account directory: ${accountsDir} (${error.message})`)
  process.exit(1)
}

const rows = []
for (const bot of bots) {
  const file = path.join(accountsDir, bot, 'reply-journal.json')
  for (const entry of readEntries(file)) rows.push({ bot, entry })
}

if (asJson) {
  console.log(JSON.stringify(rows.map(({ bot, entry }) => ({ bot, ...entry })), null, 2))
  process.exit(0)
}

if (rows.length === 0) {
  console.log(`no journal entries under ${accountsDir}`)
  process.exit(0)
}

console.log(`${'bot'.padEnd(34)} ${'status'.padEnd(9)} ${'outcome'.padEnd(24)} ${'tries'.padEnd(5)} ${'created'.padEnd(20)} entry / text`)
for (const { bot, entry } of rows) {
  const created = Number.isFinite(entry.createdAt)
    ? new Date(entry.createdAt).toISOString().replace('T', ' ').slice(0, 19)
    : '-'
  const text = String(entry.text ?? '').replace(/\s+/g, ' ').slice(0, 56)
  console.log(
    `${String(bot).padEnd(34)} ${String(entry.status).padEnd(9)} ${String(entry.outcome ?? entry.lastOutcome ?? '-').padEnd(24)} ${String(entry.attempts ?? 0).padEnd(5)} ${created.padEnd(20)} ${entry.id} ${text}`,
  )
}
