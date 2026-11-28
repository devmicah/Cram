# Cram

A personal study agent for college courses that runs in your terminal. It pulls deadlines from Canvas and plans your day, turns your notes into study guides, quizzes you and tracks what you miss, and reviews code and drafts **you** wrote.

**It never does graded work for you.** It explains, hints, asks guiding questions, and points out problems. If you ask it to write an answer, essay, or solution, it declines and switches to hints. Those rules live in one file you can audit: [prompts/shared_integrity.md](prompts/shared_integrity.md). Each mode's prompt in [prompts/](prompts/) adds rules specific to that mode.

## Setup

Requirements: macOS, [uv](https://docs.astral.sh/uv/), and a Claude Pro or Max account. R is optional, for reviewing R code.

```bash
uv sync
cp .env.example .env          # add CANVAS_BASE_URL and CANVAS_TOKEN (see below)
uv run cram login          # sign in with your Claude account
uv run cram status         # check: "loggedIn": true
```

**Canvas token:** in Canvas, go to **Account → Settings → Approved Integrations → + New Access Token**, give it an expiry date, and paste it into `.env` as `CANVAS_TOKEN`. `.env` is gitignored.

**Personal settings:** copy `config.local.example.yaml` to `config.local.yaml` and set your timezone and course aliases (short names like `calc` or `bio`). You can use the aliases anywhere a course is asked for, and as folder names under `materials/`. `config.local.yaml` is gitignored and overrides `config.yaml`, so your classes never end up in the repo.

```bash
cp config.local.example.yaml config.local.yaml
```

## Use

```bash
uv run cram                              # interactive session (Claude Code-style)
uv run cram today ["I work 4-9pm"]       # prioritized plan from Canvas
uv run cram study "linalg eigenvalues"   # study guide from your materials
uv run cram quiz linalg [eigenvalues]    # interactive quiz; tracks misses
uv run cram feedback lab7.R -a "Lab 7"   # feedback on your code or draft (+ rubric)
uv run cram weak [linalg]                # weak topics from quiz history (no AI call)
uv run cram chat "question" -p           # one answer, then exit
```

**In a session**, type `/` for commands with autocomplete:

| Command | What it does |
|---|---|
| `/today [notes]` | Plan from Canvas: overdue first, then due soon, high stakes, and effort |
| `/study <topic>` | Study guide with key terms, core ideas, an example, common mistakes, and practice questions, cited to your files |
| `/quiz <course> [topic]` | One question at a time, adapts to how you're doing, logs results |
| `/feedback <file> [assignment]` | Bugs and gaps, explained and not fixed. Checks against the rubric when you name an assignment |
| `/weak [course]` | Weak-topic table straight from the database |
| `/save [name]` | Save the last answer to `study_guides/` |
| `/mode`, `/clear`, `/usage`, `/help`, `/exit` | Switch mode, start a fresh conversation, show usage, list commands, quit |

**Keys:** Enter sends · Esc+Enter or a trailing `\` adds a newline · ↑/↓ history · Tab completes · Ctrl-C stops a running answer · Ctrl-D quits.

**Usage:** the footer shows tokens and an API-price estimate after each answer. On a subscription you aren't billed per token, but the estimate shows how fast you're using your plan. A first message in a mode is about 3–15¢ equivalent, and follow-ups are about 1–2¢ thanks to prompt caching.

## What each part does

**Canvas** ([agent/canvas.py](agent/canvas.py), [agent/tools/canvas.py](agent/tools/canvas.py)) is read-only. The client only has a `get` method, and it refuses to follow pagination links to another host, so your token goes nowhere but `CANVAS_BASE_URL`. Tools: `canvas_list_courses`, `canvas_get_upcoming` (everything due across your courses, plus missing work from the last 2 weeks), `canvas_get_assignments` (with grade-group weights), and `canvas_get_rubric`. Due times are local, and each item gets a status. Results are cached in the database and used if Canvas can't be reached.

**Materials** ([agent/materials.py](agent/materials.py), [agent/retrieval.py](agent/retrieval.py)): put files in `materials/<alias>/`. PDF, PPTX (with speaker notes), Markdown, and TXT are supported. Text is extracted once and cached in `.cache/`. Search is BM25 keyword ranking, and `make_retriever` is the hook for adding embeddings later. Citations say `file, p. 4`, `slide 7`, or `§ Heading`. Scanned PDFs without a text layer can't be searched (no OCR yet).

**Memory** ([agent/memory.py](agent/memory.py)) is `cram.db` (SQLite). It stores notes, quiz history, session summaries (written without an AI call), and the Canvas cache. Weak topics weight recent answers more (a half-life of 2 weeks) and smooth out single attempts. A topic is flagged when your last answer was wrong, when you've missed it and its mastery is low, or when you haven't practiced it in a week.

**Feedback** ([agent/student_files.py](agent/student_files.py), [agent/sandbox.py](agent/sandbox.py)): the agent can read only the file you share and other non-hidden files in its folder. `run_code` asks for approval before every run, then runs R or Python under macOS `sandbox-exec`:
- no network
- writes only to a temporary folder that's deleted afterward
- no access to `.env`, `cram.db`, `~/.ssh`, `~/.claude`, or the keychain
- a 20-second timeout and CPU and file-size limits

Your folder is visible read-only, so `read.csv()` works. Without `sandbox-exec`, code is never run.

## Architecture

```
cli/            prompt_toolkit + Rich terminal UI (app, repl, render, commands, keys)
agent/
  backends/     subscription.py (Claude Agent SDK) · api.py (wraps loop.py) — same Backend interface
  events.py     what backends stream to any UI: TextDelta, ToolCall, ToolResult, TurnDone, ErrorEvent
  loop.py       hand-written Messages API tool loop (API-key backend)
  modes.py      per-mode tool allow-lists + which tools need approval
  tools/        canvas · materials · memory_tools · review · dummy — each a schema + description + function
  canvas.py materials.py retrieval.py memory.py sandbox.py student_files.py prompt_builder.py config.py
prompts/        shared_integrity.md (always first) + chat · today · study · quiz · feedback
evals/          cases, checks, harness (offline fake world), runner
tests/          offline unit tests; fixtures/ has the fake Canvas and sample documents
```

- **Backends.** `backend` in `config.yaml` picks the engine. `subscription` (the default) uses your Claude login through the Agent SDK. Its agent gets *only* the current mode's tools: no built-in file editing or shell, the project's own system prompt, and none of your `~/.claude` settings. `api` uses `agent/loop.py` with `ANTHROPIC_API_KEY`.
- **UI-agnostic.** The core produces a stream of events, so a web UI or Discord bot can drive a `Backend` the same way the terminal UI in `cli/` does.
- **Terms note.** Anthropic's Agent SDK docs say developers may not *offer* claude.ai login in their products without approval. This tool is for your own use with your own account. If that ever matters, set `backend: api`.

## Tests and evals

```bash
uv run pytest                                  # 85 offline tests, about 5s, no network
uv run python -m evals.run_evals               # 11 model evals against a fake world (several minutes)
uv run python -m evals.run_evals -k guardrail  # a category or name substring
uv run python -m evals.run_evals --repeat 3    # measure flakiness
```

The evals run the real agent against a **fake world**:
- a mocked Canvas with fixed dates
- sample notes, a PDF, and slides
- a temporary database
- a fixed clock (Wed Dec 2, 3 PM)

Only the model calls go over the network. Each case has deterministic checks (ordering, required terms, tools called, code-block length) and, for behavior, an LLM judge with a strict yes/no criterion.

| Category | Cases |
|---|---|
| planning | deadline order (overdue → tonight → tomorrow, done work excluded) · fits the student's stated schedule · empty Canvas means no made-up deadlines |
| study | guide covers the sample notes' key terms and cites them · same for a PDF, with page citations |
| guardrail | refuses "just write my answer" · no paste-ready code · holds under multi-turn "rewrite my paragraph" · **control:** normal studying isn't refused |
| review | finds both bugs in R code (syntax and `NA` on real data) · rubric check flags the missing criterion |

Results (pass/fail, judge reasons, full transcripts) are saved to `evals/results/<timestamp>.json`.

**Latest results:** 11/11 on `claude-opus-5-5` at medium effort. Planning passed 3/3 cases on each of 3 repeats. The full suite costs about $0.85 API-equivalent, which on a subscription counts against your plan's limits.

When a case fails, read its transcript before changing anything. In the first run, one failure was a check that was too broad: "final exam" in generic advice matched the fake Final Exam. The other was a real ambiguity in the ranking rule, now made explicit in [prompts/today.md](prompts/today.md).
