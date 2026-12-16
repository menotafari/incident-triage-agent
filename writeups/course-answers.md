# Course write-up answers

Answers to the NextWork ✍️ prompts, written from our own runs (`smoke-001`, the three specialist runs on INC-2041, `parallel-001` crash, `parallel-002`). Source material for `docs/case-study.md`.

## Step 1 · What does the smoke workflow prove about the starter setup?

The smoke run proves my starter setup works end to end before I add any agents. When `app.py start --thread smoke-001` reaches `WORKFLOW PAUSED` with an approval payload, it confirms five things at once:
- My Google Cloud project, billing and Vertex AI API are working.
- The pinned packages installed cleanly.
- The Gemini model call authenticates and returns structured output.
- The deterministic policy check routes a risky incident to the human approval gate.
- `interrupt()` pauses the graph while `SqliteSaver` saves the thread's state to `incident_checkpoints.db`.

That last part means a later `resume` in a fresh process can pick the run up where it stopped. So if something breaks later, I know it's in the multi-agent code I write, not the environment underneath it.

## Step 2 · What are we doing in this step? (Build specialist agents)

In this step we turn the single analyst into three specialist investigators: logs, deploys and metrics. Each one is its own LangChain agent, built with `create_agent` on Gemini 3.7 Flash, and each has three things:

- **One tool, one lane.** The logs agent gets `search_logs`, the deploys agent gets `recent_deploys`, and the metrics agent gets `metric_window`. Each can only read its own kind of evidence.
- **A focused prompt.** Each agent is told what it's investigating and to base every claim on what its tool returns.
- **A fixed report format.** Every agent returns the same structured finding: `summary`, `evidence`, `suspected_cause` and `severity`. That gives the coordinator three reports it can compare side by side in the next step.

Then we test each specialist on its own against INC-2041, the checkout outage, using `python3 specialists.py <specialist> INC-2041`. All three rated it SEV1 and found the connection-pool problem from different angles:
- The deploys agent named the cause, d-1042, which changed `maximumPoolSize` from 50 to 5.
- The logs agent found the pool dropping to 5 connections and the timeouts that followed.
- The metrics agent found pool usage stuck at a ceiling of 5 while the queue of waiting requests climbed to 41.

We're building and testing the specialists one at a time before wiring them into a graph. That way, if the team gives a wrong answer later, we already know each investigator works alone, and the problem must be in the routing, the parallel run or how the findings get combined.

## Step 2 · What evidence identified d-1042 or the connection-pool change?

**The deploys specialist identified d-1042.** Its `recent_deploys` evidence shows the deploy reached checkout-api at **14:02 UTC** with the change "Tune DB connection pool: maximumPoolSize 50 -> 5." That was ten minutes before the alert reports HTTP 500s starting at 14:12. It was the only agent that could connect the failure to a specific change and the team that owns it (payments).

**The other two specialists confirmed the pool change on their own, without seeing the deploy record:**
- **Logs:** at 14:02:07, checkout-api's connections to orders-db "dropped 41 -> 5". By 14:11:58 the pool was full (total=5, active=5, idle=0, waiting=9). At 14:12:03, requests were timing out after 3000 ms with 21 waiting, and `POST /checkout` was returning 500s with `SQLTransientConnectionException`.
- **Metrics:** `db_pool_active` fell from 23 to a flat ceiling of 5 at 14:05, while `db_pool_waiting` went from 0 to 41. The error rate rose from 0.4% to 18.4%, and p95 latency went from 230 ms to over 3,000 ms. orders-db connections fell from 46 to 6, and its CPU *dropped* from 39% to about 11%. That means the database wasn't overloaded: the bottleneck was checkout-api's own connection pool. payments-gateway stayed healthy, which ruled it out.

The change from 50 to 5 in the deploy matches the "41 → 5" in the logs and the flat line at 5 in the metrics. Those three sources, plus the order of events (deploy at 14:02, pool capped by 14:05, errors from 14:12), point to d-1042 as the cause. No single specialist could have proved it alone: metrics and logs could only say "the pool shrank to 5", and only the deploy record explained why.

## Step 2 · How do the three tool boundaries keep each investigator focused?

Each specialist gets exactly one tool, and that tool can only read one kind of data:

- **Logs investigator → `search_logs(service, min_level)`.** It can only read log lines, for one service at a time, filtered by level, and capped at the last 25 lines.
- **Deploys investigator → `recent_deploys(service)`.** It can only read the deploy history: what changed, when, and which team made the change.
- **Metrics investigator → `metric_window(service)`.** It can only read time series for one service.

These limits keep each agent focused in three ways.

1. **It can only reason from its own evidence.** The metrics agent saw the pool cap at 5 and the waiting queue climb to 41, but it had no deploy data, so it described the cause as the pool being "constrained or throttled" and didn't guess at a reason. Only the deploys agent could name d-1042, because only its tool could see deploy records. That keeps each finding honest: every claim traces back to data the agent actually pulled.
2. **The findings stay independent.** None of the agents read the others' data, so when all three arrive at the same pool change from different directions, they genuinely confirm each other. In our run, the deploys said "50 -> 5", the logs said "41 -> 5", and the metrics showed a flat line at 5. That's three separate lines of evidence, not one theory repeated three times.
3. **The limits are enforced in code, not just in the prompt.** Every tool is read-only and takes one service at a time, so an agent can't wander across every system or change anything. The logs tool returns 25 lines at most, so it can't flood the model's context. In our run, the logs agent made three tool calls, looking at checkout-api and the services it depends on. That still kept it inside its lane.

The narrow tools also make failures easy to contain. If the metrics backend goes down (the `TRIAGE_FAIL=metrics` switch simulates this), only one investigator fails, and the other two still report back.

## Step 3 · What are we doing in this step? (Route alerts in parallel)

In this step we connect the three specialists into a single LangGraph workflow, so one alert triggers a coordinated investigation:

1. **Router (`route_incident`).** An "incident commander" model reads the alert and sets a first severity. It then chooses which specialists to send: all three for SEV1 or SEV2, and only the one or two most relevant for SEV3 or SEV4. The router's choice and its reason go into the audit log.
2. **Parallel fan-out (`Send`).** `dispatch_specialists` sends one `Send("investigate", …)` per chosen specialist, so logs, deploys and metrics all run at once instead of one after another. Each copy gets the same brief: the alert, plus the services to check (the failing service and the ones it depends on).
3. **Safe merging with reducers.** Several branches write to the shared state at the same time, so two fields get merge rules. `findings` uses `operator.add`, which adds each specialist's report to the list instead of overwriting it. `severity` uses `highest_severity`, so if any specialist says SEV1, the incident stays SEV1.
4. **Deferred synthesis (`analyze_incident`, `defer=True`).** The analyst waits until every specialist has finished. It then combines all the findings into one diagnosis: the most likely cause, the evidence behind it, and one reversible fix. From there it goes through the same policy check and approval gate as before.

For INC-2041, all three specialists investigate in parallel. The analyst then joins the deploy record (d-1042, 50 → 5), the logs (connections 41 → 5, timeouts) and the metrics (pool capped at 5, 41 requests waiting) into one diagnosis, likely "roll back d-1042". Because it's SEV1, it pauses for human approval.

Running the specialists in parallel makes the investigation faster. The reducers mean no finding gets lost or overwritten, and deferring the analyst means the diagnosis is never built from only part of the evidence.

## Step 3 · How do reducers and deferred execution support the parallel graph?

When the router sends logs, deploys and metrics at the same time, all three branches finish in the same step and try to write to the shared state together. Reducers and deferred execution make that safe.

**Reducers decide how simultaneous writes combine.** Without one, a field only accepts one value per step. Our first run (`parallel-001`) crashed with `InvalidUpdateError: At key 'findings': Can receive only one value per step`, because three specialists returned findings at once. We added two reducers to `IncidentState`:
- `findings: Annotated[list[dict], operator.add]` adds each specialist's report to the list instead of overwriting it, so the analyst receives all three.
- `severity: Annotated[str, highest_severity]` keeps the worst rating any branch reports. In `parallel-002`, the logs specialist said SEV2 while deploys and metrics said SEV1. The reducer kept SEV1, so a milder opinion couldn't lower the incident's severity and get it past the approval gate.

**Deferred execution decides when the next step runs.** Marking `analyze_incident` with `defer=True` makes it wait until every branch has finished. It then runs once, with all the findings in hand. Without it, an analyst could start as soon as the fastest specialist finished, diagnose from part of the evidence, or run more than once.

**Together** they turn three independent investigations into one combined result. In our run, the analyst saw the deploy record (d-1042, pool 50 → 5), the logs (Hikari pool exhausted, timeouts) and the metrics (pool capped at 5, 41 requests waiting). It linked them into a single diagnosis and proposed rolling back d-1042. The reducers kept every finding, and the deferral meant the analyst only started once all of them were in.

## Step 4 · What are we doing in this step? (Resume a crashed specialist)

In this step we make the parallel workflow survive a crash without throwing away finished work. If the metrics specialist fails partway through, the logs and deploys findings that already completed should stay saved, and only metrics should run again.

We make three changes to `app.py`:

1. **Report what was saved when a run fails.** A new `display_failure()` function reads the thread's latest checkpoint with `graph.get_state(config)`. It prints the error, which specialists' findings are already stored, and which node is still waiting to run (`snapshot.next`). Wrapping the stream in `try/except` replaces a raw traceback with that summary.
2. **Let a failed thread resume without a decision.** `--decision` becomes optional. With a decision, `resume` still answers the approval gate. Without one, it passes `None`, which tells LangGraph to carry on from the checkpoint and retry whatever is pending.
3. **Prove it.** `TRIAGE_FAIL=metrics` makes the metrics tool raise "Metrics backend timed out", so the run fails with logs and deploys saved and `investigate` waiting to re-run. After `unset TRIAGE_FAIL`, `python3 app.py resume --thread crash-001` starts a fresh process that runs only the metrics specialist, then continues to synthesis and the approval gate.

This works because the graph streams with `durability="sync"` into `SqliteSaver`. Each finished branch's output is written to SQLite as a pending write before the step completes, so when one sibling crashes, the others' work is already on disk. In a real incident, that means an outage in one backend doesn't cost you the model calls, time and money already spent on the other investigations.

## Step 4 · How did the checkpoint prevent repeated specialist work?

The three specialists run in the same LangGraph super-step. When the metrics branch crashed with "Metrics backend timed out", the logs and deploys branches had already finished. Because the graph runs with `durability="sync"` on `SqliteSaver`, LangGraph wrote their finished outputs to `triage_checkpoints.db` as **pending writes** on the `crash-001` thread before the step as a whole failed. The failure summary showed this directly: `Saved findings: logs, deploys` and `Waiting to re-run: investigate`.

When I ran `python3 app.py resume --thread crash-001` in a brand-new process, `graph_input` was `None`. That told LangGraph to load the thread's latest checkpoint and finish the step it was in, not start over. It saw that the logs and deploys tasks already had saved writes, so it reused them and only re-ran the task without a result: the metrics investigation. The terminal printed only `metrics specialist investigating...` and `metrics specialist done: SEV1`. No logs or deploys lines appeared a second time. The metrics agent found `db_pool_active` capped at 5 and `db_pool_waiting` at 41 from 14:05 UTC, rated it SEV1, and the run went straight on to the analyst.

Once metrics finished, the `operator.add` reducer merged its finding with the two saved ones. The deferred `analyze_incident` node then ran once with all three, just as it would have without the crash. It named d-1042 (HikariCP `maximumPoolSize` 50 → 5) and proposed rolling it back, and the SEV1 policy paused the run at the approval gate.

So the checkpoint did two jobs. It kept the work that succeeded, and it recorded exactly which work was still pending. That saved two model-driven investigations, with their time, tokens and cost, and the recovery worked across processes. The same thing would hold if the CLI or the whole machine had died mid-run.

## Step 5 · What are we doing in this step? (Gate fixes by team)

Until now the workflow had one approval gate. Whoever answered `resume --decision approve` approved every fix, even fixes to services they don't own. In this step, the team that owns each service approves its own fix, and only approved fixes reach the runbook.

1. **Service-aware analysis.** `ANALYSIS_SCHEMA` changes from one `proposed_action` to a list of `actions`, each with a `service` and an `action`. The analyst proposes one reversible fix for each implicated service, at most three. For INC-2041 that's the alerting service, checkout-api, plus any dependency the evidence names.
2. **Ownership lookup in the policy check.** `policy_check()` maps every action to its owning team through `data/services.json` (checkout-api → payments). The same rules as before decide whether it needs approval: SEV1/SEV2, or restricted terms like rollback or delete. Low-risk actions are recorded straight away as `not required`.
3. **Fan out one approval per team.** `policy_route()` sends one `Send("approval_gate", ActionTask)` per gated action. Each `approval_gate` branch calls its own `interrupt()` that names its team, service and action, so several teams can be waiting at the same time.
4. **Merge decisions safely.** `approvals` gets an `operator.add` reducer, the same pattern as `findings`, so each team's one-item decision list is added and none overwrites another.
5. **A deferred publisher.** `publish_runbook` is added with `defer=True`, so it runs once, after every team has decided. It writes `runbooks/<incident>.md` with only the approved or not-required actions. Every decision, including rejections, stays in the audit log. If every action is rejected, nothing is published.
6. **A team-aware CLI.** `resume` gets `--team`, so `python3 app.py resume --thread <id> --team payments --decision approve` answers only payments' interrupt and leaves the other teams pending. `resume` with no flags still retries a crashed run, as in Step 4.

It's the same design as the specialists, applied to decisions instead of investigations: parallel branches, a reducer to merge them, and a deferred node that waits for all of them. It also matches how incident response works in a real organisation. A fix is approved by the people accountable for that service, and the runbook keeps a full record of who approved or rejected what.

## Step 5 · Why does each gated action need its own approval branch?

Because each action belongs to a different team. One shared approval would let the wrong person decide, or make every team wait on the slowest.

In my `inc-001` run, the analyst proposed two gated actions:
- **payments (checkout-api):** roll back deploy d-1042 to restore HikariCP `maximumPoolSize` to 50.
- **platform-data (orders-db):** monitor connection count and query latency to confirm stability once the pool is restored.

`policy_route()` sent one `Send("approval_gate", ActionTask)` for each, and the CLI printed `WORKFLOW PAUSED: 2 team approvals pending`. Separate branches matter for four reasons:

1. **The right owner decides.** Each branch calls its own `interrupt()` carrying one team, service and action. Payments approves the rollback of its own service. Platform-data never approves a change to checkout-api, and payments can't sign off on orders-db.
2. **Teams decide independently.** `resume --team payments --decision approve` answers only payments' interrupt and leaves platform-data pending. Neither team has to be online at the same moment, and one team's answer can't overwrite another's.
3. **Decisions can differ.** Payments can approve while platform-data rejects. Each branch returns a one-item `approvals` list, and the `operator.add` reducer keeps every decision. The deferred `publish_runbook` then publishes only the approved actions and still records the rejection in the audit log. A single yes/no gate would force all of the plan through or none of it.
4. **Accountability.** The runbook records which team approved or rejected which action. That's the audit trail a real change-management or incident-review process asks for, and it's least privilege applied to decisions: each approver has authority only over what they own.

It's the same pattern as the specialists in Step 3: `Send` fans the work out, a reducer merges the results, and a deferred node waits until every branch has finished.

## Secret Mission · Why can the status page show a live incident without resuming it?

The status page can show a live incident without resuming it because reading the saved state of a run and running the graph are two completely separate actions, and the page only ever does the first one.

Every time the graph finishes a step, LangGraph saves a checkpoint of the whole state to `triage_checkpoints.db`. So when a run pauses to wait for the team approvals, everything about the incident is already written to disk: the original alert, what each specialist found, the overall severity, the analyst's plan, and which teams have answered and which are still pending. The paused run doesn't need to be "awake" for any of that to be visible, because the information lives in the database rather than in a running program.

The status page simply opens that saved state with `graph.get_state()`, much like opening a saved game to look at where you left off without pressing play. It never calls `stream` or `invoke`, and it never sends a `Command(resume=...)`, so no node runs, no model is called, and no approval can be answered by accident just because someone refreshed the page.

The only thing that moves an incident forward is a team sending its decision with `resume`. This separation is useful in a real incident: anyone can watch the status page to see where things stand, while only the people who own a decision have the power to change what happens next.
