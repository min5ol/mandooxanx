#!/usr/bin/env python3
"""MDX 007: compare user-observed official web access and anonymous engine scan."""
import contextlib, hashlib, io, json, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path
from urllib.parse import urlsplit
os.umask(0o077)
BASE=Path(__file__).resolve().parent
REPORT=BASE/'report.json'
R={'probe':'mdx-native-auth-007','scope':'public post metadata only','credentials_collected':False,'samples':[]}
def save():
    p=REPORT.with_suffix('.tmp');p.write_text(json.dumps(R,ensure_ascii=False,indent=2)+'\n');p.replace(REPORT)
def run(args,timeout=10,**kw):
    try:return subprocess.run(args,timeout=timeout,capture_output=True,**kw)
    except (OSError,subprocess.TimeoutExpired):return None
def choose(title,values):
    p=run(['termux-dialog','radio','-t',title,'-v',','.join(values)],timeout=300,text=True)
    if not p or p.returncode:return None
    try:
        d=json.loads(p.stdout);i=d.get('index')
        if d.get('code')== -1 and type(i)==int and 0<=i<len(values):return i
        if d.get('text') in values and d.get('code')==-1:return values.index(d['text'])
    except (TypeError,ValueError):pass
    return None
def canonical(raw):
    for u in re.findall(r'https://[^\s<>"\']+',raw):
        try:
            p=urlsplit(u)
            if p.hostname not in ('instagram.com','www.instagram.com','m.instagram.com') or p.username or p.password or p.port not in (None,443):continue
            m=re.fullmatch(r'/(p|reel|reels|tv)/([A-Za-z0-9_-]{5,64})/?',p.path)
            if m:return 'https://www.instagram.com/'+m[1]+'/'+m[2]+'/'
        except ValueError:pass
    return None
def ask_url():
    p=run(['termux-dialog','text','-t','공개 게시물 또는 릴스 링크','-i','https://www.instagram.com/p/.../'],timeout=300,text=True)
    if p and p.returncode==0:
        try:
            d=json.loads(p.stdout)
            if d.get('code')==-1:return canonical(str(d.get('text','')))
        except ValueError:pass
    return None
def worker(url):
    # Import the installed engine under an isolated HOME; use anonymous loader only.
    # No access to real auth state, browser profiles or cookies.
    import engine as e
    e.mdx_ui=lambda *a,**k:None
    e.mdx_debug=lambda *a,**k:None
    result={'engine_build':e.MDX_BUILD,'route':'existing anonymous engine'}
    try:
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            loader=e.mdx_loader(False)
            items,_=e.mdx_enumerate(loader,url,'')
        result.update(state='PASS',count=len(items),photos=sum(x.get('kind')=='photo' for x in items),videos=sum(x.get('kind')=='video' for x in items),candidate_counts=[sum(e.mdx_media_url_ok(c.get('url')) for c in x.get('candidates',[])) for x in items],routes=list(e.MDX_SCAN_ROUTES))
    except Exception as exc:
        result.update(state='FAIL',code=e.mdx_scan_error_code(exc),exception=type(exc).__name__,routes=list(e.MDX_SCAN_ROUTES))
    print(json.dumps(result))
def engine_run(url):
    install=Path.home()/'mdx_studio'/'mdx_installers'
    for tag in ('alpha003','alpha002'):
        root=install/('instagram-v100-'+tag)
        exe=root/'venv'/'bin'/'python'
        if exe.is_file() and (root/'engine.py').is_file() and (root/'installed').is_file():break
    else:return {'state':'ENGINE_NOT_INSTALLED'}
    with tempfile.TemporaryDirectory(prefix='mdx007-',dir=BASE) as d:
        env=dict(os.environ,HOME=d,PYTHONPATH=str(root),PYTHONDONTWRITEBYTECODE='1')
        p=run([str(exe),str(Path(__file__).resolve()),'--worker',url],timeout=100,env=env,cwd=d,text=True)
        if not p:return {'state':'TIMEOUT_OR_START_ERROR'}
        if p.returncode:return {'state':'WORKER_ERROR','exit':p.returncode}
        try:return json.loads(p.stdout)
        except ValueError:return {'state':'INVALID_WORKER_RESULT'}
def main():
    print('MANDOO STUDIO | NATIVE AUTH PROBE 007',flush=True)
    try:
        for i in range(2):
            if i and choose('다른 유형의 공개 게시물도 검사할까요?',['계속','종료'])!=0:break
            if choose('공개되어 있고 저장 권한이 있는 게시물만 검사합니다.',['진행','취소'])!=0:break
            url=ask_url()
            if not url:
                print('정상 게시물/릴스 주소가 없어요. 공유 리디렉션 대신 공식 웹 주소를 입력하세요.',flush=True)
                break
            sample={'type':'reel' if '/reel' in url or '/tv/' in url else 'post'}
            # The user checks the same URL independently in their already authenticated official browser.
            # No browser cookies or browser page contents are accessed.
            observed=choose('같은 게시물을 Chrome 공식 웹에서 직접 확인했나요?',['사진 또는 영상 정상 표시','로그인 필요','앱 이동 또는 미확인','게시물 접근 불가'])
            sample['browser_observation']=['visible','login_required','unknown','unavailable'][observed] if observed is not None else 'not_reported'
            print('공개 메타데이터 조회 중 (로그인 세션 사용 안 함)',flush=True)
            sample['engine']=engine_run(url)
            R['samples'].append(sample);save()
            print(json.dumps(sample,ensure_ascii=False,indent=2),flush=True)
            # Never continue probing after authentication or access restrictions or rate limits.
            if sample['engine'].get('code') in ('IG-AUTH-201','IG-AUTH-202','IG-ACCESS-403','IG-RATE-429'):break
    except (KeyboardInterrupt,Exception) as exc:R['interrupted']=type(exc).__name__
    finally:
        R['authenticated_engine']='NOT_TESTED';R['automatic_authenticated_extraction']='NOT_TESTED'
        save();print('\n'+REPORT.read_text(),flush=True)
        p=run(['termux-clipboard-set'],input=REPORT.read_bytes()) if shutil.which('termux-clipboard-set') else None
        print('결과 복사 완료' if p and p.returncode==0 else '결과 복사 실패',flush=True)
if __name__=='__main__':
    if len(sys.argv)==3 and sys.argv[1]=='--worker':worker(sys.argv[2])
    else:main()
