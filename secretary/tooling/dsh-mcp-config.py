#!/usr/bin/env python3
"""Insert secretary MCP rows and migrate legacy patches without rewriting other YAML."""
from pathlib import Path
import re
import sys
import tempfile

import yaml


def configure(template, text):
    entries = yaml.safe_load(template)[0]['insert']
    managed = {row['id'] for row in entries}
    existing = yaml.load(text, Loader=yaml.BaseLoader)
    if existing is None:
        existing = []
    if not isinstance(existing, list) or any(not isinstance(block, dict) for block in existing):
        raise ValueError('Expected a list of Cordis patch entries')
    inserted = {row.get('id') for block in existing for row in block.get('insert', [])
                if isinstance(row, dict)}
    if not existing:
        text = re.sub(r'^[ 	]*\[\][ 	]*(?=#|$)', '', text, flags=re.M)

    # Transform only the old managed rows. The profile may contain YAML tags
    # such as !!js and user-specific settings that must stay byte-for-byte.
    positions = list(re.finditer(r'^-[ \t]+id:[ \t]*["\']?(secretary-mcp-(?:readonly|tools))["\']?[ \t]*(?:#[^\n]*)?$', text, re.M))
    for match in reversed(positions):
        name = match[1]
        end = re.search(r'^-(?=\s)', text[match.end():], re.M)
        stop = match.end() + end.start() if end else len(text)
        block = text[match.start():stop]
        lines = block.splitlines(keepends=True)
        if name in inserted:
            replacement = ''.join(line for line in lines if not line.strip() or line.lstrip().startswith('#'))
        else:
            replacement = '- insert:\n' + ''.join(
                '    ' + line if line.strip() and not line.lstrip().startswith('#') else line for line in lines
            )
            inserted.add(name)
        text = text[:match.start()] + replacement + text[stop:]
    missing = managed - inserted
    if missing:
        rows = [row for row in entries if row['id'] in missing]
        if text and not text.endswith('\n'):
            text += '\n'
        text += yaml.safe_dump([{'insert': rows}], sort_keys=False, indent=2)
    return text


def main():
    template, target = map(Path, sys.argv[1:])
    original = target.read_text() if target.exists() else ''
    updated = configure(template.read_text(), original)
    if updated != original:
        with tempfile.NamedTemporaryFile(mode='w', dir=target.parent, delete=False) as output:
            temporary = Path(output.name)
            try:
                output.write(updated)
                output.close()
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
