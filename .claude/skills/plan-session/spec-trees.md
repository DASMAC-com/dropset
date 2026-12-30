# Spec trees: break-down, reading down, writing up, freeze

The `plan-session` skill's spec-tree rules past round zero, read when the
marker check reports `BREAK-DOWN DUE` or the session is a child design
or a parent's findings write.

**Break-down.** The marker check reports four counts against four
dev config knobs: open items and ticks cap one round
([`review-rounds.md`](review-rounds.md) → "One round's asks"), while lines
and rounds (`spec.max_lines`, `spec.max_rounds`) only advise.
Child designs are proposed on total size only, lines or rounds, never
on a round's asks, and the operator may decline. On
`BREAK-DOWN DUE`, the next announcement leads with a
`NEEDS-CONFIRM` break-down proposal atop the spec: which
sections become child designs, and the decision paragraph each
leaves behind. On the operator's yes, cut each to that
paragraph, make its full text a child design's brief in the
task list, snapshot, and reset the count. On a no, record one
line in the spec (declined, date, counts) and propose again only
when a different knob trips. Every limit applies at every level of the
tree.

**Reading down.** A child (or a task built from the parent)
reads the parent's `# Design spec` section, then every findings
block after it (`linear_issue.py read --out`, then slices, never
the whole body), no higher ancestor unless a question turns on
it. A finding beats the spec, a later finding an earlier one.

**Writing up.** A parent's spec is presumptive; a parent that has filed children
is Done, never reopened, and a child never edits its spec text. Once the child's
spec is agreed,
`linear_issue.py append --id ENG-<parent> --file <scratch>/findings.md`: one
block headed `# Findings from child design <n>, <date>`, each finding a line or
two naming the part of the spec it refines or changes and the sibling designs or
filed tasks it touches, by number, bodies unread. It lands after
`End of design spec.`, beyond a `spec` replace, and `spec` refuses a closed
issue. A higher ancestor's change is appended to that ancestor the same way;
name the numbers in the handoff. It is the one write on another issue, never its
state, title or edges. Findings outgrowing the spec call for a new design that
rewrites it.

**Freeze.** Frozen is computed, never written, and Done is not
frozen: `spec_tree.py status ENG-<n>` prints frozen or open.
