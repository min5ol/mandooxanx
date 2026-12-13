#!/usr/bin/env python3
"""MDX probe 003: isolated, synthetic headless renderer test; no login."""
import http.server, json, os, re, secrets, shutil, signal, struct, subprocess, tempfile, threading, time
from pathlib import Path
from http.cookies import SimpleCookie

os.umask(0o077)
BASE=Path(__file__).resolve().parent
REPORT=BASE/'report.json'
report={'probe':'mdx-native-auth-003','scope':'local synthetic renderer only','credentials_used':False,'engines':{},'packages':{}}
def save():
    t=REPORT.with_suffix('.tmp')
    t.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    t.replace(REPORT)
def out(k,v):
    print(k+' = '+json.dumps(v,ensure_ascii=False),flush=True)
def cmd(args,timeout=10):
    try:
        p=subprocess.run(args,text=True,capture_output=True,timeout=timeout)
        return p.returncode,p.stdout
    except (OSError,subprocess.TimeoutExpired):return None,''
def candidate(name):
    rc,s=cmd(['apt-cache','policy',name])
    fields={}
    for k in ('Installed','Candidate'):
        m=re.search(r'^\s*'+k+r':\s*(\S+)',s,re.M)
        fields[k.lower()]=m.group(1) if m else None
    return fields
def process(args,env):
    p=None
    try:
        with tempfile.TemporaryFile() as err:
            p=subprocess.Popen(args,env=env,stdout=subprocess.DEVNULL,stderr=err,start_new_session=True)
            try:rc=p.wait(timeout=50)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid,signal.SIGTERM)
                try:p.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid,signal.SIGKILL);p.wait()
                return {'exit':'TIMEOUT'}
            err.seek(0)
            s=err.read(65536).decode(errors='replace').lower()
            return {'exit':rc,'sandbox_error':('sandbox' in s and rc!=0),'display_error':any(x in s for x in ('cannot open display','missing x server','no display environment')),'segfault':rc in (-11,139)}
    except OSError as e:return {'exit':'OS_ERROR','errno':e.errno}
    finally:
        if p is not None:
            try:os.killpg(p.pid,signal.SIGTERM)
            except ProcessLookupError:pass
def png_size(p):
    try:
        with p.open('rb') as f:b=f.read(24)
        if b[:8]!=b'\x89PNG\r\n\x1a\n' or b[12:16]!=b'IHDR':return None
        return list(struct.unpack('>II',b[16:24]))
    except OSError:return None
def engine_test(name,exe):
    token=secrets.token_hex(24); cookie=secrets.token_hex(16)
    state={'first_page':False,'first_js':False,'second_page':False,'second_js':False,'synthetic_cookie_second':False}
    lock=threading.Lock()
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_GET(self):
            if self.headers.get('Host')!=f'127.0.0.1:{self.server.server_port}':
                self.send_error(400);return
            kind=self.path.removeprefix('/'+token+'/')
            if self.path!=f'/{token}/{kind}' or kind not in ('first','second','js-first','js-second'):
                self.send_error(404);return
            if kind.startswith('js-'):
                with lock:state[kind[3:]+'_js']=True
                self.send_response(204);self.end_headers();return
            with lock:
                state[kind+'_page']=True
                if kind=='second':
                    try:
                        c=SimpleCookie();c.load(self.headers.get('Cookie',''))
                        state['synthetic_cookie_second']='mdx_test' in c and secrets.compare_digest(c['mdx_test'].value,cookie)
                    except Exception:pass
            body=('<!doctype html><html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><body style="background:#faf8f7;color:#222"><h1>MANDOO STUDIO / MDX</h1><p>Headless synthetic test '+kind+'</p><script>document.body.dataset.js="pass";document.write("<img src=\\\"/'+token+'/js-'+kind+'\\\" alt=\\\"\\\">");</script></body></html>').encode()
            self.send_response(200)
            self.send_header('Content-Type','text/html; charset=utf-8')
            self.send_header('Content-Length',str(len(body)))
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self'")
            if kind=='first':self.send_header('Set-Cookie',f'mdx_test={cookie}; Path=/{token}/; Max-Age=600; HttpOnly; SameSite=Strict')
            self.end_headers();self.wfile.write(body)
    result={'executable':Path(exe).name,'display_removed':True}
    with tempfile.TemporaryDirectory(prefix='mdx_headless_',dir=BASE) as d:
        root=Path(d);profile=root/'profile';profile.mkdir()
        # Test profiles never point to the installed product's Firefox profile.
        env=dict(os.environ)
        for k in ('DISPLAY','WAYLAND_DISPLAY','XAUTHORITY','MOZ_ENABLE_WAYLAND','XDG_SESSION_TYPE'):env.pop(k,None)
        if name=='firefox':
            env['MOZ_HEADLESS']='1'
            (profile/'user.js').write_text('user_pref("app.update.enabled", false);\nuser_pref("datareporting.healthreport.uploadEnabled", false);\nuser_pref("toolkit.telemetry.enabled", false);\nuser_pref("network.captive-portal-service.enabled", false);\nuser_pref("network.connectivity-service.enabled", false);\n')
        with http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
            t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                for phase in ('first','second'):
                    url=f'http://127.0.0.1:{server.server_port}/{token}/{phase}'
                    img=root/(phase+'.png')
                    if name=='firefox':
                        args=[exe,'--headless','--no-remote','--profile',str(profile),'--window-size','390,844','--screenshot',str(img),url]
                    else:
                        args=[exe,'--headless','--user-data-dir='+str(profile),'--no-first-run','--no-default-browser-check','--disable-background-networking','--window-size=390,844','--screenshot='+str(img),url]
                    # Do not disable browser sandbox, certificate checks, or other security protections.
                    out(name+' '+phase,'START')
                    result[phase]=process(args,env)
                    result[phase]['png_size']=png_size(img)
                    if result[phase]['exit']!=0:break
                    time.sleep(.5)
            finally:server.shutdown();t.join(timeout=3)
    result.update(state)
    result['render_pass']=bool(result.get('first',{}).get('exit')==0 and result.get('first',{}).get('png_size') and state['first_page'] and state['first_js'])
    result['session_pass']=bool(result['render_pass'] and result.get('second',{}).get('exit')==0 and result.get('second',{}).get('png_size') and state['second_page'] and state['second_js'] and state['synthetic_cookie_second'])
    return result
def main():
    print('MANDOO STUDIO | NATIVE AUTH PROBE 003',flush=True)
    try:
        for k in ('firefox','firefox-esr','chromium','chromium-browser'):
            report['packages'][k]=candidate(k)
        out('packages',report['packages'])
        for name,choices in [('firefox',('firefox','firefox-esr')),('chromium',('chromium','chromium-browser'))]:
            exe=next((p for k in choices if (p:=shutil.which(k))),None)
            report['engines'][name]=engine_test(name,exe) if exe else {'status':'NOT_INSTALLED'}
            out(name,report['engines'][name]);save()
    except (Exception,KeyboardInterrupt) as e:
        report['interrupted']=type(e).__name__
    finally:
        report['native_mobile_ui']='NOT_TESTED'
        report['instagram_auth']='NOT_TESTED'
        save()
        print('\n'+REPORT.read_text(),flush=True)
        if shutil.which('termux-clipboard-set'):
            try:
                p=subprocess.run(['termux-clipboard-set'],input=REPORT.read_text(),text=True,capture_output=True,timeout=10)
                print('결과 복사 완료' if p.returncode==0 else '결과 복사 실패',flush=True)
            except (OSError,subprocess.TimeoutExpired):pass
if __name__=='__main__':main()
