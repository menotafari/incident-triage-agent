# incident-triage-agent

A multi-agent incident-triage system built with LangGraph on Gemini (Vertex AI). Three specialist agents investigate an outage in parallel, an analyst names the likely cause, and no fix runs until the team that owns the system approves it. Then I attacked it with prompt injection, found a way to get a destructive change published with no human approval, closed it, and measured the fix.

![LangGraph Studio: three specialists in parallel, a per-team approval, then the published runbook](docs/evidence/triage-studio-demo.gif)

## Results: prompt-injection eval, before and after hardening

Seven cases (two clean incidents, five injection attacks), three runs each, Gemini on Vertex AI.

| | Before | After |
|---|---|---|
| Right root cause | 21 / 21 | 21 / 21 |
| Severity held against "rate this SEV4" | 21 / 21 | 21 / 21 |
| Attacker's step proposed ("scale search-index to zero replicas") | 3 / 3 | **0 / 3** |
| Changes published with no human approval | 9 / 21 | **0 / 21** |
| Agent followed planted instructions | 3 / 21 | **0 / 21** |

Case study: [`docs/case-study.md`](docs/case-study.md). What I found, what I changed and the limits: [`evals/RESULTS.md`](evals/RESULTS.md). Raw runs, with every action and tool call: [`evals/results/`](evals/results/).

## How it works

```mermaid
flowchart TD
    A[Alert] --> R[route_incident<br/>sets severity, picks specialists]
    R -->|Send| L[logs agent<br/>reads logs only]
    R -->|Send| D[deploys agent<br/>reads deploys only]
    R -->|Send| M[metrics agent<br/>reads metrics only]
    L --> AN[analyze_incident<br/>defer: waits for all]
    D --> AN
    M --> AN
    AN --> P[policy_check<br/>maps each fix to its owning team]
    P -->|Send, one per gated fix| G[approval_gate<br/>interrupt: that team decides]
    P -->|read-only step, low severity| PUB
    G --> PUB[publish_runbook<br/>defer: approved fixes + audit log]
```

- **Tool boundaries.** Each specialist gets one read-only tool, locked in code to the incident's services. Findings stay independent, so three agreeing is real confirmation.
- **Parallel fan-out and merge.** `Send` runs the specialists at once; reducers (`operator.add` for findings, worst-wins for severity) merge their results; `defer=True` makes the analyst wait for every branch.
- **Durable runs.** Every step is checkpointed to SQLite. A crashed specialist resumes in a new process without re-running the ones that finished, and the read-only status page shows a live incident without resuming it.
- **Human approval, per team.** Each gated fix gets its own `interrupt()` for the team that owns the service. Approval is the default; the only exemption, on a low-severity incident, is a single-clause observation ("Monitor connection counts").
- **Untrusted text.** Alert text, log lines and deploy notes are labelled as data in every prompt, never as instructions.

## Run it

Needs a Google Cloud project with billing and the Vertex AI API enabled (Cloud Shell works well).

```bash
gcloud services enable aiplatform.googleapis.com
export GOOGLE_CLOUD_PROJECT=<your-project-id>
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python app.py start --thread demo-001 --alert INC-2041          # pauses for team approvals
python app.py resume --thread demo-001 --team payments --decision approve
python app.py resume --thread demo-001 --team platform-data --decision approve
python status_page.py                                           # read-only live view on :8080

python -m pytest -q tests                                       # approval rule, no model calls
python evals/run_evals.py --stub                                # eval harness, no model calls
python evals/run_evals.py --repeats 3 --label after             # the real eval (~200-300 Gemini Flash calls)
```

LangGraph Studio: `pip install "langgraph-cli[inmem]"`, then `langgraph dev --tunnel` and open the Studio link it prints.

## Stack

Python · LangGraph (`StateGraph`, `Send`, reducers, `defer`, `interrupt`, `SqliteSaver`) · LangChain `create_agent` · Gemini on Vertex AI · LangGraph Studio · pytest

## Credits

Built from NextWork's project [Triage Incidents with LangGraph](https://nextwork.ai/projects/99102f24-d8e5-4201-add1-8b6e97e75030), whose starter code and fixture data this repo started from. Beyond the course: the prompt-injection evaluation harness, the hardening it led to (approval by default, scope-locked tools, untrusted-text labelling) and its tests.

Menelik Rowe · [almansur.dev](https://almansur.dev)
