from pathlib import Path
import hashlib
import tempfile
import unittest
from unittest.mock import patch

from memu_cleaner import updates


class Response:
    def __init__(self, data, headers=None):
        self.data = data
        self.headers = headers or {}
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self, size=-1):
        if size < 0:
            value, self.data = self.data, b''
            return value
        value, self.data = self.data[:size], self.data[size:]
        return value


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.binary = b'MEmuCleaner test binary' * 100
        self.digest = hashlib.sha256(self.binary).hexdigest()

    def test_download_replaces_after_checksum_and_reports_progress(self):
        progress = []
        response = Response(self.binary, {'Content-Length': str(len(self.binary))})
        with tempfile.TemporaryDirectory() as directory, patch('memu_cleaner.updates.urlopen', return_value=response):
            target = Path(directory) / 'MEmuCleaner.exe'
            result = updates.download('https://example.invalid/MEmuCleaner.exe', target,
                                     expected_sha256=self.digest,
                                     progress=lambda received, total: progress.append((received, total)))
            self.assertEqual(target.read_bytes(), self.binary)
            self.assertEqual(result['sha256'], self.digest)
            self.assertEqual(progress[-1], (len(self.binary), len(self.binary)))

    def test_bad_checksum_keeps_existing_program(self):
        response = Response(self.binary, {'Content-Length': str(len(self.binary))})
        with tempfile.TemporaryDirectory() as directory, patch('memu_cleaner.updates.urlopen', return_value=response):
            target = Path(directory) / 'MEmuCleaner.exe'
            target.write_bytes(b'keep this')
            with self.assertRaises(ValueError):
                updates.download('https://example.invalid/MEmuCleaner.exe', target, expected_sha256='0' * 64)
            self.assertEqual(target.read_bytes(), b'keep this')
            self.assertFalse(list(Path(directory).glob('*.download')))

    def test_missing_destination_is_rejected(self):
        with self.assertRaises(ValueError):
            updates.download()


if __name__ == '__main__':
    unittest.main(verbosity=2)
