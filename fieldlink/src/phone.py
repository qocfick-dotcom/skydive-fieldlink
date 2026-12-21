"""Plain text for QQ. The desktop keeps the complete answer."""
import datetime as dt,re
from common import scrub
LINK=re.compile(r'!?\[([^\]\n]*)\]\(\s*<?((?:[^()\n]|\([^()\n]*\))+)>?\s*\)')
LOCAL=r'(?:file:/{2,3}|(?<![\w:])/?[A-Za-z]:[\\/]|%USERPROFILE%[\\/]|\\\\[^\\\s]+\\)'
def plain(text):
    def replace(m):
        label,url=m[1],m[2].strip('<> ')
        if re.match(r'https?://',url,re.I):
            return label+' '+url if label and label!=url else url
        if m[0].startswith('!') or re.search(r'(?i)\.(?:png|jpe?g|webp|gif)(?:\s|$)',url):return ''
        return label
    s=LINK.sub(replace,scrub(text).replace('\r\n','\n'))
    s=re.sub(r'(?im)^[ \t]*\x60{3}[^\n]*$','',s)
    s=re.sub(r'(?i)'+LOCAL+r'[^\n，。；！？）]*','（电脑本地文件）',s)
    s=re.sub(r'(?im)^[ \t]*#{1,6}\s+(.+)$',r'\n\1',s)
    s=re.sub(r'(?m)^[ \t]*(?:[-*+]|>) +','• ',s)
    s=re.sub(r'(?m)^[ \t]*(?:[-=_]{3,}|\|?[- :|]+\|)[ \t]*$','',s)
    s=re.sub(r'(?m)^\|(.+)\|[ \t]*$',lambda m:'  ·  '.join(v.strip() for v in m[1].split('|')),s)
    s=re.sub(r'\*\*(.+?)\*\*',r'\1',s)
    s=re.sub(r'(?m)^[ \t]*（电脑本地文件）[ \t]*$','',s.replace(chr(96),''))
    return re.sub(r'\n(?:[ \t]*\n)+','\n\n',s).strip()

def summary(text):
    s=plain(text)
    if len(s)<=470:return s
    lead=s.split('\n\n',1)[0]
    if len(lead)<=350 and (len(lead)>=45 or lead.endswith(('。','！','？'))):
        return lead+'\n\n发「详情」查看完整回复。'
    chunk=s[:410]
    stop=max(chunk.rfind('\n\n'),chunk.rfind('。'),chunk.rfind('！'),chunk.rfind('？'))
    return (chunk[:stop+1].rstrip() if stop>=55 else chunk.rstrip()+'…')+'\n\n发「详情」查看完整回复。'

def stamp(at):
    return dt.datetime.fromtimestamp(at/1000).strftime('%m月%d日 %H:%M:%S')

def live_info(v):
    first=v.get('first') or []
    rows=['HMI 报警页  ·  '+stamp(v['at']),'停机报警 '+str(v['hard'])+' 条　提示 '+str(v['soft'])+' 条']
    if v['stops']:rows.append('另有 '+str(v['stops'])+' 处停步')
    if first:rows+=['',*['• '+str(unit)+'  '+str(desc) for unit,desc in first]]
    return '\n'.join(rows)

def answer(text,partial,unknown,media):
    main=summary(text)
    if media=='missing':main='未找到可核实的本次截图，未发送图片。\n\n发「详情」查看执行记录。'
    if media=='unknown':main='QQ 图片回执未确认，未自动重发。\n\n发「详情」查看执行记录。'
    if not main:main='截图已发送。' if media=='acknowledged' else '本次没有可显示的文字结果。'
    if unknown:return '操作已暂停\n\n'+main+'\n\n请先在电脑核实现场结果。'
    if partial and media=='acknowledged' and not re.search('失败|未能|未完成|未核实|未确认|无法|部分|停止',main):
        main+='\n\n图片已发送。其他步骤有未完成项，发「详情」查看。'
    elif partial and not media and not re.search('失败|未能|不成功|未完成|未核实|未确认|无法|部分|停止',main):
        main+='\n\n部分步骤未通过，发「详情」查看。'
    return main.strip()
