"""Batch selection and persistent queue management for Studio."""
from contextlib import closing
from decimal import Decimal, InvalidOperation
import sqlite3
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

import batch_store

MODES = {
    'Окрема модель': 'one',
    'Усі покоління моделі': 'model',
    'Усі моделі виробника': 'make',
    'Декілька виробників': 'many',
    'Усі виробники': 'all',
    'Оновлення зібраних цін': 'refresh',
}
ORDERS = {
    'Порядок вибору': 'selected',
    'За алфавітом': 'alphabet',
    'За пріоритетом': 'priority',
    'Нові спочатку': 'new',
    'Давно не оновлені': 'stale',
}
ACTIONS = {
    'Лише збір': 'collect',
    'Збір і оптимізація': 'optimize',
    'Збір, оптимізація та Preview': 'preview',
    'Погоджена синхронізація цін': 'auto',
}
STATES = {
    'queued':'Очікує','running':'Виконується','paused':'Призупинено','completed':'Завершено',
    'partial':'Частково завершено','failed':'Помилка','cancelled':'Скасовано','limited':'Досягнуто ліміту',
}


def selected_entries(rows, mode, makers, chosen):
    pairs={(row['manufacturer'],row['model']) for row in chosen}
    if mode=='all':
        return rows
    if mode=='refresh':
        return [row for row in rows if not makers or row['manufacturer'] in makers]
    if mode=='many':
        return [row for maker in makers for row in rows if row['manufacturer']==maker]
    if mode=='make':
        if len(makers)!=1:
            raise ValueError('Виберіть одного виробника')
        return [row for row in rows if row['manufacturer'] in makers]
    if mode=='model':
        return [row for row in rows if (row['manufacturer'],row['model']) in pairs]
    if mode=='one' and len(chosen)!=1:
        raise ValueError('Виберіть один рядок каталогу')
    return chosen


class BatchPanel:
    def __init__(self,page,owner,connect):
        self.page,self.owner,self.connect=page,owner,connect
        with closing(connect()) as db:
            self.rows=[dict(row) for row in batch_store.directory(db)]
            stamp=batch_store.pref(db,'directory_updated_at')
            order=batch_store.pref(db,'sort','selected')
            mode=batch_store.pref(db,'mode','collect')
        summary=f'{len({r["manufacturer"] for r in self.rows})} марок · {len({(r["manufacturer"],r["model"]) for r in self.rows})} моделей · {len(self.rows)} каталогів'
        top=ttk.Frame(page,style='Panel.TFrame',padding=6)
        top.pack(fill='x',pady=(0,6))
        ttk.Label(top,text=summary+(f' · Оновлено {stamp[:10]}' if stamp else ''),style='Dark.TLabel').pack(side='left')
        ttk.Button(top,text='Оновити довідник',command=owner.refresh_directory).pack(side='right')
        options=ttk.Frame(page,style='Panel.TFrame',padding=6)
        options.pack(fill='x')
        self.mode=tk.StringVar(value='Усі покоління моделі')
        ttk.Combobox(options,textvariable=self.mode,values=list(MODES),state='readonly',width=24).pack(side='left')
        self.search=tk.StringVar()
        entry=ttk.Entry(options,textvariable=self.search,width=16)
        entry.pack(side='left',padx=5)
        entry.bind('<KeyRelease>',self.filter)
        self.skip=tk.BooleanVar(value=True)
        ttk.Checkbutton(options,text='Пропускати завершені',variable=self.skip).pack(side='left')
        ttk.Button(options,text='Додати до черги',command=self.add,style='Accent.TButton').pack(side='right')
        lists=ttk.Frame(page,style='Panel.TFrame',padding=5)
        lists.pack(fill='x')
        self.makers=tk.Listbox(lists,selectmode='extended',exportselection=False,height=5,width=21)
        self.makers.pack(side='left',fill='y',padx=(0,6))
        self.models=tk.Listbox(lists,selectmode='extended',exportselection=False,height=5,width=36)
        self.models.pack(side='left',fill='both',expand=True)
        scrollbar=ttk.Scrollbar(lists,command=self.models.yview)
        scrollbar.pack(side='left',fill='y')
        self.models.configure(yscrollcommand=scrollbar.set)
        actions=ttk.Frame(lists,style='Panel.TFrame',padding=(8,0))
        actions.pack(side='right')
        ttk.Button(actions,text='Вибрати всі',command=self.select_all).pack(fill='x',pady=(0,4))
        ttk.Button(actions,text='Скинути',command=self.reset).pack(fill='x')
        self.maker_names=sorted({row['manufacturer'] for row in self.rows},key=str.casefold)
        for maker in self.maker_names:
            self.makers.insert('end',maker)
        self.make_order=[]
        self.model_order=[]
        self.visible=[]
        self.makers.bind('<<ListboxSelect>>',self.maker_changed)
        self.models.bind('<<ListboxSelect>>',self.model_changed)
        self.filter()
        queue_controls=ttk.Frame(page,style='Panel.TFrame',padding=5)
        queue_controls.pack(fill='x',pady=(5,0))
        for label,callback in (
            ('Запустити',owner.begin_batch),('Пауза',owner.stop_batch),
            ('Продовжити',lambda:owner.begin_batch(resume=True)),
            ('Зупинити',lambda:owner.stop_batch(cancel=True)),
            ('Повторити помилки',self.retry),('Пріоритет',self.priority),('Вилучити',self.remove),
        ):
            ttk.Button(queue_controls,text=label,command=callback).pack(side='left',padx=(0,2))
        self.sort=tk.StringVar(value=next(k for k,v in ORDERS.items() if v==order))
        combo=ttk.Combobox(queue_controls,textvariable=self.sort,values=list(ORDERS),state='readonly',width=17)
        combo.pack(side='right')
        combo.bind('<<ComboboxSelected>>',self.sort_changed)
        self.counts=tk.StringVar()
        ttk.Label(page,textvariable=self.counts,style='Help.TLabel').pack(anchor='w',pady=(6,0))
        ttk.Label(page,textvariable=owner.status,style='Help.TLabel',wraplength=750).pack(anchor='w')
        table_frame=ttk.Frame(page,style='Panel.TFrame')
        table_frame.pack(fill='both',expand=True)
        columns=('catalogue','state','priority','tries','pages','offers','oem','prices','error')
        self.table=ttk.Treeview(table_frame,columns=columns,show='headings',height=5,style='Dark.Treeview')
        for key,label,width in zip(columns,('Каталог','Статус','Пріор.','Спроб','Стор.','Проп.','OEM','Ціни','Помилка'),
                                   (148,108,42,42,42,58,53,52,140)):
            self.table.heading(key,text=label)
            self.table.column(key,width=width,minwidth=30,stretch=key in ('catalogue','error'))
        self.table.pack(side='left',fill='both',expand=True)
        self.table.bind('<Double-1>',self.details)
        scroll=ttk.Scrollbar(table_frame,command=self.table.yview)
        scroll.pack(side='right',fill='y')
        self.table.configure(yscrollcommand=scroll.set)
        settings=ttk.Frame(page,style='Panel.TFrame',padding=5)
        settings.pack(fill='x')
        self.automation=tk.StringVar(value=next(k for k,v in ACTIONS.items() if v==mode))
        ttk.Combobox(settings,textvariable=self.automation,values=list(ACTIONS),state='readonly',width=28).pack(side='left')
        ttk.Button(settings,text='Зберегти режим',command=self.save_mode).pack(side='left',padx=5)
        ttk.Button(settings,text='Увійти до Warehouse',command=owner.batch_login).pack(side='left')
        self.last_rows=None
        self.poll()

    @staticmethod
    def selection_order(previous, current):
        return [key for key in previous if key in current] + [key for key in current if key not in previous]

    def maker_changed(self, _event=None):
        self.make_order=self.selection_order(self.make_order,[self.maker_names[index] for index in self.makers.curselection()])
        self.filter()

    def model_changed(self, _event=None):
        self.model_order=self.selection_order(self.model_order,[self.visible[index]['url'] for index in self.models.curselection()])

    def maker_selection(self):
        return self.make_order

    def filter(self, _event=None):
        makers=self.maker_selection()
        term=self.search.get().strip().casefold()
        self.visible=[row for row in self.rows if (not makers or row['manufacturer'] in makers)
                      and term in ' '.join((row['manufacturer'],row['model'],row['generation'])).casefold()]
        self.models.delete(0,'end')
        for row in self.visible:
            label=' · '.join(x for x in (f"{row['manufacturer']} {row['model']}",row['generation'],
                                         STATES.get(row['queue_state'],'') or (
                                             'Є дані' if row['local_state'] else 'Ще не зібрано')) if x)
            self.models.insert('end',label)
            if row['url'] in self.model_order:
                self.models.selection_set('end')

    def select_all(self):
        self.makers.selection_set(0,'end')
        self.maker_changed()
        self.models.selection_set(0,'end')
        self.model_changed()

    def reset(self):
        self.makers.selection_clear(0,'end')
        self.search.set('')
        self.model_order=[]
        self.maker_changed()

    def add(self):
        try:
            mode=MODES[self.mode.get()]
            self.model_changed()
            index={row['url']:row for row in self.visible}
            chosen=[index[url] for url in self.model_order if url in index]
            with closing(self.connect()) as db:
                rows=self.rows
                if mode=='refresh':
                    # Retain catalogues already collected even if Aleto later
                    # removes their discovery links.
                    available={batch_store.catalogue_key(row['url']):row for row in rows}
                    refreshed=[]
                    for key,job in batch_store.collected_jobs(db).items():
                        refreshed.append(available.get(key) or dict(url=job['catalogue'],manufacturer=job['manufacturer'],
                            model=job['model'],generation=job['generation'],year=job['year']))
                    rows=refreshed
                entries=selected_entries(rows,mode,self.maker_selection(),chosen)
                count=batch_store.enqueue(db,entries,refresh=mode=='refresh',skip_completed=self.skip.get())
            self.owner.status.set(f'Додано до черги: {count}')
        except (ValueError,sqlite3.Error) as error:
            self.owner.status.set(str(error))

    def sort_changed(self,_event=None):
        with closing(self.connect()) as db,db:
            batch_store.set_pref(db,'sort',ORDERS[self.sort.get()])

    def retry(self):
        with closing(self.connect()) as db,db:
            count=db.execute("UPDATE batch_queue SET status='queued',error='' WHERE status IN ('failed','partial')").rowcount
        self.owner.status.set(f'Повернуто до черги: {count}')

    def priority(self):
        rows=self.table.selection()
        if not rows:
            return
        value=simpledialog.askinteger('Пріоритет','Більше число — раніше в черзі',parent=self.page,minvalue=-100,maxvalue=100)
        if value is not None:
            with closing(self.connect()) as db,db:
                db.executemany('UPDATE batch_queue SET priority=? WHERE id=?',((value,row) for row in rows))
                batch_store.set_pref(db,'sort','priority')
            self.sort.set('За пріоритетом')

    def remove(self):
        rows=self.table.selection()
        with closing(self.connect()) as db,db:
            db.executemany("DELETE FROM batch_queue WHERE id=? AND status<>'running'",((row,) for row in rows))

    def details(self, _event=None):
        selected=self.table.selection()
        if not selected:
            return
        with closing(self.connect()) as db:
            row=db.execute('SELECT * FROM batch_queue WHERE id=?',(selected[0],)).fetchone()
            if not row:
                return
            review=db.execute("SELECT count(*) FROM batch_normalized WHERE job_id=? AND status='review'",
                              (row['job_id'],)).fetchone()[0]
        lines=[row['url'],f"Створено: {row['created_at'] or '—'}",
               f"Початок: {row['started_at'] or '—'}",f"Завершення: {row['finished_at'] or '—'}",
               f'Записи в Review: {review}']
        if row['error']:
            lines.append(row['error'])
        messagebox.showinfo('Завдання · '+row['model'],'\n'.join(lines),parent=self.page)

    def save_mode(self):
        mode=ACTIONS[self.automation.get()]
        caps={}
        if mode=='auto':
            client=self.owner.catalogue_client
            if not client.connected or not client.actor_id:
                self.owner.status.set('Увійдіть до Warehouse перед погодженням правил')
                return
            caps['actor']=client.actor_id
            for currency in ('uah','usd'):
                cap=simpledialog.askstring('Правила цін',f'Максимальна ціна {currency.upper()} для автоімпорту',parent=self.page)
                if cap is None:
                    return
                try:
                    value=Decimal(cap)
                    if not value.is_finite() or value<=0:
                        raise InvalidOperation()
                except InvalidOperation:
                    messagebox.showerror('Правила цін','Укажіть додатну скінченну суму',parent=self.page)
                    return
                caps[currency]=str(value)
            if not messagebox.askyesno('Правила цін · Warehouse Staging',
                'Дозволити автоматичне застосування лише цін наявних пропозицій у заданих межах, '
                'якщо Preview не містить пропусків або конфліктів? Номенклатура та OEM залишаються в Review.',
                parent=self.page):
                return
        with closing(self.connect()) as db,db:
            batch_store.set_pref(db,'mode',mode)
            for currency in ('uah','usd'):
                if currency in caps:
                    batch_store.set_pref(db,'ceiling_'+currency,caps[currency])
            batch_store.set_pref(db,'auto_actor',caps.get('actor',''))
        self.owner.status.set('Режим збережено')

    def poll(self):
        if not self.page.winfo_exists():
            return
        try:
            with closing(self.connect()) as db:
                order=batch_store.pref(db,'sort','selected')
                rows=db.execute('SELECT * FROM batch_queue ORDER BY '+batch_store.ORDERS[order]).fetchall()
            data=[tuple(row) for row in rows]
            if data!=self.last_rows:
                self.last_rows=data
                selected=self.table.selection()
                self.table.delete(*self.table.get_children())
                for row in rows:
                    self.table.insert('','end',iid=str(row['id']),values=(
                        f'{row["manufacturer"]} {row["model"]}',STATES.get(row['status'],row['status']),
                        row['priority'],row['attempts'],row['pages'],row['offers'],row['oem'],row['prices'],row['error']))
                self.table.selection_set([item for item in selected if self.table.exists(item)])
                lookup={batch_store.catalogue_key(row['url']):row for row in rows}
                for item in self.rows:
                    queued=lookup.get(batch_store.catalogue_key(item['url']))
                    item['queue_state']=queued['status'] if queued else None
                    if queued and queued['collected_at']:
                        item['local_state']=queued['status']
                self.filter()
                states=[row['status'] for row in rows]
                self.counts.set(f'Усього {len(rows)} · Завершено {states.count("completed")} · Активні {states.count("running")} · '
                                f'Очікують {states.count("queued")} · Помилки {states.count("failed")} · '
                                f'Пауза {states.count("paused")} · Обмежено {states.count("limited")}')
        except sqlite3.Error as error:
            self.counts.set(str(error))
        self.owner.root.after(1200,self.poll)
