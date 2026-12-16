# Course write-up answers

Answers to the NextWork ✍️ prompts, written from our own runs (`smoke-001`, the three specialist runs on INC-2041, the `parallel-001` crash, `parallel-002`, `crash-001`, `inc-001`). Source material for `docs/case-study.md`.

## Step 1 · What does the smoke workflow prove about the starter setup?

The smoke run proves the setup works end to end before I add any agents of my own.

When `app.py start --thread smoke-001` reaches `WORKFLOW PAUSED`, several things have already worked: my Google Cloud project and billing, the Vertex AI API, the installed packages, and a Gemini call that returned structured output. The policy check also sent a risky incident to the human approval gate, and `interrupt()` paused the graph while its state was saved to `incident_checkpoints.db`, so a later `resume` can pick it up.

It's like checking the plumbing before building the house. If something breaks later, I know the problem is in the code I wrote, not the environment underneath it.

## Step 2 · What are we doing in this step? (Build specialist agents)

In this step we replace the single analyst with three specialist investigators: one for logs, one for deploys and one for metrics.

Each specialist is its own LangChain agent on Gemini 3.7 Flash. It has one tool that can only read its own kind of evidence, a prompt that tells it to base every claim on that evidence, and a fixed report format (`summary`, `evidence`, `suspected_cause`, `severity`), so the three reports can be compared side by side later.

We test each one alone against INC-2041, the checkout outage. All three rated it SEV1 and found the same connection-pool problem from different angles: the deploys agent found deploy d-1042, which cut the pool from 50 to 5; the logs agent saw connections drop to 5 and requests time out; and the metrics agent saw the pool stuck at 5 while 41 requests waited.

Testing them one at a time means that if the team gets something wrong later, we already know each investigator works, so the problem must be in how they're wired together.

## Step 2 · What evidence identified d-1042 or the connection-pool change?

The deploys specialist identified d-1042. Its deploy history showed a change to checkout-api at 14:02 UTC that cut the database connection pool from 50 to 5, ten minutes before the errors started at 14:12.

The other two specialists confirmed the same change without ever seeing that deploy record. The logs showed checkout-api's connections dropping from 41 to 5 at 14:02, then requests timing out and returning HTTP 500s. The metrics showed the pool flatlining at 5 while the queue of waiting requests grew to 41 and errors rose to 18%. They also showed that the database's CPU went down, not up, which means the database wasn't overloaded: checkout-api simply wasn't allowed enough connections to it.

It's like three witnesses describing the same event from different windows. Logs and metrics could each say "the pool shrank to 5", but only the deploy record could explain why, and the timeline (deploy at 14:02, pool capped by 14:05, errors from 14:12) ties them together.

## Step 2 · How do the three tool boundaries keep each investigator focused?

Each specialist gets exactly one read-only tool: logs can only search log lines, deploys can only read the deploy history, and metrics can only read time-series data for one service at a time.

That keeps each agent honest, because it can only reason from evidence it actually pulled. The metrics agent saw the pool capped at 5, but it had no deploy data, so it described the pool as "constrained" instead of guessing a cause. Only the deploys agent could name d-1042.

It also keeps the findings independent. Because no agent can see another's data, three agents reaching the same conclusion is real confirmation, not one theory repeated three times.

Finally, the limits are enforced in code rather than just requested in the prompt. The tools can't change anything, and the logs tool returns at most 25 lines, so it can't flood the model. If one backend goes down, only that one investigator fails and the other two still report back.

## Step 3 · What are we doing in this step? (Route alerts in parallel)

In this step we connect the three specialists into one LangGraph workflow, so a single alert triggers a coordinated investigation.

A router reads the alert, sets a first severity and decides which specialists to send: all three for a serious incident, fewer for a minor one. `Send` then launches the chosen specialists at the same time instead of one after another. Because they all write their results back together, two fields get merge rules: `findings` collects every report into a list, and `severity` keeps the worst rating any specialist gives. Finally, the analyst is marked `defer=True`, so it waits for every specialist to finish before combining their findings into one diagnosis.

For INC-2041, the analyst joins the deploy record, the logs and the metrics into one conclusion, "roll back d-1042", and because it's SEV1 the run pauses for human approval. Running in parallel makes the investigation faster, and waiting for everyone means the diagnosis is never built from half the evidence.

## Step 3 · What caused the findings update to fail?

The findings update failed because three specialists tried to write to the same field at the same time, and LangGraph didn't know how to combine their answers.

In parallel-001, the router sent logs, deploys and metrics out together, so all three finished in the same step and each returned its own findings. At that point, findings was a plain list with no merge rule, and a plain field can only accept one value per step. Rather than quietly keep one report and throw the other two away, LangGraph stopped the run with InvalidUpdateError: At key 'findings': Can receive only one value per step.

The fix was to give findings a reducer: Annotated[list[dict], operator.add]. That tells LangGraph to add each specialist's report to the list instead of overwriting it, so the analyst receives all three. I gave severity a reducer too (highest_severity), so the worst rating from any specialist always wins.

## Step 3 · How do reducers and deferred execution support the parallel graph?

When three specialists finish at the same moment, they all try to write to the shared state at once. Reducers decide how those writes combine, and deferred execution decides when the next step is allowed to start.

Without a reducer, a field can only accept one value per step. Our first parallel run, `parallel-001`, crashed for exactly that reason when three findings arrived together. We added two reducers: `operator.add` on `findings`, which adds each report to the list instead of overwriting it, and `highest_severity` on `severity`, which keeps the worst rating. In `parallel-002`, the logs specialist said SEV2 while the others said SEV1, and the reducer kept SEV1, so a milder opinion couldn't sneak the incident past the approval gate.

Marking `analyze_incident` with `defer=True` makes it wait until every branch has finished, then run once with all the findings in hand. Without it, the analyst could start as soon as the fastest specialist returned and diagnose from partial evidence.

Think of it like a group project: reducers make sure everyone's section ends up in the final document, and deferral makes sure the editor doesn't start until every section is in.

## Step 4 · What are we doing in this step? (Resume a crashed specialist)

In this step we make the workflow survive a crash without throwing away work that already finished. If the metrics specialist fails, the logs and deploys findings should stay saved, and only metrics should run again.

We make three changes. First, when a run fails, a new `display_failure()` function reads the saved state and prints what went wrong, which findings were saved and what is still waiting to run, instead of a raw error. Second, `--decision` becomes optional, so `resume` without a decision simply retries whatever is pending. Third, we prove it: `TRIAGE_FAIL=metrics` makes the metrics tool fail on purpose, and after switching that off, `resume --thread crash-001` re-runs only metrics and carries on to the analyst and the approval gate.

This works because every finished branch is saved to SQLite before the step completes. In a real incident, that means one broken backend doesn't cost you the time and money already spent on the other investigations.

## Step 4 · How did the checkpoint prevent repeated specialist work?

The checkpoint saved the work that succeeded and recorded exactly what was still missing, so the resume only had to fill in the gap.

When metrics crashed with "Metrics backend timed out", the logs and deploys specialists had already finished. Because the graph runs with `durability="sync"`, their results were written to `triage_checkpoints.db` before the step as a whole failed. The failure summary showed this directly: `Saved findings: logs, deploys` and `Waiting to re-run: investigate`.

When I ran `resume --thread crash-001` in a brand-new process, LangGraph loaded that checkpoint, saw that logs and deploys already had results, and re-ran only metrics. The terminal printed only the metrics specialist's lines, which found the pool capped at 5 with 41 requests waiting. Its finding was then merged with the two saved ones, and the analyst ran once with all three, named d-1042 and paused for approval, exactly as if nothing had crashed.

It's like a video game save point: dying near the end doesn't send you back to the start of the level. Here it saved two model-driven investigations, and it would have worked even if the whole machine had restarted.

## Step 5 · What are we doing in this step? (Gate fixes by team)

Until now there was one approval gate, so whoever approved the run approved every fix, even fixes to services they don't own. In this step, each fix is approved by the team that owns that service, and only approved fixes reach the runbook.

The analyst now proposes a list of actions, each tied to a specific service, instead of one single fix. The policy check looks up which team owns each service in `data/services.json` and decides which actions need approval. `Send` then creates a separate approval branch for each gated action, so several teams can be waiting at the same time. An `operator.add` reducer collects their decisions, and a deferred `publish_runbook` waits for everyone before writing a runbook that contains only the approved actions. Rejections are still recorded in the audit log. Finally, the CLI gets a `--team` flag, so each team answers only its own question.

It's the same pattern as the specialists, applied to decisions instead of investigations: parallel branches, a reducer to merge them, and a deferred step that waits for all of them. It also mirrors how real organisations work, where the people accountable for a service sign off on changes to it.

## Step 5 · Why does each gated action need its own approval branch?

Each gated action needs its own branch because each one belongs to a different team, and a single shared approval would let the wrong person decide or make every team wait on the slowest.

In my `inc-001` run, the analyst proposed two gated actions: payments should roll back d-1042 on checkout-api, and platform-data should monitor connections and latency on orders-db. The workflow paused with `2 team approvals pending`, one for each.

Separate branches mean the right owner decides: payments approves its own rollback, and platform-data never signs off on checkout-api. They mean teams can answer independently, at different times, without overwriting each other. They mean decisions can differ, so payments can approve while platform-data rejects, and the runbook publishes only what was approved. And they leave a clear record of who approved what, which is the audit trail real incident reviews ask for.

It's like a change request that needs sign-off from two departments: each department signs its own part, and the change only goes ahead for the parts that were signed.

## Secret Mission · Why can the status page show a live incident without resuming it?

The status page only reads the saved state of a run; it never runs the graph.

Every time the graph finishes a step, LangGraph saves a checkpoint to `triage_checkpoints.db`. When a run pauses for approvals, everything about the incident is already on disk: the alert, the specialists' findings, the severity, the plan, and which teams still need to answer.

The page opens that saved state with `graph.get_state()`, like looking at a saved game without pressing play. Because it never calls `stream`, `invoke` or `Command(resume=...)`, nothing runs and no approval can be answered by accident when someone refreshes the page.

Only a team's `resume` moves the incident forward, so anyone can watch it while only the approvers can change it.

## Wrap-up · What were the key tools and concepts you learnt in this project?

The main tool was LangGraph, which I used to build a multi-agent workflow as a graph of steps with shared state. Alongside it, I used LangChain's `create_agent` to build each specialist, Gemini on Vertex AI as the model, SQLite for saving checkpoints, LangSmith to trace each run, and LangGraph Studio to watch the graph run step by step.

The concepts that mattered most were:
- **Tool boundaries:** giving each agent one narrow, read-only tool keeps its findings honest and independent.
- **Structured output:** every agent returns the same report format, so the results can be compared and combined.
- **Parallel fan-out with `Send`:** several specialists, or several approvals, run at the same time.
- **Reducers:** rules for merging results that arrive at once, such as collecting all findings and keeping the worst severity.
- **Deferred nodes:** a step that waits until every parallel branch has finished.
- **Checkpoints:** saving state after every step, so a crashed run can resume without repeating finished work and a status page can read progress without running anything.
- **Human-in-the-loop with `interrupt()`:** pausing the workflow until the right team approves its own fix.

## Wrap-up · How long did it take you to complete this project?

It took me about [X] hours, spread over five days from 12 to 16 December. Part of that was a Google Cloud billing quota problem during setup, and a good amount went into understanding why the graph behaved the way it did, for example the reducer crash in `parallel-001` and a real Vertex AI timeout, rather than just running the steps.

## Wrap-up · Thanks for doing this project!

I did this project today to learn how to build a multi-agent AI system that people can actually trust in production: agents that work in parallel, survive crashes without losing work, and wait for the right person to approve before anything changes.

Another skill I want to learn is deploying and evaluating agents like this in the real world, by putting the graph behind an API on Google Cloud and building evaluations that measure whether the agents reach the right diagnosis.
