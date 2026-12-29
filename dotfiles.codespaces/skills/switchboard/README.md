# Switchboard router

`scripts/switchboard.py` chooses a worker route from live quota data and runs Orca's `worker-start`. `SKILL.md` tells the coordinator how to call it. This file explains the routing rules. Tests: `python3 -m unittest tests/test_switchboard.py` from the repository root.

This is a lean version of the Switchboard skill in the user's myAnsible repository. It has no coordinator switch, wake timer, in-flight reservations, handover command, second Codex account, or fallback routes.

## Goal

Use the Claude, Codex, and Antigravity subscriptions at a steady pace through the week. Waste no weekly quota and no banked reset. Claude runs the coordinator and keeps 5-hour room for it. Claude has the largest limits, so in practice it does most of the work; Codex and Antigravity review it and take work when they have more weekly spare.

## Routes

| Route | Orca agent | Family | Automatic use |
| --- | --- | --- | --- |
| `claude` | `claude` | claude | work and review |
| `codex` | `codex` | codex | work and review |
| `agy` | `antigravity` | gemini | work and review |
| `agy-claude` | `antigravity` | claude | review only: its limits are too low for work |

`--route` selects any configured route for any role, because the user chose it.

## Usage sources

- Codex: `codex app-server`, `account/rateLimits/read`, with the current `CODEX_HOME`.
- Claude: `GET https://api.anthropic.com/api/oauth/usage?cedar_ember=1&skip_spend=1` with the OAuth token from `$CLAUDE_CONFIG_DIR/.credentials.json`. The request uses Claude Code's User-Agent, because the server reports reset grants (`cedar_ember`) only to Claude Code. The weekly window is seven days.
- Expired Claude token (HTTP 401): Switchboard never refreshes the token itself, because a refresh rotates the refresh token that Claude Code stores. It runs `claude -p /usage --no-session-persistence --setting-sources ''`, which refreshes the token under Claude Code's lock without a model request, and reads usage again. If that fails, Claude is unavailable.
- Antigravity: `agy usage --json`. The group `Gemini Models` gives `agy` and `Claude and GPT models` gives `agy-claude`, each only when it has `5h` and `weekly` buckets with `remaining_fraction`. A missing CLI, a signed-out CLI, or a free plan omits the route. Free use is forbidden. The free plan has a weekly limit only ([Antigravity plans](https://antigravity.google/docs/plans)), so the 5-hour bucket marks a paid plan. Google AI Plus also has a weekly limit only, so it is omitted too. A missing `reset_time` (unused bucket) counts as a full window from now. The weekly window is seven days.
- Any other read error makes the route unavailable.

## Weekly pace and ranking

One pace line for all accounts, from each account's own reset time. It starts 24 hours ahead and reaches 100 % at the weekly refresh. In a seven-day window it starts at 12.5 %, reaches 18.8 % after 12 hours and 56.3 % at mid-week. An account above its line is off for work until the line reaches its use. Reviews ignore the line, so finished work does not wait for its review; they use the 5-hour limits and the 100 % weekly cap.

Spare capacity is the pace line minus weekly use, in whole points (rush: 100 minus weekly use). Work goes to the route with the most spare, ties in the order `claude`, `codex`, `agy`. A review goes to a route in another family, ranked the same way. `--prefer <family>` puts that family first.

Provider percentages compare headroom only roughly: one task uses fewer Claude points than Codex or Antigravity points, so Claude takes most tasks.

## 5-hour start limits

| Account | Work (plan, implement, research) | Review |
| --- | --- | --- |
| Claude | 80 % | 90 % |
| Codex, Antigravity | 60 % | 99 % |

Claude keeps at least the last 10 % for the coordinator. The other accounts keep room above their work limit, so that they can still review. A start limit cannot stop a worker that is already running.

## Rush mode and banked resets

Antigravity has no banked resets. A Claude or Codex account rushes when:

- it has at least 2 banked resets (Claude: 1, because its grants expire; Codex keeps one for an emergency),
- twice the normal weekly rate would reach 100 % at least 60 hours before its refresh, and
- it would reach 100 % before its first banked reset expires (Claude grants have `ends_at`, Codex credits have `expiresAt`).

A rush account paces against 100 %, which raises its spare. It gets no other precedence.

Each `start` checks every account, also the ones it does not use. It redeems one reset on each account that has:

- at least 2 banked resets (Claude: 1),
- less than 3 % of its week left (`RESET_LEFT`), and
- at least 36 hours to its weekly refresh (`RESET_WINDOW_SECONDS`).

The reset comes before 100 %, because at 100 % the Claude coordinator stops and cannot run Switchboard. `status` only reads. All attempts for one account and week use the same key:

- Codex: `account/rateLimitResetCredit/consume`.
- Claude: `POST /api/organizations/{org}/reset_rate_limits` with `{program: "cedar_ember", grant_id, request_id}`. Only grants that are usable now, not paused, and clear `seven_day` count.

After the attempt, Switchboard reads usage again. If the read fails or Codex reports that ordinary usage is not allowed, the account is unavailable. If the coordinator stops before a `start` redeems the reset, reset the account by hand.

## Models

Each size gives a model of similar strength on each route, so a reviewer with the same `--size` matches the implementer. The `plan` role runs one tier above its size. Only a `complex` plan reaches the top tier; `--size` cannot select it.

| Tier | Implement, research, review | Plan | Claude | Codex | Agy Gemini | Agy Claude |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `small` | none | Sonnet, medium | Sol, medium | `gemini-helium-medium` | `claude-sonnet-5-5-high` |
| 2 | `normal` | `small` | Sonnet, high | Sol, high | `gemini-helium-high` | `claude-opus-5-5-medium` |
| 3 | `complex` | `normal` | Opus, medium | Astra, medium | `gemini-4-neon-medium` | `claude-opus-5-5-high` |
| top | none | `complex` | Opus, high | Astra, high | `gemini-4-neon-high` | none |

Antigravity model IDs carry the effort, so Switchboard passes no `--effort` for them. A route with no model for the tier is skipped.

The route line of a work start gives `--review-of ROUTE --size SIZE` for the review.

## Pause

When a start finds no route, each blocking limit gives the time it passes: the 5-hour reset, the weekly reset, or the time the pace line reaches the weekly use. A route that two limits block opens at the later time. Switchboard prints the earliest opening as `switchboard: next opening <ISO time>`. Read errors give no time. The coordinator commits and pushes, reports the time, and stops. Switchboard does not wake it.
