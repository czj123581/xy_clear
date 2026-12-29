import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from unittest.mock import patch
import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from memu_cleaner.gui import MainWindow, Worker
from memu_cleaner.inventory import Instance
from memu_cleaner.safety import Cancelled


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

    def test_batch_metrics_timer_failures_stop_and_refresh(self):
        records = [Instance('root', 'folder' + name, 'config', uuid=name,
                            name=name, display_name=name, state='stopped', size=size * 1024 * 1024)
                   for size, name in enumerate(('a', 'b', 'c'), 1)]
        clock = {'now': 100}
        with patch('memu_cleaner.gui.QTimer.singleShot'), patch.object(Worker, 'start'), \
                patch('memu_cleaner.batch.monotonic', side_effect=lambda: clock['now']):
            window = MainWindow()
            window.populate(records)
            window.select_all()
            self.assertEqual(window.remaining_label.text(), '3 台')
            window.start('optimize')
            self.assertTrue(window.batch_timer.isActive())
            self.assertEqual(window.remaining_label.text(), '3 / 3 台')
            self.assertIn('完成首台后', window.eta_label.text())
            window.on_item_started('a', 100)
            window.on_progress('测试处理进度', 100)
            self.assertLess(window.progress.value(), 100)
            clock['now'] = 160
            window.on_item_finished('a', 'complete', 160)
            self.assertEqual(window.remaining_label.text(), '2 / 3 台')
            self.assertEqual(window.eta_label.text(), '约 00:05:00')
            window.on_item_started('b', 160)
            clock['now'] = 190
            QTest.qWait(1150)
            self.assertEqual(window.elapsed_label.text(), '00:01:30')
            self.assertEqual(window.eta_label.text(), '约 00:04:30')
            window.on_item_finished('b', 'failed', 190)
            self.assertEqual(window.remaining_label.text(), '2 / 3 台')
            window.on_item_started('c', 190)
            clock['now'] = 200
            window.stop()
            window.on_finished()
            self.assertFalse(window.batch_timer.isActive())
            self.assertEqual(window.eta_label.text(), '已停止')
            self.assertIn('失败 1 台', window.status.text())
            self.assertIn('未处理 1 台', window.status.text())
            self.assertEqual(window.elapsed_label.text(), '00:01:40')
            window.start('scan')
            window.on_finished()
            clock['now'] = 500
            window.update_batch_metrics()
            self.assertEqual(window.elapsed_label.text(), '00:01:40')
            self.assertEqual(window.remaining_label.text(), '2 / 3 台')
            self.assertIn('清理已停止', window.status.text())
            window.start('analyze')
            self.assertEqual(window.remaining_label.text(), '3 / 3 台')
            self.assertEqual(window.elapsed_label.text(), '00:00:00')
            for record in records:
                window.on_item_started(record.uuid, 500)
                window.on_item_finished(record.uuid, 'analyzed', 510)
            clock['now'] = 510
            window.on_finished()
            self.assertEqual(window.remaining_label.text(), '0 / 3 台')
            self.assertEqual(window.eta_label.text(), '已完成')
            self.assertEqual(window.progress.value(), 100)
            window.close()

    def test_worker_reports_each_attempt_and_cancelled_item_stays_pending(self):
        records = [Instance('root', name, 'config', uuid=name, name=name, display_name=name)
                   for name in ('a', 'b', 'c')]
        events = []
        with patch('memu_cleaner.gui.Manager'), patch('memu_cleaner.gui.Cleaner') as cleaner:
            cleaner.return_value.process.side_effect = [
                {'status': 'complete'}, ValueError('test failure'), Cancelled('stop')]
            worker = Worker('optimize', 'root', '', '', records, {})
            worker.item_started.connect(lambda uuid, at: events.append(('start', uuid)))
            worker.item_finished.connect(lambda uuid, state, at: events.append((state, uuid)))
            worker.run()
        self.assertEqual(events, [('start', 'a'), ('complete', 'a'),
                                  ('start', 'b'), ('failed', 'b'), ('start', 'c')])

    def test_name_filter_selected_only_and_header_sort_keep_selection(self):
        records = [Instance('root', 'folder' + name, 'config', uuid=name, name=name,
                            display_name=display, state='stopped', size=size)
                   for name, display, size in (('a', 'Alpha', 300), ('b', 'Beta', 100), ('c', 'Gamma', 200))]
        window = MainWindow()
        window.populate(records)
        window.selected_ids = {'a', 'c'}
        window.render_table()
        window.filter_edit.setText('a')
        self.assertEqual([r.uuid for r in window.display_records], ['a', 'b', 'c'])
        window.filter_edit.setText('mm')
        self.assertEqual([r.uuid for r in window.display_records], ['c'])
        window.filter_edit.clear()
        window.selected_only_check.setChecked(True)
        self.assertEqual({r.uuid for r in window.display_records}, {'a', 'c'})
        window.selected_only_check.setChecked(False)
        window.sort_by_column(3)
        self.assertEqual([r.uuid for r in window.display_records], ['b', 'c', 'a'])
        window.sort_by_column(3)
        self.assertEqual([r.uuid for r in window.display_records], ['a', 'c', 'b'])
        self.assertEqual({r.uuid for r in window.selected()}, {'a', 'c'})
        window.close()

    def test_analysis_auto_optimize_uses_only_successful_items(self):
        records = [Instance('root', 'folder' + name, 'config', uuid=name, name=name,
                            display_name=name, state='stopped') for name in ('a', 'b')]
        with patch.object(Worker, 'start'), patch('memu_cleaner.gui.QTimer.singleShot') as timer:
            window = MainWindow()
            window.populate(records)
            window.selected_ids = {'a', 'b'}
            window.on_result('a', {'status': 'analyzed', 'potential_saving_bytes': 100})
            window.on_result('b', {'status': 'failed', 'error': 'bad'})
            window.worker = Worker('analyze', 'root', '', '', records, {})
            window.batch = __import__('memu_cleaner.batch', fromlist=['BatchProgress']).BatchProgress('analyze', records, started_at=0)
            window.batch.finish(1)
            window.auto_optimize_check.setChecked(True)
            window.on_finished()
            self.assertEqual(window.selected_ids, {'a'})
            self.assertTrue(timer.called)
            window.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
