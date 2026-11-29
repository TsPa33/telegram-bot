"""Onyx shell around the existing vehicle, collection and catalogue workflow."""
from contextlib import closing
import tkinter as tk
from tkinter import ttk

import studio_store
from batch_panel import BatchPanel

BG = '#0e131a'
PANEL = '#161f29'
TEXT = '#f3f7fd'
MUTED = '#a9bbcf'
ACCENT = '#21c9bb'


class Studio:
    def __init__(self, owner, connect):
        self.owner = owner
        self.connect = connect
        self.root = owner.root
        self.root.configure(bg=BG)
        header = tk.Frame(self.root, background=BG, padx=16, pady=12)
        header.pack(fill='x')
        tk.Label(header, text='CarPot', bg=BG, fg=TEXT, font=('Segoe UI Semibold', 19)).pack(side='left')
        tk.Label(header, text='Catalogue Studio 2.0', bg=BG, fg=MUTED, font=('Segoe UI', 11)).pack(side='left', padx=9)
        shell = tk.Frame(self.root, bg=BG)
        shell.pack(fill='both', expand=True)
        nav = tk.Frame(shell, bg=BG, padx=10)
        nav.pack(side='left', fill='y')
        self.content = tk.Frame(shell, bg=BG)
        self.content.pack(side='left', expand=True, fill='both')
        self.workflow = ttk.Frame(self.content, style='Dark.TFrame')
        self.pages = {'workflow': self.workflow}
        self.buttons = {}
        for key, label in (('overview','Огляд'),('workflow','Парсинг і каталоги'),
                           ('batch','Масовий парсинг'),('history','Історія'),('optimization','Оптимізація'),
                           ('sync','Синхронізація'),('settings','Налаштування')):
            button = tk.Button(nav,text=label,command=lambda page=key:self.show(page),anchor='w',
                               bd=0,relief='flat',bg=BG,fg=MUTED,activebackground=PANEL,
                               activeforeground=ACCENT,padx=9,pady=9)
            button.pack(fill='x')
            self.buttons[key] = button
        self.active = None

    def show(self, key):
        if self.active:
            self.pages[self.active].pack_forget()
        if key != 'workflow':
            if key in self.pages:
                self.pages[key].destroy()
            self.pages[key] = page = tk.Frame(self.content, bg=BG, padx=14, pady=10)
            with closing(self.connect()) as db:
                if key == 'overview':
                    self.overview(page, studio_store.metrics(db))
                elif key == 'batch':
                    self.heading(page,'Масовий парсинг')
                    self.batch_panel=BatchPanel(page,self.owner,self.connect)
                elif key == 'history':
                    self.history(page, db)
                elif key == 'optimization':
                    self.optimization(page, db)
                elif key == 'sync':
                    self.sync(page, db)
                else:
                    self.heading(page, 'Налаштування')
                    tk.Label(page,text=str(self.owner.data_directory),bg=BG,fg=MUTED,
                             wraplength=600,justify='left').pack(anchor='w')
        self.active = key
        self.pages[key].pack(fill='both', expand=True)
        for name, button in self.buttons.items():
            button.configure(bg='#18383c' if name == key else BG,fg=ACCENT if name == key else MUTED)

    @staticmethod
    def heading(page, title):
        tk.Label(page,text=title,bg=BG,fg=TEXT,font=('Segoe UI Semibold',18)).pack(anchor='w',pady=(0,12))

    def overview(self, page, data):
        self.heading(page, 'Центр управління каталогами')
        grid = tk.Frame(page,bg=BG)
        grid.pack(fill='x')
        for column in range(2):
            grid.columnconfigure(column,weight=1,uniform='card')
        for index, (label,value) in enumerate((('Пропозиції',data['offers']),('OEM та ціни',data['both']),
                                                ('Збережені автомобілі',data['vehicles']),
                                                ('Застосовані пакети цін',data['synced']))):
            card=tk.Frame(grid,bg=PANEL,padx=14,pady=12)
            card.grid(row=index//2,column=index%2,sticky='ew',padx=(0,8),pady=(0,8))
            tk.Label(card,text=label,bg=PANEL,fg=MUTED).pack(anchor='w')
            tk.Label(card,text=f'{value:,}'.replace(',',' '),bg=PANEL,fg=TEXT,
                     font=('Segoe UI Semibold',20)).pack(anchor='w')
        box=tk.Frame(page,bg=PANEL,padx=12,pady=10)
        box.pack(fill='both',expand=True,pady=(6,8))
        tk.Label(box,text='Каталоги автомобілів',bg=PANEL,fg=TEXT,
                 font=('Segoe UI Semibold',12)).pack(anchor='w')
        if not data['catalogues']:
            tk.Label(box,text='Ще немає зібраних каталогів',bg=PANEL,fg=MUTED).pack(anchor='w',pady=10)
        else:
            maximum = max(count for _,_,count in data['catalogues'])
            style = ttk.Style()
            style.configure('Studio.Horizontal.TProgressbar', troughcolor='#293746', background=ACCENT,
                            bordercolor=PANEL, lightcolor=ACCENT, darkcolor=ACCENT)
            for make,model,count in data['catalogues'][:6]:
                meter = tk.Frame(box,bg=PANEL)
                meter.pack(fill='x',pady=(6,0))
                tk.Label(meter,text=f'{make} {model}',bg=PANEL,fg=TEXT).pack(side='left')
                tk.Label(meter,text=f'{count:,}'.replace(',',' '),bg=PANEL,fg=ACCENT).pack(side='right')
                ttk.Progressbar(box,style='Studio.Horizontal.TProgressbar',maximum=maximum,
                                value=count).pack(fill='x',pady=(2,0))
            if len(data['catalogues']) > 6:
                ttk.Button(box,text='Усі збережені каталоги',command=lambda:self.show('workflow'),
                           style='Quiet.TButton').pack(anchor='w',pady=5)
        ttk.Button(page,text='Відкрити синхронізацію',command=lambda:self.show('sync'),
                   style='Accent.TButton').pack(fill='x')

    def history(self, page, db):
        self.heading(page, 'Історія збору')
        table = ttk.Treeview(page,columns=('car','time','state','pages','errors'),show='headings',style='Dark.Treeview')
        for name,title,width in (('car','Авто',160),('time','Початок UTC',190),('state','Стан',120),
                                 ('pages','Сторінки',80),('errors','Помилки',70)):
            table.heading(name,text=title)
            table.column(name,width=width)
        scroll = ttk.Scrollbar(page,command=table.yview)
        table.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y')
        table.pack(fill='both',expand=True)
        states={'running':'Виконується','interrupted':'Перервано','completed':'Завершено',
                'paused':'Пауза','cancelled':'Скасовано','failed':'Помилка','partial':'До перевірки',
                'limited':'Ліміт'}
        details = {}
        for run in db.execute("""
            SELECT r.id,j.manufacturer,j.model,r.started_at,r.status,r.processed,r.errors,
                   e.requests,e.aliases,e.repeated,e.no_new_articles,e.encoding_warnings,
                   (unixepoch(r.finished_at)-unixepoch(r.started_at)) AS seconds
            FROM collection_runs r JOIN jobs j ON j.id=r.job_id
            LEFT JOIN crawl_efficiency e ON e.run_id=r.id ORDER BY r.id DESC
        """):
            run_id,make,model,stamp,status,pages,errors,requests,aliases,repeated,no_new,warnings,seconds = run
            item = table.insert('','end',iid=str(run_id),
                                values=(f'{make} {model}',stamp[:19],states.get(status,status),pages,errors))
            if requests is not None:
                details[item] = (f'Спроб запиту: {requests} · Пропущено еквівалентних URL: {aliases} · '
                                 f'Повторів набору: {repeated} · Без нових артикулів: {no_new} · '
                                 f'Попереджень кодування: {warnings}')
                if seconds is not None:
                    minutes, remaining = divmod(seconds, 60)
                    details[item] += f' · Тривалість: {minutes} хв {remaining} с'
        summary = tk.Label(page,bg=BG,fg=MUTED,anchor='w',justify='left')
        summary.bind('<Configure>', lambda event: summary.configure(wraplength=max(1, event.width-12)))
        summary.pack(side='bottom',fill='x')
        table.bind('<<TreeviewSelect>>', lambda _event: summary.configure(
            text=details.get(table.focus(), '')))

    def optimization(self, page, db):
        self.heading(page,'Словник назв')
        table=ttk.Treeview(page,columns=('original','canonical'),show='headings',height=8,style='Dark.Treeview')
        for key,label in (('original','Вихідна назва'),('canonical','Підтверджена назва')):
            table.heading(key,text=label)
        table.pack(fill='both',expand=True)
        for row in db.execute('SELECT original,canonical FROM name_rules ORDER BY original'):
            table.insert('','end',values=tuple(row))
        original=tk.StringVar()
        canonical=tk.StringVar()
        for label,value in (('Вихідна назва',original),('Підтверджена назва',canonical)):
            tk.Label(page,text=label,bg=BG,fg=MUTED).pack(anchor='w',pady=(6,0))
            ttk.Entry(page,textvariable=value,style='Dark.TEntry').pack(fill='x')
        def save():
            from normalization import rule_key
            key=rule_key(original.get())
            value=canonical.get().strip()
            if not key or not value:
                return
            with closing(self.connect()) as db, db:
                db.execute('INSERT OR REPLACE INTO name_rules VALUES (?,?)',(key,value))
            self.show('optimization')
        ttk.Button(page,text='Зберегти правило',command=save,style='Accent.TButton').pack(anchor='e',pady=7)
        ttk.Button(page,text='Порівняти з CarPot',command=self.owner.compare_catalogue,
                   style='Quiet.TButton').pack(anchor='e')
        tk.Label(page,textvariable=self.owner.status,bg=BG,fg=MUTED).pack(anchor='w')

    def sync(self,page,db):
        self.heading(page,'Синхронізація з CarPot')
        selected = db.execute('SELECT manufacturer,model FROM jobs WHERE id=?',(self.owner.job_id,)).fetchone()
        label = ' · '.join(selected) if selected else 'Виберіть каталог у розділі «Парсинг і каталоги»'
        tk.Label(page,text=label,bg=BG,fg=MUTED).pack(anchor='w',pady=(0,9))
        tk.Label(page,textvariable=self.owner.status,bg=BG,fg=ACCENT,wraplength=700,justify='left').pack(anchor='w')
        ttk.Button(page,text='Передати ціни в CarPot',command=self.owner.sync_prices,
                   style='Accent.TButton').pack(fill='x',pady=10)
        table=ttk.Treeview(page,columns=('vehicle','state','date'),show='headings',style='Dark.Treeview')
        for key,text in (('vehicle','Каталог'),('state','Статус пакета'),('date','Оновлено UTC')):
            table.heading(key,text=text)
        table.pack(fill='both',expand=True)
        labels={'queued':'Очікує','uploaded':'Завантажено','ready':'Підготовлено','applied':'Застосовано'}
        for make,model,status,stamp in db.execute("""SELECT j.manufacturer,j.model,s.status,s.updated_at
              FROM studio_sync s JOIN jobs j ON j.id=s.job_id ORDER BY s.id DESC"""):
            table.insert('','end',values=(f'{make} {model}',labels[status],stamp[:19]))


    def comparison_result(self, result):
        window = tk.Toplevel(self.root)
        window.title('Порівняння з CarPot · рівень моделі')
        window.geometry('860x500')
        tk.Label(window,text=f"Типів CarPot: {result['central_types']} · Позицій: {result['central_positions']} · "
                 f"Назв Aleto: {result['local_names']}").pack(anchor='w', padx=12, pady=10)
        table=ttk.Treeview(window,columns=('name','count','status'),show='headings',style='Dark.Treeview')
        for key,label,width in (('name','Назва Aleto',400),('count','Пропозиції',85),('status','Результат',290)):
            table.heading(key,text=label)
            table.column(key,width=width)
        scroll=ttk.Scrollbar(window,command=table.yview)
        table.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y')
        table.pack(fill='both',expand=True)
        for row in result['rows']:
            table.insert('','end',values=row)
