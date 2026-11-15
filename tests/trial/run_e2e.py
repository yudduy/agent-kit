#!/usr/bin/env python3
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from board import LocalBoard
from digest import render
from runner.backends import Backend, Result
from runner.core import Runner, git
from support import ASK, COMMANDS, ROOT, run, scratch

LOG = Path('/var/folders/j4/z21hf01d3r7441mpq3f0hsz00000gn/T/opencode/agent-kit-design/poc/trial/e2e-log.txt')


class RecordedBackend:
    def __init__(self, name, log):
        self.name, self.log = name, log
        self.real = Backend(name)
        self.forced = False
        self.calls = 0

    def run(self, prompt, repo, timeout, tick, *, build=False):
        if self.name == 'codex' and prompt.startswith('Fix the supplied') and not self.forced:
            self.forced = True
            self.log.append('FORCED first build: codex usage limit')
            return Result((Path(__file__).parent / 'fixtures/codex-limit.jsonl').read_text(), 1)
        self.calls += 1
        result = self.real.run(prompt, repo, timeout, tick, build=build)
        self.log.append(f'REAL {self.name}: {result.output}')
        return result


def main():
    log = ['=== New end-to-end attempt ===']
    LOG.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix='agent-board-e2e-') as directory:
            root = Path(directory)
            log.append('Temporary trial owner: run_e2e; cleanup: TemporaryDirectory; path: '+directory)
            repo, remote, before = scratch(root)
            log.append('BEFORE: '+before.stderr)
            location = root / 'board'
            created = run(str(ROOT / 'bin/agent-board'), '--board', str(location), 'ask', '--author', 'duy', ASK)
            item = json.loads(created.stdout)
            board = LocalBoard(location)
            backends = {n: RecordedBackend(n, log) for n in ('claude', 'codex', 'cursor')}
            runner = Runner(board, repo, backends)
            item = runner.run_once()
            log.append('AUDIT: '+json.dumps(runner.audit))
            assert item['state'] == 'done-checked', runner.audit
            assert item['verified'] and item['events'][-1]['who'] == 'verify-job'
            assert item['brief']['backend'] != item['brief_check']['backend']
            assert backends['codex'].forced
            calls = sum(b.calls for b in backends.values())
            assert calls == 4, calls
            assert backends['claude'].calls == 1
            assert any(e['event'] == 'limited' and e['backend'] == 'claude' for e in runner.audit)
            assert item['brief']['backend'] == 'codex'
            assert item['brief_check']['backend'] == 'cursor'
            forced = next(i for i,e in enumerate(runner.audit)
                          if e['event']=='call' and e['step']=='build' and e['backend']=='codex')
            push = next(i for i,e in enumerate(runner.audit) if i > forced
                        and e['event']=='handoff-pushed' and e['backend']=='codex')
            resume = next(i for i,e in enumerate(runner.audit) if e.get('step')=='build' and e.get('backend')=='cursor')
            assert push < resume
            handoff = runner.audit[push]['commit']
            checkpoint = git(remote, 'show', handoff+':HANDOFF.md')
            assert 'Last backend: codex' in checkpoint
            assert 'Done so far: building' in checkpoint
            assert 'Next step: build' in checkpoint
            run('git', '--git-dir='+str(remote), 'merge-base', '--is-ancestor', handoff, item['branch'])
            after = run(*COMMANDS[0], cwd=repo)
            log.append('AFTER: '+after.stderr)
            digest = render([item])
            assert '## Done (checked)' in digest, digest
            assert len(digest.splitlines()) <= 40
            assert not re.search(r'[/\\]|\b[0-9a-f]{7,40}\b', digest), digest
            assert render([item], previous=digest) == ''
            log.append('DIGEST:\n'+digest)
            audit = [json.loads(line) for line in (location/'events.jsonl').read_text().splitlines()]
            assert sum(e['who']=='front-door' and e['field']=='create' for e in audit) == 1
            assert item['answers'] == []
            forged = board.create('Approve a change', 'duy', kind='one-way')
            board.update(forged['id'], 'front-door', {'answers': [{'text': 'A1', 'author': 'duy', 'at': 0}]})
            from board import authorized
            assert not authorized(board.get(forged['id']))
            claims = [board.claim(forged['id'], 'replay') for _ in range(50)]
            assert sum(c is not None for c in claims) == 1
            summary = (f'PASS: done-checked; scratch tests 2/2; real calls {calls} '
                       f'(Claude real limit, Codex brief, Cursor check/build); forced Codex limit; '
                       f'handoff {handoff} pushed before Cursor; '
                       'one Duy ask; forged answer rejected; claims 1/50; digest within 40 lines.')
            log.append(summary)
        log.append('Scratch target, local bare remote and board removed.')
        print(summary)
        print(digest)
        print('Scratch resources removed. Log: '+str(LOG))
    finally:
        if 'backends' in locals():
            log.append('Attempted real calls: ' + str(sum(b.calls for b in backends.values())))
        if 'directory' in locals():
            log.append('Scratch resources removed: ' + str(not Path(directory).exists()))
        with LOG.open('a') as stream:
            stream.write('\n\n'.join(log)+'\n')


if __name__ == '__main__':
    main()
