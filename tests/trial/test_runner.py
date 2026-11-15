import json
import tempfile
import unittest
import time
from unittest.mock import MagicMock, patch
import contextlib
import io
from pathlib import Path

from board import LocalBoard
from runner.backends import Backend, Result, is_limit, response, json_answer
from runner.core import Runner, git
from support import ASK, brief, scratch

FIXTURES = Path(__file__).parent / 'fixtures'


class FakeBackend:
    def __init__(self, name, build_limit=False, error=False):
        self.name, self.build_limit, self.error = name, build_limit, error
        self.prompts = []

    def run(self, prompt, repo, timeout, tick, *, build=False):
        self.prompts.append(prompt)
        if self.error:
            return Result((FIXTURES / (self.name+'-error.'+('jsonl' if self.name=='codex' else 'json'))).read_text(), 1)
        if prompt.startswith('Fix the supplied'):
            if self.build_limit:
                return Result((FIXTURES / 'codex-limit.jsonl').read_text(), 1)
            result = {'files': {'profile.py': 'def profile_for(row):\n    return {"tier": "free", "quota": 10} if row is None else {"tier": row["tier"], "quota": row["quota"]}\n'}}
        elif prompt.startswith('Review'):
            result = {'passed': True, 'reason': 'Checks cover the reported crash.'}
        else:
            result = brief()
        payload = json.dumps(result)
        event = {'result': payload} if self.name in {'claude', 'cursor'} else {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': payload}}
        return Result(json.dumps(event))


class Backends(unittest.TestCase):
    def test_limit_fixtures(self):
        for name, ext in [('codex','jsonl'), ('claude','json'), ('cursor','json')]:
            with self.subTest(name=name):
                self.assertTrue(is_limit(name, (FIXTURES / f'{name}-limit.{ext}').read_text()))
                self.assertFalse(is_limit(name, (FIXTURES / f'{name}-error.{ext}').read_text()))
        self.assertFalse(is_limit('codex', '{"type":"item.completed","item":{"text":"usage limit"}}'))
        self.assertFalse(is_limit('claude', '{"is_error":false,"api_error_status":429}'))

    def test_cursor_success(self):
        output = (FIXTURES / 'cursor-success.json').read_text()
        self.assertFalse(is_limit('cursor', output))
        self.assertEqual(json_answer(response('cursor', output)), {'passed': True})

    def test_envelope_limits_require_error(self):
        for name in ('claude', 'cursor'):
            self.assertTrue(is_limit(name, '{"is_error":true,"api_error_status":429}'))
            self.assertTrue(is_limit(name, '{"is_error":true,"result":"usage_limit_reached"}'))
            self.assertFalse(is_limit(name, '{"is_error":false,"result":"usage limit"}'))
            self.assertFalse(is_limit(name, '{"is_error":true,"result":"Invalid maximum output limit parameter"}'))

    def test_cursor_prefixed_json_answer(self):
        output = (FIXTURES / 'cursor-success.json').read_text()
        self.assertEqual(json_answer(response('cursor', output)), {'passed': True})
        with self.assertRaises(ValueError):
            json_answer('No structured answer')

    def test_cursor_command_permissions_and_subscription(self):
        process = MagicMock()
        process.communicate.return_value = ('{}', '')
        process.returncode = 0
        with patch('runner.backends.subprocess.Popen') as popen, patch.dict(
                'os.environ', {'CURSOR_API_KEY': 'must-not-use'}):
            popen.return_value.__enter__.return_value = process
            for build in (False, True):
                Backend('cursor').run('prompt', '/scratch', 10, lambda: None, build=build)
                args, kwargs = popen.call_args
                command = args[0]
                self.assertEqual(command[:5], ['cursor-agent', '-p', '--trust', '--output-format', 'json'])
                self.assertEqual('--force' in command, build)
                self.assertEqual('--mode' in command, not build)
                self.assertNotIn('--model', command)
                self.assertEqual(kwargs['cwd'], '/scratch')
                self.assertEqual(kwargs['env']['AGENT_CLI_CREDENTIAL_STORE'], 'file')
                self.assertNotIn('CURSOR_API_KEY', kwargs['env'])



class Runs(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='agent-board-unit-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo, self.remote, _ = scratch(self.root)
        self.board = LocalBoard(self.root / 'board')
        self.item = self.board.create(ASK, 'duy')
        self.backends = {n: FakeBackend(n, build_limit=n=='codex') for n in ('codex','claude','cursor')}
        self.runner = Runner(self.board, self.repo, self.backends)

    def test_handoff_before_switch_and_verify(self):
        item = self.runner.run_once()
        self.assertEqual(item['state'], 'done-checked', self.runner.audit)
        self.assertTrue(item['verified'])
        events = self.runner.audit
        push = next(i for i,e in enumerate(events) if e['event']=='handoff-pushed' and e['backend']=='codex')
        build = next(i for i,e in enumerate(events) if e.get('step')=='build' and e.get('backend')=='cursor')
        self.assertLess(push, build)
        handoff = events[push]['commit']
        self.assertIn('Last backend: codex', git(self.remote, 'show', handoff+':HANDOFF.md'))
        self.assertNotEqual(item['brief']['backend'], item['brief_check']['backend'])
        self.assertEqual(item['events'][-1]['who'], 'verify-job')
        self.assertIsNone(self.runner.run_once())

    def test_capped_claude_routes_through_cursor(self):
        def capped(prompt, *args, **kwargs):
            self.backends['claude'].prompts.append(prompt)
            return Result((FIXTURES / 'claude-limit.json').read_text(), 1)
        self.backends['claude'].run = capped
        item = self.runner.run_once()
        self.assertEqual(item['state'], 'done-checked', self.runner.audit)
        self.assertEqual(len(self.backends['claude'].prompts), 1)
        self.assertGreater(self.runner.out['claude'], self.runner.clock())
        self.assertEqual([(e['step'], e['backend']) for e in self.runner.audit if e['event']=='call'],
                         [('brief', 'claude'), ('brief', 'codex'), ('brief-check', 'cursor'),
                          ('build', 'codex'), ('build', 'cursor')])

    def test_non_limit_does_not_fail_over(self):
        self.backends['claude'].error = True
        item = self.runner.run_once()
        self.assertEqual(item['state'], 'blocked')
        self.assertEqual(len(self.backends['codex'].prompts), 0)
        self.assertNotIn('handoff-pushed', [e['event'] for e in self.runner.audit])

    def test_time_budget(self):
        self.runner.clock = lambda: self.item['ask']['at'] + 14401
        item = self.runner.run_once()
        self.assertEqual(item['state'], 'blocked')
        self.assertEqual(self.backends['claude'].prompts, [])

    def test_turn_budget(self):
        claimed = self.board.claim(self.item['id'], 'setup')
        self.board.update(self.item['id'], 'runner', {'attempts': 60}, holder='setup', generation=claimed['lease']['generation'])
        self.runner.clock = lambda: claimed['lease']['until'] + 1
        item = self.runner.run_once()
        self.assertEqual(item['state'], 'blocked')
        self.assertEqual(self.backends['claude'].prompts, [])

    def test_verification_failure_cannot_finish(self):
        self.backends['cursor'].run_original = self.backends['cursor'].run
        def wrong_patch(prompt, *args, **kwargs):
            if prompt.startswith('Fix the supplied'):
                return Result(json.dumps({'result': json.dumps({'files': {'profile.py': 'def profile_for(row):\n    return {}\n'}})}))
            return self.backends['cursor'].run_original(prompt, *args, **kwargs)
        self.backends['cursor'].run = wrong_patch
        item = self.runner.run_once()
        self.assertEqual(item['state'], 'blocked')
        self.assertFalse(item['verified'])

    def test_rejects_second_push_destination(self):
        git(self.repo, 'config', '--add', 'remote.origin.pushurl', str(self.remote))
        git(self.repo, 'config', '--add', 'remote.origin.pushurl', 'https://example.invalid/forbidden.git')
        item = self.runner.run_once()
        self.assertEqual(item['state'], 'blocked')
        self.assertEqual(self.backends['claude'].prompts, [])

    def test_stale_builder_cannot_write_or_push(self):
        original = self.backends['cursor'].run
        now = [time.time()]
        self.runner.clock = lambda: now[0]
        def stale(prompt, *args, **kwargs):
            result = original(prompt, *args, **kwargs)
            if prompt.startswith('Fix the supplied'):
                now[0] += 901
                self.assertIsNotNone(self.board.claim(self.item['id'], 'replacement', now=now[0]))
            return result
        self.backends['cursor'].run = stale
        before = (self.repo / 'profile.py').read_text()
        item = self.runner.run_once()
        self.assertEqual(item['lease']['holder'], 'replacement')
        self.assertEqual((self.repo / 'profile.py').read_text(), before)

    def test_unanswered_card_waits_and_stop_cannot_build(self):
        claimed = self.board.claim(self.item['id'], 'setup')
        kwargs = dict(holder='setup', generation=claimed['lease']['generation'])
        self.board.update(self.item['id'], 'front-door', {'class': 'one-way'})
        self.board.update(self.item['id'], 'runner', {'brief': {**brief(), 'backend': 'claude'}}, **kwargs)
        self.board.update(self.item['id'], 'brief-checker', {'brief_check': {'passed': True, 'backend': 'codex'}}, **kwargs)
        for state in ('briefed', 'designing', 'awaiting-duy'):
            self.board.update(self.item['id'], 'runner', {'state': state}, **kwargs)
        self.runner.clock = lambda: claimed['lease']['until'] + 1
        self.assertEqual(self.runner.run_once()['state'], 'awaiting-duy')
        self.assertEqual(self.backends['claude'].prompts, [])
        self.board.update(self.item['id'], 'duy', {'answers': [{'text': 'A3'}]})
        from board import authorized
        self.assertFalse(authorized(self.board.get(self.item['id'])))

    def test_expired_verification_budget_cannot_finish(self):
        claimed = self.board.claim(self.item['id'], 'setup')
        kwargs = dict(holder='setup', generation=claimed['lease']['generation'])
        self.board.update(self.item['id'], 'runner', {'brief': {**brief(), 'backend': 'claude'}}, **kwargs)
        self.board.update(self.item['id'], 'brief-checker', {'brief_check': {'passed': True, 'backend': 'codex'}}, **kwargs)
        for state in ('briefed', 'building', 'verifying'):
            self.board.update(self.item['id'], 'runner', {'state': state}, **kwargs)
        self.runner.clock = lambda: self.item['ask']['at'] + 14401
        item = self.runner.run_once()
        self.assertEqual(item['state'], 'blocked')
        self.assertFalse(item['verified'])

    def test_acceptance_harness_with_recorded_backends(self):
        import run_e2e
        def recorded(n):
            backend = FakeBackend(n)
            if n == 'claude':
                backend.run = lambda *a, **kw: Result((FIXTURES / 'claude-limit.json').read_text(), 1)
            return backend
        with patch.object(run_e2e, 'Backend', side_effect=recorded), \
                patch.object(run_e2e, 'LOG', self.root / 'fixture-e2e.txt'), \
                contextlib.redirect_stdout(io.StringIO()):
            run_e2e.main()
        log = (self.root / 'fixture-e2e.txt').read_text()
        self.assertIn('PASS: done-checked', log)
        self.assertIn('Scratch resources removed: True', log)
