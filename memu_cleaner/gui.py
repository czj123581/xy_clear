from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import threading
import sys
from time import monotonic

from PySide6.QtCore import Qt, QThread, Signal, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QFileDialog,
    QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow,
    QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSplitter, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget)

from . import __version__
from .batch import BatchProgress, duration
from .inventory import Manager, scan
from .safety import Cancelled, human
from .service import Cleaner, export_batch_report, preflight, state_root
from .updates import UpdateError, install_latest


class Worker(QThread):
    progress = Signal(str, float)
    scanned = Signal(object)
    result = Signal(str, object)
    failed = Signal(str)
    item_started = Signal(str, float)
    item_finished = Signal(str, str, float)

    def __init__(self, operation, root, manager_path, work, records, options):
        super().__init__()
        self.operation, self.root, self.manager_path = operation, root, manager_path
        self.work, self.records, self.options = work, records, options
        self.cancel = threading.Event()
        self.pause_requested = threading.Event()

    def wait_if_paused(self):
        while self.pause_requested.is_set() and not self.cancel.is_set():
            self.msleep(200)

    def run(self):
        try:
            manager = Manager(self.root, self.manager_path or None)
            if self.operation == 'scan':
                self.scanned.emit(scan(self.root, manager))
                return
            cleaner = Cleaner(manager, work_root=self.work,
                              emit=self.progress.emit, cancel=self.cancel)
            for index, record in enumerate(self.records):
                self.wait_if_paused()
                if self.cancel.is_set():
                    break
                self.item_started.emit(record.uuid, monotonic())
                self.progress.emit(f'[{index + 1}/{len(self.records)}] {record.display_name}', 0)
                try:
                    if self.options.get('preflight') and self.operation in ('preflight', 'analyze', 'optimize'):
                        check = preflight(record, manager, self.work)
                        if not check.get('ok'):
                            result = {'status': 'failed', 'error': '预检查失败：' + check.get('message', '未知原因')}
                            self.result.emit(record.uuid, result)
                            self.item_finished.emit(record.uuid, 'failed', monotonic())
                            continue
                        if self.operation == 'preflight':
                            result = {'status': 'preflight-ok', **check}
                            self.result.emit(record.uuid, result)
                            self.item_finished.emit(record.uuid, 'preflight-ok', monotonic())
                            continue
                    if self.operation in ('restore', 'discard'):
                        result = cleaner.backup_action(record, self.operation)
                    else:
                        result = cleaner.process(record, analyze=self.operation == 'analyze', **self.options)
                except Cancelled:
                    self.progress.emit('任务已停止。', 0)
                    break
                except Exception as error:
                    result = {'status': 'failed', 'error': str(error)}
                self.result.emit(record.uuid, result)
                self.item_finished.emit(record.uuid, result.get('status', 'complete'), monotonic())
        except Exception as error:
            self.failed.emit(str(error))


class MainWindow(QMainWindow):
    def __init__(self, root=None, manager=None):
        super().__init__()
        self.setWindowTitle(f'MEmu 空间清理工具  {__version__}')
        self.resize(1160, 960)
        self.setMinimumSize(940, 780)
        self.records = []
        self.results = {}
        self.worker = None
        self.batch = None
        self.batch_error = ''
        self.scan_error = ''
        self.last_operation = ''
        self.last_batch_results = []
        self.selected_ids = set()
        self.display_records = []
        self.sort_column = 1
        self.sort_order = Qt.AscendingOrder
        self.settings = state_root() / 'settings.json'
        try:
            values = json.loads(self.settings.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            values = {}
        content = QWidget()
        self.setCentralWidget(content)
        outer = QVBoxLayout(content)
        outer.setContentsMargins(28, 22, 28, 22)
        outer.setSpacing(14)
        title = QLabel('让模拟器回到实际需要的大小')
        title.setObjectName('title')
        outer.addWidget(title)
        subtitle = QLabel('回收虚拟磁盘中的闲置空间 · 保留应用数据、账号信息和脚本')
        subtitle.setObjectName('subtitle')
        outer.addWidget(subtitle)

        paths = QGridLayout()
        self.root_edit = QLineEdit(root or values.get('root', r'D:\MEmu\MemuHyperv VMs'))
        self.manager_edit = QLineEdit(manager or values.get('manager', ''))
        self.manager_edit.setPlaceholderText('自动查找 MEmuManage.exe，可留空')
        self.work_edit = QLineEdit(values.get('work', str(state_root() / 'work')))
        for row, (label, field, is_file) in enumerate((('实例根目录', self.root_edit, False),
                    ('后台管理程序', self.manager_edit, True), ('临时工作目录', self.work_edit, False))):
            paths.addWidget(QLabel(label), row, 0)
            paths.addWidget(field, row, 1)
            button = QPushButton('选择')
            button.clicked.connect(lambda checked=False, f=field, file=is_file: self.browse(f, file))
            paths.addWidget(button, row, 2)
        self.scan_button = QPushButton('扫描实例')
        self.scan_button.clicked.connect(lambda: self.start('scan'))
        paths.addWidget(self.scan_button, 0, 3, 3, 1)
        outer.addLayout(paths)

        cards = QHBoxLayout()
        self.total_label = self.card(cards, '数据盘总占用', '—')
        self.selection_label = self.card(cards, '已选实例', '0 台')
        self.saving_label = self.card(cards, '已分析可减少', '—')
        self.backup_label = self.card(cards, '原盘备份占用', '—')
        outer.addLayout(cards)

        timing = QHBoxLayout()
        self.remaining_label = self.card(timing, '剩余待清理（含当前及失败项）', '0 台')
        self.eta_label = self.card(timing, '预计剩余时间', '—')
        self.elapsed_label = self.card(timing, '已运行时间', '00:00:00')
        self.remaining_label.setToolTip('本轮所选实例中尚未成功完成的数量，包含当前、未开始和失败的实例。')
        self.eta_label.setToolTip('完成首台后，按成功实例的耗时和数据盘大小估算本轮剩余时间；失败项不自动重试。')
        outer.addLayout(timing)

        filters = QHBoxLayout()
        filters.addWidget(QLabel('名称筛选'))
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText('输入模拟器名称，支持部分匹配')
        self.filter_edit.textChanged.connect(self.apply_filter)
        filters.addWidget(self.filter_edit, 1)
        self.selected_only_check = QCheckBox('仅显示已勾选')
        self.selected_only_check.toggled.connect(self.apply_filter)
        filters.addWidget(self.selected_only_check)
        filters.addWidget(QLabel('点击表头可排序（再次点击切换升降序）'))
        outer.addLayout(filters)

        split = QSplitter(Qt.Vertical)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(['选择', '模拟器 / 实例', '状态', '数据盘占用', '可减少', '原盘备份', '处理结果'])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.Stretch)
        for col, width in ((0, 52), (2, 85), (3, 115), (4, 105), (5, 115)):
            self.table.setColumnWidth(col, width)
        self.table.itemChanged.connect(self.update_cards)
        self.table.itemChanged.connect(self.on_table_item_changed)
        self.table.horizontalHeader().sectionClicked.connect(self.sort_by_column)
        split.addWidget(self.table)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setPlaceholderText('处理日志和每台实例的结果会显示在这里。')
        split.addWidget(self.log)
        split.setSizes([330, 120])
        outer.addWidget(split, 1)

        row = QHBoxLayout()
        self.all_button = QPushButton('选择可处理实例')
        self.all_button.clicked.connect(self.select_all)
        row.addWidget(self.all_button)
        self.cache_check = QCheckBox('同时清理已知缓存')
        self.cache_check.setToolTip('仅处理图库缩略图、安装器临时 APK、逍遥图片缓存和系统崩溃日志。')
        self.keep_check = QCheckBox('保留原盘备份（建议首次测试开启）')
        self.keep_check.setChecked(True)
        self.auto_optimize_check = QCheckBox('分析完成后自动优化所选')
        self.auto_optimize_check.setChecked(True)
        self.auto_optimize_check.setToolTip('分析成功后，自动对分析通过的所选实例执行优化；失败的分析项不会自动写入。')
        row.addWidget(self.cache_check)
        row.addWidget(self.keep_check)
        row.addWidget(self.auto_optimize_check)
        row.addStretch()
        outer.addLayout(row)
        note = QLabel('默认仅压缩闲置块。运行中的实例会跳过；保留备份时，须释放备份后才会实际腾出磁盘空间。')
        note.setWordWrap(True)
        note.setObjectName('note')
        outer.addWidget(note)

        actions = QHBoxLayout()
        self.analyze_button = QPushButton('分析所选')
        self.optimize_button = QPushButton('优化所选')
        self.optimize_button.setObjectName('primary')
        self.restore_button = QPushButton('恢复原盘')
        self.discard_button = QPushButton('释放备份空间')
        self.preflight_button = QPushButton('预检查')
        self.report_button = QPushButton('打开报告')
        self.stop_button = QPushButton('停止')
        self.pause_button = QPushButton('暂停')
        self.pause_button.setEnabled(False)
        self.retry_button = QPushButton('重试失败')
        self.export_button = QPushButton('导出报告')
        self.update_button = QPushButton('下载最新版')
        self.stop_button.setEnabled(False)
        for button, operation in ((self.preflight_button, 'preflight'), (self.analyze_button, 'analyze'), (self.optimize_button, 'optimize'),
                                  (self.restore_button, 'restore'), (self.discard_button, 'discard')):
            button.clicked.connect(lambda checked=False, op=operation: self.start(op))
        self.stop_button.clicked.connect(self.stop)
        self.pause_button.clicked.connect(self.toggle_pause)
        self.retry_button.clicked.connect(self.retry_failed)
        self.export_button.clicked.connect(self.export_report)
        self.update_button.clicked.connect(self.download_update)
        self.report_button.clicked.connect(self.open_reports)
        for button in (self.preflight_button, self.analyze_button, self.optimize_button, self.restore_button,
                       self.discard_button, self.report_button, self.stop_button, self.pause_button,
                       self.retry_button, self.export_button, self.update_button):
            actions.addWidget(button)
        outer.addLayout(actions)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        outer.addWidget(self.progress)
        self.status = QLabel('就绪。先扫描目录，再勾选要处理的实例。')
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        self.batch_timer = QTimer(self)
        self.batch_timer.setInterval(1000)
        self.batch_timer.timeout.connect(self.update_batch_metrics)
        self.setStyleSheet('''
            QMainWindow { background:#f3f6fa; }
            QWidget { color:#1c2a3b; font-family:"Microsoft YaHei UI"; font-size:13px; }
            QLabel#title { font-size:25px; font-weight:700; color:#12253c; }
            QLabel#subtitle { color:#60738b; padding-bottom:6px; }
            QLineEdit { background:white; border:1px solid #d4deeb; border-radius:5px; padding:7px; }
            QPushButton { background:white; border:1px solid #cbd7e5; border-radius:5px; padding:8px 13px; }
            QPushButton:hover { background:#e9f1fc; border-color:#6c9bdd; }
            QPushButton:disabled { color:#97a5b8; background:#eef2f7; }
            QPushButton#primary { background:#246cce; color:white; border-color:#246cce; font-weight:600; }
            QPushButton#primary:disabled { background:#a7bddc; border-color:#a7bddc; }
            QFrame#card { background:white; border:1px solid #dce4ef; border-radius:8px; }
            QLabel#metric { font-size:23px; font-weight:600; color:#215a9e; }
            QLabel#muted { color:#667a92; }
            QLabel#note { color:#64778c; font-size:12px; }
            QTableWidget,QPlainTextEdit { background:white; border:1px solid #d9e2ee; border-radius:6px; gridline-color:#edf1f7; }
            QHeaderView::section { background:#eaf0f8; border:0; padding:8px; font-weight:600; }
            QProgressBar { background:#e3eaf4; border:0; border-radius:4px; height:15px; text-align:center; }
            QProgressBar::chunk { background:#2c78d7; border-radius:4px; }
        ''')
        QTimer.singleShot(100, lambda: self.start('scan'))

    def card(self, layout, caption, value):
        frame = QFrame()
        frame.setObjectName('card')
        inner = QVBoxLayout(frame)
        inner.setContentsMargins(16, 12, 16, 12)
        small = QLabel(caption)
        small.setObjectName('muted')
        label = QLabel(value)
        label.setObjectName('metric')
        inner.addWidget(small)
        inner.addWidget(label)
        layout.addWidget(frame)
        return label

    def browse(self, field, file):
        value = QFileDialog.getOpenFileName(self, '选择 MEmuManage.exe', field.text(), '*.exe')[0] if file else \
                QFileDialog.getExistingDirectory(self, '选择目录', field.text())
        if value:
            field.setText(value)

    def selected(self):
        by_uuid = {record.uuid: record for record in self.records}
        return [by_uuid[uuid] for uuid in self.selected_ids if uuid in by_uuid]

    def select_all(self):
        for row, record in enumerate(self.display_records):
            self.table.item(row, 0).setCheckState(Qt.Checked if record.state == 'stopped' and not record.error else Qt.Unchecked)
        self.apply_filter()

    def on_table_item_changed(self, item):
        if item.column() != 0 or item.row() >= len(self.display_records):
            return
        uuid = self.display_records[item.row()].uuid
        if item.checkState() == Qt.Checked:
            self.selected_ids.add(uuid)
        else:
            self.selected_ids.discard(uuid)
        self.update_cards()

    def _sort_key(self, record, column):
        result = self.results.get(record.uuid, {})
        if column == 1:
            return (record.display_name or record.name or '').casefold()
        if column == 2:
            return record.state
        if column == 3:
            return record.size
        if column == 4:
            return result.get('potential_saving_bytes', -1)
        if column == 5:
            return record.backup_bytes
        if column == 6:
            return self.result_label(result).casefold()
        return record.uuid

    def sort_by_column(self, column):
        if column == 0:
            return
        if self.sort_column == column:
            self.sort_order = (Qt.DescendingOrder if self.sort_order == Qt.AscendingOrder
                               else Qt.AscendingOrder)
        else:
            self.sort_column, self.sort_order = column, Qt.AscendingOrder
        self.render_table()

    def apply_filter(self, *args):
        self.render_table()

    def render_table(self):
        query = self.filter_edit.text().strip().casefold()
        records = [record for record in self.records
                   if not query or query in (record.display_name or record.name).casefold()]
        if self.selected_only_check.isChecked():
            records = [record for record in records if record.uuid in self.selected_ids]
        reverse = self.sort_order == Qt.DescendingOrder
        records.sort(key=lambda record: self._sort_key(record, self.sort_column), reverse=reverse)
        self.display_records = records
        self.table.blockSignals(True)
        self.table.setRowCount(len(records))
        states = {'stopped': '未运行', 'running': '运行中', 'unknown': '未知', 'unregistered': '未登记'}
        for row, record in enumerate(records):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            check.setCheckState(Qt.Checked if record.uuid in self.selected_ids else Qt.Unchecked)
            self.table.setItem(row, 0, check)
            result = self.results.get(record.uuid, {})
            values = [f'{record.display_name}  ({record.name})' if record.display_name != record.name else record.name,
                      states.get(record.state, record.state), human(record.size),
                      human(result.get('potential_saving_bytes')), human(record.backup_bytes),
                      record.error or self.result_label(result)]
            for col, value in enumerate(values, 1):
                item = QTableWidgetItem(value)
                item.setToolTip(record.error or record.disk or record.directory)
                self.table.setItem(row, col, item)
        self.table.blockSignals(False)
        self.update_cards()

    def update_cards(self, *args):
        self.selection_label.setText(f'{len(self.selected())} 台')
        self.total_label.setText(human(sum(r.size for r in self.records)))
        self.backup_label.setText(human(sum(r.backup_bytes for r in self.records)))
        savings = [self.results[r.uuid].get('potential_saving_bytes', 0) for r in self.records if r.uuid in self.results]
        self.saving_label.setText(human(sum(savings)) if savings else '—')
        if self.batch is None:
            self.remaining_label.setText(f'{len(self.selected())} 台')

    def update_batch_metrics(self):
        if self.batch is None:
            return
        batch = self.batch
        self.remaining_label.setText(f'{batch.remaining} / {batch.total} 台')
        self.elapsed_label.setText(duration(batch.elapsed()))
        if batch.finished_at is not None:
            text = '已停止' if batch.state == 'stopped' else '本轮已结束' if batch.remaining else '已完成'
        else:
            estimate = batch.estimate()
            text = '重新估算中' if estimate is None and batch.samples else '估算中（完成首台后）' if estimate is None else '约 ' + duration(max(1, round(estimate)))
        self.eta_label.setText(text)

    def on_item_started(self, uuid, at):
        if self.batch:
            self.batch.start_item(uuid, at)
            self.update_batch_metrics()

    def on_item_finished(self, uuid, status, at):
        if self.batch:
            self.batch.finish_item(uuid, status, at)
            self.progress.setValue(int(self.batch.percent))
            self.update_batch_metrics()

    def batch_summary(self):
        batch = self.batch
        action = {'preflight': '预检查', 'optimize': '清理', 'analyze': '分析', 'restore': '恢复', 'discard': '释放备份'}[batch.operation]
        state = '已停止' if batch.state == 'stopped' else '结束' if batch.remaining else '完成'
        summary = (f'{action}{state}：完成 {batch.completed}/{batch.total} 台，失败 {batch.failed} 台，'
                   f'未处理 {batch.pending} 台；用时 {duration(batch.elapsed())}。')
        return summary + ('错误：' + self.batch_error if self.batch_error else '')

    def populate(self, records):
        selected = {r.uuid for r in self.selected()} if self.records else set(self.selected_ids)
        self.records = records
        self.selected_ids = selected
        self.render_table()

    @staticmethod
    def result_label(result):
        state = result.get('status', '')
        if state == 'complete':
            return '已优化 · 备份待释放' if result.get('backup_retained') else '已优化 · 空间已释放'
        return {'analyzed': '分析完成', 'preflight-ok': '预检查通过', 'failed': result.get('error', '失败'), 'no-benefit': '无需优化',
                'restored': '已恢复原盘'}.get(state, state)

    def set_busy(self, busy):
        for widget in (self.scan_button, self.preflight_button, self.analyze_button, self.optimize_button, self.restore_button,
                       self.discard_button, self.all_button, self.root_edit, self.manager_edit,
                       self.work_edit, self.cache_check, self.keep_check, self.auto_optimize_check,
                       self.filter_edit, self.selected_only_check, self.table):
            widget.setEnabled(not busy)
        self.stop_button.setEnabled(busy)
        self.pause_button.setEnabled(busy)
        self.retry_button.setEnabled(not busy and any(v.get('status') == 'failed' for v in self.results.values()))
        self.export_button.setEnabled(not busy and bool(self.results))

    def start(self, operation):
        if self.worker and self.worker.isRunning():
            return
        records = self.selected() if operation != 'scan' else []
        if operation != 'scan' and not records:
            QMessageBox.information(self, '选择实例', '请先勾选要处理的模拟器。')
            return
        if operation in ('restore', 'discard'):
            text = ('恢复原盘会丢弃优化后新增的应用数据。确认恢复所选实例？' if operation == 'restore' else
                    '确认已测试模拟器正常，再删除所选实例的原盘备份并释放空间？')
            if QMessageBox.question(self, '确认备份操作', text) != QMessageBox.Yes:
                return
        elif operation == 'optimize' and not self.keep_check.isChecked():
            if QMessageBox.question(self, '完成后释放空间', '处理通过文件系统和文件校验后，将直接删除原盘临时备份。确认继续？') != QMessageBox.Yes:
                return
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.settings.write_text(json.dumps({'root': self.root_edit.text(), 'manager': self.manager_edit.text(),
                                             'work': self.work_edit.text()}), encoding='utf-8')
        if operation != 'scan':
            self.selected_ids = {r.uuid for r in records}
        self.last_operation = operation
        if operation != 'scan':
            self.batch = BatchProgress(operation, records)
            self.batch_error = ''
            caption = {'preflight': '待预检查', 'optimize': '待清理', 'analyze': '待分析', 'restore': '待恢复', 'discard': '待释放备份'}[operation]
            self.remaining_label.parentWidget().layout().itemAt(0).widget().setText(f'剩余{caption}（含当前及失败项）')
            self.progress.setFormat('总体进度 %p%')
            self.progress.setValue(0)
            self.update_batch_metrics()
            self.batch_timer.start()
        else:
            self.scan_error = ''
        self.set_busy(True)
        self.worker = Worker(operation, self.root_edit.text(), self.manager_edit.text(),
                             self.work_edit.text(), records,
                              {'clean': self.cache_check.isChecked(), 'keep_backup': self.keep_check.isChecked(),
                              'preflight': operation in ('preflight', 'analyze', 'optimize')})
        self.worker.progress.connect(self.on_progress)
        self.worker.scanned.connect(self.populate)
        self.worker.result.connect(self.on_result)
        self.worker.failed.connect(self.on_error)
        self.worker.item_started.connect(self.on_item_started)
        self.worker.item_finished.connect(self.on_item_finished)
        self.worker.finished.connect(self.on_finished)
        self.worker.start()

    def on_progress(self, message, progress):
        if self.batch and self.batch.finished_at is None:
            self.batch.update_progress(progress)
            self.progress.setValue(int(self.batch.percent))
        else:
            self.progress.setValue(int(progress))
        self.status.setText(message)
        if not hasattr(self, 'last_log') or message != self.last_log:
            self.log.appendPlainText(datetime.now().strftime('%H:%M:%S  ') + message)
            self.last_log = message

    def on_result(self, uuid, result):
        self.results[uuid] = result
        self.last_batch_results.append({'uuid': uuid, **result})
        self.log.appendPlainText(self.result_label(result))
        self.render_table()
        self.update_cards()

    def on_error(self, error):
        if self.worker and self.worker.operation == 'scan':
            self.scan_error = error
        else:
            self.batch_error = error
        self.status.setText('失败：' + error)
        self.log.appendPlainText(error)

    def on_finished(self):
        operation = self.worker.operation
        self.set_busy(False)
        if operation != 'scan':
            self.batch_timer.stop()
            self.batch.finish(failed=bool(self.batch_error), cancelled=self.worker.cancel.is_set())
            self.update_batch_metrics()
            summary = self.batch_summary()
            self.status.setText(summary)
            self.log.appendPlainText(summary)
            if operation == 'analyze' and self.auto_optimize_check.isChecked():
                ready = [record for record in self.selected()
                         if self.results.get(record.uuid, {}).get('status') == 'analyzed']
                self.selected_ids = {record.uuid for record in ready}
                self.render_table()
                if ready:
                    self.log.appendPlainText(f'分析完成，自动优化 {len(ready)} 台实例。')
                    QTimer.singleShot(20, lambda: self.start('optimize'))
                else:
                    QTimer.singleShot(20, lambda: self.start('scan'))
            else:
                QTimer.singleShot(20, lambda: self.start('scan'))
        elif self.batch:
            self.status.setText(self.batch_summary() + ('目录刷新失败：' + self.scan_error if self.scan_error else ''))
        elif self.scan_error:
            self.status.setText('扫描失败：' + self.scan_error)
        else:
            self.status.setText(f'扫描完成，共 {len(self.records)} 台。运行中的实例不会被修改。')

    def stop(self):
        if self.worker:
            self.worker.cancel.set()
            self.stop_button.setEnabled(False)
            self.status.setText('正在停止；等待当前安全步骤结束。')

    def toggle_pause(self):
        if not self.worker or not self.worker.isRunning():
            return
        if self.worker.pause_requested.is_set():
            self.worker.pause_requested.clear()
            self.pause_button.setText('暂停')
            self.status.setText('已继续，等待当前实例步骤结束。')
        else:
            self.worker.pause_requested.set()
            self.pause_button.setText('继续')
            self.status.setText('已暂停，将在当前实例结束后暂停队列。')

    def retry_failed(self):
        failed = {uuid for uuid, result in self.results.items() if result.get('status') == 'failed'}
        if not failed:
            QMessageBox.information(self, '重试失败', '没有失败的实例。')
            return
        self.selected_ids = failed
        self.render_table()
        self.start(self.last_operation if self.last_operation in ('analyze', 'optimize') else 'optimize')

    def export_report(self):
        if not self.results:
            QMessageBox.information(self, '导出报告', '当前没有可导出的结果。')
            return
        destination = state_root() / 'reports' / ('batch-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '.json')
        export_batch_report(destination, self.last_batch_results or
                            [{'uuid': uuid, **result} for uuid, result in self.results.items()],
                            operation=self.last_operation,
                            started_at='', finished_at=datetime.now().isoformat())
        self.log.appendPlainText('报告已导出：' + str(destination))
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(destination.parent)))

    def download_update(self):
        if getattr(self, 'update_worker', None) and self.update_worker.isRunning():
            return
        target = Path(sys.executable).with_name('MEmuCleaner-new.exe')
        self.update_button.setEnabled(False)
        self.status.setText('正在下载最新版并校验 SHA256…')
        class UpdateWorker(QThread):
            completed = Signal(object)
            failed = Signal(str)
            progress = Signal(int)
            def run(worker_self):
                try:
                    result = install_latest(target, progress=lambda got, total: worker_self.progress.emit(int(got * 100 / total) if total else 0))
                    worker_self.completed.emit(result)
                except (UpdateError, Exception) as error:
                    worker_self.failed.emit(str(error))
        self.update_worker = UpdateWorker(self)
        self.update_worker.progress.connect(lambda value: self.status.setText(f'正在下载最新版… {value}%'))
        self.update_worker.completed.connect(lambda result: (self.update_button.setEnabled(True), self.status.setText('最新版已下载：' + result['path'])))
        self.update_worker.failed.connect(lambda error: (self.update_button.setEnabled(True), self.status.setText('下载失败：' + error)))
        self.update_worker.start()

    def open_reports(self):
        reports = state_root() / 'reports'
        reports.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(reports)))

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            self.stop()
            QMessageBox.information(self, '任务尚未结束', '已请求停止，请等待当前步骤结束后关闭窗口。')
            event.ignore()
        else:
            event.accept()


def launch(root=None, manager=None, smoke_output=None):
    app = QApplication.instance() or QApplication([])
    app.setApplicationName('MEmuCleaner')
    app.setFont(QFont('Microsoft YaHei UI', 10))
    window = MainWindow(root, manager)
    window.show()
    if smoke_output:
        smoke_output = Path(smoke_output)
        smoke_output.mkdir(parents=True, exist_ok=True)
        def finish():
            if window.worker and window.worker.isRunning():
                QTimer.singleShot(500, finish)
                return
            window.grab().save(str(smoke_output / 'gui.png'))
            (smoke_output / 'gui.json').write_text(json.dumps({
                'rows': len(window.records), 'title': window.windowTitle(),
                'cache_default': window.cache_check.isChecked(),
                'backup_default': window.keep_check.isChecked(),
                'remaining': window.remaining_label.text(),
                'estimated_remaining': window.eta_label.text(),
                'elapsed': window.elapsed_label.text(),
                'running': sum(r.state == 'running' for r in window.records)}), encoding='utf-8')
            app.quit()
        QTimer.singleShot(2500, finish)
    return app.exec()

