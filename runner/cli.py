import argparse
import json
from pathlib import Path

from board import LocalBoard
from digest import render
from runner.core import Runner


def main():
    parser = argparse.ArgumentParser(description='Local agent board trial')
    parser.add_argument('--board', required=True, type=Path)
    sub = parser.add_subparsers(dest='action', required=True)
    ask = sub.add_parser('ask')
    ask.add_argument('text')
    ask.add_argument('--author', required=True, choices=['duy'])
    ask.add_argument('--class', dest='kind', default='mechanical', choices=['mechanical', 'taste', 'one-way'])
    run = sub.add_parser('run')
    run.add_argument('--once', action='store_true', required=True)
    run.add_argument('--repo', required=True, type=Path)
    sub.add_parser('digest')
    args = parser.parse_args()
    board = LocalBoard(args.board)
    if args.action == 'ask':
        print(json.dumps(board.create(args.text, args.author, kind=args.kind)))
    elif args.action == 'run':
        item = Runner(board, args.repo).run_once()
        print(json.dumps(item))
        return 1 if item and item['state'] == 'blocked' else 0
    else:
        last = args.board / 'digest.txt'
        rendered = render(board.list(), previous=last.read_text() if last.exists() else None)
        if rendered:
            last.write_text(rendered)
            print(rendered)
    return 0
