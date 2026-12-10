import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from unittest.mock import patch
import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from memu_cleaner.gui import MainWindow
from memu_cleaner.inventory import Instance


class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_scan_selection_defaults_and_results(self):
        records = [Instance('root', 'folder', 'config', uuid='a', name='MEmu',
                            display_name='测试实例', state='stopped', size=1024),
                   Instance('root', 'folder2', 'config2', uuid='b', name='MEmu_1',
                            display_name='运行中实例', state='running', size=2048)]
        with patch('memu_cleaner.gui.Manager'), patch('memu_cleaner.gui.scan', return_value=records):
            window = MainWindow()
            window.show()
            for _ in range(100):
                QTest.qWait(25)
                if window.records and not window.worker.isRunning():
                    break
            self.assertEqual(window.table.rowCount(), 2)
            self.assertFalse(window.cache_check.isChecked())
            self.assertTrue(window.keep_check.isChecked())
            self.assertEqual(window.selected(), [])
            window.select_all()
            self.assertEqual([r.uuid for r in window.selected()], ['a'])
            self.assertEqual(window.table.item(1, 0).checkState(), Qt.Unchecked)
            window.on_result('a', {'status': 'complete', 'backup_retained': True, 'potential_saving_bytes': 500})
            window.populate(records)
            self.assertIn('备份待释放', window.table.item(0, 6).text())
            self.assertEqual([r.uuid for r in window.selected()], ['a'])
            window.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
