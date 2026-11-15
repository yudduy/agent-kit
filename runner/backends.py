import json
import os
import signal
import subprocess
import time
import re
from dataclasses import dataclass


def events(output):
    result = []
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            result.append(event)
    return result


def is_limit(backend, output):
    for event in events(output):
        if backend in {'claude', 'cursor'}:
            message = str(event.get('result', '')) + ' ' + str(event.get('error', ''))
            if event.get('is_error') is True and (event.get('api_error_status') == 429
                    or re.search(r'usage[ _-]+limit|(?:rate|weekly|monthly)[ _-]+limit|limit[ _-]+(?:reached|exceeded)', message, re.I)):
                return True
        elif event.get('type') in {'error', 'turn.failed'}:
            message = event.get('message', '') or event.get('error', {}).get('message', '')
            if 'usage limit' in message.lower():
                return True
    return False


def response(backend, output):
    for event in reversed(events(output)):
        if backend in {'claude', 'cursor'} and 'result' in event:
            return event['result']
        item = event.get('item', {})
        if item.get('type') == 'agent_message':
            return item['text']
    raise ValueError('Backend returned no answer')


def json_answer(text):
    text = text.strip()
    if text.startswith('```'):
        text = text.split('\n', 1)[1].rsplit('```', 1)[0]
    start = text.index('{')
    answer, _ = json.JSONDecoder().raw_decode(text[start:])
    return answer


@dataclass
class Result:
    output: str
    code: int = 0
    turns: int = 1


class Backend:
    def __init__(self, name):
        self.name = name

    def run(self, prompt, repo, timeout, tick, *, build=False):
        if self.name == 'codex':
            command = ['codex-pool', '--for', 'duy', 'exec', '--json',
                       '--skip-git-repo-check', '--sandbox', 'read-only',
                       '-c', 'model_reasoning_effort="low"',
                       '-c', 'mcp_servers={}', prompt]
            probe = subprocess.run(['codex-pool', '--for', 'duy', '--dry-run', 'exec'],
                                   text=True, capture_output=True, timeout=60, check=True)
            plan = json.loads(probe.stdout)
            if not plan.get('reason', '').startswith('known allowance'):
                raise RuntimeError('No verified subscription allowance available')
        elif self.name == 'cursor':
            command = ['cursor-agent', '-p', '--trust', '--output-format', 'json']
            command += ['--force'] if build else ['--mode', 'ask']
            command.append(prompt)
        else:
            command = ['claude', '-p', '--output-format', 'json', '--tools', '',
                       '--setting-sources', '', '--strict-mcp-config',
                       '--mcp-config', '{"mcpServers":{}}',
                       '--settings', '{"disableAllHooks":true}', prompt]
        env = dict(os.environ)
        for key in ('ANTHROPIC_API_KEY', 'OPENAI_API_KEY', 'OPENROUTER_API_KEY',
                    'ANTHROPIC_BASE_URL', 'CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_USE_VERTEX',
                    'CURSOR_API_KEY', 'CURSOR_API_ENDPOINT'):
            env.pop(key, None)
        env['AGENT_CLI_CREDENTIAL_STORE'] = 'file'
        deadline = time.monotonic() + timeout
        with subprocess.Popen(command, cwd=repo, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, start_new_session=True) as process:
            try:
                while True:
                    try:
                        output, error = process.communicate(timeout=min(20, max(.1, deadline-time.monotonic())))
                        break
                    except subprocess.TimeoutExpired:
                        tick()
                        if time.monotonic() >= deadline:
                            raise TimeoutError('Backend exceeded its time budget')
            except BaseException:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.communicate()
                raise
        turns = sum(e.get('type') == 'turn.completed' for e in events(output))
        turns = max([turns, 1] + [e.get('num_turns', 1) for e in events(output)])
        return Result(output, process.returncode, turns)
