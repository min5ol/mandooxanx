"""Native Google Play Termux dialogs and SAF, matching the YouTube adapter."""
import json,os,re,hashlib,subprocess,tempfile,time,selectors
from pathlib import Path
from urllib.parse import unquote
class Cancel(Exception): pass

def api(*args, timeout=600):
    return subprocess.run(args,check=True,capture_output=True,text=True,timeout=timeout).stdout.strip()

def integer(v):
    if type(v) is int:return v
    if isinstance(v,str) and re.fullmatch(r'-?\d{1,10}',v):return int(v)
    return None

def choose(prompt,labels):
    opts=[str(x).replace(',','，') for x in labels]+['취소']
    d=json.loads(api('termux-dialog','radio','-t',prompt,'-v',','.join(opts)))
    c,i=integer(d.get('code')),integer(d.get('index'))
    if c==-2 or (c in (-1,0) and i in (None,-1) and not d.get('text')):raise Cancel()
    if d.get('error') or c not in (-1,0) or i is None or not 0<=i<len(opts) or d.get('text')!=opts[i]:raise ValueError('메뉴 응답을 확인하지 못했어요.')
    if i==len(opts)-1:raise Cancel()
    return i

def ask(prompt):
    d=json.loads(api('termux-dialog','text','-t',prompt))
    if integer(d.get('code'))==-2:raise Cancel()
    if d.get('error') or integer(d.get('code'))!=-1 or not isinstance(d.get('text'),str):raise ValueError('입력 응답을 확인하지 못했어요.')
    s=d['text'].strip()
    if not s:raise Cancel()
    return s

def alert(title,message=''):
    print(title+'\n'+message,flush=True)
    api('termux-dialog','confirm','-t',title,'-i',message or '확인')

def select_many(items):
    labels=[i['id']+' · '+('사진' if i['kind']=='photo' else '영상') for i in items]
    d=json.loads(api('termux-dialog','checkbox','-t','저장할 항목을 선택하세요.','-v',','.join(labels)))
    if integer(d.get('code'))==-2 or not d.get('values'):raise Cancel()
    if d.get('error') or integer(d.get('code')) not in (-1,0):raise ValueError('선택 응답 오류')
    picked=set()
    for v in d['values']:
        i=integer(v.get('index'))
        if i is None or not 0<=i<len(labels) or v.get('text')!=labels[i]:raise ValueError('선택 응답 불일치')
        picked.add(i)
    return ','.join(items[i]['id'] for i in sorted(picked))

PREFIX='content://com.android.externalstorage.documents/'
MIME={'.jpg':'image/jpeg','.jpeg':'image/jpeg','.png':'image/png','.webp':'image/webp','.gif':'image/gif','.heic':'image/heic','.mp4':'video/mp4','.mov':'video/quicktime','.webm':'video/webm','.mkv':'video/x-matroska'}
def doc(uri):
    return unquote(uri).split('/document/')[-1].split('/tree/')[-1] if isinstance(uri,str) and uri.startswith(PREFIX) else ''
def folders():
    entries=json.loads(api('termux-saf-dirs'))
    return list(dict.fromkeys(x['uri'] for x in entries if isinstance(x,dict) and doc(x.get('uri'))))
def folder(kind):
    m=[x for x in folders() if doc(x)=='primary:'+kind]
    if len(m)==1:return m[0]
    choose('내장 저장공간의 '+kind+' 폴더 자체를 선택해 주세요.',['폴더 선택하기'])
    selected=api('termux-saf-managedir',timeout=240)
    if doc(selected)!='primary:'+kind:raise ValueError(kind+' 폴더 자체를 선택해 주세요.')
    m=[x for x in folders() if doc(x)=='primary:'+kind]
    if len(m)!=1:raise ValueError('저장 폴더 권한을 확인해 주세요.')
    return m[0]
def digest(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def safe_uri(uri,parent):return bool(doc(uri)) and doc(uri).rpartition('/')[0]==doc(parent)
class SAF:
    def create(self,parent,name,mime):return api('termux-saf-create','-t',mime,parent,name)
    def write(self,uri,p):
        with p.open('rb') as f:subprocess.run(['termux-saf-write',uri],stdin=f,check=True,timeout=3600,capture_output=True)
    def verify(self,uri,expected,size):
        h=hashlib.sha256();n=0
        with tempfile.TemporaryFile() as err:
            p=subprocess.Popen(['termux-saf-read',uri],stdout=subprocess.PIPE,stderr=err)
            try:
                deadline=time.monotonic()+3600
                with selectors.DefaultSelector() as sel:
                    sel.register(p.stdout,selectors.EVENT_READ)
                    while True:
                        remaining=deadline-time.monotonic()
                        if remaining<=0 or not sel.select(min(remaining,60)):raise TimeoutError('SAF readback stalled')
                        b=os.read(p.stdout.fileno(),1024*1024)
                        if not b:break
                        n+=len(b)
                        if n>size:return False
                        h.update(b)
                return p.wait(timeout=30)==0 and n==size and h.hexdigest()==expected
            finally:
                if p.poll() is None:p.kill();p.wait()
                p.stdout.close()
