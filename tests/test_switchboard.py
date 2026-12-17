import importlib.util
import contextlib
import io
from pathlib import Path
import types
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / 'dotfiles.codespaces/skills/switchboard/scripts/switchboard.py'
spec = importlib.util.spec_from_file_location('switchboard', SCRIPT)
sb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sb)

DAY = 24 * 60 * 60
WEEK = 7 * DAY
NOW = 1_000_000_000


def fixed(route, short=0, week=0, days_to_reset=7, resets=0, expiry=float('inf')):
    """A quota with fixed usage, read at NOW."""
    base = {'claude': sb.Claude, 'codex': sb.Codex}.get(route, sb.Agy)

    class Fixed(base):
        def read_usage(self):
            self.set_usage(short, NOW + 3600, week, NOW + days_to_reset * DAY, WEEK, resets, expiry, NOW)
    return Fixed(route) if base is not sb.Agy else Fixed(route, {})


class PaceTest(unittest.TestCase):
    def test_pace_line(self):
        self.assertAlmostEqual(fixed('claude').weekly_pace, 12.5)
        self.assertAlmostEqual(fixed('claude', days_to_reset=3.5).weekly_pace, 56.25)
        self.assertEqual(fixed('claude', days_to_reset=0).weekly_pace, 100)

    def test_above_pace_reopens_when_line_reaches_use(self):
        available, _, opens = fixed('codex', week=60, days_to_reset=4).gate('work')
        self.assertFalse(available)
        self.assertAlmostEqual(opens, NOW + 4 * DAY - 8 * DAY * 0.4)

    def test_claude_keeps_coordinator_room(self):
        self.assertTrue(fixed('claude', short=80).gate('work')[0])
        available, note, opens = fixed('claude', short=81).gate('work')
        self.assertFalse(available)
        self.assertIn('> 80%', note)
        self.assertEqual(opens, NOW + 3600)
        self.assertTrue(fixed('claude', short=90).gate('review')[0])
        self.assertFalse(fixed('claude', short=91).gate('review')[0])

    def test_codex_keeps_room_for_reviews(self):
        self.assertFalse(fixed('codex', short=61).gate('work')[0])
        self.assertTrue(fixed('codex', short=99).gate('review')[0])

    def test_review_ignores_pace_but_not_the_weekly_cap(self):
        self.assertTrue(fixed('codex', week=99, days_to_reset=4).gate('review')[0])
        self.assertFalse(fixed('codex', week=100, days_to_reset=4).gate('review')[0])

    def test_exhausted_week_opens_at_reset(self):
        available, _, opens = fixed('codex', week=100, days_to_reset=2).gate('work')
        self.assertFalse(available)
        self.assertEqual(opens, NOW + 2 * DAY)

    def test_read_error_blocks_without_opening(self):
        class Broken(sb.Claude):
            def read_usage(self):
                raise RuntimeError('no token')
        self.assertEqual(Broken('claude').gate('work'), (False, 'claude unavailable: no token', None))


class RushTest(unittest.TestCase):
    def test_rush_needs_enough_resets(self):
        self.assertTrue(fixed('claude', week=20, days_to_reset=6, resets=1).rush)
        self.assertFalse(fixed('codex', week=20, days_to_reset=6, resets=1).rush)
        self.assertTrue(fixed('codex', week=20, days_to_reset=6, resets=2).rush)

    def test_rush_needs_lead_before_refresh(self):
        # 2x pace burns 80 % in 2.8 days: too late for a refresh in 3 days.
        self.assertFalse(fixed('claude', week=20, days_to_reset=3, resets=1).rush)

    def test_rush_needs_exhaustion_before_expiry(self):
        self.assertFalse(fixed('claude', week=20, days_to_reset=6, resets=1, expiry=NOW + DAY).rush)

    def test_rush_skips_pace(self):
        self.assertFalse(fixed('claude', week=40, days_to_reset=6).gate('work')[0])
        self.assertTrue(fixed('claude', week=40, days_to_reset=6, resets=1).gate('work')[0])

    def test_rush_keeps_coordinator_room(self):
        self.assertFalse(fixed('claude', short=81, week=20, days_to_reset=6, resets=1).gate('work')[0])


class RenewTest(unittest.TestCase):
    def renew(self, route, week, days_to_reset, resets, outcome=True, allowed=None, after=0, read_error=None):
        quota = fixed(route, week=week, days_to_reset=days_to_reset, resets=resets)
        quota.account = 'a'
        keys = []

        def consume(key):
            keys.append(key)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        def read():
            if read_error:
                raise read_error
            quota.ordinary_usage_allowed = allowed
            quota.set_usage(0, NOW + 3600, after, NOW + days_to_reset * DAY, WEEK, resets - 1, float('inf'), NOW)
        quota.consume_reset, quota.read_usage = consume, read
        with mock.patch.object(sb.time, 'time', return_value=NOW), contextlib.redirect_stdout(io.StringIO()) as out:
            quota.renew()
        return quota, keys, out.getvalue()

    def test_redeems_before_the_week_is_empty(self):
        for route, resets in (('claude', 1), ('codex', 2)):
            for week in (98, 100):
                quota, keys, out = self.renew(route, week, 2, resets)
                self.assertEqual((len(keys), quota.week_used), (1, 0))
                self.assertIn('banked reset confirmed, week now 0%', out)
                self.assertTrue(quota.gate('work')[0])

    def test_keeps_the_reset(self):
        for case in (('claude', 97, 2, 1), ('claude', 98, 1.49, 1), ('claude', 98, 2, 0), ('codex', 98, 2, 1)):
            self.assertEqual(self.renew(*case)[1:], ([], ''), case)
        self.assertEqual(len(self.renew('claude', 98, 1.5, 1)[1]), 1)

    def test_one_key_per_account_and_week(self):
        self.assertEqual(self.renew('codex', 98, 2, 2)[1], self.renew('codex', 100, 2, 2)[1])

    def test_failed_reset_uses_the_new_reading(self):
        quota, _, out = self.renew('claude', 100, 2, 1, outcome=RuntimeError('x'), after=100)
        self.assertIn('banked reset attempted', out)
        self.assertFalse(quota.gate('work')[0])
        self.assertFalse(self.renew('claude', 98, 2, 1, read_error=OSError('x'))[0].gate('work')[0])
        self.assertFalse(self.renew('codex', 98, 2, 2, allowed=False)[0].gate('review')[0])

    def test_start_renews_every_route_and_status_none(self):
        args = types.SimpleNamespace(role='implement', size='normal', security=False, prefer=None,
                                     review_of=None, route='codex')
        for run, renewed in ((lambda: sb.start(args, []), True), (sb.status, False)):
            quota = {route: fixed(route) for route in ('claude', 'codex')}
            for account in quota.values():
                account.renew = mock.Mock()
            with mock.patch.object(sb, 'load', return_value=quota), mock.patch.object(sb.os, 'execvp') as launch, \
                    contextlib.redirect_stdout(io.StringIO()):
                launch.side_effect = SystemExit
                with contextlib.suppress(SystemExit):
                    run()
            self.assertEqual([a.renew.called for a in quota.values()], [renewed] * 2)


def quotas(**weeks):
    return {route: fixed(route, week=week, days_to_reset=3.5) for route, week in weeks.items()}


def launched(args, quota, given=()):
    """Run start and return its output and the worker-start command, or None after exit 3."""
    with mock.patch.object(sb, 'load', return_value=quota), mock.patch.object(sb.os, 'execvp') as launch, \
            contextlib.redirect_stdout(io.StringIO()) as out:
        launch.side_effect = SystemExit(0)
        with contextlib.suppress(SystemExit):
            sb.start(types.SimpleNamespace(**{'size': 'normal', 'security': False, 'prefer': None,
                                              'review_of': None, 'route': None, **args}), list(given))
    return out.getvalue(), launch.call_args[0][1][3:] if launch.called else None


class RoutingTest(unittest.TestCase):
    def test_work_goes_to_most_weekly_spare_ties_to_claude(self):
        self.assertEqual(sb.candidates('implement', None, None, quotas(claude=40, codex=40, agy=40)),
                         ['claude', 'codex', 'agy'])
        self.assertEqual(sb.candidates('implement', None, None, quotas(claude=50, codex=40, agy=45)),
                         ['codex', 'agy', 'claude'])
        # Whole points: a fraction of a point does not beat the tie order.
        self.assertEqual(sb.candidates('implement', None, None, quotas(claude=40.3, codex=40)),
                         ['claude', 'codex'])

    def test_prefer_puts_a_family_first(self):
        self.assertEqual(sb.candidates('implement', 'gemini', None, quotas(claude=0, codex=0, agy=50)),
                         ['agy', 'claude', 'codex'])

    def test_agy_claude_reviews_only(self):
        quota = quotas(claude=0, codex=0, **{'agy-claude': 0})
        self.assertEqual(sb.candidates('implement', None, None, quota), ['claude', 'codex'])
        self.assertEqual(sb.candidates('review', None, 'codex', quota), ['claude', 'agy-claude'])
        self.assertEqual(sb.candidates('implement', None, None, quota, 'agy-claude'), ['agy-claude'])

    def test_review_uses_another_family(self):
        quota = quotas(claude=0, codex=60, agy=10, **{'agy-claude': 0})
        self.assertEqual(sb.candidates('review', None, 'claude', quota), ['agy', 'codex'])
        self.assertEqual(sb.candidates('review', None, 'agy-claude', quota), ['agy', 'codex'])
        self.assertEqual(sb.candidates('review', None, 'agy', quota), ['claude', 'agy-claude', 'codex'])

    def test_models_by_size(self):
        self.assertEqual(sb.launch_options('claude', 1, False, []),
                         (['--agent', 'claude', '--model', sb.OPUS, '--effort', 'high'], sb.OPUS))
        self.assertEqual(sb.launch_options('codex', 3, False, []),
                         (['--agent', 'codex', '--model', sb.ASTRA, '--effort', 'medium'], sb.ASTRA))
        self.assertEqual(sb.launch_options('agy', 0, False, []),
                         (['--agent', 'antigravity', '--model', 'gemini-4-hydrogen-medium'], 'gemini-4-hydrogen-medium'))
        self.assertEqual(sb.launch_options('codex', 1, False, ['--model', 'x', '--effort', 'low']),
                         (['--agent', 'codex'], 'x'))

    def test_claude_models_by_size(self):
        self.assertEqual(sb.MODELS['claude'], [(sb.OPUS, 'medium'), (sb.OPUS, 'high'),
                                               (sb.FABLE, 'medium'), (sb.FABLE, 'high')])

    def test_plan_uses_the_size_of_work(self):
        _, command = launched({'role': 'plan', 'size': 'normal'}, quotas(claude=0, codex=0))
        self.assertEqual(command[:4], ['--agent', 'claude', '--model', sb.OPUS])

    def test_security_uses_mythos_in_place_of_fable(self):
        work = [sb.launch_options('claude', level, True, [])[1] for level in range(len(sb.SIZES))]
        self.assertEqual(work, [sb.OPUS, sb.OPUS, sb.MYTHOS, sb.MYTHOS])
        self.assertEqual(sb.launch_options('codex', 3, True, [])[1], sb.ASTRA)

    def test_start_prints_review_hint(self):
        out, command = launched({'role': 'implement'}, quotas(claude=0, codex=0))
        self.assertIn('claude-opus-5-5 on claude (review with --review-of claude --size normal)', out)
        self.assertEqual(command[:2], ['--agent', 'claude'])

    def test_start_skips_routes_without_a_model(self):
        quota = quotas(claude=0, codex=100, **{'agy-claude': 0})
        out, command = launched({'role': 'review', 'review_of': 'codex', 'size': 'complex'}, quota)
        self.assertEqual(command[:2], ['--agent', 'claude'])
        quota['claude'] = fixed('claude', short=95)
        out, command = launched({'role': 'review', 'review_of': 'codex', 'size': 'complex'}, quota)
        self.assertIsNone(command)
        self.assertIn('agy-claude has no model for this size', out)
        self.assertIn('switchboard: next opening', out)

    def test_absent_explicit_route(self):
        out, command = launched({'role': 'implement', 'route': 'agy'}, quotas(claude=0, codex=0))
        self.assertIsNone(command)
        self.assertIn('agy not configured', out)


class AgyTest(unittest.TestCase):
    def probe(self, stdout, returncode=0):
        reply = types.SimpleNamespace(stdout=stdout, returncode=returncode)
        with mock.patch.object(sb.shutil, 'which', return_value='/bin/agy'), \
                mock.patch.object(sb.subprocess, 'run', return_value=reply):
            return sb.probe_agy()

    def test_paid_groups(self):
        bucket = lambda window, left, reset=None: {'window': window, 'remaining_fraction': left,
                                                   **({'reset_time': reset} if reset else {})}
        groups = [{'name': 'Gemini Models', 'buckets': [bucket('weekly', 0.6, '2001-09-12T00:00:00+00:00'),
                                                        bucket('5h', 0.9, '2001-09-09T03:00:00+00:00')]},
                  {'name': 'Claude and GPT models', 'buckets': [bucket('weekly', 1), bucket('5h', 1)]},
                  {'name': 'Other', 'buckets': [bucket('weekly', 1), bucket('5h', 1)]}]
        found = self.probe(sb.json.dumps({'command': {'data': {'groups': groups}}}))
        self.assertEqual(sorted(found), ['agy', 'agy-claude'])
        agy = sb.Agy('agy', found['agy'])
        self.assertEqual((agy.error, round(agy.short_used), round(agy.week_used)), (None, 10, 40))
        self.assertEqual(sb.Agy('agy-claude', found['agy-claude']).week_used, 0)

    def test_free_signed_out_or_missing_is_omitted(self):
        free = {'command': {'data': {'groups': [
            {'name': 'Gemini Models', 'buckets': [{'window': '5h', 'remaining_fraction': 1}]}]}}}
        self.assertEqual(self.probe(sb.json.dumps(free)), {})
        self.assertEqual(self.probe('Error: Please sign in to view account usage.'), {})
        self.assertEqual(self.probe('{}', returncode=1), {})
        with mock.patch.object(sb.shutil, 'which', return_value=None):
            self.assertEqual(sb.probe_agy(), {})


if __name__ == '__main__':
    unittest.main()
