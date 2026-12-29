import hashlib
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from memu_cleaner.service import export_batch_report, preflight
from memu_cleaner.updates import download, sha256


class HelperTests(unittest.TestCase):
    def test_export_batch_report(self):
        with tempfile.TemporaryDirectory() as folder:
            path = export_batch_report(Path(folder) / 'batch.json', [{'uuid': 'a', 'status': 'complete'}],
                                       operation='optimize', started_at='a', finished_at='b')
            self.assertIn('complete', path.read_text(encoding='utf-8'))

    def test_download_checksum_and_atomic_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'source.bin'; source.write_bytes(b'abc' * 100)
            destination = Path(folder) / 'target.bin'; destination.write_bytes(b'old')
            expected = sha256(source)
            class Response:
                headers = {'Content-Length': str(source.stat().st_size)}
                def __enter__(self): return self
                def __exit__(self, *args): return False
                def read(self, size): return source.read_bytes() if not hasattr(self, 'done') else b''
            with patch('memu_cleaner.updates.urlopen', return_value=Response()):
                Response.read = lambda self, size: (setattr(self, 'done', True) or source.read_bytes()) if not hasattr(self, 'done') else b''
                result = download('https://example.test/MEmuCleaner.exe', destination, expected_sha256=expected)
            self.assertEqual(result['sha256'], expected)
            self.assertEqual(destination.read_bytes(), source.read_bytes())

    def test_download_bad_checksum_does_not_replace(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'source.bin'; source.write_bytes(b'new')
            destination = Path(folder) / 'target.bin'; destination.write_bytes(b'old')
            class Response:
                headers = {'Content-Length': '3'}
                def __enter__(self): return self
                def __exit__(self, *args): return False
                done = False
                def read(self, size):
                    if self.done: return b''
                    self.done = True; return b'new'
            with patch('memu_cleaner.updates.urlopen', return_value=Response()):
                with self.assertRaises(ValueError):
                    download('https://example.test/MEmuCleaner.exe', destination, expected_sha256='0' * 64)
            self.assertEqual(destination.read_bytes(), b'old')
