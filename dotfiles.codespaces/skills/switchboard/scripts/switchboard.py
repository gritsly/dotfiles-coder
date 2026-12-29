#!/usr/bin/env python3
"""Switchboard router: start Orca workers on Claude, Codex, or Antigravity from live quota data.

  switchboard.py start --role plan|implement|research|review [--size small|normal|complex]
                       [--prefer claude|codex|gemini] [--review-of ROUTE]
                       [--route ROUTE] -- <worker-start options without --agent>
  switchboard.py status    Print the availability of each route and the work order.

Work goes to the route with the most weekly spare capacity (ties: claude, codex, agy).
A review goes to another model family, ranked the same way. A start redeems a banked
reset on any account that is almost out of weekly quota. Exit codes: Orca's
worker-start code after a start, 3 when no route is available.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

# 5h start limits in percent. Claude keeps room for the coordinator; the others keep room for reviews.
START_LIMIT_5H = {'claude': {'work': 80, 'review': 90}}
OTHER_START_LIMIT_5H = {'work': 60, 'review': 99}
# The pace line starts 24h ahead and reaches 100 % at the weekly refresh.
WEEKLY_HEAD_START_SECONDS = 24 * 60 * 60
# Rush needs min_resets banked resets and a 2x pace forecast that reaches 100 %
# at least 60h before the refresh and before the first reset expires.
MIN_RESET_LEAD_SECONDS = 60 * 60 * 60
RUSH_PACE_MULTIPLIER = 2
# A route with min_resets banked resets redeems one when less than RESET_LEFT percent of its
# week is left, until RESET_WINDOW_SECONDS before the refresh. The coordinator stops at 100 %
# and cannot start Switchboard, so the reset must come before that.
RESET_LEFT = 3
RESET_WINDOW_SECONDS = 36 * 60 * 60
SONNET, OPUS = 'claude-sonnet-5-6', 'claude-opus-5-6'
SOL, ASTRA = 'gpt-6.2-sol', 'gpt-6.3-astra'
SIZES = ['small', 'normal', 'complex']
# (model, effort) of similar strength per route: one per size in SIZES, then the top tier that
# only the plan role reaches. Antigravity model IDs carry the effort. Antigravity has no Claude 5.6
# models, and agy-claude has no top tier.
MODELS = {
    'claude': [(SONNET, 'medium'), (SONNET, 'high'), (OPUS, 'medium'), (OPUS, 'high')],
    'codex': [(SOL, 'medium'), (SOL, 'high'), (ASTRA, 'medium'), (ASTRA, 'high')],
    'agy': [('gemini-helium-medium', None), ('gemini-helium-high', None),
            ('gemini-4-neon-medium', None), ('gemini-4-neon-high', None)],
    'agy-claude': [('claude-sonnet-5-5-high', None), ('claude-opus-5-5-medium', None),
                   ('claude-opus-5-5-high', None)],
}
ROUTES = list(MODELS)  # tie-break order
AGENT = {'claude': 'claude', 'codex': 'codex', 'agy': 'antigravity', 'agy-claude': 'antigravity'}
FAMILY = {'claude': 'claude', 'codex': 'codex', 'agy': 'gemini', 'agy-claude': 'claude'}
# Its limits are too low for work, so automatic routing uses it only for reviews.
REVIEW_ONLY = {'agy-claude'}
AGY_GROUPS = {'Gemini Models': 'agy', 'Claude and GPT models': 'agy-claude'}
ORCA = os.environ.get('ORCA_CLI_COMMAND') or 'orca'
CLAUDE_API = os.environ.get('SWITCHBOARD_CLAUDE_API') or 'https://api.anthropic.com'
CLAUDE_DIR = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')
# Without CLAUDE_CONFIG_DIR, Claude Code keeps .claude.json in the home folder.
CLAUDE_JSON = CLAUDE_DIR / '.claude.json' if os.environ.get('CLAUDE_CONFIG_DIR') else Path.home() / '.claude.json'


def clock(epoch):
    fmt = '%H:%M' if time.strftime('%F', time.localtime(epoch)) == time.strftime('%F') else '%a %H:%M'
    return time.strftime(fmt, time.localtime(epoch))


def epoch(iso):
    return datetime.fromisoformat(iso).timestamp() if iso else None


def codex_request(method, params=None):
    """Send one request to `codex app-server` with the current CODEX_HOME."""
    process = subprocess.Popen(['codex', 'app-server'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True)
    timer = threading.Timer(45, process.kill)
    timer.start()
    reply = None
    request = {'id': 2, 'method': method}
    if params is not None:
        request['params'] = params
    try:
        for message in ({'id': 1, 'method': 'initialize',
                         'params': {'clientInfo': {'name': 'switchboard', 'version': '1'}}},
                        {'method': 'initialized'}, request):
            process.stdin.write(json.dumps(message) + '\n')
        process.stdin.flush()
        for line in process.stdout:
            message = json.loads(line)
            if message.get('id') == 2:
                reply = message
                break
    finally:
        timer.cancel()
        process.kill()
        process.wait()
    if reply is None or 'error' in reply:
        raise RuntimeError(f'{method} failed')
    return reply['result']


def claude_request(path, body=None):
    """Call the Claude subscription API with Claude Code's OAuth token. Switchboard never refreshes it.

    The server reports banked resets only to Claude Code, so the request uses its User-Agent."""
    token = json.loads((CLAUDE_DIR / '.credentials.json').read_text())['claudeAiOauth']['accessToken']
    version = subprocess.run(['claude', '--version'], capture_output=True, text=True,
                             check=True).stdout.split()[0]
    request = urllib.request.Request(
        CLAUDE_API + path, data=None if body is None else json.dumps(body).encode(),
        headers={'Authorization': f'Bearer {token}', 'anthropic-beta': 'oauth-2025-04-20',
                 'Content-Type': 'application/json', 'User-Agent': f'claude-cli/{version} (external, cli)'})
    with urllib.request.urlopen(request, timeout=30) as reply:
        return json.loads(reply.read())


QUOTA_ERRORS = (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError)


class Quota:
    """Live usage of one subscription and its start rules."""
    min_resets = 2
    ordinary_usage_allowed = None

    def __init__(self, route):
        self.route = route
        self.error = None
        self.rush = False
        try:
            self.read_usage()
        except QUOTA_ERRORS as error:
            self.error = f'{route} unavailable: {error}'

    def set_usage(self, short_used, short_resets, week_used, week_resets, span, resets, reset_expiry,
                  now=None):
        now = time.time() if now is None else now
        self.short_used, self.short_resets = short_used, short_resets
        self.week_used, self.week_resets = week_used, week_resets
        self.banked_resets = resets
        elapsed = span - (week_resets - now)
        self.pace_span = span + WEEKLY_HEAD_START_SECONDS
        self.weekly_pace = min(100, 100 * (elapsed + WEEKLY_HEAD_START_SECONDS) / self.pace_span)
        exhausted_at = now + span * max(0, 100 - week_used) / (100 * RUSH_PACE_MULTIPLIER)
        self.rush = (resets >= self.min_resets and exhausted_at <= week_resets - MIN_RESET_LEAD_SECONDS
                     and exhausted_at <= reset_expiry)
        self.spare = (100 if self.rush else self.weekly_pace) - week_used

    @property
    def priority(self):
        """Weekly spare in whole points, so near ties keep the ROUTES order."""
        return float('-inf') if self.error else round(self.spare)

    def gate(self, kind):
        """Return (available, note, opens) for a 'work' or 'review' start; opens is when all blocks pass."""
        if self.error:
            return False, self.error, None
        short, week = self.short_used, self.week_used
        limit = START_LIMIT_5H.get(self.route, OTHER_START_LIMIT_5H)[kind]
        blocks = []
        if short > limit:
            blocks.append((self.short_resets, f'5h {short:g}% > {limit}%, reopens {clock(self.short_resets)}'))
        if week >= 100:
            blocks.append((self.week_resets, f'week {week:g}% exhausted, resets {clock(self.week_resets)}'))
        elif kind != 'review' and week > self.weekly_pace and not self.rush:
            reopens = self.week_resets - self.pace_span * (1 - week / 100)
            blocks.append((reopens, f'week {week:g}% > pace {self.weekly_pace:.1f}%, reopens {clock(reopens)}'))
        if blocks:
            return False, f'{self.route} ' + '; '.join(note for _, note in blocks), max(t for t, _ in blocks)
        pace = f'pace {self.weekly_pace:.1f}%'
        if self.rush:
            pace = f'rush ({self.banked_resets} banked resets, 2x pace forecast)'
        return True, f'{self.route} 5h {short:g}%, week {week:g}%, spare {self.spare:+.0f}, {pace}', None

    def renew(self):
        """Redeem one banked reset when the week is nearly used and the refresh is far enough away."""
        if (self.error or self.week_used <= 100 - RESET_LEFT or self.banked_resets < self.min_resets
                or self.week_resets - time.time() < RESET_WINDOW_SECONDS):
            return
        before = self.week_used
        # Starts for the same account and week share one logical reset attempt.
        attempt = f'switchboard:weekly-reset:{self.account}:{self.week_resets}'
        try:
            confirmed = self.consume_reset(str(uuid.uuid5(uuid.NAMESPACE_URL, attempt)))
        except QUOTA_ERRORS:
            confirmed = False
        try:
            self.read_usage()
        except QUOTA_ERRORS:
            self.error = f'{self.route} could not verify usage after banked reset attempt'
        if not self.error and self.ordinary_usage_allowed is False:
            self.error = f'{self.route} usage unavailable after banked reset attempt'
        after = self.error or f'week now {self.week_used:g}%'
        print(f"switchboard: {self.route} week {before:g}%, banked reset "
              f"{'confirmed' if confirmed else 'attempted'}, {after}", flush=True)


class Codex(Quota):
    min_resets = 2  # keep one reset for an emergency

    def read_usage(self):
        usage = codex_request('account/rateLimits/read')
        limits = usage['rateLimits']
        windows = sorted((w for w in (limits.get('primary'), limits.get('secondary')) if w),
                         key=lambda w: w['windowDurationMins'])
        if len(windows) != 2:
            raise RuntimeError('rate-limit windows missing')
        short, week = windows
        self.ordinary_usage_allowed = usage.get('ordinaryUsageAllowed')
        self.account = usage.get('accountId') or self.route
        credits = usage.get('rateLimitResetCredits') or {}
        expiries = [c['expiresAt'] for c in credits.get('credits') or []
                    if c.get('status') == 'available' and c.get('expiresAt')]
        self.set_usage(short['usedPercent'], short['resetsAt'], week['usedPercent'], week['resetsAt'],
                       week['windowDurationMins'] * 60, credits.get('availableCount', 0),
                       min(expiries, default=float('inf')))

    def consume_reset(self, key):
        result = codex_request('account/rateLimitResetCredit/consume', {'idempotencyKey': key})
        return result.get('outcome') in ('reset', 'alreadyRedeemed')


class Claude(Quota):
    min_resets = 1  # grants expire, so keep none back

    def read_usage(self):
        path = '/api/oauth/usage?cedar_ember=1&skip_spend=1'
        try:
            usage = claude_request(path)
        except urllib.error.HTTPError as error:
            if error.code != 401:
                raise
            # Expired token: Claude Code's /usage refreshes it under its own lock, with no model request.
            subprocess.run(['claude', '-p', '/usage', '--no-session-persistence', '--setting-sources', '',
                            '--output-format', 'json'], capture_output=True, timeout=60, check=True)
            usage = claude_request(path)
        short, week = usage['five_hour'], usage['seven_day']
        program = usage.get('cedar_ember') or {}
        self.grant = program.get('next_grant_id')
        grant = next((g for g in program.get('grants') or [] if g.get('id') == self.grant), None)
        usable = (program.get('eligible') and (epoch(program.get('cooldown_until')) or 0) <= time.time() and grant
                  and grant.get('usable_now') and not grant.get('paused')
                  and 'seven_day' in grant.get('clears', []))
        self.account = json.loads(CLAUDE_JSON.read_text())['oauthAccount']['organizationUuid']
        self.set_usage(short['utilization'], epoch(short['resets_at']), week['utilization'],
                       epoch(week['resets_at']), 7 * 24 * 60 * 60,
                       grant['resets_left'] if usable else 0,
                       (epoch(grant['ends_at']) if usable else None) or float('inf'))

    def consume_reset(self, key):
        result = claude_request(f'/api/organizations/{self.account}/reset_rate_limits',
                                {'program': 'cedar_ember', 'grant_id': self.grant, 'request_id': key})
        return result.get('result') == 'reset'


class Agy(Quota):
    """One paid Antigravity model group. It has no banked resets."""

    def __init__(self, route, bucket):
        self.bucket = bucket
        super().__init__(route)

    def read_usage(self):
        now = time.time()
        used = {w: 100 * (1 - self.bucket[w]['remaining_fraction']) for w in ('5h', 'weekly')}
        # The CLI omits reset_time on an unused bucket.
        self.set_usage(used['5h'], epoch(self.bucket['5h'].get('reset_time')) or now + 5 * 60 * 60,
                       used['weekly'], epoch(self.bucket['weekly'].get('reset_time')) or now + 7 * 24 * 60 * 60,
                       7 * 24 * 60 * 60, 0, float('inf'))

    def renew(self):
        pass


def probe_agy():
    """Return {route: bucket windows} for each paid Antigravity group; {} when absent, signed out, or free.

    Free use is forbidden. The free plan has a weekly limit only, so a group needs a 5h limit too."""
    agy = shutil.which('agy')
    if not agy:
        return {}
    try:
        reply = subprocess.run([agy, 'usage', '--json'], capture_output=True, text=True, timeout=30)
        groups = json.loads(reply.stdout)['command']['data']['groups'] if reply.returncode == 0 else []
    except QUOTA_ERRORS:
        return {}
    found = {}
    for group in groups:
        buckets = {b.get('window'): b for b in group.get('buckets') or []}
        if group.get('name') in AGY_GROUPS and all(
                isinstance((buckets.get(w) or {}).get('remaining_fraction'), (int, float)) for w in ('5h', 'weekly')):
            found[AGY_GROUPS[group['name']]] = buckets
    return found


def load():
    """Read every configured route in parallel."""
    with ThreadPoolExecutor(3) as pool:
        claude, codex, agy = pool.submit(Claude, 'claude'), pool.submit(Codex, 'codex'), pool.submit(probe_agy)
        quota = {'claude': claude.result(), 'codex': codex.result()}
        quota.update({route: Agy(route, buckets) for route, buckets in agy.result().items()})
    return quota


def candidates(role, prefer, review_of, quota, route=None):
    """Return routes in start order: the most weekly spare first, the preferred family before the rest.

    An explicit route skips the ranking and the review-only rule."""
    if route:
        routes = [route]
    else:
        routes = [r for r in ROUTES if r in quota and (role == 'review' or r not in REVIEW_ONLY)]
    if role == 'review':
        routes = [r for r in routes if FAMILY[r] != FAMILY[review_of]]
    # sorted() is stable with reverse=True, so ties keep the ROUTES order.
    return sorted(routes, key=lambda r: (FAMILY[r] == prefer, quota[r].priority if r in quota else 0),
                  reverse=True)


def launch_options(route, level, given):
    """Return the agent options and the model the worker gets."""
    model, effort = MODELS[route][level]
    options = ['--agent', AGENT[route]]
    if '--model' in given:
        return options, given[given.index('--model') + 1]
    options += ['--model', model]
    if effort and '--effort' not in given:
        options += ['--effort', effort]
    return options, model


def start(args, given):
    if '--agent' in given or '--terminal' in given:
        sys.exit('switchboard: the router chooses the agent; remove --agent or --terminal')
    if args.role == 'review' and not args.review_of:
        sys.exit("switchboard: a review needs --review-of ROUTE from the route line of the implementer's start")
    quota = load()
    # Every account: the coordinator's Claude account needs its reset even when another route works.
    for account in quota.values():
        account.renew()
    kind = 'review' if args.role == 'review' else 'work'
    level = SIZES.index(args.size) + (args.role == 'plan')  # planning runs one tier up
    skipped, openings = [], []
    for route in candidates(args.role, args.prefer, args.review_of, quota, args.route):
        if route not in quota:
            skipped.append(f'{route} not configured')
            continue
        if level >= len(MODELS[route]):
            skipped.append(f'{route} has no model for this size')
            continue
        available, note, opens = quota[route].gate(kind)
        if not available:
            skipped.append(note)
            openings += [opens] if opens else []
            continue
        options, model = launch_options(route, level, given)
        hint = f' (review with --review-of {route} --size {args.size})' if kind == 'work' else ''
        print(f'switchboard: {model} on {route}{hint}; {note}'
              + (f"; skipped: {'; '.join(skipped)}" if skipped else ''), flush=True)
        command = [ORCA, 'orchestration', 'worker-start', *options, *given]
        os.execvp(command[0], command)
    print(f"switchboard: no route available; {'; '.join(skipped)}")
    if openings:
        print('switchboard: next opening '
              + datetime.fromtimestamp(min(openings)).astimezone().isoformat(timespec='seconds'))
    sys.exit(3)


def status():
    quota = load()
    for route in ROUTES:
        if route not in quota:
            print(f'{route}: not configured')
            continue
        gates = {kind: quota[route].gate(kind) for kind in ('work', 'review')}
        notes = dict.fromkeys(note for _, note, _ in gates.values())
        print(', '.join(f"{kind} {'ok' if gate[0] else 'off'}" for kind, gate in gates.items())
              + ': ' + '; '.join(notes) + ('; automatic: review only' if route in REVIEW_ONLY else ''))
    print('work order: ' + ', '.join(candidates('implement', None, None, quota)))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    begin = commands.add_parser('start')
    begin.add_argument('--role', choices=['plan', 'implement', 'research', 'review'], required=True)
    begin.add_argument('--size', choices=SIZES, default='normal')
    begin.add_argument('--prefer', choices=sorted(set(FAMILY.values())))
    begin.add_argument('--review-of', choices=ROUTES, metavar='ROUTE')
    begin.add_argument('--route', choices=ROUTES)
    begin.add_argument('given', nargs=argparse.REMAINDER)
    commands.add_parser('status')
    args = parser.parse_args()

    if args.command == 'start':
        start(args, args.given[1:] if args.given[:1] == ['--'] else args.given)
    else:
        status()


if __name__ == '__main__':
    main()
