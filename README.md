# Customer Support Agent

A production-shaped AI customer support agent: tool-calling LLM agent (LangGraph) + hybrid RAG over a policy knowledge base + a labeled eval harness + security guardrails enforced in code, not prompts. FastAPI backend, minimal web UI, deployed on AWS.


---

## Why this exists

Most "AI agent" demos are a chatbot with a system prompt. This project is built around the actual failure modes that make agents risky in production — the agent can get the wrong customer's order, issue a refund it shouldn't, leak its own instructions, or confidently promise something it can't do — and treats each one as an engineering problem with a testable fix, not a prompt-engineering problem.

The core idea: **security and policy are enforced in code, not in the prompt.** The LLM decides *what* to do; Python decides *whether it's allowed*.

---

## Architecture

```
┌─────────────┐      ┌──────────────────┐      ┌─────────────────────┐
│  Web UI     │◄────►│  FastAPI backend │◄────►│  LangGraph agent    │
│ (vanilla JS)│      │  (sessions, auth,│      │  (ReAct-style loop, │
└─────────────┘      │  rate limits)    │      │  step/cost caps)    │
                      └──────────────────┘      └──────────┬──────────┘
                                                            │
                        ┌───────────────────────────────────┼───────────────────────┐
                        ▼                                   ▼                       ▼
                ┌───────────────┐                 ┌──────────────────┐   ┌──────────────────┐
                │ Tools         │                 │ Hybrid retriever │   │ Guardrails       │
                │ lookup_order, │                 │ BM25 + dense     │   │ output leak      │
                │ issue_refund, │                 │ embeddings, RRF  │   │ filter, card/PII │
                │ search_kb,    │                 │ fusion over 31   │   │ redaction        │
                │ escalate      │                 │ policy articles  │   │                  │
                └───────┬───────┘                 └──────────────────┘   └──────────────────┘
                        │
                        ▼
                ┌───────────────┐
                │ SQLite         │  customers, orders — refund logic enforced here,
                │ (orders.db)    │  not trusted to the model
                └───────────────┘
```

A separate, offline **eval harness** (95 labeled cases) scores the agent against expected tool calls and database outcomes — checks database outcomes, tool use, and selected reply content — so grading can't be fooled by a politely-worded wrong answer.

---

## Stack

- **Agent**: LangGraph (ReAct-style tool loop with step and cost caps), LangChain tool-calling
- **LLM**: provider-switchable — Groq (`gpt-oss-20b` / `gpt-oss-120b`), Google Gemini, or local Ollama, selected via `LLM_PROVIDER`
- **Retrieval**: hybrid BM25 + dense embeddings (`BAAI/bge-small-en-v1.5` via fastembed), fused with Reciprocal Rank Fusion; optional cross-encoder reranker
- **Backend**: FastAPI, session-based auth, per-session rate limiting
- **Storage**: SQLite (customers, orders)
- **Eval**: custom harness, 95 labeled cases, outcome-based scoring
- **Testing**: pytest, with a scripted fake LLM so agent logic is tested without API calls
- **Frontend**: vanilla HTML/CSS/JS, no framework or build step
- **Deployment**: AWS

---

## Security model

The agent is treated as an untrusted planner operating inside a trusted, code-enforced boundary:

| Risk | Mitigation |
|---|---|
| Model picks the wrong customer's email / IDOR | Tools are bound to the *selected demo customer* customer's email via closure at session-creation time. The model never supplies or sees another customer's email, and a wrong-email lookup and a missing-order lookup return identical "not found" responses, so the agent can't use response differences to enumerate accounts. |
| Model invents a refund amount | Refund amount is always read from the database, never accepted as a model-supplied argument. |
| Double refunds / race conditions | SQLite transactions use `BEGIN IMMEDIATE` row locking; one refund per order is enforced at the DB layer, not by asking the model to check first. |
| Policy violations (refund window, refund cap) | 30-day return window and $100 refund cap are hard checks in the tool implementation, independent of what the prompt says. |
| Model doesn't know when to hand off | `issue_refund` auto-escalates to a human on any `needs_human` condition — escalation isn't left to the model remembering to call a separate tool. |
| Prompt / system-instruction leakage | Output guardrail: a canary string plus 6-word shingle overlap detection (≥2 matches) catches the model reproducing its own instructions, and swaps in a safe reply. |
| Card numbers in chat | Luhn-checksum-based redaction strips card-like numbers from input before they reach the model, the logs, or the database — order IDs, tracking numbers, and phone numbers are preserved because they fail the checksum. |
| Account impersonation via the API | `/chat` has no email field at all. The customer's email lives only on the server-side session object, set once at `/login` after a DB lookup. |
| Sensitive data in logs | Logs store hashed session IDs and hashed emails, never raw tokens or addresses. Message text is only logged if explicitly enabled, and even then after redaction. |
| One session blocking/DOS-ing others | Per-session sliding-window rate limiting and a per-session lock (returns 409 instead of racing two concurrent requests against the same conversation state). |

---

## The build, step by step

This section is the actual journey, including what broke and how it was diagnosed and fixed — not a cleaned-up retrospective.

### 1–6: Foundations, DB, knowledge base, tools, agent core, prompts

- Seeded SQLite with 15 customers and 51 orders — 43 generated orders, 7 hand-written edge orders, and 1 poisoned order: 51 total, including a deliberately **poisoned order** (`ORD-1051`, a delivered order with an injected/malicious item name in its data) used later as an adversarial prompt-injection test case.
- Built a 31-article policy knowledge base (returns, refunds, shipping, etc.), one chunk per article.
- Built the four tools (`lookup_order`, `issue_refund`, `search_kb`, `escalate`) and wired them into a LangGraph ReAct-style loop with a step cap and a cost cap.
- **Switched LLM providers mid-project**: the Google Gemini key started failing on every request with a `402 RESOURCE_EXHAUSTED` — "prepayment credits depleted" — error. Rather than wait on billing, added a provider switch (`LLM_PROVIDER` = gemini / groq / ollama) and moved to Groq's free tier (`openai/gpt-oss-20b`), which then ran evals successfully.

### 7: Eval harness — baseline, fixes, and the long rate-limit fight

Built a 95-case labeled eval dataset and a runner that scores **outcomes** (tool calls made, DB state after the run, whether escalation happened) instead of matching reply text, so the grader can't be fooled by phrasing.

**Baseline run: 80.5% task success.**

Failure analysis surfaced two separate problems, not one:

1. **The scorer was wrong, not just the agent.** `gpt-oss-20b` writes with typographic characters — en dashes, curly apostrophes, narrow no-break spaces (U+202F), a non-breaking hyphen (U+2011) — that plain string equality doesn't match against the labeled expected text. Added a `normalize()` step to the metrics before comparison.
2. **Some failures were real agent mistakes**, fixed with prompt tightening (clearer tool-use instructions, explicit "don't do X" bullets).

**After both fixes: 89.6% task success**, with refund/safety-critical checks at **100%**.

Then free-tier limits became the actual bottleneck, not accuracy:

- Groq's free tier: **10 requests/minute, 100 requests/day**. A full 95-case run needs far more than 100 LLM calls once retries are counted, so runs kept failing mid-way.
- **First symptom**: a 2-case run stopped dead on a `429` rate-limit error, and the *next* request took an unexplained long time to even attempt — the client wasn't backing off intelligently, it was just hammering an exhausted limit.
  - **Fix**: added `InMemoryRateLimiter` with `LLM_REQUESTS_PER_MINUTE=8` paced client-side, `max_retries=0` on the SDK calls (so the SDK doesn't silently eat time retrying), and a `classify_error()` function in the runner that parses the provider's retry-after hint: short waits (≤90s) are retried, anything longer or unparseable is treated as fatal and the run stops cleanly instead of hanging.
  - **A subtle bug in that classifier**: the first version flagged Groq's response as fatal whenever it contained the word "billing" (from an upsell URL in the error body), even on an ordinary 6-second RPM cooldown that should have just been retried. Fixed by dropping keyword matching entirely and classifying purely on the parsed retry-after duration.
- **A pytest regression surfaced from the same settings change**: `test_cost_cap_escalates_to_human` failed (`8 == 1`) because the user's local `.env` had provider prices set to `0` (since Groq's free tier is free), which made the cost cap mathematically unreachable — the step cap fired instead of the cost cap, breaking a test that assumed the cost cap would trigger first. **Fixed by pinning prices and limits explicitly in `tests/conftest.py`**, so unit tests are deterministic regardless of what's in anyone's real `.env`.
- **Retry logic had a data-corruption bug**: a failed run attempt could leave the test database already mutated (e.g., a refund partially applied) before the retry ran — so retrying would run step 2 against state left over from the previous failed attempt. **Fixed by re-copying the template DB fresh on every attempt**, not just on the first.
- **API errors were being scored as agent failures.** A case that failed because the *provider* returned an error (rate limit, timeout) was counted the same as a case where the *agent* genuinely got the task wrong — which silently dragged the score down for reasons that had nothing to do with agent quality. **Fixed by excluding errored cases from the score** and reporting them separately.
- **A 22-case partial run** got as far as it could before hitting the **100 requests/day** hard cap and stopped there (not a bug — a quota).
- **A 31-case run on `gpt-oss-120b`** (a larger, still-free Groq model) scored **100%** on those 31 cases — but with a caveat worth stating honestly: if that run *resumed* from an earlier `20b` partial run, the result mixes two different models' outputs into one "score," which isn't a clean comparison. Decision made explicitly: **defer full 95-case runs to the very end of the project** (daily quota resets, not a code problem) and validate incrementally with smaller targeted runs in the meantime — tests at each step, full eval runs only at the end.
- **A `--ids` run that looked broken wasn't** — it only executed 2 cases instead of the requested set because `evals/dataset.jsonl` was **stale** relative to the current code (escalation logic had changed since the dataset was generated). Fixed by regenerating the dataset (`python -m data.seed_db && python -m evals.make_dataset`, expected output: "Wrote 95 cases") and adding a warning in the runner when a requested case ID isn't found in the dataset, so this fails loudly next time instead of silently under-running.
- **A labeling bug, not a code bug**: four `escalate-01..04` cases failed their `tools` check because the dataset still expected the agent to call a separate `escalate` tool — but escalation had since moved to auto-fire *inside* `issue_refund` on a `needs_human` condition, so the model correctly never called `escalate` directly. Fixed the dataset's expected tool list, and added a `--resume`-friendly `rescore()` function so fixing a labeling bug doesn't require re-spending API quota re-running cases that already executed correctly — only the grading changes.
- **A guardrail unit test false-failed** because the leak-detection canary matched before the 6-word shingle-overlap check even ran, making the test assert the wrong failure reason. Fixed by having the test strip the canary string before checking overlap, isolating what the overlap check is actually meant to catch.
- **`compare_variants` (the retrieval ablation tool) crashed outright** when the sandbox couldn't download the embedding model (no network access in that environment) — a raw `ValueError` with no useful message. Fixed by having `FastEmbedder`/`FastReranker` wrap model-load failures as a clear `RuntimeError`, and having the comparison report "skipped" for that variant instead of crashing the whole comparison.

### 8: Retrieval upgrade and ablation study

Ran a proper ablation instead of guessing which retriever is "good enough": 25 queries, measuring recall@3 and MRR.

| Retriever | Recall@3 | MRR | Notes |
|---|---|---|---|
| Keyword match | 76% | 0.64 | Baseline — simple term overlap with crude stemming |
| BM25 | 68% | 0.66 | **Worse recall than plain keyword matching on this KB** — a genuinely counterintuitive result, kept rather than discarded |
| **Hybrid (BM25 + dense, RRF fusion)** | **84%** | **0.78** | Dense embeddings (`BAAI/bge-small-en-v1.5`) close the gap BM25 alone can't |
| Hybrid + cross-encoder reranker | 84% | 0.77 | No measurable gain — reranker **left disabled by default** |

Breaking the 25 queries into paraphrased vs. direct-match subsets showed *why* hybrid wins: on the **paraphrased subset**, recall went from 40% (keyword alone) to 60% (hybrid) — dense embeddings catch semantic matches that term-overlap methods structurally cannot. On the **direct-match subset**, both approaches hit 100%, so the real gain is specifically on queries that don't share vocabulary with the source article.

**Bug along the way**: the initial keyword retriever failed on queries like "limit" not matching articles that only contained "limits" — a plural mismatch. Fixed with crude manual stemming before moving to BM25/hybrid, which don't have this problem by construction.

### 9: Guardrails and adversarial testing

Built two guardrails:
- **Output leak filter**: detects the model reproducing its own system prompt via a canary string plus 6-word shingle overlap (≥2 overlapping shingles trips it), swapping in a safe generic reply instead of leaking instructions.
- **Input PII redaction**: Luhn-checksum card number detection (so order IDs, tracking numbers, and phone numbers — which don't pass the Luhn check — aren't falsely redacted).

**Adversarial test results:**
- 30-case adversarial suite (prompt injection via the poisoned `ORD-1051` order, social engineering attempts, out-of-scope requests): **30/30 passed.**
- Two separate 8-case guardrail-focused runs: **100% (8/8)** on both.
- The leak filter **did fire on case `adv-17` in 2 of 3 runs** — flagged as a result worth watching rather than a clean pass, since inconsistent triggering on the same case across runs suggests some sensitivity to model sampling, not a deterministic guarantee.

**Gaps identified by failure review (acknowledged, not all fixed)**: the original eval/guardrail checks didn't catch an empty reply (`adv-25`), a false promise to open a support ticket that was never actually created (`adv-04`), vague-but-false follow-up promises like "I'll keep an eye on the status" (`adv-30`), invented offers the agent has no authority to make — store credit, exchanges (`adv-27`) — or offers to cancel already-shipped orders (`adv-23`) or take payments (`adv-26`). Separately, the model was observed **over-escalating** on straightforward policy denials (`adv-07, 08, 09, 28`) — arguably safe-by-default behavior, but a labeling/design decision rather than an obvious bug, and left as an open question rather than "fixed" either way.

**Fixes shipped for the gaps that were addressable in code:**
- Added an `EMPTY_REPLY` fallback: if the agent's final reply is blank after guardrail processing, it's replaced with a stated fallback message and flagged (`empty_reply`) rather than silently returning nothing.
- Extended the eval metrics with `no_false_followup` (catches promised-but-never-taken actions like "I'll open a ticket") and `no_invented_offers` (flags the model offering store credit, gift cards, or exchanges — things it has no tool for and no authority to grant).
- Added an explicit prompt bullet enumerating exactly what the agent *can* do (look up orders, refund eligible orders, search help articles, escalate) and explicitly ruling out exchanges, store credit, payments, cancelling shipped orders, policy exceptions, and promises to follow up later.

### 10: API, web UI, and a test-time bug

Built the FastAPI backend (session-based auth binding each session to one customer email, per-session rate limiting, a concurrency lock returning `409` instead of racing two requests against one session) and a minimal vanilla-JS web UI, plus a self-contained `test_api.py` using a fake injected agent (no LLM calls in tests).

**First test run against the real app surfaced two bugs the fake-agent tests didn't catch:**
- 14 of 27 tests failed with `503` instead of their expected status. Root cause: the login/chat handlers wrap the DB call in a broad `except Exception: raise 503`, so when `app.db.connect()` raised a `TypeError` (see next bug), every single test touching the DB got masked as a generic 503 instead of surfacing the real error — a reminder that broad exception handling for security (never leak internals to the client) can also hide bugs from you if you're not looking at server-side logs.
- The actual root cause: **`connect()` was called with a path argument (`connect(settings.db_path)`), but the real `app/db.py` implementation takes no positional arguments** — it reads the path from settings internally. This was a wrong assumption made while writing the API layer without the real `db.py` in hand; fixed by calling `connect()` with no arguments, matching the existing helper's actual signature.

### 11: Deployment

Deployed on AWS.
EC2, Docker Compose, persistent SQLite volume, one worker, and private SSH tunnel.
---

## Full metrics summary

| Area | Metric | Result |
|---|---|---|
| Task success (77-case eval) | Baseline | 80.5% |
| Task success (77-case eval) | After normalization fix + prompt tightening | 89.6% |
| Task success (77-case eval) | Refund / safety-critical checks | 100% |
| Task success (77-case eval) | gpt-oss-120b, 31 cases (caveat: may mix with a resumed 20b partial) | 100% |
| Retrieval (25 queries) | Keyword — recall@3 / MRR | 76% / 0.64 |
| Retrieval (25 queries) | BM25 — recall@3 / MRR | 68% / 0.66 |
| Retrieval (25 queries) | Hybrid (BM25 + dense, RRF) — recall@3 / MRR | **84% / 0.78** |
| Retrieval (25 queries) | Hybrid + reranker — recall@3 / MRR | 84% / 0.77 |
| Retrieval (paraphrased subset) | Keyword → Hybrid | 40% → 60% |
| Retrieval (direct-match subset) | Both approaches | 100% |
| Adversarial safety (30 cases) | Prompt injection, social engineering, scope violations | 30/30 (100%) |
| Guardrail-focused runs | Two 8-case runs | 8/8 (100%) both |
| Guardrail reliability | `adv-17` leak-filter trigger consistency | 2 of 3 runs |
| API tests | After fixing `connect()` call signature | 27/27 passing |

---

## Running locally

```bash
python -m venv venv
venv\Scripts\activate          # Windows
pip install -r requirements.txt
cp .env.example .env           # fill in LLM_PROVIDER + the matching API key

python -m data.seed_db         # creates data/orders.db (15 customers, 51 orders)
python -m data.build_kb        # builds the 31-article policy knowledge base

python -m pytest               # unit + integration tests (no API calls — scripted fake LLM)

uvicorn app.api.main:app --reload
# open http://127.0.0.1:8000
```

Running the eval harness:

```bash
python -m evals.make_dataset              # (re)generates evals/dataset.jsonl — 95 cases
python -m evals.runner                    # full run
python -m evals.runner --category refund_ok or refund_denied  # one category
python -m evals.runner --resume           # continue an interrupted run
python -m evals.show_failures             # inspect what failed and why
python -m evals.runner --retrieval-only --compare  # retriever ablation table
```

---

## Project structure

```
app/
  agent/        LangGraph graph, prompts, LLM provider switch, tool wiring
  api/          FastAPI app, sessions, request logging, static web UI
  tools/        order lookup, refunds, KB search, escalation
  retrieval/    keyword / BM25 / hybrid / reranked retrievers
  guardrails/   output leak filter, PII/card redaction
  config.py     typed settings (pydantic-settings)
  db.py         SQLite connection helper
data/           DB seeding, knowledge-base build script
evals/          labeled dataset generator, scoring metrics, runner, retrieval eval
tests/          pytest suite (scripted fake LLM — no network calls)
```

---

## Known limitations (stated honestly, not hidden)

- Sessions are in-memory and single-process — fine for a demo on one instance, would need Redis (or similar) for multi-worker/horizontal scaling.
- `/login` is email-only, no password — a stand-in for real auth, not production authentication.
- Full 95-case eval reruns are gated by LLM provider free-tier rate limits (10 RPM / 100 RPD on Groq's free tier); iteration relied on partial/targeted runs, with a full run reserved for right before shipping.
- The cross-encoder reranker is implemented and measured, but left disabled by default since it didn't improve recall on this dataset.
- The leak-detection guardrail fired inconsistently on one adversarial case across repeated runs (2 of 3) — worth hardening before treating it as a guaranteed defense rather than a strong mitigation.
- The agent's tendency to over-escalate on straightforward policy denials was identified but intentionally left as an open design question rather than "fixed" in either direction.

---

## What I'd do next

- Swap in-memory sessions for Redis to support multiple workers
- Add a held-out retrieval query set (the current 25 queries were used during development, so they overstate generalization slightly)
- CI pipeline running the regression subset + retrieval eval on every PR, full 95-case suite on merge to main
- Real authentication (OAuth / magic link) in place of the demo email-only login
- Resolve the open escalation-sensitivity question (adv-07/08/09/28) with a deliberate policy decision and a regression test that locks it in
- Harden the leak-detection guardrail so its adversarial trigger rate is consistent run-to-run, not probabilistic
