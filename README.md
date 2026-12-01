<p align="center">
  <img src="assets/banner.svg" alt="cram, a study partner for your terminal. A looping chat shows it planning your day, quizzing you, reviewing code, and declining to write an essay." width="100%">
</p>

A study agent for college courses that runs in your terminal, powered by Claude.

- **Plan.** Pulls your Canvas deadlines and tells you what to do today.
- **Calendar.** Spreads your work over a date range by deadline and grade weight, and exports it to your calendar.
- **Study.** Turns your notes, slides, and PDFs into study guides.
- **Quiz.** Asks one question at a time and remembers what you miss.
- **Feedback.** Reviews code and drafts you wrote against the rubric.

It won't write your assignments. Ask it to, and you'll get hints instead.

## Quick start

You need macOS, [uv](https://docs.astral.sh/uv/), and a Claude Pro or Max account.

```bash
git clone https://github.com/devmicah/Cram.git && cd Cram
uv sync
cp .env.example .env                              # add your Canvas URL + token
cp config.local.example.yaml config.local.yaml    # add your courses + timezone
uv run cram login                                 # sign in with Claude
uv run cram
```

To get a Canvas token, go to **Account → Settings → New Access Token**.

## Commands

| Command | Does |
|---|---|
| `cram` | Start a session |
| `/today` | Plan your day from Canvas |
| `/plan 2026-12-01 2026-12-14` | Day-by-day calendar for that range, saved as `.md` and `.ics` |
| `/study linalg eigenvalues` | Make a study guide from `materials/linalg/` |
| `/quiz linalg` | Quiz you and track weak topics |
| `/feedback hw.R Lab 7` | Review your file against the assignment rubric |
| `/weak` | Show topics to review |
| `/save` | Save the last answer |
| `/help` | Show all commands |

Each command also works from the shell, for example `cram today` or `cram quiz linalg`.

## Setup notes

- **Courses:** set short names in `config.local.yaml`, then put your files in `materials/<name>/` (PDF, PPTX, MD, TXT).
- **Study hours:** set how many hours a day `/plan` can fill with `study_hours` in `config.local.yaml`, or just tell it ("I work Saturdays").
- **Private by default:** `.env`, `config.local.yaml`, your materials, `plans/`, and `cram.db` are gitignored.
- **Read-only Canvas:** Cram never submits or changes anything in Canvas.
- **Safe code runs:** code runs in a sandbox with no network, only after you approve it.

## Development

```bash
uv run pytest                        # offline tests
uv run python -m evals.run_evals     # model evals against a fake Canvas
```

The academic-integrity rules are in [prompts/shared_integrity.md](prompts/shared_integrity.md).
