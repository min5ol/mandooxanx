#!/usr/bin/env python3
"""MANDOO STUDIO | Android YouTube v1.1.0 RC.001 | iOS flow adapter."""
import argparse,base64,fcntl,hashlib,importlib.util,json,os,re,selectors,shutil,subprocess,sys,tempfile,time,uuid
from pathlib import Path
from urllib.parse import unquote,urlsplit,parse_qs
BUILD='yt-android-110-rc.001'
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
    if code == -2 or (code in (-1,0) and idx == -1 and text in ('',None)):
        raise Cancel()
    if code not in (-1,0) or idx is None or not 0<=idx<len(labels) or text != labels[idx]:
        raise ValueError('Invalid sheet response: '+dialog_meta(data,sheet_mode=True))
    if labels[idx]=='취소': raise Cancel()
    return idx


def sheet(title, labels):
    print('\n'+title,flush=True)
    options=labels+['취소']
    data=json.loads(api('termux-dialog','sheet','-v',','.join(options)))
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



def ask(title):
    return decode_text(json.loads(api('termux-dialog','text','-t',title,timeout=240))).strip()

def select_many(ids):
    labels=['사진 '+str(n) for n in ids]
    obj=json.loads(api('termux-dialog','checkbox','-t','저장할 항목을 선택하세요.','-v',','.join(labels),timeout=240))
    if dialog_int(obj.get('code'))==-2: raise Cancel()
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
    url,canonical=route(engine,raw,entry)
    mode=['video','both','audio','thumbnail','subtitle','clip','community','live'][choose('무엇을 저장할까요?',MODE)]
    if mode=='audio': mode=['m4a','mp3'][choose('음성 파일 형식을 선택해 주세요',AUDIO)]
    r={'mdx_url':url,'mdx_mode':mode,'mdx_limit':0,'mdx_date':'download','mdx_allow_transcode':0,'mdx_return_to_media':int(entry=='share'),'mdx_storage_contract':1}
    pending={}
    if mode=='subtitle':
        r.update(mdx_sub_source='choose',mdx_sub_lang='ko',mdx_sub_format=['srt','vtt','txt'][choose('자막 파일 형식을 선택해주세요.',['SRT','VTT','TXT'])])
    elif mode=='clip':
        r.update(mdx_start=input_fn('시작 시간을 입력해 주세요. (예: 00:09:00 또는 540)'),mdx_end=input_fn('종료 시간을 입력해 주세요. (예: 00:10:00 또는 600)'),mdx_clip_policy=['copy','exact'][choose('구간 추출 방식을 선택해주세요.',['원본 품질 우선 • 키프레임 기준','정확한 시간 우선 • 변환 필요'])])
    elif mode=='community': r['mdx_photo_selection']='choose'
    elif mode=='live': r['mdx_live_minutes']=input_fn('녹화 시간(분)을 입력해주세요. (Termux 유지)')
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

def preview_selection(job,items):
    ids=[item['mdx_photo_number'] for _,_,item in items]
    choice=sheet('사진 '+str(len(ids))+'장을 찾았어요.',['전체 저장하기','선택하여 저장하기'])
    if choice==0: return items
    # Android built-in viewer opens a numbered contact sheet; checkbox selection follows.
    try:
        cols=min(3,len(items)); rows=(len(items)+cols-1)//cols
        with tempfile.TemporaryDirectory(dir=job,prefix='mdx_preview_') as tmp:
            tmp=Path(tmp)
            for j,(src,_,item) in enumerate(items,1):
                subprocess.run(['ffmpeg','-v','error','-nostdin','-y','-i',str(src),'-vf','scale=228:248:force_original_aspect_ratio=decrease,pad=240:260:(ow-iw)/2:(oh-ih)/2:color=white','-frames:v','1',str(tmp/f'{j:03d}.jpg')],check=True,timeout=45)
            preview=job/'mdx_android_preview.jpg'
            subprocess.run(['ffmpeg','-v','error','-nostdin','-y','-start_number','1','-i',str(tmp/'%03d.jpg'),'-vf',f'tile={cols}x{rows}:padding=4:margin=4:color=white','-frames:v','1',str(preview)],check=True,timeout=60)
        print('미리보기 순서 (왼쪽 위부터): '+ ' / '.join(map(str,ids)),flush=True)
        if sheet('사진 선택',['미리보기 열기','번호로 선택하기'])==0:
            subprocess.run(['termux-open','--view',str(preview)],check=True,timeout=30)
            sheet('미리보기를 확인한 후 돌아와 주세요.',['사진 선택하기'])
    except Cancel: raise
    except Exception: print('미리보기를 열지 못했어요. 사진 번호로 선택해 주세요.',flush=True)
    chosen=set(select_many(ids))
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
    try:
        if sheet(msg,['제보 정보 복사','닫기'])==0:
            clipboard(str(result.get('mdx_error_report') or code))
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
    if data['channel']=='stable' and build=='release': return version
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
    print(f'새 버전 {build.upper()}이 있어요. 업데이트 후 같은 링크를 다시 공유해 주세요.',flush=True)
    try:
        choice=menu.sheet(f'새 버전 v{build}이 있어요.', ['업데이트 하기','나중에'])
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
                sheet('설정을 초기화할까요?',['초기화']); settings_save(sp,{}); print('설정을 초기화했어요.'); return 0
            if choice in (3,4):
                sheet(ENTRY[choice]+'을 진행할까요?',['확인'])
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
        mode=req['mdx_mode']
        expected=2 if mode=='both' else int(result.get('mdx_expected_count') or (len(items) if mode=='community' else 1))
        if result.get('mdx_status')=='select':
            if mode!='community': raise ValueError('잘못된 선택 상태')
            selected=preview_selection(job,items)
            if len(selected)<len(items): expected=len(selected)
            items=selected
        folders={}; saved=[]; unknown=[]; backend=SAF()
        for src,marker,item in items:
            kind,mime,label=TYPES[src.suffix.lower()]
            if kind not in folders: folders[kind]=choose_folder(kind,sys.modules[__name__],root)
            idx=int(re.search(r'(\d+)\.txt$',marker.name)[1])
            state,info=save_item(job,src,idx,folders[kind],backend)
            item['mdx_save_state']=state
            if state=='saved':
                marker.touch(); saved.append(label)
            else: unknown.append(label)
        full=len(saved)==expected and not unknown
        result.update(mdx_files=[i for _,_,i in items],mdx_status='ready',mdx_expected_count=expected,mdx_selection_required=False)
        atomic(job/'mdx_result.json',result)
        copied=clipboard(result.get('mdx_clipboard','')) if saved else False
        if full: (job/'mdx_callback_ack.txt').touch()
        title='파일 저장 완료!' if full else '일부 저장 완료' if saved else '저장을 확인해 주세요.'
        msg=result.get('mdx_message','')+'\n저장 검증: '+str(len(saved))+'개'
        if unknown: msg+='\n저장 여부 확인 필요: '+str(len(unknown))+'개'
        if expected>len(saved)+len(unknown): msg+='\n준비 실패: '+str(expected-len(saved)-len(unknown))+'개'
        if copied: msg+='\n제목 및 링크(커뮤니티는 설명 및 링크)를 복사했어요.'
        if mode in ('video','both','clip','live'):
            for src,_,item in items:
                v=next((q for q in item.get('mdx_media_info',{}).get('streams',[]) if q.get('codec_type')=='video'),None)
                if v:
                    msg+='\n'+str(v.get('width'))+'×'+str(v.get('height'))+' / '+str(v.get('codec_name'))
                    if v.get('codec_name')=='hevc': msg+='\nHEVC 영상은 편집 앱에 따라 지원되지 않을 수 있어요.'
        print(title+'\n'+msg,flush=True)
        try: sheet(title+'\n'+msg,['확인'])
        except Cancel: return 0 if full else 1
        if full: subprocess.run([sys.executable,str(ENGINE),'--cleanup'],check=False)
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
    print('[PASS] iOS menu order, always settings, subtitle, clip')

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
        if isinstance(e,(RuntimeError,ValueError)) and 'http' not in str(e) and 'content://' not in str(e): print(str(e))
        sys.exit(1)
