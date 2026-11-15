import concurrent.futures
import json
import tempfile
import unittest
from pathlib import Path

from board import GitHubIssuesBoard, LocalBoard, authorized


class BoardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.board = LocalBoard(self.temp.name)
        self.item = self.board.create('Fix it', 'duy', now=0)
        self.id = self.item['id']
        self.claim = self.board.claim(self.id, 'run-1', now=1)

    def update(self, changes, actor='runner', now=2, **kwargs):
        return self.board.update(self.id, actor, changes, holder='run-1', generation=1,
                                 now=now, **kwargs)

    def prepare(self, one_way=False):
        self.update({'brief': {'backend': 'alpha', 'one_way': one_way}, 'backend': 'alpha'})
        self.update({'brief_check': {'passed': True, 'backend': 'beta'}}, 'brief-checker')
        self.update({'state': 'briefed'})

    def test_initial_and_protocol_storage(self):
        self.assertEqual(self.item['version'], 1)
        self.assertEqual(self.item['state'], 'intake')
        self.assertEqual(self.board.list()[0]['id'], self.id)
        self.assertTrue((Path(self.temp.name) / 'events.jsonl').exists())

    def test_every_field_writer_and_atomic_rejection(self):
        values = {'ask': {'text': 'new', 'author': 'duy', 'at': 0}, 'class': 'mechanical',
                  'brief': {'backend': 'alpha'}, 'backend': 'alpha', 'branch': 'work',
                  'heartbeat': 2, 'attempts': 1, 'asks': ['question'],
                  'brief_check': {'passed': True, 'backend': 'beta'},
                  'verified': True, 'pr': 'https://example.com/pr', 'answers': [{'text': 'yes'}]}
        writers = {'ask': 'front-door', 'class': 'front-door', 'brief_check': 'brief-checker',
                   'verified': 'verify-job', 'pr': 'worker', 'answers': 'front-door'}
        for field, value in values.items():
            expected = writers.get(field, 'runner')
            with self.subTest(field=field):
                before = self.board.get(self.id)
                with self.assertRaises(PermissionError):
                    self.update({field: value, 'branch': 'must-not-stick'}, 'intruder')
                after = self.board.get(self.id)
                self.assertEqual(after[field], before[field])
                self.assertEqual(after['branch'], before['branch'])
                self.assertTrue(after['events'][-1]['rejected'])
                self.update({field: value}, expected)
        for field, value in values.items():
            allowed = {writers.get(field, 'runner')}
            if field == 'answers':
                allowed.add('duy')
            for actor in {'runner', 'front-door', 'brief-checker', 'verify-job', 'worker', 'duy'} - allowed:
                with self.subTest(field=field, actor=actor), self.assertRaises(PermissionError):
                    self.update({field: value}, actor)
        for field in ('id', 'version', 'events', 'lease', 'unknown'):
            with self.subTest(field=field), self.assertRaises(PermissionError):
                self.update({field: 'forged'})

    def test_answer_authentication(self):
        self.update({'answers': [{'author': 'duy', 'text': 'yes'}]}, 'front-door')
        self.assertFalse(authorized(self.board.get(self.id)))
        self.assertEqual(self.board.get(self.id)['answers'][0]['author'], 'front-door')
        with self.assertRaises(PermissionError):
            self.update({'answers': [{'author': 'duy', 'text': 'yes'}]}, 'worker')
        self.update({'answers': [{'author': 'bot', 'text': 'yes'}]}, 'duy')
        self.assertTrue(authorized(self.board.get(self.id)))
        self.assertEqual(len(self.board.get(self.id)['answers']), 2)

    def test_gates_and_completion(self):
        with self.assertRaises(ValueError):
            self.update({'state': 'briefed'})
        self.update({'brief': {'backend': 'alpha'}})
        self.update({'brief_check': {'passed': True, 'backend': 'alpha'}}, 'brief-checker')
        with self.assertRaises(ValueError):
            self.update({'state': 'briefed'})
        self.prepare()
        self.update({'state': 'building'})
        with self.assertRaises(ValueError):
            self.update({'state': 'done-checked'}, 'verify-job')
        self.update({'state': 'verifying'})
        with self.assertRaises(ValueError):
            self.update({'state': 'done-checked'}, 'verify-job')
        result = self.update({'verified': True, 'state': 'done-checked'}, 'verify-job')
        self.assertEqual(result['state'], 'done-checked')

    def test_one_way_requires_design_and_real_answer(self):
        self.prepare(one_way=True)
        with self.assertRaises(ValueError):
            self.update({'state': 'building'})
        self.update({'state': 'designing'})
        self.update({'state': 'awaiting-duy'})
        self.update({'answers': [{'author': 'duy', 'text': 'yes'}]}, 'front-door')
        with self.assertRaises(ValueError):
            self.update({'state': 'building'})
        self.update({'answers': [{'text': 'yes'}]}, 'duy')
        self.update({'state': 'building'})

    def test_lease_fencing_renewal_and_replays(self):
        original = self.board.get(self.id)['lease'].copy()
        for _ in range(50):
            self.assertIsNone(self.board.claim(self.id, 'run-1', now=2))
        self.assertEqual(self.board.get(self.id)['lease'], original)
        self.assertIsNone(self.board.claim(self.id, 'run-1', now=1000))
        self.assertEqual(self.board.get(self.id)['lease'], original)
        self.assertIsNone(self.board.claim(self.id, 'run-2', now=2))
        for actor in ('runner', 'brief-checker', 'verify-job'):
            with self.assertRaises(PermissionError):
                self.board.update(self.id, actor, {'heartbeat': 3}, now=3)
        self.update({'heartbeat': 800}, now=800)
        self.assertEqual(self.board.get(self.id)['lease']['until'], 1700)
        with self.assertRaises(PermissionError):
            self.update({'branch': 'late'}, now=1700)
        second = self.board.claim(self.id, 'run-2', now=1700)
        self.assertEqual(second['lease']['generation'], 2)
        with self.assertRaises(PermissionError):
            self.update({'branch': 'stale'}, now=1701)

    def test_concurrent_claim(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda n: LocalBoard(self.temp.name).claim(
                self.id, f'new-{n}', now=902), range(50)))
        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual(self.board.get(self.id)['lease']['generation'], 2)

    def test_non_duy_ask_and_closed_states_not_claimable(self):
        item = self.board.create('Bot request', 'bot', now=0)
        self.assertIsNone(self.board.claim(item['id'], 'holder', now=1))
        self.prepare()
        self.update({'state': 'blocked'})
        self.assertIsNone(self.board.claim(self.id, 'new', now=1000))

    def test_unknown_resume_keeps_gates(self):
        self.update({'state': 'unknown'})
        with self.assertRaises(ValueError):
            self.update({'state': 'building'})
        self.prepare()
        self.update({'state': 'building'})
        self.update({'state': 'unknown'})
        self.update({'state': 'verifying'})


class GitHubFixtureTests(unittest.TestCase):
    def test_fixture_read_update_claim_and_untrusted_comment(self):
        fixture = Path(__file__).parent / 'fixtures' / 'github_issues.json'
        payload = json.loads(fixture.read_text())
        board = GitHubIssuesBoard(payload, identities={'Duy': 'duy', 'door-bot': 'front-door',
                                                       'runner-bot': 'runner'})
        self.assertEqual(board.list()[0]['ask']['author'], 'duy')
        self.assertFalse(authorized(board.get('fixture-item')))
        self.assertTrue(board.get('fixture-item')['events'][-1]['rejected'])
        item = board.claim('fixture-item', 'fixture-run', now=2)
        board.update(item['id'], 'runner', {'branch': 'fixture'}, holder='fixture-run',
                     generation=1, now=3)
        self.assertEqual(board.get(item['id'])['branch'], 'fixture')
        self.assertTrue(payload['issues'][0]['comments'][-1]['body'].startswith('<!-- agent-board:change:v1 -->'))
        payload['issues'][0]['comments'].append({
            'user': {'login': 'Duy'},
            'body': board.CHANGE + json.dumps({'actor': 'worker', 'changes': {
                'answers': [{'author': 'worker', 'text': 'Approved'}]}, 'at': 4})})
        restored = GitHubIssuesBoard(payload, identities={'Duy': 'duy', 'door-bot': 'front-door',
                                                          'runner-bot': 'runner'})
        self.assertTrue(authorized(restored.get(item['id'])))
        self.assertEqual(restored.get(item['id'])['branch'], 'fixture')
        created = board.create('New', 'duy', now=4)
        self.assertEqual(board.get(created['id'])['ask']['text'], 'New')


if __name__ == '__main__':
    unittest.main()
