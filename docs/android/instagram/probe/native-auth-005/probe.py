#!/usr/bin/env python3
"""MDX native auth probe 005. Official browser navigation and synthetic loopback test."""
import http.server, json, os, re, secrets, shutil, subprocess, time, urllib.request
from pathlib import Path
from urllib.parse import parse_qs
from http.cookies import SimpleCookie

os.umask(0o077)
BASE=Path(__file__).resolve().parent
REPORT=BASE/'report.json'
report={'probe':'mdx-native-auth-005','build':'005','scope':'official browser navigation and synthetic loopback','credentials_collected':False,'checks':{}}
def write():
    temp=REPORT.with_suffix('.tmp')
    temp.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    temp.replace(REPORT)
def log(key,value):
    report['checks'][key]=value
    write()
    print(key+' = '+json.dumps(value,ensure_ascii=False),flush=True)
def run(args,timeout=8):
    try:
        p=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
        return p.returncode,p.stdout,p.stderr
    except (OSError,subprocess.TimeoutExpired):
        return None,'',''
def inventory():
    rc,out,_=run(['getprop','ro.build.version.sdk'])
    log('android_sdk',out.strip() if rc==0 and out.strip().isdigit() else 'UNKNOWN')
    rc,out,_=run(['termux-info'],15)
    # Only selected application version fields, not paths, repo URLs or account data.
    version={}
    for line in out.splitlines():
        if re.match(r'^TERMUX_(VERSION|APK_RELEASE|APP__VERSION_NAME|APP__VERSION_CODE)=',line):
            k,v=line.split('=',1)
            if re.fullmatch(r'[A-Za-z0-9._-]{1,80}',v.strip()):version[k]=v.strip()
    log('termux_version',version)
    prefix=Path(os.environ.get('PREFIX','/data/data/com.termux/files/usr'))
    log('native_commands',{k:bool(shutil.which(k)) for k in ('termux-open-url','termux-dialog','termux-webview','termux-browser','termux-gui','termux-x11')})
    rc,out,err=run(['termux-dialog','-h'])
    lines=(out+'\n'+err).lower()
    log('dialog_webview_mentioned',bool(re.search(r'\bwebview\b',lines)))
    # Package manager query only: never launch a guessed internal activity.
    rc,out,err=run(['/system/bin/cmd','package','query-activities','--brief','-a','android.intent.action.VIEW','-c','android.intent.category.BROWSABLE','-d','https://example.com/','-p','com.termux'])
    if rc==0:
        matches=sorted(set(re.findall(r'com\.termux/[A-Za-z0-9_.$]+',out)))
        log('termux_https_activities',{'status':'OK','components':matches})
    else:log('termux_https_activities',{'status':'QUERY_UNAVAILABLE','exit':rc})

def browser_test():
    nonce=secrets.token_urlsafe(24)
    marker=secrets.token_urlsafe(24)
    form_token=secrets.token_urlsafe(32)
    cookie='mdx_probe_'+secrets.token_hex(8)
    path='/'+nonce
    state={'opened':False,'first_callback':False,'second_callback':False,'synthetic_cookie_roundtrip':False}
    def form(label):
        return '<form method="post"><input type="hidden" name="token" value="'+form_token+'"><p>공식 웹 화면에서 확인한 상태를 선택해 주세요.</p><label><input type="radio" name="answer" value="signed_in" required> 로그인 상태</label><br><label><input type="radio" name="answer" value="signed_out"> 로그인되지 않음</label><br><label><input type="radio" name="answer" value="app_or_unknown"> 앱으로 이동했거나 확인 불가</label><button>'+label+'</button></form>'
    def official(url,label):
        return '<p>앱 자동 연결을 피하기 위해 링크 대신 주소를 직접 입력합니다.</p><p>아래 주소를 길게 눌러 복사하세요.</p><textarea readonly rows="2" style="width:100%;font-size:16px;box-sizing:border-box">'+url+'</textarea><p>Chrome의 새 탭을 열고 주소창에 붙여넣은 뒤 이동하세요. 앱 열기 제안은 취소하고 공식 웹 탭에서만 로그인하세요. 확인 후 이 테스트 탭으로 돌아오세요.</p>'
    def document(title,body):
        return ('<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>MDX Probe 005</title><style>body{font:16px/1.65 system-ui,sans-serif;background:#faf8f7;color:#222;margin:0;padding:32px 24px}main{max-width:420px;margin:auto}small{color:#b83c65;font-weight:700;letter-spacing:.12em}h1{font-size:29px;letter-spacing:-.055em}button{display:block;width:100%;padding:15px;border:0;border-radius:7px;background:#222;color:#fff;font:inherit;margin-top:24px}</style><main><small>MANDOO STUDIO / RESEARCH</small><h1>'+title+'</h1>'+body+'</main></html>')
    class Handler(http.server.BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(5);super().setup()
        def log_message(self,*args):pass
        def reply(self,code,body,set_cookie=None):
            b=body.encode();self.send_response(code)
            self.send_header('Content-Type','text/html; charset=utf-8')
            self.send_header('Content-Length',str(len(b)))
            self.send_header('Cache-Control','no-store')
            self.send_header('Referrer-Policy','same-origin')
            self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
            if set_cookie:self.send_header('Set-Cookie',set_cookie)
            self.end_headers();self.wfile.write(b)
        def valid(self):
            return self.headers.get('Host')==f'127.0.0.1:{self.server.server_port}'
        def has_cookie(self):
            try:
                c=SimpleCookie();c.load(self.headers.get('Cookie',''))
                return cookie in c and secrets.compare_digest(c[cookie].value,marker)
            except Exception:return False
        def do_GET(self):
            if not self.valid():return self.reply(400,'Invalid host')
            if self.path==path+'/client-check':
                return self.reply(200,'present' if self.has_cookie() else 'absent')
            if self.path==path+'/first' and not state['first_callback']:
                state['opened']=True
                return self.reply(200,document('1차 · 공식 웹 로그인',official('https://www.instagram.com/accounts/login/','Instagram 공식 로그인 열기')+form('1차 화면 확인')),f'{cookie}={marker}; Path={path}; HttpOnly; SameSite=Strict; Max-Age=1800')
            if self.path==path+'/second' and state['first_callback']:
                return self.reply(200,document('2차 · 로그인 유지 확인',official('https://www.instagram.com/','Instagram 공식 웹 다시 열기')+form('2차 화면 확인')))
            return self.reply(404,'Not found')
        def do_POST(self):
            origin=self.headers.get('Origin')
            expected=f'http://127.0.0.1:{self.server.server_port}'
            classification='same_origin' if origin==expected else 'missing' if origin is None else 'null' if origin=='null' else 'other'
            log('post_origin_'+('first' if self.path==path+'/first' else 'second'),classification)
            if not self.valid() or classification=='other' or self.headers.get('Sec-Fetch-Site')=='cross-site':
                return self.reply(403,'Invalid request origin')
            if self.path not in (path+'/first',path+'/second'):
                return self.reply(404,'Not found')
            if self.headers.get('Content-Type','').split(';',1)[0].strip()!='application/x-www-form-urlencoded':
                return self.reply(415,'Invalid form')
            try:
                size=int(self.headers.get('Content-Length','0'))
                if not 1<=size<=1024:raise ValueError()
                data=parse_qs(self.rfile.read(size).decode('ascii'),strict_parsing=True,max_num_fields=2)
                value=data.get('token',[])
                if len(value)!=1 or not secrets.compare_digest(value[0],form_token):raise ValueError()
                answer=data.get('answer',[])
                if len(answer)!=1 or answer[0] not in ('signed_in','signed_out','app_or_unknown'):raise ValueError()
            except (ValueError,UnicodeError):
                log('form_token_valid',False)
                return self.reply(403,'Invalid form token')
            log('form_token_valid',True)
            if self.path==path+'/first' and state['opened'] and not state['first_callback']:
                state['first_callback']=True
                log('instagram_first_user_observed',answer[0])
                log('first_cookie_present',self.has_cookie())
                return self.reply(200,document('1차 확인 완료','<p>브라우저가 다시 열리면 2차 화면 확인을 눌러 주세요. 자동으로 열리지 않으면 <a href="'+path+'/second">2차 화면 열기</a>를 누르세요.</p>'))
            if self.path==path+'/second' and state['first_callback']:
                state['second_callback']=True
                log('instagram_second_user_observed',answer[0])
                state['synthetic_cookie_roundtrip']=self.has_cookie()
                return self.reply(200,document('테스트 완료','<p>최근 앱에서 Termux로 돌아와 결과를 확인해 주세요.</p>'),f'{cookie}=; Path={path}; HttpOnly; SameSite=Strict; Max-Age=0')
            return self.reply(404,'Not found')
    with http.server.HTTPServer(('127.0.0.1',0),Handler) as server:
        server.timeout=.5
        origin=f'http://127.0.0.1:{server.server_port}'
        rc,_,_=run(['termux-open-url',origin+path+'/first'],15)
        log('open_first_exit',rc)
        end=time.monotonic()+600
        while not state['first_callback'] and time.monotonic()<end:server.handle_request()
        if state['first_callback']:
            rc,_,_=run(['termux-open-url',origin+path+'/second'],15)
            log('open_second_exit',rc)
            end=time.monotonic()+600
            while not state['second_callback'] and time.monotonic()<end:server.handle_request()
        for k,v in state.items():log(k,v)
        # Independent HTTP client checks the synthetic cookie only, while server still lives.
        if state['first_callback']:
            import threading
            t=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.1},daemon=True);t.start()
            try:
                opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(origin+path+'/client-check',timeout=5) as response:
                    log('independent_client_synthetic_cookie',response.read(32).decode())
            except Exception as exc:log('independent_client_synthetic_cookie',type(exc).__name__)
            finally:server.shutdown();t.join(timeout=4)
        log('termux_instagram_session','NOT_AVAILABLE_FROM_THIS_BROWSER_CALLBACK')
    log('instagram_browser_auth','USER_OBSERVED_ONLY')
    log('instagram_engine_auth','NOT_TESTED')
    log('native_webview','NOT_PROVEN')

def main():
    print('MANDOO STUDIO | NATIVE AUTH PROBE 005',flush=True)
    try:
        inventory()
        browser_test()
    except (Exception,KeyboardInterrupt) as e:
        log('interrupted',type(e).__name__)
    finally:
        write()
        print('\n'+REPORT.read_text(),flush=True)
        if shutil.which('termux-clipboard-set'):
            try:
                p=subprocess.run(['termux-clipboard-set'],input=REPORT.read_text(),text=True,capture_output=True,timeout=10)
                print('결과 복사 완료' if p.returncode==0 else '결과 복사 실패',flush=True)
            except (OSError,subprocess.TimeoutExpired):pass
if __name__=='__main__':main()
