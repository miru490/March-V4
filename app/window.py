"""March · Windows local control surface. Opening the window never creates a profile."""
import sys,ctypes
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import tkinter as tk
from tkinter import ttk,filedialog,messagebox
from desk import *
import api_settings
from api_page import PAGE as API_PAGE, ApiPage, source_summary, route_summary
FONT='Microsoft YaHei UI'
PAPER='#fffefa';INK='#193c38';SEA='#17685b';DARK='#133f39';BG='#f2f3ec';MUTED='#546a64';LINE='#dde6dd';SOFT='#e4f1e9';WARM='#ffe5ba';RUST='#994627'
def frame(p,bg=PAPER,**kw):return tk.Frame(p,bg=bg,**kw)
def label(p,s,sz=14,color=INK,bg=None,bold=False,**kw):
    return tk.Label(p,text=s,bg=bg or p.cget('bg'),fg=color,font=(FONT,-sz,'bold' if bold else 'normal'),anchor='w',justify='left',bd=0,**kw)
def btn(p,s,fn,bg=SEA,fg=PAPER,w=0):
    return tk.Button(p,text=s,command=fn,font=(FONT,-14,'bold'),bg=bg,fg=fg,activebackground='#bee4ce',activeforeground=INK,relief='flat',overrelief='flat',bd=0,highlightthickness=0,padx=15,pady=9,width=w,cursor='hand2')
def entry(p,var,width=12):
    return tk.Entry(p,textvariable=var,width=width,relief='flat',bg=BG,fg=INK,insertbackground=SEA,font=(FONT,-15),highlightthickness=1,highlightbackground=LINE)
def box(p,v,s):
    return tk.Checkbutton(p,text=s,variable=v,onvalue=True,offvalue=False,font=(FONT,-14),fg=INK,bg=p.cget('bg'),anchor='w',activebackground=SOFT,selectcolor=PAPER,bd=0,padx=0)
def line(p):frame(p,LINE,height=1).pack(fill='x',pady=10)
def human(v):return time.strftime('%m-%d %H:%M:%S',time.localtime(v)) if v is not None else '—'
def para(p,s,sz=14,c=MUTED,bold=False,pad=4):
    w=label(p,s,sz,c,bold=bold,wraplength=704)
    w.pack(fill='x',pady=pad);return w
def edits(p,n):
    w=tk.Text(p,height=n,font=(FONT,-15),bg=BG,fg=INK,padx=13,pady=10,wrap='char',undo=True,bd=0,highlightthickness=1,highlightbackground=LINE)
    return w

class Home:
    names=['开始','三月','初始信',API_PAGE,'材料与授权','费用与供应','运行与维护','备份与找回','启用确认']
    def __init__(self,root,sandbox=None):
        self.root=root;self.lab=sandbox is not None
        self.api_page=None
        if self.lab:self.names=[name for name in self.names if name!=API_PAGE]
        self.mode='synthetic' if self.lab else 'live'
        self.base=registry(sandbox)
        self.folder=find(self.base)
        self.selected='';self.nav={};self.letter_text='';self.chat_text='';self.hist=None
        self.s=config(self.folder) if self.folder else defaults(False)
        if self.folder:require(inspect(self.folder)['mode']==self.mode,'档案命名空间与入口不符')
        self.v={}; self.statevars()
        self._refresh_job=None
        root.title('March V4  ·  A1.1')
        root.geometry('1020x748');root.minsize(940,690);root.configure(bg=BG)
        root.protocol('WM_DELETE_WINDOW',self.leave)
        left=frame(root,DARK,width=202);left.pack(side='left',fill='y');left.pack_propagate(False)
        top=frame(left,DARK);top.pack(fill='x',pady=(20,18),padx=17)
        moon=tk.Canvas(top,bg=DARK,width=48,height=54,highlightthickness=0);moon.pack(side='left')
        moon.create_oval(2,9,37,44,fill='#ffe1a7',outline='');moon.create_oval(12,4,44,36,fill=DARK,outline='')
        moon.create_polygon(32,10,34,17,41,19,34,21,32,28,30,21,23,19,30,17,fill=PAPER)
        label(top,'三月',24,PAPER,bold=True).pack(side='left')
        label(top,'V4',13,'#94c9b7').pack(side='left',padx=8,pady=(8,0))
        for i,k in enumerate(self.names):
            if i==3 or k=='启用确认':frame(left,'#336158',height=1).pack(fill='x',padx=20,pady=9)
            bt=btn(left,k,lambda t=k:self.go(t),DARK,'#d1e5dc')
            bt.configure(anchor='w',padx=17,pady=11 if self.lab else 9)
            bt.pack(fill='x',padx=12,pady=1);self.nav[k]=bt
        self.stopbtn=btn(left,'立即停派',self.pause,'#f8d3ba','#733a26')
        self.stopbtn.pack(side='bottom',fill='x',padx=15,pady=(4,18))
        self.brand=label(left,'',13,'#c8e6d9',wraplength=164);self.brand.pack(side='bottom',fill='x',padx=20,pady=9)
        area=frame(root,BG);area.pack(fill='both',expand=True,padx=24,pady=19)
        hdr=frame(area,BG);hdr.pack(fill='x',pady=(0,14))
        self.title=label(hdr,'',24,INK,bold=True);self.title.pack(side='left')
        self.chat_button=btn(hdr,'打开私聊',lambda:self.go('三月'),SOFT,SEA)
        self.tag=label(hdr,'',13,SEA,bold=True,padx=10,pady=6);self.tag.pack(side='right')
        self.message=label(area,'',13,RUST,wraplength=705)
        self.message.pack(side='bottom',fill='x',pady=(6,0))
        self.sheet=frame(area,PAPER,highlightthickness=1,highlightbackground=LINE)
        self.sheet.pack(fill='both',expand=True)
        self.body=frame(self.sheet);self.body.pack(fill='both',expand=True,padx=23,pady=16)
        self.go('运行与维护' if self.folder else '备份与找回' if creation_status(self.base)!='尚未启用' else '开始')
        if self.lab and self.folder and readlife_from(self.folder)['stopped']:
            self.notify('离线演示使用固定回复。点击「启动演示」，再打开私聊。')
        self.every()
    def statevars(self):
        s=self.s
        def field(k,value,b=False):self.v[k]=tk.BooleanVar(master=self.root,value=value) if b else tk.StringVar(master=self.root,value=str(value))
        for key in ('chat','accepted','prices_confirmed'):field(key,s[key],True)
        field('path',self.folder or '');field('backup',rd(self.folder/'profile.json')['backup'] if self.folder else '')
        field('background',('继续' if s['background'] else '停派') if self.folder else '')
        for a in 'AB':field('letter'+a,a in s['letter'],True)
        field('library',all(all(pg['key'] in s['catalog'][a] for pg in PAGES) for a in 'AB'),True)
        for p in ('GPT','DS'):
            for k in ('limit','price_in','price_out','price_cache','price_write','rpm'):
                field(p+k,s[p][k] if k!='limit' or s[p][k] else '')
        for key in ['cycle','utc']:field(key,s[key])
        field('confirm','')
    def notify(self,s):self.message.configure(text=s)
    def read_inputs(self,page=None):
        # Read only the intended change. A half-typed price cannot block a withdrawal.
        s=json.loads(canonical(self.s))
        if page in (None,'开始'):
            s['background']={'继续':True,'停派':False}.get(self.v['background'].get())
        if page in (None,'材料与授权'):
            s['chat']=self.v['chat'].get()
            s['letter']=[a for a in 'AB' if self.v['letter'+a].get()]
            keys=[p['key'] for p in PAGES] if self.v['library'].get() else []
            s['catalog']={a:keys[:] for a in 'AB'}
        if page in (None,'费用与供应'):
            s['prices_confirmed']=self.v['prices_confirmed'].get()
            s['cycle']=self.v['cycle'].get()
            try:
                s['utc']=int(self.v['utc'].get())
                for p in ('GPT','DS'):
                    s[p]['limit']=float(self.v[p+'limit'].get().strip() or '0')
                    for k in ('price_in','price_out','price_cache','price_write'):
                        s[p][k]=float(self.v[p+k].get())
                    s[p]['rpm']=int(self.v[p+'rpm'].get())
            except (ValueError,OverflowError):raise ValueError('请检查两家服务的原币总额或计价参数。') from None
            s['tools']=['A','B'] if s['DS']['limit']>0 else []
        if page is None:s['accepted']=self.v['accepted'].get()
        return s
    def reload_settings(self):
        if not self.folder:return
        self.s=config(self.folder);self.statevars()
        self.go(self.selected)
        self.notify('已载入最新设置。未发布的信件草稿仍保留，请重新核对授权。')
    def go(self,name,*,force=False):
        if name not in self.names:return
        if self.api_page is not None:
            if name==API_PAGE and not force:return
            if not force and self.api_page.dirty() and not messagebox.askyesno(
                    '离开模型配置','离开会清空两条通道尚未保存的输入。仍要离开？',parent=self.root,default='no'):
                return
            self.api_page.close()
            self.api_page=None
        if self.selected=='初始信':self.letter_text=self.memo.get('1.0','end-1c')
        if self.selected=='三月' and getattr(self,'edit',None) and self.edit.winfo_exists():self.chat_text=self.edit.get('1.0','end-1c')
        self.selected=name;self.notify('')
        for t,x in self.nav.items():x.configure(bg=SEA if name==t else DARK,fg=PAPER if name==t else '#cde5da')
        for w in self.body.winfo_children():w.destroy()
        self.title.configure(text=name)
        if self.folder and name=='运行与维护':self.chat_button.pack(side='right',padx=10)
        else:self.chat_button.pack_forget()
        if name==API_PAGE:
            self.api_page=ApiPage(self,sys.modules[__name__])
        else:
            pages={'开始':self.start,'三月':self.chat,'初始信':self.letter,'材料与授权':self.material,
                   '费用与供应':self.money,'运行与维护':self.ops,'备份与找回':self.recovery,'启用确认':self.review}
            pages[name]()
        self.update_ui()
    def footer(self):
        f=frame(self.body);f.pack(side='bottom',fill='x',pady=(9,0));return f
    def pathrow(self,k,name):
        p=frame(self.body);p.pack(fill='x',pady=4)
        label(p,name,14,INK,bold=True,width=10).pack(side='left')
        def choosepath():
            v=filedialog.askdirectory(parent=self.root,title='选择保存位置')
            if v:self.v[k].set(str(Path(v)/('March V4 生活档案' if k=='path' else 'March V4 备份')))
        choose=btn(p,'选择位置',choosepath,SOFT,SEA);choose.pack(side='right',padx=(8,0))
        en=entry(p,self.v[k]);en.pack(fill='x',expand=True,ipady=7,side='left')
        if self.folder:en.configure(state='readonly');choose.configure(state='disabled')
    def start(self):
        p=self.body
        banner=frame(p,SOFT);banner.pack(fill='x',pady=(0,10))
        top=label(banner,'同一份生活，两份独立的时间' if self.folder else '先准备，不会自动唤醒',20,INK,bold=True)
        top.pack(fill='x',padx=17,pady=(14,5))
        label(banner,'日常私聊只给 A。B 可以独立阅读、试算、安排自己的时间，也可以停下来。',14,SEA,wraplength=638).pack(fill='x',padx=17,pady=(0,15))
        para(p,'档案与备份',16,INK,True)
        self.pathrow('path','生活档案');self.pathrow('backup','独立备份')
        para(p,'选一个新目录，勿放在程序目录中。已有档案请从「备份与找回」进入。',13)
        line(p)
        para(p,'关闭聊天窗口以后',16,INK,True)
        r=frame(p);r.pack(fill='x')
        for k,word in [('停派','暂停新派发'),('继续','允许后台按个人时钟继续，可能计费')]:
            tk.Radiobutton(r,text=word,tristatevalue='none',value=k,variable=self.v['background'],font=(FONT,-14),bg=PAPER,fg=INK).pack(side='left',padx=(0,15))
        para(p,'电脑休眠或服务关闭时不派发。再次启动按原账处理过期时点，不补造经历。',13)
        line(p)
        if self.lab:para(p,'离线演示使用固定回复，不连接模型服务。',14,SEA,True)
        else:
            row=frame(p);row.pack(fill='x')
            self.api_button=btn(row,API_PAGE,lambda:self.go(API_PAGE),SOFT,SEA)
            self.api_button.pack(side='right')
            label(row,source_summary(),14,SEA,bold=True,wraplength=464).pack(side='left')
        para(p,'工作库存原件、查询、动作与账目。历史归档只记精选元数据，归档异常会提示。备份另做，可能留有明文。初始信可空白。',13)
        f=self.footer()
        if self.folder:
            self.apply_window=btn(f,'保存关窗选择',self.apply,SOFT,SEA)
            self.apply_window.pack(side='right',padx=5)
        btn(f,'查看材料与授权  →',lambda:self.go('材料与授权')).pack(side='right')
        btn(f,'写初始信',lambda:self.go('初始信'),SOFT,SEA).pack(side='left')
    def letter(self):
        p=self.body;self.title.configure(text='《写给三月的信》')
        ver=None
        if self.folder:
            with closing(open_existing(self.folder/'working.db',readonly=True)) as c:ver=letter(c)
        para(p,'已发布第 '+str(ver['version'])+' 版   ·   修改将另建版本' if ver else '尚未提供   ·   可以留空',16,SEA,True)
        para(p,'一份原件，A、B 各有本地读权。只让已勾选一侧的 GPT 处理该版，不向 DeepSeek 提供，不自动投信或提醒。最多 6000 字、18000 字节。',13)
        f=self.footer()
        self.memo=edits(p,10);self.memo.pack(fill='both',expand=True,pady=10)
        self.memo.insert('1.0',self.letter_text)
        r=frame(p);r.pack(fill='x')
        for a in 'AB':box(r,self.v['letter'+a],'允许 '+a+' 的 GPT 处理').pack(side='left',padx=(0,25))
        def draft():
            try:letterguard.local_only(self.memo.get('1.0','end-1c'))
            except ValueError as e:self.notify(str(e));return
            fn=filedialog.asksaveasfilename(parent=self.root,defaultextension='.txt',title='另存本地草稿')
            if fn:Path(fn).write_text(self.memo.get('1.0','end-1c'),encoding='utf8');self.notify('已另存。尚未发布。')
        def load():
            fn=filedialog.askopenfilename(parent=self.root,title='打开 UTF-8 草稿')
            if fn:
                s=Path(fn).read_text(encoding='utf-8-sig');self.memo.delete('1.0','end');self.memo.insert('1.0',s)
        def cancel():
            self.memo.delete('1.0','end');self.letter_text='';self.notify('已取消草稿，已发布版本不变。')
        def save():
            try:letterguard.precheck(self.memo.get('1.0','end-1c'))
            except ValueError as e:self.notify(str(e));return
            if self.folder:
                if not messagebox.askyesno('另版发布','按上方选择授予本版处理许可？原稿保留，不会发送私聊。',parent=self.root):return
                try:replace_letter(self.folder,self.memo.get('1.0','end-1c'),[a for a in 'AB' if self.v['letter'+a].get()],expected=self.s['_revision'])
                except ValueError as err:self.notify(str(err));return
                self.s=config(self.folder);self.statevars()
                self.memo.delete('1.0','end');self.go('初始信')
            else:self.go('启用确认')
        for name,func in [('打开草稿',load),('另存草稿',draft),('取消',cancel)]:
            btn(f,name,func,BG,INK).pack(side='left',padx=(0,5))
        if ver:btn(f,'载入现版',lambda:(cancel(),self.memo.insert('1.0',ver['body'])),SOFT,SEA).pack(side='left')
        if self.folder:btn(f,'刷新',self.reload_settings,SOFT,SEA).pack(side='left')
        self.save_letter=btn(f,'另版发布' if self.folder and ver else '发布' if self.folder else '保留草稿，去确认',save);self.save_letter.pack(side='right')
    def material(self):
        p=self.body
        para(p,'允许哪些内容交给主模型',18,SEA,True)
        para(p,'只确定外部处理范围。是否查阅、怎样安排时间和保留什么，由三月自己决定。',14)
        line(p)
        para(p,'日常会话',15,INK,True)
        box(p,self.v['chat'],'允许 A 的 GPT 处理发给「三月」的本机私聊并回信').pack(anchor='w')
        para(p,'B 不接收日常私聊。撤回后旧信保留在访客窗口，不会重新投递。',13)
        line(p)
        para(p,'《写给三月的信》',15,INK,True)
        row=frame(p);row.pack(fill='x')
        for a in 'AB':box(row,self.v['letter'+a],'允许 '+a+' 的 GPT 处理').pack(side='left',padx=(0,25))
        para(p,'只有一份原件，可以不写。双方各自查阅，不自动送信。',13)
        line(p)
        para(p,'随附读物',15,INK,True)
        box(p,self.v['library'],'允许双方按需将随附的六篇说明和两则观察交给 GPT 处理').pack(anchor='w')
        para(p,'不包含私人文件或旧生活记录。个人区、稿件和程序仍按人隔离。',13)
        para(p,'DeepSeek 在费用页单独授权，只接受本人选择的独立问题。',13,SEA)
        f=self.footer()
        btn(f,'费用与供应  →',lambda:self.go('费用与供应')).pack(side='right')
        if self.folder:
            self.apply_rights=btn(f,'应用授权',self.apply,SOFT,SEA);self.apply_rights.pack(side='left')
            btn(f,'刷新',self.reload_settings,BG,INK).pack(side='left')
    def money(self):
        p=self.body
        para(p,'你决定开支上限',20,SEA,True)
        para(p,'三月自行安排每一轮的时间、用量和工具。两人各有起步保障，其他额度共享。',14,INK)
        row=frame(p);row.pack(fill='x',pady=10)
        label(row,'费用周期',14,INK).pack(side='left')
        for key,title in [('day','每日'),('month','每月')]:
            tk.Radiobutton(row,text=title,variable=self.v['cycle'],value=key,bg=PAPER,fg=INK,activebackground=PAPER,font=(FONT,-14)).pack(side='left',padx=10)
        label(row,'按 UTC 偏移 '+self.v['utc'].get()+' 小时结算',13).pack(side='right')
        for k,name,desc in [('GPT','GPT  ·  主模型','必填，填写本期允许的美元总额。'),('DS','DeepSeek  ·  可选咨询','留空或填 0 即关闭。正数允许双方按需发出独立问题。')]:
            row=frame(p,SOFT if k=='GPT' else BG);row.pack(fill='x',pady=5)
            inner=frame(row,row.cget('bg'));inner.pack(side='left',padx=14,pady=12)
            label(inner,name,16,INK,bold=True).pack(anchor='w')
            label(inner,desc,12).pack(anchor='w',pady=3)
            label(row,self.s[k]['currency'],14,INK,width=6).pack(side='right',padx=(0,12))
            entry(row,self.v[k+'limit'],14).pack(side='right',ipady=6)
        para(p,'每笔按完整请求和输出上限自动预留，回执到达后按用量估算。未知费用保留占用，实付以供应商账单为准。',13,pad=9)
        self.tariffs=btn(p,'查看计价依据与通道参数',self.tariff_view,SOFT,SEA)
        self.tariffs.pack(anchor='w',pady=5)
        box(p,self.v['prices_confirmed'],'我已核对计价依据，同意在上述总额和服务范围内使用').pack(anchor='w',pady=8)
        f=self.footer()
        self.apply_money=btn(f,'应用费用' if self.folder else '查看启用确认  →',self.apply if self.folder else lambda:self.go('启用确认'))
        self.apply_money.pack(side='right')
        if self.folder:btn(f,'刷新',self.reload_settings,BG,INK).pack(side='left')
    def tariff_view(self):
        p=self.body
        for child in p.winfo_children():child.destroy()
        para(p,'计价依据与通道参数',18,SEA,True)
        para(p,'沿用本地费率表，按每百万 tokens 的原币价格计算。未查询账户余额。服务价格有变化时再校正。',13)
        row=frame(p);row.pack(fill='x',pady=10)
        label(row,'账期 UTC 偏移（整小时）',13).pack(side='left');entry(row,self.v['utc'],6).pack(side='left')
        for i,(k,title) in enumerate([('currency','币种'),('price_in','输入单价'),('price_cache','缓存命中'),('price_write','缓存写入'),('price_out','输出单价'),('rpm','通道频率上限（每分钟）')]):
            row=frame(p,BG if i%2==0 else PAPER);row.pack(fill='x',pady=2)
            label(row,title,13,INK,width=29).pack(side='left',padx=7)
            for code in ['DS','GPT']:
                if k=='currency':w=label(row,('GPT' if code=='GPT' else 'DeepSeek')+' · '+self.s[code]['currency'],14,SEA,bold=True,width=17)
                else:w=entry(row,self.v[code+k],17)
                w.pack(side='right',padx=12,ipady=4)
        para(p,'单次预留按请求字节数另留 1024 单位，按最高输入单价及最大输出计。修改后请返回费用页再确认。',13,pad=9)
        self.v['prices_confirmed'].set(False)
        f=self.footer();btn(f,'返回费用与供应',lambda:self.go('费用与供应')).pack(side='right')
    def apply(self):
        try:
            values=self.read_inputs(self.selected)
            update(self.folder,values)
        except ValueError as e:self.notify(str(e));return False
        self.s=config(self.folder);self.statevars();self.go(self.selected)
        self.notify('当前页设置已保存。停派状态不变。');return True
    def review(self):
        if not self.folder:self.v['accepted'].set(False);self.v['confirm'].set('')
        p=self.body
        if self.folder:
            para(p,'已经绑定档案。此页不会建立第二份身份。',16,SEA,True);return
        v=self.v
        para(p,'离线演示 · 本地运行' if self.lab else '尚未启用 · 请自行确认是否启用',18,SEA,True)
        for k,title in [('path','档案'),('backup','备份')]:para(p,title+'    '+(v[k].get() or '尚未选择'),13)
        para(p,'A 首次从收件入口起步，B 首次从过程入口起步。两人独立到场，可等待、暂停或自约。',14,INK)
        self.review_revision=None
        if self.lab:
            para(p,'本机固定回复，不连接模型服务。',13)
        else:
            try:
                state=api_settings.snapshot()
                self.review_revision=state['revision']
                para(p,route_summary(state),13,INK,True,pad=2)
            except (OSError,ValueError):
                para(p,'本机 API 配置无法读取，请先进入「模型与 API 配置」核对。',13,RUST,True)
            para(p,'主路接收各自的心跳、本人记录与获准内容，工具只接收独立问题。请核对接收方和服务端留存规则。',13,pad=2)
        para(p,('初始信     随建档发布第 1 版' if self.letter_text else '初始信     尚未提供')+('     私聊已授权 A' if v['chat'].get() else '     私聊关闭'),14,SEA)
        para(p,'初始信处理    '+('、'.join(a for a in 'AB' if v['letter'+a].get()) or '未授权')+'    随附读物    '+('允许按需处理' if v['library'].get() else '未授权'),13)
        para(p,('每日' if v['cycle'].get()=='day' else '每月')+'上限    GPT '+(v['GPTlimit'].get().strip() or '未填')+' USD     DeepSeek '+(v['DSlimit'].get().strip() or '0')+' CNY',15,INK,True)
        para(p,'关窗后 '+(v['background'].get() or '未选择')+'。DeepSeek 额度大于零时允许双方自主咨询。',13)
        para(p,'确认只建档。还需在运行页明确继续，之后可能付费。可随时点左下角立即停派。',13,RUST)
        box(p,v['accepted'],'我确认档案位置、首次机会、资料范围、服务地址、费用和关窗选择').pack(anchor='w',pady=5)
        expected='合成验收' if self.lab else '启用正式生活'
        para(p,'输入「'+expected+'」后才能建立，离开本页可返回修改。',13)
        entry(p,v['confirm'],28).pack(anchor='w',ipady=5)
        f=self.footer()
        btn(f,'返回修改',lambda:self.go('开始'),BG,INK).pack(side='left')
        self.create=btn(f,'确认建立合成档案' if self.lab else '确认建立正式档案',self.enable);self.create.pack(side='right')
    def enable(self):
        if not self.lab:
            require(self.review_revision and self.review_revision==api_settings.snapshot()['revision'],
                    'API 配置无法读取或已更改。请核对后重新进入「启用确认」。')
        letterguard.precheck(self.letter_text)
        s=self.read_inputs()
        require(not self.letter_text or (bool(self.letter_text.strip()) and len(self.letter_text)<=6000 and len(self.letter_text.encode())<=18000),'请核对初始信长度')
        validate(s)
        self.folder=activate(self.base,self.v['path'].get(),self.v['backup'].get(),s,mode=self.mode,confirmed=self.v['confirm'].get(),body=self.letter_text,order=('B','A'))
        self.letter_text='';self.s=config(self.folder);self.statevars();self.go('运行与维护')
    def chat(self):
        p=self.body;self.hist=None
        para(p,'日常私聊只给 A。'+('离线演示使用固定回复，不连接模型服务。' if self.lab else '获准后由 A 的 GPT 处理，不交给 DeepSeek。'),14,SEA,True)
        if not self.folder:para(p,'尚未建档。这里不会替你填写内容。');return
        f=self.footer()
        self.submit=btn(f,'投递给三月',self.send);self.submit.pack(side='right')
        btn(f,'取消',lambda:self.edit.delete('1.0','end'),BG,INK).pack(side='right',padx=8)
        label(f,'多行文字 · 2000 字 / 6000 UTF-8 字节',12,MUTED).pack(side='left')
        self.edit=edits(p,4);self.edit.pack(side='bottom',fill='x',pady=7);self.edit.insert('1.0',self.chat_text)
        self.transcript=edits(p,8);self.transcript.configure(bg=PAPER)
        self.transcript.pack(fill='both',expand=True)
        for tag,kw in [('me',dict(justify='right',foreground=SEA,spacing1=16)),('them',dict(justify='left',foreground=INK,spacing1=16)),('time',dict(justify='right',font=(FONT,-12),foreground=MUTED))]:
            self.transcript.tag_configure(tag,**kw)
    def send(self):
        value=self.edit.get('1.0','end-1c')
        if not value.strip():return
        localmail.post(self.folder,'A',value)
        self.edit.delete('1.0','end');self.chat_text=''
        self.notify('已入箱。请到「运行与维护」启动演示。' if self.lab and not busy(self.folder)
                    else '已入箱。来信本身不会开启服务或强制打断。')
        self.update_ui()
    def pause(self):
        if self.folder:
            control(self.folder,'pause');self.notify('暂停已持久登记，在途原号仍会核账。');self.update_ui()
    def stop_service(self):
        control(self.folder,'stop')
        self.update_ui()
    def ops(self):
        p=self.body
        if not self.folder:para(p,'尚未启用。请先准备档案与授权，或只读找回已有档案。');return
        f=self.footer()
        self.runbtn=btn(f,'启动演示' if self.lab else '明确继续派发',self.restart);self.runbtn.pack(side='left')
        self.safe=btn(f,'安全停止',self.stop_service,WARM,RUST);self.safe.pack(side='left',padx=7)
        btn(f,'核查归档',lambda:self.notify('归档已核对' if recheck(self.folder) else '归档尚未恢复'),BG,INK).pack(side='right')
        self.info=label(p,'',14,INK,wraplength=681)
        self.info.pack(fill='x',anchor='nw',pady=3)
        self.extras=frame(p,SOFT);self.extras.pack(side='bottom',fill='x',pady=7)
        label(self.extras,'按外部服务核账',13,SEA).pack(side='left',padx=8)
        for p in ('GPT','DS'):
            btn(self.extras,'重开 '+p,lambda name=p:self.reset_channel(name),SOFT,SEA).pack(side='left')
        btn(self.extras,'核对未决',self.pending,BG,INK).pack(side='right',padx=5)
    def reset_channel(self,provider):
        if not messagebox.askyesno('核对 '+provider,'仅解除 '+provider+' 已处理的错误。费用占用不变，不会重发。仅安全停止后操作。',parent=self.root):return
        changed=reset_provider(self.folder,provider)
        self.notify(provider+(' 错误标志已解除，仍保持停派。' if changed else ' 没有需要解除的错误。'))
        self.update_ui()
    def restart(self):
        if not self.lab:
            state=api_settings.snapshot()
            prompt=route_summary(state,full=True)+'\n\n主路将接收获准的上下文。可选工具仅在已授权时接收独立问题。请核对服务地址及计价。继续派发可能产生真实费用。确认继续？'
            if not messagebox.askyesno('确认继续',prompt,parent=self.root,default='no'):return
            resume(self.folder,api_revision=state['revision'])
        else:
            resume(self.folder)
        self.notify('已登记允许派发。没有机会时保持安静。');self.update_ui()
    def pending(self):
        with closing(open_existing(self.folder/'working.db',readonly=True)) as c:
            rows=allrows(c,"select * from calls05 where hold>0 or stage in ('rejected','blocked','unknown','sent','answered') order by stamp desc")
            rows.extend(resources.return_reservations(c))
            local=allrows(c,"select * from prehold")
            local_only=allrows(c,"""select t.actor,t.reason,r.request_id from host_turn t join model_request r on r.turn=t.op and r.step=1
                join host_actor a on a.actor=t.actor and a.revision=t.revision
                where t.phase='invalid' and t.reason in ('source_withheld','transport_expired') and r.response_hash='withheld-'||r.request_id
                and not exists(select 1 from calls05 x where x.turn=t.op and x.stage<>'blocked')""")
        helpmap={'callback':'已为工具结果预留下一帧，尚未计费','sent':'在途，请等原号回执','unknown':'结果不明，禁止重发，保留占用并核原账','answered':'已收可用回答，待按原号本地提交','rejected':'服务明确拒绝，未获回答，费用待核。先查原账再重开通道','held':'仍在本地，核授权后继续','blocked':'未交出，已撤销预留'}
        details=[x['actor']+'  '+x['provider']+'  '+helpmap.get(x['stage'],x['stage'])+'\\n原号 '+x['req']+'   预留 '+str(x['hold']/1e6)+' '+x['unit']+'\\n外调号 '+x['id'] for x in rows]
        details.extend(x['actor']+' 原号 '+x['req']+' 尚未交出 / 预留 0。等待可用金额或换期，停派时仍须明确继续。' for x in local)
        details.extend(x['actor']+' 原号 '+x['request_id']+' 首帧未交出，已释放。核对输入、授权与费用后明确继续，按原资格重新组包。' for x in local_only)
        messagebox.showinfo('未决与本地受阻', '\\n\\n'.join(details) or '没有未决请求',parent=self.root)
    def recovery(self):
        p=self.body
        if creation_status(self.base)=='准备未完成':
            para(p,'准备未完成 · 尚未派发',16,RUST,True)
            para(p,str(self.base/'creating.json')+'  原始准备记录。若核验冲突，保留现场，不删除或重建。',13)
            def repair():
                if not messagebox.askyesno('确认接续','仅按已确认的原登记接续，不重新建立原件或开始派发。',parent=self.root):return
                self.folder=continue_creation(self.base,self.mode)
                self.s=config(self.folder);self.statevars();self.go('运行与维护')
            self.repair_btn=btn(p,'核对并接续原准备',repair)
            self.repair_btn.pack(anchor='w',pady=4)
        para(p,'核对原档案',17,SEA,True)
        self.where=tk.StringVar(master=self.root,value=str(self.folder or ''))
        if not self.folder and (self.base/'binding.json').exists():self.where.set(rd(self.base/'binding.json')['path'])
        entry(p,self.where,68).pack(fill='x',ipady=6,pady=6)
        def pick():
            path=filedialog.askdirectory(parent=self.root)
            if path:self.where.set(path)
        def restorepoint():
            snap=filedialog.askdirectory(parent=self.root,title='选择包含 snapshot.json 的备份')
            if not snap:return
            dest=Path(snap).parent/('只读恢复-'+uuid.uuid4().hex[:7])
            result=restore(Path(snap),dest)
            self.where.set(str(dest))
            self.details.configure(text='已恢复到独立目录，未接管。\n'+str(dest)+'\n档案号 '+result['uid']+'    确认点 '+str(result['epoch']))
            if self.folder:
                compare(self.folder,dest)
                self.notify('原件与恢复点一致。继续使用原档。')
        def find_old():
            self.folder=reconnect(self.base,Path(self.where.get()))
            self.s=config(self.folder);self.statevars();self.go('运行与维护')
        def check_old():
            v=inspect(Path(self.where.get()))
            self.details.configure(text='档案号 '+v['uid']+'\n确认点 '+str(v['epoch'])+'     未决 '+str(v['pending'])+'\n备份目录 '+v['backup'])
        row=frame(p);row.pack(fill='x')
        for title,action in [('浏览目录',pick),('只读检查',check_old),('确认找回原档',find_old)]:
            btn(row,title,action,SOFT,SEA).pack(side='left',padx=(0,8))
        self.details=para(p,'指针丢失时，先核对原位置及档案号。找回不会启动派发。',14,INK,pad=15)
        line(p)
        para(p,'备份与恢复',17,SEA,True)
        para(p,'先安全停止，等待进程退出。备份包含个人内容、授权、账本和未决清单。请妥善保护目录。恢复始终放入独立副本，旧快照不可替代后来发生的经历。')
        def make():
            require(self.folder is not None,'请先找回档案')
            z=snapshot(self.folder);self.details.configure(text='已保存一致备份\n'+str(z))
        row=frame(p);row.pack(fill='x',pady=12)
        self.backup_btn=btn(row,'创建一致备份',make);self.backup_btn.pack(side='left')
        btn(row,'恢复到独立目录',restorepoint,BG,INK).pack(side='left',padx=9)
        def lost():
            snap=filedialog.askdirectory(parent=self.root,title='选择最后确认的原始快照')
            if not snap:return
            if not messagebox.askyesno('确认找回','仅当原目录丢失、未再写入且最新检查点吻合时，恢复到原址并保持停派。'):return
            self.folder=recover_latest(self.base,Path(snap));self.s=config(self.folder);self.statevars();self.go('运行与维护')
        btn(row,'原目录丢失时找回',lost,SOFT,SEA).pack(side='left')
    def update_ui(self):
        mode='离线演示 · 禁网' if self.lab else '正式档案' if self.folder else '本机准备'
        if self.folder:
            v=panel(self.folder)
            status='停止中' if v['stopped'] and v['active'] else '已停止' if v['stopped'] else '已停派' if v['paused'] else '运行中' if v['active'] else '未运行'
        else:status=creation_status(self.base)
        self.tag.configure(text=mode+'   /   '+status,bg=SOFT if self.lab or not self.folder else WARM)
        self.brand.configure(text='离线演示 · 不付费' if self.lab else '正式运行可能计费' if self.folder else '尚未建立正式身份')
        self.stopbtn.configure(state='normal' if self.folder else 'disabled')
        if not self.folder:return
        if self.api_page is not None:
            blocked=bool(v['active'] or not v['stopped'])
            if self.api_page.blocked!=blocked:self.api_page.set_blocked(blocked)
        if self.selected=='三月':
            messages=localmail.chat(self.folder,'A',with_status=True)
            if messages!=self.hist:
                if messages and messages[-1]['delivered'] and self.message.cget('text').startswith('已入箱。'):
                    self.notify('')
                w=self.transcript
                scroll=w.yview()
                follow=not self.hist or not scroll or scroll[1]>.985 or len(messages)>len(self.hist)
                self.hist=messages
                w.configure(state='normal');w.delete('1.0','end')
                if not messages:w.insert('end','这里尚无私聊。\n未获新信提醒时，入箱不会自动产生下一次机会。')
                for x in messages:
                    w.insert('end',x['text']+'\n','me');w.insert('end',human(x['at'])+'   '+x['progress']+'\n','time')
                    if x['reply']:w.insert('end','三月    '+x['reply']+'\n','them')
                w.configure(state='disabled')
                if follow:w.see('end')
                else:w.yview_moveto(scroll[0])
        if self.selected=='运行与维护':
            self.runbtn.configure(state='disabled' if v['active'] and v['stopped'] else 'normal')
            if self.lab:
                running=v['active'] and not v['paused'] and not v['stopped']
                self.runbtn.configure(text='演示运行中' if running else '启动演示',
                                      state='disabled' if running or (v['stopped'] and v['active']) else 'normal')
            ar=v['archive'];txt=['档案   '+v['id']+'    /    '+status,'']
            for row in v['people']:
                st={'first':'首次机会','at':'已约','pause':'个人暂停','wait':'等待'}[row['mode']]
                txt.extend([row['actor']+'    '+st+'   主钟 '+human(row['due'])+'   其他时点 '+human(row.get('next'))+'   '+(row['reason'] or ''),'最近确认    '+str(row['last'] or '尚无')+'    首次 '+human(row['first'])+'   '+row['steps']])
            txt.append('')
            for k,us in v['usage'].items():
                x=us[0]
                txt.append(k+'  '+x['unit']+'  '+str(x['period'])+'   估算 %.6f   占用 %.6f   上限 %.4f'%(x['estimate']/1e6,x['hold']/1e6,x['limit']/1e6))
                txt.append('本期剩余 %.6f   共享可用 %.6f   %s'%(x['remaining']/1e6,x['shared']/1e6,x['unit']) if x['enabled'] else '本通道未开放')
            txt+=['实付 '+('0（本地模拟计量）' if self.lab else '未知，按服务账单核实'),'',f"归档进度    {ar['through']} / {ar['latest']}       待转 {ar['pending']} / 256       缺口 {ar['dropped']}",
            '归档最近记录   '+(v['archive_log'][0]['issue'] if v['archive_log'] else '正常'),'未决 '+str(len(v['pending']))+'    '+('、'.join(x['provider']+' '+x['reason'] for x in v['circuits']) or '未检测到通道停发')]
            self.info.configure(text='\n'.join(txt))
    def every(self):
        try:self.update_ui()
        except (OSError,sqlite3.Error,ValueError,Denied,Conflict):
            self.tag.configure(text='档案暂不可用',bg=WARM)
            self.notify('档案当前不可用，请检查原位置或只读找回。')
        finally:self._refresh_job=self.root.after(550,self.every)
    def leave(self):
        if self.folder and not config(self.folder)['background'] and not readlife_from(self.folder)['stopped']:
            control(self.folder,'stop' if self.lab else 'pause')
        if self.api_page is not None:self.api_page.close()
        if self._refresh_job is not None:
            self.root.after_cancel(self._refresh_job)
            self._refresh_job=None
        self.root.destroy()
def gui(sandbox=None):
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    root=tk.Tk()
    def problem(kind,exc,tb):
        messagebox.showerror('操作未完成',str(exc) if kind in (ValueError,Denied,Conflict) else '请核实路径与服务状态。'+kind.__name__,parent=root)
    root.report_callback_exception=problem
    Home(root,sandbox)
    root.mainloop()
def prepare_demo():
    from release import demo_home
    base=demo_home()
    reg=registry(base)
    if creation_status(reg)=='尚未启用':
        settings=defaults(True)
        settings['background']=False
        settings['GPT']['rpm']=600
        settings['tools']=[]
        settings['DS']['limit']=0
        activate(reg,base/'profile',base/'backups',settings,mode='synthetic',confirmed='合成验收')
    return base

def main(argv):
    if argv==['--live']:
        gui()
    elif argv in ([],['--demo']):
        gui(prepare_demo())
    else:
        raise SystemExit('Usage: python app/window.py [--demo | --live]')

if __name__=='__main__':
    main(sys.argv[1:])
