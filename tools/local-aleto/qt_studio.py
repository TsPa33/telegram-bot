"""CarPot Catalogue Studio 2.0 Windows desktop."""
from contextlib import ExitStack, closing
from datetime import datetime, timezone
import json
import os
import queue
import re
import sqlite3
import tempfile
import traceback
from urllib.request import Request, urlopen
import sys
import threading

from PySide6.QtCore import QRect, QSize, QTimer, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QCompleter, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLayout, QLineEdit,
    QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QScrollArea,
    QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

import batch_store
import collector
import comparison
import local_store
import price_sync
import qt_workflow as workflow
from catalogue_client import CatalogueClient
from normalization import rule_key
from studio_store import now

STYLE = """
* { font-family: 'Segoe UI'; font-size: 14px; color: #e8eef6; }
QMainWindow, QWidget#surface { background: #10151d; }
QFrame#sidebar { background: #141c27; border-right: 1px solid #253345; }
QFrame#card { background: #192433; border: 1px solid #2a394c; border-radius: 12px; }
QLabel#brand { color: #37e0cd; font-size: 27px; font-weight: 700; }
QLabel#title { font-size: 30px; font-weight: 700; }
QLabel#subtitle, QLabel#muted { color: #afbed0; }
QLabel#value { font-size: 25px; font-weight: 700; color: #60e3d1; }
QLabel#section { font-size: 17px; font-weight: 650; }
QLabel#banner { background: #192d38; color: #b6eeea; padding: 9px 13px; border-radius: 7px; }
QPushButton { background: #263548; border: 1px solid #3a4c63; padding: 8px 12px; border-radius: 7px; }
QPushButton:hover { background: #32465e; }
QPushButton#primary { background: #43d7c2; color: #0b2423; border: 1px solid #72ead8; font-weight: 700; }
QPushButton#primary:hover { background: #74ead9; }
QPushButton:disabled, QPushButton#primary:disabled { background: #222c38; color: #8493a4; border-color: #344355; }
QPushButton#nav { background: transparent; text-align: left; border-color: transparent; padding: 10px 11px; }
QPushButton#nav:checked { background: #223a45; color: #6ee9d6; border-color: #34515e; font-weight: 650; }
QPushButton#nav:hover { background: #233242; }
QLineEdit, QComboBox, QPlainTextEdit { background: #131e2c; border: 1px solid #3b4d62; padding: 7px; border-radius: 6px; }
QComboBox QAbstractItemView, QAbstractItemView { background: #152131; color: #e8eef6; selection-background-color: #245e63; selection-color: #ffffff; }
QLineEdit:focus, QComboBox:focus, QPushButton:focus { border-color: #5cdbcb; }
QTableWidget { background: #151f2c; alternate-background-color: #1a2737; border: 1px solid #2d3b4d; border-radius: 7px; gridline-color: #253345; }
QHeaderView::section { background: #233245; color: #d0ddeb; border: 0; padding: 8px; }
QScrollBar:vertical { background: #172333; width: 13px; }
QScrollBar:horizontal { background: #172333; height: 13px; }
QScrollBar::handle { background: #4a6077; min-width: 18px; min-height: 18px; border-radius: 4px; }
QProgressBar { background: #111c2a; border: 1px solid #334759; border-radius: 6px; text-align: center; min-height: 24px; }
QProgressBar::chunk { background: #167e77; border-radius: 5px; }
QDialog, QMessageBox { background: #172333; }
"""


def label(text, name='muted'):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(name)
    widget.setWordWrap(True)
    return widget


def button(title, callback, *, primary=False):
    widget = QPushButton(title)
    if primary:
        widget.setObjectName('primary')
    widget.clicked.connect(callback)
    return widget


class ActionLayout(QLayout):
    """Wrap action buttons and filters when the viewport is narrow."""
    def __init__(self):
        super().__init__()
        self.items = []
        self.setContentsMargins(0,0,0,0)
        self.setSpacing(8)

    def addItem(self, item):
        self.items.append(item)

    def count(self):
        return len(self.items)

    def itemAt(self, index):
        return self.items[index] if 0 <= index < len(self.items) else None

    def takeAt(self, index):
        return self.items.pop(index) if 0 <= index < len(self.items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self.arrange(QRect(0,0,width,0),False)

    def minimumSize(self):
        size = QSize()
        for item in self.items:
            size = size.expandedTo(item.minimumSize())
        return size

    def sizeHint(self):
        return self.minimumSize()

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self.arrange(rect,True)

    def arrange(self, rect, apply):
        x,y,line = rect.x(),rect.y(),0
        gap = self.spacing()
        for item in self.items:
            if item.isEmpty():
                continue
            size = item.sizeHint().expandedTo(item.minimumSize())
            width = min(rect.width(),size.width())
            if line and x+width > rect.x()+rect.width():
                x = rect.x()
                y += line+gap
                line = 0
            if apply:
                item.setGeometry(QRect(x,y,width,size.height()))
            x += width+gap
            line = max(line,size.height())
        return y+line-rect.y()


def controls(layout, *widgets):
    row = ActionLayout()
    for widget in widgets:
        row.addWidget(widget)
    layout.addLayout(row)


def panel(layout):
    frame = QFrame()
    frame.setObjectName('card')
    body = QVBoxLayout(frame)
    body.setContentsMargins(15,12,15,12)
    body.setSpacing(8)
    layout.addWidget(frame)
    return body


def table(headers):
    widget = QTableWidget(0,len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.setAlternatingRowColors(True)
    widget.setShowGrid(False)
    widget.verticalHeader().hide()
    widget.verticalHeader().setDefaultSectionSize(31)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    widget.horizontalHeader().setDefaultSectionSize(115)
    for index,title in enumerate(headers):
        widget.setColumnWidth(index,max(115,widget.fontMetrics().horizontalAdvance(title)+38))
    widget.horizontalHeader().setStretchLastSection(True)
    widget.setSortingEnabled(True)
    widget.setMinimumHeight(130)
    return widget


def selected(widget):
    ids = []
    for row in widget.selectionModel().selectedRows():
        value = widget.item(row.row(),0).data(Qt.ItemDataRole.UserRole)
        if value not in ids:
            ids.append(value)
    return ids


def fill(widget, rows, empty=None):
    previous = set(selected(widget))
    widget.setSortingEnabled(False)
    widget.setRowCount(len(rows))
    for index,(identity,values) in enumerate(rows):
        for col,value in enumerate(values):
            item = QTableWidgetItem()
            item.setData(Qt.ItemDataRole.DisplayRole, value if value is not None else '—')
            item.setData(Qt.ItemDataRole.UserRole, identity)
            widget.setItem(index,col,item)
    widget.setSortingEnabled(True)
    height = max(130,widget.horizontalHeader().height()+31*len(rows)+22)
    widget.setMaximumHeight(height if len(rows)<7 else 16777215)
    widget.clearSelection()
    selection = widget.selectionModel()
    from PySide6.QtCore import QItemSelectionModel
    for index in range(widget.rowCount()):
        if widget.item(index,0).data(Qt.ItemDataRole.UserRole) in previous:
            selection.select(widget.model().index(index,0),
                             QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
    if empty:
        empty.setVisible(not rows)
        widget.setVisible(bool(rows))


def stamp(value):
    return value[:16].replace('T',' ') if value else '—'


def combo(options, editable=False):
    widget = QComboBox()
    widget.setEditable(editable)
    widget.addItems(options)
    if editable:
        widget.completer().setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        widget.completer().setFilterMode(Qt.MatchFlag.MatchContains)
    return widget


class TextPort:
    def __init__(self, get, set=None):
        self.get = get
        self.set = set


class QtCollector(collector.Collector):
    def __init__(self, owner, **fields):
        self.root = self
        self.owner = owner
        self.events = queue.Queue()
        self.stop = threading.Event()
        self.cancel_requested = self.busy = self.batch_active = False
        self.batch_lock = self.batch_source = self.batch_entry = None
        self.individual_lock = self.legacy_batch_lock = None
        self.job_id = self.vehicle_id = None
        self.vehicles = []
        self.catalogue_client = owner.client
        self.status = TextPort(None, owner.status.setText)
        self.workflow_hint = self.status
        for name,widget in fields.items():
            setattr(self,name,TextPort(widget.currentText,widget.setEditText))

    def _set_busy(self, busy):
        self.busy = busy

    def after(self, delay, callback):
        QTimer.singleShot(delay,callback)

    def single(self, *, refresh=False):
        if self.busy or self.batch_active:
            raise ValueError('Збір уже активний. Готові каталоги доступні в бібліотеці.')
        lock = ExitStack()
        with lock:
            self.reserve_legacy(lock)
            lock.enter_context(batch_store.worker_lock(collector.DB_PATH))
            self.individual_lock = lock.pop_all()
        self.start(update_prices=refresh)
        if not self.busy:
            self.unlock_single()

    def unlock_single(self):
        if self.individual_lock:
            self.individual_lock.__exit__(None,None,None)
            self.individual_lock = None

    def reserve_legacy(self, stack):
        existing = self.owner.legacy_db
        if existing and existing != collector.DB_PATH and existing.is_file():
            try:
                stack.enter_context(batch_store.worker_lock(existing))
            except ValueError:
                raise ValueError('Попередня версія збирає каталоги. Бібліотека доступна для перегляду.') from None

    def begin_batch(self, *, resume=False):
        if self.busy or self.batch_active:
            return
        try:
            with ExitStack() as lock:
                self.reserve_legacy(lock)
                self.legacy_batch_lock = lock.pop_all()
            super().begin_batch(resume=resume)
        except (ValueError,OSError) as error:
            self.status.set(str(error))
        if not self.batch_active and not self.busy:
            self._release_batch()

    def _release_batch(self):
        super()._release_batch()
        if self.legacy_batch_lock:
            self.legacy_batch_lock.close()
            self.legacy_batch_lock = None

    def _batch_postprocess(self, con, job_id, status):
        mode = batch_store.pref(con,'mode','collect')
        if mode != 'collect':
            workflow.ensure_schema(con)
            workflow.optimize(con,job_id)
        if mode in ('preview','auto'):
            super()._batch_postprocess(con,job_id,status)


class Studio(QMainWindow):
    NAV = (
        ('overview','⌂','Огляд'), ('library','▤','Каталоги'), ('collect','↓','Збір'),
        ('batch','≋','Масовий парсинг'), ('optimize','◇','Оптимізація'),
        ('sync','⇄','Синхронізація'), ('history','◷','Історія'), ('rules','⚙','Ручні правила'),
    )
    HEADERS = ('Марка','Модель','Покоління','Роки','Пропозиції','Артикули','OEM','Ціни',
               'Зібрано, UTC','Оновлено, UTC','Оптимізація','Синхронізація')

    def __init__(self, client=None, legacy_db=None):
        super().__init__()
        self.legacy_db = legacy_db
        self.client = client or CatalogueClient(collector.DATA_DIR/'catalogue-cache.sqlite3')
        self.setWindowTitle('CarPot Catalogue Studio 2.0')
        self.resize(1450,900)
        self.setMinimumSize(760,500)
        self.rows = {}
        self.screen = None
        self.detail_id = None
        self.tasks = queue.Queue()
        self.task_busy = False
        self.preview_plan = None
        self.last_sync_selection = []
        self.sync_backup = None
        self.pages = {}
        self.nav = {}
        self.vin_candidate = None
        self.status = label('Локальний каталог • SQLite','banner')
        shell = QWidget()
        shell.setObjectName('surface')
        self.setCentralWidget(shell)
        grid = QHBoxLayout(shell)
        grid.setContentsMargins(0,0,0,0)
        grid.setSpacing(0)
        sidebar = QFrame()
        sidebar.setObjectName('sidebar')
        sidebar.setFixedWidth(193)
        nav = QVBoxLayout(sidebar)
        nav.setContentsMargins(14,21,14,16)
        nav.addWidget(label('CarPot','brand'))
        nav.addWidget(label('Catalogue Studio 2.0'))
        nav.addSpacing(19)
        for key,glyph,title in self.NAV:
            target = button(f'{glyph}   {title}',lambda _, page=key:self.show_page(page))
            target.setCheckable(True)
            target.setObjectName('nav')
            self.nav[key] = target
            nav.addWidget(target)
        nav.addStretch()
        nav.addWidget(label('Локальна база · Warehouse Staging'))
        grid.addWidget(sidebar)
        content = QVBoxLayout()
        content.setContentsMargins(24,18,24,12)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Expanding)
        content.addWidget(self.scroll,1)
        content.addWidget(self.status)
        grid.addLayout(content,1)
        self.collect_page()
        self.timer = QTimer(self,interval=130)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        self.watch = QTimer(self,interval=3500)
        self.watch.timeout.connect(self.tick)
        self.watch.start()
        self.show_page('overview')
        if client is None and os.name=='nt':
            QTimer.singleShot(0,lambda:self.task('Перевірка збереженої сесії…',self.client.restore_session,
                lambda restored:self.login_finished() if restored else self.status.setText('Локальний каталог • SQLite')))

    def page(self, key, title, subtitle):
        if key in self.pages:
            self.pages[key].deleteLater()
        widget = QWidget()
        widget.setObjectName('surface')
        self.pages[key] = widget
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0,0,0,4)
        layout.setSpacing(12)
        layout.addWidget(label(title,'title'))
        layout.addWidget(label(subtitle,'subtitle'))
        return layout

    def show_page(self, key):
        try:
            widget = self.scroll.takeWidget()
            if widget:
                widget.hide()
            if key == 'collect':
                pass
            else:
                getattr(self,key+'_page')()
            self.scroll.setWidget(self.pages[key])
            self.screen = key
            for destination,target in self.nav.items():
                target.setChecked(destination == key or destination=='library' and key=='detail')
        except Exception as error:
            self.status.setText(str(error))
            if widget:
                self.scroll.setWidget(widget)

    def load_library(self):
        with closing(workflow.connect()) as db:
            self.rows = {row['id']:row for row in workflow.library(db)}

    def overview_page(self):
        self.load_library()
        rows = list(self.rows.values())
        body = self.page('overview','Центр управління каталогами','Збір, оптимізація та синхронізація даних Aleto')
        stat = QGridLayout()
        for index,(name,value) in enumerate((
            ('Зібрані каталоги',len(rows)),('Пропозиції',sum(r['offers'] for r in rows)),
            ('Підготовлено до порівняння',sum(r['optimized'] for r in rows)),
            ('З OEM та цінами',f"{sum(r['oem'] for r in rows):,} / {sum(r['prices'] for r in rows):,}"),
        )):
            box = QVBoxLayout()
            card = panel(box)
            card.addWidget(label(name))
            card.addWidget(label(f'{value:,}'.replace(',',' ') if isinstance(value,int) else value.replace(',',' '),'value'))
            stat.addLayout(box,index//2,index%2)
        body.addLayout(stat)
        actions = panel(body)
        actions.addWidget(label('Робочий процес','section'))
        actions.addWidget(label('Збір  →  Оптимізація  →  Порівняння  →  Preview  →  Синхронізація'))
        actions.addWidget(label('Відкрийте зібраний каталог або додайте автомобіль до черги.'))
        controls(actions,button('Відкрити бібліотеку',lambda:self.show_page('library'),primary=True),
                 button('Стан черги',lambda:self.show_page('batch')))
        latest = panel(body)
        latest.addWidget(label('Останні каталоги','section'))
        if rows:
            for item in rows[:4]:
                latest.addWidget(button(f"{item['manufacturer']} {item['model']}  ·  {item['years']}  ·  {item['articles']} артикулів",
                                        lambda _,job=item['id']:self.open_detail(job)))
        else:
            latest.addWidget(label('Щойно Aleto збере перші пропозиції, тут з’являться каталоги.'))
        body.addStretch()

    def catalogue_selection(self, body, *, sync=False):
        search = QLineEdit(placeholderText='Пошук за маркою, моделлю, поколінням або роком')
        criteria = combo(['Усі статуси','Оптимізовані','До оптимізації','Готові до Preview','Синхронізовані'])
        make = combo(['Усі марки',*sorted({r['manufacturer'] for r in self.rows.values()},key=str.casefold)])
        search.setMinimumWidth(290)
        controls(body,search,make,criteria)
        view = table(self.HEADERS)
        view.setColumnWidth(1,130)
        view.setColumnWidth(8,136)
        view.setColumnWidth(9,136)
        empty = label('За цими фільтрами каталогів немає. Змініть фільтри або почніть збір.')
        body.addWidget(empty)
        body.addWidget(view,1)
        selection_status = label('')
        body.addWidget(selection_status)
        def selection_changed():
            ids = selected(view)
            if sync:
                self.last_sync_selection = ids
            selection_status.setText(f'Каталогів: {view.rowCount()}  ·  Вибрано: {len(ids)}'
                                     + ('  ·  Прокрутіть таблицю, щоб побачити дати та статуси.'
                                        if view.horizontalScrollBar().maximum() else ''))
        view.itemSelectionChanged.connect(selection_changed)

        def filter_rows(*_):
            rows = []
            for key,r in self.rows.items():
                if search.text().casefold().strip() not in f"{r['manufacturer']} {r['model']} {r['generation']} {r['years']}".casefold():
                    continue
                if make.currentIndex() and r['manufacturer'] != make.currentText():
                    continue
                state = criteria.currentIndex()
                if (state==1 and not r['optimized'] or state==2 and r['optimized'] or
                        state==3 and not (r['ready'] and r['compared_at']) or state==4 and r['synced']!='applied'):
                    continue
                sync_status = {'applied':'Застосовано','ready':'Preview готовий','review':'Review','uploaded':'Завантажено'}
                rows.append((key,(r['manufacturer'],r['model'],r['generation'] or '—',r['years'],
                                  r['offers'],r['articles'],r['oem'],r['prices'],
                                  stamp(r['first_run'] or r['created_at']),stamp(r['last_run']),
                                  'Оптимізовано' if r['optimized'] else 'До оптимізації',
                                  sync_status.get(r['synced'],'—'))))
            fill(view,rows,empty)
            selection_changed()
        search.textChanged.connect(filter_rows)
        make.currentIndexChanged.connect(filter_rows)
        criteria.currentIndexChanged.connect(filter_rows)
        view.cellDoubleClicked.connect(lambda row,_:self.open_detail(view.item(row,0).data(Qt.ItemDataRole.UserRole)))
        filter_rows()
        if sync:
            self.sync_refresh = filter_rows
        else:
            self.library_refresh = filter_rows
        return view

    def library_page(self):
        self.load_library()
        body = self.page('library','Бібліотека каталогів','Усі зібрані автомобілі та останні результати роботи')
        view = self.catalogue_selection(body)
        controls(body,*(button(title,lambda _,mode=mode:self.upload_catalogues(selected(view),mode))
                        for mode,title in workflow.OPERATIONS.items()))
        controls(body,button('Відкрити каталог',lambda:self.one_selected(view,self.open_detail),primary=True),
                 button('Оптимізувати вибрані',lambda:self.request_optimize(selected(view))),
                 button('Оптимізувати всі',lambda:self.request_optimize(list(self.rows))),
                 button('Оновити бібліотеку',lambda:self.show_page('library')))

    def one_selected(self, view, action):
        ids = selected(view)
        if len(ids)==1:
            action(ids[0])
        else:
            self.status.setText('Виберіть один каталог.')

    def open_detail(self, job_id):
        self.detail_id = job_id
        self.show_page('detail')

    def detail_page(self):
        self.load_library()
        r = self.rows[self.detail_id]
        body = self.page('detail',f"{r['manufacturer']} {r['model']}",
                         f"{r['generation'] or 'Каталог Aleto'}  ·  {r['years']}  ·  {collector.JOB_STATUS.get(r['status'],r['status'])}")
        card = panel(body)
        card.addWidget(label('Збір  →  Оптимізація  →  Порівняння  →  Preview  →  Синхронізація','section'))
        next_action = 'Виберіть операцію для цього автомобіля.'
        if r['synced']=='applied':
            next_action = 'Імпорт застосовано. Ви можете виконати іншу операцію.'
        card.addWidget(label(next_action))
        card.addWidget(label(f"{r['offers']} пропозицій   ·   {r['articles']} артикулів   ·   {r['oem']} з OEM   ·   {r['prices']} з ціною"))
        controls(card,button('Оптимізувати каталог',lambda:self.request_optimize([r['id']]),primary=True),
                 button('Знайти доповнення до CarPot',lambda:self.request_compare([r['id']])),
                 button('До синхронізації',lambda:self.open_sync_for(r['id'])))
        controls(card,*(button(title,lambda _,mode=mode:self.upload_catalogues([r['id']],mode))
                        for mode,title in workflow.OPERATIONS.items()))
        controls(card,button('Оновити ціни в Aleto',lambda:self.refresh_prices(r)),
                 button('Експорт CSV',lambda:self.export_catalogue(r['id'])),
                 button('Джерело Aleto',lambda:self.open_source(r['catalogue'])))
        search = QLineEdit(placeholderText='Пошук за артикулом, назвою або OEM')
        body.addWidget(search)
        view = table(('Артикул','Назва','OEM','UAH','USD','Категорія','Підкатегорія'))
        view.setColumnWidth(1,290)
        body.addWidget(view,1)
        self.detail_offset = 0
        count = label('')
        def update(reset=False):
            if reset:
                self.detail_offset = 0
            with closing(workflow.connect()) as db:
                matches = local_store.search(db,r['id'],search.text(),offset=self.detail_offset)
            data = [json.loads(item['payload']) for item in matches[:100]]
            fill(view,[(item['source_article'],tuple(item.get(key,'') for key in
                ('source_article','part_name','oem','price_uah','price_usd','category','subcategory'))) for item in data])
            count.setText(f'{self.detail_offset+1 if data else 0}–{self.detail_offset+len(data)}' if data else 'За цим запитом записів немає.')
            back.setEnabled(self.detail_offset>0)
            forward.setEnabled(len(matches)>100)
        def step(value):
            self.detail_offset += value
            update()
        back = button('← Назад',lambda:step(-100))
        forward = button('Далі →',lambda:step(100))
        controls(body,back,forward,count)
        search.textChanged.connect(lambda _:update(True))
        update()

    def attach_oracle(self, row):
        model = rule_key(row['model']).split()
        with closing(workflow.connect()) as db:
            vehicles = [vehicle for vehicle in db.execute(
                'SELECT * FROM vehicles WHERE source_modification_id IS NOT NULL ORDER BY model,year,id')
                if rule_key(vehicle['manufacturer'])==rule_key(row['manufacturer'])
                and model and rule_key(vehicle['model']).split()[:1]==model[:1]]
        if not vehicles:
            self.status.setText('У розділі «Збір» виберіть і збережіть модифікацію CarPot для цієї моделі.')
            return
        options = [f"{v['model']} · {v['year'] or '—'} · {v['modification']} · #{v['id']}" for v in vehicles]
        value,confirmed = QInputDialog.getItem(self,'Модифікація Oracle','Для порівняння назв',
                                               options,0,False)
        if confirmed:
            with closing(workflow.connect()) as db,db:
                db.execute('INSERT OR REPLACE INTO qt_oracle_reference VALUES (?,?)',
                           (row['id'],vehicles[options.index(value)]['id']))
            self.status.setText('Модифікацію для порівняння Oracle збережено.')

    def open_sync_for(self, job_id):
        self.show_page('sync')
        view = self.sync_table
        for index in range(view.rowCount()):
            if view.item(index,0).data(Qt.ItemDataRole.UserRole) == job_id:
                view.selectRow(index)
                break

    def refresh_prices(self, row):
        if self.parser.busy or self.parser.batch_active:
            self.status.setText('Збір уже активний. Заплануйте оновлення цін у масовій черзі.')
            return
        for name,key in (('brand','manufacturer'),('model','model'),('generation','generation'),
                         ('year','year'),('catalogue','catalogue')):
            self.collect_fields[name].setEditText(str(row[key] or ''))
        self.parser.job_id = row['id']
        self.parser.vehicle_id = row['vehicle_id']
        self.parser.vehicles = []
        if row['vehicle_id'] is not None:
            with closing(workflow.connect()) as db:
                self.parser.vehicles = db.execute('SELECT * FROM vehicles WHERE id=?',(row['vehicle_id'],)).fetchall()
        self.show_page('collect')
        self.collect_action(lambda:self.parser.single(refresh=True))

    def export_catalogue(self, job_id):
        destination = QFileDialog.getExistingDirectory(self,'Куди зберегти CSV')
        if destination:
            self.task('Формування CSV…',lambda:collector.export_csv(job_id,destination),
                      lambda result:self.status.setText(
                          f'CSV-файлів: {len(result[0])} · Записів: {result[1]} · До Review: {result[2]}'))

    def open_source(self, url):
        try:
            QDesktopServices.openUrl(QUrl(collector.source_url(url)))
        except ValueError as error:
            self.status.setText(str(error))

    def task(self, title, work, done):
        if self.task_busy:
            self.status.setText('Дочекайтеся завершення поточної операції.')
            return
        self.task_busy = True
        self.status.setText(title)
        def run():
            try:
                self.tasks.put((done,work(),None))
            except Exception as error:
                self.tasks.put((None,None,str(error)))
        threading.Thread(target=run,daemon=True).start()

    def notify(self, text):
        self.parser.events.put(('operation_status',text))

    def request_optimize(self, ids):
        if not ids:
            self.status.setText('Виберіть каталог для оптимізації.')
            return
        def run():
            results = {}
            with closing(workflow.connect()) as db:
                for job in ids:
                    try:
                        results[job] = workflow.optimize(db,job)
                    except ValueError as error:
                        results[job] = str(error)
            return results
        def finish(result):
            failures = [value for value in result.values() if isinstance(value,str)]
            self.show_page('optimize')
            self.status.setText(f'Опрацьовано каталогів: {len(result) - len(failures)}'
                                + (f' · {failures[0]}' if failures else ' · Далі порівняйте результат із CarPot.'))
        self.task('Оптимізація каталогів…',run,finish)

    def login(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('Вхід до Warehouse Staging')
        form = QFormLayout(dialog)
        form.addRow(label('Дані входу використовуються для поточної сесії.'))
        email, password = QLineEdit(), QLineEdit()
        password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow('Email',email)
        form.addRow('Пароль',password)
        remember = QCheckBox('Запам’ятати сесію у Windows')
        remember.setEnabled(os.name=='nt')
        form.addRow(remember)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText('Увійти')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Скасувати')
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec():
            credentials = email.text().strip(),password.text()
            remembered = remember.isChecked()
            self.task('Вхід до Warehouse Staging…',lambda:self.client.login(*credentials,remember=remembered),
                      lambda _:self.login_finished())

    def login_finished(self):
        self.status.setText('Сесію Warehouse Staging відкрито.')
        if self.screen == 'sync':
            self.auth_status.setText('Warehouse Staging · Сесію відкрито')

    def request_compare(self, ids):
        if not ids:
            self.status.setText('Виберіть каталоги для порівняння.')
            return
        def run():
            result, errors = {}, []
            with closing(workflow.connect()) as db:
                for job in ids:
                    try:
                        report = workflow.prepare_comparison(db,self.client,job,self.notify)
                    except ValueError as error:
                        errors.append(f'#{job}: {error}')
                        continue
                    result[job] = report
            return result,errors
        self.task('Порівняння з каталогом CarPot…',run,self.comparison_result)

    def comparison_result(self, result):
        reports,errors = result
        self.comparison_reports = reports
        self.status.setText(f'Порівняно каталогів: {len(reports)}' + (' · ' + ' · '.join(errors[:3]) if errors else ''))
        if reports:
            self.show_page('compare')

    def compare_page(self):
        body = self.page('compare','Порівняння з CarPot','Точні збіги назви та неоднозначні відповідності для Review')
        view = table(('Каталог','Нормалізована назва','Пропозиції','Відповідність CarPot','Збіги назв Oracle'))
        view.setColumnWidth(1,275)
        rows = [(job,(str(job),name,count,state,report['oracle_matches'].get(name,0))) for job,report in self.comparison_reports.items()
                for name,count,state in report['rows']]
        body.addWidget(view,1)
        fill(view,rows)
        for job,report in self.comparison_reports.items():
            body.addWidget(label(f"#{job} · {report['oracle_status']}"))
        controls(body,button('Перейти до Preview',lambda:self.show_page('sync'),primary=True))

    def optimize_page(self):
        self.load_library()
        body = self.page('optimize','Оптимізація каталогів','Нормалізація, усунення повторів і підготовка Review')
        reports = table(('Автомобіль','Покоління','Роки','Спостереження','Пропозиції','Прибрано повторів','До Review','Оптимізовано'))
        reports.setColumnWidth(0,210)
        with closing(workflow.connect()) as db:
            runs = db.execute('SELECT * FROM qt_optimization ORDER BY optimized_at DESC').fetchall()
        report_rows = [(r['job_id'],(f"{self.rows[r['job_id']]['manufacturer']} {self.rows[r['job_id']]['model']}",
                      self.rows[r['job_id']]['generation'],self.rows[r['job_id']]['years'],
                      r['input_count'],r['offer_count'],r['duplicate_count'],r['review_count'],stamp(r['optimized_at'])))
                      for r in runs if r['job_id'] in self.rows and self.rows[r['job_id']]['optimized']]
        empty = label('Почніть з оптимізації одного каталогу в бібліотеці або всіх зібраних каталогів.')
        body.addWidget(empty)
        body.addWidget(reports,1)
        fill(reports,report_rows,empty)
        review = table(('Артикул','Назва','Тип','Категорія','Сторона','Розташування','OEM','UAH','USD','Review'))
        review.setColumnWidth(1,210)
        review.setColumnWidth(9,265)
        note = label('Виберіть оптимізований каталог, щоб відкрити результати.')
        body.addWidget(note)
        body.addWidget(review,2)
        review.hide()
        query = QLineEdit(placeholderText='Пошук за артикулом, назвою, OEM або причиною Review')
        body.addWidget(query)
        offset = 0
        def show_review(reset=False):
            nonlocal offset
            if reset:
                offset = 0
            ids = selected(reports)
            if not ids:
                review.hide()
                return
            with closing(workflow.connect()) as db:
                rows,total = workflow.optimized_rows(db,ids[0],query.text(),offset)
            stored = next(run for run in runs if run['job_id']==ids[0])
            note.setText(f'{offset+1 if rows else 0}–{offset+len(rows)} із {total} пропозицій · '
                         f"Згорнуто {stored['input_count']-total if not query.text() else stored['duplicate_count']} спостережень")
            fill(review,[(item['source_article'],(item['source_article'],*(item.get(k,'') for k in
                 ('part_name','canonical_type','category','side','position','oem','price_uah','price_usd')),issue))
                 for item,issue in rows])
            review.show()
            previous.setEnabled(offset>0)
            following.setEnabled(offset+len(rows)<total)
        def step(amount):
            nonlocal offset
            offset += amount
            show_review()
        previous = button('← Попередня',lambda:step(-100))
        following = button('Наступна →',lambda:step(100))
        controls(body,previous,following)
        query.textChanged.connect(lambda _:show_review(True))
        reports.itemSelectionChanged.connect(lambda:show_review(True))
        review.cellDoubleClicked.connect(lambda row,_:QMessageBox.information(
            self,'Причина Review',review.item(row,9).text() or 'Потреби у Review немає.'))
        controls(body,button('Оптимізувати всі',lambda:self.request_optimize(list(self.rows))),
                 button('Порівняти вибрані з CarPot',lambda:self.request_compare(selected(reports)),primary=True),
                 button('Увійти до Warehouse',self.login),
                 button('Ручні правила',lambda:self.show_page('rules')))
        controls(body,button('Групи невідомих типів',lambda:self.one_selected(reports,self.open_review_groups)))
        if reports.rowCount():
            reports.selectRow(0)

    def open_review_groups(self, job_id):
        with closing(workflow.connect()) as db:
            groups=workflow.review_groups(db,job_id)
        dialog=QDialog(self)
        dialog.setWindowTitle('Групи невідомих типів')
        dialog.resize(950,580)
        layout=QVBoxLayout(dialog)
        layout.addWidget(label('Назви згруповано для перевірки. Нові типи потребують підтвердження.'))
        view=table(('Функціональна назва','Категорія','Підкатегорія','Артикули','Вихідні назви'))
        view.setColumnWidth(0,300)
        layout.addWidget(view)
        fill(view,[(key,(*key,len(value['articles']),len(value['titles']))) for key,value in groups.items()])
        def approve():
            keys=selected(view)
            if len(keys)!=1:
                return
            phrase,category,subcategory=keys[0]
            titles=groups[keys[0]]['titles']
            if not category or not subcategory:
                QMessageBox.information(dialog,'Потрібна категорія','Для цієї групи немає повного контексту категорії.')
                return
            proposed,ok=QInputDialog.getText(dialog,'Підтвердити групу',
                f'Українська назва для {len(titles)} вихідних назв')
            if ok and proposed.strip():
                with closing(workflow.connect()) as db,db:
                    db.execute('INSERT OR IGNORE INTO qt_type_rules VALUES (?,?,?,?)',
                               (phrase,category,subcategory,proposed.strip()))
                dialog.accept()
                self.request_optimize([job_id])
        controls(layout,button('Підтвердити назву групи',approve,primary=True))
        dialog.exec()

    def sync_page(self):
        self.load_library()
        body = self.page('sync','Синхронізація з CarPot','Виберіть каталоги та дію')
        card = panel(body)
        self.auth_status = label('Warehouse Staging · Сесію відкрито' if self.client.connected else 'Warehouse Staging · Потрібен вхід')
        card.addWidget(self.auth_status)
        controls(card,button('Увійти до Warehouse Staging',self.login),
                 button('Вийти з Warehouse',lambda:self.task('Вихід із Warehouse…',self.client.logout,
                    lambda _:self.show_page('sync'))))
        retained = self.last_sync_selection[:]
        view = self.catalogue_selection(body,sync=True)
        from PySide6.QtCore import QItemSelectionModel
        for index in range(view.rowCount()):
            if view.item(index,0).data(Qt.ItemDataRole.UserRole) in retained:
                view.selectionModel().select(view.model().index(index,0),
                    QItemSelectionModel.SelectionFlag.Select|QItemSelectionModel.SelectionFlag.Rows)
        self.sync_table = view
        brands = sorted({r['manufacturer'] for r in self.rows.values() if r['manufacturer']})
        self.sync_scope = combo(['Вибрані каталоги','Усі зібрані каталоги'] +
                               [f'Марка: {brand}' for brand in brands] +
                               sorted({f"Модель: {r['manufacturer']} {r['model']}" for r in self.rows.values()}))
        self.sync_size = label('')
        def update_scope():
            self.sync_size.setText(
                f'{self.sync_backup.name} · усі зібрані каталоги з копії' if self.sync_backup
                else f'Каталогів для завантаження: {len(self.upload_selection())}')
        self.sync_scope.currentIndexChanged.connect(update_scope)
        self.sync_table.itemSelectionChanged.connect(update_scope)
        def choose_backup():
            path,_ = QFileDialog.getOpenFileName(self,'Резервна копія Catalogue Studio',
                                                 filter='SQLite (*.sqlite3 *.sqlite *.db)')
            if path:
                from pathlib import Path
                self.sync_backup = Path(path)
                update_scope()
        def clear_backup():
            self.sync_backup = None
            update_scope()
        controls(body,self.sync_scope,self.sync_size)
        controls(body,button('Вибрати резервну копію SQLite',choose_backup),
                 button('Працювати з локальними каталогами',clear_backup))
        for profile,title in workflow.OPERATIONS.items():
            controls(body,button(title,lambda _,mode=profile:self.upload_catalogues(self.upload_selection(),mode,backup=self.sync_backup),
                                 primary=profile=='prices'))
        update_scope()

    def upload_selection(self):
        scope = self.sync_scope.currentText()
        if not self.sync_scope.currentIndex():
            return selected(self.sync_table)
        return [r['id'] for r in self.rows.values() if r['status'] in ('completed','partial','limited')
                and (self.sync_scope.currentIndex()==1 or scope==f"Марка: {r['manufacturer']}"
                     or scope==f"Модель: {r['manufacturer']} {r['model']}")]

    def upload_catalogues(self, ids, profile, *, backup=None):
        if (not ids and backup is None) or not self.client.connected:
            self.status.setText('Виберіть зібраний каталог і увійдіть до Warehouse Staging.')
            return
        actor = self.client.actor_id
        self.last_sync_selection = list(ids)
        def run():
            from pathlib import Path

            from catalogue_client import UnpublishedCatalogue

            with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
                path = Path(folder)/'catalogue.sqlite3'
                local_store.backup_database(backup or collector.DB_PATH,path)
                snapshot = stack.enter_context(closing(sqlite3.connect(path)))
                snapshot.row_factory = sqlite3.Row
                chosen = ids
                if backup is None:
                    ledger = stack.enter_context(closing(workflow.connect()))
                else:
                    snapshot.execute('PRAGMA trusted_schema=OFF')
                    from crawl_store import prepare as prepare_crawl

                    schema = snapshot.execute("SELECT name,type,sql FROM sqlite_master WHERE sql IS NOT NULL").fetchall()
                    tables = {name for name,kind,sql in schema if kind=='table' and sql.upper().startswith('CREATE TABLE')}
                    if snapshot.execute('PRAGMA user_version').fetchone()[0]!=20 or not {
                        'jobs','parts','collection_runs','studio_sync','name_rules','vehicles'
                    } <= tables or any(kind=='trigger' for _,kind,_ in schema):
                        raise ValueError('Потрібна резервна копія Catalogue Studio 2.0.')
                    snapshot.execute('DROP VIEW IF EXISTS catalogue_category_links')
                    snapshot.execute('DROP VIEW IF EXISTS catalogue_records')
                    prepare_crawl(snapshot)
                    workflow.ensure_schema(snapshot)
                    chosen = [r[0] for r in snapshot.execute(
                        "SELECT id FROM jobs WHERE status IN ('completed','partial','limited') ORDER BY id")]
                    if not chosen:
                        raise ValueError('У резервній копії немає зібраних каталогів.')
                    ledger = snapshot
                self.notify(f'Каталогів для завантаження: {len(chosen)}')
                for job in chosen:
                    if profile != 'prices':
                        workflow.ensure_optimized(snapshot,job)
                        try:
                            workflow.prepare_comparison(snapshot,self.client,job,self.notify)
                        except UnpublishedCatalogue:
                            # Local rules and the server's verified subset still apply.
                            pass
                plan, withheld = workflow.preview_jobs(ledger,self.client,chosen,profile,self.notify,
                                                      snapshot=snapshot,automatic=True)
                return profile,actor,plan,withheld,{}
        def done(result):
            self.preview_plan = result
            self.applied_report = result[2]
            self.show_page('result')
            self.status.setText('Завантаження завершено.')
        self.task(f'{workflow.OPERATIONS[profile]} · каталогів: {len(ids)}',run,done)

    def business_preview(self, ids, profile):
        if not ids:
            self.status.setText('Виберіть каталог для цієї операції.')
            return
        if not self.client.connected:
            self.status.setText('Для Preview увійдіть до Warehouse Staging.')
            return
        actor = self.client.actor_id
        self.preview_plan = None
        def run():
            with closing(workflow.connect()) as db:
                revisions = {job:workflow.revision(db,job) for job in ids}
                if profile!='prices':
                    for job in ids:
                        workflow.ensure_optimized(db,job)
                        if profile in ('catalogue','all') and not db.execute(
                            'SELECT compared_at FROM qt_optimization WHERE job_id=?',(job,)).fetchone()[0]:
                            workflow.prepare_comparison(db,self.client,job,self.notify)
                plan,withheld = workflow.preview_jobs(db,self.client,ids,profile,self.notify)
                if any(workflow.revision(db,job)!=rev for job,rev in revisions.items()):
                    raise ValueError('Локальний каталог оновився. Побудуйте новий Preview.')
                return profile,actor,plan,withheld,revisions
        self.task('Формування Preview Warehouse…',run,self.preview_done)

    def preview_done(self, plan):
        self.preview_plan = plan
        self.applied_report = None
        if any(state=='ready' for _,_,_,state in plan[2]):
            message='Перевірені пакети готові до застосування.'
        elif any(state=='review' and not report.get('verified_only') for _,_,report,state in plan[2]):
            message='Конфлікти блокують Apply. Перегляньте Review або перевірте піднабір без конфліктів.'
        else:
            message='Для цієї операції немає нових перевірених записів.'
        self.status.setText(message)
        self.show_page('result')

    def result_page(self):
        profile,_,plan,withheld,_ = self.preview_plan
        done = self.applied_report
        body = self.page('result','Результат імпорту' if done else 'Preview імпорту',
                         f'{workflow.OPERATIONS[profile]}  ·  Warehouse Staging')
        summary = panel(body)
        counts = {'inserted':0,'updated':0}
        skipped,conflicts = 0,0
        visible = done if done is not None else plan
        for _,_,report,_ in visible:
            offers = report.get('counts',{}).get('offers',{})
            for name in counts:
                counts[name] += offers.get(name,0)
            skipped += report.get('skipped_rows',0)+report.get('excluded_rows',0)
            conflicts += report.get('unresolved_total',0)
        if any(report.get('verified_only') for _,_,report,_ in visible):
            summary.addWidget(label('Конфліктні пропозиції поза планом: '+str(sum(len(report.get('excluded_offers',[])) for _,_,report,_ in visible))))
        summary.addWidget(label('Результат Warehouse' if done else 'Заплановані зміни','section'))
        summary.addWidget(label(f"Нові: {counts['inserted']}  ·  Оновлені: {counts['updated']}  ·  "
                                f"Пропущені сервером: {skipped}  ·  Конфлікти: {conflicts}"))
        summary.addWidget(label(f'У локальному Review залишено: {withheld}'))
        rows = []
        for _,remote,report,state in visible:
            changes = report.get('counts',{})
            for entity, values in changes.items():
                if values.get('inserted') or values.get('updated') or values.get('unchanged'):
                    kind = {'offers':'Пропозиції','prices':'Історія цін','sources':'Джерела','paths':'Шляхи каталогу',
                            'applications':'Зв’язки','categories':'Категорії','subcategories':'Підкатегорії',
                            'part_types':'Типи','manufacturers':'Марки','models':'Моделі'}.get(entity,entity)
                    rows.append((remote,(remote[:12],kind,values.get('inserted',0),values.get('updated',0),
                                         values.get('unchanged',0),{'applied':'Застосовано','ready':'Готовий','review':'Review'}.get(state,state))))
        view = table(('Дані','Нові','Оновлені','Без змін','Стан'))
        rows = [(key,values[1:]) for key,values in rows]
        body.addWidget(view,1)
        empty = label('Серверних змін для обраної операції немає.')
        body.addWidget(empty)
        fill(view,rows,empty)
        if done is not None:
            controls(body,button('Назад до синхронізації',lambda:self.show_page('sync')))
            return
        issues = [issue for _,_,report,_ in plan for issue in (report.get('issues',[])+report.get('review_issues',[]))]
        if issues:
            review = table(('Запис','Причина Review'))
            review.setColumnWidth(0,216)
            body.addWidget(review)
            fill(review,[(i,(item.get('name') or item.get('key','—'),item.get('reason','Потрібна перевірка')))
                         for i,item in enumerate(issues)])
        ready = any(state=='ready' for _,_,_,state in plan)
        action = button('Застосувати всі перевірені записи',self.request_apply,primary=True)
        action.setEnabled(bool(not done and ready))
        verified = button('Пропустити конфлікти й перевірити план',lambda:self.recheck_plan(True))
        verified.setEnabled(not done and any(state=='review' and not report.get('verified_only')
                                            for _,_,report,state in plan))
        retry = button('Повторити перевірку проблемних записів',lambda:self.recheck_plan(False))
        retry.setEnabled(bool(issues) or any(report.get('excluded_offers') for _,_,report,_ in visible))
        controls(body,action,verified,retry,button('Назад до синхронізації',lambda:self.show_page('sync')))

    def recheck_plan(self, verified_only):
        profile,actor,plan,withheld,revisions = self.preview_plan
        if not self.client.connected or self.client.actor_id!=actor:
            self.status.setText('Сесію змінено. Побудуйте новий Preview.')
            return
        def run():
            refreshed=[]
            with closing(workflow.connect()) as db:
                if any(workflow.revision(db,job)!=value for job,value in revisions.items()):
                    raise ValueError('Локальний каталог оновився. Побудуйте новий Preview.')
                for local,remote,report,state in self.applied_report or plan:
                    if state=='applied' and not verified_only and report.get('excluded_offers'):
                        child=self.client.retry_catalogue_review(remote)
                        remote,state,report=child['id'],child['status'],child['report']
                        with db:
                            db.execute('''INSERT OR IGNORE INTO studio_sync(job_id,batch_hash,payload,updated_at,server_id,status)
                                          SELECT job_id,?,payload,?,?,? FROM studio_sync WHERE id=?''',
                                       ('retry:'+remote,now(),remote,state,local))
                        local=db.execute('SELECT id FROM studio_sync WHERE batch_hash=?',('retry:'+remote,)).fetchone()[0]
                        if state!='applied':
                            outcome=price_sync.wait(self.client,remote,self.client.preview_catalogue(remote),self.notify)
                            state,report=outcome['status'],outcome['report']
                            price_sync.update(db,local,state,report=report)
                    elif state!='applied' and (state=='review' or report.get('verified_only')):
                        outcome = price_sync.wait(self.client,remote,
                            self.client.preview_catalogue(remote,verified_only=verified_only),self.notify)
                        state,report = outcome['status'],outcome['report']
                        price_sync.update(db,local,state,report=report)
                    refreshed.append((local,remote,report,state))
            return profile,actor,refreshed,withheld,revisions
        self.task('Warehouse перевіряє оновлений план…',run,self.preview_done)

    def request_apply(self):
        profile,actor,plan,_,revisions = self.preview_plan
        if not self.client.connected or self.client.actor_id != actor:
            self.status.setText('Сесію змінено. Побудуйте новий Preview.')
            return
        report = QMessageBox.question(self,'Підтвердити Preview',
            f'{workflow.OPERATIONS[profile]} у Warehouse Staging? Пакети з Review залишаться без застосування.')
        if report != QMessageBox.StandardButton.Yes:
            return
        def run():
            with closing(workflow.connect()) as db:
                if any(workflow.revision(db,job)!=value for job,value in revisions.items()):
                    raise ValueError('Локальний каталог оновився. Побудуйте новий Preview.')
                ready = [(local,remote,report) for local,remote,report,state in plan if state=='ready']
                def stale():
                    return any(workflow.revision(db,job)!=value for job,value in revisions.items())
                price_sync.apply(db,self.client,ready,self.notify,stopped=stale)
                results = []
                for local,remote,_,state in plan:
                    if state in ('ready','applied'):
                        saved = db.execute('SELECT report FROM studio_sync WHERE id=? AND status=?',
                                           (local,'applied')).fetchone()
                        if saved:
                            results.append((local,remote,json.loads(saved[0]),'applied'))
                return results
        def done(report):
            self.applied_report = report
            self.show_page('result')
            self.status.setText(f'Warehouse підтвердив застосування пакетів: {len(report)}.')
        self.task('Застосування перевіреного плану…',run,done)

    def collect_page(self):
        body = self.page('collect','Збір каталогу Aleto','Виберіть автомобіль у довіднику або вставте URL каталогу')
        card = panel(body)
        form = QFormLayout()
        fields = {name:combo([],True) for name in ('brand','model','generation','year','catalogue')}
        for name,text in (('brand','Марка'),('model','Модель'),('generation','Покоління'),('year','Рік'),
                          ('catalogue','Каталог Aleto / URL')):
            form.addRow(text,fields[name])
        card.addLayout(form)
        self.collect_fields = fields
        self.parser = QtCollector(self,**fields)
        self.saved_vehicles = combo([])
        self.load_vehicles()
        form.addRow('Мої автомобілі', self.saved_vehicles)
        self.saved_vehicles.activated.connect(self.choose_saved_vehicle)
        self.vehicle_note = label('Вибір збереженого авто пов’язує його з новим збором.')
        card.addWidget(self.vehicle_note)
        controls(card,button('Розпізнати VIN',self.decode_vin),
                 button('Вибрати модифікацію CarPot',self.oracle_directory),
                 button('Зберегти авто',self.save_vehicle))
        for name in ('brand','model','generation','year'):
            fields[name].activated.connect(lambda _,key=name:self.cascade(key))
        controls(card,button('Почати збір',lambda:self.collect_action(self.parser.single),primary=True),
                 button('Знайти каталоги',self.parser.find_catalogues),
                 button('Оновити довідник',self.parser.refresh_directory))
        controls(card,button('Призупинити',self.parser.pause),button('Зупинити',self.parser.cancel))
        self.collect_log = QPlainTextEdit(readOnly=True)
        self.collect_log.setPlaceholderText('Тут відображатимуться сторінки та повідомлення активного збору.')
        self.collect_log.document().setMaximumBlockCount(200)
        body.addWidget(self.collect_log,1)
        self.cascade()

    def load_vehicles(self):
        with closing(workflow.connect()) as db:
            self.parser.vehicles = db.execute('SELECT * FROM vehicles ORDER BY manufacturer,model,year,id').fetchall()
        self.saved_vehicles.clear()
        self.saved_vehicles.addItem('Виберіть збережене авто',None)
        for row in self.parser.vehicles:
            self.saved_vehicles.addItem(f"{row['manufacturer']} {row['model']} {row['year'] or ''} · #{row['id']}",row['id'])

    def set_vehicle(self, make, model, year, generation=''):
        for key,value in (('brand',make),('model',model),('year',year),('generation',generation),('catalogue','')):
            self.collect_fields[key].setEditText(str(value or ''))
        self.parser.job_id = None
        self.parser.vehicle_id = None
        self.cascade()

    def choose_saved_vehicle(self, index):
        self.vin_candidate = self.modification_candidate = None
        identity = self.saved_vehicles.itemData(index)
        self.parser.vehicle_id = None
        if identity is not None:
            row = next(item for item in self.parser.vehicles if item['id']==identity)
            self.set_vehicle(row['manufacturer'],row['model'],row['year'],row['generation'])
            self.parser.vehicle_id = identity
            self.vehicle_note.setText(' · '.join(str(row[key]) for key in ('modification','engine','drive','transmission')
                                                if row[key]) or 'Вибрано збережений автомобіль.')

    def decode_vin(self):
        text, accepted = QInputDialog.getText(self,'Розпізнати VIN','17 символів VIN')
        if not accepted:
            return
        vin = text.strip().upper()
        if not re.fullmatch('[A-HJ-NPR-Z0-9]{17}',vin):
            self.status.setText('VIN має містити 17 літер або цифр без I, O, Q.')
            return
        from_carpot = self.client.connected
        def read():
            if from_carpot:
                decoded = self.client.decode(vin)
                return {key:decoded.get(key) for key in ('manufacturer','model','year','engine','drive_type',
                        'transmission','fuel_type','engine_displacement_l')}
            endpoint = f'https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/{vin}?format=json'
            with urlopen(Request(endpoint,headers={'User-Agent':collector.USER_AGENT}),timeout=10) as response:
                result = json.loads(response.read(256_000))['Results'][0]
            if not result.get('Make') or not result.get('Model'):
                raise ValueError('NHTSA не визначив марку або модель.')
            return {key:result.get(source) for key,source in {
                'manufacturer':'Make','model':'Model','year':'ModelYear','engine':'EngineModel',
                'drive_type':'DriveType','transmission':'TransmissionStyle','fuel_type':'FuelTypePrimary',
                'engine_displacement_l':'DisplacementL'}.items()}
        def done(result):
            self.modification_candidate = None
            self.vin_candidate = vin,result,'carpot_vin' if from_carpot else 'nhtsa_vpic'
            self.set_vehicle(result['manufacturer'],result['model'],result['year'])
            self.vehicle_note.setText('Перевірте розпізнані характеристики та натисніть «Зберегти авто».')
        self.task('Розпізнавання VIN…',read,done)

    def oracle_directory(self):
        if not self.client.connected:
            self.status.setText('Увійдіть до Warehouse Staging, щоб вибрати модифікацію CarPot.')
            return
        from catalogue_client import includes_year
        try:
            value = self.collect_fields['year'].currentText().strip()
            year = int(value) if value else None
        except ValueError:
            self.status.setText('Вкажіть коректний рік або залиште поле порожнім.')
            return
        manufacturer = self.collect_fields['brand'].currentText().strip()
        kind_name, accepted = QInputDialog.getItem(self,'Модифікація CarPot','Тип автомобіля',
                                                   ['Легкові','Вантажні'],0,False)
        if not accepted:
            return
        kind = 'passenger' if kind_name=='Легкові' else 'commercial'
        def choose(level, parents=()):
            def read():
                items = []
                cursor = 0
                while cursor is not None:
                    found,cursor,_ = self.client.page(level,kind=kind,parent=parents[-1]['id'] if parents else None,
                                                      name=manufacturer if level=='make' else '',after=cursor)
                    items.extend(found)
                return items
            def done(items):
                if level=='modification' and year:
                    items = [r for r in items if includes_year(r.get('construction_interval'),year)]
                if not items:
                    self.status.setText('У довіднику немає відповідних записів. Перевірте вибір або рік.')
                    return
                values = [f"{r['name']} · #{r['id']}" for r in items]
                selected_value, accepted = QInputDialog.getItem(
                    self,'Модифікація CarPot',{'make':'Марка','model':'Модель','modification':'Модифікація'}[level],
                    values,0,False)
                if accepted:
                    selection = items[values.index(selected_value)]
                    if level!='modification':
                        choose('model' if level=='make' else 'modification',(*parents,selection))
                    else:
                        make,model = (item['name'] for item in parents)
                        self.set_vehicle(make,model,year)
                        self.modification_candidate = (make,model,year,selection)
                        self.vehicle_note.setText(f"Вибрано модифікацію CarPot: {selection['name']}")
            self.task('Читання довідника CarPot…',read,done)
        choose('make')

    def save_vehicle(self):
        try:
            make,model,year,generation = self.parser._vehicle()
            vin = None
            details = {}
            source = 'manual'
            if self.vin_candidate:
                value,record,provider = self.vin_candidate
                if (record['manufacturer'].casefold(),record['model'].casefold())==(make.casefold(),model.casefold()):
                    vin,source = value,provider
                    for key,field in (('engine','engine'),('fuel','fuel_type'),('drive','drive_type'),
                                      ('transmission','transmission'),('displacement','engine_displacement_l')):
                        details[key] = record.get(field)
            modification = getattr(self,'modification_candidate',None)
            if modification and modification[:3]==(make,model,year):
                selected_modification = modification[3]
                details.update(source_modification_id=selected_modification['id'],
                               modification=selected_modification['name'])
            with closing(workflow.connect()) as db,db:
                identity = local_store.add_vehicle(db,make,model,year,generation,vin=vin,source=source,**details)
            self.load_vehicles()
            self.saved_vehicles.setCurrentIndex(self.saved_vehicles.findData(identity))
            self.parser.vehicle_id = identity
            self.vehicle_note.setText('Автомобіль збережено. Виберіть або знайдіть каталог Aleto.')
        except (ValueError,sqlite3.Error) as error:
            self.status.setText(str(error))

    def collect_action(self, action):
        try:
            action()
        except (ValueError,OSError) as error:
            self.status.setText(str(error))

    def cascade(self, changed=None):
        with closing(workflow.connect()) as db:
            rows = batch_store.directory(db)
        names = {'brand':'manufacturer','model':'model','generation':'generation','year':'year','catalogue':'url'}
        reset = False
        for name,key in names.items():
            field = self.collect_fields[name]
            current = '' if reset else field.currentText()
            if name=='year':
                values = {str(year) for r in rows if r['first_year']
                          for year in range(r['first_year'],(r['last_year'] or datetime.now().year)+1)}
            else:
                values = {r[key] for r in rows if r[key]}
            field.blockSignals(True)
            field.clear()
            field.addItems(['',*sorted(values,key=str.casefold)])
            field.setEditText(current)
            field.blockSignals(False)
            reset = reset or changed==name
            if current and name=='year' and current.isdigit():
                rows = [r for r in rows if (r['first_year'] or 0)<=int(current)<=(r['last_year'] or 9999)]
            elif current and name!='year':
                rows = [r for r in rows if r[key].casefold()==current.casefold()]

    def batch_page(self):
        body = self.page('batch','Масовий парсинг','Одна активна задача, постійна черга та збереження прогресу')
        top = panel(body)
        self.batch_stats = label('','section')
        self.batch_progress = QProgressBar()
        self.batch_help = label('')
        top.addWidget(self.batch_stats)
        top.addWidget(self.batch_progress)
        top.addWidget(self.batch_help)
        controls(top,button('Запустити',self.parser.begin_batch,primary=True),
                 button('Пауза',self.pause_queue),
                 button('Продовжити',lambda:self.parser.begin_batch(resume=True)),
                 button('Зупинити',lambda:self.parser.stop_batch(cancel=True)),
                 button('Оновити довідник',self.parser.refresh_directory))
        self.batch_table = table(('Марка','Модель','Покоління','Роки','Стан','Пріоритет','Сторінки',
                                  'Пропозиції','OEM','Ціни','Остання помилка'))
        self.batch_table.setColumnWidth(10,290)
        self.batch_empty = label('Черга порожня. Виберіть каталоги в довіднику нижче.')
        body.addWidget(self.batch_empty)
        body.addWidget(self.batch_table,2)
        controls(body,button('Повторити невдалі',self.retry_queue),
                 button('Підвищити пріоритет',lambda:self.priority_queue(1)),
                 button('Знизити пріоритет',lambda:self.priority_queue(-1)),
                 button('Вилучити з черги',self.remove_queue))
        with closing(workflow.connect()) as db:
            entries = batch_store.directory(db)
            mode = batch_store.pref(db,'mode','collect')
            order = batch_store.pref(db,'sort','selected')
            updated = batch_store.pref(db,'directory_updated_at')
        self.batch_order = combo(['За абеткою','За порядком вибору','За пріоритетом','Ще не зібрані','Давно не оновлені'])
        order_keys = ('alphabet','selected','priority','new','stale')
        self.batch_order.setCurrentIndex(order_keys.index(order))
        self.batch_order.currentIndexChanged.connect(lambda index:self.set_batch_preference('sort',order_keys[index]))
        self.batch_mode = combo(['Лише збір','Збір та оптимізація','Збір та Preview цін','Погоджена автообробка цін'])
        mode_keys = ('collect','optimize','preview','auto')
        self.batch_mode.setCurrentIndex(mode_keys.index(mode))
        self.batch_mode.currentIndexChanged.connect(lambda index:self.select_batch_mode(mode_keys[index]))
        controls(body,self.batch_order,self.batch_mode)
        body.addWidget(label(f"Довідник Aleto · {len(entries)} каталогів · оновлено {stamp(updated)}",'section'))
        scope = combo(['Вибрані каталоги','Усі покоління вибраних моделей',
                       'Усі моделі однієї марки','Усі моделі вибраних марок','Усі виробники'])
        skip = QCheckBox('Пропускати завершені')
        skip.setChecked(True)
        controls(body,scope,skip)
        self.batch_choices = table(('Марка','Модель','Покоління','Роки','Стан'))
        self.batch_choices.setMinimumHeight(155)
        query = QLineEdit(placeholderText='Фільтр довідника за маркою або моделлю')
        body.addWidget(query)
        body.addWidget(self.batch_choices,1)
        def lookup(*_):
            fill(self.batch_choices,[(r['url'],(r['manufacturer'],r['model'],r['generation'],
                 f"{r['first_year'] or '—'}–{r['last_year'] or '…'}",collector.JOB_STATUS.get(r['queue_state'] or r['local_state'],
                     'Виконується' if r['queue_state']=='running' else 'Новий')))
                 for r in entries if query.text().casefold() in f"{r['manufacturer']} {r['model']} {r['generation']}".casefold()])
        query.textChanged.connect(lookup)
        lookup()
        def enqueue(refresh=False):
            urls = set(selected(self.batch_choices))
            chosen = [item for item in entries if item['url'] in urls]
            makers = list(dict.fromkeys(row['manufacturer'] for row in chosen))
            mode = ('entries','model','make','many','all')[scope.currentIndex()]
            try:
                targets = batch_store.selected_entries(entries,mode,makers,chosen)
            except ValueError as error:
                self.status.setText(str(error))
                return
            if not targets:
                self.status.setText('Виберіть автомобілі в нижній таблиці.')
                return
            with closing(workflow.connect()) as db:
                number = batch_store.enqueue(db,targets,refresh=refresh,skip_completed=skip.isChecked())
            self.refresh_batch()
            self.status.setText(f'Додано завдань: {number}. Наявні завдання збережено.')
        controls(body,button('Вибрати всі',self.batch_choices.selectAll),button('Скинути',self.batch_choices.clearSelection),
                 button('Додати до черги',enqueue,primary=True),button('Запланувати оновлення цін',lambda:enqueue(True)))
        self.refresh_batch()

    def pause_queue(self):
        if self.parser.batch_active:
            self.parser.stop_batch()

    def set_batch_preference(self, key, value):
        with closing(workflow.connect()) as db,db:
            batch_store.set_pref(db,key,value)
        if self.screen=='batch':
            self.refresh_batch()

    def select_batch_mode(self, mode):
        if mode=='auto':
            if not self.client.connected:
                self.status.setText('Спочатку увійдіть до Warehouse Staging.')
                self.batch_mode.setCurrentIndex(0)
                return
            dialog = QDialog(self)
            dialog.setWindowTitle('Погодження автоматичного оновлення цін')
            form = QFormLayout(dialog)
            uah,usd = QLineEdit(),QLineEdit()
            form.addRow('Гранична ціна UAH',uah)
            form.addRow('Гранична ціна USD',usd)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            form.addRow(buttons)
            if not dialog.exec():
                self.batch_mode.setCurrentIndex(0)
                return
            from decimal import Decimal, InvalidOperation
            try:
                for value in (uah.text(),usd.text()):
                    if not Decimal(value).is_finite() or Decimal(value)<=0:
                        raise InvalidOperation
            except InvalidOperation:
                self.status.setText('Введіть додатні обмеження в обох валютах.')
                self.batch_mode.setCurrentIndex(0)
                return
            with closing(workflow.connect()) as db,db:
                for key,value in (('ceiling_uah',uah.text()),('ceiling_usd',usd.text()),('auto_actor',str(self.client.actor_id))):
                    batch_store.set_pref(db,key,value)
        self.set_batch_preference('mode',mode)

    def queue_write(self, sql, args=()):
        with closing(workflow.connect()) as db,db:
            db.execute(sql,args)
        self.refresh_batch()

    def retry_queue(self):
        self.queue_write("UPDATE batch_queue SET status='queued', error='' WHERE status IN ('failed','partial','limited')")

    def priority_queue(self, change):
        for job in selected(self.batch_table):
            self.queue_write("UPDATE batch_queue SET priority=priority+? WHERE id=? AND status<>'running'",(change,job))

    def remove_queue(self):
        for job in selected(self.batch_table):
            self.queue_write("DELETE FROM batch_queue WHERE id=? AND status<>'running'",(job,))

    def refresh_batch(self):
        with closing(workflow.connect()) as db:
            order = batch_store.pref(db,'sort','selected')
            mode = batch_store.pref(db,'mode','collect')
            blocked = batch_store.pref(db,'blocked')
            jobs = db.execute('SELECT * FROM batch_queue ORDER BY '+batch_store.ORDERS[order]).fetchall()
            ranges = {r['url']:(r['first_year'],r['last_year']) for r in db.execute('SELECT * FROM aleto_directory')}
            seconds = db.execute("""SELECT coalesce(sum(max(0,unixepoch(coalesce(finished_at,?))-unixepoch(started_at))),0)
                           FROM collection_runs WHERE job_id IN (SELECT job_id FROM batch_queue)""",(now(),)).fetchone()[0]
        done = sum(r['status'] in batch_store.TERMINAL for r in jobs)
        active = next((f"{r['manufacturer']} {r['model']} · {r['generation']}" for r in jobs if r['status']=='running'),'—')
        self.batch_progress.setRange(0,max(1,len(jobs)))
        self.batch_progress.setValue(done)
        self.batch_progress.setFormat(f'{done} з {len(jobs)} опрацьовано')
        self.batch_stats.setText(f"Активний: {active}  ·  Пропозиції: {sum(r['offers'] for r in jobs)}  ·  "
                                 f"OEM: {sum(r['oem'] for r in jobs)}  ·  Ціни: {sum(r['prices'] for r in jobs)}  ·  "
                                 f"Час: {seconds//3600} год {seconds//60%60} хв")
        modes = {'collect':'Лише збір. Оптимізацію можна запустити з бібліотеки.',
                 'optimize':'Після збору каталог буде автоматично оптимізовано.',
                 'preview':'Після збору готується Preview відомих цін у Staging.',
                 'auto':'Автоматично оновлюються лише знайомі ціни у погоджених межах.'}
        self.batch_help.setText(('Чергу призупинено: '+blocked+' Перевірте доступ і продовжіть. ' if blocked else '')+modes[mode])
        states = {'queued':'Очікує','running':'Виконується','paused':'Призупинено','completed':'Завершено',
                  'failed':'Помилка','partial':'Частково','limited':'Ліміт','cancelled':'Скасовано'}
        def years(r):
            first,last = ranges.get(r['url'],(None,None))
            return f'{first}–{last or "…"}' if first else r['year'] or '—'
        fill(self.batch_table,[(r['id'],(r['manufacturer'],r['model'],r['generation'],years(r),states[r['status']],
             r['priority'],r['pages'],r['offers'],r['oem'],r['prices'],r['error'])) for r in jobs],self.batch_empty)

    def history_page(self):
        body = self.page('history','Історія збору','Окремі запуски, час роботи та ефективність обходу')
        view = table(('Авто','Початок UTC','Стан','Сторінки','Помилки','Запити','Пропущені URL','Повтори','Кодування'))
        empty = label('Історія з’явиться після першого запуску.')
        body.addWidget(empty)
        body.addWidget(view,1)
        with closing(workflow.connect()) as db:
            rows = db.execute("""SELECT r.*,j.manufacturer,j.model,e.requests,e.aliases,e.repeated,e.encoding_warnings
                         FROM collection_runs r JOIN jobs j ON j.id=r.job_id
                         LEFT JOIN crawl_efficiency e ON e.run_id=r.id ORDER BY r.id DESC""").fetchall()
        fill(view,[(r['id'],(f"{r['manufacturer']} {r['model']}",stamp(r['started_at']),
             collector.JOB_STATUS.get(r['status'],r['status']),r['processed'],r['errors'],
             r['requests'],r['aliases'],r['repeated'],r['encoding_warnings'])) for r in rows],empty)

    def export_diagnostic_database(self):
        destination,_ = QFileDialog.getSaveFileName(self,'Створити перевірену копію SQLite',
                                                    'carpot-diagnostic.sqlite3','SQLite (*.sqlite3)')
        if destination:
            self.task('Перевірка та резервне копіювання SQLite…',
                      lambda:local_store.backup_database(collector.DB_PATH,destination),
                      lambda _:self.status.setText('Перевірену діагностичну копію збережено.'))

    def rules_page(self):
        body = self.page('rules','Ручні правила','Додатковий словник назв, який застосовується під час наступної оптимізації')
        controls(body,button('Експорт діагностичної копії SQLite',self.export_diagnostic_database))
        box = panel(body)
        original = QLineEdit(placeholderText='Вихідна назва')
        canonical = QLineEdit(placeholderText='Підтверджена назва')
        def save():
            if not rule_key(original.text()) or not canonical.text().strip():
                self.status.setText('Заповніть обидві назви.')
                return
            with closing(workflow.connect()) as db,db:
                db.execute('INSERT OR REPLACE INTO name_rules VALUES (?,?)',(rule_key(original.text()),canonical.text().strip()))
            self.show_page('rules')
        controls(box,original,canonical,button('Зберегти правило',save,primary=True))
        view = table(('Вихідна назва','Підтверджена назва'))
        body.addWidget(view,1)
        empty = label('Додаткових ручних правил ще немає.')
        body.addWidget(empty)
        with closing(workflow.connect()) as db:
            fill(view,[(r[0],tuple(r)) for r in db.execute('SELECT * FROM name_rules ORDER BY original')],empty)

    def tick(self):
        try:
            if self.screen=='batch':
                self.refresh_batch()
            elif self.screen in ('library','sync') and self.parser.busy:
                self.load_library()
                (self.library_refresh if self.screen=='library' else self.sync_refresh)()
        except Exception as error:
            self.status.setText(str(error))

    def poll(self):
        try:
            while True:
                done,result,error = self.tasks.get_nowait()
                self.task_busy = False
                if error:
                    self.status.setText(error)
                else:
                    done(result)
        except queue.Empty:
            pass
        try:
            while True:
                event,value = self.parser.events.get_nowait()
                if event=='operation_status':
                    self.status.setText(value)
                elif event in ('status','error'):
                    if self.screen in ('batch','collect'):
                        self.status.setText(value)
                    elif event=='error' and not self.task_busy:
                        self.status.setText('Збір Aleto · '+value)
                elif event=='log':
                    self.collect_log.appendPlainText(value)
                elif event=='job':
                    self.parser.job_id = value
                elif event=='refresh' and self.screen=='library':
                    self.load_library()
                    self.library_refresh()
                elif event=='busy':
                    self.parser._set_busy(value)
                    if not value:
                        self.parser.unlock_single()
                        self.tick()
                elif event=='batch_done':
                    self.parser._batch_done(value)
                elif event=='directory':
                    self.cascade()
                    if self.screen=='batch':
                        self.show_page('batch')
                elif event=='candidates':
                    box = self.collect_fields['catalogue']
                    box.clear()
                    box.addItems(value)
                    self.status.setText(f'Знайдено каталогів: {len(value)}')
        except queue.Empty:
            pass

    def closeEvent(self, event):
        if self.task_busy or self.parser.busy or self.parser.batch_active:
            self.status.setText('Дочекайтеся поточної операції або призупиніть збір перед закриттям.')
            event.ignore()
        else:
            event.accept()


def application():
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle('Fusion')
    app.setFont(QFont('Segoe UI',10))
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window,QColor('#10151d'))
    palette.setColor(QPalette.ColorRole.WindowText,QColor('#e8eef6'))
    palette.setColor(QPalette.ColorRole.Base,QColor('#142030'))
    palette.setColor(QPalette.ColorRole.Text,QColor('#e8eef6'))
    palette.setColor(QPalette.ColorRole.Highlight,QColor('#245e63'))
    app.setPalette(palette)
    app.setStyleSheet(STYLE)
    return app


def main():
    from pathlib import Path
    app = application()
    legacy = collector.DATA_DIR
    collector.DATA_DIR = Path(os.environ.get('CARPOT_STUDIO_DATA_DIR') or legacy.with_name('LocalAleto-Qt'))
    collector.DB_PATH = collector.DATA_DIR/'local_aleto.sqlite3'
    try:
        if collector.DB_PATH.is_file():
            with closing(sqlite3.connect(collector.DB_PATH.resolve().as_uri()+'?mode=ro',uri=True)) as current:
                local_store.check_integrity(current)
        if not collector.DB_PATH.exists():
            previous = next((path for path in (legacy/'local_aleto.sqlite3',
                legacy.with_name('LocalAleto-v1.1')/'local_aleto.sqlite3',collector.SEED_DB) if path.is_file()),None)
            if previous:
                with tempfile.TemporaryDirectory() as directory:
                    snapshot = Path(directory)/collector.DB_PATH.name
                    local_store.backup_database(previous,snapshot)
                    local_store.install_seed(snapshot,collector.DB_PATH)
                with closing(workflow.connect()) as clone,clone:
                    clone.execute("UPDATE collection_runs SET status='interrupted',finished_at=? WHERE status='running'",
                                  (now(),))
                    clone.execute("UPDATE batch_queue SET status='paused' WHERE status='running'")
        window = Studio(legacy_db=legacy/'local_aleto.sqlite3')
        window.show()
        app.exec()
    except Exception:
        collector.DATA_DIR.mkdir(parents=True,exist_ok=True)
        error_path = collector.DATA_DIR/'fatal-error.log'
        error_path.write_text(traceback.format_exc(),encoding='utf-8')
        QMessageBox.critical(None,'CarPot',f'Програму не запущено. {error_path}' if not isinstance(sys.exception(),sqlite3.DatabaseError)
                             else f'Не вдалося перевірити SQLite. Збережіть вихідну базу для діагностики. {error_path}')
        raise
