# INSTRUCTION.md — run the factory, start a job, follow it

## 1. Install
```
python -m pip install -e .
# optional, for the real-browser check:  python -m pip install playwright && python -m playwright install chromium
```
Needs Python 3.10+, git. For Node repos also node 22 and pnpm 10; Docker for PostgreSQL.

## 2. Point it at an open-weight model (one line)
Any OpenAI-compatible server works (Ollama, vLLM, LM Studio, a hosted free endpoint):
```
export FACTORY_BASE_URL=http://HOST:PORT/v1
export FACTORY_MODEL=qwen2.5-coder:32b
export FACTORY_API_KEY=...            # any value for local servers
```
Switching model = change `FACTORY_MODEL` (and the URL/key if the server changes).

## 3. Start a job
Hands-off, against a private GitHub repo (clone → build → second check → push to `main` → watch for new issues):
```
export GITHUB_TOKEN=...               # or use an SSH URL (git@github.com:ORG/REPO.git)
factory-auto --repo-url https://github.com/ORG/REPO --problem @problem.md
```
Rehearse without pushing: add `--no-push`. One-shot on a local folder: `factory "<request or @file>" --repo ./app`.

## 4. Follow it through each stage
`plan` → `baseline` → `write_tests` → `code` → `verify` → `ship`.
- Live: stdout summary at the end; each job writes to `~/.factory/auto/runs/<job>/`
  (`plan.json`, `baseline.json`, `qa_tests.json`, `round_N/report.md`, `usage.jsonl`, `ship.json`).
- In the repo after a job: `FACTORY.md` and `factory-logs/` (prompts, plans, reports, usage).

## 5. Reporting to the big screen (off by default)
```
export FACTORY_FLOOR_ENABLED=1
export FACTORY_FLOOR_URL=https://factory-floor.therixai.com/v1/events
export FACTORY_TOKEN=...              # team token from the organisers
```
Nothing is sent unless all three are set. `FACTORY_FLOOR_DRY_RUN=1` writes the events to
`floor-events.jsonl` instead of sending, so you can inspect them first.

## 6. Unclear spec
The factory never waits for a person: it picks the smallest reasonable reading, writes the
assumption to `FACTORY.md` / `factory-logs/`, and carries on.

## Optional environment
`FACTORY_INSTALL_CMD`, `FACTORY_PRE_TEST_CMD` (e.g. start the database), `FACTORY_START_CMD` + `FACTORY_APP_URL`
(browser check), `FACTORY_GIT_NAME` / `FACTORY_GIT_EMAIL` (commit identity, default `factory-bot`).
