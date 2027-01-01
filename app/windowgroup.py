"""Window group for one local profile. Sibling windows have separate drafts and navigation."""
import tkinter as tk


class Windows:
    def __init__(self,master,sandbox=None,*,owned=False):
        self.master=master
        self.sandbox=sandbox
        self.owned=owned
        self.items=[]

    def open(self,thread=None):
        from window import Home
        top=tk.Toplevel(self.master)
        top.withdraw()
        try:
            win=Home(top,self.sandbox,windows=self,thread=thread)
            if len(self.items)>1:
                parent=self.items[-2].root
                width=min(parent.winfo_width(),top.winfo_screenwidth()-52)
                height=min(parent.winfo_height(),top.winfo_screenheight()-100)
                x=max(0,min(parent.winfo_rootx()+40,top.winfo_screenwidth()-width-12))
                y=max(0,min(parent.winfo_rooty()+8,top.winfo_screenheight()-height-75))
                if width>=650 and height>=540:top.geometry(f'{width}x{height}+{x}+{y}')
            top.deiconify()
            top.lift()
            return win
        except Exception:
            top.destroy()
            raise

    def close(self,win):
        from desk import config,readlife_from,control
        if win not in self.items:return
        last=len(self.items)==1
        if last and win.folder and not config(win.folder)['background'] and not readlife_from(win.folder)['stopped']:
            control(win.folder,'stop' if win.lab else 'pause')
        win.release_ui()
        self.items.remove(win)
        if self.owned or win.root is not self.master:
            win.root.destroy()
        elif not last:
            win.root.withdraw()
            for child in win.root.winfo_children():
                if not isinstance(child,tk.Toplevel):child.destroy()
        if last:self.master.destroy()
