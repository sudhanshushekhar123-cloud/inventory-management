#!/usr/bin/env node
// Vue component scanner: gathers measurable facts about Vue single-file components
// so that the reviewer (Claude) can spend its time judging findings instead of
// reading every file. It uses regular expressions, not a real Vue parser, so every
// finding is a lead to verify in the source, not a verdict.
//
// Usage:
//   node analyze-vue.mjs [srcDir] [--json] [--top N]
//   srcDir defaults to client/src. --json prints the full data instead of the report.
// No dependencies beyond Node 18+.

import fs from 'node:fs'
import path from 'node:path'
import crypto from 'node:crypto'

const args = process.argv.slice(2)
const asJson = args.includes('--json')
const topIdx = args.indexOf('--top')
const TOP = topIdx >= 0 ? Number(args[topIdx + 1]) || 10 : 10
const srcDir = path.resolve(args.find((a, i) => !a.startsWith('--') && args[i - 1] !== '--top') || 'client/src')

// Size thresholds taken from client/CLAUDE.md ("extract when template >100 lines,
// logic >150 lines"). Adjust here if a project uses different limits.
const TEMPLATE_LINE_LIMIT = 100
const SCRIPT_LINE_LIMIT = 150
const MIN_DUP_FUNC_LINES = 3
const MIN_CSS_DECLS = 3
const TEMPLATE_WINDOW = 8

const BUILTIN_TAGS = new Set([
  'template', 'slot', 'component', 'transition', 'transition-group', 'keep-alive',
  'teleport', 'suspense', 'router-link', 'router-view'
])

if (!fs.existsSync(srcDir)) {
  console.error(`Directory not found: ${srcDir}`)
  process.exit(1)
}

// ---------- helpers ----------

function walk(dir, exts, out = []) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === 'node_modules' || entry.name === 'dist' || entry.name.startsWith('.')) continue
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) walk(full, exts, out)
    else if (exts.some(e => entry.name.endsWith(e))) out.push(full)
  }
  return out
}

function lineStarts(text) {
  const starts = [0]
  for (let i = 0; i < text.length; i++) if (text[i] === '\n') starts.push(i + 1)
  return starts
}

function lineOf(starts, offset) {
  let lo = 0, hi = starts.length - 1
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1
    if (starts[mid] <= offset) lo = mid
    else hi = mid - 1
  }
  return lo + 1
}

const toKebab = s => s.replace(/([a-z0-9])([A-Z])/g, '$1-$2').toLowerCase()
const hash = s => crypto.createHash('sha1').update(s).digest('hex').slice(0, 12)
const rel = f => path.relative(process.cwd(), f)

// Find a top-level SFC block. Nested <template v-if> tags are skipped by taking the
// first top-level opening tag and the last matching closing tag before the next block.
function extractBlocks(text) {
  const blocks = {}
  const scriptMatch = /^<script\b([^>]*)>([\s\S]*?)^<\/script>/m.exec(text)
  const styleRe = /^<style\b([^>]*)>([\s\S]*?)^<\/style>/gm
  const firstOther = Math.min(
    ...[scriptMatch?.index, text.search(/^<style\b/m)].filter(i => i !== undefined && i >= 0),
    text.length
  )
  const tStart = text.search(/^<template\b/m)
  if (tStart >= 0 && tStart < firstOther) {
    const end = text.lastIndexOf('</template>', firstOther)
    const openEnd = text.indexOf('>', tStart) + 1
    blocks.template = { offset: openEnd, content: text.slice(openEnd, end) }
  }
  if (scriptMatch) {
    const contentOffset = scriptMatch.index + scriptMatch[0].indexOf('>') + 1
    blocks.script = { offset: contentOffset, content: scriptMatch[2], attrs: scriptMatch[1] }
  }
  blocks.styles = []
  let m
  while ((m = styleRe.exec(text))) {
    blocks.styles.push({ offset: m.index + m[0].indexOf('>') + 1, content: m[2], attrs: m[1] })
  }
  return blocks
}

const countLines = s => (s ? s.split('\n').filter(l => l.trim()).length : 0)

// Return the text of a balanced {...} block starting at an opening brace.
function balanced(text, openIdx) {
  let depth = 0
  let quote = null
  for (let i = openIdx; i < text.length; i++) {
    const c = text[i]
    if (quote) {
      if (c === '\\') { i++; continue }
      if (c === quote) quote = null
      continue
    }
    if (c === '"' || c === "'" || c === '`') { quote = c; continue }
    if (c === '{') depth++
    else if (c === '}') {
      depth--
      if (depth === 0) return text.slice(openIdx, i + 1)
    }
  }
  return null
}

// ---------- project-wide context ----------

const vueFiles = walk(srcDir, ['.vue'])
const jsFiles = walk(srcDir, ['.js', '.mjs', '.ts'])

// Exported helpers that components could reuse instead of re-implementing.
const exportedHelpers = []
for (const f of jsFiles) {
  const text = fs.readFileSync(f, 'utf8')
  const re = /export\s+(?:async\s+)?(?:function\s+([A-Za-z_$][\w$]*)|const\s+([A-Za-z_$][\w$]*))/g
  let m
  while ((m = re.exec(text))) exportedHelpers.push({ name: m[1] || m[2], file: rel(f) })
}
const helperNames = new Map(exportedHelpers.map(h => [h.name, h.file]))

// Components registered globally with app.component('Name', ...)
const globalComponents = new Set()
for (const f of jsFiles) {
  const text = fs.readFileSync(f, 'utf8')
  for (const m of text.matchAll(/\.component\(\s*['"]([\w-]+)['"]/g)) globalComponents.add(toKebab(m[1]))
}

// ---------- per-file analysis ----------

const files = []
const cssRules = new Map()       // hash -> { selector, decls, occurrences: [{file,line}] }
const funcBodies = new Map()     // hash -> { name, lines, occurrences }
const funcNames = new Map()      // name -> [{file,line}]
const templateWindows = new Map()// hash -> { snippet, occurrences }

for (const file of vueFiles) {
  const text = fs.readFileSync(file, 'utf8')
  const starts = lineStarts(text)
  const at = offset => lineOf(starts, offset)
  const b = extractBlocks(text)
  const tpl = b.template?.content || ''
  const scr = b.script?.content || ''
  const tplOff = b.template?.offset || 0
  const scrOff = b.script?.offset || 0
  const findings = []
  const add = (rule, line, detail) => findings.push({ rule, line, detail })

  // --- template checks ---
  const tagRe = /<([A-Za-z][\w-]*)((?:\s+[^\s=>/]+(?:\s*=\s*(?:"[^"]*"|'[^']*'))?)*)\s*\/?>/g
  const usedComponents = new Map()
  let m
  while ((m = tagRe.exec(tpl))) {
    const tag = m[1]
    const attrs = m[2] || ''
    const line = at(tplOff + m.index)
    const vFor = /\bv-for\s*=\s*"([^"]*)"/.exec(attrs)
    if (vFor) {
      const key = /(?:^|\s)(?::key|v-bind:key|key)\s*=\s*"([^"]*)"/.exec(attrs)
      const idxVar = /^\s*\(\s*[^,]+,\s*([\w$]+)/.exec(vFor[1])?.[1]
      if (!key && tag !== 'template') add('v-for-missing-key', line, `<${tag} v-for="${vFor[1]}"> has no :key`)
      else if (key && (key[1].trim() === idxVar || /^(index|idx|i)$/.test(key[1].trim()))) {
        add('v-for-index-key', line, `<${tag}> uses :key="${key[1]}" (array index)`)
      }
      if (/\bv-if\s*=/.test(attrs)) add('v-if-with-v-for', line, `<${tag}> combines v-if and v-for on one element`)
    }
    const isComponent = /[A-Z]/.test(tag[0]) || (tag.includes('-') && !BUILTIN_TAGS.has(tag.toLowerCase()))
    if (isComponent && !BUILTIN_TAGS.has(toKebab(tag))) {
      const k = toKebab(tag)
      if (!usedComponents.has(k)) usedComponents.set(k, { tag, line })
    }
    if (/\sstyle\s*=\s*"/.test(attrs)) add('inline-style', line, `<${tag}> has a static inline style`)
  }

  // Component functions called inside {{ }} or bound attributes re-run on every render.
  // Member calls (x.toFixed(), Math.min()) are skipped by the lookbehind: they are cheap
  // built-ins, and the point here is to find component logic that could be a computed.
  const templateCalls = new Map()
  for (const expr of tpl.matchAll(/\{\{([\s\S]*?)\}\}|(?:^|\s)(?::|v-bind:|v-if=|v-else-if=|v-show=|v-for=)[\w.-]*="([^"]*)"/g)) {
    const code = expr[1] || expr[2] || ''
    for (const c of code.matchAll(/(?<![.\w$])([a-z_$][\w$]*)\s*\(/g)) {
      const name = c[1]
      if (['t', 'if', 'for', 'switch', 'return', 'typeof'].includes(name)) continue
      templateCalls.set(name, (templateCalls.get(name) || 0) + 1)
    }
  }

  // Duplicate template snippets: sliding window of normalized non-blank lines.
  const tplLines = tpl.split('\n').map((l, i) => ({ t: l.trim().replace(/\s+/g, ' '), i })).filter(l => l.t && !l.t.startsWith('<!--'))
  for (let i = 0; i + TEMPLATE_WINDOW <= tplLines.length; i++) {
    const win = tplLines.slice(i, i + TEMPLATE_WINDOW)
    const joined = win.map(l => l.t).join('\n')
    if (joined.length < 200) continue
    const h = hash(joined)
    const entry = templateWindows.get(h) || { snippet: win[0].t, occurrences: [] }
    const line = at(tplOff) + win[0].i
    if (!entry.occurrences.some(o => o.file === rel(file) && Math.abs(o.line - line) < TEMPLATE_WINDOW)) {
      entry.occurrences.push({ file: rel(file), line })
    }
    templateWindows.set(h, entry)
  }

  // --- script checks ---
  const isSetupSugar = /\bsetup\b/.test(b.script?.attrs || '')
  const usesSetupFn = /\bsetup\s*\(/.test(scr)
  const usesOptions = /\b(data\s*\(\s*\)\s*\{|methods\s*:\s*\{|computed\s*:\s*\{)/.test(scr)
  const api = isSetupSugar ? 'script-setup' : usesSetupFn ? 'setup()' : usesOptions ? 'options' : 'none'
  if (usesSetupFn && usesOptions) add('mixed-api', at(scrOff), 'mixes setup() with Options API (data/methods/computed)')

  const count = re => (scr.match(re) || []).length
  const stats = {
    refs: count(/\bref\s*\(/g),
    reactive: count(/\breactive\s*\(/g),
    computed: count(/\bcomputed\s*\(/g),
    watchers: count(/\bwatch(?:Effect)?\s*\(/g),
    deepWatchers: count(/deep\s*:\s*true/g)
  }

  for (const r of scr.matchAll(/\bdeep\s*:\s*true/g)) add('deep-watch', at(scrOff + r.index), 'deep watcher: traverses the whole object on every change')
  for (const r of scr.matchAll(/\b(axios\.(?:get|post|put|patch|delete)|fetch)\s*\(/g)) {
    add('direct-http', at(scrOff + r.index), `${r[1]}() called in a component instead of through api.js`)
  }
  for (const r of scr.matchAll(/['"`](https?:\/\/[^'"`\s]+)/g)) add('hardcoded-url', at(scrOff + r.index), r[1])
  const logs = [...scr.matchAll(/console\.(log|debug)\s*\(/g)]
  if (logs.length) add('console-log', at(scrOff + logs[0].index), `${logs.length} console.log/debug call(s)`)
  if (/setInterval\s*\(/.test(scr) && !/clearInterval\s*\(/.test(scr)) add('timer-not-cleared', at(scrOff + scr.search(/setInterval\s*\(/)), 'setInterval without clearInterval')
  if (/addEventListener\s*\(/.test(scr) && !/removeEventListener\s*\(/.test(scr)) add('listener-not-removed', at(scrOff + scr.search(/addEventListener\s*\(/)), 'addEventListener without removeEventListener')

  // Imports: unused identifiers, and which child components are available.
  const imported = new Map()
  for (const im of scr.matchAll(/^\s*import\s+([^'"]+?)\s+from\s+['"]([^'"]+)['"]/gm)) {
    const clause = im[1]
    const names = []
    const def = /^([A-Za-z_$][\w$]*)/.exec(clause.trim())
    if (def) names.push(def[1])
    const named = /\{([^}]*)\}/.exec(clause)
    if (named) for (const part of named[1].split(',')) {
      const n = part.trim().split(/\s+as\s+/).pop()
      if (n) names.push(n)
    }
    for (const n of names) imported.set(n, { source: im[2], line: at(scrOff + im.index) })
  }
  const scriptWithoutImports = scr.replace(/^\s*import\s+[^;\n]+;?/gm, '')
  for (const [name, info] of imported) {
    const used = new RegExp(`\\b${name.replace(/\$/g, '\\$')}\\b`).test(scriptWithoutImports) ||
      new RegExp(`\\b(${name}|${toKebab(name)})\\b`).test(tpl)
    if (!used) add('unused-import', info.line, `${name} imported from '${info.source}' but never used`)
  }

  const registered = new Set([...imported.keys()].map(toKebab))
  const compBlock = /components\s*:\s*\{([^}]*)\}/.exec(scr)
  if (compBlock) for (const n of compBlock[1].split(/[,\s:]+/)) if (n) registered.add(toKebab(n))
  for (const [k, { tag, line }] of usedComponents) {
    if (!registered.has(k) && !globalComponents.has(k)) add('unresolved-component', line, `<${tag}> is used but not imported or registered`)
    else if (!isSetupSugar && imported.has(tag) && compBlock && !new RegExp(`\\b${tag}\\b`).test(compBlock[1])) {
      add('unresolved-component', line, `<${tag}> is imported but missing from components: {}`)
    }
  }

  // Locally defined functions: duplicates across files and re-implemented helpers.
  const funcRe = /(?:const|let)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>\s*\{|function\s+([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{/g
  for (const fm of scr.matchAll(funcRe)) {
    const name = fm[1] || fm[2]
    const body = balanced(scr, fm.index + fm[0].length - 1)
    if (!body) continue
    const line = at(scrOff + fm.index)
    const lines = body.split('\n').length
    const list = funcNames.get(name) || []
    list.push({ file: rel(file), line, lines })
    funcNames.set(name, list)
    if (helperNames.has(name) && !imported.has(name)) {
      add('reimplements-helper', line, `${name}() is also exported from ${helperNames.get(name)}`)
    }
    if (lines >= MIN_DUP_FUNC_LINES) {
      const norm = body.replace(/\/\/.*$/gm, '').replace(/\s+/g, ' ').trim()
      const h = hash(norm)
      const entry = funcBodies.get(h) || { name, lines, occurrences: [] }
      entry.occurrences.push({ file: rel(file), line, name })
      funcBodies.set(h, entry)
    }
  }

  // --- style checks: collect simple rules for cross-file duplicate detection ---
  let styleLines = 0
  const scoped = b.styles.some(s => /\bscoped\b/.test(s.attrs))
  for (const s of b.styles) {
    styleLines += countLines(s.content)
    const cleaned = s.content.replace(/\/\*[\s\S]*?\*\//g, '')
    for (const r of cleaned.matchAll(/([^{}@;]+)\{([^{}]*)\}/g)) {
      const selector = r[1].trim().replace(/\s+/g, ' ')
      const decls = r[2].split(';').map(d => d.trim().replace(/\s+/g, ' ')).filter(Boolean).sort()
      if (!selector || decls.length < MIN_CSS_DECLS) continue
      const h = hash(selector + '{' + decls.join(';') + '}')
      const entry = cssRules.get(h) || { selector, decls: decls.length, occurrences: [] }
      entry.occurrences.push({ file: rel(file), line: at(s.offset + r.index) })
      cssRules.set(h, entry)
    }
  }

  const templateLines = countLines(tpl)
  const scriptLines = countLines(scr)
  if (templateLines > TEMPLATE_LINE_LIMIT) add('large-template', at(tplOff), `${templateLines} template lines (limit ${TEMPLATE_LINE_LIMIT})`)
  if (scriptLines > SCRIPT_LINE_LIMIT) add('large-script', at(scrOff), `${scriptLines} script lines (limit ${SCRIPT_LINE_LIMIT})`)

  files.push({
    file: rel(file),
    api,
    lines: { template: templateLines, script: scriptLines, style: styleLines, scopedStyle: scoped },
    stats,
    childComponents: [...usedComponents.values()].map(c => c.tag),
    templateCalls: [...templateCalls.entries()].sort((a, b) => b[1] - a[1]).slice(0, 8),
    findings
  })
}

// ---------- cross-file results ----------

const multiFile = occ => new Set(occ.map(o => o.file)).size >= 2

const duplicateCss = [...cssRules.values()]
  .filter(e => multiFile(e.occurrences))
  .sort((a, b) => b.occurrences.length * b.decls - a.occurrences.length * a.decls)

const duplicateFunctions = [...funcBodies.values()]
  .filter(e => e.occurrences.length >= 2)
  .sort((a, b) => b.occurrences.length * b.lines - a.occurrences.length * a.lines)

const sameNameFunctions = [...funcNames.entries()]
  .filter(([, occ]) => multiFile(occ))
  .map(([name, occ]) => ({ name, occurrences: occ }))
  .sort((a, b) => b.occurrences.length - a.occurrences.length)

// Overlapping windows of one copied block produce many matches a few lines apart.
// Report a match only if no reported block already covers the same files within
// a window's distance, so each copied block shows up once.
const duplicateTemplate = []
for (const e of [...templateWindows.values()].filter(e => multiFile(e.occurrences))) {
  const covered = duplicateTemplate.some(d =>
    d.occurrences.length === e.occurrences.length &&
    e.occurrences.every(o => d.occurrences.some(x => x.file === o.file && Math.abs(x.line - o.line) <= TEMPLATE_WINDOW))
  )
  if (!covered) duplicateTemplate.push(e)
}

const result = {
  srcDir: rel(srcDir) || '.',
  thresholds: { TEMPLATE_LINE_LIMIT, SCRIPT_LINE_LIMIT },
  summary: {
    components: files.length,
    findings: files.reduce((n, f) => n + f.findings.length, 0),
    duplicateCssRules: duplicateCss.length,
    duplicateFunctions: duplicateFunctions.length,
    sameNameFunctions: sameNameFunctions.length,
    duplicateTemplateBlocks: duplicateTemplate.length
  },
  exportedHelpers,
  files,
  duplicateCss,
  duplicateFunctions,
  sameNameFunctions,
  duplicateTemplate
}

if (asJson) {
  console.log(JSON.stringify(result, null, 2))
  process.exit(0)
}

// ---------- markdown report ----------

const out = []
const p = s => out.push(s)
const occ = list => list.map(o => `${o.file}:${o.line}`).join(', ')

p(`# Vue component scan: ${result.srcDir}`)
p('')
p(`${files.length} components, ${result.summary.findings} per-file findings. Regex-based: verify each lead in the source before reporting it.`)
p('')
p('## Component sizes (largest first)')
p('')
p('| Component | API | Template | Script | Style | refs | computed | watch | Child components |')
p('|---|---|---|---|---|---|---|---|---|')
for (const f of [...files].sort((a, b) => (b.lines.template + b.lines.script) - (a.lines.template + a.lines.script))) {
  const flag = (n, lim) => (n > lim ? `**${n}**` : `${n}`)
  p(`| ${f.file} | ${f.api} | ${flag(f.lines.template, TEMPLATE_LINE_LIMIT)} | ${flag(f.lines.script, SCRIPT_LINE_LIMIT)} | ${f.lines.style}${f.lines.scopedStyle ? ' scoped' : ''} | ${f.stats.refs} | ${f.stats.computed} | ${f.stats.watchers} | ${f.childComponents.join(', ') || '-'} |`)
}
p('')
p(`Bold = over the project limit (template ${TEMPLATE_LINE_LIMIT}, script ${SCRIPT_LINE_LIMIT} non-blank lines).`)
p('')
p('## Per-file findings')
p('')
const byRule = new Map()
for (const f of files) for (const x of f.findings) {
  const list = byRule.get(x.rule) || []
  list.push({ file: f.file, ...x })
  byRule.set(x.rule, list)
}
if (!byRule.size) p('None.')
for (const [rule, list] of [...byRule.entries()].sort((a, b) => b[1].length - a[1].length)) {
  p(`### ${rule} (${list.length})`)
  for (const x of list.slice(0, TOP)) p(`- ${x.file}:${x.line} ${x.detail}`)
  if (list.length > TOP) p(`- ... ${list.length - TOP} more (use --top or --json)`)
  p('')
}
p('## Functions called from templates (re-run on every render)')
p('')
for (const f of files.filter(f => f.templateCalls.length)) {
  p(`- ${f.file}: ${f.templateCalls.map(([n, c]) => `${n} x${c}`).join(', ')}`)
}
p('')
p('## Reuse candidates across files')
p('')
p(`### Identical CSS rules in 2+ files (${duplicateCss.length})`)
for (const e of duplicateCss.slice(0, TOP)) p(`- \`${e.selector}\` (${e.decls} declarations) in ${occ(e.occurrences)}`)
p('')
p(`### Identical function bodies (${duplicateFunctions.length})`)
for (const e of duplicateFunctions.slice(0, TOP)) p(`- ${e.lines} lines, as ${[...new Set(e.occurrences.map(o => o.name))].join('/')}: ${occ(e.occurrences)}`)
p('')
p(`### Same function name defined in 2+ files (${sameNameFunctions.length})`)
for (const e of sameNameFunctions.slice(0, TOP)) p(`- ${e.name}: ${occ(e.occurrences)}`)
p('')
p(`### Repeated template blocks, ${TEMPLATE_WINDOW}+ lines (${duplicateTemplate.length})`)
for (const e of duplicateTemplate.slice(0, TOP)) p(`- starts \`${e.snippet.slice(0, 70)}\` in ${occ(e.occurrences)}`)
p('')
p('## Existing shared helpers (reuse before writing new ones)')
p('')
for (const h of exportedHelpers) p(`- ${h.name} (${h.file})`)
console.log(out.join('\n'))
