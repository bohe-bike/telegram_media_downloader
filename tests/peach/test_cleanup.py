import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[2])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from module.peach.cleanup import Cleanup, GRACE, RETENTION, duplicate_files
from module.peach.transfer import ScanProgress


class CleanupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.library = self.base / 'library'
        self.inbox = self.base / 'sources' / 'inbox'
        self.library.mkdir()
        self.inbox.mkdir(parents=True)
        self.config = self.base / 'config.toml'
        self.config.write_text(r"""[media.storage_roots.demo]
root = 'R:\peach\local\demo'
location = 'local'
mount = '/media/other/inbox'
""", encoding='utf-8')
        self.db = sqlite3.connect(self.base / 'ledger.db')
        self.addCleanup(self.db.close)
        self.db.executescript('''
            PRAGMA journal_mode=WAL;
            CREATE TABLE asset (id INTEGER PRIMARY KEY, location, medium, path, size, mtime, feedback, feedback_at, disposal);
            CREATE TABLE asset_preference (asset_id, liked);
        ''')
        self.service = Cleanup({'/media/other': self.inbox.parent, '/media/PeachVault': self.library},
                               self.base / 'ledger.db', self.config, self.base / 'cleanup.db')
        self.now = time.time()
        self.service.enable_sync(self.now - 600)
        self.progress = ScanProgress()

    def duplicates(self):
        return duplicate_files([self.library, self.inbox], self.progress, self.inbox.parent)

    def dislike(self, name, age=200):
        path = self.inbox / name
        path.write_bytes(b'movie')
        stamp = self.now - 1000
        os.utime(path, (stamp, stamp))
        with self.db:
            self.db.execute("INSERT INTO asset VALUES(NULL,'local','video',?,5,?,'dislike',?,NULL)",
                            ('R:\\peach\\local\\demo\\' + name, date.fromtimestamp(stamp).isoformat(), self.now - age))
        return path

    def auto(self):
        return self.service.dislikes(self.progress, time.time(), automatic=True)[0]

    def test_duplicates_require_full_match_and_keep_library(self):
        data = bytes(2 * 1024 * 1024)
        keeper = self.library / 'original.mp4'
        keeper.write_bytes(data + b'a')
        for name in ('a.mp4', 'b.mkv'):
            (self.inbox / name).write_bytes(data + b'a')
        (self.inbox / 'different.mp4').write_bytes(data + b'b')
        (self.inbox / 'a-poster.jpg').write_bytes(b'pic')
        (self.inbox / 'photo.jpg').write_bytes(b'pic')
        (self.inbox / 'empty.mp4').touch()
        (self.inbox / 'empty2.mp4').touch()
        items = self.duplicates()
        self.assertEqual([i.keeper for i in items], [keeper, keeper])
        preview = self.service.process(items, self.progress, execute=False)
        with self.assertRaises(ValueError):
            self.service.process(items, self.progress, execute=True)
        result = self.service.process(self.duplicates(), self.progress, execute=True, preview_id=preview['preview_id'])
        self.assertEqual(result['removed'], 2)
        self.assertEqual(keeper.read_bytes(), data + b'a')
        self.assertEqual(self.duplicates(), [])
        self.assertEqual(len(self.service.trash()), 2)
        self.service.purge(time.time() + RETENTION - 30)
        self.assertEqual(len(self.service.trash()), 2)
        self.service.purge(time.time() + RETENTION + 30)
        self.assertFalse(self.service.trash())
        self.assertFalse(list((self.inbox.parent / '.peach-tidy-trash').iterdir()))

    def test_missing_keeper_blocks_removal(self):
        keeper = self.library / 'original.jpg'
        other = self.inbox / 'copy.jpg'
        keeper.write_bytes(b'pic')
        other.write_bytes(b'pic')
        items = self.duplicates()
        key = self.service.process(items, self.progress, execute=False)['preview_id']
        keeper.unlink()
        result = self.service.process(items, self.progress, execute=True, preview_id=key)
        self.assertEqual(result['failed'], 1)
        self.assertTrue(other.exists())

    def test_feedback_guards_and_cancel(self):
        self.dislike('recent.mp4', GRACE - 60)
        self.dislike('historical.mp4', 800)
        self.dislike('liked.mp4')
        self.dislike('changed.mp4').write_bytes(b'changed')
        self.dislike('junk.mp4')
        self.dislike('unsafe.mp4')
        with self.db:
            self.db.execute('INSERT INTO asset_preference VALUES (3,1)')
            self.db.execute("UPDATE asset SET disposal='trash' WHERE id=5")
            self.db.execute("UPDATE asset SET path=replace(path,'unsafe','..\\unsafe') WHERE id=6")
        self.assertEqual(self.auto(), [])
        self.assertEqual(len(self.service.dislikes(self.progress, time.time())[0]), 1)
        current = self.dislike('cancel.mp4')
        items = self.auto()
        self.assertEqual(len(items), 1)
        with self.db:
            self.db.execute('UPDATE asset SET feedback=NULL')
        with self.assertRaises(ValueError):
            self.service.process(items, self.progress, execute=True, automatic=True)
        self.assertTrue(current.exists())

    def test_dislike_restore_and_no_repeated_removal(self):
        movie = self.dislike('test.mp4')
        result = self.service.process(self.auto(), self.progress, execute=True, automatic=True)
        self.assertEqual(result['removed'], 1)
        self.assertFalse(movie.exists())
        token = self.service.trash()[0]['id']
        movie.write_bytes(b'other')
        with self.assertRaises(FileExistsError):
            self.service.restore(token)
        self.assertEqual(movie.read_bytes(), b'other')
        movie.unlink()
        self.service.restore(token)
        self.assertEqual(movie.read_bytes(), b'movie')
        self.assertFalse(self.auto())
        with self.db:
            self.db.execute('UPDATE asset SET feedback_at=feedback_at+10')
        self.assertEqual(len(self.auto()), 1)


if __name__ == '__main__':
    unittest.main()
