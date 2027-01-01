"""Local conversation UI. All delivery and display writes stay in localmail."""
from __future__ import annotations

import ctypes
import sqlite3
from march4.store import Denied, Conflict
import time
import tkinter as tk
from tkinter import font as tkfont
from uuid import uuid4

from chatgfx import ART
import localmail

PAPER = '#ffffff'
SIDE = '#f9f9f9'
INK = '#171717'
MUTED = '#6b6b6b'
SOFT = '#eaeaea'
EDGE = '#e7e7e7'
FONT = 'Microsoft YaHei UI'
BODY = (FONT, -16)
SMALL = (FONT, -12)
SURFACES = {
    'sel': (11, SOFT, None), 'hover': (11, '#efefef', None),
    'milky': (10, '#f4f4f4', None), 'bubble': (19, '#f2f2f2', None),
    'input': (26, PAPER, '#dedede'), 'active': (26, PAPER, '#bcbcbc'),
    'jumpbox': (17, PAPER, '#dedede'), 'notice': (12, '#fff4dc', None),
    'alert': (12, '#fdece9', None)
}


def flat(parent, bg=PAPER, **opts):
    return tk.Frame(parent, bg=bg, bd=0, highlightthickness=0, **opts)


def text(parent, value, size=14, fg=INK, bold=False, **opts):
    return tk.Label(parent, text=value, font=(FONT, -size, 'bold' if bold else 'normal'),
                    fg=fg, bg=parent.cget('bg'), bd=0, highlightthickness=0,
                    anchor='w', justify='left', **opts)


def image(w, name):
    root = w._root()
    if not hasattr(root, '_march_art'):
        root._march_art = {}
    if name not in root._march_art:
        root._march_art[name] = tk.PhotoImage(master=root, data=ART[name], format='png')
    return root._march_art[name]


def surface(c, name, x, y, width, height, tag='back'):
    r, color, border = SURFACES[name]
    if width < 2*r or height < 2*r:
        return
    right, bottom = x+width, y+height
    for j, (a, b) in enumerate(((x, y), (right-r, y), (x, bottom-r), (right-r, bottom-r))):
        c.create_image(a, b, image=image(c, name+str(j)), anchor='nw', tags=tag)
    c.create_rectangle(x+r, y, right-r, bottom, fill=color, outline='', tags=tag)
    c.create_rectangle(x, y+r, right, bottom-r, fill=color, outline='', tags=tag)
    if border:
        for left, top, end, foot in [(x+r, y, right-r, y+1), (x+r, bottom-1, right-r, bottom),
                                      (x, y+r, x+1, bottom-r), (right-1, y+r, right, bottom-r)]:
            c.create_rectangle(left, top, end, foot, fill=border, outline='', tags=tag)


class Button(tk.Canvas):
    """Small, keyboard-accessible vector control with optional label."""
    def __init__(self, parent, icon, cmd, *, title='', hint='', width=36, height=36,
                 bold=False, fg=INK, size=14, pad=19, fill=None):
        super().__init__(parent, bg=parent.cget('bg'), width=width, height=height,
                         highlightthickness=0, bd=0, takefocus=1, cursor='hand2')
        self.icon, self.label, self.cmd = icon, title, cmd
        self.fg, self.bold, self.pad, self.size = fg, bold, pad, size
        self.active, self.disabled, self.over, self.focused = False, False, False, False
        self.fill = fill
        self.hint = hint
        self.tip_job = self.tip = None
        self.bind('<Configure>', self.paint)
        self.bind('<Enter>', self._enter)
        self.bind('<Leave>', self._leave)
        self.bind('<Button-1>', lambda e: self._hide())
        self.bind('<ButtonRelease-1>', self._press)
        self.bind('<FocusIn>', lambda e: self._focus(True))
        self.bind('<FocusOut>', lambda e: self._focus(False))
        self.bind('<Destroy>', self._hide)
        for key in ('<Return>', '<space>'):
            self.bind(key, lambda e: (self.invoke(), 'break')[1])

    def _enter(self, event):
        self.over = True
        self.paint()
        self._hide()
        if self.hint:
            self.tip_job = self.after(480, self._tip)

    def _tip(self):
        self.tip_job = None
        if not self.over or not self.winfo_viewable():
            return
        self.tip = t = tk.Toplevel(self)
        t.withdraw()
        t.overrideredirect(True)
        tk.Label(t, text=self.hint, font=SMALL, fg=PAPER, bg='#242424',
                 bd=0, padx=9, pady=6).pack()
        t.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width()-t.winfo_reqwidth())//2
        x = max(self.winfo_toplevel().winfo_rootx()+4, min(x, self.winfo_toplevel().winfo_rootx() + self.winfo_toplevel().winfo_width()-t.winfo_reqwidth()-5))
        y = self.winfo_rooty()+self.winfo_height()+5
        if y + t.winfo_reqheight() > self.winfo_toplevel().winfo_rooty()+self.winfo_toplevel().winfo_height():
            y = self.winfo_rooty()-t.winfo_reqheight()-5
        t.geometry(f'+{x}+{y}')
        t.deiconify()

    def _hide(self, *_):
        if self.tip_job is not None:
            self.after_cancel(self.tip_job)
            self.tip_job = None
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None

    def _leave(self, *_):
        self._hide()
        self.over = False
        self.paint()

    def _focus(self, state):
        self.focused = state
        self.paint()

    def _press(self, event):
        if 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self.invoke()

    def invoke(self):
        if not self.disabled:
            self._hide()
            return self.cmd()

    def set(self, **props):
        if any(getattr(self,k) != v for k,v in props.items()):
            for k,v in props.items():
                setattr(self,k,v)
            self.configure(cursor='arrow' if self.disabled else 'hand2',
                           takefocus=int(not self.disabled))
            self.paint()

    def paint(self, *_):
        self.delete('all')
        w, h = self.winfo_width(), self.winfo_height()
        if w < 2:return
        bg = self.fill or ('sel' if self.active else 'hover' if self.over and not self.disabled else None)
        if bg:surface(self, bg, 0, 0, w, h)
        if self.focused:
            self.create_rectangle(2,2,w-3,h-3,outline='#878787',dash=(2,2))
        if self.icon:
            self.create_image(self.pad if self.label else w//2,h//2,image=image(self,self.icon))
        if self.label:
            self.create_text(self.pad+20 if self.icon else w//2,h//2,text=self.label,
                             anchor='w' if self.icon else 'center',
                             font=(FONT,-self.size,'bold' if self.bold else 'normal'),
                             fill='#a8a8a8' if self.disabled else self.fg)


def popup(w, items, x=None, y=None):
    m = tk.Menu(w, tearoff=False, font=(FONT,-14), bg=PAPER, fg=INK, bd=1,
                activebackground='#eeeeee', activeforeground=INK)
    for action in items:
        if action is None:m.add_separator()
        else:m.add_command(label=action[0], command=action[1])
    try:
        m.tk_popup(w.winfo_rootx() if x is None else x,
                   w.winfo_rooty()+w.winfo_height() if y is None else y)
    finally:
        m.grab_release()
        m.destroy()


def widget_copy(w, value):
    if not value:return
    w.clipboard_clear()
    w.clipboard_append(value)


def cutpaste(w,event):
    ops = [('剪切', lambda:w.event_generate('<<Cut>>')),
           ('复制',lambda:w.event_generate('<<Copy>>')),
           ('粘贴',lambda:w.event_generate('<<Paste>>')),
           None,('全选',lambda:w.event_generate('<<SelectAll>>'))]
    popup(w, ops, event.x_root,event.y_root)
    return 'break'


class Shell:
    """Per-window navigation and view state. One existing visitor connection."""
    def __init__(self,owner,thread=None):
        from threadpanel import ThreadRail
        self.home = h = owner
        self.thread=thread or localmail.DEFAULT_THREAD
        self.cache={}
        self.app_title='March V4  ·  A1.1' if not h.lab else 'March V4  ·  离线演示'
        self.root=h.root
        root = h.root
        self.compact = self.collapsed = False
        self.chat = None
        self.show_time = True
        self.chat_pos = None
        self.chat_limit = 48
        self.thread_mode = False
        self.retry_id = None
        self.send_lock = False
        root.title(self.app_title)
        screen_w=root.winfo_screenwidth()
        screen_h=root.winfo_screenheight()
        root.geometry(f'{min(1170,max(760,screen_w-92))}x{min(812,max(625,screen_h-104))}')
        root.minsize(680,560)
        root.configure(bg=PAPER)
        root.protocol('WM_DELETE_WINDOW',h.leave)
        root.iconphoto(False,image(root,'moon'))
        left=self.left=flat(root,SIDE,width=238)
        left.pack(side='left',fill='y');left.pack_propagate(False)
        top=flat(left,SIDE,height=64)
        top.pack(fill='x',padx=12);top.pack_propagate(False)
        logo=tk.Label(top,image=image(top,'moon'),bg=SIDE,bd=0)
        logo.pack(side='left',padx=(6,9))
        text(top,'March V4',17,bold=True).pack(side='left')
        self.fold=Button(top,'pane',self.toggle,hint='收起侧栏  Ctrl+Shift+S')
        self.fold.pack(side='right')
        self.bottom=flat(left,SIDE)
        self.bottom.pack(side='bottom',fill='x',padx=10,pady=(6,12))
        self.main=flat(left,SIDE);self.main.pack(side='top',fill='both',expand=True,padx=10)
        self.nav=ThreadRail(self)
        self.search_btn=self.nav.entry
        self.new_button=self.nav.new_button
        self.settings_button=self.nav.settings
        self.area=area=flat(root)
        area.pack(fill='both',expand=True)
        head=self.head=flat(area,height=62)
        head.pack(fill='x',padx=(13,16))
        head.pack_propagate(False)
        self.open_btn=Button(head,'pane',self.toggle,hint='展开侧栏  Ctrl+Shift+S')
        h.title=text(head,'',18,bold=True)
        h.title.pack(side='left',padx=(10,2))
        self.show_menu=Button(head,'down',self.thread_menu,hint='会话选项',width=28)
        self.more=Button(head,'more',self.menu,hint='更多操作')
        self.more.pack(side='right')
        self.unread_btn=tk.Button(head,relief='flat',bd=0,highlightthickness=0,
                                  bg='#e5f4ed',fg='#116a4c',activebackground='#d9eee4',
                                  activeforeground='#116a4c',font=(FONT,-13,'bold'),padx=10,pady=6,
                                  command=self.nav.open_unread,cursor='hand2')
        self.pop_button=Button(head,'pop',lambda:self.nav.popout(self.thread),hint='在新窗口打开此对话')
        self.find_btn=Button(head,'find',self.search,hint='在此对话中查找  Ctrl+F')
        self.state_btn=tk.Button(head,relief='flat',bd=0,highlightthickness=0,bg=PAPER,fg=MUTED,
                          activeforeground=INK,activebackground=SIDE,font=(FONT,-13),padx=9,pady=7,
                          command=lambda:h.go('运行与维护'),cursor='hand2')
        h.tag=self.state_btn
        h.tag.pack(side='right',padx=(0,5))
        h.chat_button=Button(head,'chat',lambda:h.go('三月'),title='打开私聊',width=108,fill='milky')
        h.message=text(area,'',13,'#98401a',wraplength=650)
        self.sheet=h.sheet=flat(area)
        self.sheet.pack(fill='both',expand=True)
        h.body=flat(self.sheet)
        h.body.pack(fill='both',expand=True)
        self.root=root
        root.bind('<Control-Shift-S>',lambda e:self.toggle())
        root.bind('<Control-f>',lambda e:self.search())
        root.bind('<Control-n>',self.nav.new)
        root.bind('<Control-k>',self.nav.find)
        root.bind('<Control-Shift-N>',self.new_window)
        root.bind('<Control-comma>',lambda e:self.nav.settings_open())
        root.bind('<Escape>',self.escape)
        root.bind('<Configure>',self.check_size,add='+')
        root.bind('<Control-End>',lambda e:self.chat.bottom() if self.chat else None)
        root.bind('<Map>',self.visible,add='+')
        root.bind('<MouseWheel>',self.wheel,add='+')
        self.visibility_job=None
        self.closed=False
        self.seen_status=None

    def visible(self,event):
        if event.widget is self.root and not self.closed and self.visibility_job is None:
            self.visibility_job=self.root.after_idle(self._mapped)

    def _mapped(self):
        self.visibility_job=None
        if not self.closed and self.chat:self.home.update_ui()

    def visible_thread(self):
        return (self.chat and self.root.state() in ('normal','zoomed') and
                self.root.winfo_viewable() and self.chat.panel.winfo_ismapped())

    def check_size(self,event):
        if event.widget is not self.root:return
        if self.thread_mode:self.nav.title()
        narrow=event.width<970
        if narrow!=self.compact:
            self.compact=narrow
            self.rail()

    def rail(self):
        if self.left.winfo_manager()=='place':self.left.place_forget()
        if self.collapsed or self.compact:
            self.left.pack_forget()
            self.open_btn.pack(side='left',before=self.home.title)
        else:
            self.open_btn.pack_forget()
            self.left.pack(side='left',fill='y',before=self.area)
        if self.thread_mode:self.nav.title()
        return 'break'

    def toggle(self):
        if self.compact:
            if self.left.winfo_manager()=='place':
                self.left.place_forget()
            else:
                self.left.place(x=0,y=0,width=238,relheight=1)
                self.left.lift()
        else:
            self.collapsed=not self.collapsed
            self.rail()
        return 'break'

    def escape(self,event):
        if self.left.winfo_manager()=='place':self.left.place_forget()
        elif self.chat and self.chat.finding:self.chat.search(False)
        else:return
        return 'break'

    def wheel(self,e):
        if self.nav.wheel(e):return 'break'
        if self.chat and self.chat.accept_wheel(e.widget):
            self.chat.wheel(e.delta)
            return 'break'

    def search(self):
        if not self.home.folder:
            self.notice('请先打开已登记的档案。')
        else:
            if self.home.selected!='三月' and not self.home.go('三月'):return 'break'
            if self.left.winfo_manager()=='place':self.left.place_forget()
            if self.chat:self.chat.search(True)
        return 'break'

    def new_window(self,event=None):
        if self.home.folder:self.nav.popout(self.thread)
        return 'break'

    def thread_menu(self):
        if not self.chat:return
        popup(self.show_menu,[('重命名对话',lambda:self.nav.rename(self.thread)),
             ('在新窗口打开',self.new_window),None,
             ('隐藏消息时间' if self.show_time else '显示消息时间',self.toggle_time),
             ('跳到最新消息',self.chat.bottom)])

    def toggle_time(self):
        self.show_time=not self.show_time
        if self.chat:self.chat.refresh(self.home.hist or [],force=True)

    def menu(self):
        h=self.home
        if self.thread_mode:
            items=[('新对话    Ctrl+N',self.nav.new),('在新窗口打开    Ctrl+Shift+N',self.new_window),
                   ('重命名对话',lambda:self.nav.rename(self.thread)),('查找当前对话    Ctrl+F',self.search),
                   ('搜索对话标题    Ctrl+K',self.nav.find),None,
                   ('设置',self.nav.settings_open),('立即停派',h.pause)]
        else:
            items=[(b.label,b.cmd) for k,b in h.nav.items() if (k!='启用确认' or not h.folder) and (k!='三月' or h.folder)]
            if h.folder:items.extend([None,('立即停派',h.pause)])
        popup(self.more,items)

    def notice(self,s):
        if self.chat:
            self.chat.toast(s)
        else:
            lab=self.home.message
            lab.configure(text=s)
            if s:lab.pack(side='bottom',fill='x',padx=30,pady=6,before=self.sheet)
            else:lab.pack_forget()

    def go(self,name,*,thread=None):
        h=self.home
        key=thread or self.thread
        if name=='三月' and h.folder:
            choices=localmail.threads(h.folder)
            if not any(row['id']==key for row in choices):
                if thread is not None:raise ValueError('对话不属于当前档案。')
                key=localmail.DEFAULT_THREAD
        if name=='三月' and self.chat and key==self.thread:
            if self.left.winfo_manager()=='place':self.left.place_forget()
            self.chat.edit.focus_set();return
        if h.api_page is not None:
            h.api_page.close()
            h.api_page=None
        if h.selected=='初始信' and getattr(h,'memo',None) and h.memo.winfo_exists():
            h.letter_text=h.memo.get('1.0','end-1c')
        if self.chat:
            self.chat.close()
            self.cache[self.thread]=(h.chat_text,self.chat_pos,self.chat_limit,self.retry_id)
            self.chat=None
        self.thread=key
        if name=='三月':
            h.chat_text,self.chat_pos,self.chat_limit,self.retry_id=self.cache.pop(key,('',None,48,None))
        if self.left.winfo_manager()=='place':self.left.place_forget()
        h.selected=name
        self.thread_mode=name=='三月' and h.folder is not None
        self.root.minsize(*( (650,540) if self.thread_mode else (804,690) ))
        self.notice('')
        self.nav.layout(self.thread_mode)
        for k,b in h.nav.items():b.set(active=k==name)
        if self.thread_mode:
            self.nav.sync(True)
            self.pop_button.pack(side='right',before=h.tag,padx=1)
            self.find_btn.pack(side='right',before=h.tag,padx=1)
        else:
            self.pop_button.pack_forget()
            self.find_btn.pack_forget()
            self.root.title('设置  ·  '+self.app_title)
        for w in h.body.winfo_children():w.destroy()
        if not self.thread_mode:h.title.configure(text=name if name!='开始' or not h.folder else '基础设置')
        if h.folder and not self.thread_mode:
            h.chat_button.pack(side='right',padx=10)
        else:h.chat_button.pack_forget()
        if self.thread_mode:self.show_menu.pack(side='left')
        else:self.show_menu.pack_forget()
        h.body.pack_configure(padx=0 if self.thread_mode else 26,pady=0 if self.thread_mode else (3,19))
        if name!='三月':
            h.show_settings(name)
        elif not h.folder:
            text(h.body,'还没有生活档案。请先完成准备或找回原档。',15,MUTED).pack(anchor='w')
        else:
            h.hist=None
            self.chat=Chat(self,h.body)
        h.update_ui()

    def status(self,v,mode,status):
        h=self.home
        okay=status=='运行中'
        label=status if h.folder else mode
        if h.lab:label='离线演示  ·  '+label
        h.tag.configure(text='●  '+label,fg='#257657' if okay else '#985116' if h.folder else MUTED)
        h.brand.configure(text='离线演示 · 不付费' if h.lab else '正式档案 · 运行可能计费' if h.folder else '尚未建立正式身份')
        h.stopbtn.set(disabled=not h.folder)
        if self.visible_thread():
            self.chat.status(v,status)
            messages=localmail.timeline(h.folder,'A',thread=self.thread)
            if h.hist!=messages:
                self.chat.refresh(messages)
                h.hist=messages
        # Read the sidebar only after the visible chat's display receipts are committed.
        # A new thread can appear while the sidebar is folded or settings are open.
        if h.folder and self.root.winfo_viewable() and self.root.state() in ('normal','zoomed'):
            self.nav.sync()

    def close(self):
        self.closed=True
        if self.visibility_job is not None:self.root.after_cancel(self.visibility_job)
        if self.chat:self.chat.close()


def composing(widget):
    """Leave composition confirmation to the Windows IME."""
    try:
        from ctypes import wintypes as wt
        api = ctypes.windll.imm32
        api.ImmGetContext.argtypes=(wt.HWND,)
        api.ImmGetContext.restype=wt.HANDLE
        api.ImmGetCompositionStringW.argtypes=(wt.HANDLE,wt.DWORD,ctypes.c_void_p,wt.DWORD)
        api.ImmReleaseContext.argtypes=(wt.HWND,wt.HANDLE)
        hwnd = widget.winfo_id()
        im = api.ImmGetContext(hwnd)
        if not im:return False
        try:return api.ImmGetCompositionStringW(im,8,None,0)>0
        finally:api.ImmReleaseContext(hwnd,im)
    except (AttributeError,OSError):return False


class Composer(tk.Canvas):
    def __init__(self,parent,chat):
        super().__init__(parent,height=102,bg=PAPER,highlightthickness=0,bd=0)
        self.chat=chat
        self.high=102
        self.line_height=tkfont.Font(self,font=BODY).metrics('linespace')+3
        self.focused=False
        self.job=None
        self.enter_down=False
        self.locked=False
        self.edit=w=tk.Text(self,font=BODY,wrap='char',height=1,bd=0,relief='flat',highlightthickness=0,
                           bg=PAPER,fg=INK,insertbackground=INK,selectbackground='#bad8ff',selectforeground=INK,
                           padx=0,pady=0,spacing3=3,undo=True,maxundo=100,exportselection=False)
        w.place(x=19,y=15,relwidth=1,width=-38,height=self.line_height)
        self.placeholder=text(self,'给三月发消息',16,'#828282')
        self.placeholder.bind('<Button-1>',self.focus)
        self.submit=Button(self,'dim',chat.home.send,hint='发送消息  Enter')
        self.submit.place(relx=1,rely=1,x=-12,y=-11,anchor='se')
        self.info=Button(self,'clock',chat.shell.toggle_time,hint='显示或隐藏时间',width=30,height=30)
        self.info.place(x=12,rely=1,y=-14,anchor='sw')
        self.hint=text(self,'Enter 发送    Shift + Enter 换行',12,'#747474')
        self.hint.place(x=47,rely=1,y=-29,anchor='w')
        self.counter=text(self,'',12,MUTED)
        self.counter.place(relx=1,x=-60,rely=1,y=-29,anchor='e')
        self.bind('<Button-1>',self.focus)
        self.bind('<Configure>',self.layout)
        w.bind('<<Modified>>',self.changed)
        w.bind('<FocusIn>',lambda e:self.focus_state(True))
        w.bind('<FocusOut>',lambda e:self.focus_state(False))
        w.bind('<<Paste>>',self.paste)
        w.bind('<Button-3>',lambda e:cutpaste(w,e))
        for key in ('Return','KP_Enter'):
            w.bind('<KeyPress-'+key+'>',self.enter)
            w.bind('<KeyRelease-'+key+'>',lambda e:self.release())
        w.bind('<Control-a>',self.select_all)
        w.bind('<Control-f>',lambda e:self.chat.shell.search())
        w.bind('<Control-n>',self.chat.shell.nav.new)
        w.bind('<Control-k>',self.chat.shell.nav.find)
        w.bind('<Control-Shift-N>',self.chat.shell.new_window)
        w.bind('<Control-Shift-S>',lambda e:self.chat.shell.toggle())
        w.bind('<Tab>',lambda e:(self.submit.focus_set(),'break')[1])
        w.insert('1.0',chat.home.chat_text)
        w.edit_reset()
        self.adjust()

    def paste(self,event):
        try:raw=self.edit.clipboard_get()
        except tk.TclError:return 'break'
        value=raw.replace('\r\n','\n').replace('\r','\n')
        self.edit.edit_separator()
        if self.edit.tag_ranges('sel'):self.edit.delete('sel.first','sel.last')
        self.edit.insert('insert',value)
        self.edit.edit_separator()
        self.edit.see('insert')
        return 'break'

    def select_all(self,event):
        self.edit.tag_add('sel','1.0','end-1c')
        return 'break'

    def enter(self,event):
        if composing(self.edit):return 'break'
        if event.state & 1:
            if self.edit.tag_ranges('sel'):self.edit.delete('sel.first','sel.last')
            self.edit.insert('insert','\n')
            self.edit.see('insert')
        elif not self.enter_down:
            self.enter_down=True
            self.chat.home.send()
        return 'break'

    def release(self):self.enter_down=False

    def focus_state(self,state):
        self.focused=state
        if not state:self.release()
        self.paint()

    def focus(self,event=None):self.edit.focus_set()

    def value(self):return self.edit.get('1.0','end-1c')

    def changed(self,event):
        if not self.edit.edit_modified():return
        self.edit.edit_modified(False)
        self.chat.toast('')
        self.schedule()

    def schedule(self):
        if not self.job:self.job=self.after_idle(self.adjust)

    def layout(self,event):
        self.paint();self.schedule()

    def paint(self):
        self.delete('back')
        surface(self,'active' if self.focused else 'input',0,0,self.winfo_width(),self.winfo_height())
        self.tag_lower('back')

    def adjust(self):
        self.job=None
        value=self.value()
        if value:self.placeholder.place_forget()
        else:self.placeholder.place(x=20,y=15)
        n=len(value);size=len(value.encode('utf8'))
        too_big=n>2000 or size>6000
        counter=f'{n} / 2000' if n>=1600 else ''
        if too_big:counter='超出长度限制'
        self.counter.configure(text=counter,fg='#b33b28' if too_big else MUTED)
        off=not value.strip() or too_big or self.locked
        self.submit.set(disabled=off,icon='dim' if off else 'send')
        lines=self.edit.count('1.0','end','update','displaylines')
        target=102+max(0,min(5,(int(lines or 1))-1))*self.line_height
        if target!=self.high:
            self.high=target
            self.configure(height=target)
            self.edit.place_configure(height=target-102+self.line_height)
            self.edit.see('insert')
        self.hint.configure(text='Enter 发送    Shift + Enter 换行' if self.winfo_width()>470 else 'Shift + Enter 换行')

    def dispose(self):
        if self.job:self.after_cancel(self.job)
        self.job=None

class Chat:
    def __init__(self,shell,parent):
        self.shell=shell;self.home=h=shell.home
        self.thread=shell.thread
        self.panel=p=flat(parent);p.pack(fill='both',expand=True)
        self.closed=False
        self.messages=[]
        self.jobs={}
        self.finding=False
        self.hits=[]
        self.hit=-1
        self.bodies=[]
        self.rows=[]
        self.y_starts={}
        self.display_ids={}
        self.just_sent=False
        self.height=0
        self.layout_width=0
        self.last_state=None
        self.notice_kind=''
        self.search_bar=bar=flat(p,SIDE,height=48)
        bar.pack_propagate(False)
        Button(bar,'close',lambda:self.search(False),hint='结束搜索  Esc').pack(side='right',padx=(3,12))
        Button(bar,'down',lambda:self.select(1),hint='下一个匹配项').pack(side='right')
        Button(bar,'up',lambda:self.select(-1),hint='上一个匹配项').pack(side='right')
        self.match_count=text(bar,'',13,MUTED)
        self.match_count.pack(side='right',padx=8)
        tk.Label(bar,bg=SIDE,image=image(bar,'find')).pack(side='left',padx=(18,12))
        self.query=tk.Entry(bar,font=(FONT,-15),bg=SIDE,fg=INK,insertbackground=INK,bd=0,highlightthickness=0)
        self.query.pack(side='left',fill='x',expand=True,ipady=6)
        self.query.bind('<Return>',lambda e:self.select(1))
        self.query.bind('<Shift-Return>',lambda e:self.select(-1))
        self.query.bind('<KeyRelease>',self.on_query)

        self.last_query=''
        self.tray=tray=flat(p)
        tray.pack(side='bottom',fill='x')
        self.foot=foot=flat(tray,height=43)
        foot.pack(side='bottom',fill='x')
        foot.pack_propagate(False)
        self.caption=text(foot,'',12,MUTED)
        self.caption.pack(expand=True)
        self.dock=dock=flat(tray)
        dock.pack(side='bottom',fill='x',padx=34)
        self.composer=Composer(dock,self)
        self.composer.pack(side='bottom',fill='x')
        self.edit=h.edit=self.composer.edit
        h.submit=self.composer.submit
        self.feedback=text(dock,'',13,'#ab401e',wraplength=570)
        self.warning=flat(dock,'#fff5e4')
        self.action=tk.Button(self.warning,bg='#fff5e4',fg='#764000',font=(FONT,-13,'bold'),activebackground='#ffebc9',
                              bd=0,padx=10,pady=9,highlightthickness=0,cursor='hand2')
        self.action.pack(side='right',padx=6)
        self.explanation=text(self.warning,'',13,'#744413',wraplength=462)
        self.explanation.pack(side='left',fill='x',expand=True,padx=(14,2),pady=8)
        self.canvas=h.transcript=c=tk.Canvas(p,bg=PAPER,highlightthickness=0,bd=0,yscrollincrement=1)
        c.pack(fill='both',expand=True)
        self.bodyfont=tkfont.Font(self.panel,font=BODY)
        self.jump=Button(p,'jump',self.bottom,hint='跳到最新消息',fill='jumpbox',width=34,height=34)
        self.scroll=tk.Canvas(p,width=8,bg=PAPER,bd=0,highlightthickness=0, cursor='arrow')
        self.scroll.bind('<ButtonPress-1>',self.scroll_press)
        self.scroll.bind('<B1-Motion>',self.scroll_drag)
        self.scroll.bind('<ButtonRelease-1>',lambda e:self.scroll.configure(cursor='arrow'))
        self.scroll_drag_y=0
        self.scroll.bind('<Enter>',lambda e:self.scroll.itemconfigure('thumb',fill='#929292'))
        self.scroll.bind('<Leave>',lambda e:self.scroll.itemconfigure('thumb',fill='#c9c9c9'))
        self.fraction=(0.,1.)
        self.scroll.bind('<Configure>',lambda e:self.scrollbar(*self.fraction))
        c.configure(yscrollcommand=self.scrollbar)
        c.bind('<Configure>',self.resized)
        c.bind('<Button-1>',lambda e:c.focus_set())
        c.bind('<Prior>',lambda e:c.yview_scroll(-1,'pages'))
        c.bind('<Next>',lambda e:c.yview_scroll(1,'pages'))
        c.bind('<End>',lambda e:self.bottom())
        c.bind('<Home>',lambda e:c.yview_moveto(0))
        self.defer('focus',self.edit.focus_set,30)
        p.bind('<Map>',lambda e:self.defer('first',h.update_ui,1))
        self.defer('first',h.update_ui,80)

    def defer(self,key,fn,ms=0):
        def run():
            self.jobs.pop(key,None)
            if not self.closed:fn()
        if key in self.jobs:self.panel.after_cancel(self.jobs[key])
        self.jobs[key]=self.panel.after(ms,run)

    def toast(self,msg):
        if not msg:
            self.feedback.pack_forget()
            return
        self.feedback.configure(text=msg)
        self.feedback.pack(fill='x',pady=(0,8))
        self.defer('toast',lambda:self.feedback.pack_forget(),4800)

    def status(self,v,status):
        h=self.home
        try:allowed=h._chat_allowed()
        except (ValueError,OSError):allowed=False
        a=next(row for row in v['people'] if row['actor']=='A')
        cleared=not any(z['provider']=='GPT' for z in v['circuits'])
        alert=any(z['actor']=='A' and z['stage']=='unknown' for z in v['pending'])
        key=(status,allowed,cleared,alert,a['mode'],a['reason'])
        if self.last_state==key:return
        self.last_state=key
        self.composer.locked=not allowed
        self.composer.schedule()
        self.caption.configure(text='离线演示使用固定回复，不连接模型服务。' if h.lab else '仅与三月 A 私聊。她可以查看获准的对话记录，也可以主动发来消息。')
        why='';op='运行与维护';cmd=lambda:h.go('运行与维护')
        if not allowed:
            why='私聊权限已关闭。草稿会留在当前窗口。'
            op='查看授权';cmd=lambda:h.go('材料与授权')
        elif status=='停止中':why='后台正在停止，已入箱的消息会保留。'
        elif alert:why='有请求的回执待核对，请勿重复发送。'
        elif not cleared:why='主模型通道暂不可用。请到运行页核对。'
        elif status!='运行中':
            if h.lab:
                why='点击「启动演示」，即可在本地收发消息。'
                op='启动演示'
            else:
                why='后台'+status+'，现在发送只会入箱。继续运行可能产生费用。'
                op='继续运行' if v['active'] else '启动后台'
            cmd=h.restart
        elif a['mode']=='pause':why='A 已选择暂停。新消息会保留在收件箱。'
        elif a['reason'] and ('不足' in a['reason'] or '未交出' in a['reason'] or '限额' in a['reason']):
            why='当前有请求未能提交，请检查服务和费用状态。'
        if why:
            self.explanation.configure(text=why)
            self.action.configure(text=op,command=cmd)
            self.warning.pack(fill='x',pady=(0,11))
        else:self.warning.pack_forget()

    def unavailable(self):
        self.last_state=None
        self.composer.locked=True
        self.composer.schedule()
        self.explanation.configure(text='档案暂不可用，草稿仍在。请检查原目录。')
        self.action.configure(text='查看找回',command=lambda:self.home.go('备份与找回'))
        self.warning.pack(fill='x',pady=(0,10))

    def accept_wheel(self,w):
        return w in (self.scroll,self.canvas) or str(w).startswith(str(self.canvas)+'.')

    def wheel(self,delta):
        self.canvas.yview_scroll(-round(delta*.5),'units')

    def scrollbar(self,a,b):
        if self.closed:return
        a,b=float(a),float(b);self.fraction=(a,b)
        self.jump.place_forget()
        if b-a>.9999 or self.height<1:
            self.scroll.place_forget();return
        if b<.999 and (1-b)*self.height>45:
            self.jump.place(relx=.5,y=max(18,self.canvas.winfo_y()+self.canvas.winfo_height()-31),anchor='center')
            self.jump.tk.call('raise',str(self.jump))
        self.scroll.place(in_=self.canvas,relx=1,x=-10,y=0,width=9,relheight=1,anchor='ne')
        self.scroll.tk.call('raise',str(self.scroll))
        h=self.scroll.winfo_height()
        sh=min(h,max(32,round(h*(b-a))))
        top=(h-sh)*a/max(1e-8,1-b+a)
        self.scroll.delete('all')
        self.scroll.create_line(4,top+4,4,top+sh-4,width=6,capstyle='round',fill='#c9c9c9',tags='thumb')

    def scroll_press(self,event):
        a,b=self.fraction
        self.scroll.configure(cursor='hand2')
        h=max(1,self.scroll.winfo_height())
        if event.y<h*a or event.y>h*b:
            self.canvas.yview_moveto(event.y/h-(b-a)/2)
        self.scroll_drag_y=event.y_root
        self.scroll_start=self.canvas.yview()[0]

    def scroll_drag(self,event):
        h=max(1,self.scroll.winfo_height())
        self.canvas.yview_moveto(self.scroll_start+(event.y_root-self.scroll_drag_y)/h)

    def bottom(self):
        self.canvas.yview_moveto(1.)
        self.just_sent=False
        return 'break'

    def send(self):
        owner=self.shell
        if self.closed or self.thread!=owner.thread or owner.send_lock or self.composer.locked:return
        value=self.composer.value()
        if not value.strip():return
        if len(value)>2000 or len(value.encode('utf8'))>6000:
            return self.toast('请将消息缩短至 2000 字、6000 个 UTF-8 字节以内。')
        owner.send_lock=True
        try:
            if not owner.retry_id or owner.retry_id[0]!=value:
                owner.retry_id=(value,uuid4().hex)
            localmail.post(self.home.folder,'A',value,event=owner.retry_id[1],thread=self.thread)
        except ValueError as exc:
            self.toast(str(exc));return
        except (OSError, sqlite3.Error):
            self.toast('暂时无法确认投递，草稿已保留。请核对存储位置。');return
        except (Denied, Conflict):
            self.toast('无法通过当前通道投递。请核对档案和私聊授权。');return
        finally:
            owner.send_lock=False
        owner.retry_id=None
        self.home.chat_text=''
        self.edit.delete('1.0','end')
        self.edit.edit_reset()
        self.edit.focus_set()
        self.toast('')
        self.just_sent=True
        self.home.update_ui()

    def resized(self,event):
        if self.closed:return
        pad=max(26,(event.width-756)//2)
        self.dock.pack_configure(padx=pad)
        self.explanation.configure(wraplength=max(220,event.width-pad*2-154))
        self.feedback.configure(wraplength=event.width-pad*2)
        if self.layout_width!=event.width or not self.height or not self.messages:
            self.defer('resize',self.reflow,45)
        elif self.fraction[1]>.995:self.defer('tail',self.bottom)


    def position(self):
        y=self.canvas.canvasy(0)
        starts=[i for i,offset in self.y_starts.items() if offset<=y+1]
        if self.fraction[1]>.999 and not self.finding:return None
        if starts:
            i=starts[-1]
            return (self.display_ids[i],y-self.y_starts[i])
        return (None,y)

    def refresh(self,messages,force=False):
        if self.closed:return
        self.messages=messages
        self.reflow()

    def _field(self,value,x,y,width,bg,side,idx):
        c=self.canvas
        w=tk.Text(c,font=BODY,bg=bg,fg=INK,insertwidth=0,bd=0,highlightthickness=0,padx=0,pady=0,
                  wrap='char',spacing1=1,spacing2=5,spacing3=4,relief='flat',cursor='xterm',
                  selectbackground='#bcd8ff',selectforeground=INK,exportselection=False,
                  height=1,width=1,takefocus=0,undo=False)
        w.insert('1.0',value)
        w.configure(state='disabled')
        w.tag_configure('found',background='#ffe593')
        w.tag_configure('current',background='#ffbd50')
        w.bind('<Control-f>',lambda e:self.shell.search())
        w.bind('<Control-End>',lambda e:self.bottom())
        w.bind('<MouseWheel>',lambda e:(self.wheel(e.delta),'break')[1])
        def menu(e):
            def selected():
                if w.tag_ranges('sel'):return w.get('sel.first','sel.last')
                return value
            popup(w,[('复制选中内容' if w.tag_ranges('sel') else '复制消息',lambda:widget_copy(w,selected())),
                     ('复制全文',lambda:widget_copy(w,value)),None,('搜索聊天',self.shell.search)],
                     e.x_root,e.y_root)
            return 'break'
        w.bind('<Button-3>',menu)
        # Canvas does not allocate size to an offscreen window. Measure at
        # its real pixel width before attaching it to the scroll region.
        w.place(x=-width-8,y=0,width=width,height=30)
        item=None
        obj=dict(w=w,item=item,x=x,y=y,width=width,side=side,text=value,idx=idx)
        self.bodies.append(obj)
        return obj

    def _copy(self,btn,value):
        widget_copy(btn,value)
        btn.set(icon='check')
        self.defer(str(btn),lambda:btn.set(icon='copy') if btn.winfo_exists() else None,1250)

    def _earlier(self):
        self.shell.chat_limit+=48
        self.reflow()

    def _sender(self, msg, idx, by_id):
        """A separate A message, optionally linked to an earlier visitor message."""
        stamp=lambda t:time.strftime('%H:%M',time.localtime(t)) if t is not None else ''
        parts=['三月']
        if self.shell.show_time and msg['at'] is not None:
            parts.append(stamp(msg['at']))
        target=msg.get('reply_to')
        earlier=by_id.get(target)
        if earlier is not None and earlier!=idx-1:
            # A response may refer to an older message. Only label a link if
            # the original is present in this exact visitor conversation.
            original=self.messages[earlier]
            if original['side']=='me':
                parts.append('回复「' + ' '.join(original['text'].split())[:16] + '」')
        return '   ·   '.join(parts)

    def reading_width(self,value,maximum):
        # Keep short line endings and punctuation together without inserting
        # any characters into the selectable original.
        for paragraph in value.splitlines():
            if not paragraph:continue
            amount=sum(self.bodyfont.measure(z) for z in paragraph) if len(paragraph)<190 else self.bodyfont.measure(paragraph)
            if amount<=maximum-2:continue
            rows=(amount+maximum-1)//maximum
            tail=amount-(rows-1)*maximum
            if tail<57:
                return maximum-max(48,(60-tail+rows-2)//(rows-1))
        return maximum

    def reflow(self):
        if self.closed or self.canvas.winfo_width()<100:return
        c=self.canvas
        anchor=self.position() if self.height and self.messages else self.shell.chat_pos
        if self.messages:self.shell.chat_pos=None
        if self.just_sent:anchor=None
        self.just_sent=False
        width=c.winfo_width();self.layout_width=width
        x=max(33,(width-744)//2);right=width-x
        bodywidth=right-x
        y=17
        current=self.display_ids.get(self.hits[self.hit][0]) if 0<=self.hit<len(self.hits) else None
        by_id={msg['id']:i for i,msg in enumerate(self.messages)}
        self.y_starts={}
        self.display_ids={}
        self.rows=[];self.bodies=[]
        for child in c.winfo_children():child.destroy()
        c.delete('all')
        if not self.messages:
            if self.home.hist is None and not self.shell.visible_thread():return
            c.create_image(width//2,max(42,c.winfo_height()*.42-39),image=image(c,'moon'))
            c.create_text(width//2,max(85,c.winfo_height()*.42+5),text='今天想聊点什么？',font=(FONT,-26,'bold'),fill=INK)
            self.height=1
            c.configure(scrollregion=(0,0,width,1))
            self.highlights()
            return
        self.hit=-1
        start=max(0,len(self.messages)-self.shell.chat_limit)
        if anchor and anchor[0] in by_id:
            start=min(start,by_id[anchor[0]])
            self.shell.chat_limit=max(self.shell.chat_limit,len(self.messages)-start)
        if start:
            prev=Button(c,None,self._earlier,title='查看更早的消息',width=138,height=32,fg=MUTED,size=13,fill='milky')
            c.create_window(width//2,y+16,window=prev)
            y+=50
        # Allocate native selectable text before asking Tk for the wrapped pixel height.
        for i in range(start,len(self.messages)):
            msg=self.messages[i]
            value=msg['text']
            if msg['side']=='me':
                limit=round(.73*bodywidth)
                longest=max((self.bodyfont.measure(st) for st in value.split('\n')),default=20)
                space=limit if '\t' in value else min(max(20,longest+3),limit)
                body=self._field(value,right-space-16,y,space,'#f2f2f2','me',i)
            elif msg['side']=='them':
                body=self._field(value,x,y,self.reading_width(value,bodywidth),PAPER,'them',i)
            else:
                raise ValueError('消息发送方未知')
            self.rows.append((i,body))
        c.update_idletasks()
        if self.closed:return
        last_date=None
        def place(b,at):
            w=b['w']
            val=w.count('1.0','end','update','ypixels')
            h=max(26,(int(val or 0))+2)
            w.place_forget()
            b['item']=c.create_window(b['x'],at,window=w,width=b['width'],height=h,anchor='nw')
            b['y']=at
            w.yview_moveto(0)
            return h
        today=time.strftime('%Y-%m-%d')
        for i,body in self.rows:
            msg=self.messages[i]
            lt=time.localtime(msg['at']) if msg['at'] is not None else None
            day=time.strftime('%Y-%m-%d',lt) if lt else None
            self.y_starts[i]=y
            self.display_ids[i]=msg['id']
            if self.shell.show_time and day and day!=last_date:
                name='今天' if day==today else f'{lt.tm_year} 年 {lt.tm_mon} 月 {lt.tm_mday} 日'
                c.create_text(width//2,y+9,text=name,fill=MUTED,font=SMALL)
                y+=36
                last_date=day
            if msg['side']=='me':
                h=place(body,y+10)
                surface(c,'bubble',body['x']-16,y,body['width']+32,h+16,tag='msg')
                y+=h+16
                progress=msg['progress']
                mark=time.strftime('%H:%M',lt)+'   ' if self.shell.show_time and lt else ''
                if mark or progress:
                    color='#9d501d' if any(f in progress for f in ('未完成','核对','未获')) else MUTED
                    c.create_text(right-3,y+15,text=mark+progress,fill=color,font=SMALL,anchor='e')
                    y+=23
                y+=16
            else:
                c.create_text(x,y+8,text=self._sender(msg,i,by_id),fill=MUTED,font=SMALL,anchor='w')
                y+=24
                y+=place(body,y)
                button=Button(c,'copy',None,width=30,height=30,hint='复制消息')
                button.cmd=lambda b=button,s=body['text']:self._copy(b,s)
                c.create_window(x-5,y+3,window=button,anchor='nw')
                y+=46
        self.height=y+4
        c.configure(scrollregion=(0,0,width,self.height))
        if anchor is None:self.bottom()
        else:
            key,offset=anchor
            i=by_id.get(key)
            c.yview_moveto((self.y_starts.get(i,0)+offset)/self.height)
        self.highlights()
        if current is not None and self.hits:
            self.hit=next((n for n,(i,_) in enumerate(self.hits) if self.messages[i]['id']==current),-1)
            self.mark()

    def search(self,open_it):
        self.finding=open_it
        if not open_it:
            self.search_bar.pack_forget()
            self.query.delete(0,'end')
            self.edit.focus_set()
            self.highlights()
        else:
            self.search_bar.pack(side='top',fill='x',before=self.canvas)
            self.query.focus_set()
            self.query.select_range(0,'end')
            self.highlights(jump=True)

    def on_query(self,e):
        if e.keysym in ('Return','KP_Enter','Escape','Shift_L','Shift_R'):return
        self.defer('search',lambda:self.highlights(jump=True),120)

    def highlights(self,jump=False):
        self.hits=[];self.hit=-1
        needle=self.query.get() if self.finding else ''
        self.last_query=needle
        if needle:
            folded=needle.casefold()
            for i,m in enumerate(self.messages):
                if folded in m['text'].casefold():self.hits.append((i,m['side']))
        self.mark()
        if self.hits and jump:self.select(-1)

    def mark(self):
        for obj in self.bodies:
            w=obj['w']
            w.tag_remove('found','1.0','end')
            w.tag_remove('current','1.0','end')
            if not self.last_query or not self.hits:continue
            pos='1.0'
            tag='current' if self.hit>=0 and self.hits[self.hit]==(obj['idx'],obj['side']) else 'found'
            count=tk.IntVar(master=w)
            while True:
                idx=w.search(self.last_query,pos,stopindex='end-1c',nocase=True,count=count)
                if not idx or not count.get():break
                pos=f'{idx}+{count.get()}c'
                w.tag_add(tag,idx,pos)
        self.match_count.configure(text=(f'{self.hit+1} / {len(self.hits)} 条' if self.hits and self.hit>=0
               else f'{len(self.hits)} 条' if self.hits else '没有匹配消息' if self.last_query else '查找本次会话'))

    def select(self,step):
        if self.last_query!=self.query.get():self.highlights()
        if not self.hits:return 'break'
        new=(self.hit+step)%len(self.hits) if self.hit>=0 else (0 if step>0 else len(self.hits)-1)
        i,side=self.hits[new]
        if i not in self.y_starts:
            self.shell.chat_limit=max(self.shell.chat_limit,len(self.messages)-i+12)
            self.reflow()
        self.hit=new
        self.mark()
        b=next(obj for obj in self.bodies if obj['idx']==i and obj['side']==side)
        ranges=b['w'].tag_ranges('current')
        offset=0
        if ranges:
            pixels=b['w'].count('1.0',ranges[0],'update','ypixels')
            if pixels:offset=int(pixels)
        self.canvas.yview_moveto((b['y']+offset-self.canvas.winfo_height()*.28)/self.height)
        return 'break'

    def close(self):
        self.closed=True
        self.home.chat_text=self.composer.value()
        self.shell.chat_pos=self.position()
        for job in self.jobs.values():self.panel.after_cancel(job)
        self.jobs.clear()
        self.composer.dispose()
