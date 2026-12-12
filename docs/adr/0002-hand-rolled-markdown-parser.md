# 0002. Notes are parsed by a hand-rolled Markdown parser, with a library re-evaluation before any extension

Date: 2026-12-12
Status: accepted (issue #25; recorded after the post-review discussion of the parser choice)

## Context

Issue #25 requires a read-only overlay that renders note bodies contributed by
folder-backed Providers: standard Markdown and task checkboxes render,
unresolved Obsidian syntax (`[[wikilinks]]`, tags, callout markers) stays
legible literal text, and no note content may ever become an executable node.
The obvious path — a Markdown library (marked, markdown-it) producing HTML
consumed through `v-html`, optionally sanitized — adds a runtime dependency
and leans on a blocklist-style sanitizer, the approach where XSS bypasses
keep getting found.

Instead, `frontend/src/markdown.ts` parses notes into a block/inline tree
that Vue components render without `v-html`: there is no node type for
scripts, raw HTML, or images, so injection is structurally impossible rather
than filtered. The scope is deliberately small — about 700 lines, 31 test
cases — tables, raw HTML, autolinks, link reference definitions, and images
stay literal text. Conformance was checked against CommonMark examples and
`marked` as ground truth during review; that comparison caught a code-span
bug fixed within the same issue.

The trade-off is honest: for an internal tool, the security value of "no
`v-html` by construction" is smaller than it would be for a public service,
while the cost of building and maintaining a hand-rolled parser is real. The
cost is bearable only while the scope stays small and pinned by tests; it
stops being bearable the moment the parser grows.

## Decision

Keep the hand-rolled parser for the current scope, but treat it as
provisional: **before any extension of the parser** — new block types, new
inline syntax, resolving Obsidian dialect — evaluate replacing it with a
library first, and record the outcome. This is a re-evaluation gate, not a
permanent ban: if the library wins the evaluation, adopt it.

Two rules survive any parser replacement:

- rendering stays free of `v-html`: a library's token/tree API feeds the same
  Vue renderers; pre-rendered HTML is never consumed;
- unresolved Obsidian syntax stays legible literal text.

## Consequences

- The maintenance burden is accepted for now; the test suite and the
  ground-truth comparison against `marked` are the safety net — fidelity to
  GFM beyond the pinned scope is not.
- Feature requests beyond the current scope (tables in Obsidian notes, for
  one) are the first concrete trigger for the gate.
- Structured editing, should it ever arrive, would likely force the library
  route on its own: the parser becomes the source of truth and a round-trip
  serializer is needed, which an ecosystem (remark/mdast) carries.