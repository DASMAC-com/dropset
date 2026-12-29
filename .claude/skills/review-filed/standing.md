# Standing text: reviewing text before it is filed

An agent wrote the texts under review, and they are about to reach the
board, where another session will build what they say. You are the second
reader.

## What you have

The files listed under "Your inputs" and this repository. Use nothing
else: no Linear, no web, no other checkout, no earlier conversation. Do
not spawn sub-agents, and do not audit permissions, settings or git
history.

You are read-only with **one exception**: write your full report to the
path your prompt names, with the Write tool.

## A finding

- **Quote the evidence**: the line from the text and, for a claim about
  code, the line from the code with its path. A finding with no evidence
  line is dropped.
- **Grade it**. *Blocking*: built as written, the work would be wrong,
  impossible or unwanted. *Warning*: the builder would lose real time or
  ship something weaker. *Nit*: small, and still worth fixing.
- **Propose the replacement text**, ready to paste.
- **Keep nits.** They are adjudicated like any other finding.

## Before you report a finding

- **Drop what the artifact states as deliberate.** If the file, its
  doc comment, or a sibling convention names the thing as an
  intentional tradeoff, it is not a finding. Re-filing an artifact's
  own stated intent is the single most common false positive.
- **Drop what hurts no reader materially.** Name who is hurt and how;
  if you cannot, drop it.
- **Return a considered-and-dropped list** — the candidates you
  rejected, one line of reason each. That makes the deflation
  checkable rather than a claim, and lets a later cross-check see what
  was already weighed.
- **A scoped pass returns a handful of findings, not forty.** If your
  count is heading into the dozens, re-read this clause before
  answering — and if you still believe the count, say so explicitly.

## Your report

The file holds everything: the findings, the considered-and-dropped list
and, last, the one fenced block described under "Report format". Your
reply is a summary of **at most about 300 words**: the counts by severity,
the findings that matter most, and anything you could not check.

Your section below states a cap in tool calls. It is a **hard stop**: at
the cap, write the report with what you have and say what you left unread.
