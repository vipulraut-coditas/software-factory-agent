# Software Factory: an autonomous Planner + QA + Coder pipeline on open models

Give it a problem statement, a GitHub repo, or both. It plans, writes the tests first, codes,
verifies, and ships, with **no human in the loop**. It talks to any OpenAI-compatible endpoint
(hosted open-weight models, Ollama, vLLM, LM Studio, llama.cpp) and needs **no tool calling and no
JSON mode**, so small and free open models work. No frontier models are required or used.

```
plan -> baseline -> write_tests -> code -> verify --FAIL--> code ...
                                              \--PASS / BLOCKED / STOP--> ship
```

| Stage | Who decides | What it does |
|---|---|---|
| plan | model + code checks | repo map -> pick files -> plan JSON (criteria + tasks) -> plan check (max 2 corrections) |
| baseline | code | runs the existing tests, saves per-test results; BLOCKED if tests cannot run |
| write_tests | model + code safety | QA writes tests **before** any code exists, in small chunks; new files only, inside test folders |
| code | model + code safety | one call per task, then one call per fix; JSON edits; tests are protected from the coder |
| verify | **plain code** gate + model review | newly failing tests, vanished/skipped old tests, weakened tests, criteria without a passing test; Critical/High review findings go back to the coder |
| ship | code | apply patch, commit as `factory-bot`, **second check on a fresh clone**, then push (optional) |

The verdict (`PASS`, `FAIL`, `BLOCKED`, `STOP`) is always decided by code, never by the model.
Exit codes: 0 PASS, 1 FAIL, 2 STOP, 3 BLOCKED.

---

## Quick start (5 minutes)

**Needs:** Python 3.10+, git. For Node repos also Node 22 and pnpm 10 (and Docker for PostgreSQL).

```bash
git clone <this repo> && cd <this repo>
python -m pip install -e .
```

**1. Point it at a model** (environment variables, or a `.env` file; see `.env.example`):

```bash
export FACTORY_BASE_URL=https://your-endpoint/v1     # any OpenAI-compatible URL
export FACTORY_API_KEY=your-key                      # any value for local servers
export FACTORY_MODEL=your-model-name                 # e.g. qwen3-coder-next, qwen2.5-coder:32b
```

**2. Start the dashboard and press Start** (easiest):

```bash
python -m factory.dashboard            # then open http://127.0.0.1:8765
```

On the start page give **a GitHub link, a problem statement, or both** (at least one is required):

| You give | The factory does |
|---|---|
| GitHub link only | clones the repo and works on its open issues, then keeps watching for new ones |
| Problem statement only | builds it in a fresh local repo (a GitHub link inside the text is used as the repo) |
| Both | clones the repo and builds the problem, then watches its issues |

"Push to main" is **off** by default (a rehearsal). Tick it only when you want the factory to push.
Keys and tokens are never typed into the page: they are read from the environment the dashboard was started in.

**3. Or use the command line**

```bash
# hands-off, against a GitHub repo
export GITHUB_TOKEN=...                               # private clone, push, issue polling
factory-auto --repo-url https://github.com/OWNER/REPO --problem @problem.md
factory-auto --repo-url https://github.com/OWNER/REPO --problem @problem.md --no-push   # rehearsal
factory-auto --problem "Build a small todo REST API"                                    # no repo: new local one

# one-shot on a local folder
factory "Add a /health endpoint returning {status: ok}" --repo path/to/repo --apply
```

---

## The dashboard

A Jira-style board for every run: the agent pipeline at the top, then the tasks by state
(To Do, In Progress, In QA Review, Rework, Done, Blocked), criteria against their tests, QA rounds,
a live activity feed and the assumptions the factory made. It refreshes every 2 seconds and listens on
localhost only.

```bash
python -m factory.dashboard --runs-dir ~/.factory --port 8765
python -m factory.demo --delay 4        # offline sample run (scripted model) with a QA rework round
```

## Settings

All settings are environment variables (or `.env`):

| Variable | Meaning | Default |
|---|---|---|
| `FACTORY_BASE_URL` | OpenAI-compatible endpoint, ending in `/v1` | local Ollama |
| `FACTORY_API_KEY` / `FACTORY_API_KEY_ENV` | key, or the name of the variable that holds it | none |
| `FACTORY_MODEL` | model name | `qwen2.5-coder:32b` |
| `FACTORY_TIMEOUT` | seconds per model call (use 600 on slow shared servers) | 300 |
| `FACTORY_TEST_TIMEOUT` | seconds per test run | 600 |
| `FACTORY_MAX_ROUNDS` | code/verify rounds before STOP | 3 |
| `FACTORY_PARALLEL` | agents allowed to work at the same time (1-4). Shared GPUs like 1-2 | 2 |
| `FACTORY_MAX_TOKENS` | max output tokens per call | 12000 |
| `FACTORY_QA_CHUNK` | acceptance criteria per QA call | 3 |
| `GITHUB_TOKEN` | private clone, push, issue polling | none |
| `FACTORY_INSTALL_CMD`, `FACTORY_PRE_TEST_CMD` | install step; e.g. start the database | auto |
| `FACTORY_START_CMD` + `FACTORY_APP_URL` | enables the real-browser smoke check | off |
| `FACTORY_GIT_NAME` / `FACTORY_GIT_EMAIL` | commit identity | `factory-bot` |

Switching model means changing `FACTORY_MODEL` (and the URL and key if the server changes).
### Parallel agents

The coding stage runs up to `FACTORY_PARALLEL` agents at once. The plan's tasks form a graph: a task starts when
everything it `depends_on` has finished and no running task touches the same files, so two independent tasks are
coded side by side. As soon as a task is coded, the QA agent reviews just that task (while the other agent codes the
next one); a Critical/High finding triggers one immediate fix pass for that task. QA test writing also runs its
criteria chunks in parallel. After all tasks, the normal full test run and QA gate still decide the verdict.
Set `FACTORY_PARALLEL=1` for strictly one agent at a time.

Good open models: Qwen3-Coder, Qwen2.5-Coder 32B, DeepSeek-Coder-V2, Llama 3.3 70B. The model
call retries on 402, 429 and 5xx with back-off, so rate-limited free endpoints still work (slowly).

## Reporting to a live status screen (off by default)

The factory can send heartbeats to a "factory floor" server. Nothing is sent unless **all three** are set:

```bash
export FACTORY_FLOOR_ENABLED=1
export FACTORY_FLOOR_URL=https://your-floor-server/v1/events    # base URL or the full /v1/events URL
export FACTORY_TOKEN=...                                        # your team token
```

- A heartbeat goes out **every 60 seconds** from a background thread, so a slow model call cannot stall it.
  The dashboard sends one too while it is idle, and a stage or status change sends one straight away.
- It stays under 30 messages a minute, sends running token totals per model, and never lets a failed
  report crash a run.
- `FACTORY_FLOOR_DRY_RUN=1` writes the events to `floor-events.jsonl` instead of sending them.
- Keep the token in the environment only. Never commit it.

## Change requests and logs

The factory keeps working after the first job and accepts new work at any time, until `--max-minutes`
(default 480):

- **New GitHub issues** on the repo are picked up automatically and built (polled every `--poll` seconds).
  With push on and a token set, the factory comments the result on the issue.
- **Dashboard**: while a run is active, use the **Change request** box that appears under the start form and press
  "Send change request". It shows how many are queued and accepted, and each is built after the current job. From the command line, drop a `.md` file into
  `<workdir>/inbox/`.
- Runs started from the dashboard **stay open** (also without a GitHub repo, `--watch` on the command line) so a change
  request can arrive at any time. Press **Finish (send done)** in the Change request box to end the run cleanly:
  the factory completes the current job, sends `done` and exits. A new run can then be started.
- A job that crashes is recorded and the factory moves on to the next request.

Every job is logged in the target repo under `factory-logs/<job>/` (request, plan, tests, per-round reports,
usage, events, patch). `FACTORY.md` holds the decisions, assumptions, where it got stuck, and a **change
history** table of every request in order. Tokens and keys are scrubbed before anything is written.

The factory never waits for a person. When a spec is unclear it picks the smallest reasonable reading and
records the assumption in `FACTORY.md`, and `human_interventions` stays at 0.

## What a run produces

Per job, in `~/.factory/.../runs/<job>/` (outside your repo): `plan.json`, `repo_map.txt`, `baseline.json`,
`qa_tests.json`, `round_N/report.{json,md}`, `usage.jsonl` (agent, tokens and seconds per call),
`events.jsonl` (feeds the dashboard), `rejected_replies.log` (model replies that failed validation),
`final.patch`, `summary.json`, `ship.json`.

In the target repo after a job: `FACTORY.md` and `factory-logs/` (prompts, plans, reports, usage).

## Safe by design

- Your repo is **never edited directly**. Work happens on a copy in `run_dir/work`.
  `--apply` puts a PASSing patch on a new branch `factory/<run>`.
- Pushing needs an explicit choice (`--no-push` flag / the checkbox on the start page), and the
  second check on a **fresh clone** must pass first. A failed push rolls back.
- Secrets (`.env`, `*.pem`, `*.key`, ...) are never read into prompts or written. Paths that leave the repo are rejected.
- The coder cannot edit tests. A test that was removed, skipped or weakened is a failure.
- Nothing ever asks a question: an unclear spec becomes a recorded `assumption`, and the factory carries on.
- Every commit uses the factory's own identity (`factory-bot`).

## Test command detection

pytest (default, also for empty repos), Maven, Gradle, Jest (needs `jest-junit`), Vitest. Override with
`--test-cmd` (`{run_dir}` is substituted) and `--junit-glob`.

## Troubleshooting

| You see | Do this |
|---|---|
| `401` | wrong or missing key: check `FACTORY_API_KEY` |
| `404` | wrong URL: it must end in `/v1` |
| `402` / `429` | rate limit or no credits: the factory waits and retries; use another model if it keeps happening |
| `502` / `503` | the model server is restarting: wait 10 to 20 seconds, the factory retries |
| `BLOCKED` | the tests could not run: open `round_N/report.md` and `factory.log` |
| `STOP` | 3 rounds or the same problems twice: read `round_N/report.md` for what was left |
| answers very slow | shared servers are slow: raise `FACTORY_TIMEOUT`, run one job at a time |

## Develop and test

```bash
python -m pytest        # 57 tests, a scripted fake model (factory/fakes.py), no network
```

Covers unit tests, the verify scenarios (feature missing, built, test weakened, broken code),
full-graph runs (pass, fix loop, STOP, BLOCKED, greenfield), the start page and the reporter.

The factory has been run end to end on small Python problems with real open models. A larger,
multi-file stack (Node, React, PostgreSQL) goes through the same stages but should be rehearsed
with `--no-push` before a real run. More detail in `INSTRUCTION.md`.

## License

MIT, see `LICENSE`.
