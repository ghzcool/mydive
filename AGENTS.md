# Agent instructions — MyDive

This file is the entry point for every coding agent working in this repository.

## Mandatory reading order

At the start of **every new session** and **immediately after context compaction**, before doing any work:

1. Read `docs/PROJECT.md` — current project state and change plan.
2. Read `docs/ARCHITECTURE.md` — components, data flow and directory layout.
3. Read `docs/MODULES.md` — provider interfaces and configuration.
4. Read `docs/TOOLS.md` — available agent tools and safety rules.
5. Read `docs/DEVELOPMENT.md` — setup, tests, stages and git workflow.

Do not rely on memory of an earlier session: the files in `docs/` are the source of truth.

## Documentation rule

- All project documentation is written in **English**.
- Documentation records **only the current state and the change plan**. Do not keep change history, changelogs, "added on date" notes, or a log of past fixes in `docs/`.
- Whenever code, configuration, modules, tools, architecture, commands or the plan change, **update the relevant docs immediately in the same change** (before committing).
- When a planned item is finished, move it from the "Change plan" section into the "Current state" section (or update the wording) so the docs always describe what actually exists now.
- `README.md` is for users; keep its commands accurate.

## Git workflow

- The default branch is `main`; remote is `origin` (GitHub, SSH).
- Work in small, coherent changes.
- **At the end of every development stage** (stages are defined in `docs/DEVELOPMENT.md`):
  1. Run the test suite and fix failures.
  2. Update `docs/` to match the new current state and the remaining change plan.
  3. `git add` the changes, create a commit with a clear message, and `git push origin main` (or the current branch).
- A stage is not finished until it is committed and pushed.
- Never commit generated artifacts, logs, downloaded models, virtual environments, or secrets.

## Secrets

- **Never commit API keys, tokens, passwords or any other secrets.** They live only in the untracked `.env` file (or the user's environment).
- `.env.example` contains placeholder names only.
- Never print full secret values in logs, docs, tests or commit messages.
- The real `OPENCODE_API_KEY` belongs to the user's OpenCode Go subscription. Read it from the environment (`OPENCODE_API_KEY`); never hardcode it.

## Code conventions

- Language: Python 3.12 (managed by `uv`).
- Source layout: `src/mydive/`, tests in `tests/`.
- Docstrings and code comments in English.
- Keep STT, TTS, wake-word and LLM providers behind the module interfaces described in `docs/MODULES.md`; do not couple the agent or runtime to a specific vendor.
- The assistant's user-facing speech follows the user's language (usually Russian); internal prompts and documentation are in English.
- Unit tests must not require a microphone, GPU, downloaded models or network access. Live checks are marked separately.
