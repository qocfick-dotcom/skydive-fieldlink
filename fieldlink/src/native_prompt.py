"""Local-only, one-use response to an actual native tool approval. Never accepts a QQ response."""
import sys,json,tkinter as tk
def main():
 event=json.loads(sys.stdin.buffer.readline(44000))
 root=tk.Tk();root.title('Skydive FieldLink R7 · Codex 工具确认')
 approved=False
 def consent():
  nonlocal approved
  approved=True;root.destroy()
 tk.Label(root,text=event['title']+' · '+event['project'],font=('Microsoft YaHei UI',12,'bold')).pack(anchor='w',padx=14,pady=10)
 area=tk.Text(root,wrap='word',height=17,width=78);area.pack(padx=12)
 area.insert('end',event['detail']);area.configure(state='disabled')
 buttons=tk.Frame(root);buttons.pack(fill='x',padx=10,pady=12)
 tk.Label(buttons,text='仅此一次，90 秒未处理自动拒绝').pack(side='left')
 tk.Button(buttons,text='允许本次',command=consent).pack(side='right',padx=5)
 no=tk.Button(buttons,text='拒绝',command=root.destroy);no.pack(side='right',padx=5);no.focus_set()
 root.after(90000,root.destroy);root.mainloop()
 print('yes' if approved else 'no',flush=True)
if __name__=='__main__':main()
