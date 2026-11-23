#!/usr/bin/env python3
"""Private handoff from the secretary MCP to the Twitter import service."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import uuid

ROOT = Path('/var/lib/secretary-karakeep/twitter-import')
REQUEST = 'mcp-request.json'
STATUS = 'mcp-status.json'
LIMIT = 64 * 1024 * 1024


def save(name, value):
    fd, path = tempfile.mkstemp(dir=ROOT)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, ensure_ascii=False)
        os.replace(path, ROOT / name)
    finally:
        Path(path).unlink(missing_ok=True)


def status():
    path = ROOT / STATUS
    result = json.loads(path.read_text()) if path.exists() else {'state': 'idle'}
    if (ROOT / REQUEST).exists() and result['state'] != 'running':
        request = json.loads((ROOT / REQUEST).read_text())
        if request['id'] != result.get('id'):
            return {'id': request['id'], 'mode': request['mode'], 'state': 'queued'}
    return result


def submit(source):
    if (ROOT / REQUEST).exists():
        raise ValueError('An import request is already pending or running')
    raw = source.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError('Import request exceeds 64 MiB')
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError('Invalid import JSON') from None
    if not isinstance(value, dict) or value.get('mode') not in ('dry-run', 'apply'):
        raise ValueError('Specify dry-run or apply')
    if set(value) == {'mode'}:
        if not all((ROOT / 'input' / name).is_file() for name in ('twitter.json', 'media-urls.txt')):
            raise ValueError('Private import inputs are missing')
    elif (set(value) != {'mode', 'tweets', 'media'} or not isinstance(value['tweets'], list)
          or not isinstance(value['media'], str)):
        raise ValueError('Expected a tweets JSON array and media URL text')
    value['id'] = uuid.uuid4().hex
    save(REQUEST, value)
    return {'id': value['id'], 'mode': value['mode'], 'state': 'queued'}


def run():
    with (ROOT / 'mcp-request.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = ROOT / REQUEST
        if not path.exists():
            return
        request = json.loads(path.read_text())
        result = {'id': request['id'], 'mode': request['mode'], 'state': 'running'}
        previous = status()
        if previous.get('id') == result['id'] and previous['state'] not in ('queued', 'running'):
            path.unlink()
            return
        save(STATUS, result)
    try:
        spec = importlib.util.spec_from_file_location('twitter_import', Path(__file__).with_name('twitter-import.py'))
        importer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(importer)
        with tempfile.TemporaryDirectory(prefix='mcp-input-', dir=ROOT) as directory:
            input_dir = None
            if 'tweets' in request:
                input_dir = Path(directory)
                (input_dir / 'twitter.json').write_text(json.dumps(request['tweets'], ensure_ascii=False), encoding='utf-8')
                (input_dir / 'media-urls.txt').write_text(request['media'], encoding='utf-8')
            summary = importer.main(input_dir, dry_run=request['mode'] == 'dry-run', wait=True)
        result.update(state='completed', summary=summary)
    except Exception as error:
        result.update(state='review_required' if type(error).__name__ == 'Ambiguous' else 'failed',
                      error=type(error).__name__)
        print('Twitter import request failed:', type(error).__name__, file=sys.stderr)
    with (ROOT / 'mcp-request.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        save(STATUS, result)
        path.unlink()


if __name__ == '__main__':
    os.umask(0o077)
    try:
        if sys.argv[1:] == ['run']:
            run()
        else:
            with (ROOT / 'mcp-request.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if sys.argv[1:] == ['submit']:
                    print(json.dumps(submit(sys.stdin.buffer)))
                elif sys.argv[1:] == ['status']:
                    print(json.dumps(status()))
                else:
                    sys.exit(2)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
