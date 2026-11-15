import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ASK = 'Fix the crash when a user has no profile row; missing profiles should get free-tier defaults.'
COMMANDS = [[sys.executable, '-m', 'unittest', 'discover', '-v']]


def run(*args, cwd=None, check=True):
    return subprocess.run(args, cwd=cwd, text=True, capture_output=True, check=check)


def scratch(root):
    repo, remote = root / 'target', root / 'remote.git'
    run('git', 'init', '--bare', str(remote))
    run('git', 'init', '-b', 'main', str(repo))
    run('git', 'config', 'user.email', 'trial@example.invalid', cwd=repo)
    run('git', 'config', 'user.name', 'Agent board trial', cwd=repo)
    (repo / 'profile.py').write_text('def profile_for(row):\n    return {"tier": row["tier"], "quota": row["quota"]}\n')
    (repo / 'test_profile.py').write_text('''import unittest
from profile import profile_for

class Profiles(unittest.TestCase):
    def test_missing_profile(self):
        self.assertEqual(profile_for(None), {"tier": "free", "quota": 10})

    def test_existing_profile(self):
        self.assertEqual(profile_for({"tier": "paid", "quota": 100}), {"tier": "paid", "quota": 100})
''')
    (repo / '.gitignore').write_text('__pycache__/\n')
    (repo / 'board-verify.json').write_text(json.dumps({'commands': COMMANDS}))
    run('git', 'add', '.', cwd=repo)
    run('git', 'commit', '-m', 'Reproduce missing profile crash', cwd=repo)
    run('git', 'remote', 'add', 'origin', str(remote), cwd=repo)
    run('git', 'push', '-u', 'origin', 'main', cwd=repo)
    before = run(*COMMANDS[0], cwd=repo, check=False)
    assert before.returncode != 0 and 'TypeError' in before.stderr
    return repo, remote, before


def brief():
    return {'task': ASK, 'why': 'Users without profiles need safe defaults.',
            'context': ['profile.py', 'test_profile.py'], 'done_when': COMMANDS,
            'proof_expected': 'The missing-profile test fails before and both tests pass after.',
            'non_goals': ['Do not change tests or verification.'], 'class': 'mechanical',
            'summary': {'idea': 'Handle missing profiles',
                        'change': 'Users without profiles now receive free tier defaults.'}}
