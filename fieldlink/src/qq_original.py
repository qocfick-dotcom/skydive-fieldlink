"""Private local QQ task evidence. Never put plaintext in compact metrics or agent context."""
import base64,hashlib,json
import win32crypt

def binding(r):
    scope=['fieldlink-qq-v1',r['project'],r['field_service'],r['id'],r['received']]
    return hashlib.sha256(json.dumps(scope,ensure_ascii=False,separators=(',',':')).encode('utf8')).digest()

def capture(r,text):
    if r.get('source')!='qq' or not text:return
    try:
        blob=win32crypt.CryptProtectData(text.encode('utf8'),'FieldLink QQ',binding(r),None,None,1)
        r['qq_original']={'format':'dpapi-user-v1','data':base64.b64encode(blob).decode('ascii')}
    except Exception:
        r['qq_original']={'format':'unavailable'}

def original(r):
    box=r.get('qq_original')
    if r.get('source')!='qq' or not box:return {'status':'not_recorded'}
    try:
        if box['format']!='dpapi-user-v1':return {'status':'unavailable'}
        raw=base64.b64decode(box['data'],validate=True)
        _,content=win32crypt.CryptUnprotectData(raw,binding(r),None,None,1)
        return {'status':'available','text':content.decode('utf8')}
    except Exception:
        return {'status':'unavailable'}
