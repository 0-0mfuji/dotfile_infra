import importlib.util
import io
import json
import re
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from pathlib import Path

common = types.ModuleType('common')
common.extract_karakeep_tweet_ids = lambda bs: {m.group(1) for b in bs if (m := re.search(r'/status/(\d+)', (b.get('content') or {}).get('url', '')))}
common.extract_karakeep_urls = lambda bs: {b['content']['url'] for b in bs if (b.get('content') or {}).get('url')}
common.extract_uploaded_filenames_from_export = lambda bs: {b['note'].split()[0][9:] for b in bs if (b.get('note') or '').startswith('filename:')}
spec = importlib.util.spec_from_file_location('twitter_import', Path(__file__).parents[1] / 'files/twitter-import.py')
m = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {'common': common, 'register_tweets': types.ModuleType('register_tweets')}):
    spec.loader.exec_module(m)

class TwitterImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ledger = m.Ledger(Path(self.temp.name) / 'receipts.db')
    def test_preview_reports_counts_without_writing_receipts_or_bookmarks(self):
        root = Path(self.temp.name)
        inputs = root / 'input'
        inputs.mkdir()
        config = root / 'config.json'
        config.write_text('{}')
        (inputs / 'twitter.json').write_text('[{}]')
        (inputs / 'media-urls.txt').touch()
        with patch.object(m, 'ROOT', root), patch.object(m, 'CONFIG', config), \
                patch.object(m, 'Client') as client, \
                patch.object(m.common, 'parse_media_urls_txt', return_value=[], create=True), \
                patch.object(m.register_tweets, 'collect_items_to_register', return_value=[{}], create=True), \
                patch.object(m, 'create_link') as create_link:
            client.return_value.snapshot.return_value = []
            summary = m.main(dry_run=True)
        self.assertEqual(summary['candidate_links'], 1)
        create_link.assert_not_called()
        self.assertFalse((root / 'receipts.sqlite3').exists())

    def test_tweet_id_prevents_duplicate_across_url_forms(self):
        item = {'url': 'https://x.com/a/status/123', 'key': '123'}
        self.assertFalse(m.create_link(None, self.ledger, item, {'123'}, set()))
    def test_ambiguous_create_never_retries(self):
        item = {'url': 'https://x.com/a/status/123', 'key': '123'}
        self.ledger.put('link:123', 'creating', {})
        with self.assertRaises(m.Ambiguous): m.create_link(None, self.ledger, item, set(), set())
    def test_media_intent_and_existing_markers(self):
        entry = {'filename':'u_123456789012345_photo_1_20250101.jpg', 'ext':'jpg', 'media_type':'photo'}
        self.ledger.put('media:' + entry['filename'], 'creating', {})
        with self.assertRaises(m.Ambiguous):
            m.create_media(None, self.ledger, entry, set(), {}, set(), Path(self.temp.name))
        self.assertFalse(m.create_media(None, self.ledger, entry, set(), {entry['filename']: ['id']}, set(), Path(self.temp.name)))
        self.assertEqual(self.ledger.get('media:' + entry['filename'])[0], 'done')
    def test_snapshot_indexes_notes_and_media(self):
        data = [{'id':'a','note':'filename:foo.jpg tweet_id:123', 'content':{'type':'asset','fileName':'foo.jpg'}},
                {'id':'b','content':{'type':'link','url':'https://x.com/a/status/123'}, 'assets':[{'fileName':'video.mp4'}]}]
        ids, urls, files, markers = m.snapshot_index(data)
        self.assertEqual(ids, {'123'}); self.assertIn('foo.jpg', files)
        self.assertEqual(markers['foo.jpg'], ['a'])
        self.assertIn('video.mp4', files)
    def test_existing_duplicate_markers_are_skipped(self):
        entry = {'filename': 'same.jpg', 'ext': 'jpg', 'media_type': 'photo'}
        self.assertFalse(m.create_media(None, self.ledger, entry, set(), {'same.jpg': ['a', 'b']}, set(), Path(self.temp.name)))
        self.assertEqual(self.ledger.get('media:same.jpg')[0], 'done')
    def test_retry_reuses_recorded_asset(self):
        entry = {'filename': 'same.jpg', 'ext': 'jpg', 'tweet_id': '123', 'media_type': 'photo'}
        self.ledger.put('media:same.jpg', 'retry', {'asset_id': 'asset', '_retry_state': 'asset', '_attempts': 1})
        client = types.SimpleNamespace(request=lambda *args: {'id': 'bookmark'})
        self.assertTrue(m.create_media(client, self.ledger, entry, set(), {}, set(), Path(self.temp.name)))
        self.assertEqual(self.ledger.get('media:same.jpg')[1]['asset_id'], 'asset')
    def test_video_is_never_uploaded(self):
        for entry in ({'filename':'v.mp4', 'ext':'mp4', 'media_type':'video'},
                      {'filename':'v.jpg', 'ext':'jpg', 'media_type':'video'},
                      {'filename':'v.mp4', 'ext':'mp4', 'media_type':'photo'},
                      {'filename':'v.gif', 'ext':'gif', 'media_type':'animated_gif'}):
            self.assertFalse(m.create_media(None, self.ledger, entry, set(), {}, set(), Path(self.temp.name)))
            self.assertEqual(self.ledger.get('media:' + entry['filename'])[0], None)
        disguised = {'filename':'x.jpg', 'ext':'jpg', 'media_type':'photo', 'url':'https://video.twimg.com/x'}
        with self.assertRaises(ValueError):
            m.create_media(None, self.ledger, disguised, set(), {}, set(), Path(self.temp.name))


class TwitterRequestTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        spec = importlib.util.spec_from_file_location('twitter_request', Path(__file__).parents[1] / 'files/twitter-import-request.py')
        self.broker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.broker)
        self.broker.ROOT = self.root

    def test_queue_and_complete_preview_with_private_copy(self):
        tweets = [{'example': 'private'}]
        body = json.dumps({'mode': 'dry-run', 'tweets': tweets, 'media': ''}).encode()
        queued = self.broker.submit(io.BytesIO(body))
        self.assertEqual(self.broker.status(), queued)
        with self.assertRaisesRegex(ValueError, 'already pending'):
            self.broker.submit(io.BytesIO(body))

        def main(input_dir, *, dry_run, wait):
            self.assertTrue(dry_run)
            self.assertTrue(wait)
            self.assertEqual(json.loads((input_dir / 'twitter.json').read_text()), tweets)
            self.assertEqual((input_dir / 'media-urls.txt').read_text(), '')
            self.assertEqual(self.broker.status()['state'], 'running')
            return {'candidate_links': 1}

        with patch.object(self.broker.importlib.util, 'module_from_spec', return_value=types.SimpleNamespace(main=main)), \
                patch.object(self.broker.importlib.util, 'spec_from_file_location',
                             return_value=types.SimpleNamespace(loader=types.SimpleNamespace(exec_module=lambda _: None))):
            self.broker.run()
        self.assertEqual(self.broker.status(), dict(queued, state='completed', summary={'candidate_links': 1}))
        self.assertFalse((self.root / self.broker.REQUEST).exists())
        self.assertNotIn('private', json.dumps(self.broker.status()))

    def test_existing_private_inputs_required(self):
        body = b'{"mode":"apply"}'
        with self.assertRaisesRegex(ValueError, 'inputs are missing'):
            self.broker.submit(io.BytesIO(body))
        folder = self.root / 'input'
        folder.mkdir()
        (folder / 'twitter.json').write_text('[]')
        (folder / 'media-urls.txt').touch()
        self.assertEqual(self.broker.submit(io.BytesIO(body))['mode'], 'apply')
        self.assertEqual((folder / 'twitter.json').read_text(), '[]')

if __name__ == '__main__': unittest.main()
