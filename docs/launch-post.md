# LinkedIn launch copy

Two deliverables, both final. Every factual claim in them was verified on 2026-07-30:
`pip install execution-journal` from the index, 91 tests, CI on 3.10 and 3.12, zero runtime
dependencies, 0.126 ms per step measured, the arXiv title, and the EU AI Act date.

**Post the feed post first.** LinkedIn gives native posts far more reach than its article format,
and suppresses posts containing external links — so put the repo link in your own first comment,
not the body. Publish the article a day or two later and link it from the comments, so the two
aren't competing for the same impressions.

**Attachments:** `docs/linkedin-hero.png` on the post. `docs/linkedin-hero.png` and
`docs/demo.gif` in the article, at the marked points.

---

## 1. Feed post

Your agent logs can tell you what happened. They can't tell you why.

When a multi-step agent does something surprising, the useful questions aren't in the trace: what
was it trying to do, why did it pick that action, who allowed the side effect, and which output
came from which step? Spans don't carry those, because intent, justification and authority were
never fields in a log line.

So I built the smallest thing that records them: execution-journal. Goal, justification, artifacts
and approvals as first-class fields, linked into a graph, in one SQLite file. Zero dependencies. A
decorator or a context manager to adopt.

The part I didn't expect to be the interesting part: you can make the model write the
justification itself. Inject a required `justification` parameter into every tool schema, and the
same generation that picks the action also states why it picked it.

It's v0.1 and I'd call it an experiment. Three bugs I hit while building it taught me more than
the features did — including one where five concurrent tasks produced a journal graph that quietly
lied about which step called which.

pip install execution-journal

If you run local agents: is a model-written justification worth the tokens to you, or is a
developer-written one enough?

> **First comment (post this yourself, immediately):**
> Repo, MIT licensed: https://github.com/Harsh-Dhingra/execution-journal — the three bugs are
> written up in the README and the issues, if you want the unflattering version.

---

## 2. Article

**Title:** Your agent logs can tell you what happened. They can't tell you why.

**Subtitle:** Building a minimal execution journal — and the three bugs that taught me more than
the features did.

---

When a multi-step agent fails or does something surprising, the first question is never "what
ran?" It's *what was it trying to do, why did it pick that action, who allowed the side effect,
and which output came from which step?*

Flat chronological traces can't answer those, and not because they're badly built. The answers
were never recorded. Intent, justification, authority and artifact provenance are not fields in a
log line, so you end up reconstructing the agent's reasoning by guessing.

Over a few days I built the smallest thing I could that records them.

> Logs record what happened. A journal records why: goals, justifications, artifacts, and
> approvals, linked into a graph you can search and replay.

**[IMAGE: docs/linkedin-hero.png]**

Three families of fields are the whole idea:

- **Intent** — `goal`, and `justification`: why this step, now.
- **Evidence** — `inputs`, `outputs`, and content-hashed `artifacts`, so an output traces back to
  the step that produced it.
- **Authority** — `approval`: who allowed a side effect, and who refused one.

Plus `parent_id` on every entry, which makes a run a graph rather than a timeline. It lands in one
SQLite file per project, with zero runtime dependencies, and the file itself is the deliverable —
attach it to a bug report, hand it to a reviewer, archive it for an audit.

### Where the "why" actually comes from

The obvious approach is to write justifications yourself at each call site. That works, and for
deterministic paths — retries, fallbacks, verification steps — it's the right answer, because the
reason genuinely is a design decision. But it's static, it's the reason you *intended* rather than
the one that applied, and it's the part developers skip.

The more interesting approach is to make the model do it. Before the tool schemas go to the model,
inject a required `justification` parameter into each one. Then the same generation that chooses
the action also states why:

```json
{"name": "github_search",
 "arguments": {"query": "approval gate",
               "justification": "The question references this codebase; I need the approval
                                 implementation before answering."}}
```

The integration strips the field before the real tool runs — your tool function never sees it —
and writes it to the entry, tagged with where it came from. Cost is a few tokens per call.
Coverage is every dynamic decision, in the model's own words, at the moment of decision.

**The caveat matters as much as the mechanism.** A model-declared justification is the agent's
*stated* reason, not verified ground truth. Models produce plausible post-hoc rationalisations,
and the reasoning-faithfulness literature is clear that a stated reason need not be the operative
one. So the claim is deliberately narrow: this records asserted intent, with provenance and
timing. That's the record an auditor asks for, and a debugging signal that localises where the
agent's world-model went wrong. Verifying that a justification is *true* is out of scope, and I'd
rather say so than imply otherwise.

**[IMAGE: docs/demo.gif — the demo run that ships with the repo, filtered by search]**

### The three bugs that taught me the most

**1. The integration that could never have worked.** I wrote an adapter for a tool-calling library
from memory of its API, and it was clean. Then I installed the actual library and drove it with a
stub provider. It raised `TypeError` immediately: the entry point iterates the tool list before it
reaches the branch that supports the object I was passing, so that branch is unreachable. It also
silently drops your tools entirely unless you set an unrelated parameter. The fix was to stop
fighting it and inject on the function signature instead, which is what it actually reads.

**2. The injection that silently did nothing.** Anthropic puts a tool's JSON Schema under
`input_schema`. OpenAI puts it under `function.parameters`. My injector only knew about
`parameters` — so against Claude, the whole mechanism was a no-op. No error, no warning, just no
justification, forever. That one is why I now read the provider's own docs before writing the
adapter rather than after.

**3. The graph that lied.** Five asyncio tasks journaling concurrently produced a *chain* instead
of five siblings: `task_1` parented to `task_0`, `task_2` to `task_1`. No exception, no log line —
just a false execution graph, which is the one thing this library exists to get right. The parent
stack was a plain list shared across tasks; a `ContextVar` per run fixed it. Most agent frameworks
are async, so anyone adopting it would have hit this on day one.

The pattern in all three: I found them by testing against the real thing instead of my confident
memory of it. A later adversarial review pass found seven more, including one where a docstring
I'd written promised behaviour the code didn't deliver.

### Where this sits

Between cloud tracing platforms — chronological spans, no intent or approval semantics, and your
run history living on someone else's server — and heavyweight governance machinery, with
cryptographic receipts and formal policy engines. This is the lightweight embeddable middle: a
minimal schema, in a local file, at a decorator's adoption cost.

A June 2026 survey, *From Agent Traces to Trust: A Survey of Evidence Tracing and Execution
Provenance in LLM Agents* (arXiv:2606.04990), maps out this gap fairly precisely, and this is one
concrete minimal implementation of what it calls for. The timing is not accidental either: the EU
AI Act's obligations for Annex III high-risk systems apply from 2 August 2026, which turns
"reproduce this decision" from a nice property into something someone will eventually ask you to
produce.

### What it is, and what it isn't

It's v0.1: `pip install execution-journal`, 91 tests, CI on Python 3.10 and 3.12, zero runtime
dependencies, and about 0.1 ms of overhead per step — noise next to any model call.

It is **not** a dashboard. There's no server, no live view, no CLI. You get a SQLite file and a
self-contained HTML page you generate on demand and open from `file://`. If you want a
team-visible dashboard over a fleet of agents, this isn't that tool, and I'd rather say so than
let a screenshot imply otherwise. It's built for the local-first case: one run, one file, handed
to a human who needs to see what the agent did and who approved it.

I'm treating it as an experiment rather than a finished product, and the open issues are the
honest list of what's missing — a CLI, an index across runs, framework adapters. Bug reports and
adapters are the most useful things anyone could send.

MIT licensed: **github.com/Harsh-Dhingra/execution-journal**

Two things I'd genuinely like answers to, if you build agents:

1. Is a model-written justification worth the tokens to you, or is a developer-written one enough
   for your debugging?
2. What would you need before you'd attach a journal file to a bug report — or hand one to an
   auditor?
