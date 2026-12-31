"""Tk controls for per-user model routes. The demo never creates this page."""
from queue import Empty, SimpleQueue
from threading import Thread
import tkinter as tk
from tkinter import messagebox, ttk
from urllib.parse import urlsplit

import api_client
import api_settings


PAGE = '模型与 API 配置'
PROVIDERS = {'GPT': 'GPT 主路', 'DS': 'DeepSeek 工具'}
SOURCES = {'saved': '本机加密保存', 'environment': '环境变量', 'none': '未配置'}


def source_summary():
    try:
        state = api_settings.snapshot()
    except (ValueError, OSError):
        return 'API 配置无法读取，请进入配置页核对。'
    return '       '.join(f'{p}   {SOURCES[state[p]["source"]]}' for p in PROVIDERS)


def route_summary(state, *, full=False):
    """Show the destination, including port, before granting external access."""
    lines = []
    for code, name in PROVIDERS.items():
        data = state[code]
        address = data['base'] if full else urlsplit(data['base']).netloc
        model = data['model']
        if not full and len(model) > 35:
            model = model[:32] + '…'
        lines.append(f'{name}    {model}    ·    {address}')
    return '\n'.join(lines)


def _probe(outbox, provider, payload):
    # Never access Tk from the worker. Never put an exception (or a key) in the queue.
    try:
        result = api_client.probe(provider, **payload)
        outbox.put((True, result['message'], result['models']))
    except ValueError as exc:
        outbox.put((False, str(exc), []))
    except Exception:
        outbox.put((False, '测试未完成。请核对地址、网络和凭据。', []))
    finally:
        payload.clear()


class ApiPage:
    def __init__(self, home, ui):
        if home.lab:
            raise ValueError('离线演示不连接外部服务。')
        self.home, self.ui = home, ui
        self.active = True
        self.blocked = False
        self.forms = {}
        self.tabs = {}
        self.provider = None
        self.reset = None
        self.container = ui.frame(home.body)
        self.container.pack(fill='both', expand=True)
        self.container.bind('<Destroy>', self._destroyed, add='+')
        self._load()

    def _destroyed(self, event):
        if event.widget is self.container:
            self.close()

    def close(self):
        if self.active:
            self.active = False
            for form in self.forms.values():
                form.dispose()

    def _load(self):
        ui, parent = self.ui, self.container
        bar = ui.frame(parent)
        bar.pack(fill='x')
        self.reload = ui.btn(bar, '重新载入', self._reload, ui.BG, ui.INK)
        self.reload.pack(side='right')
        try:
            self.state = api_settings.snapshot()
        except (ValueError, OSError):
            ui.para(parent, '本机 API 配置无法读取', 18, ui.RUST, True)
            ui.para(parent, '可先重新载入。如确认配置已损坏，请安全停止后台，再重置两条通道的地址、模型和本机密钥。生活档案与环境变量不受影响。')
            self.reset = ui.btn(parent, '重置损坏的配置', self._reset, ui.WARM, ui.RUST)
            self.reset.pack(anchor='w', pady=10)
            return
        for code, name in PROVIDERS.items():
            button = ui.btn(bar, name, lambda p=code: self.select(p))
            button.pack(side='left', padx=(0, 5))
            self.tabs[code] = button
        self.availability = ui.label(parent, '', 13, ui.MUTED, wraplength=630)
        self.availability.pack(fill='x', pady=(8, 5))
        self.set_blocked(self.blocked)
        for code in PROVIDERS:
            self.forms[code] = ProviderForm(self, code)
        self.select('GPT')

    def select(self, code):
        for p, tab in self.tabs.items():
            if p == code:
                tab.configure(bg=self.ui.SEA, fg=self.ui.PAPER)
                self.forms[p].frame.pack(fill='both', expand=True)
            else:
                tab.configure(bg=self.ui.SOFT, fg=self.ui.SEA)
                self.forms[p].frame.pack_forget()
        self.provider = code

    def set_blocked(self, blocked):
        self.blocked = blocked
        if self.reset is not None:
            self.reset.configure(state='disabled' if blocked else 'normal')
            return
        self.availability.configure(
            text=('请先到「运行与维护」安全停止后台，等待退出后再保存。' if blocked
                  else '每条通道单独保存。测试仅请求模型列表，保存不会发起请求或启动后台。'),
            fg=self.ui.RUST if blocked else self.ui.MUTED)
        for form in self.forms.values():
            form.controls()

    def _reload(self):
        if self.dirty() and not messagebox.askyesno(
                '重新载入', '放弃两条通道尚未保存的修改并重新载入？', parent=self.home.root):
            return
        self.home.go(PAGE, force=True)

    def dirty(self):
        return any(form.changed() for form in self.forms.values())

    def _reset(self):
        if self.blocked:
            return
        if not messagebox.askyesno(
                '重置 API 配置', '重置后将清除两条通道的本机密钥和自定义设置。已设置的环境变量仍然有效。确认重置？',
                parent=self.home.root, default='no'):
            return
        try:
            api_client.reset()
        except ValueError as exc:
            self.home.notify(str(exc))
            return
        except Exception:
            self.home.notify('无法重置，请检查本地目录和后台状态。')
            return
        self.home.go(PAGE, force=True)
        self.home.notify('已重置本机 API 配置。')


class ProviderForm:
    def __init__(self, page, provider):
        self.page, self.provider = page, provider
        ui = page.ui
        current = page.state[provider]
        self.factory = api_settings.default(provider)
        self.testing = False
        self._job = None
        self._previous_base = current['base']
        self.frame = panel = ui.frame(page.container)
        self._base = tk.StringVar(panel, current['base'])
        self._model = tk.StringVar(panel, current['model'])
        self._clear = tk.BooleanVar(panel, False)
        self._url_changed = False

        header = ui.frame(panel, ui.SOFT)
        header.pack(fill='x', pady=(2, 12))
        title = '主模型  ·  处理获准的个人上下文' if provider == 'GPT' else '可选工具  ·  只接收独立问题'
        ui.label(header, title, 15, ui.SEA, bold=True).pack(side='left', padx=12, pady=10)
        self.source = ui.label(header, '', 13, ui.SEA)
        self.source.pack(side='right', padx=12)
        self._source_label()

        fields = ui.frame(panel)
        fields.pack(fill='x')
        fields.columnconfigure(1, weight=1)
        for i, text in enumerate(('Base URL', 'API Key', '模型名称')):
            ui.label(fields, text, 14, ui.INK, bold=True).grid(
                row=i*2, column=0, sticky='w', padx=(0, 15))
        self.base = ui.entry(fields, self._base, 30)
        self.base.grid(row=0, column=1, sticky='ew', ipady=7)
        endpoint = '/responses' if provider == 'GPT' else '/chat/completions'
        ui.label(fields, f'使用 HTTPS 地址。请求时自动附加 {endpoint}。', 13, ui.MUTED).grid(
            row=1, column=1, sticky='w', pady=(4, 14))

        self.key = ui.entry(fields, None, 30)
        self.key.configure(show='●', exportselection=False)
        self.key.grid(row=2, column=1, sticky='ew', ipady=7)
        options = ui.frame(fields)
        options.grid(row=3, column=1, sticky='ew', pady=(4, 14))
        self.clear = ui.box(options, self._clear, '清除本机密钥')
        self.clear.configure(command=self._toggle_clear, font=(ui.FONT, -13))
        self.clear.pack(side='right')
        self.hint = ui.label(options, '', 13, ui.MUTED, wraplength=333)
        self.hint.pack(side='left')

        self.model = ttk.Combobox(fields, textvariable=self._model, width=25,
                                  font=(ui.FONT, -15), exportselection=False)
        self.model.grid(row=4, column=1, sticky='ew', ipady=5)
        self.model.bind('<<ComboboxSelected>>', lambda _: self._tell('请选择与模型匹配的计价参数，保存后才会生效。'))
        ui.label(fields, '可手动输入，或测试后从下拉列表选择。', 13, ui.MUTED).grid(
            row=5, column=1, sticky='w', pady=(4, 8))
        self._choices([])

        footer = ui.frame(panel)
        footer.pack(side='bottom', fill='x', pady=(7, 0))
        self.defaults = ui.btn(footer, '恢复默认地址与模型', self._defaults, ui.BG, ui.INK)
        self.defaults.pack(side='left')
        self.save = ui.btn(footer, '保存此通道', self._save)
        self.save.pack(side='right')
        self.test = ui.btn(footer, '测试连接', self._test, ui.SOFT, ui.SEA)
        self.test.pack(side='right', padx=8)
        self.status = ui.label(panel, '', 14, ui.SEA, wraplength=622)
        self.status.pack(fill='x', pady=(9, 0))
        self._refresh_hint()
        self._trace = self._base.trace_add('write', self._base_changed)
        self.controls()

    @property
    def current(self):
        return self.page.state[self.provider]

    def changed(self):
        return bool(self.key.get() or self._clear.get()
                    or self._base.get() != self.current['base']
                    or self._model.get() != self.current['model'])

    def _source_label(self):
        self.source.configure(text='当前密钥    ' + SOURCES[self.current['source']])

    def _refresh_hint(self):
        if self._clear.get():
            tip = '保存时删除本机密钥。原厂地址可回退到环境变量。'
        elif self._url_changed:
            tip = '地址已改。请为新地址单独填写密钥。'
        elif self.current['source'] == 'none':
            tip = '保存时由当前 Windows 账户加密，仅存本机。'
        else:
            tip = '留空保留原凭据，新密钥由 Windows 加密保存。'
        self.hint.configure(text=tip)

    def _choices(self, names):
        values = list(names)
        if not names and not self._url_changed:
            values.append(self.current['model'])
        if not names and self._base.get() == self.factory['base']:
            values.append(self.factory['model'])
        self.model.configure(values=list(dict.fromkeys(values)))

    def _tell(self, message, error=False):
        self.status.configure(text=message, fg=self.page.ui.RUST if error else self.page.ui.SEA)

    def _toggle_clear(self):
        if self._clear.get():
            self.key.delete(0, 'end')
        self.controls()
        self._refresh_hint()
        self._tell('')

    def _base_changed(self, *_):
        base = self._base.get()
        if base == self._previous_base:
            return
        self._previous_base = base
        had_key = bool(self.key.get())
        if had_key:
            self.key.delete(0, 'end')
        try:
            self._url_changed = api_settings.normalize_base(base) != self.current['base']
        except ValueError:
            self._url_changed = True
        self._choices([])
        self._refresh_hint()
        if had_key:
            self._tell('地址已改，已清空未保存的密钥。请核对接收方后重新输入。', True)
        elif self._url_changed:
            self._tell('只使用你信任的地址。此通道获准的内容会发送到该服务。', True)
        else:
            self._tell('')

    def controls(self):
        idle = not self.testing
        normal = 'normal' if idle else 'disabled'
        self.test.configure(state=normal, text='测试中…' if self.testing else '测试连接')
        self.base.configure(state=normal)
        self.model.configure(state=normal)
        self.key.configure(state=normal if not self._clear.get() else 'disabled')
        self.clear.configure(state=normal if self.current['source'] == 'saved' else 'disabled')
        self.defaults.configure(state=normal)
        self.save.configure(state='disabled' if self.page.blocked or self.testing else 'normal')

    def _defaults(self):
        self._base.set(self.factory['base'])
        self._model.set(self.factory['model'])
        self._tell('已填入默认地址和模型。保存后才会生效。')

    def _request(self, *, testing):
        base = api_settings.normalize_base(self._base.get())
        model = self._model.get().strip()
        if model or not testing:
            model = api_settings.validate_model(model)
        key = self.key.get()
        clear = self._clear.get()
        if base != self.current['base'] and self.current['source'] == 'saved' and not (key or clear):
            raise ValueError('更换地址需重新输入密钥，或勾选「清除本机密钥」。')
        if testing and not key and base != self.factory['base'] and (
                clear or base != self.current['base'] or self.current['source'] == 'none'):
            raise ValueError('请填写该地址的密钥后再测试。')
        if testing and not key and self.current['source'] == 'none' and base == self.current['base']:
            raise ValueError('请先填写此通道的密钥。')
        return dict(base=base, model=model, key=key, clear=clear,
                    revision=self.page.state['revision'])

    def _save(self):
        if self.testing or self.page.blocked:
            return
        try:
            values = self._request(testing=False)
            warnings = []
            if values['base'] != self.factory['base']:
                warnings.append('自定义地址会接收此通道的密钥及获准内容。请确认你信任该服务。')
            if values['clear']:
                warnings.append('将删除已保存在本机的密钥。原厂地址可回退到对应的环境变量。')
            elif values['key'] and self.current['source'] == 'saved':
                warnings.append('将替换已保存在本机的密钥。')
            if warnings:
                prompt = '\n\n'.join([PROVIDERS[self.provider], values['base'], *warnings, '确认保存？'])
                if not messagebox.askyesno('确认保存此通道', prompt, parent=self.page.home.root, default='no'):
                    return
            self.page.state = api_client.save(self.provider, **values)
        except ValueError as exc:
            self._tell(str(exc), True)
            return
        except Exception:
            self._tell('保存失败，请核对本机配置目录和后台状态。', True)
            return
        self.key.configure(state='normal')
        self.key.delete(0, 'end')
        self._clear.set(False)
        self._base.set(self.current['base'])
        self._model.set(self.current['model'])
        self._url_changed = False
        self._source_label()
        self._refresh_hint()
        self.controls()
        self._tell('此通道已保存。请在「费用与供应」核对模型价格，再继续派发。')

    def _test(self):
        if self.testing:
            return
        try:
            request = self._request(testing=True)
        except ValueError as exc:
            self._tell(str(exc), True)
            return
        address = request['base']
        warning = '将向此地址发送密钥，仅获取模型列表，不发送对话或档案。'
        if address != self.factory['base']:
            warning += '\n这是自定义服务，请先核对接收方。'
        if not messagebox.askyesno(
                '测试连接', f'{PROVIDERS[self.provider]}\n{address}/models\n\n{warning}\n\n继续测试？',
                parent=self.page.home.root, default='no'):
            return
        self.testing = True
        self.controls()
        self._tell('正在获取模型列表…')
        results = SimpleQueue()
        revision = request['revision']
        try:
            Thread(target=_probe, args=(results, self.provider, request), daemon=True).start()
        except RuntimeError:
            request.clear()
            self.testing = False
            self.controls()
            self._tell('无法启动连接测试，请稍后再试。', True)
            return
        self._poll(results, revision)

    def _poll(self, results, revision):
        self._job = None
        if not self.page.active:
            return
        try:
            ok, message, models = results.get_nowait()
        except Empty:
            self._job = self.frame.after(80, self._poll, results, revision)
            return
        self.testing = False
        self.controls()
        if revision != self.page.state['revision']:
            self._tell('测试期间配置发生了变化。请重新测试。', True)
            return
        if ok:
            self._choices(models)
        self._tell(message, not ok)

    def dispose(self):
        if self._job is not None:
            self.frame.after_cancel(self._job)
            self._job = None
        self._base.trace_remove('write', self._trace)
        if self.key.winfo_exists():
            self.key.configure(state='normal')
            self.key.delete(0, 'end')
