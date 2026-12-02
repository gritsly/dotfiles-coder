---
name: hal
description: Apply the user's subscription routing and review policy when the user invokes HAL to run work with Orca workers.
---

# HAL

HAL adds the user's subscription policy to Orca's `orchestration` skill. Load that skill and follow its version-matched guide for every Orca command, but start workers only through HAL's router. If the harness omits the skill, read `~/.agents/skills/orchestration/SKILL.md`. A session with Task and Dispatch IDs is a worker: follow its preamble, not HAL.

Run the coordinator on Claude Opus with medium effort.

## Start workers through the router

For a new batch, bind its Orca Run before the first worker start. For an existing Run, keep its binding.

`HAL` below means `python3 <this skill's directory>/scripts/hal.py`. Give it the same permissions as Orca commands; it reads live Claude and Codex usage over the network. The router chooses the route, model, and effort, and runs Orca's `worker-start` with the options after `--`. It first reports any banked reset it redeems. The next line names the model, the route, and the skipped routes; Orca's receipt follows. The routing rules are in `README.md` next to this file; read it only to explain or change them. `HAL status` shows each route.

```text
HAL start --role plan|implement|research|review [--size small|normal|complex] [--security] [--prefer claude|codex] [--review-of MODEL:EFFORT] -- --spec-file <file> --worktree current [other worker-start options]
```

- `plan`: the first step of a big project that needs a lot of research and planning. HAL picks a model one step above work of the same size. The planner writes the plan to `plan.md` in the plan folder that the workspace instructions name: tasks with scope, size, dependencies, and acceptance checks. Review the plan, then start workers on its tasks.
- `implement` and `research`: Opus, or Fable for `complex`.
- `--security`: add it to `plan`, `implement`, or `research` when security hardening is necessary or is the main idea of the task. Mythos then takes the place of Fable.
- Claude goes first. Codex takes the task when Claude is off, for example when Claude's 5-hour use is above 80 %. Claude reviews can run up to 90 %; the rest is for you.
- `review`: `--review-of` takes `MODEL:EFFORT` from the route line of the implementer's start. The router picks a model of similar strength in the other family first.
- `--size`: `small` for simple or mechanical work, `complex` for hard design or debugging.
- Do not pass `--agent`. Pass `--prefer` only when the task clearly suits one model family. Pass `--model`, `--effort`, or `--route <route>` only when the user named them.
- Exit code 3 means no route is available. When a limit gives a time, the last line is `hal: next opening <ISO time>`.

When a worker stops on a quota limit:

1. Run `HAL status`. If the worker's route is available, continue its session with `orca orchestration send --to dispatch:<id>`.
2. If not, start the task again through the router in the same worktree. Add to the spec: "You continue the work of another worker. Keep its uncommitted work, review it, and finish the task." Add the old worker's last report, without secrets. After the start succeeds, stop the old worker with `worker-stop`, so that only one worker edits the files.

Retry once using the live quota check. If the provider reports the same limit again, report the discrepancy and the pending task.

On a `needs-input` escalation, read the prompt with `orca orchestration worker-read --dispatch <id> --source terminal`. Ask the user about destructive or out-of-scope requests. For a tool or permission prompt within the task's scope, do not stop the worker:

1. If the escalation shows an `orca orchestration approve` command, run it with a reason.
2. Otherwise, get the live terminal handle from `worker-show` and send the key the prompt shows with `orca terminal send --terminal <handle> --text <key>`. Add `--enter` only if the prompt needs Enter.
3. Run `worker-show` again. `observation.agentWait` is null when the prompt closed.

## Commit and push

When you pause on quota (pending tasks get exit code 3 and no worker is running) and when the work is done, in each repository with work: if it is on its default branch, create a branch first. Commit all changes of the Run (never secrets) and push with upstream. Report the branches, the pending tasks, and the earliest `hal: next opening` time if any start printed one. Then end your turn. The user continues the Run in the same session later.

## Lean coordinator

- Do not implement. Plan, dispatch, answer worker questions, and report. Answer directly only when no file change or check is necessary.
- Start independent tasks together so that both subscriptions work in parallel. Each spec gives scope, acceptance criteria, and required checks, and ends with: "Finish with a `worker_done` report of at most 15 lines: outcome, changed files, check results, open issues. Do not paste diffs or logs."
- Do not read diffs or logs; the reviewer does.

## Review

1. When the implementer reports, start one reviewer with `HAL start --role review --review-of <MODEL:EFFORT>`. Give it the spec, the implementer's report, and the required checks. It reviews the diff, fixes defects within scope, runs the checks, and reports in the same format.
2. Use `send` to give the reviewer's report to the implementer only if the reviewer changed behavior or reports a disagreement. The implementer decides and reports. Do not start a second review.
3. Report to the user per task: outcome, checks that passed, failed, or did not run, open findings, and the models used.
