#!/usr/bin/env python3
"""MANDOO STUDIO / Instagram for Android, same-process Shortcuts callback port."""
import os,sys,fcntl,html,json,re,shutil,subprocess,time,uuid,urllib.parse,urllib.request,base64,http.server,secrets
from pathlib import Path
os.umask(0o077)
import engine as e
import android as a
VERSION_CODE=1000000
LINK=re.compile(r'https://(?:(?:www|m)\.)?instagram\.com/[^\s<>"\']+|https://(?:www\.)?instagr\.am/[^\s<>"\']+',re.I)

from mdx_ui import Cancel, choose, ask as read_text, alert, select_many
INSTALL_URL='https://min5ol.github.io/mandooxanx/android/instagram/preview/'
UPDATE_URL=INSTALL_URL+'updates.json'
REVISION=2

def clipboard_get():
    s=a.api('termux-clipboard-get')
    return s.strip() if s and s.strip() else read_text('Instagram 링크를 붙여넣어 주세요.')

def copy_text(value):
    if not value:return True
    return a.api('termux-clipboard-set',stdin=value) is not None

def open_url(url):
    a.run(['termux-open-url',url],timeout=15,capture_output=True)

def update_candidate(v):
    if not isinstance(v,dict) or v.get('schema')!=1 or v.get('product')!='instagram_downloader' or v.get('platform')!='android' or v.get('channel')!='preview' or v.get('install_url')!=INSTALL_URL:return None
    version=v.get('version',''); code=v.get('version_code'); rev=v.get('revision')
    if not isinstance(version,str) or not re.fullmatch(r'\d{1,3}\.\d{1,3}\.\d{1,3}',version) or type(code) is not int or type(rev) is not int:return None
    x,y,z=map(int,version.split('.'))
    if code!=x*1000000+y*1000+z or not 1<=rev<=999 or (code,rev)<=(VERSION_CODE,REVISION):return None
    return version

def check_update():
    try:
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,*args,**kwargs):return None
        with urllib.request.build_opener(NoRedirect).open(UPDATE_URL,timeout=3) as r:
            v=json.loads(r.read(64*1024))
        version=update_candidate(v)
        if not version:return
        if choose('새 버전 v'+version+'이 있어요. 지금 업데이트할까요?',['업데이트하기','나중에'])==0:
            open_url(INSTALL_URL);raise Cancel
    except Cancel:raise
    except Exception:pass

def job_new(request):
    j=e.JOBS/uuid.uuid4().hex; j.mkdir(mode=0o700)
    (j/'mdx_debug.log').touch(); e.mdx_active_job=j; e.mdx_active_request=request; e.MDX_SCAN_ROUTES.clear()
    e.mdx_json(j/'mdx_request.json',request)
    return j

def read_result(job):
    result=json.loads((job/'mdx_result.json').read_text())
    if result.get('mdx_schema')!=1 or result.get('mdx_job_id')!=job.name: raise e.MdxError('잘못된 작업 번호예요.')
    return result

def op(request,job=None):
    mode=request['mdx_operation']; job=job or job_new(request)
    e.mdx_active_job=job; e.mdx_active_request=request
    if mode=='download': e.mdx_json(job/'mdx_download_request.json',request)
    try:
        if mode=='scan': e.mdx_prepare_scan(request,job)
        elif mode=='download':
            if (job/'mdx_storage.json').exists(): e.mdx_resume_result(job)
            else:
                m=json.loads((job/'mdx_manifest.json').read_text())
                if m.get('mdx_authenticated') and (not a.MdxSessionManager.connected() or m.get('mdx_auth_generation')!=a.MdxSessionManager.generation()): raise e.MdxError('MDX_AUTH_CHANGED')
                loader=a.MdxSessionManager.loader() if m.get('mdx_authenticated') else e.mdx_loader(False)
                e.mdx_download(loader,request,job)
        elif mode in ('login','logout'): a.MdxSessionManager.action(job,mode=='logout')
        elif mode=='cleanup':
            size,n=e.mdx_cleanup_cache(active=job,manual=True); e.mdx_report(job,'settings_complete',f'캐시 정리 완료\n\n정리한 작업 {n}개 · {e.mdx_byte_text(size)} 확보\n저장 실패 및 확인 필요 파일은 유지했어요.')
        elif mode=='reset_settings':
            e.SETTINGS.unlink(missing_ok=True); e.mdx_report(job,'settings_complete','항상 설정을 초기화했어요. Instagram 웹 로그인은 변경하지 않아요.')
        else: raise e.MdxError('알 수 없는 작업 명령이에요.')
    except Cancel: raise
    except Exception as exc: e.mdx_error_report(job,exc,mode,type(exc).__name__)
    return job,read_result(job)

def show_result(result,job):
    status=result.get('mdx_status'); msg=result.get('mdx_message',''); title,_,body=msg.partition('\n')
    if status=='saved_complete' and (result.get('mdx_saved_photo',0)+result.get('mdx_saved_video',0)):
        if not copy_text(result.get('mdx_clipboard','')):body+='\n\n설명 및 링크를 복사하지 못했어요.'
        if not result.get('mdx_failed_count') and not result.get('mdx_unknown_count'):
            (job/'mdx_callback_ack.txt').write_text('ack'); e.mdx_cleanup_cache()
    alert(title or '작업 결과',body.strip())
    if status=='error' or (status=='saved_complete' and (result.get('mdx_failed_count') or result.get('mdx_unknown_count'))):
        try:
            if choose('오류 제보 정보를 복사할까요?',['제보 정보 복사','닫기'])==0:
                alert('제보 정보를 복사했어요.' if copy_text(result.get('mdx_support_report','')) else '제보 정보를 복사하지 못했어요.')
        except Cancel:pass
    if status=='saved_complete' and result.get('mdx_return_url'):open_url(result['mdx_return_url'])

def input_menu():
    while True:
        print('Instagram 연결: '+('세션 있음' if a.MdxSessionManager.connected() else '연결되지 않음'))
        c=choose('인스타그램 링크가 없어요. 무엇을 할까요?',['복사한 링크로 다운로드','링크 직접 입력','계정 스토리 찾기','계정 프로필 사진 저장','Instagram 로그인','Instagram 로그아웃','다운로드 캐시 정리','항상 설정 초기화'])
        if c==0: return clipboard_get()
        if c==1: return read_text('저장할 인스타그램 링크를 입력해주세요.')
        if c in (2,3):
            username=read_text(('스토리를' if c==2 else '프로필 사진을')+' 저장할 Instagram 계정 아이디를 입력해 주세요.').lstrip('@')
            if not e.mdx_profile_username(username): alert('올바른 Instagram 계정 아이디를 입력해 주세요.'); continue
            return 'https://www.instagram.com/'+('stories/' if c==2 else '')+username+'/'
        job,result=op({'mdx_operation':('login','logout','cleanup','reset_settings')[c-4]}); show_result(result,job)
        return None # Same as iOS: finish the selected management operation.

def date_choice(url):
    if e.mdx_profile_name(url): return 'download'
    if e.mdx_settings().get('date','ask') in ('original','download'): return 'auto'
    i=choose('사진 및 동영상의 저장 날짜를 선택해 주세요.',['원본 게시 날짜','다운로드 날짜','항상 원본 게시 날짜','항상 다운로드 날짜'])
    return ('original','download','always_original','always_download')[i]

def text_picker(items):return select_many(items)

def preview_picker(items):
    # Local, one-shot, random path. Only already-generated preview images, not media URLs.
    token=secrets.token_urlsafe(24); picked=[]; done=False
    cards=[]
    for item in items:
        key=item['id']; data=item.get('preview_b64',''); pic=''
        if not e.MEDIA_ID.fullmatch(key):raise ValueError('미리보기 항목 번호 오류')
        if data and isinstance(data,str) and len(data)<4*1024*1024:
            try: decoded=base64.b64decode(data,validate=True); assert decoded.startswith(b'\xff\xd8'); pic='<img src="data:image/jpeg;base64,'+data+'" alt="미리보기">'
            except Exception: pass
        if not pic: pic='<div class="placeholder">미리보기 없음</div>'
        cards.append(f'<label>{pic}<span><input type="checkbox" name="id" value="{key}"> {key} · {"사진" if item["kind"]=="photo" else "영상"}</span></label>')
    page='''<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>인스타 미디어 다운로드</title><style>body{margin:0;padding:24px 18px;background:#f9f7f5;color:#222;font:15px system-ui,sans-serif}small{font-size:10px;letter-spacing:.2em;color:#9b3460}h1{font-size:23px;letter-spacing:-.05em;margin:10px 0 20px}.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}label{background:white;border:1px solid #e0d9d7;border-radius:8px;overflow:hidden}label:has(input:checked){outline:2px solid #e45f8b}img,.placeholder{width:100%;aspect-ratio:1;object-fit:contain;background:#eee;display:grid;place-items:center}span{display:block;padding:12px;font-size:13px}input{accent-color:#c64b78}footer{position:sticky;bottom:0;display:flex;gap:8px;background:#f9f7f5;padding:15px 0}button{font:600 15px system-ui;padding:13px;border:0;border-radius:6px;background:#222;color:white;flex:1}button[value=cancel]{background:#e8e3e1;color:#333}</style><small>MANDOO STUDIO / INSTAGRAM</small><h1>저장할 항목을 선택하세요.</h1><form method="post"><div class="grid">'''+''.join(cards)+'''</div><footer><button name="action" value="cancel">취소</button><button name="action" value="save">선택 완료</button></footer></form></html>'''
    class Handler(http.server.BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(5)
            super().setup()
        def log_message(self,*args): pass
        def reply(self,code,body):
            raw=body.encode(); self.send_response(code); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Content-Length',str(len(raw))); self.send_header('Cache-Control','no-store'); self.send_header('Referrer-Policy','no-referrer'); self.send_header('Content-Security-Policy',"default-src 'none'; img-src data:; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"); self.end_headers(); self.wfile.write(raw)
        def do_GET(self):
            if self.path!='/'+token: return self.reply(404,'Not found')
            self.reply(200,page)
        def do_POST(self):
            nonlocal done,picked
            if self.path!='/'+token: return self.reply(404,'Not found')
            try: length=int(self.headers.get('Content-Length','0'))
            except ValueError: length=0
            if not 0<length<16384: return self.reply(400,'Invalid')
            data=urllib.parse.parse_qs(self.rfile.read(length).decode('utf-8')); valid={i['id'] for i in items}; selected=set(data.get('id',[]))
            if data.get('action')==['cancel']: done=True; return self.reply(200,'취소했어요. 최근 앱에서 Termux로 돌아가세요.')
            if not selected or not selected<=valid or data.get('action')!=['save']: return self.reply(400,'항목을 선택하세요. 뒤로 가서 다시 선택해 주세요.')
            picked=[i['id'] for i in items if i['id'] in selected]; done=True; self.reply(200,'선택 완료! 최근 앱에서 Termux로 돌아가세요.')
    with http.server.HTTPServer(('127.0.0.1',0),Handler) as server:
        server.timeout=.5; url=f'http://127.0.0.1:{server.server_port}/{token}'
        print('미리보기 선택 화면을 열어요. 선택 후 Termux로 돌아오세요.\n'+url)
        open_url(url); deadline=time.monotonic()+180
        while not done and time.monotonic()<deadline: server.handle_request()
    if done and not picked: raise Cancel
    if not done: print('미리보기 시간이 만료됐어요. 번호 선택으로 이동합니다.'); return text_picker(items)
    return ','.join(picked)

def selection(result):
    items=result['mdx_items']; chosen='all'
    if len(items)>1:
        focus=result.get('mdx_story_focus_item','')
        if result.get('mdx_story_scope')=='story' and focus and focus in {i['id'] for i in items}:
            c=choose('어떤 스토리를 저장할까요?',['현재 스토리 저장','전체 스토리 저장','선택하여 저장'])
            if c==0: chosen=focus
            elif c==2: chosen=None
        elif choose(f'미디어 {len(items)}개를 찾았어요.\n저장할 항목을 선택해 주세요.',['전체 저장','선택하여 저장'])==1: chosen=None
        if chosen is None:
            chosen=preview_picker(items)
    music='photo_only'
    # The iOS B zone gates this menu on total music_count, not selected subset.
    if result.get('mdx_music_count',0)>0:
        c=choose('사진 기반 미디어의 저장 형식을 선택해 주세요.\n\n원본 사진이나 음원 미제공 시 해당 항목만 실패할 수 있어요.',['원본 사진으로 저장','가능하면 음악 포함된 MP4','사진 및 음악 포함 영상 모두 저장'])
        music=('photo_only','with_audio','both')[c]
    return chosen,music

def workflow(raw):
    check_update()
    # Gate cleans eligible acknowledged jobs; does not launch a browser implicitly.
    try: e.mdx_cleanup_cache()
    except OSError: pass
    if e.AUTH_PENDING.exists():
        e.mdx_json(e.AUTH_STATE,{'schema':3,'connected':False})
        e.AUTH_PENDING.unlink(missing_ok=True)
    shared=bool(raw); raw=raw if shared else input_menu()
    if raw is None:return
    matches=list(dict.fromkeys(LINK.findall(raw)))
    if len(matches)!=1: alert('올바른 Instagram 링크를 입력해 주세요.','게시물, 릴스, 스토리, 하이라이트, 프로필 링크를 하나씩 공유해 주세요.'); return
    url=matches[0].rstrip('.,);]')
    # Resolve canonical link inside the original engine; use raw profile detection for date menu only.
    date=date_choice(url)
    req={'mdx_operation':'scan','mdx_url':url,'mdx_save_mode':'all','mdx_date_mode':date,'mdx_music_mode':'photo_only','mdx_selected':'all','mdx_shared':'yes' if shared else 'no'}
    job,result=op(req)
    if result['mdx_status']!='scan_ready':
        show_result(result,job)
        return
    selected,music=selection(result)
    req={'mdx_operation':'download','mdx_job_id':job.name,'mdx_selected':selected,'mdx_music_mode':music}
    job,result=op(req,job); show_result(result,job)

def main():
    if len(sys.argv)>1 and sys.argv[1]=='--doctor':
        import importlib.metadata
        print('MANDOO STUDIO | Instagram\nversion='+e.MDX_VERSION+'\nbuild='+e.MDX_BUILD)
        for pkg in ('instaloader','gallery-dl','yt-dlp','piexif'):
            try: print(pkg+'='+importlib.metadata.version(pkg))
            except importlib.metadata.PackageNotFoundError: print(pkg+'=MISSING')
        for cmd in ('ffmpeg','ffprobe','termux-open-url','termux-clipboard-get','termux-saf-create','firefox','firefox-esr','Xvnc','websockify'): print(cmd+'='+('FOUND' if shutil.which(cmd) else 'MISSING'))
        print('storage=SAF'); print('session_marker='+('PRESENT' if a.MdxSessionManager.connected() else 'NONE')); return
    try:
        with (e.ROOT/'mdx_busy.lock').open('a+') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            print('\n  MANDOO STUDIO  /  INSTAGRAM\n  인스타 미디어 다운로드  v'+e.MDX_VERSION+'\n  더 적게 누르고, 더 많이 즐기기.\n')
            workflow(' '.join(sys.argv[2:] if sys.argv[1:2]==['--share'] else sys.argv[1:]))
    except (Cancel,KeyboardInterrupt,EOFError): print('\n취소했어요.')
    except BlockingIOError: print('현재 다른 Instagram 작업이 실행 중이에요.')
    except Exception as exc:
        job=job_new({'mdx_operation':'entry'}); e.mdx_error_report(job,exc,'entry',type(exc).__name__); show_result(read_result(job),job)

if __name__=='__main__': main()
