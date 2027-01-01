"""Conversation navigation for a single registered visitor and a single A."""
import tkinter as tk
from tkinter import font, simpledialog
import sqlite3

import localmail
from api_page import PAGE as API_PAGE
from march4.store import Conflict, Denied
from chatview import Button, flat, text, popup, image, SIDE, PAPER, INK, MUTED, FONT, EDGE


def clip(value, face, pixels):
    if face.measure(value) <= pixels:
        return value
    low, high = 0, len(value)
    while low < high:
        k = (low + high + 1) // 2
        if face.measure(value[:k] + '…') <= pixels:
            low = k
        else:
            high = k - 1
    return value[:low] + '…'


class ConversationRow(Button):
    def __init__(self, parent, nav, key):
        self.nav, self.key = nav, key
        self.unread = 0
        self.value = ''
        super().__init__(parent, None, lambda:nav.open(key), height=40)
        self.bind('<Button-3>', lambda e:self.options(e.x_root, e.y_root))
        self.bind('<Shift-F10>', lambda e:self.options())
        self.bind('<F2>', lambda e:self.nav.rename(key))
        self.bind('<Double-Button-1>', self._double)

    def _double(self, event):
        if event.x < self.winfo_width()-36:
            self.nav.popout(self.key)
        return 'break'

    def options(self,x=None,y=None):
        popup(self, [('打开对话', self.cmd), ('在新窗口打开', lambda:self.nav.popout(self.key)),
                     None, ('重命名', lambda:self.nav.rename(self.key))], x, y)
        return 'break'

    def _press(self,event):
        if (self.winfo_width()-36 <= event.x < self.winfo_width()
                and 0 <= event.y < self.winfo_height()):
            return self.options(event.x_root,event.y_root)
        return super()._press(event)

    def paint(self,*_):
        super().paint()
        w,h=self.winfo_width(),self.winfo_height()
        if w<65:return
        right=w-41
        if self.unread:
            count=str(min(self.unread,99)) if self.unread<100 else '99+'
            right-=27
            self.create_text(w-50,h//2,text=count,fill='#087957',font=(FONT,-12,'bold'))
            self.create_oval(4,h//2-3,10,h//2+3,outline='',fill='#16966c')
        self.create_text(15,h//2,anchor='w',fill=INK,font=self.nav.face,
                         text=clip(self.value,self.nav.face,right-15))
        self.create_image(w-19,h//2,image=image(self,'more'))


class ThreadRail:
    def __init__(self,shell):
        self.shell=shell
        h=self.home=shell.home
        self.rows={}
        self.data=[]
        self.face=font.Font(h.root,font=(FONT,-14))
        self.heading=font.Font(h.root,font=(FONT,-18,'bold'))
        self.active_title=''
        self.unread=0
        self.mode=None
        self.chat=flat(shell.main,SIDE)
        self.new_button=Button(self.chat,'pen',self.new,title='新对话',height=42)
        self.new_button.pack(fill='x')
        self.hint=text(self.new_button,'Ctrl+N',12,MUTED)
        self.hint.place(relx=1,x=-12,rely=.5,anchor='e')
        self.hint.bind('<Button-1>',lambda e:self.new())
        self.filter_wrap=bar=flat(self.chat,SIDE,height=38)
        bar.pack(fill='x',padx=(8,6),pady=(6,2));bar.pack_propagate(False)
        magnify=tk.Label(bar,image=image(bar,'find'),bd=0,bg=SIDE)
        magnify.pack(side='left',padx=(1,10))
        self.clear_filter=Button(bar,'close',self.clear,width=26,height=26,hint='清除搜索')
        self.query=tk.StringVar(master=bar)
        self.entry=tk.Entry(bar,relief='flat',borderwidth=0,highlightthickness=0,bg=SIDE,
                            textvariable=self.query,fg=INK,font=(FONT,-14),insertbackground=INK)
        self.entry.pack(side='left',fill='x',expand=True,ipady=6)
        self.placeholder=text(bar,'搜索对话标题',14,MUTED)
        self.placeholder.place(x=31,rely=.5,anchor='w')
        for widget in (magnify,self.placeholder):
            widget.bind('<Button-1>',lambda e:self.find())
        self.query.trace_add('write',self._filter)
        self.entry.bind('<FocusIn>',self._placeholder)
        self.entry.bind('<FocusOut>',self._placeholder)
        self.entry.bind('<Escape>',self.clear)
        self.entry.bind('<Return>',self.first)
        self.heading_label=text(self.chat,'对话',12,MUTED)
        self.heading_label.pack(fill='x',padx=14,pady=(17,6))
        self.scroll=tk.Canvas(self.chat,bd=0,highlightthickness=0,bg=SIDE,yscrollincrement=1)
        self.scroll.pack(fill='both',expand=True)
        self.content=flat(self.scroll,SIDE)
        self.index=self.scroll.create_window(0,0,window=self.content,anchor='nw')
        self.scroll.bind('<Configure>', self._scroll_size)
        self.content.bind('<Configure>', self._length)
        self.empty=text(self.content,'没有匹配的对话',13,MUTED)
        self.chat_end=flat(shell.bottom,SIDE)
        self.settings=Button(self.chat_end,'gear',self.settings_open,title='设置',height=45)
        self.settings.pack(fill='x',pady=2)
        self.setup=flat(shell.main,SIDE)
        self.setup_end=flat(shell.bottom,SIDE)
        self.back=h.nav['三月']=Button(self.setup,'back',lambda:h.go('三月'),title='返回对话',height=42)
        self.caption=text(self.setup,'设置',12,MUTED)
        for name,ico in [('开始','gear'),('初始信','letter'),(API_PAGE,'gear'),('材料与授权','book'),
                         ('费用与供应','money'),('运行与维护','pulse'),('备份与找回','backup'),('启用确认','accept')]:
            if name not in h.names:continue
            h.nav[name]=Button(self.setup,ico,lambda k=name:h.go(k),title=name,height=40)
        h.stopbtn=Button(self.setup_end,'pause',h.pause,title='立即停派',height=38)
        h.stopbtn.pack(fill='x')
        h.brand=text(self.setup_end,'',12,MUTED)
        h.brand.pack(fill='x',padx=12,pady=(7,4))
        self.docked=None

    def settings_open(self):
        self.home.go('开始')

    def layout(self,mode):
        h=self.home
        state=(mode,bool(h.folder))
        if self.mode==state:return
        self.mode=state
        for view in (self.chat,self.setup,self.chat_end,self.setup_end):
            view.pack_forget()
        if mode:
            self.chat.pack(fill='both',expand=True)
            self.chat_end.pack(fill='x')
        else:
            self.setup.pack(fill='both',expand=True)
            self.setup_end.pack(fill='x')
            for widget in self.setup.winfo_children():widget.pack_forget()
            if h.folder:self.back.pack(fill='x')
            self.caption.pack(fill='x',padx=12,pady=(14,8))
            for name,widget in h.nav.items():
                if name=='三月' or (name=='启用确认' and h.folder):continue
                if name=='开始':widget.set(label='基础设置' if h.folder else '开始')
                widget.pack(fill='x',pady=1)

    def _scroll_size(self,e):
        self.scroll.itemconfigure(self.index,width=e.width)
    def _length(self,e):
        self.scroll.configure(scrollregion=(0,0,e.width,e.height))
    def wheel(self,e):
        if e.widget is self.scroll or str(e.widget).startswith(str(self.scroll)+'.'):
            self.scroll.yview_scroll(-round(e.delta*.65),'units')
            return True
        return False

    def _placeholder(self,*_):
        if self.query.get() or self.entry.focus_get() is self.entry:self.placeholder.place_forget()
        else:self.placeholder.place(x=31,rely=.5,anchor='w')

    def _filter(self,*_):
        self._placeholder()
        if self.query.get():
            self.clear_filter.pack(side='right',before=self.entry)
        else:self.clear_filter.pack_forget()
        self.redraw()
        self.scroll.yview_moveto(0)

    def first(self,event):
        word=self.query.get().strip().casefold()
        for info in self.data:
            if word in info['title'].casefold():
                self.open(info['id'])
                break
        return 'break'

    def clear(self,event=None):
        self.query.set('')
        if self.shell.chat:self.shell.chat.edit.focus_set()
        return 'break'

    def find(self,event=None):
        if not self.home.folder:return 'break'
        if not self.shell.chat and not self.home.go('三月'):return 'break'
        if not self.shell.left.winfo_manager():self.shell.toggle()
        self.entry.focus_set()
        self.entry.select_range(0,'end')
        return 'break'

    def redraw(self):
        word=self.query.get().strip().casefold()
        show=0
        self.empty.pack_forget()
        for row in self.rows.values():row.pack_forget()
        for info in self.data:
            if word not in info['title'].casefold():continue
            key=info['id'];show+=1
            if key not in self.rows:self.rows[key]=ConversationRow(self.content,self,key)
            row=self.rows[key]
            row.set(value=info['title'],unread=info['unread'],active=key==self.shell.thread)
            row.pack(fill='x',pady=1)
        if not show:self.empty.pack(fill='x',padx=14,pady=10)

    def sync(self,force=False):
        data=localmail.threads(self.home.folder)
        if data!=self.data or force:
            self.data=data
            self.unread=sum(d['unread'] for d in data)
            indicator=self.shell.unread_btn
            if self.unread:
                indicator.configure(text='未读 '+str(min(self.unread,99))+('+' if self.unread>99 else ''))
                if not indicator.winfo_manager():
                    indicator.pack(side='right',before=self.home.tag,padx=(2,5))
            else:
                indicator.pack_forget()
            self.redraw()
            if self.shell.thread_mode:self.title()

    def open_unread(self):
        """Only a click changes selection. New messages never take focus."""
        self.sync()
        target=next((row['id'] for row in self.data if row['unread']),None)
        if target is not None and self.open(target):
            if self.shell.chat:
                self.shell.chat.defer('show_unread',self.shell.chat.bottom,90)

    def title(self):
        x=next((d['title'] for d in self.data if d['id']==self.shell.thread),'三月')
        self.active_title=x
        limit=max(100, min(516, self.home.root.winfo_width()-(260 if self.shell.left.winfo_manager()=='pack' else 0)-360-(88 if self.unread else 0)))
        self.home.title.configure(text=clip(x,self.heading,limit))
        self.home.root.title(clip(x,self.heading,430)+'  ·  '+self.shell.app_title)

    def new(self,event=None):
        if not self.home.folder:return 'break'
        try:
            if self.home.go('三月',create=True):
                self.clear()
                self.scroll.yview_moveto(0)
        except (Conflict,Denied,ValueError,OSError,sqlite3.Error):
            self.shell.notice('暂时无法新建对话，请核对档案位置。')
        return 'break'

    def rename(self,key):
        initial=next((row['title'] for row in self.data if row['id']==key),'')
        title=simpledialog.askstring('重命名对话','对话名称',initialvalue=initial,parent=self.home.root)
        if title is None:return
        try:
            localmail.rename_thread(self.home.folder,key,title.strip())
            self.clear()
            self.sync(True)
        except ValueError:
            self.shell.notice('对话名称须为 1 至 80 个字符的单行文字。')
        except (Conflict,Denied,OSError,sqlite3.Error):
            self.shell.notice('暂时无法更改名称，请核对档案状态。')

    def open(self,key):
        if not self.home.go('三月',thread=key):return False
        if self.query.get():self.query.set('')
        self.sync(True)
        if self.shell.chat:self.shell.chat.edit.focus_set()
        return True

    def popout(self,key):
        self.home.windows.open(key)
        return 'break'
