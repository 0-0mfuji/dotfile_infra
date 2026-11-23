import importlib.util
from pathlib import Path
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('dsh_mcp_config', ROOT / 'tooling/dsh-mcp-config.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
TEMPLATE = (ROOT / 'files/dsh-secretary.yml').read_text()


class DshMcpConfigTests(unittest.TestCase):
    def test_existing_patch_rows_become_insertions(self):
        before = '- id: sandbox\n  config:\n    cwd: !!js process.cwd()\n'
        after = '- id: agent-loop\n  config:\n    model: custom\n'
        legacy = '- id: secretary-mcp-tools\n  config:\n    toolCallTimeoutMs: 45000\n'
        result = module.configure(TEMPLATE, before + legacy + '# keep this comment\n' + after)
        self.assertIn(before, result)
        self.assertIn('# keep this comment\n' + after, result)
        parsed = yaml.load(result, Loader=yaml.BaseLoader)
        rows = {row['id']: row for block in parsed for row in block.get('insert', [])}
        self.assertEqual(set(rows), {'secretary-mcp-tools', 'secretary-mcp-readonly'})
        self.assertEqual(rows['secretary-mcp-tools']['config']['toolCallTimeoutMs'], '45000')
        self.assertEqual(module.configure(TEMPLATE, result), result)

    def test_clean_profile_seeds_both_clients_with_numeric_timeout(self):
        result = module.configure(TEMPLATE, '# settings\n[] # empty\n')
        rows = yaml.safe_load(result)[0]['insert']
        self.assertEqual([row['config']['serverName'] for row in rows], ['secretary', 'secretary_tools'])
        self.assertEqual(rows[1]['config']['toolCallTimeoutMs'], 120000)

    def test_duplicate_legacy_patch_is_removed_when_inserted_entry_exists(self):
        profile = TEMPLATE + '- id: secretary-mcp-tools\n  config:\n    transport: something\n'
        self.assertEqual(module.configure(TEMPLATE, profile), TEMPLATE)
