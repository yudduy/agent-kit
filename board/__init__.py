from __future__ import annotations

import copy
import fcntl
import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol


class Board(Protocol):
    def create(self, text, author, kind='mechanical', actor='front-door', now=None) -> dict: ...
    def list(self) -> list[dict]: ...
    def get(self, id) -> dict: ...
    def update(self, id, actor, changes, holder=None, generation=None, now=None) -> dict: ...
    def claim(self, id, holder, now=None) -> dict | None: ...


def authorized(item):
    choices = {ask['letter'].lower() + '1' for ask in item['asks']} or {'a1'}
    return any(answer.get('author') == 'duy' and answer.get('text', '').strip().lower()
               in choices | {'yes', 'approve', 'approved'} for answer in item['answers'])


WRITERS = {'ask': {'front-door'}, 'class': {'front-door'},
           **{field: {'runner'} for field in ('brief', 'backend', 'branch', 'heartbeat', 'attempts', 'asks')},
           'brief_check': {'brief-checker'}, 'verified': {'verify-job'}, 'pr': {'worker'},
           'answers': {'front-door', 'duy'}, 'state': {'runner', 'verify-job'}}
CLAIMABLE = {'intake', 'briefed', 'building', 'verifying', 'designing', 'awaiting-duy', 'unknown'}
FENCED = {'runner', 'brief-checker', 'verify-job'}


def stamp(now):
    return time.time() if now is None else now


class LocalBoard:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _lock(self):
        with (self.directory / '.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _ids(self):
        return [path.stem for path in self.directory.glob('*.json')]

    def _read(self, id):
        if not isinstance(id, str) or not id or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for c in id):
            raise ValueError('Invalid item ID')
        with (self.directory / f'{id}.json').open() as source:
            return json.load(source)

    def _write(self, item, events):
        path = self.directory / f"{item['id']}.json"
        temporary = path.with_suffix('.tmp')
        with temporary.open('w') as output:
            json.dump(item, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        with (self.directory / 'events.jsonl').open('a') as output:
            for event in events:
                output.write(json.dumps({'id': item['id'], **event}) + '\n')
            output.flush()
            os.fsync(output.fileno())

    def create(self, text, author, kind='mechanical', actor='front-door', now=None):
        if actor != 'front-door':
            raise PermissionError('Only the front door creates items')
        at = stamp(now)
        item = dict(version=1, id=uuid.uuid4().hex, ask=dict(text=text, author=author, at=at),
                    state='intake', brief=None, brief_check=None, backend=None, branch=None,
                    lease=dict(holder=None, until=0, generation=0), heartbeat=None, attempts=0,
                    pr=None, verified=False, answers=[], asks=[], events=[])
        item['class'] = kind
        event = dict(who=actor, field='create', old=None, new=copy.deepcopy(item), at=at)
        item['events'].append(event)
        with self._lock():
            self._write(item, [event])
        return copy.deepcopy(item)

    def list(self):
        with self._lock():
            return [self._read(id) for id in sorted(self._ids())]

    def get(self, id):
        with self._lock():
            return self._read(id)

    def claim(self, id, holder, now=None):
        at = stamp(now)
        if not isinstance(holder, str) or not holder:
            raise ValueError('A claim needs a holder')
        with self._lock():
            item = self._read(id)
            if (item['ask']['author'] != 'duy' or item['state'] not in CLAIMABLE
                    or item['lease']['until'] > at):
                return None
            old = item['lease']
            if old['holder'] == holder:
                return None
            item['lease'] = dict(holder=holder, until=at + 900, generation=old['generation'] + 1)
            event = dict(who='runner', field='lease', old=old, new=item['lease'], at=at)
            item['events'].append(event)
            self._write(item, [event])
            return copy.deepcopy(item)

    def _validate(self, item, actor, changes, holder, generation, at):
        if not isinstance(changes, dict):
            raise ValueError('Changes must be an object')
        for field in changes:
            if actor not in WRITERS.get(field, set()):
                raise PermissionError(f'{actor} cannot write {field}')
        if actor in FENCED:
            lease = item['lease']
            if (not holder or lease['holder'] != holder or lease['generation'] != generation
                    or at >= lease['until']):
                raise PermissionError('Expired or stale lease')
        result = copy.deepcopy(item)
        for field, value in changes.items():
            if field in {'answers', 'asks'}:
                if not isinstance(value, list):
                    raise ValueError(f'{field} must be a list')
                if field == 'answers':
                    value = [dict(answer, author=actor, at=at) for answer in value]
                result[field].extend(copy.deepcopy(value))
            else:
                result[field] = copy.deepcopy(value)
        if 'ask' in changes and (not isinstance(result['ask'], dict)
                                   or not {'text', 'author', 'at'} <= result['ask'].keys()):
            raise ValueError('Ask needs text, author, and at')
        if 'brief' in changes and (not isinstance(result['brief'], dict)
                                    or not isinstance(result['brief'].get('backend'), str)):
            raise ValueError('Brief needs its backend')
        if 'class' in changes and not isinstance(result['class'], str):
            raise ValueError('Class must be text')
        if 'attempts' in changes and (type(result['attempts']) is not int or result['attempts'] < 0):
            raise ValueError('Attempts must be a nonnegative integer')
        if 'brief_check' in changes:
            check = result['brief_check']
            if not isinstance(check, dict) or type(check.get('passed')) is not bool or not isinstance(check.get('backend'), str):
                raise ValueError('Brief check needs passed and backend')
        if 'verified' in changes and type(result['verified']) is not bool:
            raise ValueError('Verified must be boolean')
        if 'state' in changes:
            self._transition(item, result, actor)
        if 'heartbeat' in changes:
            result['heartbeat'] = at
            result['lease']['until'] = at + 900
        return result

    def _transition(self, before, after, actor):
        old, new = before['state'], after['state']
        brief = after['brief'] or {}
        check = after['brief_check'] or {}
        checked = (isinstance(brief, dict) and bool(brief.get('backend'))
                   and check.get('passed') is True and bool(check.get('backend'))
                   and brief['backend'] != check['backend'])
        one_way = brief.get('one_way', False) or brief.get('class') == 'one-way' or after['class'] == 'one-way'
        if actor == 'verify-job':
            valid = old == 'verifying' and new == 'done-checked' and after['verified'] is True
        else:
            valid = ((new in {'blocked', 'unknown'} and old in CLAIMABLE)
                     or (old in {'intake', 'unknown'} and new == 'briefed' and checked)
                     or (old == 'briefed' and new == 'designing' and one_way and checked)
                     or (old == 'designing' and new == 'awaiting-duy')
                     or (old == 'awaiting-duy' and new == 'building' and authorized(after) and checked)
                     or (old in {'briefed', 'unknown'} and new == 'building' and checked
                         and (not one_way or (old == 'unknown' and authorized(after))))
                     or (old in {'building', 'unknown'} and new == 'verifying' and checked
                         and (not one_way or authorized(after))))
        if not valid:
            raise ValueError(f'Invalid transition from {old} to {new}')

    def update(self, id, actor, changes, holder=None, generation=None, now=None):
        at = stamp(now)
        with self._lock():
            item = self._read(id)
            try:
                result = self._validate(item, actor, changes, holder, generation, at)
            except (PermissionError, ValueError, TypeError) as error:
                event = dict(who=actor, field='update', old=None, new=copy.deepcopy(changes), at=at, rejected=True)
                item['events'].append(event)
                self._write(item, [event])
                if isinstance(error, TypeError):
                    raise ValueError(str(error)) from error
                raise
            events = [dict(who=actor, field=field, old=item[field], new=result[field], at=at)
                      for field in changes]
            if result['lease'] != item['lease']:
                events.append(dict(who=actor, field='lease', old=item['lease'], new=result['lease'], at=at))
            result['events'].extend(events)
            self._write(result, events)
            return copy.deepcopy(result)


class GitHubIssuesBoard(LocalBoard):
    """Fixture-only transport; callers supply trusted login-to-actor mappings."""
    MARKER = '<!-- agent-board:v1 -->'
    CHANGE = '<!-- agent-board:change:v1 -->'

    def __init__(self, fixtures, identities=None):
        self.fixtures = fixtures
        self.identities = identities or {}
        self._mutex = threading.RLock()
        self._items = {}
        self._issues = {}
        for issue in list(fixtures['issues']):
            if not issue['body'].startswith(self.MARKER):
                continue
            snapshot = json.loads(issue['body'][len(self.MARKER):])
            item = snapshot.get('item', snapshot)
            self._items[item['id']] = copy.deepcopy(item)
            self._issues[item['id']] = issue
            pending = list(issue.get('comments', []))[snapshot.get('applied_comments', 0):]
            for comment in pending:
                if not comment['body'].startswith(self.CHANGE):
                    continue
                data = json.loads(comment['body'][len(self.CHANGE):])
                actor = self.identities.get(comment['user']['login'], 'untrusted')
                try:
                    self.update(item['id'], actor, data['changes'], holder=data.get('holder'),
                                generation=data.get('generation'), now=data.get('at'))
                except (PermissionError, ValueError):
                    pass

    @contextmanager
    def _lock(self):
        with self._mutex:
            yield

    def _ids(self):
        return self._items.keys()

    def _read(self, id):
        return copy.deepcopy(self._items[id])

    def _write(self, item, events):
        self._items[item['id']] = copy.deepcopy(item)
        if item['id'] not in self._issues:
            issue = dict(number=len(self.fixtures['issues']) + 1, body='', labels=[], comments=[])
            self.fixtures['issues'].append(issue)
            self._issues[item['id']] = issue
        issue = self._issues[item['id']]
        for event in events:
            login = next((login for login, actor in self.identities.items() if actor == event['who']), 'untrusted')
            issue.setdefault('comments', []).append(dict(user={'login': login}, body=self.CHANGE + json.dumps(event)))
        issue['labels'] = [{'name': f"state:{item['state']}"}, {'name': f"class:{item['class']}"}]
        issue['body'] = self.MARKER + json.dumps(dict(item=item, applied_comments=len(issue['comments'])))
