"""Stock discovery must preserve MD5 selection while reading each unchanged file once."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from .run import locate, run_case


class StockLookupTests(unittest.TestCase):
    def test_cached_and_uncached_results_and_read_counts(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            files = [root/'a.dat', root/'nested/b.dat', root/'z.dat']
            for index, path in enumerate(files):
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(bytes([index])*32)
            identities = [{'container_md5': hashlib.md5(p.read_bytes()).hexdigest()}
                          for p in files]
            identities.append({'container_md5': '0'*32})
            cache = {}
            read = Path.read_bytes
            reads = []
            with patch.object(Path, 'read_bytes', lambda p: (reads.append(p), read(p))[1]):
                for _ in range(3):
                    self.assertEqual([locate(i, root, cache) for i in identities],
                                     [*files, None])
            self.assertCountEqual(reads, files)
            self.assertEqual([locate(i, root) for i in identities], [*files, None])

    def test_size_mtime_path_and_new_files_invalidate(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            a, b = root/'a.dat', root/'b.dat'
            a.write_bytes(b'old')
            old = {'container_md5': hashlib.md5(b'old').hexdigest()}
            new = {'container_md5': hashlib.md5(b'new').hexdigest()}
            cache = {}
            self.assertEqual(locate(old, root, cache), a)
            before = a.stat()
            a.write_bytes(b'new')
            os.utime(a, ns=(before.st_atime_ns, before.st_mtime_ns+1_000_000))
            self.assertIsNone(locate(old, root, cache))
            self.assertEqual(locate(new, root, cache), a)
            a.write_bytes(b'longer')
            os.utime(a, ns=(before.st_atime_ns, before.st_mtime_ns+1_000_000))
            self.assertIsNone(locate(new, root, cache))
            b.write_bytes(b'old')
            self.assertEqual(locate(old, root, cache), b)

    def test_duplicate_selection_and_clean_skip(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            identity = dict(model='TEST', version='1', container_md5=hashlib.md5(b'x').hexdigest())
            for name in ('b.dat', 'a.dat'):
                (root/name).write_bytes(b'x')
            self.assertEqual(locate(identity, root, {}), root/'a.dat')
            missing = dict(identity, container_md5='0'*32)
            case = dict(action='identity', input={'stock': missing}, expected={})
            self.assertEqual(run_case(case, root), run_case(case, root, {}))
            self.assertEqual(run_case(case, root, {})[0], 'SKIP')


if __name__ == '__main__':
    unittest.main()
