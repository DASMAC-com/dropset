# Context economy: images and rendered output

The image levers of [`context-economy.md`](context-economy.md) → "The
levers": a screenshot taken, a screenshot handed over, and output a
build renders. The search and read levers live in
[`context-economy-reading.md`](context-economy-reading.md), the command
and output levers in
[`context-economy-commands.md`](context-economy-commands.md).

## Image levers

- **Verifying a UI change: assert programmatically, screenshot CLIPPED.** A
  screenshot read back is a top-tier context sink: a 1280×800 capture read back
  at ≈37k is worth about twenty-five whole-file source reads, while a
  **clipped** screenshot, taken with puppeteer's `clip` against an element's
  measured bounding box, costs ~15× less than the average full capture and
  answers "does this control look right" completely. So:

  - **Assert first.** A bounding-box query plus an
    intersection/geometry check is a few hundred bytes and is *stronger*
    evidence than an image, because it is exact. Where the app has its
    own API (Grafana's `/api/search` and its log, for instance), read
    that before any pixel. Screenshot only what no API answers, **once,
    against the final tree** rather than after each edit.
  - **Clip by default.** `clip` takes the rect you just measured, so it
    costs nothing extra to author.
  - **Reserve a full viewport** for when the composition itself is the
    question, take **at most one**, and consider a smaller viewport or a
    reduced `deviceScaleFactor`.
  - **Capture at `deviceScaleFactor: 1`.** This is the second dimension,
    and the rule above bounded only the *extent* — which reads as
    complete, because clipping is the salient waste and gets followed
    while the resolution goes unexamined. A 2x capture is **four times the
    bytes** for a judgement 1x already answers. Reserve 2x for a question
    genuinely about rendering fidelity — hinting, sub-pixel spacing, a
    hairline border — and say so when you take one.

  The lever is *not* "don't screenshot" — full-frame images shown to
  the operator drive real design decisions. It is that the default
  should be clipped and the count deliberate.

  **And one case where the image IS the cheaper reliable evidence.**
  Verifying a `:hover` / `:focus` / `:active` style, do **not** read it
  back with `getComputedStyle`, page-side or over CDP: a forced
  pseudo-state does not surface in any computed-style read, and
  `page.hover()` does not produce `:hover` in headless at all. Both return
  the **resting** value with no error, which looks exactly like a broken
  CSS rule — so the cheap assertion is not merely weaker here, it is
  actively misleading. Force the state with CDP `CSS.forcePseudoState` and
  **compare rendered captures**, or read `CSS.getMatchedStylesForNode`.
  The assert-don't-screenshot rule above is right for layout and wrong for
  state styling, and this is the exception that says which is which.

- **When replacing a binary asset, compare metadata before content.**
  Reading the outgoing artifact to compare it against the incoming one
  costs a full binary Read, where `file` dimensions on both answer the
  actual question for a few hundred tokens. Ask what you are really
  comparing: dimensions, byte size, and format usually settle it, and
  looking is only warranted once the metadata says they match and you
  still disagree.

- **Treat a screenshot as a 25–60k-token result class.** An image is
  not a cheap glance: a full-viewport (2560×1440) screenshot `Read`s at
  ~30–50k tokens, and on a visual-iteration run image Reads are the top
  sink outright.

  **The price is raw bytes ÷ 4, and that arithmetic is what makes it
  predictable — so do it before the call, not after.** Pixel dimensions
  are the wrong intuition: a *250px* PNG icon at 75–85KB is
  **~20–28k tokens each**. Small on screen does not mean small in
  context; check the file size.

  Request one deliberately, and:

  - **Never re-`Read` an image already in context.** Like every tool
    result it is replayed each turn; a second Read buys the same
    ~40k twice.
  - **Prefer ONE composite capture per round** over several separate
    ones — a single frame showing the whole state beats a gallery of
    partial views at the same total question answered.
  - **Capture only the frames that prove the claim** — the
    broken→fixed pair, not a gallery — at a **reduced resolution**
    (≤1280-wide, or JPEG), so each costs a few k rather than ~45k.

  This is the live-verification discipline (the `/verify` and `/run`
  flows); a proof needs two frames, not four full-res ones.

- **Downscale a *supplied* screenshot before reading it, when the
  question is layout.** The rule above governs captures you take; a
  screenshot the user hands over arrives at full resolution, and cost
  scales with pixel count. A misaligned caption, an overflowing panel,
  or a chart standing on a divider is all legible at half resolution —
  so copy it down first and read the copy. One bare, globbable command:

  ```sh
  sips -Z 1200 <in> --out <copy>
  ```

  In a design-iteration loop every read is single-use, so repetition is
  not the problem — **resolution** is, and downscaling is roughly a 4×
  saving on the dominant sink of such a session. Keep full resolution
  only when the question really is about pixels (anti-aliasing, a
  hairline, an exact color).

- **When a supplied screenshot carries on-chain data, decode the source
  instead of reading the picture.** Distinct from the rule above: this
  one is about the transport of *evidence*, not resolution. The image is
  the *prompt*; a probe that decodes the transaction is the *evidence*.
  So when a screenshot shows on-chain state — balances, a transaction,
  an account — ask for the signature or address and decode that:
  cheaper, and strictly more precise. Downscaling remains the rule for
  layout screenshots, except where the next rule finds a cheaper source
  of truth.

- **When the question is geometry, measure the screenshot — don't read
  it.** The rules above govern *resolution* and *evidence*; this one
  governs **repetition across rounds**, which "never re-`Read` an image
  already in context" does not catch: each round of a debugging loop
  supplies a **fresh** capture, so that rule never fires. The first
  Read earns its keep — orienting, and catching a regression that only
  reads visually. Later rounds of pure geometry pay in pixels for an
  answer that is a number.

  **So: orient once, then measure.** Re-reading pixels is warranted only
  when the *content* is in doubt. For "did the crop land where I meant",
  image dimensions settle it outright — a one-line `file` call. For "is
  this centred" or "did the layout shift", the answer is an ink-band
  measurement: find the horizontal bands of non-background pixels and
  compare the element's ink centre against a known block-centred
  reference to recover the midline.

- **Inspecting rendered output — contact-sheet first, and never at
  native resolution.** The rules above cover screenshots you *take* and
  screenshots you are *handed*. A third class is output your own build
  renders — deck pages, exported frames, generated diagrams — and it is
  the most expensive of the three, because it arrives many-at-once and at
  print resolution: such a session's reads can be nearly all of its
  tool-result cost while following every other rule on this page.

  Capture resolution is a *product* decision — 3× is right for the
  deliverable. The copy you **look at** is the thing to shrink. So:

  - **Contact-sheet the recurring question.** "Did any page clip?" is one
    thumbnail-grid read, not N full-page reads — collapsing a 12-read
    sweep to 1.
  - **Read a single page downscaled**, never the native render. Every
    judgment such a session makes — does the page overflow, does the
    headline wrap, is the footer crowded — is identical at ~1200px and
    costs roughly a tenth.
  - **Re-read only the page a change can touch.** After editing one
    slide, re-render and re-read *that* slide, not a fresh full-deck
    sweep per round.
  - **Measure before you look.** If the question can be stated as a
    number — content bounding box, footer clearance, distinct-image
    count, whether two exports are byte-identical — a measurement
    answers it for a few hundred tokens, and can disprove what
    eyeballing suggests. **Never re-`Read` a frame to confirm an effect
    you have already measured.**
