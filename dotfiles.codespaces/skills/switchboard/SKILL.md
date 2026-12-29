---
name: switchboard
description: Apply the user's subscription routing and review policy when the user invokes Switchboard to run work with Orca workers.
---

# Switchboard

Switchboard adds the user's subscription policy to Orca's `orchestration` skill. Load that skill and follow its version-matched guide for every Orca command, but start workers only through Switchboard's router. If the harness omits the skill, read `~/.agents/skills/orchestration/SKILL.md`. A session with Task and Dispatch IDs is a worker: follow its preamble, not Switchboard.

Run the coordinator on Claude Sonnet with medium effort.

## Start workers through the router

For a new batch, bind its Orca Run before the first worker start. For an existing Run, keep its binding.

`Switchboard` below means `python3 <this skill's directory>/scripts/switchboard.py`. Give it the same permissions as Orca commands; it reads live Claude, Codex, and Antigravity usage over the network. The router chooses the route, model, and effort, and runs Orca's `worker-start` with the options after `--`. It first reports any banked reset it redeems. The next line names the model, the route, and the skipped routes; Orca's receipt follows. The routing rules are in `README.md` next to this file; read it only to explain or change them. `Switchboard status` shows each route and the work order.

```text
Switchboard start --role plan|implement|research|review [--size small|normal|complex] [--prefer claude|codex|gemini] [--review-of ROUTE] -- --spec-file <file> --worktree current [other worker-start options]
```

- Never use Antigravity on a free plan. Start it only through the router: do not run `agy` prompts or start `antigravity` workers yourself. Before you `send` to an Antigravity worker, run `Switchboard status`; if it shows `not configured`, do not send.
- Routes: `claude`, `codex`, and, when Antigravity is signed in on a paid plan, `agy` (Gemini) and `agy-claude` (review only). Work goes to the route with the most weekly spare capacity; ties go to Claude.
- `plan`: the first step of a big project that needs a lot of research and planning. Give it the size of the hardest work it plans; the router runs the planner one tier higher. The planner writes the plan to `plan.md` in the plan folder that the workspace instructions name: tasks with scope, size, dependencies, and acceptance checks. Review the plan, then start workers on its tasks.
- `implement` and `research`: standard work.
- `review`: `--review-of` takes the route from the route line of the implementer's start; pass the same `--size`. The router picks another model family.
- `--size`: `small` for simple or mechanical work, `normal` for routine work, `complex` for hard design or debugging. Only `plan` reaches the top tier.
- Do not pass `--agent`. Pass `--prefer` only when the task clearly suits one model family. Pass `--model`, `--effort`, or `--route <route>` only when the user named them.
- Exit code 3 means no route is available. When a limit gives a time, the last line is `switchboard: next opening <ISO time>`.

When a worker stops on a quota limit:

1. Run `Switchboard status`. If the worker's route is available, continue its session with `orca orchestration send --to dispatch:<id>`.
2. If not, start the task again through the router in the same worktree. Add to the spec: "You continue the work of another worker. Keep its uncommitted work, review it, and finish the task." Add the old worker's last report, without secrets. After the start succeeds, stop the old worker with `worker-stop`, so that only one worker edits the files.

Retry once using the live quota check. If the provider reports the same limit again, report the discrepancy and the pending task.

On a `needs-input` escalation, read the prompt with `orca orchestration worker-read --dispatch <id> --source terminal`. Ask the user about destructive or out-of-scope requests. For a tool or permission prompt within the task's scope, do not stop the worker:

1. If the escalation shows an `orca orchestration approve` command, run it with a reason.
2. Otherwise, get the live terminal handle from `worker-show` and send the key the prompt shows with `orca terminal send --terminal <handle> --text <key>`. Add `--enter` only if the prompt needs Enter.
3. Run `worker-show` again. `observation.agentWait` is null when the prompt closed.

## Open choices

By default, the user is available and wants to steer early. When a material choice comes up, from you or from a worker, ask the user at once: give the context, the options with their effects, and your recommendation. Keep other independent tasks running while you wait.

## Decide and continue (only on request)

Use this mode only when the user asks for it for this Run, for example "decide and continue" or "run unattended". It stays on until the user turns it off. Record the mode in `SWITCHBOARD.md`.

In this mode, the user wants the Run to continue without interruption. Stop for the user only for a blocker. For every other open choice, apply the option you recommend, record it, and continue. This rule replaces "ask when uncertain".

A blocker is one of these:

- The next step is destructive, hard to reverse, or outward-facing, and the user did not authorize it: deleting data or branches, a force-push or history rewrite, a release, deploy, or message to other people, a change to secrets, credentials, or keys.
- No option lets the work continue: it needs access, a credential, or a fact that only the user has.
- The options give different deliverables, so a wrong choice would discard most of the work after it.
- The user asked to decide this point.

For every other choice, apply the option you recommend (if two are equal, the one that is cheaper to change later) and add it at once to "Decisions to confirm" in `SWITCHBOARD.md` at the root of the main repository. Give each decision an ID `D<n>`, a question in plain language, two or three sentences of context, a short table of options A, B, C with their effects, and the applied option with the reason. Answer worker questions the same way.

Ask the user about all recorded decisions together, only at a blocker, in the final report, or in a quota-pause report. The user can confirm all, or answer with an ID and an option, such as `D3 B`. Start a follow-up task through the router for each change.

## Commit and push

When you pause on quota (pending tasks get exit code 3 and no worker is running) and when the work is done, in each repository with work: if it is on its default branch, create a branch such as `switchboard/<short-name>` first. Update `SWITCHBOARD.md` (at most 40 lines plus decisions): the request and scope, each task's state, size, routes, and review result, the branches, the decisions (and the mode, if Decide and continue is on), and the next step. Commit all changes of the Run (never secrets) and push with upstream. Report the branches, the pending tasks, any decisions to confirm, and the earliest `switchboard: next opening` time if any start printed one. Then end your turn. The user continues the Run in the same session later.

## Lean coordinator

- Do not implement. Plan, dispatch, answer worker questions, and report. Answer directly only when no file change or check is necessary.
- Start independent tasks together so that the subscriptions work in parallel. Each spec gives scope, acceptance criteria, and required checks, and ends with: "If this spec leaves a material choice open, ask the coordinator before you continue. Finish with a `worker_done` report of at most 15 lines: outcome, changed files, check results, decisions with their reasons, open issues. Do not paste diffs or logs." In Decide and continue mode, replace the first sentence with: "If this spec leaves a choice open, apply the option you recommend and continue. Ask the coordinator only for a blocker (destructive or outward-facing steps, missing access or facts, or options that give different deliverables)."
- Do not read diffs or logs; the reviewer does.

## Review

1. When the implementer reports, start one reviewer with `Switchboard start --role review --review-of <route> --size <size>`. Give it the spec, the implementer's report, and the required checks. It reviews the diff, fixes defects within scope, runs the checks, and reports in the same format.
2. Use `send` to give the reviewer's report to the implementer only if the reviewer changed behavior or reports a disagreement. The implementer decides and reports. Do not start a second review.
3. Report to the user per task: outcome, checks that passed, failed, or did not run, open findings, and the routes and models used. In Decide and continue mode, add the worker decisions to "Decisions to confirm".
