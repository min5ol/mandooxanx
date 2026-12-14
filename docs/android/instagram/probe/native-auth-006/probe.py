#!/usr/bin/env python3
"""MDX 006: user-mediated native file transfer, not browser authentication."""
import base64, hashlib, http.server, json, os, re, secrets, shutil, struct, subprocess, time, zlib
from pathlib import Path
os.umask(0o077)
BASE=Path(__file__).resolve().parent
REPORT=BASE/'report.json'
report={'probe':'mdx-native-auth-006','scope':'user-mediated file transfer','credentials_collected':False,'checks':{}}
def save():
    tmp=REPORT.with_suffix('.tmp')
    tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    tmp.replace(REPORT)
def log(k,v):
    report['checks'][k]=v;save();print(k+' = '+json.dumps(v,ensure_ascii=False),flush=True)
def run(args,**kwargs):
    try:return subprocess.run(args,timeout=15,capture_output=True,**kwargs)
    except (OSError,subprocess.TimeoutExpired):return None
def png():
    def chunk(k,d):return struct.pack('>I',len(d))+k+d+struct.pack('>I',zlib.crc32(k+d)&0xffffffff)
    w,h=160,100
    rows=b''.join(b'\0'+bytes([228,95,139] if y<50 else [155,210,240])*w for y in range(h))
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',w,h,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(rows))+chunk(b'IEND',b'')
def digest(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()
def probe():
    token=secrets.token_hex(24);name='mdx006-'+secrets.token_hex(6)
    image=png();raw=base64.b64encode(image).decode()
    expected={'synthetic':{'name':name+'-test.png','size':len(image),'sha':hashlib.sha256(image).hexdigest()}}
    folder=Path.home()/'downloads';done=False
    if any((folder/v['name']).exists() for v in expected.values()):raise RuntimeError('name_collision')
    page="""<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>MDX File Transfer 006</title><style>body{font:16px/1.65 system-ui,sans-serif;background:#faf8f7;color:#222;margin:0;padding:28px 20px}main{max-width:440px;margin:auto}small{color:#b83c65;letter-spacing:.12em;font-weight:700}h1{font-size:30px;line-height:1.2;letter-spacing:-.05em}h2{font-size:20px}button{display:block;width:100%;padding:14px;background:#222;color:white;border:0;border-radius:7px;font:inherit;margin:10px 0}button:disabled{opacity:.4}pre{white-space:pre-wrap;overflow-wrap:anywhere;border:1px solid #ddd;padding:10px;background:white}img{width:160px;height:100px}hr{border:0;border-top:1px solid #ddd;margin:25px 0}input{max-width:100%}</style><main><small>MANDOO STUDIO / RESEARCH</small><h1>브라우저 파일 전달</h1><h2>01. 테스트 이미지</h2><img alt="테스트 이미지" src="data:image/png;base64,__PNG__"><p>공유 버튼 → Termux → 파일 이름을 그대로 유지 → 폴더 열기. Termux로 이동하면 최근 앱에서 이 Chrome 탭으로 돌아오세요.</p><button id="send1">테스트 이미지 공유</button><p id="s1">아직 받지 못했어요.</p><hr><h2>02. 공식 웹에서 저장한 이미지 (선택)</h2><p>본인이 저장할 권한이 있는 사진을 Instagram 공식 웹에서 기본 브라우저 기능으로 저장할 수 있다면 저장한 파일을 선택하세요. 저장 기능이 없으면 건너뛰세요. 로그인 정보나 웹 페이지 내용은 입력하지 마세요.</p><input id="pick" type="file" accept="image/jpeg,image/png,image/webp,image/gif"><button id="send2" disabled>선택한 사진 공유</button><p id="s2">선택 사항</p><hr><button id="finish">결과 확인 및 종료</button><pre id="log">연결 확인 중</pre></main><script>
const $=id=>document.getElementById(id),log=$('log');
const name=__NAME__,bytes=Uint8Array.from(atob('__PNG__'),c=>c.charCodeAt(0));
let f1=new File([bytes],name+'-test.png',{type:'image/png'}),f2=null,ready=false,finished=false;
const post=async data=>{const r=await fetch(location.pathname,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});if(!r.ok)throw Error('요청 실패 '+r.status);return r.json()};
const share=async f=>{try{if(!navigator.canShare||!navigator.canShare({files:[f]}))throw Error('이 브라우저에서 파일 공유 미지원');await navigator.share({files:[f]});log.textContent='공유 요청 완료. Termux에서 파일 이름 유지 후 폴더 열기.'}catch(e){log.textContent=e.name+': '+e.message;try{await post({action:'share_result',reason:e.name==='AbortError'?'cancelled':'failed'})}catch(_){}}};
$('send1').onclick=()=>share(f1);
$('pick').onchange=async()=>{ready=false;f2=null;$('send2').disabled=true;try{
const f=$('pick').files[0];if(!f)return;
const ext={'image/jpeg':'jpg','image/png':'png','image/webp':'webp','image/gif':'gif'}[f.type];if(!ext||f.size>50*1024*1024||!f.size)throw Error('50MB 이하의 JPEG/PNG/WebP/GIF를 선택하세요.');
const bytes=await f.arrayBuffer();
const sha=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),x=>x.toString(16).padStart(2,'0')).join('');
f2=new File([bytes],name+'-photo.'+ext,{type:f.type});await post({action:'prepare',name:f2.name,size:f2.size,sha});ready=true;$('send2').disabled=false;log.textContent='파일 준비 완료. 선택한 사진 공유를 누르세요.';
}catch(e){log.textContent=e.message}};
$('send2').onclick=()=>{if(ready&&f2)share(f2)};
async function status(){try{const r=await fetch(location.pathname+'/status',{cache:'no-store'}),j=await r.json();$('s1').textContent=j.synthetic||'아직 받지 못했어요.';$('s2').textContent=j.photo||'선택 사항';if(!finished)setTimeout(status,1200)}catch(e){if(!finished)log.textContent='연결 종료 또는 일시 중단'}}
$('finish').onclick=async()=>{try{await post({action:'finish'});finished=true;log.textContent='종료 완료. 최근 앱에서 Termux로 돌아오세요.'}catch(e){log.textContent=e.message}};
post({action:'capabilities',webshare:!!navigator.share,files:!!navigator.canShare&&navigator.canShare({files:[f1]}),secure:window.isSecureContext}).then(()=>{log.textContent='준비 완료';status()}).catch(e=>log.textContent=e.message);
</script></html>""".replace('__PNG__',raw).replace('__NAME__',json.dumps(name))
    def check(kind):
        e=expected.get(kind)
        if not e:return None
        p=folder/e['name']
        if p.is_symlink() or not p.is_file():return None
        try:
            if p.stat().st_size!=e['size']:return 'SIZE_MISMATCH'
            return 'PASS' if digest(p)==e['sha'] else 'HASH_MISMATCH'
        except OSError:return 'READ_ERROR'
    class Handler(http.server.BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(4);super().setup()
        def log_message(self,*args):pass
        def reply(self,code,body,ctype='application/json'):
            b=body.encode();self.send_response(code);self.send_header('Content-Type',ctype)
            self.send_header('Content-Length',str(len(b)));self.send_header('Cache-Control','no-store')
            self.send_header('Referrer-Policy','same-origin')
            self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers();self.wfile.write(b)
        def valid(self):return self.headers.get('Host')==f'127.0.0.1:{self.server.server_port}'
        def do_GET(self):
            if not self.valid():return self.reply(400,'{}')
            if self.path=='/'+token:return self.reply(200,page,'text/html; charset=utf-8')
            if self.path=='/'+token+'/status':return self.reply(200,json.dumps({k:check(k) for k in ('synthetic','photo')}))
            return self.reply(404,'{}')
        def do_POST(self):
            nonlocal done
            origin=self.headers.get('Origin')
            if not self.valid() or self.path!='/'+token or origin!=f'http://127.0.0.1:{self.server.server_port}' or self.headers.get('Sec-Fetch-Site')=='cross-site':return self.reply(403,'{}')
            try:
                n=int(self.headers.get('Content-Length','0'))
                if not 1<=n<=2048:raise ValueError()
                d=json.loads(self.rfile.read(n))
                action=d['action']
                if action=='capabilities':log('browser_capabilities',{k:d.get(k) is True for k in ('webshare','files','secure')})
                elif action=='prepare':
                    f=d['name'];size=d['size'];sha=d['sha']
                    if not re.fullmatch(re.escape(name)+r'-photo\.(jpg|png|webp|gif)',f) or type(size)!=int or not 0<size<=50*1024*1024 or not re.fullmatch('[a-f0-9]{64}',sha):raise ValueError()
                    if (folder/f).exists():raise ValueError()
                    expected['photo']={'name':f,'size':size,'sha':sha};log('photo_prepared',True)
                elif action=='share_result':log('share_error',d.get('reason') if d.get('reason') in ('cancelled','failed') else 'unknown')
                elif action=='finish':done=True
                else:raise ValueError()
            except (KeyError,TypeError,ValueError):return self.reply(400,'{}')
            self.reply(200,'{"ok":true}')
    with http.server.HTTPServer(('127.0.0.1',0),Handler) as server:
        server.timeout=.5
        p=run(['termux-open-url',f'http://127.0.0.1:{server.server_port}/{token}'])
        log('browser_open_exit',p.returncode if p else None)
        end=time.monotonic()+900
        while not done and time.monotonic()<end:server.handle_request()
        log('completed_by_user',done)
        for k in ('synthetic','photo'):
            log(k+'_file_transfer',check(k) or ('NOT_RECEIVED' if k in expected else 'SKIPPED'))
    log('instagram_engine_auth','NOT_TESTED')
    log('automatic_media_extraction','NOT_TESTED')
def main():
    print('MANDOO STUDIO | NATIVE AUTH PROBE 006',flush=True)
    try:probe()
    except (Exception,KeyboardInterrupt) as e:log('interrupted',type(e).__name__)
    finally:
        save();print('\n'+REPORT.read_text(),flush=True)
        if shutil.which('termux-clipboard-set'):
            p=run(['termux-clipboard-set'],input=REPORT.read_bytes())
            print('결과 복사 완료' if p and p.returncode==0 else '결과 복사 실패')
if __name__=='__main__':main()
