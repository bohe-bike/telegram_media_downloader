import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = str(Path(__file__).resolve().parents[2])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from module.peach.maintenance import inspect_library, read_cache_report
from module.peach.transfer import ScanProgress


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.config = self.root / 'config.toml'
        self.config.write_text(r"""[media.storage_roots.local]
root = 'R:\local'
location = 'local'
mount = '/media/other/library'
""", encoding='utf-8')
        self.folder = self.root / 'library'
        self.folder.mkdir()
        self.db = self.root / 'ledger.db'
        conn = sqlite3.connect(self.db)
        self.addCleanup(conn.close)
        conn.executescript('''
            CREATE TABLE asset(id INTEGER PRIMARY KEY, path, disposal, play_count,
                               location DEFAULT 'local', rating, o_count, last_played);
            CREATE TABLE asset_preference(asset_id);
            CREATE TABLE watch_queue(asset_id);
            CREATE TABLE playlist_item(asset_id);
            CREATE TABLE asset_quality_goal(asset_id);
            CREATE TABLE activity_event(asset_id);
            CREATE TABLE asset_tag_preference(asset_id);
            INSERT INTO activity_event VALUES(4);
        ''')
        with conn:
            conn.executemany('INSERT INTO asset(path, disposal, play_count) VALUES(?, ?, ?)', [
                (r'R:\local\keep.mp4', None, 0),
                (r'R:\local\gone.mp4', None, 0),
                (r'R:\local\played.mp4', None, 1),
                (r'R:\local\album\event.mp4', None, 0),
                (r'R:\local\trash.mp4', 'trash', 1),
                (r'R:\local\orphan.mp4', 'vanished', 1),
                (r'R:\local\..\outside.mp4', None, 0),
                (r'R:\unknown\unmapped.mp4', None, 0),
            ])

    def inspect(self):
        return inspect_library(self.db, self.config, {'/media/other': self.root}, ScanProgress())

    def test_missing_and_personal_are_disjoint_and_read_only(self):
        media = self.folder / 'keep.mp4'
        media.write_bytes(b'example')
        original = self.db.read_bytes()
        report = self.inspect()
        self.assertEqual((report['missing'], report['personal'], report['vanished']), (2, 2, 1))
        self.assertEqual(report['unmapped'], 2)
        self.assertNotIn('gone.mp4', json.dumps(report))
        self.assertEqual(original, self.db.read_bytes())
        self.assertEqual(media.read_bytes(), b'example')

    def test_offline_root_and_root_replaced_during_check(self):
        with patch('module.peach.maintenance.root_identity', side_effect=[(1, 2), (1, 3)]):
            changed = self.inspect()
        self.folder.rmdir()
        for report in [changed, self.inspect()]:
            self.assertEqual(report['offline'], 1)
            self.assertEqual(report['unknown'], 5)
            self.assertEqual(report['missing'] + report['personal'], 0)

    @patch('module.peach.maintenance.HTTPConnection')
    def test_cache_only_queries_status_and_discards_applied_totals(self, transport):
        token = self.root / 'token'
        token.write_text('demo', encoding='utf-8')
        conn = transport.return_value
        response = conn.getresponse.return_value
        response.status = 200
        report = dict(status='complete', cache=dict(files=2, bytes=4096), scan_id='private')
        response.read.return_value = json.dumps(report).encode()
        result = read_cache_report('http://localhost:8900', str(token))
        self.assertEqual(result, dict(status='complete', files=2, bytes=4096))
        self.assertEqual(conn.request.call_args.args, ('POST', '/api/resource-sync/scan'))
        self.assertEqual(json.loads(conn.request.call_args.kwargs['body']),
                         {'background': True, 'status_only': True})
        report['applied'] = True
        response.read.return_value = json.dumps(report).encode()
        self.assertEqual(read_cache_report('http://localhost:8900', str(token)), {'status': 'applied'})
        response.status = 401
        self.assertEqual(read_cache_report('http://localhost:8900', str(token)), {'status': 'unavailable'})


if __name__ == '__main__':
    unittest.main()
