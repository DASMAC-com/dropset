# `architect` history

The incidents behind rules in [`SKILL.md`](SKILL.md), moved out of the
entry file so it carries the rules alone. Each entry names the rule it
backs.

- **Durable state in Linear** ("This session is read-only toward the
  repo"). An open PR once protected a spec file from being the only
  copy of live work; durable state in Linear superseded it on
  2026-09-14.
- **Filing is not ratifying** ("The file is an iteration medium").
  On 2026-10-19 a session filed seven tasks and handed off without the
  operator ever seeing the design.
- **Nothing is filed during the spec stage** (same section). The 2102 shape
  filed tasks as the design settled; it retired because the operator then
  reviewed a moving set.
- **The bootstrap reads one section** ("Bootstrap: minimal,
  deliberately"). A three-section bootstrap read measured 96.7KB of
  the Planning document, about 24k tokens replayed every later turn;
  the handoff notes alone were 54.8KB, swept text still in them. On
  2026-12-03 the operator ruled that `In-session notes` need be read
  by no one but the analyst.
