import json
import fcntl
import subprocess
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path

from runner.backends import Backend, events, is_limit, json_answer, response


THINKING = ('claude', 'codex', 'cursor')
BUILD = ('codex', 'cursor', 'claude')
CLAUDE_RESET = datetime(2026, 11, 17, 8, tzinfo=ZoneInfo('America/Los_Angeles')).timestamp()


BRIEF_TEMPLATE = '''Return only JSON with task, why, context (source file names),
done_when (the approved command arrays, unchanged), proof_expected, non_goals,
class (mechanical, taste, or one-way), and summary {idea: at most six plain words, change: one plain sentence}.
Write a brief for the ask using only the supplied repository sources.
No design changes, no questions for this mechanical repair. No tools or network.'''
RUBRIC = '''Review this brief without chat context. Return only JSON
{"passed": true/false, "reason": "short reason"}. Require all template fields,
runnable approved done_when commands, sourced context, proof of the failure and
passing suite, explicit non-goals, and no unnecessary ask or expanded scope.'''


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()


class Runner:
    def __init__(self, board, repo, backends=None, clock=time.time, audit=None):
        self.board, self.repo, self.clock = board, Path(repo).resolve(), clock
        self.backends = backends or {n: Backend(n) for n in THINKING}
        self.holder = uuid.uuid4().hex
        self.audit = audit if audit is not None else []
        self.out = {}
        self.last_backend = None

    def update(self, actor='runner', **changes):
        self.item = self.board.update(self.item['id'], actor, changes,
                                     holder=self.holder, generation=self.generation,
                                     now=self.clock())
        return self.item

    def tick(self):
        if self.clock() - self.item['ask']['at'] >= 14400 or self.item['attempts'] > 60:
            raise RuntimeError('Item budget exhausted')
        self.update(heartbeat=self.clock())

    def sources(self):
        files = git(self.repo, 'ls-files').splitlines()
        return {p: (self.repo / p).read_text() for p in files
                if p.endswith('.py') and (self.repo / p).is_file() and not (self.repo / p).is_symlink()}

    def handoff(self, backend, step):
        self.tick()
        brief = self.item['brief'] or {}
        checks = brief.get('done_when', self.commands)
        completed = [e['command'] for e in self.audit if e['event'] == 'verify' and e['code'] == 0]
        text = '# Handoff\n\n' + '\n'.join([
            'Goal: ' + self.item['ask']['text'],
            'Done when: ' + json.dumps([{'command': c, 'state': 'passed' if c in completed else 'not checked'} for c in checks]),
            'Done so far: ' + self.item['state'], 'Next step: ' + step,
            'Open questions: none', 'Last backend: ' + backend]) + '\n'
        (self.repo / 'HANDOFF.md').write_text(text)
        git(self.repo, 'add', 'HANDOFF.md')
        git(self.repo, 'commit', '--allow-empty', '-m', 'Save work before backend switch')
        git(self.repo, 'push', 'origin', self.item['branch'])
        self.audit.append({'event': 'handoff-pushed', 'backend': backend,
                           'commit': git(self.repo, 'rev-parse', 'HEAD')})

    def call(self, step, order, prompt):
        for name in order:
            if self.out.get(name, 0) > self.clock():
                continue
            elapsed = self.clock() - self.item['ask']['at']
            if elapsed >= 14400 or self.item['attempts'] >= 60:
                raise RuntimeError('Item budget exhausted')
            if self.last_backend and self.last_backend != name:
                self.handoff(self.last_backend, step)
            self.update(backend=name, attempts=self.item['attempts'] + 1)
            self.last_backend = name
            self.audit.append({'event': 'call', 'step': step, 'backend': name})
            result = self.backends[name].run(prompt() if callable(prompt) else prompt,
                                              self.repo, min(600, 14400-elapsed), self.tick, build=step == 'build')
            self.update(attempts=self.item['attempts'] + result.turns - 1)
            if self.item['attempts'] > 60 or self.clock()-self.item['ask']['at'] >= 14400:
                raise RuntimeError('Item budget exhausted')
            if is_limit(name, result.output):
                self.handoff(name, step)
                self.last_backend = None
                self.out[name] = max(CLAUDE_RESET, self.clock() + 14400) if name == 'claude' else float('inf')
                self.audit.append({'event': 'limited', 'backend': name})
                continue
            if result.code or any(e.get('is_error') or e.get('type') in {'error', 'turn.failed'}
                                  for e in events(result.output)):
                raise RuntimeError('Backend failed without a usage limit')
            return name, json_answer(response(name, result.output))
        raise RuntimeError('No subscription backend available')

    def run_once(self):
        lock_path = Path(git(self.repo, 'rev-parse', '--absolute-git-dir')) / 'agent-board.lock'
        with lock_path.open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return None
            return self._run_once()

    def _run_once(self):
        for candidate in self.board.list():
            item = self.board.claim(candidate['id'], self.holder, now=self.clock())
            if item:
                self.item, self.generation = item, item['lease']['generation']
                self.last_backend = item['backend']
                break
        else:
            return None
        try:
            self.prepare()
            self.work()
        except PermissionError:
            return self.board.get(self.item['id'])
        except (RuntimeError, ValueError, TimeoutError, subprocess.SubprocessError, OSError) as error:
            self.audit.append({'event': 'blocked', 'reason': str(error)})
            self.update(state='blocked')
        return self.board.get(self.item['id'])

    def prepare(self):
        if git(self.repo, 'status', '--porcelain'):
            raise RuntimeError('Target repository must be clean')
        remotes = git(self.repo, 'remote', 'get-url', '--push', '--all', 'origin').splitlines()
        if len(remotes) != 1:
            raise RuntimeError('Trial accepts exactly one local push destination')
        remote = remotes[0]
        if '://' in remote or remote.startswith('git@') or ':' in remote:
            raise RuntimeError('Trial runner accepts local bare remotes only')
        remote_path = (self.repo / remote).resolve()
        if git(remote_path, 'rev-parse', '--is-bare-repository') != 'true':
            raise RuntimeError('Trial remote must be bare')
        self.commands = json.loads(git(self.repo, 'show', 'main:board-verify.json'))['commands']
        if not self.commands or any(not isinstance(c, list) or not c or
                                    any(not isinstance(a, str) for a in c) for c in self.commands):
            raise ValueError('Invalid approved verification commands')
        branch = self.item['branch'] or 'agent/' + self.item['id']
        if branch != 'agent/' + self.item['id']:
            raise RuntimeError('Trial work must use the item branch')
        self.update(branch=branch)
        exists = subprocess.run(['git', '-C', str(self.repo), 'show-ref', '--verify', '--quiet',
                                 'refs/heads/' + branch]).returncode == 0
        git(self.repo, 'checkout', branch) if exists else git(self.repo, 'checkout', '-b', branch, 'main')

    def work(self):
        if self.item['state'] == 'intake':
            name, brief = self.call('brief', THINKING, BRIEF_TEMPLATE + '\n' +
                json.dumps({'ask': self.item['ask'], 'sources': self.sources(),
                            'approved_commands': self.commands}))
            required = {'task', 'why', 'context', 'done_when', 'proof_expected', 'non_goals', 'class', 'summary'}
            if not required <= brief.keys() or brief['done_when'] != self.commands:
                raise ValueError('Brief does not match the template or approved checks')
            brief['backend'] = name
            self.update(brief=brief)
            checker, check = self.call('brief-check', [n for n in THINKING if n != name], RUBRIC + '\n' +
                json.dumps({'brief': brief, 'sources': self.sources(), 'approved_commands': self.commands}))
            check['backend'] = checker
            self.update('brief-checker', brief_check=check)
            if check.get('passed') is not True:
                raise ValueError('Brief check rejected the brief')
            self.update(state='briefed')
        if self.item['state'] == 'briefed':
            if self.item['class'] == 'one-way' or self.item['brief'].get('class') == 'one-way':
                self.update(state='designing')
                used = {a['letter'] for i in self.board.list() for a in i['asks']}
                letter = next(c for c in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ' if c not in used)
                self.update(asks=[{'letter': letter, 'problem': 'Approve the proposed change',
                                  'options': ['Approve', 'Revise', 'Stop'], 'recommend': 2,
                                  'default_by': None}], state='awaiting-duy')
                return
            self.update(state='building')
        if self.item['state'] == 'awaiting-duy':
            choice = self.item['asks'][-1]['letter'] + '1' if self.item['asks'] else 'A1'
            if not any(a['author'] == 'duy' and a['text'].strip() == choice for a in self.item['answers']):
                return
            self.update(state='building')
        if self.item['state'] == 'building':
            sources = self.sources()
            _, built = self.call('build', BUILD, lambda:
                'Fix the supplied source for this checked brief. No tools or network. '
                'Return ONLY JSON {"files": {"existing_source.py": "complete new contents"}}. '
                'Do not change tests or verification. Read HANDOFF if supplied.\n' + json.dumps({
                    'item': self.board.get(self.item['id']), 'sources': self.sources(),
                    'handoff': (self.repo / 'HANDOFF.md').read_text() if (self.repo / 'HANDOFF.md').exists() else ''}))
            files = built.get('files', {})
            if not files or any(p not in sources or 'test' in p.lower() for p in files):
                raise ValueError('Build must update existing product Python sources only')
            self.tick()
            for path, content in files.items():
                (self.repo / path).write_text(content)
            git(self.repo, 'add', '--', *files)
            git(self.repo, 'commit', '-m', 'Fix missing profile defaults')
            git(self.repo, 'push', 'origin', self.item['branch'])
            self.update(state='verifying')
        if self.item['state'] == 'verifying':
            for command in self.commands:
                self.tick()
                result = subprocess.run(command, cwd=self.repo, text=True, capture_output=True,
                                        timeout=min(600, max(1, 14400-(self.clock()-self.item['ask']['at']))))
                self.audit.append({'event': 'verify', 'command': command,
                                   'code': result.returncode, 'output': result.stdout + result.stderr})
                if result.returncode:
                    raise RuntimeError('Approved verification failed')
            self.tick()
            self.update('verify-job', verified=True, state='done-checked')
