---
name: vue-component-analyzer
description: Analyze Vue 3 single-file components for structure, rendering performance and code reuse, then report ranked, verified suggestions with file:line references and offer to apply the ones the user picks. Use this whenever the user asks to review, audit, analyze, optimize, refactor or clean up Vue components or the client/ frontend; asks why a page re-renders or feels slow; wants to find duplicated components, CSS, or helpers worth extracting into shared components or composables; or asks which components are too big. Use it even if they don't say "analyze" (e.g. "are the modals copy-pasted?", "what should we extract from Dashboard.vue?").
---

# Vue Component Analyzer

Review Vue 3 components and suggest changes that make them faster or easier to reuse. The work splits in two:

1. A script collects the facts that are tedious to gather by hand: sizes, risky template patterns, and code copied across files.
2. You read the flagged code and decide what is actually worth changing.

The script is fast but naive (regular expressions, no real parser). Your judgment is what makes the report useful, so verify before you report.

## Workflow

### 1. Settle the scope
Default to the whole frontend (`client/src`). If the user names a file, view or folder, analyze that, but still run the scan on `client/src`. Duplicates only show up when other files are scanned too, so report only the findings that involve the requested scope.

### 2. Run the scan
From the repository root:

```bash
node .claude/skills/vue-component-analyzer/scripts/analyze-vue.mjs client/src
```

It prints a Markdown summary. Add `--json` for every finding when a section is truncated, or `--top 30` to show more per section. It needs only Node 18+.

What it reports:
- **Component sizes:** template and script lines, with the project limits from `client/CLAUDE.md` (template 100, script 150) shown in bold. It also lists which API each component uses and how many refs, computed values and watchers it has.
- **Per-file findings:**
  - `v-for` without a key, with an index key, or combined with `v-if` on the same element
  - components used but never imported or registered
  - direct `axios`/`fetch` calls that bypass `api.js`
  - hard-coded URLs and leftover `console.log` calls
  - deep watchers, and timers or listeners that are never cleaned up
  - unused imports and static inline styles
  - local functions that re-implement an exported helper
- **Template function calls:** which component functions templates call. These run again on every render.
- **Reuse candidates:**
  - identical CSS rules in two or more files
  - identical function bodies, and function names defined in two or more files
  - repeated template blocks
  - the shared helpers that already exist

### 3. Verify every lead you intend to report
Open the source at each cited line before reporting it. Typical false positives:

- **Index keys:** these are fine on a static list that is never reordered, filtered or edited, such as fixed table headers. They matter when items can be added, removed or reordered, or when rows hold state like inputs or open `<details>`.
- **"Unresolved" components:** a component may be registered globally somewhere the scan missed, or the tag may be a deliberate placeholder. Check `main.js`. If the tag really is unresolved, it is a bug rather than an optimization: Vue renders nothing for it.
- **Template calls:** cheap formatters such as `formatDate` or `t()` are normal. A call becomes a problem only when it does real work (filtering, sorting or reducing an array) and runs many times, for example inside a `v-for` or several times per render with the same arguments.
- **"Identical" CSS:** identical CSS in two files that are meant to drift apart is not worth merging. Five copies of the same modal shell are.
- **Same-name functions:** these may do different things. Compare the bodies before calling them duplicates.

Drop anything you can't confirm. One finding that turns out wrong costs the whole report its credibility.

### 4. Look for what the scan can't see
Read the largest components and the ones with the most findings. While reading, check for the following.

**Performance**
- **Derived data recomputed in the template or in methods.** Data that is filtered, sorted or aggregated inside a template expression or a method called from it should become a `computed`, which is cached until its inputs change. Example: `getOrdersByStatus('Delivered').length` called four times re-filters all orders on every render.
- **Watchers doing a computed's job.** A `watch` that only copies a derived value into a ref adds a step for nothing.
- **Heavy work inside `v-for`.** Per-row function calls that loop over another list create O(n·m) work.
- **Eager route components.** Views imported statically in `main.js` all ship in one bundle. Route-level `() => import('./views/X.vue')` splits them. This is worth recommending when there are several large views.
- **Large lists.** Large read-only arrays held in `ref` are made deeply reactive; `shallowRef` avoids that cost. Long static lists can use `v-once`, and rows that rarely change can use `v-memo`. Only suggest these when lists are actually large (hundreds of rows or more).
- **`v-if` vs `v-show`.** `v-show` suits elements toggled often; `v-if` suits elements shown rarely, such as modals that are expensive to mount.
- **Requests fired too often.** Look for a request on every keystroke or slider move without a debounce, or the same data fetched by several components on one page.
- **Leaks.** Intervals, listeners or subscriptions with no `onUnmounted` cleanup.

**Reuse**
- **Copied modal or card shells.** Overlay, header, close button and footer duplicated across files belong in one base component with slots, such as `BaseModal.vue`. Its CSS goes with it.
- **Same helper in several files.** A function like `formatDate` or `translateCategory` defined in several files belongs in `src/utils/` or a composable. Check `useI18n`, `utils/currency.js` and `api.js` first: the cleanest fix is often to use a helper that already exists.
- **Repeated stateful logic.** Logic such as dropdown open/close plus blur handling belongs in a composable, e.g. `useDropdown()`.
- **Repeated global-looking styles.** Styles like `.btn-secondary` copied into many scoped blocks can move to the global styles in `App.vue`.
- **Inconsistent patterns.** Look for one component calling `axios` directly while the rest use `api.js`, or a mix of Options API and Composition API. The project standard is Composition API, as set in `client/CLAUDE.md`.

### 5. Rank and estimate honestly
Order findings by priority:
1. **Correctness:** problems that break behavior today, such as an unresolved component, wrong keys on reorderable lists, or leaks.
2. **Performance:** changes with a plausible user-visible effect.
3. **Reuse:** duplication. Weight it by number of copies × size.
4. **Maintainability:** size and style.

Within each level, put cheap, high-impact changes first.

Don't invent measurements. You haven't profiled anything, so say "re-filters 250 orders four times per render", not "40% faster". Mark the effort for each finding as S (under 30 minutes), M (a few hours) or L (a day or more, or touches many files).

Skip suggestions that wouldn't pay off: two copies of a three-line function, memoizing trivial expressions, or splitting a component that is only slightly over the line limit and reads clearly.

### 6. Write the report
Use this structure, so reports look the same every time and the user can choose findings by number:

```markdown
# Vue component review: <scope>

## Summary
<3-5 bullets: the most valuable changes and the overall picture, with counts>

## Findings
| # | Priority | Category | Location | Issue | Suggested change | Effort |
|---|---|---|---|---|---|---|
| 1 | Correctness | ... | `path/File.vue:123` | ... | ... | S |

## Details
<For the top 3-5 findings: why it matters, and a short before/after code sketch>

## Reuse plan
<Only if there are reuse findings: which shared pieces to create (component, composable, util,
stylesheet), what each replaces, and in what order>

## Looked fine
<Brief: patterns checked that need no change, so the user knows they were covered>

## Limits
<What this review did not cover, e.g. no runtime profiling, the scan is regex-based,
files outside the scope>

Reply with the finding numbers you want applied (e.g. "1, 3, 5").
```

Cite the real `file:line` for every finding. When a finding spans several files, list them all, or give the count and the first few.

### 7. Apply changes only after the user picks
Don't edit code while analyzing. Once the user chooses findings:
- **`.vue` changes go to the `vue-expert` agent.** In this repository, `CLAUDE.md` requires delegating any new or significantly changed `.vue` file to it. Pass the chosen findings, their locations and your suggested approach.
- **Small changes to `.js` files can be made directly.** That covers utils, composables and `api.js`.
- **Comment non-obvious changes.** Follow the project rule in `CLAUDE.md`.
- **Verify afterwards:**
  - run `cd client && npx vite build`, then delete `client/dist`
  - reload the affected pages with the Playwright tools at http://localhost:3000 and check the console for new errors
  - re-run the scan and confirm the targeted findings are gone

## Notes on the scan
- It reads `.vue` files for components, and `.js` files for exported helpers and global `app.component()` registrations.
- Thresholds are constants at the top of `scripts/analyze-vue.mjs`. Change them there if the project adopts different limits.
- It runs in well under a second on this codebase, so re-run it freely after changes.
