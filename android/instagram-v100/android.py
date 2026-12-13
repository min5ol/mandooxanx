"""Termux-only platform adapter. No root, no external cookie collection."""
import base64, datetime as dt, hashlib, html, http.server, json, os, re, secrets, shutil, socket, sqlite3, subprocess, time, urllib.parse, uuid
from pathlib import Path

import mdx_ui as ui
E=None

def bind_engine(engine):
    global E
    E=engine
    for name in ('mdx_callback','mdx_browser_cookies','MdxSessionManager','mdx_photo_access','mdx_compatible','mdx_photo_compatible','mdx_save_outputs'):
        setattr(E,name,globals()[name])

def run(args, timeout=8, **kw):
    try: return subprocess.run(args, timeout=timeout, **kw)
    except (OSError,subprocess.TimeoutExpired): return None

def api(name,*args,stdin=None):
    if not shutil.which(name): return None
    p=run([name,*map(str,args)],timeout=5,input=stdin,text=True,capture_output=True)
    return p.stdout if p and p.returncode==0 else None

def mdx_callback(jobid): pass # Same-process result handoff; no iOS URL scheme.

def mdx_photo_access():
    # Folder permissions requested lazily for the media actually selected.
    return ui.SAF()

def mdx_photo_compatible(path,kind):
    m=E.mdx_inspect(path,kind)
    if kind=='photo': return path.suffix.lower() in ('.jpg','.jpeg','.png','.webp','.gif','.heic')
    return path.suffix.lower() in ('.mp4','.webm','.mkv','.mov') and m['codec'] in ('h264','hevc','av1','vp8','vp9','mpeg4') and m['audio_codec'] in ('','aac','opus','vorbis','mp3','ac3','eac3')

def mdx_compatible(path,kind):
    # Android original-first; do not force iOS HVC1, H.264 levels or WebP conversion.
    if mdx_photo_compatible(path,kind): return path
    if kind=='video':
        m=E.mdx_inspect(path,kind)
        if m['codec'] in ('h264','hevc','av1') and m['audio_codec'] in ('','aac'):
            tmp=path.with_name(path.stem+'.android-remux.mp4'); new=path.with_suffix('.mp4')
            if new!=path and new.exists(): return path
            try:
                p=run(['ffmpeg','-v','error','-nostdin','-y','-i',str(path),'-map','0:v:0','-map','0:a:0?','-c','copy','-movflags','+faststart',str(tmp)],timeout=180,capture_output=True)
                if p and p.returncode==0:
                    after=E.mdx_inspect(tmp,kind)
                    if all(after[k]==m[k] for k in ('width','height','codec','audio_codec','rotation','color_transfer')) and abs(after['duration']-m['duration'])<1:
                        tmp.replace(new); return new
            finally: tmp.unlink(missing_ok=True)
    # Unsupported format is retained in recovery, not silently transcoded.
    return path

def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''): h.update(block)
    return h.hexdigest()

def date_copy(source,target,kind,epoch):
    # Work on staging copy. Video uses stream copy only; JPEG EXIF is lossless.
    shutil.copyfile(source,target); ok=False
    when=dt.datetime.fromtimestamp(epoch,dt.timezone.utc)
    try:
        if kind=='photo' and target.suffix.lower() in ('.jpg','.jpeg'):
            import piexif
            ex=piexif.load(str(target)); local=when.astimezone()
            stamp=local.strftime('%Y:%m:%d %H:%M:%S').encode(); off=local.strftime('%z'); off=(off[:3]+':'+off[3:]).encode()
            ex['0th'][piexif.ImageIFD.DateTime]=stamp
            ex['Exif'][piexif.ExifIFD.DateTimeOriginal]=stamp; ex['Exif'][piexif.ExifIFD.DateTimeDigitized]=stamp
            for tag in (36880,36881,36882):
                if tag in piexif.TAGS.get('Exif',{}): ex['Exif'][tag]=off
            piexif.insert(piexif.dump(ex),str(target)); ok=True
        elif kind=='video' and target.suffix.lower() in ('.mp4','.mov'):
            tmp=target.with_name(target.stem+'.date'+target.suffix)
            try:
                p=run(['ffmpeg','-v','error','-nostdin','-y','-i',str(target),'-map','0','-c','copy','-metadata','creation_time='+when.strftime('%Y-%m-%dT%H:%M:%SZ'),'-movflags','+faststart',str(tmp)],timeout=180,capture_output=True)
                if p and p.returncode==0:
                    a=E.mdx_inspect(target,kind); b=E.mdx_inspect(tmp,kind)
                    if all(a[k]==b[k] for k in ('width','height','codec','audio_codec','rotation','color_transfer')) and abs(a['duration']-b['duration'])<1:
                        tmp.replace(target); ok=True
            finally: tmp.unlink(missing_ok=True)
    except Exception: shutil.copyfile(source,target)
    os.utime(target,(epoch,epoch))
    return ok

def mdx_save_outputs(job,manifest,outputs,failures,warnings_out,clip,bridge,started):
    storage={'build':E.MDX_BUILD,'job_id':job.name,'files':outputs,'failed':failures,'warnings':warnings_out,'clipboard':clip,'return_url':E.mdx_safe_return(manifest['mdx_url']) if E.mdx_is_shared(manifest.get('mdx_shared')) else '', 'owner':next((str(i['owner']) for i in manifest['mdx_items'] if E.USERNAME.fullmatch(str(i.get('owner','')))),'')}
    checkpoint=job/'mdx_storage.json'; folders={}
    for f in outputs:
        mode=manifest['mdx_date_mode']
        if mode=='original':
            try: dt.datetime.fromisoformat(str(f.get('published_at') or '').replace('Z','+00:00'))
            except (ValueError,TypeError,OverflowError):mode='download'; warnings_out.append({'id':f['mdx_id'],'code':'IG-DATE-UNKNOWN'})
        f.update(state='pending',saved_epoch=E.mdx_epoch(f.get('published_at'),mode),saved_date_mode=mode)
    E.mdx_json(checkpoint,storage)
    for i,f in enumerate(outputs,1):
        source=E.ROOT.parent/f['mdx_path']; marker=E.ROOT.parent/f['mdx_marker']; kind=f['mdx_kind']; k='Pictures' if kind=='photo' else 'Movies'
        E.mdx_ui_item=f'{i}/{len(outputs)} · '+('사진' if kind=='photo' else '영상'); E.mdx_ui('06 SAVE','갤러리 폴더에 저장 중')
        stage=job/('_mdx_saf_'+uuid.uuid4().hex+source.suffix); attempted=False
        try:
            if bridge is None:raise PermissionError('storage')
            if not source.is_file() or source.is_symlink() or not source.resolve().is_relative_to(job.resolve()) or not marker.resolve().is_relative_to(job.resolve()):raise ValueError('파일 경로 오류')
            if not mdx_photo_compatible(source,kind):raise E.MdxError('unsupported')
            if k not in folders:folders[k]=ui.folder(k)
            date_ok=date_copy(source,stage,kind,f['saved_epoch']); h=digest(stage); size=stage.stat().st_size
            before=E.mdx_inspect(source,kind); after=E.mdx_inspect(stage,kind)
            if any(before[x]!=after[x] for x in ('width','height','codec','audio_codec','rotation','color_transfer')):raise E.MdxError('미디어 검증 실패')
            f.update(state='in_flight',saved_sha256=h,saved_size=size,folder=folders[k]);E.mdx_json(checkpoint,storage);attempted=True
            uri=bridge.create(folders[k],source.name,ui.MIME[source.suffix.lower()])
            if not ui.safe_uri(uri,folders[k]):raise ValueError('SAF URI 오류')
            f['saved_uri']=uri;E.mdx_json(checkpoint,storage)
            bridge.write(uri,stage)
            if not bridge.verify(uri,h,size):raise E.MdxError('SAF readback mismatch')
            f['state']='saved' if date_ok else 'saved_warning';E.mdx_json(checkpoint,storage);marker.write_text('saved')
        except Exception as exc:
            f.update(state='unknown' if attempted else 'failed',code='IG-SAVE-PERMISSION' if isinstance(exc,(PermissionError,ui.Cancel)) else 'IG-SAVE-802')
        finally:stage.unlink(missing_ok=True);E.mdx_json(checkpoint,storage)
    E.mdx_ui_item='';E.mdx_resume_result(job)
    result=json.loads((job/'mdx_result.json').read_text())
    if any(x.get('state') in ('saved','saved_warning') for x in outputs):
        result['mdx_message']+='\n\n내장 저장공간 / Pictures 또는 Movies\n파일 내부에 날짜를 기록하며 갤러리 정렬 날짜는 앱에 따라 다를 수 있어요.'
    E.mdx_json(job/'mdx_result.json',result)

# Authentication: dedicated Firefox profile created by this product only.
def profile(): return E.AUTH/'firefox-profile'

def mdx_browser_cookies():
    db=profile()/'cookies.sqlite'
    if not db.is_file(): return {}
    if db.is_symlink(): raise OSError('unsafe profile')
    # SQLite read-only mode reads committed WAL without copying unrelated browser profiles.
    con=sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=3)
    try:
        rows=con.execute("SELECT name,value,host,expiry,path FROM moz_cookies WHERE (host='instagram.com' OR host='.instagram.com' OR host LIKE '%.instagram.com') AND expiry>? AND path='/'",(int(time.time()),)).fetchall()
        allowed={'sessionid','csrftoken','ds_user_id','mid','ig_did','rur','datr','dpr','wd'}
        values={}
        for name,value,host,expiry,path in sorted(rows,key=lambda r:r[2]=='.instagram.com'):
            if name in allowed and value: values[name]=value
        return values
    finally: con.close()

def free_port():
    with socket.socket() as s: s.bind(('127.0.0.1',0)); return s.getsockname()[1]

def stop(proc):
    if proc is None or proc.poll() is not None: return
    proc.terminate()
    try: proc.wait(timeout=8)
    except subprocess.TimeoutExpired: proc.kill(); proc.wait(timeout=5)

def wait_port(port,proc):
    for _ in range(80):
        if proc.poll() is not None: return False
        try:
            with socket.create_connection(('127.0.0.1',port),timeout=.15): return True
        except OSError: time.sleep(.15)
    return False

def ws_probe(port):
    # Verify HTTP upgrade and the first RFB bytes, not only the TCP listen socket.
    key=base64.b64encode(os.urandom(16)).decode()
    req=(f'GET /websockify HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n'
         'Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\n'
         f'Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Protocol: binary\r\n'
         f'Origin: http://127.0.0.1:{port}\r\n\r\n')
    with socket.create_connection(('127.0.0.1',port),timeout=5) as s:
        s.settimeout(5)
        s.sendall(req.encode('ascii'))
        with s.makefile('rb') as f:
            if b' 101 ' not in f.readline(1024): return False
            headers={}
            for _ in range(40):
                line=f.readline(4096)
                if line==b'\r\n':break
                if b':' not in line:return False
                k,v=line.split(b':',1); headers[k.lower()]=v.strip()
            expected=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest())
            if headers.get(b'sec-websocket-accept')!=expected:return False
            header=f.read(2)
            if len(header)!=2 or header[0]&15!=2 or header[1]&128:return False
            size=header[1]&127
            if size==126:size=int.from_bytes(f.read(2),'big')
            elif size==127:size=int.from_bytes(f.read(8),'big')
            if not 1<=size<=65536:return False
            return f.read(size).startswith(b'RFB ')

def browser_auth(logout=False, attempted_setup=False):
    if logout and not profile().exists(): return 'verified'
    firefox=shutil.which('firefox') or shutil.which('firefox-esr')
    xvnc=shutil.which('Xvnc')
    passwd=shutil.which('vncpasswd') or shutil.which('tigervncpasswd')
    proxy=shutil.which('websockify')
    base=Path(__file__).resolve().parent
    novnc=base/'novnc'
    if not (novnc/'vnc.html').is_file():
        previous=base.parent/'instagram-v100-alpha002'/'novnc'
        if (previous/'vnc.html').is_file():novnc=previous
    if not all((firefox,xvnc,passwd,proxy)) or not (novnc/'vnc.html').is_file():
        if not attempted_setup and ui.choose('최초 로그인에 필요한 브라우저 구성요소를 설치할까요?',['설치하기'])==0:
            subprocess.run(['bash',str(base/'setup-auth.sh')],check=True,timeout=1800)
            return browser_auth(logout,True)
        raise E.MdxError('MDX_AUTH_UI_UNAVAILABLE')
    try: existing=bool(mdx_browser_cookies().get('sessionid'))
    except (OSError,sqlite3.Error): existing=None
    if existing is not None and existing!=logout:
        return 'verified'
    profile().mkdir(mode=0o700,exist_ok=True); os.chmod(profile(),0o700)
    (profile()/'user.js').write_text('user_pref("signon.rememberSignons", false);\nuser_pref("datareporting.healthreport.uploadEnabled", false);\nuser_pref("browser.shell.checkDefaultBrowser", false);\n')
    display=next((i for i in range(91,120) if not (Path(os.environ.get('TMPDIR','/tmp'))/f'.X{i}-lock').exists()),None)
    if display is None:raise E.MdxError('MDX_AUTH_UI_UNAVAILABLE')
    rfb,web=free_port(),free_port()
    while web==rfb:web=free_port()
    password=secrets.token_urlsafe(6)[:8]; secret=E.AUTH/('vnc-'+uuid.uuid4().hex)
    p=run([passwd,'-f'],timeout=5,input=(password+'\n').encode(),capture_output=True)
    if not p or p.returncode!=0 or not p.stdout:raise E.MdxError('MDX_AUTH_UI_UNAVAILABLE')
    fd=os.open(secret,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as f:f.write(p.stdout)
    x=browser=ws=None
    stage='Xvnc'
    def note(s):print('[AUTH] '+s,flush=True)
    def fail():
        codes=' '.join(name+'='+str(proc.poll() if proc else 'not_started') for name,proc in [('Xvnc',x),('proxy',ws),('Firefox',browser)])
        note('FAIL '+stage+' '+codes)
        ui.alert('Instagram 인증 화면 연결 실패','단계: '+stage+'\n'+codes+'\n이 화면을 캡처해 제보해 주세요.')
        raise E.MdxError('MDX_AUTH_INTERRUPTED')
    try:
        note('Xvnc START')
        x=subprocess.Popen([xvnc,':'+str(display),'-localhost','yes','-rfbport',str(rfb),'-SecurityTypes','VncAuth','-PasswordFile',str(secret),'-geometry','720x1100','-depth','24','-nolisten','tcp'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if not wait_port(rfb,x):fail()
        note('Xvnc PASS')
        stage='websockify'
        ws=subprocess.Popen([proxy,'--web',str(novnc),'127.0.0.1:'+str(web),'127.0.0.1:'+str(rfb)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if not wait_port(web,ws):fail()
        note('websockify PASS')
        stage='WebSocket/RFB'
        for _ in range(3):
            try:
                if ws_probe(web):break
            except (OSError,ValueError):pass
            time.sleep(.5)
        else:fail()
        note('WebSocket/RFB PASS')
        stage='Firefox'
        env=dict(os.environ,DISPLAY=':'+str(display),MOZ_ENABLE_WAYLAND='0')
        browser=subprocess.Popen([firefox,'--no-remote','--profile',str(profile()),'--kiosk','https://www.instagram.com/' if logout else 'https://www.instagram.com/accounts/login/'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        time.sleep(2)
        if browser.poll() is not None:fail()
        note('Firefox RUNNING')
        # Pin every connection setting to this ephemeral local instance.
        url=f'http://127.0.0.1:{web}/vnc.html?autoconnect=1&resize=scale&encrypt=0&host=127.0.0.1&port={web}&path=websockify&reconnect=1'
        ui.alert('Instagram 공식 로그인 화면','연결 암호: '+password+'\nInstagram 비밀번호가 아니에요.\n브라우저에서 인증을 마치면 자동 확인해요. 최근 앱에서 Termux로 돌아오세요.')
        stage='Open Chrome'
        p=run(['termux-open-url',url],timeout=15,capture_output=True)
        if not p or p.returncode!=0:fail()
        # No competing termux-dialog while Chrome is in the foreground.
        stage='Browser session'
        note('WAIT_LOGIN (10 minutes maximum; Ctrl+C cancels)')
        deadline=time.monotonic()+600
        while time.monotonic()<deadline:
            if any(proc.poll() is not None for proc in (x,ws,browser)):fail()
            try:present=bool(mdx_browser_cookies().get('sessionid'))
            except (OSError,sqlite3.Error):present=None
            if present is not None and present!=logout:
                note('SESSION PASS');return 'verified'
            time.sleep(1)
        note('TIMEOUT');return 'cancel'
    except KeyboardInterrupt:return 'cancel'
    finally:
        stop(browser);stop(ws);stop(x);secret.unlink(missing_ok=True)

class MdxSessionManager:
    @staticmethod
    def generation():
        try:
            obj=json.loads(E.AUTH_STATE.read_text()); gen=str(obj.get('generation',''))
            if obj.get('connected') and E.JOB_ID.fullmatch(gen) and not E.AUTH_PENDING.exists() and mdx_browser_cookies().get('sessionid'): return gen
        except (OSError,ValueError,sqlite3.Error): pass
        return ''
    @classmethod
    def connected(cls): return bool(cls.generation())
    @classmethod
    def loader(cls):
        generation=cls.generation()
        if not generation: raise E.MdxError('MDX_AUTH_REQUIRED')
        loader,status=E.mdx_browser_verified_loader()
        if loader is None: raise E.MdxError('MDX_AUTH_REQUIRED' if status=='NO_SESSION' else 'MDX_AUTH_CONNECTOR_UNAVAILABLE')
        loader._mdx_connection_generation=generation; return loader
    @staticmethod
    def action(job,logout=False):
        E.mdx_json(E.AUTH_PENDING,{'operation':'logout' if logout else 'login','started_at':time.time()})
        try: outcome=browser_auth(logout)
        finally: E.AUTH_PENDING.unlink(missing_ok=True)
        if outcome=='cancel': E.mdx_report(job,'auth_cancelled','취소했어요.'); return
        if outcome!='verified': raise E.MdxError('MDX_AUTH_LOGIN_FAILED')
        E.mdx_json(E.AUTH_STATE,{'schema':3,'connected':not logout,'generation':uuid.uuid4().hex if not logout else ''})
        E.mdx_report(job,'auth_finished','Instagram '+('로그아웃을 확인했어요.' if logout else '로그인 연결을 확인했어요. 실제 미디어 접근은 Instagram이 확인해요.'))
