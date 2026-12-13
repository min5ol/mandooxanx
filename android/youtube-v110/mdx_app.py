#!/usr/bin/env python3
"""MANDOO STUDIO | Android YouTube v1.1.0 RC.003 | iOS flow adapter."""
import argparse,base64,fcntl,hashlib,importlib.util,json,os,re,selectors,shutil,subprocess,sys,tempfile,time,uuid
from pathlib import Path
from urllib.parse import unquote,urlsplit,parse_qs
BUILD='yt-android-110-rc.003'
BASE=Path(__file__).resolve().parent
ROOT=Path.home()/'mdx_studio_alpha'/'mdx_youtube'
ENGINE=BASE/'mdx_engine.py'
RUNTIME=BASE/'mdx_youtube'
JOBS=RUNTIME/'mdx_jobs'
PREFIX='content://com.android.externalstorage.documents/'
TYPES={'.mp4':('Movies','video/mp4','영상'),'.mov':('Movies','video/quicktime','영상'),'.mkv':('Movies','video/x-matroska','영상'),'.webm':('Movies','video/webm','영상'),'.jpg':('Pictures','image/jpeg','사진'),'.jpeg':('Pictures','image/jpeg','사진'),'.png':('Pictures','image/png','사진'),'.webp':('Pictures','image/webp','사진'),'.m4a':('Music','audio/mp4','음성'),'.mp3':('Music','audio/mpeg','음성'),'.srt':('Documents','application/x-subrip','자막'),'.vtt':('Documents','text/vtt','자막'),'.txt':('Documents','text/plain','자막')}
HOSTS={'youtube.com','www.youtube.com','m.youtube.com','music.youtube.com','youtu.be','www.youtu.be'}
ENTRY=['복사한 링크로 다운로드','링크 직접 입력','설정 초기화','임시 파일 정리','추출 구성요소 복구/업데이트']
MODE=['🎬 영상','🎬 영상 + 🖼️ 썸네일','🎵 음성','🖼️ 썸네일','📝 자막','✂️ 영상 구간','🖼️ 커뮤니티 사진','🔴 라이브 녹화']
AUDIO=['M4A • AAC','MP3']
QUALITY=['항상 최고화질','최고화질 • 원본 최대','2160p 이하','1440p 이하','1080p 이하','720p 이하','480p 이하']
DATE=['항상 다운로드 날짜','지금 다운로드한 날짜','항상 원본 게시 날짜','원본 게시 날짜']
CONVERT=['이번만 허용','항상 허용','변환하지 않기']
class Cancel(Exception): pass

def digest(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    return h.hexdigest()

def atomic(p,obj):
    fd,tmp=tempfile.mkstemp(prefix='.mdx_',dir=p.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump(obj,f,ensure_ascii=False,indent=2); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,p)
        try:
            d=os.open(p.parent,os.O_RDONLY)
            try: os.fsync(d)
            finally: os.close(d)
        except OSError: pass
    finally: Path(tmp).unlink(missing_ok=True)

def api(*args,timeout=120):
    return subprocess.run(args,check=True,capture_output=True,text=True,timeout=timeout).stdout.strip()

def folder_kind(uri):
    if not isinstance(uri,str) or not uri.startswith(PREFIX): return None
    doc=unquote(uri).split('/document/')[-1].split('/tree/')[-1]
    if not doc.startswith('primary:'): return None
    return doc.split(':',1)[1].split('/')[0]

def list_folders():
    entries=json.loads(api('termux-saf-dirs'))
    if not isinstance(entries,list): raise ValueError('Invalid folder list')
    return list(dict.fromkeys(x.get('uri') for x in entries if isinstance(x,dict) and folder_kind(x.get('uri'))))

def folder_is_root(uri,kind):
    if folder_kind(uri)!=kind: return False
    doc=unquote(uri).split('/document/')[-1].split('/tree/')[-1]
    return doc=='primary:'+kind

def choose_folder(kind,menu,root):
    p=root/'mdx_folders.json'
    cfg=json.loads(p.read_text()) if p.exists() else {}
    dirs=list_folders()
    if cfg.get(kind) in dirs and folder_is_root(cfg[kind],kind): return cfg[kind]
    matching=[d for d in dirs if folder_is_root(d,kind)]
    if len(matching)==1:
        cfg[kind]=matching[0]; atomic(p,cfg); return matching[0]
    print(f'내장 저장공간 / {kind} 폴더 자체를 선택해 주세요. 새 폴더를 만들 필요 없어요.',flush=True)
    menu.sheet('저장 폴더 선택', ['폴더 선택하기'])
    selected=api('termux-saf-managedir',timeout=240)
    if not folder_is_root(selected,kind): raise RuntimeError(f'내장 저장공간의 {kind} 폴더 자체를 선택해 주세요.')
    key=unquote(selected).split('/tree/')[-1].split('/document/')[0]
    matching=[d for d in list_folders() if folder_is_root(d,kind) and unquote(d).split('/tree/')[-1].split('/document/')[0]==key]
    if len(matching)!=1: raise RuntimeError(f'{kind} 폴더의 권한을 확인해 주세요.')
    cfg[kind]=matching[0]; atomic(p,cfg); return matching[0]

class SAF:
    def create(self,folder,name,mime):
        return api('termux-saf-create','-t',mime,folder,name)
    def write(self,uri,src):
        with src.open('rb') as f: subprocess.run(['termux-saf-write',uri],stdin=f,check=True,timeout=3600,capture_output=True)
    def verify(self,uri,expected,size):
        # Stream read-back; no second disk copy for large files.
        h=hashlib.sha256(); n=0
        with tempfile.TemporaryFile() as err:
            p=subprocess.Popen(['termux-saf-read',uri],stdout=subprocess.PIPE,stderr=err)
            try:
                deadline=time.monotonic()+3600
                with selectors.DefaultSelector() as sel:
                    sel.register(p.stdout,selectors.EVENT_READ)
                    while True:
                        left=deadline-time.monotonic()
                        if left<=0 or not sel.select(min(left,60)): raise TimeoutError('SAF readback stalled')
                        b=os.read(p.stdout.fileno(),1024*1024)
                        if not b: break
                        n+=len(b)
                        if n>size: return False
                        h.update(b)
                return p.wait(timeout=30)==0 and n==size and h.hexdigest()==expected
            finally:
                if p.poll() is None: p.kill(); p.wait()
                p.stdout.close()

def safe_uri(uri,folder):
    if not isinstance(uri,str) or not uri.startswith(PREFIX): return False
    doc=unquote(uri).split('/document/')[-1]
    parent=unquote(folder).split('/document/')[-1].split('/tree/')[-1]
    return doc.rpartition('/')[0]==parent

def save_item(job,src,item,folder,backend):
    kind,mime,label=TYPES[src.suffix.lower()]
    # Preserve the existing engine filename. SAF create may return a unique
    # provider-assigned name on collision; never open a pre-existing path.
    name=src.name
    jp=job/('mdx_alpha_save_'+str(item)+'.json')
    size=src.stat().st_size; sha=digest(src)
    identity={'schema':1,'job_id':job.name,'item':item,'sha256':sha,'size':size,'name':name,'folder':folder}
    if jp.exists():
        s=json.loads(jp.read_text())
        if any(s.get(k)!=v for k,v in identity.items()): raise RuntimeError('저장 기록과 파일이 일치하지 않아요.')
        uri=s.get('uri')
        try: verified=safe_uri(uri,folder) and backend.verify(uri,sha,size)
        except Exception: verified=False
        if verified:
            s['state']='saved'; atomic(jp,s); return 'saved',s
        s['state']='unknown'; atomic(jp,s); return 'unknown',s
    # Persist intent BEFORE any external create; uncertain operations never retried.
    s=dict(identity,state='in_flight'); atomic(jp,s)
    try:
        uri=backend.create(folder,name,mime)
        if not safe_uri(uri,folder): raise RuntimeError('Invalid SAF file URI')
        s['uri']=uri; atomic(jp,s)
        backend.write(uri,src)
        if not backend.verify(uri,sha,size): raise RuntimeError('SAF readback mismatch')
        s['state']='saved'; atomic(jp,s); return 'saved',s
    except Exception:
        s['state']='unknown'; atomic(jp,s); return 'unknown',s

def route(engine, raw, entry):
    if entry not in ('share','direct','clipboard') or not isinstance(raw,str) or len(raw)>8192:
        raise ValueError('Invalid input')
    urls = list(dict.fromkeys(re.findall(r'https?://[^\s<>"\']+',raw,re.I)))
    if len(urls)==1:
        value=urls[0]
    elif not urls and entry!='share' and not re.search(r'\s',raw.strip()):
        value='https://'+raw.strip()
    else:
        raise ValueError('One YouTube link required')
    if '\\' in value or any(ord(c)<32 or ord(c)==127 for c in value):
        raise ValueError('Invalid URL')
    p=urlsplit(value)
    if p.scheme!='https' or p.hostname not in HOSTS or p.username is not None or p.password is not None or p.port not in (None,443):
        raise ValueError('YouTube HTTPS link required')
    if p.path=='/watch' and len(parse_qs(p.query,keep_blank_values=True).get('v',[]))!=1:
        raise ValueError('One video ID required')
    canonical=engine.mdx_url(value)
    return engine.mdx_return_url(value,canonical), canonical


def dialog_int(value):
    # bool is an int subclass; never treat True/False as an API code.
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r'-?(?:0|[1-9][0-9]*)', value) and len(value) <= 10:
        return int(value)
    return None


def dialog_meta(data, *, sheet_mode=False):
    # Do not log user-entered text, clipboard data, or error payloads.
    if not isinstance(data, dict):
        return 'type='+type(data).__name__
    return ('code='+str(dialog_int(data.get('code')))
            + (' index='+str(dialog_int(data.get('index'))) if sheet_mode else '')
            + ' text_type='+type(data.get('text')).__name__
            + ' error_present='+str(bool(data.get('error'))))


def decode_choice(data, labels):
    if not isinstance(data, dict) or data.get('error'):
        raise ValueError('Invalid sheet response: '+dialog_meta(data,sheet_mode=True))
    code=dialog_int(data.get('code'))
    idx=dialog_int(data.get('index'))
    text=data.get('text')
    if code == -2 or (code in (-1,0) and idx in (None,-1) and text in ('',None)):
        raise Cancel()
    if code not in (-1,0) or idx is None or not 0<=idx<len(labels) or text != labels[idx]:
        raise ValueError('Invalid sheet response: '+dialog_meta(data,sheet_mode=True))
    if labels[idx]=='취소': raise Cancel()
    return idx


def sheet(title, labels):
    print('\n'+title,flush=True)
    options=labels+['취소']
    data=json.loads(api('termux-dialog','radio','-t',title,'-v',','.join(options),timeout=600))
    print('[DIALOG] '+dialog_meta(data,sheet_mode=True),flush=True)
    return decode_choice(data,options)


def decode_text(data):
    if not isinstance(data,dict) or data.get('error'):
        raise ValueError('Invalid text response: '+dialog_meta(data))
    code=dialog_int(data.get('code'))
    if code == -2: raise Cancel()
    if code != -1 or not isinstance(data.get('text'),str):
        raise ValueError('Invalid text response: '+dialog_meta(data))
    return data['text']



def ask(title,default=''):
    args=['termux-dialog','text','-t',title]
    if default: args+=['-i',default]
    return decode_text(json.loads(api(*args,timeout=600))).strip() or default

def alert(title,message=''):
    print(title+'\n'+message,flush=True)
    api('termux-dialog','confirm','-t',title,'-i',message or '확인',timeout=600)

def select_many(ids):
    labels=['사진 '+str(n) for n in ids]
    obj=json.loads(api('termux-dialog','checkbox','-t','저장할 항목을 선택하세요.','-v',','.join(labels),timeout=240))
    if dialog_int(obj.get('code'))==-2 or (dialog_int(obj.get('code')) in (-1,0) and not obj.get('values')): raise Cancel()
    if dialog_int(obj.get('code')) not in (-1,0) or not isinstance(obj.get('values'),list): raise RuntimeError('선택 결과 확인 실패')
    out=[]
    for item in obj['values']:
        i=dialog_int(item.get('index'))
        if i is None or not 0<=i<len(ids) or item.get('text')!=labels[i]: raise RuntimeError('선택 결과 불일치')
        if ids[i] not in out: out.append(ids[i])
    if not out: raise Cancel()
    return out

def load_engine():
    spec=importlib.util.spec_from_file_location('mdx_engine_android',ENGINE)
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

def settings_load(p):
    if not p.exists(): return {}
    obj=json.loads(p.read_text())
    if obj.get('schema')!=1 or not isinstance(obj.get('settings'),dict): raise ValueError('설정을 초기화해 주세요.')
    s=obj['settings']
    if set(s)-{'always_best','always_date','always_convert'} or ('always_date' in s and s['always_date'] not in ('download','original')) or any(type(s[k]) is not bool for k in ('always_best','always_convert') if k in s): raise ValueError('설정을 초기화해 주세요.')
    return s

def settings_save(p,s):
    atomic(p,{'schema':1,'settings':s})

def options(engine,raw,entry,s,choose=sheet,input_fn=ask):
    if not raw.strip():
        alert('유튜브 링크가 필요해요.','유튜브에서 공유하기를 통해 실행하거나, 영상 링크를 복사한 뒤 다시 실행해 주세요.')
        raise Cancel()
    try: url,canonical=route(engine,raw,entry)
    except (ValueError,engine.mdx_Error):
        alert('유튜브 영상 링크를 보내 주세요.','일반 영상, 쇼츠 또는 라이브 다시보기의 개별 링크를 사용해 주세요.')
        raise Cancel()
    mode=['video','both','audio','thumbnail','subtitle','clip','community','live'][choose('무엇을 저장할까요?',MODE)]
    if mode=='audio': mode=['m4a','mp3'][choose('음성 파일 형식을 선택해 주세요',AUDIO)]
    r={'mdx_url':url,'mdx_mode':mode,'mdx_limit':0,'mdx_date':'download','mdx_allow_transcode':0,'mdx_return_to_media':int(entry=='share'),'mdx_storage_contract':1}
    pending={}
    if mode=='subtitle':
        r.update(mdx_sub_source='choose',mdx_sub_lang='ko',mdx_sub_format=['srt','vtt','txt'][choose('자막 파일 형식을 선택해주세요.',['SRT','VTT','TXT'])])
    elif mode=='clip':
        r.update(mdx_start=input_fn('시작 시간을 입력해 주세요.\n(예: 00:09:00 또는 540)'),mdx_end=input_fn('종료 시간을 입력해 주세요.\n(예: 00:10:00 또는 600)'),mdx_clip_policy=['copy','exact'][choose('구간 추출 방식을 선택해주세요.',['원본 품질 우선 • 키프레임 기준','정확한 시간 우선 • 변환 필요'])])
    elif mode=='community': r['mdx_photo_selection']='choose'
    elif mode=='live': r['mdx_live_minutes']=input_fn('녹화 시간(분)을 입력해주세요. (Termux 유지)','60')
    if mode in ('video','both','clip','live') and not s.get('always_best'):
        q=choose('저장할 영상 화질을 선택해 주세요',QUALITY); r['mdx_limit']=[0,0,2160,1440,1080,720,480][q]
        if q==0: pending['always_best']=True
    if s.get('always_date'): r['mdx_date']=s['always_date']
    else:
        d=choose('파일에 어떤 날짜를 기록할까요?',DATE); r['mdx_date']=['download','download','original','original'][d]
        if d in (0,2): pending['always_date']=r['mdx_date']
    if mode in ('video','both','m4a','clip'):
        if s.get('always_convert'): r['mdx_allow_transcode']=1
        else:
            c=choose('필요한 경우 호환 변환을 허용할까요?',CONVERT); r['mdx_allow_transcode']=int(c!=2)
            if c==1: pending['always_convert']=True
    validated=dict(r,mdx_url=canonical)
    engine.mdx_validate_options(validated)
    if mode=='clip' and r['mdx_clip_policy']=='exact' and not r['mdx_allow_transcode']:
        raise ValueError('정확한 시간 우선 구간 추출에는 변환 허용이 필요해요.')
    return r,canonical,pending

def enc(obj):
    if not isinstance(obj,str): obj=json.dumps(obj,ensure_ascii=False,separators=(',',':'))
    return base64.b64encode(obj.encode('utf-8')).decode('ascii')

def run_engine(args,launch,canonical,mode):
    pointer=RUNTIME/('mdx_android_result_'+launch+'.json')
    pointer.unlink(missing_ok=True)
    proc=subprocess.run([sys.executable,'-u',str(ENGINE),*args])
    if proc.returncode or not pointer.is_file(): raise RuntimeError('YT-CALLBACK-901 · 엔진 결과를 확인하지 못했어요.')
    p=json.loads(pointer.read_text()); pointer.unlink()
    jid=p.get('job_id','')
    if p.get('build')!=BUILD or p.get('launch')!=launch or not re.fullmatch(r'[0-9a-f]{32}',jid): raise ValueError('결과 식별자 불일치')
    job=JOBS/jid
    if job.is_symlink() or job.resolve().parent!=JOBS.resolve(): raise ValueError('결과 경로 불일치')
    rp=job/'mdx_result.json'
    if rp.is_symlink(): raise ValueError('결과 경로 불일치')
    result=json.loads(rp.read_text())
    if result.get('mdx_schema')!=1 or result.get('mdx_job_id')!=jid: raise ValueError('결과 스키마 불일치')
    if result.get('mdx_status')=='error': return job,result
    if result.get('mdx_storage_contract')!=1: raise RuntimeError('YT-FILE-803 · 저장 방식이 일치하지 않아요.')
    if result.get('mdx_engine_build')!=BUILD or result.get('mdx_request',{}).get('mdx_url')!=canonical or result.get('mdx_request',{}).get('mdx_mode')!=mode:
        raise ValueError('결과 요청 불일치')
    return job,result

def safe_items(job,result):
    out=[]; seen=set()
    for item in result.get('mdx_files',[]):
        src=BASE/item['mdx_path']; marker=BASE/item['mdx_marker']
        if src.is_symlink() or marker.is_symlink() or src.resolve().parent!=job.resolve() or marker.resolve().parent!=job.resolve() or not src.is_file() or src.stat().st_size!=item['mdx_size_bytes'] or src.stat().st_size<=0 or src.suffix.lower() not in TYPES or src in seen:
            raise ValueError('결과 파일 무결성 확인 실패')
        if not re.fullmatch(r'mdx_saved_[1-9][0-9]*\.txt',marker.name): raise ValueError('저장 마커 불일치')
        seen.add(src); out.append((src,marker,item))
    return out

def preview_selection(job,items,result):
    ids=[item['mdx_photo_number'] for _,_,item in items]
    choice=sheet('사진 '+str(len(ids))+'장을 찾았어요.',['전체 저장하기','선택하여 저장하기'])
    if choice==0: return items
    # Use the same engine-generated previews as iOS. Temporary loopback-only
    # picker: no uploads, no external service, no filesystem path endpoints.
    from http.server import HTTPServer,BaseHTTPRequestHandler
    from urllib.parse import parse_qs
    import secrets
    previews={}
    for p in result.get('mdx_items',[]):
        n=p.get('id')
        if n not in ids or n in previews: raise ValueError('미리보기 식별자 불일치')
        raw=base64.b64decode(p['preview_b64'],validate=True)
        if not raw.startswith(b'\xff\xd8') or len(raw)>512*1024: raise ValueError('미리보기 형식 불일치')
        previews[n]=base64.b64encode(raw).decode('ascii')
    if set(previews)!=set(ids): raise ValueError('사진 미리보기 누락')
    token='/'+secrets.token_urlsafe(32)
    picked=[]
    cards=''.join(f'<label><img alt="사진 {n}" src="data:image/jpeg;base64,{previews[n]}"><span><input type="checkbox" name="photo" value="{n}"> 사진 {n}</span></label>' for n in ids)
    page=('<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>사진 선택 | MANDOO STUDIO</title>'
          '<style>*{box-sizing:border-box}body{font:16px system-ui;margin:0;padding:24px;background:#faf8f7;color:#222}main{max-width:640px;margin:auto}small{color:#b83c65;font-weight:700}h1{font-size:24px}section{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}label{display:block;border:1px solid #ddd;border-radius:8px;overflow:hidden;background:white}label:has(input:checked){outline:3px solid #e45f8b}img{width:100%;aspect-ratio:1;object-fit:contain;background:#eee;display:block}span{display:block;padding:10px}input{accent-color:#e45f8b}footer{position:sticky;bottom:0;background:#faf8f7;padding:14px 0;display:flex;gap:10px}button{padding:14px;border:0;border-radius:7px;background:#222;color:white;font:inherit;flex:1}button.secondary{background:#ddd;color:#222}</style>'
          '<main><small>MANDOO STUDIO / YOUTUBE</small><h1>저장할 항목을 선택하세요.</h1><p>사진을 눌러 선택해 주세요.</p><form method="post" action="'+token+'"><section>'+cards+'</section><footer><button name="action" value="save">선택한 사진 저장</button><button class="secondary" name="action" value="cancel">취소</button></footer></form></main></html>').encode()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def respond(self,code,body):
            self.send_response(code)
            self.send_header('Content-Type','text/html; charset=utf-8')
            self.send_header('Content-Length',str(len(body)))
            self.send_header('Cache-Control','no-store')
            self.send_header('Referrer-Policy','no-referrer')
            self.send_header('Content-Security-Policy',"default-src 'none'; img-src data:; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers(); self.wfile.write(body)
        def allowed(self):
            return self.path==token and self.headers.get('Host')=='127.0.0.1:'+str(self.server.server_port)
        def do_GET(self):
            if not self.allowed(): return self.respond(404,b'Not found')
            self.respond(200,page)
        def do_POST(self):
            if not self.allowed(): return self.respond(404,b'Not found')
            try:
                self.connection.settimeout(5)
                length=int(self.headers.get('Content-Length','0'))
                if not 0<length<=4096: raise ValueError()
                data=parse_qs(self.rfile.read(length).decode('ascii'),max_num_fields=256)
                action=data.get('action',[])
                if action==['cancel']: selected=[]
                elif action==['save']:
                    selected=[int(n) for n in data.get('photo',[])]
                    if not selected or len(set(selected))!=len(selected) or not set(selected)<=set(ids): raise ValueError()
                else: raise ValueError()
            except (ValueError,UnicodeError,OSError):
                return self.respond(400,('<meta charset="utf-8"><p>사진을 하나 이상 선택해 주세요.</p><a href="'+token+'">다시 선택하기</a>').encode())
            picked.append(selected)
            self.respond(200,'<meta charset="utf-8"><meta name="viewport" content="width=device-width"><h2>선택을 마쳤어요.</h2><p>Termux로 돌아가 주세요.</p>'.encode())
    class Picker(HTTPServer):
        def get_request(self):
            sock,addr=super().get_request(); sock.settimeout(5); return sock,addr
    with Picker(('127.0.0.1',0),Handler) as server:
        server.timeout=1
        url='http://127.0.0.1:'+str(server.server_port)+token
        try: subprocess.run(['termux-open-url',url],check=True,timeout=20)
        except (OSError,subprocess.SubprocessError):
            chosen=set(select_many(ids))
            return [x for x in items if x[2]['mdx_photo_number'] in chosen]
        deadline=time.monotonic()+600
        while not picked and time.monotonic()<deadline: server.handle_request()
    if not picked or not picked[0]: raise Cancel()
    chosen=set(picked[0])
    return [x for x in items if x[2]['mdx_photo_number'] in chosen]

def clipboard(value):
    if not value: return False
    try:
        subprocess.run(['termux-clipboard-set'],input=value,text=True,check=True,timeout=20)
        return True
    except Exception: return False

def error_ui(result):
    code=result.get('mdx_error_code','YT-ENGINE-001')
    msg=result.get('mdx_message','작업을 마치지 못했어요.')
    print(msg,flush=True)
    alert('작업을 마치지 못했어요.',msg)
    report=result.get('mdx_error_report')
    if report:
        try:
            if sheet('오류 제보 정보를 복사할까요?',['제보 정보 복사','닫기'])==0:
                alert('제보 정보를 복사했어요.' if clipboard(str(report)) else '제보 정보를 복사하지 못했어요.')
        except Cancel: pass

# Android-only update notice. No automatic execution or package download.
from urllib.request import Request, build_opener, HTTPRedirectHandler
import json, re
UPDATE_URL = 'https://min5ol.github.io/mandooxanx/android/youtube/updates.json'
INSTALL_URL = 'https://min5ol.github.io/mandooxanx/android/youtube/'
class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

def update_candidate(data,revision):
    if not isinstance(data,dict): return None
    if data.get('schema')!=1 or data.get('product')!='youtube_downloader' or data.get('platform')!='android' or data.get('channel') not in ('preview','stable'): return None
    version=data.get('version'); code=data.get('version_code')
    if not isinstance(version,str) or not re.fullmatch(r'(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})',version): return None
    major,minor,patch=map(int,version.split('.'))
    if type(code) is not int or code!=major*1000000+minor*1000+patch or code<1001000: return None
    rev=data.get('revision'); build=data.get('build')
    if type(rev) is not int or not 1<=rev<=999 or (code==1001000 and rev<=revision): return None
    if data.get('install_url')!=INSTALL_URL: return None
    if data['channel']=='preview': return None  # stable installations do not accept preview builds
    if data['channel']=='stable' and build=='release':
        changes=data.get('changes','')
        if isinstance(changes,list): changes='\n'.join(str(x)[:300] for x in changes[:15])
        if not isinstance(changes,str): changes=''
        return version,changes[:2500]
    return None

def fetch_update(revision, opener=None):
    try:
        client=opener or build_opener(NoRedirect())
        req=Request(UPDATE_URL,headers={'Accept':'application/json','Cache-Control':'no-cache','User-Agent':'MANDOO-STUDIO-Android/1.1'})
        with client.open(req,timeout=4) as response:
            if response.geturl()!=UPDATE_URL: return None
            raw=response.read(8193)
        if len(raw)>8192: return None
        return update_candidate(json.loads(raw),revision)
    except Exception: return None

def offer_update(menu,revision,fetch=fetch_update,launch=None):
    build=fetch(revision)
    if not build: return False
    version,changes=build
    if changes: alert(f'새 버전 v{version}이 있어요.',changes)
    prompt=f'새 버전 v{version}이 있어요. 지금 업데이트 할까요?'
    try:
        choice=menu.sheet(prompt,['업데이트 하기','나중에'])
    except menu.Cancel: return False
    if choice!=0: return False
    try:
        if launch is None:
            import subprocess
            subprocess.run(['termux-open-url',INSTALL_URL],check=True,timeout=15)
        else: launch(INSTALL_URL)
        return True
    except Exception:
        print('업데이트 페이지를 열지 못했어요. 기존 버전으로 계속 진행해요.',flush=True)
        return False



def run(root,shared=None):
    root.mkdir(parents=True,exist_ok=True)
    with (root/'mdx_alpha.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        engine=load_engine()
        if offer_update(sys.modules[__name__],0): return 0
        sp=root/'mdx_settings.json'
        if shared is None:
            choice=sheet('무엇을 할까요?',ENTRY)
            if choice==2:
                settings_save(sp,{}); alert('설정을 초기화했어요.','다음 다운로드부터 화질, 날짜 및 호환 변환 여부를 다시 선택할 수 있어요.'); return 0
            if choice in (3,4):
                return subprocess.run([sys.executable,str(ENGINE),*(['--cleanup','--manual'] if choice==3 else ['--refresh-deps'])]).returncode
            entry='clipboard' if choice==0 else 'direct'
            shared=api('termux-clipboard-get') if choice==0 else ask('유튜브 영상 링크를 입력해 주세요.')
        else: entry='share'
        s=settings_load(sp); req,canonical,pending=options(engine,shared,entry,s)
        if pending: settings_save(sp,dict(s,**pending))
        launch=uuid.uuid4().hex
        job,result=run_engine([enc(req),launch],launch,canonical,req['mdx_mode'])
        for _ in range(3):
            if result.get('mdx_status')!='subtitle_select': break
            opts=result.get('mdx_subtitle_options')
            if not isinstance(opts,list) or not opts or len(opts)>512 or not all(isinstance(x,str) for x in opts): raise ValueError('자막 선택 오류')
            labels=[str(i+1)+'. '+x.replace(',','，').replace('\n',' ') for i,x in enumerate(opts)]
            selection=opts[sheet('저장할 자막을 선택해 주세요.',labels)]
            jid=job.name; job,result=run_engine(['--subtitle-choice',jid,enc(selection)],jid,canonical,req['mdx_mode'])
        if result.get('mdx_status')=='error': error_ui(result); return 1
        if result.get('mdx_status') not in ('ready','select'): raise ValueError('결과 상태 확인 실패')
        items=safe_items(job,result)
        if not items: raise RuntimeError('저장할 파일이 없어요.')
        if len({str(m) for _,m,_ in items})!=len(items): raise ValueError('저장 마커 중복')
        mode=req['mdx_mode']
        expected=2 if mode=='both' else int(result.get('mdx_expected_count') or (len(items) if mode=='community' else 1))
        if result.get('mdx_status')=='select':
            if mode!='community': raise ValueError('잘못된 선택 상태')
            selected=preview_selection(job,items,result)
            if len(selected)<len(items): expected=len(selected)
            items=selected
            result.update(mdx_files=[i for _,_,i in items],mdx_expected_count=expected,mdx_selection_required=False,mdx_status='ready')
            result.pop('mdx_items',None)
            atomic(job/'mdx_result.json',result)
        folders={}; saved=[]; unknown=[]; backend=SAF()
        for src,marker,item in items:
            kind,mime,label=TYPES[src.suffix.lower()]
            if kind not in folders: folders[kind]=choose_folder(kind,sys.modules[__name__],root)
            idx=int(re.search(r'(\d+)\.txt$',marker.name)[1])
            state,info=save_item(job,src,idx,folders[kind],backend)
            item['mdx_save_state']=state
            if state=='saved':
                item.pop('mdx_save_error',None)
                marker.touch(); saved.append(label)
            else:
                unknown.append(label); item['mdx_save_error']='YT-SAVE-803'
            atomic(job/'mdx_result.json',result)
        full=len(saved)==expected and not unknown
        result.update(mdx_files=[i for _,_,i in items],mdx_status='ready',mdx_expected_count=expected,mdx_selection_required=False)
        atomic(job/'mdx_result.json',result)
        copied=clipboard(result.get('mdx_clipboard','')) if saved else False
        # Shared iOS completion formatter, with Android storage vocabulary.
        engine.mdx_storage_summary(result)
        title=result['mdx_completion_title']
        msg=result['mdx_completion_message']
        if req['mdx_date']=='original' and saved:
            msg+='\n\n파일 내부 날짜를 기록했어요. 갤러리 정렬 날짜는 앱에 따라 다를 수 있어요.'
        if saved and not copied: msg+='\n\n제목 및 링크를 복사하지 못했어요.'
        atomic(job/'mdx_result.json',result)
        if full:
            (job/'mdx_callback_ack.txt').touch()
            subprocess.run([sys.executable,str(ENGINE),'--cleanup'],check=False)
        alert(title,msg)
        if not full and result.get('mdx_error_report'):
            try:
                if sheet('오류 제보 정보를 복사할까요?',['제보 정보 복사','닫기'])==0:
                    alert('제보 정보를 복사했어요.' if clipboard(result['mdx_error_report']) else '제보 정보를 복사하지 못했어요.')
            except Cancel: pass
        if saved and entry=='share':
            subprocess.run(['termux-open-url',engine.mdx_return_url(req['mdx_url'],canonical)],check=False,timeout=20)
        return 0 if full else 1

def selftest():
    e=load_engine()
    def choose(seq):
        it=iter(seq)
        return lambda *_:next(it)
    u='https://youtu.be/TEST0000001'
    r,c,p=options(e,u,'share',{},choose([0,0,2,1]))
    assert r['mdx_allow_transcode']==1 and p=={'always_best':True,'always_date':'original','always_convert':True}
    r,c,p=options(e,u,'share',{'always_best':True,'always_date':'download','always_convert':True},choose([1]))
    assert r['mdx_mode']=='both' and r['mdx_allow_transcode']==1 and not p
    r,c,p=options(e,u,'direct',{},choose([4,2,1]))
    assert r['mdx_mode']=='subtitle' and r['mdx_sub_format']=='txt' and r['mdx_sub_source']=='choose'
    r,c,p=options(e,u,'direct',{},choose([5,1,4,1,0]),(lambda it=iter(['10','30']):lambda *_:next(it))())
    assert r['mdx_clip_policy']=='exact' and r['mdx_limit']==1080
    r,c,p=options(e,u,'direct',{},choose([7,1,1]),lambda prompt,default:default)
    assert r['mdx_mode']=='live' and str(r['mdx_live_minutes'])=='60'
    assert update_candidate({'schema':1,'product':'youtube_downloader','platform':'android','channel':'stable','version':'1.1.0','version_code':1001000,'revision':1,'build':'release','install_url':INSTALL_URL,'changes':['하나','둘']},0)==('1.1.0','하나\n둘')
    print('[PASS] iOS menu order, always settings, subtitle, clip, live default and update changes')

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--share')
    parser.add_argument('--selftest',action='store_true')
    args=parser.parse_args()
    try:
        if args.selftest: selftest()
        else: sys.exit(run(ROOT,args.share))
    except Cancel:
        print('작업을 취소했어요.')
    except (Exception,KeyboardInterrupt) as e:
        print('작업을 마치지 못했어요. '+type(e).__name__,flush=True)
        detail=str(e) if isinstance(e,(RuntimeError,ValueError)) and 'http' not in str(e) and 'content://' not in str(e) else type(e).__name__
        try: error_ui({'mdx_message':detail,'mdx_error_report':'MANDOO STUDIO | YouTube Android\n'+BUILD+'\nexception='+type(e).__name__})
        except Exception: pass
        sys.exit(1)
