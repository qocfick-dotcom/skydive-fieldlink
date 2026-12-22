"""Foreground monitor for the dedicated mobile conversation."""
import sys,asyncio,threading,queue,datetime,time,ctypes,traceback
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from common import keyhash,ensure,HOME,ms,code,state,os
from relay import projects,Relay,lock,Halt
import tkinter as tk
from tkinter import ttk,messagebox

INK='#172d3b';GREEN='#007767';MUTED='#50667a';PALE='#eef3f6';RED='#a43834'
FONT='Microsoft YaHei UI'
class Panel:
    def __init__(self,win):
        self.win=win
        self.bus=queue.Queue()
        self.loop=None;self.app=None;self.running=False;self.exit=False
        self.expiry=0;self.start=0;self.last='';self.paused=False;self.sid=''
        self.paths=projects()
        if not self.paths:raise Halt('没有可用的项目目录')
        self.loading=False;self.entries=[];self.has_more=False
        win.title('Skydive R10 10.0.0  ·  项目开发模式  ·  QQ 与 Codex')
        win.configure(bg=PALE)
        height=min(780,win.winfo_screenheight()-100)
        win.geometry('820x'+str(max(520,height)))
        win.minsize(700,530)
        win.protocol('WM_DELETE_WINDOW',self.close)
        def frame(bg=PALE,**opts):
            f=tk.Frame(win,bg=bg,**opts);f.pack(fill='x');return f
        def label(p,t,fg=INK,size=10,bold=False,**opts):
            return tk.Label(p,text=t,bg=p['bg'],fg=fg,font=(FONT,size,'bold' if bold else 'normal'),**opts)
        header=frame(INK,padx=20,pady=15)
        label(header,'Skydive', 'white',16,True).pack(side='left')
        label(header,'  R10 10.0.0', '#68dfc3',16,True).pack(side='left')
        label(header,'    项目开发模式', '#c1e7dc',10,True).pack(side='left')
        self.badge=label(header,'●  未连接','#d4e1e7',11,True)
        self.badge.pack(side='right')
        bar=frame(padx=19,pady=12)
        label(bar,'当前项目',MUTED).pack(side='left',padx=(0,9))
        self.pick=ttk.Combobox(bar,values=[p.name for p in self.paths],state='readonly',width=21,font=(FONT,10))
        self.pick.current(0);self.pick.pack(side='left',ipady=3)
        self.pick.bind('<<ComboboxSelected>>',self.changed)
        def button(p,t,fn,c=GREEN):
            return tk.Button(p,text=t,command=fn,bg=c,fg='white',activebackground='#325265',activeforeground='white',font=(FONT,10,'bold'),padx=13,pady=5,bd=0,relief='flat',cursor='hand2')
        self.toggle=button(bar,'开启接收',self.toggle_run)
        self.toggle.pack(side='right')
        self.newbtn=button(bar,'新对话',self.new,MUTED)
        self.newbtn.pack(side='right',padx=8)
        self.path=label(win,str(self.paths[0]),MUTED,9,anchor='w')
        self.path.pack(fill='x',padx=19,pady=(0,10))
        auth=frame('#fff4db',padx=17,pady=7)
        self.grantbtn=button(auth,'授权本班',self.grant,'#925415')
        self.grantbtn.pack(side='right',padx=(10,0))
        self.notice=label(auth,'绑定 QQ 私聊，最长 8 小时。文字使用项目工作区与已启用的工程工具，可回传文件。HMI 截图需本机只读适配器。语音和附件分析只读，设备操作按目标核验，保留人工接管。',INK,9,justify='left',wraplength=520)
        self.notice.pack(side='left',fill='x',expand=True)
        pickrow=frame(padx=19,pady=7)
        label(pickrow,'已有对话',MUTED).pack(side='left',padx=(0,9))
        self.enter=button(pickrow,'进入',lambda:self.browse('select'))
        self.enter.pack(side='right')
        self.more=button(pickrow,'更多',lambda:self.browse('more'),MUTED)
        self.more.pack(side='right',padx=(6,8))
        self.refresh=button(pickrow,'刷新',lambda:self.browse('list'),MUTED)
        self.refresh.pack(side='right',padx=(8,0))
        self.catalog=ttk.Combobox(pickrow,state='readonly',font=(FONT,10),width=22)
        self.catalog.pack(side='left',fill='x',expand=True,ipady=3)
        self.catalog.set('接收开启后点击「刷新」')
        info=frame('white',padx=20,pady=10)
        self.stage=label(info,'等待开启',GREEN,11,True,anchor='w')
        self.stage.pack(side='left')
        self.timer=label(info,'R10   /   统一入口',MUTED,9)
        self.timer.pack(side='right')
        row=frame(padx=19,pady=8)
        label(row,'执行记录',INK,11,True).pack(side='left')
        self.thread=label(row,'专用 Codex 会话',MUTED,9)
        self.thread.pack(side='right')
        footer=tk.Frame(win,bg=PALE,padx=19,pady=12);footer.pack(side='bottom',fill='x')
        self.hint=label(footer,'手机指令    对话列表   ·   进入对话 1   ·   进度   ·   详情   ·   停止',MUTED,9)
        self.hint.pack(side='left')
        self.action=button(footer,'停止任务',self.stop,RED)
        self.action.pack(side='right')
        box=tk.Frame(win,bg='white',padx=15,pady=9);box.pack(fill='both',expand=True,padx=19)
        scroll=ttk.Scrollbar(box);scroll.pack(side='right',fill='y')
        self.text=tk.Text(box,bg='white',fg=INK,bd=0,wrap='word',font=(FONT,11),spacing2=3,spacing3=3,relief='flat',state='disabled',yscrollcommand=scroll.set)
        self.text.pack(fill='both',expand=True)
        scroll.configure(command=self.text.yview)
        for k,c in [('warn',RED),('answer',GREEN),('user','#275dad'),('log',MUTED)]:
            self.text.tag_configure(k,foreground=c,font=(FONT,10,'bold'),spacing1=8)
        self.add('log','QQ 发送「帮助」查看功能，发送「确认测试」演练专项确认。支持文字、语音条和附件。')
        self.add('log','仅接收本人消息，单次 8 小时，最多 240 个任务。关面板时可保留中枢。停止中枢将撤销本班授权。')
        self.poll()
    def changed(self,*args):
        self.clear_choices()
        self.path.configure(text=str(self.paths[self.pick.current()]))
        self.thread.configure(text='专用 Codex 会话')
        self.text.configure(state='normal');self.text.delete('1.0','end');self.text.configure(state='disabled')
        self.add('log','已选择 '+self.paths[self.pick.current()].name)
    def clear_choices(self):
        self.loading=False;self.entries=[];self.has_more=False
        self.catalog.configure(values=())
        self.catalog.set('点击「刷新」获取本项目对话')
    def browse(self,action):
        a=self.app
        if not a or a.job or a.paused or self.loading:return
        sid=None
        if action=='select':
            i=self.catalog.current()
            if not 0<=i<len(self.entries):return
            sid=self.entries[i]['id']
            if not messagebox.askyesno('继续已有对话',self.catalog.get()+'\n\n后续 QQ 消息将接续此对话。若有其他客户端持有写入锁，将从最后一轮已完成的内容创建手机分支。'):return
        elif action=='list':self.clear_choices()
        self.loading=True
        a.command(action,sid)
    def add(self,k,s):
        names={'user':'手机 QQ','answer':'Codex 答复','progress':'Codex 进度','warn':'需要核实','tool':'工具','ack':'QQ 回执','log':'系统'}
        at_end=self.text.yview()[1]>.98
        self.text.configure(state='normal')
        self.text.insert('end',time.strftime('%H:%M:%S')+'    '+names.get(k,'系统')+'\n',k if k in ('warn','user','answer') else 'log')
        self.text.insert('end',s+'\n')
        if int(self.text.index('end-1c').split('.')[0])>4000:self.text.delete('1.0','500.0')
        self.text.configure(state='disabled')
        if at_end:self.text.see('end')
    def toggle_run(self):
        if self.running:
            if self.app and self.app.job and not messagebox.askyesno('停止接收','当前任务会被中断。确认停止接收？'):return
            self.shutdown();return
        root=self.paths[self.pick.current()]
        self.running=True;self.expiry=0
        self.clear_choices()
        self.thread.configure(text='专用 Codex 会话')
        self.pick.configure(state='disabled');self.toggle.configure(text='连接中',state='disabled',bg=MUTED)
        self.stage.configure(text='准备连接')
        threading.Thread(target=self.background,args=(root,),daemon=False).start()
    def background(self,root):
        from skydive_host import Peer
        self.app=Peer(root,self.bus)
        try:self.app.run()
        except (EOFError,BrokenPipeError):pass
        except Exception as e:self.bus.put(('warn',str(e) if isinstance(e,Halt) else '中枢连接中断 · '+code(e)))
        finally:
            self.app=None;self.bus.put(('closed',''))
    def new(self):
        a=self.app
        if not a or a.job or a.paused:return
        if messagebox.askyesno('新对话','停止沿用当前上下文？已保存的 Codex 历史会保留。'):
            a.command('reset')
    def grant(self):
        a=self.app
        if not a or not self.expiry or a.authorized or a.job or a.paused:return
        if self.paths[self.pick.current()]!=a.root:return
        self.grantbtn.configure(state='disabled')
        a.command('grant')
    def stop(self):
        a=self.app
        if not a:return
        if a.paused and not a.job:
            if messagebox.askyesno('核实结果','已在电脑核实上次结果？确认后恢复接收并使用新对话，不会重发旧任务。'):
                a.command('resume')
        elif a.job:a.command('cancel')
    def shutdown(self):
        if self.app:self.app.command('stop')
        self.toggle.configure(text='正在停止',state='disabled')
    def close(self):
        if not self.running:self.win.destroy();return
        if not self.app or not self.expiry:return
        choice=messagebox.askyesnocancel('关闭面板','仅关闭面板，保留 Skydive 和本班授权？\n\n是   保持后台运行，可重新打开面板\n否   停止中枢，结束本班并中断任务\n取消   返回面板')
        if choice is None:return
        self.exit=True
        if choice:self.app.command('detach')
        else:self.shutdown()
    def poll(self):
        while not self.bus.empty():
            k,s=self.bus.get_nowait()
            if k=='online':
                self.expiry=int(s)
                self.badge.configure(text='●  中枢在线',fg='#68dfc3')
                self.toggle.configure(text='停止中枢',state='normal',bg=RED)
                self.add('log','现场中枢已连接 · '+self.paths[self.pick.current()].name+' · 至 '+datetime.datetime.fromtimestamp(self.expiry/1000).strftime('%H:%M'))
            elif k=='link':
                self.badge.configure(text='●  中枢在线   QQ 已连接' if s else '●  中枢在线   QQ 离线',fg='#68dfc3' if s else '#ffd081')
            elif k=='closed':
                self.running=False;self.expiry=0
                self.badge.configure(text='●  未连接',fg='#d4e1e7')
                self.toggle.configure(text='开启接收',bg=GREEN,state='normal')
                self.pick.configure(state='readonly');self.stage.configure(text='已停止接收')
                self.add('log','已停止接收')
                if self.exit:self.win.destroy();return
            elif k=='stage':self.stage.configure(text=s[:32])
            elif k=='choices':
                self.entries,self.has_more=s
                rows=[f"{i}. {t['time']}  {t['title'][:32]}  · {t['id'][-6:]}" for i,t in enumerate(self.entries,1)]
                self.catalog.configure(values=rows)
                self.catalog.set('请选择要继续的对话，共 '+str(len(rows))+' 条' if rows else '暂无可用对话')
            elif k=='chooser_done':self.loading=False
            elif k=='session':
                title=(self.app.title if self.app else '') or 'Codex'
                self.thread.configure(text=title[:27]+'  ·  '+s[-6:] if s else '专用 Codex 会话')
            else:self.add(k,s)
        a=self.app
        busy=bool(a and a.job);paused=bool(a and a.paused)
        granted=bool(a and a.authorized)
        self.grantbtn.configure(text='本班已授权' if granted else '授权本班',state='normal' if a and self.expiry and not granted and not paused and not busy and not a.ending else 'disabled')
        self.action.configure(text='已核实，恢复' if paused and not busy else '停止任务',state='normal' if busy or paused else 'disabled')
        ready=bool(self.expiry and not busy and not paused and not self.loading and a and not a.ending and not a.changing)
        self.newbtn.configure(state='normal' if ready else 'disabled')
        self.refresh.configure(text='读取中' if self.loading else '刷新',state='normal' if ready else 'disabled')
        self.more.configure(state='normal' if ready and self.has_more else 'disabled')
        self.enter.configure(state='normal' if ready and self.catalog.current()>=0 else 'disabled')
        caption='Skydive R10   /   共享现场服务'
        if self.expiry and a:
            caption=('用时 '+str(int(time.monotonic()-a.started))+' 秒    ' if busy else '')+'剩余 '+str(a.limit-a.count)+' 条    至 '+datetime.datetime.fromtimestamp(self.expiry/1000).strftime('%H:%M')
        self.timer.configure(text=caption)
        self.win.after(180,self.poll)
def main():
    ctypes.windll.user32.SetProcessDPIAware()
    ensure()
    from skydive_host import current,host,HOST
    if HOST in sys.argv:
        asyncio.run(host(projects()[int(sys.argv[-1])]))
        return
    try:lk=lock(HOME/'panel.lock')
    except Exception:
        messagebox.showinfo('Skydive R10 10.0.0','面板已打开，请切换到现有窗口。');return
    try:
        w=tk.Tk()
        panel=Panel(w)
        if '--check' in sys.argv:
            w.withdraw();w.update_idletasks()
            print('UI OK',w.winfo_width(),w.winfo_height(),len(panel.paths),flush=True)
            w.destroy();return
        live=current()
        if live:
            idx=next(i for i,path in enumerate(panel.paths) if keyhash(str(path).lower())[:20]==live['project_key'])
            panel.pick.current(idx);panel.changed()
        if live or '--start' in sys.argv:w.after(250,panel.toggle_run)
        w.mainloop()
    finally:lk.Close()
if __name__=='__main__':
    try:main()
    except Exception as exc:
        messagebox.showerror('Skydive R10 10.0.0','启动失败 · '+code(exc))
        if '--check' in sys.argv:raise
