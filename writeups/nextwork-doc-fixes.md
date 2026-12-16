# NextWork doc: fixed sections, paste-ready

Only the sections that change are here, in doc order. Sections not listed are fine as published.

---

## Designing Safer Parallel Incident Response · The multi-agent triage goal

I'm building a multi-agent triage system that investigates an alert in parallel, recommends a fix, and waits for the owning team to approve it before anything changes. The goal is to help incident teams review and fix alerts faster, without giving up control.

---

## Preparing the Cloud Shell starter environment

In this step, I set up a Google Cloud project with billing and the Vertex AI API enabled, cloned the starter repo into Cloud Shell, and installed the pinned packages in a virtual environment. That gives me a clean, isolated workspace I can open from any browser.

---

## Testing durable recovery across processes

In this step we make the parallel workflow survive a crash without throwing away finished work. If the metrics specialist fails partway through, the logs and deploys findings that already completed should stay saved, and only metrics should run again.

1. Report what was saved when a run fails. A new display_failure() function reads the thread's latest checkpoint with graph.get_state(config). It prints the error, which specialists' findings are already stored, and which node is still waiting to run (snapshot.next). Wrapping the stream in try/except replaces a raw traceback with that summary.

2. Let a failed thread resume without a decision. --decision becomes optional. With a decision, resume still answers the approval gate. Without one, it passes None, which tells LangGraph to carry on from the checkpoint and retry whatever is pending.

3. Prove it. TRIAGE_FAIL=metrics makes the metrics tool raise "Metrics backend timed out", so the run fails with logs and deploys saved and investigate waiting to re-run. After unset TRIAGE_FAIL, python3 app.py resume --thread crash-001 starts a fresh process that runs only the metrics specialist, then continues to synthesis and the approval gate.

This works because the graph streams with durability="sync" into SqliteSaver. Each finished branch's output is written to SQLite as a pending write before the step completes, so when one sibling crashes, the others' work is already on disk. In a real incident, that means an outage in one backend doesn't cost you the model calls, time and money already spent on the other investigations.

---

## Creating independently resumable approval gates

Until now the workflow had one approval gate. Whoever answered resume --decision approve approved every fix, even fixes to services they don't own. In this step, the team that owns each service approves its own fix, and only approved fixes reach the runbook.

1. Service-aware analysis. ANALYSIS_SCHEMA changes from one proposed_action to a list of actions, each with a service and an action. The analyst proposes one reversible fix for each implicated service, at most three. For INC-2041 that's the alerting service, checkout-api, plus any dependency the evidence names.

2. Ownership lookup in the policy check. policy_check() maps every action to its owning team through data/services.json (checkout-api -> payments). The same rules as before decide whether it needs approval: SEV1/SEV2, or restricted terms like rollback or delete. Low-risk actions are recorded straight away as not required.

3. Fan out one approval per team. policy_route() sends one Send("approval_gate", ActionTask) per gated action. Each approval_gate branch calls its own interrupt() that names its team, service and action, so several teams can be waiting at the same time.

4. Merge decisions safely. approvals gets an operator.add reducer, the same pattern as findings, so each team's one-item decision list is added and none overwrites another.

5. A deferred publisher. publish_runbook is added with defer=True, so it runs once, after every team has decided. It writes runbooks/<incident>.md with only the approved or not-required actions. Every decision, including rejections, stays in the audit log. If every action is rejected, nothing is published.

6. A team-aware CLI. resume gets --team, so python3 app.py resume --thread <id> --team payments --decision approve answers only payments' interrupt and leaves the other teams pending. resume with no flags still retries a crashed run, as in Step 4.

It's the same design as the specialists, applied to decisions instead of investigations: parallel branches, a reducer to merge them, and a deferred node that waits for all of them. It also matches how incident response works in a real organisation. A fix is approved by the people accountable for that service, and the runbook keeps a full record of who approved or rejected what.

---

## Read-only checkpoint inspection

The status page only reads the saved state of a run; it never runs the graph.

Every time the graph finishes a step, LangGraph saves a checkpoint to triage_checkpoints.db. When a run pauses for approvals, everything about the incident is already on disk: the alert, the specialists' findings, the severity, the plan, and which teams still need to answer.

The page opens that saved state with graph.get_state(), like looking at a saved game without pressing play. Because it never calls stream, invoke or Command(resume=...), nothing runs and no approval can be answered by accident when someone refreshes the page.

Only a team's resume moves the incident forward, so anyone can watch it while only the approvers can change it.

---

## Tools and orchestration concepts

The main tool was LangGraph, which I used to build a multi-agent workflow as a graph of steps with shared state. Alongside it, I used LangChain's create_agent to build each specialist, Gemini on Vertex AI as the model, SQLite for saving checkpoints, LangSmith to trace each run, and LangGraph Studio to watch the graph run step by step.

The concepts that mattered most were:
- Tool boundaries: giving each agent one narrow, read-only tool keeps its findings honest and independent.
- Structured output: every agent returns the same report format, so the results can be compared and combined.
- Parallel fan-out with Send: several specialists, or several approvals, run at the same time.
- Reducers: rules for merging results that arrive at once, such as collecting all findings and keeping the worst severity.
- Deferred nodes: a step that waits until every parallel branch has finished.
- Checkpoints: saving state after every step, so a crashed run can resume without repeating finished work and a status page can read progress without running anything.
- Human-in-the-loop with interrupt(): pausing the workflow until the right team approves its own fix.
