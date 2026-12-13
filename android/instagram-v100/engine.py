# MANDOO STUDIO · 인스타 미디어 다운로드
# v1.2.0 · rc.001 · internal browser compatibility recovery
# Android port of iOS ig-120-rc.001; platform adapters in android.py.
import base64
import datetime as dt
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import http.cookiejar
import traceback
import urllib.parse
import uuid
import threading
import time
import warnings
warnings.filterwarnings('ignore', message=r'Unable to find acceptable character detection dependency.*')
from pathlib import Path

ROOT = Path.home() / 'mdx_studio_alpha' / 'mdx_instagram'
JOBS = ROOT / 'mdx_jobs'
AUTH = ROOT / 'mdx_auth'
RETURN = ROOT / 'mdx_return.sh'
SHORTCUT = '인스타 미디어 다운로드'
JOB_ID = re.compile(r'^[0-9a-f]{32}$')
MEDIA_ID = re.compile(r'^\d{3}$')
USERNAME = re.compile(r'^[A-Za-z0-9._]{1,30}$')
for folder in (ROOT, JOBS, AUTH):
    folder.mkdir(parents=True, exist_ok=True)

class MdxError(Exception):
    pass


class MdxCandidateError(MdxError):
    """All attempted candidates failed; carries only sanitized diagnostics."""
    def __init__(self, diagnostics):
        super().__init__('미디어 검증 실패')
        self.diagnostics = tuple(diagnostics)


class MdxEnvironmentError(MdxError):
    pass


class MdxShareResolutionError(MdxError):
    """Recognized Instagram share URL; canonical target not resolved."""

# Error information is separate from the private traceback. All fields in
# mdx_support_report are safe to copy: no URL, caption, username or cookies.
MDX_BUILD = 'ig-android-100-alpha.003'
MDX_VERSION = '1.0.0'
SETTINGS = ROOT / 'mdx_settings.json'
import hashlib
import logging
logging.getLogger('gallery_dl').setLevel(logging.CRITICAL)
logging.getLogger('yt_dlp').setLevel(logging.CRITICAL)


def mdx_error_info(exc, operation):
    """Map unstable library exceptions to stable, Korean, supportable errors."""
    raw = str(exc or '')
    low = raw.lower()
    response=getattr(exc,'response',None)
    status=getattr(response,'status_code',None)
    if type(status) is not int: status=getattr(exc,'code',None)
    if type(status) is int and 400<=status<=599: low+=' HTTP '+str(status)
    cls = type(exc).__name__
    phase = {
        'entry': '실행 요청 확인', 'auth_gate': '로그인 확인', 'scan': '미디어 탐색',
        'download': '미디어 다운로드', 'login': 'Instagram 로그인',
        'logout': '로그아웃', 'disconnect': '계정 연결 해제',
    }.get(operation, '실행 준비')
    result = {
        'mdx_error_code': 'IG-UNKNOWN-900',
        'mdx_stage': phase,
        'mdx_error_title': '처리 중 예상하지 못한 오류가 발생했어요.',
        'mdx_error_reason': '현재 오류 원인을 자동으로 구분하지 못했어요.',
        'mdx_user_action': '다시 시도해 주세요. 같은 오류가 반복되면 오류 정보를 복사해서 제작자에게 전달해 주세요.',
        'mdx_retryable': False,
    }

    def pick(code, stage, title, reason, action, retry=False):
        result.update({
            'mdx_error_code': code, 'mdx_stage': stage,
            'mdx_error_title': title, 'mdx_error_reason': reason,
            'mdx_user_action': action, 'mdx_retryable': retry,
        })

    if isinstance(exc, MdxEnvironmentError):
        code = raw if raw in ('IG-ENV-101','IG-ENV-102','IG-ENV-103','IG-FILE-101','IG-FILE-102','IG-FILE-103','IG-FILE-104') else 'IG-ENV-103'
        pick(code, '실행 환경 준비', '다운로드 환경을 준비하지 못했어요.',
             '필수 패키지 또는 엔진 파일의 준비·검증 단계에서 실패했어요.',
             'Termux를 직접 실행한 뒤 다시 시도해 주세요. 반복되면 오류 정보를 보내 주세요.')
    elif '저장 공간 부족' in raw:
        pick('IG-SPACE-501',phase,'저장 공간이 부족해요.','다운로드에 필요한 여유 공간이 부족합니다.','Android 저장 공간을 확보해 주세요.')
    elif '미디어 검증 실패' in raw or '이미지 손상' in raw:
        pick('IG-MEDIA-502',phase,'미디어 파일을 검증하지 못했어요.','정상 파일 또는 재생 가능한 스트림을 확인하지 못했습니다.','다른 게시물도 같은지 확인하고 오류 정보를 전달해 주세요.')
    elif isinstance(exc, MdxError) and raw in ('MDX_LOGOUT_UI_TIMEOUT','MDX_LOGOUT_UI_UNAVAILABLE','MDX_LOGOUT_VERIFY_FAILED'):
        pick('IG-AUTH-223', 'Instagram 웹 로그아웃', '웹 로그아웃을 확인하지 못했어요.', '웹 로그아웃 화면을 완료하지 못했거나 세션 상태를 읽을 수 없어요.', 'Instagram 공식 웹에서 로그아웃한 뒤 완료를 눌러 주세요.')
    elif isinstance(exc, MdxError) and raw == 'MDX_AUTH_NATIVE_CHECK_UNAVAILABLE':
        pick('IG-AUTH-225','웹 로그인 상태 확인','공식 웹 로그인 상태를 확인하지 못했어요.','네이티브 확인 콜백이 실패하거나 응답하지 않았어요. 다운로드 연결은 아직 검사하지 않았어요.','오류 정보를 제작자에게 전달해 주세요.')
    elif isinstance(exc, MdxError) and raw == 'MDX_AUTH_CONNECTOR_UNAVAILABLE':
        pick('IG-AUTH-225','다운로드 연결 확인','공식 웹 로그인과 다운로드 연결을 확인하지 못했어요.','현재 네이티브 웹 저장소와 기존 다운로드 연결이 일치하는지 확인이 필요해요.','다시 로그인하기 전에 이 오류 정보를 제작자에게 전달해 주세요.')
    elif isinstance(exc, MdxError) and raw == 'MDX_AUTH_CHANGED':
        pick('IG-AUTH-227','세션 확인','탐색 이후 계정 연결이 변경됐어요.','다른 연결의 작업 결과를 재사용하지 않아요.','링크를 다시 실행해 주세요.')
    elif isinstance(exc, MdxError) and raw == 'MDX_AUTH_INTERRUPTED':
        pick('IG-AUTH-226','Instagram 인증','인증 화면이 중단됐어요.','Termux 인증 화면을 복구하지 못했어요. 브라우저 저장소는 삭제하지 않았어요.','Instagram 로그인 메뉴를 다시 열어 인증을 이어 주세요.')


    elif isinstance(exc, MdxError) and raw == 'MDX_AUTH_UI_UNAVAILABLE':
        pick('IG-AUTH-220', '로컬 로그인 화면',
             '기기 내부 로그인 화면을 열지 못했어요.',
             'Termux에서 Instagram 계정 연결 화면을 시작하지 못했습니다.',
             'Termux를 최신 버전으로 업데이트한 후 다시 시도해 주세요.')
    elif isinstance(exc, MdxError) and raw == 'MDX_AUTH_UI_TIMEOUT':
        pick('IG-AUTH-221', '로컬 로그인 화면', '로그인 시간이 만료됐어요.',
             'Instagram 웹 로그인 확인을 완료하기 전에 시간이 만료됐어요.',
             '인스타 미디어 다운로드를 다시 실행해 Instagram 로그인에서 공식 웹 인증을 진행해 주세요.')
    elif isinstance(exc, MdxError) and raw == 'MDX_AUTH_LOGIN_FAILED':
        pick('IG-AUTH-222', 'Instagram 인증', 'Instagram 로그인을 완료하지 못했어요.',
             '로그인 요청이 정상적으로 끝나지 않았어요.',
             'Instagram 앱에서 계정 상태를 확인하고 다시 시도해 주세요.')
    elif isinstance(exc, MdxError) and raw == 'MDX_PROFILE_EMPTY':
        pick('IG-PROFILE-404',phase,'프로필 사진을 찾지 못했어요.','현재 조회에서 프로필 사진 주소가 제공되지 않았어요.','Instagram에서 계정이 열리는지 확인해 주세요.')
    elif isinstance(exc, MdxError) and raw == 'MDX_STORY_EMPTY':
        pick('IG-STORY-404', '스토리·하이라이트 조회',
             '열람 가능한 스토리 미디어를 찾지 못했어요.',
             '항목이 만료됐거나 Instagram이 미디어 주소를 제공하지 않았어요.',
             'Instagram 공식 앱에서 해당 스토리나 하이라이트가 재생되는지 확인해 주세요.')
    elif isinstance(exc, MdxError) and raw == 'MDX_AUTH_REQUIRED':
        pick('IG-AUTH-201', '세션 확인', 'Instagram 로그인이 필요해요.',
             '다운로드에 사용할 수 있는 연결이 없거나 만료됐어요.',
             '인스타 미디어 다운로드를 실행해 Instagram 로그인에서 계정을 연결해 주세요.')
    elif isinstance(exc, MdxError) and raw.startswith('MDX_DUAL_SCAN_FAILED:'):
        pick('IG-SCAN-102', '게시물 정보 조회',
             '게시물 정보를 두 방법 모두에서 가져오지 못했어요.',
             'Instaloader와 gallery-dl이 이 게시물의 미디어 정보를 제공받지 못했어요. '
             '로그인이 필요한 상태이거나 Instagram의 일시적인 조회 제한일 수 있어요.',
             'Instagram 앱에서 게시물을 확인하고, Termux 내부 공식 웹 로그인 상태를 '
             '확인해 주세요. 그래도 실패하면 오류 정보를 복사해 보내 주세요.', True)
    elif raw == 'MDX_POST_EMPTY' or 'fetching post metadata failed' in low or (
        operation == 'scan' and cls == 'BadResponseException' and not any(x in low for x in ('401','403','404','429','challenge_required','checkpoint_required','feedback_required','rate limit','too many requests'))
    ):
        pick('IG-SCAN-101', '게시물 정보 조회',
             '게시물 정보를 불러오지 못했어요.',
             'Instagram이 게시물 메타데이터를 정상적으로 제공하지 않았어요. 공개 게시물에서도 발생할 수 있어요.',
             'Instagram 앱에서 게시물이 열리는지 확인하고 잠시 후 다시 시도해 주세요. 반복되면 로그인 후 다시 시도하거나 오류 정보를 보내 주세요.', True)
    elif '429' in low or 'too many requests' in low or 'rate limit' in low or 'please wait a few minutes' in low:
        pick('IG-RATE-429', phase, 'Instagram 요청 제한이 감지됐어요.',
             '일정 시간 동안 Instagram이 추가 요청을 제한한 것으로 보여요.',
             '반복 실행하지 말고 잠시 후 다시 시도해 주세요.', True)
    elif 'challenge_required' in low or 'checkpoint_required' in low or 'feedback_required' in low or 'http redirect to challenge page' in low:
        pick('IG-AUTH-202', '계정 인증', 'Instagram 계정 확인이 필요해요.',
             'Instagram에서 추가 인증이나 계정 확인을 요구했을 수 있어요.',
             'Instagram 공식 앱에서 계정 확인을 완료한 다음 다시 시도해 주세요.')
    elif cls in ('LoginRequiredException', 'BadCredentialsException',
                 'TwoFactorAuthRequiredException', 'LoginException') or (
                     isinstance(exc, MdxError) and ('로그인 세션' in raw or '로그인이 필요' in raw)
                 ) or 'login required' in low or 'not logged in' in low or 'http redirect to login page' in low:
        pick('IG-AUTH-201', '로그인 확인', 'Instagram 로그인이 필요하거나 만료됐어요.',
             '현재 로그인 상태로는 요청한 콘텐츠에 접근하기 어려워요.',
             'Termux에서 Instagram 공식 웹 로그인 상태를 확인한 후 다시 시도해 주세요.')
    elif cls in ('QueryReturnedNotFoundException', 'ProfileNotExistsException') or '404' in low or 'not found' in low:
        pick('IG-ACCESS-404', phase, '콘텐츠를 찾지 못했어요.',
             '조회 경로에서 404를 반환했어요. 실제 삭제·만료 여부는 확정할 수 없어요.',
             'Instagram 앱에서 해당 콘텐츠를 열 수 있는지 확인해 주세요.')
    elif ('401' in low or 'unauthorized' in low) and operation == 'scan':
        pick('IG-AUTH-201', phase, 'Instagram 인증을 다시 확인해 주세요.',
             '미디어 정보 조회 요청이 인증되지 않은 것으로 처리됐어요.',
             '공식 앱에서 계정 상태를 확인해 주세요. 재로그인 후에도 반복되면 추가 로그인 없이 오류 정보를 보내 주세요.')
    elif '403' in low or '401' in low or 'forbidden' in low or 'unauthorized' in low:
        pick('IG-ACCESS-403', phase, 'Instagram에서 접근을 거부했어요.',
             '요청이 거부됐지만 로그인 상태, 권한, 일시적 제한 중 어느 원인인지는 확정할 수 없어요.',
             'Instagram 앱에서 콘텐츠 접근 가능 여부를 확인한 다음 다시 시도해 주세요.')
    elif cls in ('Timeout', 'ConnectTimeout', 'ReadTimeout', 'ConnectionError',
                 'ConnectionException', 'SSLError', 'TimeoutExpired') or (
                     'timed out' in low or 'connection reset' in low or 'network is unreachable' in low
                 ):
        pick('IG-NET-501', phase, '네트워크 연결에 실패했어요.',
             'Instagram 서버와 통신 중 연결이 끊겼거나 응답 시간이 초과됐어요.',
             '네트워크 연결을 확인하고 다시 시도해 주세요.', True)
    elif cls == 'AbortExtraction':
        pick('IG-SCAN-103',phase,'Instagram 미디어 탐색이 중단됐어요.',
             '추출기가 탐색을 중단했으나 서버의 정확한 원인은 확인되지 않았어요.',
             '공식 앱에서 콘텐츠와 계정 상태를 확인해 주세요. 반복 로그인하지 말고 오류 정보를 보내 주세요.')
    elif isinstance(exc, MdxError):
        if ('링크' in raw or 'HTTPS' in raw or '주소' in raw):
            # Our URL validator only raises these curated user-safe strings.
            # Preserve the specific reason instead of hiding all URL errors.
            allowed_reasons = (
                'Instagram HTTPS 링크가 아닌 주소가 전달됐어요.',
                'Instagram 링크가 비어 있거나 URL을 찾지 못했어요.',
                'Instagram 이외의 주소로 이동하는 링크는 지원하지 않아요.',
                '이 Instagram 주소는 지원하는 게시물·릴스·스토리·하이라이트 링크 형식이 아니에요.',
                '공유 링크가 Instagram 외부로 이동하여 중단했어요.',
                'Instagram 공유 링크의 실제 게시물 주소를 확인하지 못했어요.',
                'Instagram 공유 링크를 게시물 주소로 변환하지 못했어요.',
                'Instagram 스토리·하이라이트 링크를 인식하지 못했어요.',
                'gallery-dl이 Instagram 게시물 주소를 인식하지 못했어요.',
            )
            reason = raw if raw in allowed_reasons else '전달된 Instagram 링크를 해석하지 못했어요.'
            pick('IG-INPUT-001', '링크 확인', 'Instagram 링크를 확인해 주세요.',
                 reason,
                 '스토리라면 단축어 앱에서 계정 스토리 찾기로 접근 가능한 항목을 확인해 주세요. 일반 게시물은 링크를 다시 복사해 실행해 주세요. 오류 정보 복사 후에는 클립보드 링크가 바뀔 수 있어요.')
        elif '요청 JSON' in raw or '요청 데이터' in raw:
            pick('IG-INPUT-002', '실행 요청 확인', '단축어에서 보낸 데이터를 읽지 못했어요.',
                 '단축어와 Python 사이의 요청 형식이 일치하지 않아요.',
                 '오류 정보를 제작자에게 전달해 주세요. 단축어를 재설치할 필요는 없어요.')
        elif 'ffmpeg' in low or '음악' in raw or '음원' in raw:
            pick('IG-MEDIA-301', '음악·영상 처리', '음악이 포함된 영상을 완성하지 못했어요.',
                 '원본 음원을 제공하지 않거나 영상 변환에 실패했을 수 있어요.',
                 '사진만 저장할 수 있는 콘텐츠인지 확인하고, 반복되면 오류 정보를 전달해 주세요.')
        elif '작업 번호' in raw or '탐색 작업' in raw:
            pick('IG-JOB-401', '작업 복원', '이전 작업을 이어서 진행하지 못했어요.',
                 '작업 번호 또는 임시 결과가 정상적으로 연결되지 않았어요.',
                 '단축어를 새로 실행해 주세요. 반복되면 오류 정보를 전달해 주세요.')
        else:
            pick('IG-LOCAL-400', phase, '요청한 작업을 완료하지 못했어요.',
                 '미디어 정보 또는 실행 환경을 확인하는 과정에서 문제가 발생했어요.',
                 '잠시 후 다시 시도해 주세요. 반복되면 오류 정보를 전달해 주세요.')
    return result


def mdx_error_report(job, exc, operation, traceback_text=''):
    """Persist detailed logs locally; return only safe, actionable fields."""
    info = mdx_error_info(exc, operation)
    if operation=='scan':
        # Preserve a concrete cause when AbortExtraction wraps an HTTP exception.
        chain=[]; current=exc
        while current is not None and id(current) not in {id(x) for x in chain} and len(chain)<8:
            chain.append(current); current=current.__cause__ or current.__context__
        code=mdx_scan_error_code(exc)
        for cause in chain:
            mapped=mdx_error_info(cause,operation)
            if mapped['mdx_error_code']==code:
                info=mapped; break
        if info['mdx_error_code']=='IG-SCAN-103' and MDX_SCAN_ROUTES and MDX_SCAN_ROUTES[-1].endswith(':IG-ACCESS-404'):
            info=mdx_error_info(MdxError('HTTP 404'),operation)
    private_log = job / 'mdx_debug.log'
    with private_log.open('a',encoding='utf-8') as log: log.write(type(exc).__name__+'\n')
    public = ('[MANDOO STUDIO / 인스타 미디어 다운로드]\n'
              '공개 버전: ' + MDX_VERSION + '\n'
              '엔진 빌드: ' + MDX_BUILD + '\n'
              '오류 코드: ' + info['mdx_error_code'] + '\n'
              '단계: ' + info['mdx_stage'] + '\n'
              '작업 ID: ' + job.name + '\n'
              '오류 유형: ' + type(exc).__name__ + '\n'
              '진단: ' + info['mdx_error_title'] + '\n'
              '세부 원인: ' + info['mdx_error_reason'])
    if MDX_SCAN_ROUTES:
        public += '\n조회 경로: ' + ' / '.join(MDX_SCAN_ROUTES)
    if operation in ('login','logout'):
        try:
            labels=[]
            for line in private_log.read_text(encoding='utf-8').splitlines():
                if re.fullmatch(r'AUTH_NATIVE [A-Z0-9_]{1,100}',line): labels.append(line.split(' ',1)[1])
            if labels: public += '\n인증 진단: ' + ' / '.join(labels[-16:])
        except OSError: pass
    import importlib.metadata
    versions=[]
    for package in ('instaloader','gallery-dl','yt-dlp','piexif'):
        try: versions.append(package+'='+importlib.metadata.version(package))
        except Exception: versions.append(package+'=unknown')
    public += '\nPython: '+sys.version.split()[0]+'\n모듈: '+', '.join(versions)
    info['mdx_support_report'] = public
    # Existing B zone already displays mdx_message. No B edits are required
    # for the error title/reason/action/code to be shown.
    shown = ('작업을 마치지 못했어요.\n\n' + info['mdx_error_title'] + '\n\n'
             '원인: ' + info['mdx_error_reason'] + '\n\n'
             '해결 방법: ' + info['mdx_user_action'] + '\n\n'
             '오류 코드: ' + info['mdx_error_code'])
    mdx_json(job / 'mdx_error_report.json', {
        'mdx_schema': 1, 'mdx_job_id': job.name, 'mdx_version': MDX_BUILD,
        'mdx_error_type': type(exc).__name__, **info,
    })
    mdx_report(job, 'error', shown, **info)

def mdx_json(path, data):
    temp = path.with_name(path.name + '.tmp')
    with temp.open('w',encoding='utf-8') as stream:
        json.dump(data,stream,ensure_ascii=False,indent=2);stream.flush();os.fsync(stream.fileno())
    temp.replace(path)
    try:
        fd=os.open(path.parent,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)
    except OSError:pass


def mdx_report(job, status, message, **fields):
    result = {'mdx_schema': 1, 'mdx_job_id': job.name,
              'mdx_status': status, 'mdx_message': message}
    result.update(fields)
    mdx_json(job / 'mdx_result.json', result)
    mdx_callback(job.name)

def mdx_job(value):
    if not isinstance(value, str) or not JOB_ID.fullmatch(value):
        raise MdxError('잘못된 작업 번호예요.')
    folder = JOBS / value
    if not folder.is_dir() or folder.is_symlink():
        raise MdxError('이전 탐색 작업을 찾지 못했어요.')
    return folder

def mdx_loader(restore=True):
    """Build an anonymous Instaloader client; no browser session import."""
    try:
        import instaloader
    except ImportError as exc:
        raise MdxError('Instaloader가 설치되지 않았어요.') from exc
    return instaloader.Instaloader(
        quiet=True, save_metadata=False, download_comments=False,
        max_connection_attempts=1, request_timeout=30)

def mdx_profile_username(name):
    reserved = {'accounts','explore','direct','stories','reels','reel','p','tv','share','s','about','developer','legal','privacy','terms','api','graphql','challenge','web','oauth','emails','directory','download','static','help','settings','push','create','notifications','search'}
    return bool(USERNAME.fullmatch(str(name)) and name.lower() not in reserved and name.strip('.'))


def mdx_profile_name(url):
    parts=urllib.parse.urlsplit(url).path.strip('/').split('/')
    return parts[0] if len(parts)==1 and mdx_profile_username(parts[0]) else ''


def mdx_profile_candidates(node):
    # Explicitly returned avatar fields only. No URL rewriting or hidden endpoints.
    if not isinstance(node,dict): return []
    rows=[]
    def add(v,w=0,h=0):
        if isinstance(v,str) and mdx_media_url_ok(v):
            rows.append((v,mdx_positive_int(w,0),mdx_positive_int(h,0)))
    for key in ('hd_profile_pic_url_info','hd_profile_pic_versions'):
        values=node.get(key)
        if isinstance(values,dict): values=[values]
        if isinstance(values,(list,tuple)):
            for v in values[:12]:
                if isinstance(v,dict): add(v.get('url'),v.get('width'),v.get('height'))
    for key in ('profile_pic_url_hd','profile_pic_url'): add(node.get(key))
    return rows


def mdx_gallery_avatar(loader,name,owner_id=''):
    from gallery_dl import extractor
    from gallery_dl.extractor.message import Message
    mdx_gallery_configure(loader)
    extr=extractor.find('https://www.instagram.com/'+name+'/avatar/')
    if extr is None or getattr(extr,'category','')!='instagram' or getattr(extr,'subcategory','')!='avatar':
        raise MdxError('MDX_PROFILE_EMPTY')
    rows=[]; observed_id=''
    for msg in extr:
        if len(msg)<3 or msg[0]!=Message.Url or not isinstance(msg[2],dict): continue
        _,url,info=msg[:3]
        user=info.get('user') if isinstance(info.get('user'),dict) else {}
        username=str(info.get('username') or user.get('username') or '')
        uid=str(info.get('owner_id') or user.get('pk') or user.get('id') or '')
        if username.lower()!=name.lower() or not uid or (owner_id and uid!=owner_id): continue
        if not mdx_media_url_ok(url): continue
        if observed_id and uid!=observed_id: continue
        observed_id=uid
        rows.append((url,mdx_positive_int(info.get('width'),0),mdx_positive_int(info.get('height'),0)))
        if str(user.get('username','')).lower()==name.lower(): rows.extend(mdx_profile_candidates(user))
        if len(rows)>=12: break
    if not rows: raise MdxError('MDX_PROFILE_EMPTY')
    return rows,observed_id


def mdx_profile_items(loader,url):
    import instaloader
    name=mdx_profile_name(url)
    if not name: raise MdxError('Instagram 프로필 링크를 확인해 주세요.')
    rows=[]; uid=''; first_error=None
    try:
        profile=instaloader.Profile.from_username(loader.context,name)
        if str(profile.username).lower()!=name.lower(): raise MdxError('Instagram 프로필 주소가 일치하지 않아요.')
        uid=str(profile.userid)
        rows.extend((u,w,h,'Instaloader/profile') for u,w,h in mdx_profile_candidates(getattr(profile,'_node',{}) or {}))
        try:
            value=profile.profile_pic_url
            if isinstance(value,str) and mdx_media_url_ok(value): rows.append((value,0,0,'Instaloader/profile'))
        except Exception as exc:
            if mdx_scan_error_code(exc) in ('IG-RATE-429','IG-ACCESS-403','IG-AUTH-202'): raise
            if not rows: raise
            mdx_debug('optional profile pic '+type(exc).__name__)
        if not rows: raise MdxError('MDX_PROFILE_EMPTY')
        mdx_record_route('Instaloader/profile')
    except Exception as exc:
        first_error=exc; mdx_record_route('Instaloader/profile',exc)
        if mdx_scan_error_code(exc) in ('IG-RATE-429','IG-ACCESS-403','IG-AUTH-202'): raise
    # A second public avatar extractor may return the same bytes; measure, do not assume HD.
    try:
        extra,other_id=mdx_gallery_avatar(loader,name,uid)
        if not uid: uid=other_id
        rows.extend((u,w,h,'gallery-dl/avatar') for u,w,h in extra)
        mdx_record_route('gallery-dl/avatar')
    except Exception as exc:
        mdx_record_route('gallery-dl/avatar',exc)
        if not rows: raise first_error or exc
    if not rows: raise MdxError('MDX_PROFILE_EMPTY')
    # Deduplicate before the bounded download stage, preserving real declared dimensions.
    candidates={}
    for u,w,h,route in rows:
        old=candidates.get(u)
        if old is None or w*h>old[0]*old[1]: candidates[u]=(w,h,route)
    ranked=sorted(candidates.items(),key=lambda x:x[1][0]*x[1][1],reverse=True)
    items=[]; first=ranked[0][0]
    mdx_add_item(items,'photo',first,first,None,'프로필 사진')
    item=items[0]; item.update(owner=name,source_id=uid,mdx_profile=True)
    item['candidates']=[]
    for u,(w,h,route) in ranked[:12]: mdx_add_candidate(item,u,route,w,h)
    mdx_debug('profile candidates='+str(len(item['candidates'])))
    return items,''


def mdx_url(raw, loader=None):
    """Normalize post links, including Instagram-generated redirect links.

    Never echo the user URL into a shared diagnostic report.
    """
    import html
    import urllib.request
    import urllib.error
    import copy
    text = str(raw or '').strip()
    # Explicit @username is allowed only as a user-initiated story lookup.
    # Never interpret arbitrary clipboard words as Instagram accounts.
    if text.startswith('@') and USERNAME.fullmatch(text[1:]):
        return 'https://www.instagram.com/stories/' + text[1:] + '/'
    matches = re.findall(r'https?://[^\s<>\"\']+', text, flags=re.IGNORECASE)
    hosts = {'instagram.com', 'www.instagram.com', 'm.instagram.com',
             'instagr.am', 'www.instagr.am'}
    def safe_host(parsed):
        try:
            return (parsed.scheme.lower() == 'https' and
                    (parsed.hostname or '').lower() in hosts and
                    parsed.username is None and parsed.password is None and
                    parsed.port in (None, 443))
        except ValueError:
            return False

    source = None
    for candidate in matches:
        candidate = candidate.rstrip('.,!;)]}\"\'')
        try:
            parsed = urllib.parse.urlsplit(candidate)
        except ValueError:
            continue
        if safe_host(parsed):
            source = candidate
            break
    if source is None:
        if matches:
            raise MdxError('Instagram HTTPS 링크가 아닌 주소가 전달됐어요.')
        raise MdxError('Instagram 링크가 비어 있거나 URL을 찾지 못했어요.')

    def canonical(link):
        parsed = urllib.parse.urlsplit(link)
        host = (parsed.hostname or '').lower()
        if not safe_host(parsed):
            raise MdxError('Instagram 이외의 주소로 이동하는 링크는 지원하지 않아요.')
        chunks = [x for x in parsed.path.split('/') if x]
        if len(chunks) == 3 and chunks[1] in ('reel', 'reels', 'p', 'tv') \
                and chunks[0] not in ('share', 'stories'):
            chunks = chunks[1:]
        path = '/' + '/'.join(chunks) + '/'
        accepted = (
            r'/(p|reel|reels|tv)/[A-Za-z0-9_-]{5,}/',
            r'/stories/[A-Za-z0-9._]+/\d+/',
            r'/stories/(?!highlights/)[A-Za-z0-9._]+/',
            r'/stories/highlights/\d+/',
        )
        if any(re.fullmatch(pat, path) for pat in accepted):
            return 'https://www.instagram.com' + path
        if len(chunks)==1 and mdx_profile_username(chunks[0]):
            return 'https://www.instagram.com/' + chunks[0] + '/'
        return None

    immediate = canonical(source)
    if immediate:
        return immediate

    path = urllib.parse.urlsplit(source).path.lower()
    if not (path.startswith('/share/') or path.startswith('/s/')):
        raise MdxError('이 Instagram 주소는 지원하는 게시물·릴스·스토리·하이라이트 링크 형식이 아니에요.')

    class SafeInstagramRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            target = urllib.parse.urlsplit(newurl)
            if not safe_host(target):
                raise MdxError('공유 링크가 Instagram 외부로 이동하여 중단했어요.')
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    try:
        handlers = [SafeInstagramRedirect()]
        if loader is not None:
            # Reuse only the already-authorized browser session. CookieJar
            # enforces domain/path scope on every redirect; no raw Cookie header.
            jar = http.cookiejar.CookieJar()
            session = getattr(getattr(loader, 'context', None), '_session', None)
            for cookie in getattr(session, 'cookies', ()):
                domain = str(getattr(cookie, 'domain', '')).lstrip('.').lower()
                if domain == 'instagram.com' or domain.endswith('.instagram.com'):
                    if not cookie.is_expired():
                        cloned = copy.copy(cookie)
                        cloned.secure = True
                        jar.set_cookie(cloned)
            handlers.append(urllib.request.HTTPCookieProcessor(jar))
        opener = urllib.request.build_opener(*handlers)
        req = urllib.request.Request(source, headers={
            'User-Agent': 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15'
        })
        with opener.open(req, timeout=10) as response:
            found = canonical(response.geturl())
            if found:
                return found
            # Some share URLs respond with an HTML page instead of a redirect.
            snippet = response.read(131072).decode('utf-8', 'ignore')
        for expression in (
            r'<link[^>]+rel=[\"\']canonical[\"\'][^>]+href=[\"\']([^\"\']+)',
            r'<meta[^>]+property=[\"\']og:url[\"\'][^>]+content=[\"\']([^\"\']+)',
        ):
            m = re.search(expression, snippet, flags=re.IGNORECASE)
            if m:
                found = canonical(html.unescape(m.group(1)))
                if found:
                    return found
    except urllib.error.HTTPError as exc:
        # Only one authenticated attempt for an anonymous auth denial.
        if loader is None and exc.code in (401, 403):
            raise MdxShareResolutionError('Instagram 공유 링크의 실제 게시물 주소를 확인하지 못했어요.') from exc
        raise
    except Exception as exc:
        if isinstance(exc, MdxError):
            raise
        # Network failures are not proof that a session is needed.
        raise MdxError('Instagram 공유 링크의 실제 게시물 주소를 확인하지 못했어요.') from exc
    raise MdxShareResolutionError('Instagram 공유 링크를 게시물 주소로 변환하지 못했어요.')

def mdx_media_url_ok(url):
    try:
        p = urllib.parse.urlsplit(url)
        host = (p.hostname or '').lower()
        return bool(p.scheme == 'https' and not p.username and not p.password and p.port in (None,443) and (
            host == 'instagram.com' or host.endswith('.instagram.com')
            or host.endswith('.cdninstagram.com')
            or host.endswith('.fbcdn.net') or host.endswith('.fbsbx.com')
        ))
    except (ValueError, TypeError):
        return False

# Human-readable terminal output. Never print cookies, shared URLs, or raw request Base64.
MDX_UI_LABEL = {'auth_gate': '00 START · 입력 준비', 'scan': '01 PREPARE · 미디어 탐색',
                'download': '다운로드 및 저장 준비', 'logout': '인증 정보 정리'}


import unicodedata
MDX_GRAY = '\033[38;2;140;140;140m'
MDX_BOLD = '\033[1m'
MDX_RESET = '\033[0m'
mdx_active_request = {}
mdx_active_job = None
mdx_ui_item = ''
def mdx_clock(mdx_seconds):
    try:
        mdx_seconds = max(0, int(mdx_seconds))
    except (TypeError, ValueError, OverflowError):
        return '--:--'
    mdx_h, mdx_remainder = divmod(mdx_seconds, 3600)
    mdx_m, mdx_s = divmod(mdx_remainder, 60)
    return (
        f'{mdx_h:d}:{mdx_m:02d}:{mdx_s:02d}'
        if mdx_h else f'{mdx_m:02d}:{mdx_s:02d}'
    )


MDX_UI_VERSION = '1.0'
MDX_UI_ACCENT = "\033[38;2;225;48;108m"
mdx_ui_started = time.monotonic()
mdx_ui_title = ''
mdx_ui_format = ''
mdx_ui_method = ''
mdx_ui_previous = None
mdx_ui_ansi = not bool(os.environ.get('MDX_PLAIN_UI') or os.environ.get('NO_COLOR'))


def mdx_ui_clean(value):
    # Untrusted titles and error strings must never inject terminal commands.
    return ''.join(' ' if unicodedata.category(ch).startswith('C') else ch
                   for ch in str(value)).strip()


def mdx_ui_cells(value):
    return sum(0 if unicodedata.combining(ch) else
               2 if unicodedata.east_asian_width(ch) in ('W','F') else 1
               for ch in value)


def mdx_ui_fit(value, width):
    value = mdx_ui_clean(value)
    if mdx_ui_cells(value) <= width:
        return value
    out = ''
    for ch in value:
        if mdx_ui_cells(out + ch) > width - 3:
            break
        out += ch
    return out.rstrip() + '...'


def mdx_ui_width():
    return max(22, min(44, shutil.get_terminal_size(fallback=(36, 24)).columns - 3))


def mdx_ui_color(value, color):
    return color + value + MDX_RESET if mdx_ui_ansi else value


def mdx_header():
    width = mdx_ui_width()
    platform='INSTAGRAM / 미디어 다운로드'
    if mdx_ui_cells(platform)>width: platform='INSTAGRAM /\n미디어 다운로드'
    version='v'+MDX_VERSION+' / '+MDX_BUILD
    if mdx_ui_cells(version)>width: version='v'+MDX_VERSION+'\n'+MDX_BUILD
    return (mdx_ui_color('MANDOO STUDIO', MDX_BOLD)+'\n'
            +'\n'.join(mdx_ui_color(row,MDX_UI_ACCENT+MDX_BOLD) for row in platform.splitlines())+'\n'
            +'\n'.join(mdx_ui_color(row,MDX_GRAY) for row in version.splitlines()))


def mdx_bar(mdx_value):
    # Semantic marker consumed by the renderer; never printed unprocessed.
    return '@MDX_BAR:' + str(max(0.0, min(1.0, float(mdx_value))))


def mdx_ui_frame(mdx_text, status='RUN'):
    width = mdx_ui_width()
    rows = str(mdx_text).strip().splitlines() or ['작업 준비']
    match = re.match(r'^(\d{2})\s*/\s*(.*)$', rows[0])
    phase, title = match.groups() if match else ('00', rows[0])
    labels = {'00':'START', '01':'PREPARE', '02':'DOWNLOAD',
              '03':'INSPECT', '04':'PROCESS', '05':'VERIFY',
              '06':'SAVE', '07':'RETURN'}
    rule = mdx_ui_color('─' * width, MDX_GRAY)
    lines = [mdx_header(), rule]
    if mdx_ui_title:
        lines.append(mdx_ui_color(mdx_ui_fit(mdx_ui_title, width), MDX_BOLD))
    if mdx_ui_format:
        lines.append(mdx_ui_color(mdx_ui_fit(mdx_ui_format, width), MDX_GRAY))
    req = mdx_active_request
    if req:
        date = {'original':'원본 게시일','download':'다운로드 날짜'}.get(req.get('mdx_date_mode'), '')
        if date: lines.append(date)
    if mdx_ui_title or mdx_ui_format or req:
        lines.append('')
    lines.append(mdx_ui_color(mdx_ui_fit(phase + '  ' + labels.get(phase,'WORK') + ' / ' + status,width), MDX_UI_ACCENT + MDX_BOLD))
    lines.append(mdx_ui_color(mdx_ui_fit(title, width), MDX_BOLD))
    if phase == '04' and mdx_ui_method:
        lines.append(mdx_ui_color(mdx_ui_fit(mdx_ui_method,width), MDX_GRAY))
    for row in rows[1:]:
        if row.startswith('@MDX_BAR:'):
            ratio = float(row.split(':',1)[1])
            filled = min(width, int(width*ratio))
            lines.append(mdx_ui_color('━'*filled, MDX_UI_ACCENT) + mdx_ui_color('─'*(width-filled), MDX_GRAY))
        elif not row.strip():
            if lines[-1] != '': lines.append('')
        else:
            # Wrap rather than lose diagnostic text; count Hangul display cells.
            row = mdx_ui_clean(row)
            while mdx_ui_cells(row) > width:
                chunk = ''
                for ch in row:
                    if mdx_ui_cells(chunk+ch)>width: break
                    chunk += ch
                lines.append(chunk.rstrip())
                row = row[len(chunk):].lstrip()
            if row:
                lines.append(mdx_ui_color(row, MDX_BOLD) if row.startswith(('진행','예상 진행','현재 소스')) else row)
    while lines[-1]=='': lines.pop()
    lines += ['', rule, '전체 경과  ' + mdx_clock(time.monotonic()-mdx_ui_started),
              mdx_ui_color(mdx_ui_fit('화면을 유지해 주세요.' if phase != '07' else '단축어에서 확인해 주세요.',width), MDX_GRAY)]
    return '\n'.join('  '+line if line else '' for group in lines for line in group.split('\n'))+'\n'


def mdx_line(mdx_text, status='RUN'):
    global mdx_ui_previous
    # A display error must not change the media workflow.
    try:
        frame = mdx_ui_frame(mdx_text,status)
        if frame == mdx_ui_previous:
            return
        mdx_ui_previous = frame
        print(('\033[2J\033[H' if mdx_ui_ansi else '\n') + frame, end='', flush=True)
    except Exception:
        pass



def mdx_ui(stage, detail=''):
    stage=str(stage); detail=str(detail)
    mapping={'게시물 분석':('01','미디어 탐색 중'), '탐색 완료':('01','미디어 탐색 완료'),
             '미디어 다운로드':('02','다운로드 준비'), '음악 포함 MP4 제작':('04','음악 포함 영상 제작'),
             '음악 소스 확인':('01','음원 확인 중'), '스토리 음원 결합':('04','음원 결합 중'),
             '파일 준비 완료':('05','파일 검증 완료'), '항목 실패':('05','항목 처리 실패'),
             '릴스 표지 준비':('05','표지 검증 완료')}
    m=re.match(r'^(\d{2})(?:\s+.*)?$',stage)
    if stage in mapping: phase,title=mapping[stage]
    elif m: phase=m.group(1); title=detail; detail=''
    elif re.fullmatch(r'\d+/\d+',stage): phase,title='02','미디어 다운로드'; detail=stage+' / '+detail
    else: phase,title='00',stage
    rows=[phase+'  /  '+(title or '작업 중')]
    if mdx_ui_item: rows.append(mdx_ui_item)
    if detail: rows.append(detail)
    mdx_line('\n'.join(rows), 'ERROR' if stage=='항목 실패' else 'RUN')

def mdx_debug(event):
    # Only caller-authored messages and exception class names; never URLs or credentials.
    try:
        if mdx_active_job:
            with (mdx_active_job/'mdx_debug.log').open('a',encoding='utf-8') as log:
                log.write(mdx_ui_clean(event)+'\n')
    except OSError: pass

def mdx_byte_text(number):
    return f'{number / (1024 * 1024):.1f} MiB'

def mdx_update_progress(current, total, elapsed, label, force=False):
    speed=current/max(elapsed,0.01)
    rows=['02  /  미디어 다운로드 중']
    if mdx_ui_item: rows.append(mdx_ui_item)
    if label and label != mdx_ui_item and not (mdx_ui_item and mdx_ui_item.startswith(label+' ·')): rows.append(label)
    if total:
        ratio=min(1,current/total)
        rows.extend([f'진행  {ratio*100:.1f}%',mdx_bar(ratio),
                     f'{mdx_byte_text(current)} / {mdx_byte_text(total)}'])
    else: rows.append('받은 용량  '+mdx_byte_text(current))
    rows.append(f'전송 속도 {speed/(1024**2):.1f} MiB/s')
    if total and speed>0 and current<total: rows.append('남은 시간 약 '+mdx_clock((total-current)/speed))
    mdx_line('\n'.join(rows),'RUN')

def mdx_download_file(loader, url, destination, limit=2 * 1024**3, progress_label=""):
    if not mdx_media_url_ok(url):
        raise MdxError('허용되지 않은 Instagram 미디어 주소예요.')
    amount = 0
    started = time.monotonic()
    last_update = -1.0
    last_percent = -10
    total = 0
    try:
        with mdx_safe_media_response(url) as response:
            response.raise_for_status()
            kind = response.headers.get('Content-Type', '').split(';')[0].lower()
            if kind in ('text/html', 'text/plain', 'application/json'):
                raise MdxError('미디어 대신 오류 페이지가 도착했어요.')
            try:
                total = int(response.headers.get('Content-Length') or '0')
            except (ValueError, TypeError):
                total = 0
            if total > limit:
                raise MdxError('미디어 크기가 제한을 넘었어요.')
            if total and shutil.disk_usage(destination.parent).free < total + 64*1024**2:
                raise MdxError('저장 공간 부족')
            with destination.open('wb') as out:
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    amount += len(chunk)
                    if amount > limit:
                        raise MdxError('미디어 파일 크기가 제한을 넘었어요.')
                    out.write(chunk)
                    if progress_label:
                        elapsed = time.monotonic() - started
                        percent = int(amount * 100 / total) if total else -1
                        if (total and percent // 10 > last_percent // 10) or (elapsed - last_update >= 0.75):
                            mdx_update_progress(amount, total, elapsed, progress_label)
                            last_update, last_percent = elapsed, percent
        if total and amount != total:
            raise MdxError('미디어 검증 실패: 전송 길이 불일치')
        if amount < 128:
            raise MdxError('미디어가 비어 있거나 손상되었어요.')
        if progress_label:
            mdx_update_progress(amount, total, time.monotonic() - started,
                                progress_label, force=True)
    except Exception:
        destination.unlink(missing_ok=True)
        raise

# Instagram may include a music sticker but omit the actual soundtrack URL.
# Only media URLs explicitly exposed in metadata are used. No guesswork.
MUSIC_URL_KEYS = ('progressive_download_url', 'fast_start_progressive_download_url',
                  'reactive_audio_download_url', 'audio_url', 'download_url',
                  'preview_url')
MUSIC_CONTAINERS = ('music_metadata', 'music_info', 'music_asset_info',
                    'story_music_stickers', 'clips_music_attribution_info',
                    'audio', 'audio_asset', 'original_sound_info')

def mdx_find_music_url(value, depth=0):
    if depth > 7:
        return ''
    if isinstance(value, list):
        for element in value[:20]:
            found = mdx_find_music_url(element, depth+1)
            if found:
                return found
    if not isinstance(value, dict):
        return ''
    for key in MUSIC_URL_KEYS:
        url = value.get(key)
        if isinstance(url, str) and mdx_media_url_ok(url):
            return url
    for key in MUSIC_CONTAINERS:
        if key in value:
            found = mdx_find_music_url(value[key], depth+1)
            if found:
                return found
    return ''

def mdx_music_metadata(item):
    # These are optional private response fields, never assumed present.
    candidates = []
    node = getattr(item, '_node', None)
    if isinstance(node, dict):
        candidates.append(node)
    if getattr(getattr(item, '_context', None), 'is_logged_in', False):
        try:
            iphone = item._iphone_struct
            if isinstance(iphone, dict):
                candidates.insert(0, iphone)
        except Exception:
            pass  # Some accounts do not expose iPhone-specific story fields.

    detected = False
    static_photo = False
    url = ''
    title = ''
    start_ms = 0
    duration_ms = 15000
    for value in candidates:
        static_photo = static_photo or bool(value.get('is_music_only_story') or value.get('is_static_music_story'))
        music_blocks = [value.get(k) for k in MUSIC_CONTAINERS if value.get(k)]
        if music_blocks:
            detected = True
        for block in music_blocks:
            url = mdx_find_music_url(block) or url
            if isinstance(block, dict):
                info = block.get('music_info') or block.get('music_asset_info') or block
                if isinstance(info, dict):
                    title = str(info.get('title') or info.get('display_artist') or title)
                    start_ms = mdx_positive_int(info.get('audio_asset_start_time_in_ms'), start_ms)
                    duration_ms = mdx_positive_int(info.get('duration_in_ms'), duration_ms)
        start_ms = mdx_positive_int(value.get('audio_asset_start_time_in_ms'), start_ms)
    return {'detected': detected, 'static_photo': static_photo, 'url': url, 'title': title[:100],
            'start_ms': min(start_ms, 3600 * 1000),
            'duration_ms': min(max(duration_ms, 1000), 60000)}

def mdx_positive_int(value, default):
    try:
        result = int(value)
        return result if result >= 0 else default
    except (ValueError, TypeError, OverflowError):
        return default

def mdx_add_item(items, kind, url, thumb, when, label, music=None):
    i = len(items) + 1
    items.append({
        'id': f'{i:03d}', 'kind': kind, 'url': url,
        'thumbnail': thumb, 'published_at': when.isoformat() if when else None,
        'label': label, 'thumb_path': '', 'story_url': '', 'story_media_pk': '',
        'owner': '', 'source_id': '', 'candidates': [{'url': url, 'route': 'baseline'}],
        'music': music or {'detected': False, 'url': '', 'title': '',
                           'start_ms': 0, 'duration_ms': 15000},
    })

def mdx_gallery_datetime(value):
    """Accept native datetime, gallery-dl datetime wrapper, or timestamp."""
    if value is None:
        return None
    if hasattr(value, 'isoformat'):
        try:
            # mdx_add_item() calls .isoformat()
            return dt.datetime.fromisoformat(value.isoformat().replace('Z', '+00:00'))
        except (ValueError, TypeError, AttributeError):
            pass
    if isinstance(value, (int, float)):
        try:
            return dt.datetime.fromtimestamp(value, tz=dt.timezone.utc)
        except (ValueError, OSError, OverflowError):
            return None
    if isinstance(value, str):
        try:
            return dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            return None
    return None


def mdx_music_from_gallery(info):
    """Recognize music metadata only when the extractor actually exposes it.

    A displayed music label does not imply an accessible soundtrack file.
    Track URLs, if any, are private metadata and are never printed to stdout.
    """
    if not isinstance(info, dict):
        return {'detected': False, 'url': '', 'title': '',
                'start_ms': 0, 'duration_ms': 15000, 'ready_video_url': ''}
    blocks = [info.get(key) for key in MUSIC_CONTAINERS if info.get(key)]
    explicit_audio = info.get('audio_url')
    title = str(info.get('music_title') or info.get('song_name') or info.get('audio_title') or '')[:100]
    music_url = ''
    for block in blocks:
        music_url = mdx_find_music_url(block) or music_url
    if isinstance(explicit_audio, str) and mdx_media_url_ok(explicit_audio):
        music_url = explicit_audio
    detected = bool(blocks or title or music_url or info.get('music_artist') or info.get('audio_artist'))
    for block in blocks:
        if isinstance(block, dict) and not title:
            title = str(block.get('title') or block.get('music_title') or '')[:100]
    return {'detected': detected, 'url': music_url, 'title': title,
            'start_ms': mdx_positive_int(info.get('audio_asset_start_time_in_ms'), 0),
            'duration_ms': mdx_positive_int(info.get('duration_in_ms'), 15000),
            'ready_video_url': ''}


def mdx_story_still_music(info):
    """Positive soundtrack evidence for a native photo, not merely a populated container.

    Empty/default audio objects and unrelated original-sound metadata are not evidence.
    This filter is only used for photo-only renditions; do not change video recovery.
    """
    if not isinstance(info, dict):
        return False
    if any(info.get(k) is True or type(info.get(k)) is int and info.get(k)==1
           for k in ('is_music_only_story','is_static_music_story')):
        return True
    def useful(v):
        return isinstance(v,str) and v.strip().lower() not in ('','none','null','unknown','false','0','n/a')
    def ident(v):
        return (type(v) is int and v>0) or (useful(v) and v.strip().isdigit() and int(v)>0)
    def track(v, depth=0):
        if depth>7: return False
        if isinstance(v,(list,tuple)):
            return any(track(x,depth+1) for x in v[:20])
        if not isinstance(v,dict): return False
        if mdx_find_music_url(v): return True
        if any(ident(v.get(k)) for k in ('audio_asset_id','audio_cluster_id','music_asset_id','track_id','audio_id')):
            return True
        if any(useful(v.get(k)) for k in ('music_title','song_name','audio_title','title','track_title','display_artist','artist_name')):
            return True
        return any(track(v.get(k),depth+1) for k in ('music_info','music_asset_info','music_asset','audio_asset','audio','music_metadata','music_sticker','music'))
    if any(useful(info.get(k)) for k in ('music_title','song_name','audio_title','music_artist','audio_artist')):
        return True
    if mdx_media_url_ok(info.get('audio_url')): return True
    return any(track(info.get(k)) for k in ('story_music_stickers','music_metadata','music_info','music_asset_info','audio_asset','audio'))


def mdx_gallery_configure(loader):
    """Pass the existing authorized browser cookies to gallery-dl in memory."""
    from gallery_dl import config
    config.set(('extractor', 'instagram'), 'videos', 'dash')
    config.set(('extractor', 'instagram'), 'previews', False)
    # Audio yields metadata/URL for soundtrack recognition; it is never added as an extra media item.
    config.set(('extractor', 'instagram'), 'audio', True)
    config.set(('extractor', 'instagram'), 'static-videos', True)
    config.set(('extractor', 'instagram'), 'max-posts', 1)
    config.set(('extractor', 'instagram'), 'retries', 1)
    config.set(('extractor', 'instagram'), 'retry-codes', [])
    session = getattr(getattr(loader, 'context', None), '_session', None)
    jar = getattr(session, 'cookies', ()) if session is not None else ()
    cookie_values = {}
    for cookie in jar:
        domain = str(getattr(cookie, 'domain', '')).lstrip('.').lower()
        if domain == 'instagram.com' or domain.endswith('.instagram.com'):
            cookie_values[cookie.name] = cookie.value
    config.set(('extractor', 'instagram'), 'cookies', cookie_values)


def mdx_story_pk(value):
    value=str(value or '')
    # REST media ID may be pk_owner; never merge by carousel index or owner alone.
    match=re.fullmatch(r'(\d{5,30})(?:_\d{1,30})?',value)
    return match.group(1) if match else ''


def mdx_story_original(node):
    if not isinstance(node,dict): return {'type':'','images':[],'music':{}}
    original=str(node.get('original_media_type') or '')
    static=any(node.get(k) is True or node.get(k)==1 for k in ('is_music_only_story','is_static_music_story'))
    # media_type=2 alone describes the rendition, not the upload type.
    kind='photo' if original=='1' or (static and original!='2') else 'video' if original=='2' else ''
    images=[]
    if kind=='photo':
        versions=node.get('image_versions2')
        candidates=versions.get('candidates') if isinstance(versions,dict) else []
        for c in candidates or []:
            if isinstance(c,dict) and mdx_media_url_ok(c.get('url')):
                images.append({'url':c['url'],'width':mdx_positive_int(c.get('width'),0),'height':mdx_positive_int(c.get('height'),0)})
    return {'type':kind,'images':images,'music':mdx_music_from_gallery(node)}


def mdx_story_shape(node):
    # Fixed field names and numeric counts only; no identifiers, URLs, tokens or captions.
    def typ(value):
        return str(value) if type(value) is int and value in (0,1,2,8) else 'none'
    iv = node.get('image_versions2')
    images = iv.get('candidates') if isinstance(iv,dict) else None
    videos = node.get('video_versions')
    return ('o='+typ(node.get('original_media_type'))+
            ',m='+typ(node.get('media_type'))+
            ',i='+str(min(len(images),99) if isinstance(images,(list,tuple)) else 0)+
            ',v='+str(min(len(videos),99) if isinstance(videos,(list,tuple)) else 0)+
            ',s='+str(int(any(node.get(k) is True or node.get(k)==1 for k in
                ('is_music_only_story','is_static_music_story')))))


def mdx_story_detail_photo(extr, pk):
    # Use the already authenticated gallery-dl API and its native shortcode encoder.
    # media() is the library's existing exact-media metadata route; never log payloads.
    from gallery_dl.extractor.instagram import shortcode_from_id
    if not mdx_story_pk(pk) or not getattr(extr,'_logged_in',False):
        return 'NO_SESSION',None,''
    node=next(iter(extr.api.media(shortcode_from_id(pk))),None)
    if not isinstance(node,dict): return 'EMPTY',None,''
    if mdx_story_pk(node.get('pk') or node.get('id') or node.get('media_id'))!=pk:
        return 'NO_MATCH',None,''
    shape=mdx_story_shape(node)
    data=mdx_story_original(node)
    if data['type']!='photo':
        return 'VIDEO' if data['type']=='video' else 'UNVERIFIED',None,shape
    if not data['images']: return 'NO_PHOTO',None,shape
    return 'PASS',data,shape


def mdx_gallery_story(loader, url, photo_pass=False, photo_targets=()):
    """Extract a specific story or highlight with the authenticated gallery-dl path.

    Instagram may still require an official challenge; do not circumvent it.
    A video and its preview photo with the same media ID are one story item.
    """
    from gallery_dl import extractor
    from gallery_dl.extractor.message import Message
    mdx_gallery_configure(loader)
    if photo_pass:
        from gallery_dl import config
        config.set(('extractor', 'instagram'), 'static-videos', False)
    extr = extractor.find(url)
    if extr is None or getattr(extr, 'category', '') != 'instagram':
        raise MdxError('Instagram 스토리·하이라이트 링크를 인식하지 못했어요.')
    # Collect original-media evidence before the extractor flattens the response.
    # This is the same authorized response, not an additional network request.
    originals = {}
    def remember(post):
        if not isinstance(post,dict): return
        children = post.get('items') or post.get('carousel_media')
        nodes = children if isinstance(children,(list,tuple)) else (post,)
        for node in nodes:
            if not isinstance(node,dict): continue
            pk = mdx_story_pk(node.get('pk') or node.get('id') or node.get('media_id'))
            if not pk: continue
            data = mdx_story_original(node)
            prev = originals.setdefault(pk, {'type':'','images':[], 'music':{}})
            if 'shape' not in prev: prev['shape']=mdx_story_shape(node)
            if data['type']:
                if prev['type'] and prev['type'] != data['type']:
                    prev['type']='conflict'
                else: prev['type']=data['type']
            for candidate in data['images']:
                if candidate['url'] not in {x['url'] for x in prev['images']}:
                    prev['images'].append(candidate)
            if data['music'].get('detected'):
                prev['music']=dict(prev['music'], **{k:v for k,v in data['music'].items() if v})
            if mdx_story_still_music(node):
                prev['still_music_confirmed']=True
    # posts() is shared across parser versions; parser hooks cover alternate paths.
    posts = getattr(extr,'posts',None)
    if callable(posts):
        def posts_with_original(*args,**kwargs):
            for post in posts(*args,**kwargs):
                remember(post)
                yield post
        try: extr.posts=posts_with_original
        except (AttributeError,TypeError): mdx_debug('story posts metadata hook unavailable')
    def wrap_parser(parser):
        def parse_with_original(post,*args,**kwargs):
            remember(post)
            return parser(post,*args,**kwargs)
        return parse_with_original
    for name in ('_parse_post_rest','_parse_post_graphql','_parse_post'):
        parser=getattr(extr,name,None)
        if callable(parser):
            try: setattr(extr,name,wrap_parser(parser))
            except (AttributeError,TypeError): mdx_debug('story parser metadata hook unavailable')
    media_map = {}
    caption = ''
    audio_by_item = {}
    for message in extr:
        if len(message) < 3 or not isinstance(message[2], dict):
            continue
        typ, raw_url, info = message[:3]
        info = dict(info)
        if typ == Message.Directory:
            caption = caption or str(info.get('description') or '')
            continue
        if typ != Message.Url or not isinstance(raw_url, str):
            continue
        if raw_url.startswith('ytdl:'):
            raw_url = info.get('video_url') or next(iter(info.get('_fallback') or ()), '')
        if not mdx_media_url_ok(raw_url):
            continue
        ext = str(info.get('extension') or '').lower()
        if ext in ('mp3','m4a','aac','opus','webm') or info.get('audio_url') == raw_url:
            # gallery-dl audio has its own media_id; num identifies the source item.
            group = (str(info.get('post_id') or ''), str(info.get('num') or ''))
            if all(group):
                music = mdx_music_from_gallery(info)
                music['detected'] = True
                music['url'] = raw_url
                audio_by_item[group] = music
            continue
        video = ext == 'mp4' or info.get('video_url') == raw_url or \
            raw_url.lower().split('?',1)[0].endswith('.mp4')
        media_id = str(info.get('media_id') or info.get('story_media_id') or
                       info.get('pk') or '').strip()
        media_id = mdx_story_pk(media_id) or media_id
        if not media_id:
            # No trustworthy media ID: keep each distinct result, but no false merge.
            media_id = raw_url.split('?',1)[0]
        if media_id not in media_map:
            media_map[media_id] = {'photo': '', 'video': '', 'info': info, 'cover': '', 'media_id': media_id, 'variants': [], 'video_info': None}
        entry = media_map[media_id]
        entry['variants'].append((raw_url, 'video' if video else 'photo'))
        if video: entry['video_info']=info
        entry['video' if video else 'photo'] = raw_url
        picture = info.get('display_url') or info.get('thumbnail_url')
        if isinstance(picture,str) and mdx_media_url_ok(picture):
            entry['cover'] = picture
        if not entry['cover'] and not video:
            entry['cover'] = raw_url
        if not mdx_music_from_gallery(entry['info'])['detected'] and mdx_music_from_gallery(info)['detected']:
            entry['info'] = info
        if len(media_map) >= 100:
            break
    # Device 004: native photo pass may still expose video only if the tray
    # omits original_media_type. Query the exact selected item once, not the tray again.
    detail_status = {}
    detail_shapes = {}
    if photo_pass:
        attempts=0
        blocked=False
        for pk in dict.fromkeys(photo_targets):
            entry=media_map.get(pk)
            if not entry: continue
            evidence=originals.get(pk,{})
            parsed=mdx_story_original(entry.get('video_info') or entry['info'])
            kind=evidence.get('type') or parsed['type']
            if kind in ('video','conflict') or (evidence.get('type') and parsed['type'] and evidence['type']!=parsed['type']):
                detail_status[pk]='SKIP_VIDEO'; continue
            if not entry['video'] or (kind=='photo' and (evidence.get('images') or parsed['images'] or entry['photo'])):
                detail_status[pk]='SKIP_NATIVE'; continue
            if blocked or attempts>=3:
                detail_status[pk]='SKIP_LIMIT'; continue
            attempts+=1
            try:
                status,data,shape=mdx_story_detail_photo(extr,pk)
                detail_status[pk]=status
                detail_shapes[pk]=shape
                if data:
                    # Contradictory evidence must never turn a video poster into a photo.
                    if kind not in ('','photo'):
                        detail_status[pk]='CONFLICT'; continue
                    originals[pk]=dict(evidence,type='photo',images=data['images'],
                        music=dict(evidence.get('music') or {}, **{k:v for k,v in data['music'].items() if v}))
            except Exception as exc:
                code=mdx_scan_error_code(exc)
                detail_status[pk]=code
                if code in ('IG-RATE-429','IG-AUTH-202','IG-ACCESS-403','IG-AUTH-201','IG-NET-501'):
                    blocked=True
            mdx_debug('story exact detail · '+detail_status[pk])
    items = []
    for entry in media_map.values():
        group = (str(entry['info'].get('post_id') or ''), str(entry['info'].get('num') or ''))
        evidence=originals.get(entry['media_id'],{})
        # Some releases retain the original type in the yielded metadata.
        parsed=mdx_story_original(entry.get('video_info') or entry['info'])
        original_type=evidence.get('type') or parsed['type']
        if evidence.get('type') and parsed['type'] and evidence['type'] != parsed['type']:
            original_type='conflict'
        music = mdx_music_from_gallery(entry['info'])
        for k,v in (evidence.get('music') or {}).items():
            if v: music[k]=v
        if group in audio_by_item:
            audio = audio_by_item[group]
            music.update(detected=True, url=audio['url'])
            if not music.get('title'): music['title']=audio.get('title','')
        images=evidence.get('images') or parsed['images']
        # A same-item image URL is a source only when the original type is a still.
        # A normal video poster, even with music, is never promoted to a photo.
        if original_type == 'photo' and entry['video']:
            # The REST parser exposes image_versions2 as display_url. Use it
            # only after same-item original-photo evidence, never for unknown videos.
            if not images and not entry['photo']:
                info=entry.get('video_info') or entry['info']
                display=info.get('display_url')
                if isinstance(display,str) and mdx_media_url_ok(display) and display!=entry['video']:
                    images=[{'url':display,'width':0,'height':0}]
            if images:
                original=max(images,key=lambda x:x['width']*x['height'])['url']
                entry['photo']=original
                entry['variants'].extend((x['url'],'photo') for x in images)
            music.update(detected=True,static_photo=True)
        convertible_still = bool(entry['video'] and entry['photo'] and original_type=='photo')
        is_video = bool(entry['video']) and not convertible_still
        # Native photo-only items require actual music evidence. Preserve the
        # verified static photo + MP4 path and unknown-video recovery unchanged.
        if not entry['video']:
            confirmed = bool(evidence.get('still_music_confirmed') or
                             mdx_story_still_music(entry['info']) or group in audio_by_item)
            if not confirmed:
                music = {'detected':False,'url':'','title':'','start_ms':0,
                         'duration_ms':15000,'ready_video_url':''}
            else:
                music['detected']=True
            mdx_debug('story native still music · confirmed='+str(confirmed))
        source = entry['video'] if is_video else entry['photo']
        if not source: continue
        if convertible_still:
            music['ready_video_url'] = entry['video']
            music['photo_state']='available'
        elif is_video and original_type=='photo':
            music['photo_state']='missing'
        elif is_video and music.get('detected') and original_type not in ('video','photo'):
            music['photo_state']='unverified'
        mdx_debug('story source · original='+str(original_type or 'unknown')+
                  ' · photo='+str(music.get('photo_state','normal'))+
                  ' · music='+str(bool(music.get('detected'))))
        thumb = entry['photo'] if convertible_still else (entry['cover'] or entry['photo'])
        if not thumb or not mdx_media_url_ok(thumb):
            continue
        date = mdx_gallery_datetime(entry['info'].get('date') or
                                    entry['info'].get('post_date') or
                                    entry['info'].get('timestamp'))
        mdx_add_item(items, 'video' if is_video else 'photo', source, thumb,
                     date, f'{len(items)+1:02d} · 스토리 영상' if is_video else f'{len(items)+1:02d} · 스토리 사진', music)
        # The original scan may be an entire account/highlight. Never pass a
        # multi-item URL into the per-item audio fallback, which otherwise can
        # select a video belonging to a different story.
        numeric_pk = entry['media_id'] if re.fullmatch(r'\d{5,30}', entry['media_id']) else ''
        if not convertible_still: mdx_metadata(items[-1], entry['info'])
        else:
            # The video metadata describes the rendered MP4, not the original still.
            mdx_metadata(items[-1], {k:v for k,v in entry['info'].items() if k in ('owner','username','user','owner_username','media_id','pk')})
        if is_video and isinstance(entry.get('video_info'),dict): mdx_metadata(items[-1],entry['video_info'])
        for variant, variant_kind in entry['variants']:
            if variant_kind == items[-1]['kind']:
                mdx_add_candidate(items[-1],variant,'gallery-dl')
        if convertible_still:
            for image in images:
                mdx_add_candidate(items[-1],image['url'],'story-original',image['width'],image['height'])
        items[-1]['story_media_pk'] = numeric_pk
        if photo_pass:
            items[-1]['mdx_photo_evidence'] = original_type or 'unknown'
            items[-1]['mdx_photo_detail'] = detail_status.get(entry['media_id'],'NOT_RUN')
            items[-1]['mdx_photo_shape'] = evidence.get('shape','none')
            items[-1]['mdx_detail_shape'] = detail_shapes.get(entry['media_id']) or 'none'
            items[-1]['mdx_static_video'] = ('true' if getattr(extr,'_static_video',None) is True else
                'false' if getattr(extr,'_static_video',None) is False else 'unknown')
        if not items[-1]['owner'] and urllib.parse.urlsplit(url).path.strip('/').split('/')[1] != 'highlights':
            items[-1]['owner'] = urllib.parse.urlsplit(url).path.strip('/').split('/')[1]
        path_parts = urllib.parse.urlsplit(url).path.strip('/').split('/')
        if numeric_pk and len(path_parts) >= 2 and path_parts[0] == 'stories' and path_parts[1] != 'highlights':
            items[-1]['story_url'] = ('https://www.instagram.com/stories/' +
                                     path_parts[1] + '/' + numeric_pk + '/')
        elif numeric_pk and len(path_parts) == 3 and path_parts[:2] == ['stories', 'highlights']:
            # Gallery-dl's encoded highlight URL allows a specific media PK.
            # This avoids mistakenly choosing another highlight item as the audio/video fallback.
            token = base64.b64encode(('highlight:' + path_parts[2]).encode('utf-8')).decode('ascii')
            items[-1]['story_url'] = ('https://www.instagram.com/s/' + token +
                                     '?story_media_id=' + numeric_pk)
        else:
            items[-1]['story_url'] = ''
    if not items:
        raise MdxError('MDX_STORY_EMPTY')
    return items, caption


def mdx_is_regular_post(url):
    # Standard feed posts; exclude reels and stories.
    path = urllib.parse.urlsplit(url).path.strip('/').split('/')
    return bool(path and path[0] in ('p', 'tv'))


def mdx_gallery_post(loader, url):
    """Fallback post-only extractor. No media is downloaded during scan.

    gallery-dl returns Message.Directory with post metadata and Message.Url
    with media URL & metadata. Limit media count; never print cookies/URLs.
    """
    from gallery_dl import extractor, config
    from gallery_dl.extractor.message import Message

    mdx_gallery_configure(loader)
    regular_post = mdx_is_regular_post(url)
    # Feed posts: extract only original photos/videos, never a separate soundtrack.
    # Reels retain the existing audio handling and cover functionality.
    config.set(('extractor', 'instagram'), 'audio', not regular_post)

    extr = extractor.find(url)
    if extr is None or getattr(extr, 'category', '') != 'instagram':
        raise MdxError('gallery-dl이 Instagram 게시물 주소를 인식하지 못했어요.')
    shortcode = urllib.parse.urlsplit(url).path.strip('/').split('/')[1]
    caption = ''
    media = []
    post_music = {'detected': False, 'url': '', 'title': '', 'start_ms':0, 'duration_ms':15000}
    audio_track = None
    seen_media_ids = set()
    for message in extr:
        if len(message) < 3 or not isinstance(message[2], dict):
            continue
        typ, raw_url, info = message[:3]
        # Protect against cross-post/profile results.
        observed = info.get('post_shortcode') or info.get('sidecar_shortcode')
        if observed and str(observed) != shortcode:
            continue
        if typ == Message.Directory:
            if not caption:
                caption = str(info.get('description') or '')
            if not regular_post:
                candidate = mdx_music_from_gallery(info)
                if candidate.get('detected'):
                    post_music = candidate
            continue
        if typ != Message.Url or not isinstance(raw_url, str):
            continue
        if raw_url.startswith('ytdl:'):
            raw_url = info.get('video_url') or next(iter(info.get('_fallback') or ()), '')
        if not mdx_media_url_ok(raw_url):
            continue
        ext = str(info.get('extension') or '').lower()
        if ext in ('mp3', 'm4a', 'aac', 'webm', 'opus') or info.get('audio_url') == raw_url:
            # Audio is an optional soundtrack for an existing photo, not an
            # additional Photo Library item.
            audio_track = mdx_music_from_gallery(info)
            audio_track['detected'] = True
            audio_track['url'] = raw_url
            continue
        kind = 'video' if (ext == 'mp4' or info.get('video_url') == raw_url
                           or raw_url.lower().split('?', 1)[0].endswith('.mp4')) else 'photo'
        if not caption:
            caption = str(info.get('description') or '')
        thumb = info.get('display_url') or (raw_url if kind == 'photo' else '')
        if not isinstance(thumb, str) or not mdx_media_url_ok(thumb):
            # Cannot show an image preview without an actual image URL.
            if kind == 'photo':
                thumb = raw_url
            else:
                continue
        media_id = str(info.get('media_id') or '')
        if not media_id:
            media_id = raw_url.split('?', 1)[0]
        if media_id in seen_media_ids:
            for existing in media:
                if existing.get('source_id') == media_id and existing['kind'] == kind:
                    mdx_add_candidate(existing, raw_url, 'gallery-dl')
            continue
        seen_media_ids.add(media_id)
        when = mdx_gallery_datetime(info.get('date') or info.get('post_date'))
        mdx_add_item(media, kind, raw_url, thumb, when,
                     '영상' if kind == 'video' else '사진')
        mdx_metadata(media[-1], info)
        media[-1]['source_id'] = media_id
        if not regular_post:
            media[-1]['music'] = mdx_music_from_gallery(info)
        if len(media) >= 20:
            break
    if not media:
        raise MdxError('MDX_POST_EMPTY')
    music = audio_track or post_music
    if not regular_post and music.get('detected'):
        for item in media:
            if item['kind'] == 'photo' and not item['music'].get('detected'):
                item['music'] = dict(music)
    return media, caption


def mdx_story_scan_url(url):
    """Broaden one specific story link to the authorized account's active tray.

    This does not grant any permissions: gallery-dl still fetches Instagram
    stories using the same authenticated cookies. Highlight IDs stay scoped
    to the selected highlight, not the whole profile.
    """
    chunks = urllib.parse.urlsplit(url).path.strip('/').split('/')
    if len(chunks) == 3 and chunks[0] == 'stories' and chunks[1] != 'highlights' \
            and USERNAME.fullmatch(chunks[1]) and chunks[2].isdigit():
        return 'https://www.instagram.com/stories/' + chunks[1] + '/'
    return url


def mdx_story_focus_item(items, source_url):
    """Find the exact selected story, never guess by list position."""
    chunks = urllib.parse.urlsplit(source_url).path.strip('/').split('/')
    if len(chunks) != 3 or chunks[0] != 'stories' or chunks[1] == 'highlights' \
            or not chunks[2].isdigit():
        return ''
    matches = [it['id'] for it in items if it.get('story_media_pk') == chunks[2]]
    return matches[0] if len(matches) == 1 else ''


def mdx_story_scope(url):
    chunks = urllib.parse.urlsplit(url).path.strip('/').split('/')
    if chunks[0] != 'stories':
        return 'post'
    return 'highlight' if len(chunks) > 1 and chunks[1] == 'highlights' else 'story'


def mdx_carousel_metadata(items, payload):
    """Enrich matching carousel children only, without a second API call."""
    if not isinstance(payload, dict):
        return
    nodes = payload.get('carousel_media')
    if not isinstance(nodes, list):
        edges = (payload.get('edge_sidecar_to_children') or {}).get('edges', []) if isinstance(payload.get('edge_sidecar_to_children'), dict) else []
        nodes = [e.get('node') for e in edges if isinstance(e, dict)]
    for item in items:
        urls = {item.get('url'), item.get('thumbnail')} - {None, ''}
        matches = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            supplied = {v for k in ('video_url', 'display_url', 'thumbnail_url') if isinstance(v := node.get(k), str)}
            for key in ('video_versions', 'image_versions2', 'display_resources'):
                values = node.get(key)
                if isinstance(values, dict):
                    values = values.get('candidates')
                if isinstance(values, list):
                    supplied.update(v for c in values if isinstance(c, dict) for v in (c.get('url'), c.get('src')) if isinstance(v, str))
            if urls & supplied:
                matches.append(node)
        if len(matches) == 1:
            mdx_metadata(item, matches[0])


MDX_SCAN_ROUTES = []


def mdx_scan_error_code(exc):
    # Preserve an explicit restriction from any nested library exception.
    chain = []
    while exc is not None and id(exc) not in {id(x) for x in chain} and len(chain) < 8:
        chain.append(exc)
        exc = exc.__cause__ or exc.__context__
    codes = [mdx_error_info(x, 'scan')['mdx_error_code'] for x in chain]
    for code in ('IG-RATE-429','IG-AUTH-202','IG-ACCESS-403','IG-NET-501','IG-AUTH-201','IG-ACCESS-404'):
        if code in codes: return code
    return codes[0] if codes else 'IG-UNKNOWN-900'


def mdx_record_route(route, exc=None):
    code = mdx_scan_error_code(exc) if exc else 'PASS'
    MDX_SCAN_ROUTES.append(route + ':' + code)
    mdx_debug(route + ':' + code)


def mdx_public_reel(loader,url):
    script="""import sys,json,yt_dlp
class Quiet:
 def debug(self,*a): pass
 def warning(self,*a): pass
 def error(self,*a): pass
try:
 with yt_dlp.YoutubeDL(dict(quiet=True,no_warnings=True,logger=Quiet(),socket_timeout=7,retries=0,extractor_retries=0,noplaylist=True,skip_download=True,cachedir=False)) as y:
  d=y.extract_info(sys.argv[1],download=False)
 if not d or d.get('entries') is not None: raise ValueError('not a single reel')
 fields=('url','protocol','width','height','vcodec','acodec','has_drm')
 print(json.dumps(dict(id=d.get('id'),webpage_url=d.get('webpage_url'),thumbnail=d.get('thumbnail'),description=d.get('description'),uploader_id=d.get('uploader_id'),timestamp=d.get('timestamp'),formats=[{k:f.get(k) for k in fields} for f in d.get('formats',[])])))
except Exception:
 sys.exit(2)
"""
    proc=subprocess.run([sys.executable,'-c',script,url],capture_output=True,text=True,timeout=20)
    if proc.returncode: raise MdxError('MDX_POST_EMPTY')
    info=json.loads(proc.stdout)
    shortcode=urllib.parse.urlsplit(url).path.strip('/').split('/')[-1]
    observed=urllib.parse.urlsplit(str(info.get('webpage_url') or '')).path.strip('/').split('/')[-1]
    if shortcode not in (str(info.get('id')),observed): raise MdxError('MDX_POST_EMPTY')
    thumb=info.get('thumbnail')
    if not mdx_media_url_ok(thumb): raise MdxError('MDX_POST_EMPTY')
    choices=[f for f in info.get('formats',[]) if not f.get('has_drm') and f.get('protocol') in ('http','https') and mdx_media_url_ok(f.get('url')) and f.get('vcodec') not in (None,'none') and f.get('acodec') not in (None,'none')]
    if not choices: raise MdxError('MDX_POST_EMPTY')
    choices.sort(key=lambda x:mdx_num(x.get('width'))*mdx_num(x.get('height')),reverse=True)
    items=[]; date=mdx_gallery_datetime(info.get('timestamp'))
    mdx_add_item(items,'video',choices[0]['url'],thumb,date,'릴스 영상')
    owner=str(info.get('uploader_id') or '')
    if USERNAME.fullmatch(owner): items[0]['owner']=owner
    items[0]['source_id']=shortcode
    for f in choices[:4]: mdx_add_candidate(items[0],f['url'],'yt-dlp-public',f.get('width'),f.get('height'))
    return items,str(info.get('description') or '')


def mdx_enumerate(loader, url, owner):
    import instaloader
    chunks = urllib.parse.urlsplit(url).path.strip('/').split('/')
    items = []
    caption = ''
    if mdx_profile_name(url):
        return mdx_profile_items(loader,url)
    if chunks[0] in ('p', 'reel', 'reels', 'tv'):
        if getattr(loader, '_mdx_browser_cookie_pending', False):
            # gallery-dl already demonstrated browser-cookie media extraction
            # on this device. Avoid Instaloader 4.16's legacy GraphQL probing.
            try:
                result = mdx_gallery_post(loader, url)
                mdx_record_route('gallery-dl/session')
                return result
            except Exception as exc:
                mdx_record_route('gallery-dl/session', exc)
                raise
        try:
            post = instaloader.Post.from_shortcode(loader.context, chunks[1])
            caption = post.caption or ''
            if post.typename == 'GraphSidecar':
                for node in post.get_sidecar_nodes():
                    mdx_add_item(items, 'video' if node.is_video else 'photo',
                                 node.video_url if node.is_video else node.display_url,
                                 node.display_url, post.date_utc, '영상' if node.is_video else '사진')
                for info in (getattr(post,'_node',None), getattr(post,'_full_metadata_dict',None)):
                    mdx_carousel_metadata(items, info)
            else:
                mdx_add_item(items, 'video' if post.is_video else 'photo',
                             post.video_url if post.is_video else post.url,
                             post.url, post.date_utc, '영상' if post.is_video else '사진')
                for info in (getattr(post,'_node',None), getattr(post,'_full_metadata_dict',None)):
                    if isinstance(info,dict): mdx_metadata(items[-1],info)
            for item in items:
                item['owner'] = str(post.owner_username or '')
        except Exception as primary:
            # Only fall back for actual remote metadata/extraction failures.
            # Access restrictions and login failures retain their own codes.
            from instaloader import exceptions as ix
            mdx_record_route('Instaloader/public', primary)
            if mdx_scan_error_code(primary) in ('IG-RATE-429','IG-AUTH-202','IG-ACCESS-403','IG-ACCESS-404','IG-NET-501','IG-AUTH-201'):
                raise
            if not isinstance(primary, (ix.BadResponseException,
                                        ix.ConnectionException)):
                raise
            mdx_debug('Instaloader 조회 실패 · 대체 조회'); mdx_ui('01 PREPARE','미디어 다시 확인 중')
            try:
                items, caption = mdx_gallery_post(loader, url)
                mdx_record_route('gallery-dl/public')
            except Exception as alternative:
                # Keep detailed exception names locally without exposing
                # URLs/cookies; the user sees a stable Korean error code.
                mdx_record_route('gallery-dl/public', alternative)
                # Only opaque public extraction failures may try a separate public reel extractor.
                # Do not retry access/authentication/rate-limit failures with alternate services.
                if chunks[0] in ('reel','reels') and mdx_scan_error_code(alternative) in ('IG-SCAN-101','IG-SCAN-102','IG-SCAN-103','IG-UNKNOWN-900') and mdx_scan_error_code(primary) in ('IG-SCAN-101','IG-SCAN-102','IG-SCAN-103','IG-UNKNOWN-900'):
                    try:
                        result=mdx_public_reel(loader,url); mdx_record_route('yt-dlp/public'); return result
                    except Exception as fallback:
                        mdx_record_route('yt-dlp/public',fallback)
                raise
    elif chunks[0] == 'stories':
        try:
            result = mdx_gallery_story(loader, mdx_story_scan_url(url))
            mdx_record_route('gallery-dl/story')
            return result
        except Exception as exc:
            mdx_record_route('gallery-dl/story', exc)
            raise
    if not items:
        raise MdxError('접근할 수 있는 미디어를 찾지 못했어요.')
    for item in items:
        if not item['url'] or not item['thumbnail']:
            raise MdxError('Instagram이 미디어 주소를 제공하지 않았어요.')
    return items, caption

def mdx_photo_video(photo, sound, result, music):
    ffmpeg = shutil.which('ffmpeg')
    ffprobe = shutil.which('ffprobe')
    if not ffmpeg or not ffprobe:
        raise MdxError('음악 포함 MP4 생성에 필요한 ffmpeg/ffprobe가 없어요.')
    seconds = max(1.0, min(music.get('duration_ms', 15000) / 1000, 60.0))
    start = max(0.0, music.get('start_ms', 0) / 1000)
    # Preserve the complete photo in a 1080x1920 story canvas.
    scale = ('scale=1080:1920:force_original_aspect_ratio=decrease,'
             'pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p')
    errors = []
    for encoder in ('libx264', 'mpeg4'):
        cmd = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
               '-loop', '1', '-framerate', '24', '-i', str(photo),
               '-ss', str(start), '-i', str(sound),
               '-t', str(seconds), '-vf', scale,
               '-c:v', encoder, '-r', '24', '-pix_fmt', 'yuv420p',
               '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart',
               '-shortest', str(result)]
        if encoder == 'libx264':
            cmd[cmd.index('-c:v') + 2:cmd.index('-r')] = ['-preset', 'ultrafast', '-crf', '19']
        else:
            cmd[cmd.index('-c:v') + 2:cmd.index('-r')] = ['-q:v', '2']
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            errors.append(proc.stderr[-500:])
            result.unlink(missing_ok=True)
            continue
        tracks = mdx_probe_streams(result)
        if {'video', 'audio'}.issubset(tracks) \
                and result.is_file() and result.stat().st_size > 4096:
            return
        errors.append('ffprobe: audio/video stream missing')
        result.unlink(missing_ok=True)
    raise MdxError('음악 영상 합성 또는 음성 트랙 검사에 실패했어요.')


def mdx_probe_streams(path):
    ffprobe = shutil.which('ffprobe')
    if not ffprobe:
        return set()
    try: return {v['codec_type'] for v in mdx_probe_data(path)['streams']}
    except (MdxError,OSError,subprocess.SubprocessError): return set()

def mdx_try_gallery_video(loader, item, folder, result):
    """One additional same-item lookup, only a verified photo's actual AV rendition."""
    story_url=item.get('story_url',''); pk=item.get('story_media_pk','')
    if not mdx_story_pk(pk) or not story_url or not getattr(loader,'_mdx_browser_cookie_pending',False): return False
    if not (re.fullmatch(r'https://www\.instagram\.com/stories/[A-Za-z0-9._]+/\d+/',story_url) or re.fullmatch(r'https://www\.instagram\.com/s/aGlnaGxpZ2h0[A-Za-z0-9+/=]+\?story_media_id=\d+',story_url)): return False
    try:
        rows,_=mdx_gallery_story(loader,story_url)
        same=[x for x in rows if x.get('story_media_pk')==pk]
        if len(same)!=1: return False
        candidate=same[0]
        url=(candidate.get('music') or {}).get('ready_video_url')
        if not url and candidate['kind']=='video': url=candidate.get('url')
        if mdx_media_url_ok(url):
            try:
                mdx_download_file(loader,url,result)
                if {'video','audio'}.issubset(mdx_probe_streams(result)):
                    mdx_inspect(result,'video'); return True
            except Exception as exc: mdx_debug('exact AV fallback '+type(exc).__name__)
            result.unlink(missing_ok=True)
        # A separately exposed track may still be usable, but never use a poster as the source.
        music=candidate.get('music') or {}; audio=music.get('url')
        if item.get('kind')=='photo' and mdx_media_url_ok(item.get('url')) and mdx_media_url_ok(audio):
            photo=folder/('_mdx_exact_photo_'+item['id']+'.jpg'); sound=folder/('_mdx_exact_audio_'+item['id']+'.m4a')
            try:
                mdx_download_file(loader,item['url'],photo); mdx_inspect(photo,'photo')
                mdx_download_file(loader,audio,sound,100*1024**2)
                mdx_photo_video(photo,sound,result,music)
                mdx_inspect(result,'video'); return True
            finally:
                photo.unlink(missing_ok=True); sound.unlink(missing_ok=True)
    except Exception as exc:
        mdx_debug('exact story music fallback '+mdx_scan_error_code(exc))
    result.unlink(missing_ok=True)
    return False


def mdx_date(path, kind, stamp, mode):
    if mode != 'original' or not stamp:
        return
    when = dt.datetime.fromisoformat(stamp)
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    os.utime(path, (when.timestamp(), when.timestamp()))
    if kind == 'photo' and path.suffix.lower() in ('.jpg', '.jpeg'):
        try:
            import piexif
            timestamp = when.astimezone().strftime('%Y:%m:%d %H:%M:%S').encode()
            exif = piexif.load(str(path))
            exif['0th'][piexif.ImageIFD.DateTime] = timestamp
            exif['Exif'][piexif.ExifIFD.DateTimeOriginal] = timestamp
            exif['Exif'][piexif.ExifIFD.DateTimeDigitized] = timestamp
            piexif.insert(piexif.dump(exif), str(path))
        except Exception as exc:
            print('EXIF 날짜 기록 경고:', type(exc).__name__, flush=True)
    elif kind == 'video' and shutil.which('ffmpeg'):
        output = path.with_name(path.stem + '.dated.mp4')
        utc = when.astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        proc = subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-nostdin',
                               '-y','-i',str(path),'-map','0','-c','copy',
                               '-metadata','creation_time='+utc,
                               '-movflags','use_metadata_tags',str(output)],
                              capture_output=True, text=True)
        if proc.returncode == 0 and output.is_file() and output.stat().st_size > 4096:
            output.replace(path)
        else:
            output.unlink(missing_ok=True)
            print('영상 날짜 메타데이터 기록 경고', flush=True)
        os.utime(path, (when.timestamp(), when.timestamp()))

# Selection-only JPEGs must never be reused for the final download.
MDX_PREVIEW_PLACEHOLDER = {'photo': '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', 'video': '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAQDAwQDAwQEBAQFBQQFBwsHBwYGBw4KCggLEA4RERAOEA8SFBoWEhMYEw8QFh8XGBsbHR0dERYgIh8cIhocHRz/2wBDAQUFBQcGBw0HBw0cEhASHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBz/wAARCADwAUADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD7oooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooqpdXTxSRwQRiSeQE8nAQep9qALdFUP7LWbm7mluD/AHSdq59QB0o/sSx/54f+Pt/jQBfoqh/Ylj/zw/8AH2/xo/sSx/54f+Pt/jQBfoqh/Ylj/wA8P/H2/wAaP7Esf+eH/j7f40AX6Kof2JY/88P/AB9v8aP7Esf+eH/j7f40AX6Kof2JY/8APD/x9v8AGj+xLH/nh/4+3+NAF+iqH9iWP/PD/wAfb/Gj+xLH/nh/4+3+NAF+iqH9iWP/ADw/8fb/ABo/sSx/54f+Pt/jQBfoqh/Ylj/zw/8AH2/xo/sSx/54f+Pt/jQBfoqh/Ylj/wA8P/H2/wAaP7Esf+eH/j7f40AX6Kof2JY/88P/AB9v8aP7Esf+eH/j7f40AX6Kof2JY/8APD/x9v8AGj+xLH/nh/4+3+NAF+iqH9iWP/PD/wAfb/Gj+xLH/nh/4+3+NAF+iqH9iWP/ADw/8fb/ABo/sSx/54f+Pt/jQBfoqh/Ylj/zw/8AH2/xo/sSx/54f+Pt/jQBfoqh/Ylj/wA8P/H2/wAaP7Esf+eH/j7f40AX6Kof2JY/88P/AB9v8aP7Jij5tnlt26/IxIJ7ZB60AX6KpW9zKk/2W5Ub9uUlHAkx7dj7VdoAKKKKACiiigAqhpf75Zrs9bhyQe+0cAH9av1Q0T/kGQf8C/8AQjQBfooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooApapGXs3dMCSEiVSexHP8s1aikE0SSLkK6hhnrzUV9/x43P/XNv5Gix/wCPG2/65r/IUAWKKKKACiiigAqhon/IMg/4F/6Eav1Q0T/kGQf8C/8AQjQBfooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAr33/Hjc/8AXNv5Gix/48bb/rmv8hRff8eNz/1zb+Rosf8Ajxtv+ua/yFAFiiiigAooooAKoaJ/yDIP+Bf+hGr9UNE/5BkH/Av/AEI0AX6KKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKAK99/x43P/AFzb+Rosf+PG2/65r/IUX3/Hjc/9c2/kaLH/AI8bb/rmv8hQBYooooAKKKKACqGif8gyD/gX/oRq/VDRP+QZB/wL/wBCNAF+iiigAooooAKKKKACiiigAooooAKKKKACiiuJ8TeLtXj11PDvhjTre81fyRczzXchS3tYycLuxySSOg570G+Hw868uSHq7uyS7ts7aivK7n4jeJ/B9/a2ni7w6t0t6SltPoG6XzJB/B5bkHOOev0B5xc8M+Pb7xL8Q5NO/s/VdM01NJM/2TU7RYZGlEyr5g6krtOOuMg8UHZLKMRGDq6OKV7ppppdrHpFFZ+u6iukaJqOoO4RbW3kmLHttUn+lZfw/wBWudd8F6JqN5crc3dzbq8sqqAC3fgAAEHjj0oOJUJui6/RNL5tN/odJRXI6DrV9e+O/F+mTz77HT0sjbx7FGwyI5fkDJyQOpPtXXUBXoyoyUZdk/8AwJJr8GFFFFBiFFFFABRRRQAUUUUAFFFFABRRRQBXvv8Ajxuf+ubfyNFj/wAeNt/1zX+Qovv+PG5/65t/I0WP/Hjbf9c1/kKALFFFFABRRRQAVQ0T/kGQf8C/9CNX6oaJ/wAgyD/gX/oRoAv0UUUAFFFFABRRRQAUUUUAFFFFABRRRQAV51r8Wr+EfGdx4lsNJuNX0zUraOC8t7TBuIXjJ2uqn7wIOMCvRa5zx7rt34Z8H6vq1jAJru1h3IjDIByBuI9ADuPsKDtwE5KsqcYqXP7rT0Tu116a2d/I4zU7fxH8T7vT5bS2u/C1jpU32qG51K1V7iWfGBiEtgKAW5JOSRxxTfDWmazpfxeeLW9d/tm5bQGZJ/siW+xftC/LtU4PIJz71Np3gefxBZRahP8AEjXbqWVQ5l0y7SGDJ9EUEYpfBN1cWvj6/wBFm1S38QLb6eJF1QxJ9oth5gH2eSRfvA/ewTnjpQe7KolRq0qTi4xi1bld1rq+aS5t902r9F0NLxHZ6p461V9ANnPZeGbWVWv7qYbWvsYYRRD+503N7YHvJpvh3V/BuvGPQ4obrwvqE5kms3cRtp7t954+xQ9dnY9O9XPiX4hvvDPhd7vT3jhnknitzdSruS1V2wZWHcD+ZFYMPw9lvbdb1/iN4jmdhu8+2vkSA+4QAjH40HHRm3hlzyUKburWbu9LydtntZ3v0SsZv/CDaB40+KHjQ65Yfa/scdh5P76SPZuibd9xhnO0dfSvX682+GuoTya/4n06a8tNYNmYB/bMMKo8+VbEcjLwzJ0zk9TXpNBzZtUq+1jRnJtQjFJXdvhjqk9r72sn3Ciiig8oKKKKACiiigAooooAKKKKACiiigCvff8AHjc/9c2/kaLH/jxtv+ua/wAhRff8eNz/ANc2/kaLH/jxtv8Armv8hQBYooooAKKKKACqGif8gyD/AIF/6Eav1Q0T/kGQf8C/9CNAF+iiigAooooAKKKKACiiigAooooAKKKKACkZVdWVlDKwwQRkEUtFAHC3vwb8DX9w083h63WRjkiGSSJf++UYD9K6fRPDuleG7T7LpNhBZwE5KwpjcfUnqT7mtOig6auNxNaHs6tSUl2bbX3Edxbw3cEkFxEk0EilXjkUMrA9QQeorhpvgt4EnuDO3h6EOTnCTSqv/fIYD9K72igVDF18Pf2NRxv2bX5FLStIsNDs0s9Ns4LS1TkRQoFXPrx1PvV2iigxlKU25Sd2wooooJCiiigAooooAKKKKACiiigAooooAr33/Hjc/wDXNv5Gix/48bb/AK5r/IUX3/Hjc/8AXNv5Gix/48bb/rmv8hQBYooooAKKKKACqGif8gyD/gX/AKEav1Q0T/kGQf8AAv8A0I0AX6KKKACiiigAooooAKKKKACiivNdL8L6H4i8d+OZNY0bTtRkhubVI2vLZJii/ZYzgFgcDJJwPWgDvdV1az0Sz+2X03k24kji37S3zSOqIMAE8syj8eau14lJbQ2Pw/8AEdpawxwWtv4rjjihiUKkajUIMKqjgD2Fd543n0SS90jTdT8LDxFeXXnPbW/2e3k2BAu9szsqr95ehyadgOxrOsdf03UdEi1uC7j/ALKlg+0rcyZjQRYzvO7G0Y55xiuP8EeHm03xRrl/beGP+Ed0q5s7aGO1xbp5kqNMXfbA7KOHQZJyce1Y+kqz/s4FVBZm8NSgADJJ+ztQB6wjrIiujBlYZBByCKit7y3uzMLeeKYwyGKTy3DbHGMqcdCMjg+teW6b442adaL/AMLK8BR7YkGx7b5l4HB/00c/hWv8JrhrzT/Edyb21vhNrVw4urNdsMw2xjcg3Nxx/ePTrRYD0GqU+rWdvqdnpks229vI5JYY9pO9Y9oc5xgY3r1PfjvXm3xG8FeFY9HXStO8NaLFruuSi0tHhsYlljJOZJgQuQETcxbsQO5FdDrChPiZ4OUdF07UQM/71rQB2tZdr4m0S+1CTT7XWNPnv48h7aK5RpVx1yoORUXi7T77VvC2s2GmT+RqF1aSxQS527XZSAc9ue/auB1S0i8SeG9M8O6X4d1HStTtpbcpK9kYU0wo6lpEmI2OQAQNhbdnngmgD0pNWs31abSlmzfwwJcvFtPEbsyq2cY5KMMZzx9Ko6t4u0fRLtLO6uma+dPMFrbQyXE23+95cas2PfGK5bQrObSfibrYvdXutQxolpIbi9WFCi+fccfu0RcDBPIzyeemMqXxTouj+JdW1rRPGHg+6TVhEbi1vtVSEq8abAUlXf8AKQB8pU85IPJosB6BpHivSNcuZLWzuj9siXe9rPE8EyrnG4xyBWxnvjFbNeUW3inQ9U8Tadrut+MfCNudMjlS2tLHVI5MmQAMXlYqSMDhQo55JOBXqysrqrKwZWGQQcgikAtFFFABRRRQAUUUUAFFFFAFe+/48bn/AK5t/I0WP/Hjbf8AXNf5Ci+/48bn/rm38jRY/wDHjbf9c1/kKALFFFFABRRRQAVQ0T/kGQf8C/8AQjV+qGif8gyD/gX/AKEaAL9FFFABRRRQAUUUUAFFFFABXLXHgtzrOpapYeIdX02XUmje4itltnRmRAgI82FyPlUdDXU0UAeZ+MPDkPhrwFdW8V1c3clzrNndTT3JTfJI99CWJ2Kqj6ACut1/wsuuX2m38ep32nX2niVYZ7QRE7ZAoYESI6n7o7ZrfooA5608O6la3MU0vi3WrqNDloJorMJIPQ7LdWx9CDXOfDubVoPhb4QOk2Vldymxi3reXb24UbeoKxSZPtgfWvRKKAPPtR07xpf+ItE1f+yPD6f2Ylwvlf2vMfM81VHX7Lxjb6HOe1dNpdz4jmuCup6XpVrb7TiS11GS4fd2G1oEGOvO78K26KAOb8P+El0q9m1XUL2TVNdnTy3vZUCCOPOfLiQcRpnnAySeSTWfrf8AyU7wh/2D9S/9Ctq7SigArwHSfiVcw23hSHUdX05Y7XUZmvmi1Z5r0xJFcEie38sEKCF6s3ITjkY9+opgee+B9e1JdSvbfxBDdWsmt3Ml9pa3BZtsG0AQHPCSKqbyn+2cZw2KGpeJ4x4z8Q6fqvjv/hHLeyNuLS38yzi8xWiDM2Z42LfMSODgV6jRQB5hpPiZH8a6Hp2leOf+EjtLuO5a7h32cvk7FUo2YI1K8kjk4Nen0UUgCiiigAooooAKKKKACiiigCvff8eNz/1zb+Rosf8Ajxtv+ua/yFF9/wAeNz/1zb+Rosf+PG2/65r/ACFAFiiiigAooooAKoaJ/wAgyD/gX/oRq/VDRP8AkGQf8C/9CNAF+iiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigCvff8eNz/1zb+Rosf8Ajxtv+ua/yFF9/wAeNz/1zb+Rosf+PG2/65r/ACFAFiiiigAooooAKoaJ/wAgyD/gX/oRq/VDRP8AkGQf8C/9CNAF+iiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigCvff8eNz/1zb+Rosf8Ajxtv+ua/yFF9/wAeNz/1zb+Rosf+PG2/65r/ACFAFiiiigAooooAKoaJ/wAgyD/gX/oRq/VDSf3cD2x+9buy89SM5Bx2zmgC/RRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQAUUUUAFFFFABRRRQBXvv+PG5/65t/I0WP8Ax423/XNf5Co9Ul8uxmAG5pB5ar3JPHFWIIvIgiiznYoXPrgUASUUUUAFFFFABVK5t5kmW5tdu/GJEJwJB2/H396u0UAUo9UtnbY7mGQDJSUbSPz4qX7da/8APzD/AN9ipZIo5l2yIrqDnDDIqL7Da/8APtD/AN8CgA+3Wv8Az8w/99ij7da/8/MP/fYo+w2v/PtD/wB8Cj7Da/8APtD/AN8CgA+3Wv8Az8w/99ij7da/8/MP/fYo+w2v/PtD/wB8Cj7Da/8APtD/AN8CgA+3Wv8Az8w/99ij7da/8/MP/fYo+w2v/PtD/wB8Cj7Da/8APtD/AN8CgA+3Wv8Az8w/99ij7da/8/MP/fYo+w2v/PtD/wB8Cj7Da/8APtD/AN8CgA+3Wv8Az8w/99ij7da/8/MP/fYo+w2v/PtD/wB8Cj7Da/8APtD/AN8CgA+3Wv8Az8w/99ij7da/8/MP/fYo+w2v/PtD/wB8Cj7Da/8APtD/AN8CgA+3Wv8Az8w/99ij7da/8/MP/fYo+w2v/PtD/wB8Cj7Da/8APtD/AN8CgA+3Wv8Az8w/99ij7da/8/MP/fYo+w2v/PtD/wB8Cj7Da/8APtD/AN8CgA+3Wv8Az8w/99ij7da/8/MP/fYo+w2v/PtD/wB8Cj7Da/8APtD/AN8CgA+3Wv8Az8w/99ij7da/8/MP/fYo+w2v/PtD/wB8Cj7Da/8APtD/AN8CgA+3Wv8Az8w/99ij7da/8/MP/fYo+w2v/PtD/wB8Cj7Da/8APtD/AN8CgA+3Wv8Az8w/99ij7da/8/MP/fYo+w2v/PtD/wB8Cj7Da/8APtD/AN8CgA+3Wv8Az8w/99ij7da/8/MP/fYo+w2v/PtD/wB8Cj7Da/8APtD/AN8CgA+3Wv8Az8w/99ij7da/8/MP/fYo+w2v/PtD/wB8Cj7Da/8APtD/AN8CgA+3Wv8Az8w/99io5dUtY8ATLIzfdWP5iT6cVJ9htf8An2h/74FSRQRQZ8qJEz12qBmgCpFFNdTrPOoWFRmKE9Qf7ze/8s1foooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooA/9k='}


def mdx_make_preview(loader, item, job):
    raw_dir = job / 'thumbnails'
    view_dir = job / 'previews'
    raw_dir.mkdir(exist_ok=True)
    view_dir.mkdir(exist_ok=True)
    item_id = str(item['id'])
    if not MEDIA_ID.fullmatch(item_id):
        raise MdxError('선택한 미디어 목록이 잘못됐어요.')
    kind = 'video' if item['kind'] == 'video' else 'photo'
    raw = raw_dir / ('mdx_' + item_id + '.jpg')
    label = '영상' if kind == 'video' else '사진'
    display = view_dir / ('mdx_' + item_id + '_' + label + '.jpg')
    temp = view_dir / ('_mdx_' + item_id + '.jpg')
    item['thumb_path'] = ''
    item['preview_available'] = False
    try:
        url = item.get('thumbnail') or (item.get('url') if kind == 'photo' else '')
        mdx_download_file(loader, url, raw, 20 * 1024**2)
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            raise MdxError('미리보기 JPEG 변환 도구가 없어요.')
        proc = subprocess.run([ffmpeg, '-v', 'error', '-xerror', '-nostdin', '-y',
             '-i', str(raw), '-map', '0:v:0', '-frames:v', '1',
             '-vf', 'scale=320:320:force_original_aspect_ratio=decrease',
             '-c:v', 'mjpeg', '-pix_fmt', 'yuvj420p', '-q:v', '5', str(temp)],
             capture_output=True, timeout=15)
        if proc.returncode or not temp.is_file() or temp.stat().st_size < 128:
            raise MdxError('미리보기 JPEG 생성 실패')
        with temp.open('rb') as f:
            if f.read(2) != b'\xff\xd8':
                raise MdxError('미리보기 JPEG 형식 오류')
        temp.replace(display)
        item['thumb_path'] = f'mdx_instagram/mdx_jobs/{job.name}/thumbnails/{raw.name}'
        item['preview_available'] = True
        mdx_debug('PREVIEW PASS '+item_id)
    except Exception as exc:
        temp.unlink(missing_ok=True)
        raw.unlink(missing_ok=True)
        display = view_dir / ('mdx_' + item_id + '_' + label + '_미리보기없음.jpg')
        temp.write_bytes(base64.b64decode(MDX_PREVIEW_PLACEHOLDER[kind]))
        temp.replace(display)
        mdx_debug('PREVIEW FAIL '+item_id+' '+type(exc).__name__)
    item['preview_path'] = f'mdx_instagram/mdx_jobs/{job.name}/previews/{display.name}'
    item['preview_name'] = display.name


def mdx_native_preview_url(item):
    """Only expose an already discovered HTTPS image CDN resource to Shortcuts."""
    url = item.get('thumbnail') or (item.get('url') if item.get('kind') == 'photo' else '')
    if not isinstance(url, str) or not mdx_media_url_ok(url):
        return ''
    host = (urllib.parse.urlsplit(url).hostname or '').lower()
    return url if host.endswith(('.cdninstagram.com', '.fbcdn.net')) else ''


def mdx_preview_payload(item, job):
    """Return a small selection-only JPEG through the existing result JSON."""
    name = str(item.get('preview_name') or '')
    item_id = str(item.get('id') or '')
    if not MEDIA_ID.fullmatch(item_id):
        raise MdxError('선택한 미디어 목록이 잘못됐어요.')
    kind = 'video' if item.get('kind') == 'video' else 'photo'
    label = '영상' if kind == 'video' else '사진'
    try:
        if Path(name).name != name or not name.startswith('mdx_'+item_id+'_'):
            raise ValueError('preview name')
        path = job / 'previews' / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 256*1024:
            raise ValueError('preview size')
        data = path.read_bytes()
        if len(data) < 128 or not data.startswith(b'\xff\xd8') or not data.endswith(b'\xff\xd9'):
            raise ValueError('preview JPEG')
    except (OSError, ValueError) as exc:
        data = base64.b64decode(MDX_PREVIEW_PLACEHOLDER[kind])
        name = 'mdx_'+item_id+'_'+label+'_미리보기없음.jpg'
        item['preview_available'] = False
        mdx_debug('PREVIEW PAYLOAD FALLBACK '+item_id+' '+type(exc).__name__)
    mdx_debug('PREVIEW JSON '+item_id+' bytes='+str(len(data))+' actual='+str(bool(item.get('preview_available'))))
    return {'preview_b64': base64.b64encode(data).decode('ascii'), 'preview_name': name}


def mdx_scan(loader, request, job):
    mdx_ui('게시물 분석', '사진·영상 구성 확인 중')
    url = mdx_url(request.get('mdx_url'))
    save_mode = request.get('mdx_save_mode') or 'all'
    date_mode = request.get('mdx_date_mode') or 'original'
    music_mode = request.get('mdx_music_mode', 'photo_only')
    if save_mode not in ('all', 'selected') or date_mode not in ('original', 'download') \
            or music_mode not in ('photo_only', 'with_audio', 'both'):
        raise MdxError('다운로드 옵션이 올바르지 않아요.')
    items, caption = mdx_enumerate(loader, url, str(request.get('mdx_owner') or '').strip())
    if mdx_is_regular_post(url):
        # No feed-post music-to-MP4 option, even with old metadata or stale choices.
        music_mode = 'photo_only'
        for item in items:
            item['music'] = {'detected': False, 'url': '', 'title': '',
                             'start_ms': 0, 'duration_ms': 15000}
    story_scope = mdx_story_scope(url)
    story_focus_item = mdx_story_focus_item(items, url) if story_scope == 'story' else ''
    global mdx_ui_title, mdx_ui_format
    mdx_ui_title = '@'+items[0]['owner'] if items and items[0].get('owner') else ''
    mdx_ui_format = f'미디어 {len(items)}개'
    mdx_ui('탐색 완료', f'미디어 {len(items)}개')
    for idx,item in enumerate(items,1):
        mdx_ui('01 PREPARE',f'미리보기 준비 {idx}/{len(items)}')
        # A single item has no selection screen; retain its normal cover/cache path.
        if len(items) == 1:
            thumbs = job / 'thumbnails'
            thumbs.mkdir(exist_ok=True)
            thumb = thumbs / ('mdx_' + item['id'] + '.jpg')
            try:
                mdx_download_file(loader, item['thumbnail'], thumb, 20 * 1024**2)
                item['thumb_path'] = f'mdx_instagram/mdx_jobs/{job.name}/thumbnails/{thumb.name}'
            except Exception as exc:
                mdx_debug('미리보기 누락: '+item['id']+' '+type(exc).__name__)
            item['preview_path'] = item['thumb_path']
            item['preview_name'] = thumb.name
            item['preview_available'] = bool(item['thumb_path'])
        else:
            mdx_make_preview(loader, item, job)
    music_items = [it for it in items if (it.get('music') or {}).get('detected') and (it['kind']=='photo' or (it.get('music') or {}).get('photo_state') in ('missing','unverified'))]
    previews = [mdx_preview_payload(it, job) if len(items)>1 else {'preview_b64':'','preview_name':it['preview_name']} for it in items]
    mdx_json(job / 'mdx_manifest.json', {
        'mdx_job_id': job.name, 'mdx_url': url, 'mdx_caption': caption,
        'mdx_items': items, 'mdx_save_mode': save_mode,
        'mdx_date_mode': date_mode, 'mdx_music_mode': music_mode,
        'mdx_shared': mdx_is_shared(request.get('mdx_shared')),
        'mdx_authenticated': bool(getattr(loader, '_mdx_browser_cookie_pending', False)),
        'mdx_auth_generation': str(getattr(loader, '_mdx_connection_generation', '')),
        'mdx_build': MDX_BUILD,
    })
    mdx_report(job, 'scan_ready', f'{len(items)}개 미디어를 찾았어요.',
               mdx_items=[{**{k:it[k] for k in ('id','kind','label','preview_name','preview_available')},
                           'thumb_path': it['preview_path'],
                           'preview_url': mdx_native_preview_url(it),
                           'music_detected': bool((it.get('music') or {}).get('detected')),
                           **preview}
                          for it,preview in zip(items,previews)], mdx_save_mode=save_mode,
               mdx_item_count=len(items), mdx_story_scope=story_scope,
               mdx_story_focus_item=story_focus_item,
               mdx_music_count=len(music_items),
               mdx_music_ids=[it['id'] for it in music_items],
               mdx_music_available=bool(music_items),
               mdx_reel_cover=url.split('/')[3] in ('reel','reels'))

def mdx_mux_video_music(video_path, sound_path):
    """Preserve original video stream and attach an accessible audio track.

    Avoid re-encoding original video. Never replace it without verifying
    that the new MP4 really contains video and audio tracks.
    """
    ffmpeg = shutil.which('ffmpeg')
    ffprobe = shutil.which('ffprobe')
    if not ffmpeg or not ffprobe:
        raise MdxError('영상 음원 합성에 ffmpeg와 ffprobe가 필요해요.')
    result = video_path.with_name(video_path.stem + '_mdx_muxed.mp4')
    cmd = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
           '-i', str(video_path), '-i', str(sound_path),
           '-map', '0:v:0', '-map', '1:a:0',
           '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k', '-shortest',
           '-movflags', '+faststart', str(result)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0 or not result.is_file() or result.stat().st_size <= 4096:
            raise MdxError('영상과 음악을 결합하지 못했어요.')
        if not {'video','audio'}.issubset(mdx_probe_streams(result)):
            raise MdxError('합성 MP4에 영상/음성 트랙이 모두 포함되지 않았어요.')
        result.replace(video_path)
    finally:
        result.unlink(missing_ok=True)


def mdx_recover_story_photos(loader, manifest, selected_items, music_mode):
    """One bounded native photo extraction for unresolved selected stills.

    No previews, frame captures, new login, or mixing other story IDs.
    A native photo result must be a real image rendition, not a poster.
    """
    if music_mode not in ('photo_only','both') or mdx_story_scope(manifest['mdx_url']) == 'post':
        return {}
    pending = [i for i in selected_items if i['kind']=='video' and
               (i.get('music') or {}).get('photo_state') in ('missing','unverified')]
    if not pending: return {}
    for i in pending: i['mdx_photo_retry']='NO_SESSION'
    if not getattr(loader,'_mdx_browser_cookie_pending',False): return {}
    targets = {i['story_media_pk']:i for i in pending if mdx_story_pk(i.get('story_media_pk'))}
    for i in pending: i['mdx_photo_retry']='NO_ID'
    if not targets: return {}
    for i in targets.values(): i['mdx_photo_retry']='NO_PHOTO'
    # Exact link for a single item, same authorized tray once for multiple items.
    source = next(iter(targets.values())).get('story_url','') if len(targets)==1 else ''
    if not (re.fullmatch(r'https://www\.instagram\.com/stories/[A-Za-z0-9._]{1,30}/\d+/',source) or
            re.fullmatch(r'https://www\.instagram\.com/s/aGlnaGxpZ2h0[A-Za-z0-9+/=]+\?story_media_id=\d+',source)):
        source = mdx_story_scan_url(manifest['mdx_url'])
    recovered = {}
    try:
        from gallery_dl import config
        from importlib.metadata import version
        try: ver=version('gallery-dl')
        except Exception: ver='unknown'
        if not re.fullmatch(r'[0-9A-Za-z.+-]{1,40}',ver): ver='unknown'
        for i in targets.values(): i['mdx_photo_gallery_version']=ver
        mdx_ui('01 PREPARE','원본 사진 추가 확인 중')
        mdx_debug('story native photo pass · gallery-dl='+ver+' · targets='+str(len(targets)))
        try: candidates,_=mdx_gallery_story(loader,source,photo_pass=True,photo_targets=tuple(targets))
        finally: config.set(('extractor','instagram'),'static-videos',True)
        for pk,original in targets.items():
            matched=[c for c in candidates if c.get('story_media_pk')==pk]
            # Never promote a video poster or a conflicting source type.
            if len(matched)!=1:
                original['mdx_photo_retry']='NO_MATCH' if not matched else 'AMBIGUOUS'
                continue
            candidate=matched[0]
            for key in ('mdx_photo_detail','mdx_photo_shape','mdx_detail_shape','mdx_static_video'):
                original[key]=candidate.get(key,'none')
            if candidate['kind']!='photo' or candidate.get('mdx_photo_evidence') in ('video','conflict'):
                original['mdx_photo_retry']='VIDEO_ONLY'
                continue
            if not mdx_media_url_ok(candidate.get('url')):
                original['mdx_photo_retry']='NO_PHOTO'
                continue
            # Preserve original item identity and date; use only photo-pass candidates.
            photo=dict(original, kind='photo',url=candidate['url'],thumbnail=candidate['thumbnail'],
                       candidates=candidate['candidates'],thumb_path='',preview_path='')
            photo['music']=dict(original.get('music') or {},photo_state='available')
            photo.pop('mdx_optional_quality_url',None)
            recovered[original['id']]=photo
            original['mdx_photo_retry']='DETAIL_PASS' if candidate.get('mdx_photo_detail')=='PASS' else 'PASS'
    except Exception as exc:
        code=mdx_scan_error_code(exc)
        # Stop after this one native lookup even on access or authentication failure.
        for i in targets.values():
            if i['id'] not in recovered: i['mdx_photo_retry']=code
    mdx_debug('story native photo pass · recovered='+str(len(recovered))+' / '+str(len(targets)))
    return recovered


def mdx_music_work(selected_items,music_mode,recovered=None):
    work=[]
    for item in selected_items:
        music=item.get('music') or {}
        if item['kind']=='video' and music.get('photo_state') in ('missing','unverified'):
            if music_mode in ('photo_only','both'):
                photo=(recovered or {}).get(item['id'])
                work.append((photo,'photo_only') if photo is not None else (item,'missing_photo'))
            if music_mode in ('with_audio','both'): work.append((item,'with_audio'))
        elif music_mode=='both' and item['kind']=='photo' and music.get('detected'):
            work.extend(((item,'photo_only'),(item,'with_audio')))
        else:
            mode='with_audio' if music_mode=='both' or (item['kind']=='video' and music.get('detected')) else music_mode
            work.append((item,mode))
    return work


def mdx_download(loader, request, job):
    manifest = json.loads((job / 'mdx_manifest.json').read_text(encoding='utf-8'))
    if manifest.get('mdx_build') != MDX_BUILD or manifest.get('mdx_job_id') != job.name:
        raise MdxError('이전 탐색 작업을 찾지 못했어요.')
    items = manifest['mdx_items']
    selected = str(request.get('mdx_selected', 'all'))
    # Selection and music mode are decided AFTER scan_ready in Shortcuts.
    music_mode = str(request.get('mdx_music_mode') or manifest.get('mdx_music_mode', 'photo_only'))
    if music_mode not in ('photo_only','with_audio','both'):
        raise MdxError('음악 저장 선택이 올바르지 않아요.')
    if mdx_is_regular_post(manifest['mdx_url']):
        # Defense in depth: ignore an outdated with_audio request for feed posts.
        music_mode = 'photo_only'
    ids = {item['id'] for item in items} if selected == 'all' else \
        {s.strip() for s in selected.split(',') if s.strip()}
    if not ids or any(not MEDIA_ID.fullmatch(x) for x in ids) or \
            not ids.issubset({item['id'] for item in items}):
        raise MdxError('선택한 미디어 목록이 잘못됐어요.')
    selected_items = [it for it in items if it['id'] in ids]
    global mdx_ui_title,mdx_ui_format,mdx_ui_item,mdx_active_request
    mdx_active_request=manifest
    mdx_ui_title='@'+items[0]['owner'] if items and items[0].get('owner') else ''
    mdx_ui_format=f'선택 {len(selected_items)}개 / 전체 {len(items)}개'
    if len(items)==1 and len(selected_items)==1 and not manifest.get('mdx_authenticated'):
        selected_items[0]['mdx_optional_quality_url']=manifest['mdx_url']
    dest = job / 'media'
    dest.mkdir(exist_ok=True)
    (job / 'saved').mkdir(exist_ok=True)
    outputs, failures, warnings_out = [], [], []
    quality = []
    try:
        bridge = mdx_photo_access()
    except Exception as exc:
        bridge = None
        mdx_ui('01 PREPARE','갤러리 권한 또는 저장 브리지 확인 실패 · 파일 앱 대체 저장')
    started = time.monotonic()
    is_reel = urllib.parse.urlsplit(manifest['mdx_url']).path.strip('/').split('/')[0] in ('reel','reels')
    mdx_ui('미디어 다운로드', f'{len(selected_items)}개 항목 처리')
    recovered=mdx_recover_story_photos(loader,manifest,selected_items,music_mode)
    work = mdx_music_work(selected_items,music_mode,recovered)
    mdx_debug('music save mode · '+music_mode+' · selected='+str(len(selected_items))+' · planned='+str(len(work)))
    for index, (item, item_mode) in enumerate(work, 1):
        item_id = item['id']
        music = item.get('music') or {}
        if item_mode == 'missing_photo':
            reason='원본 사진 주소 미제공' if music.get('photo_state')=='missing' else '사진 기반인지 확인할 수 없어요.'
            retry=str(item.get('mdx_photo_retry','NOT_RUN'))
            ver=str(item.get('mdx_photo_gallery_version','unknown'))
            state=str(music.get('photo_state','unknown'))
            failures.append({'id':item_id,'code':'IG-MUSIC-PHOTO-404','reason':reason,
                             'photo_diagnostic':(f'{state} / native={retry} / gallery-dl={ver}'
                                 + ' / static='+str(item.get('mdx_static_video','none'))
                                 + ' / tray='+str(item.get('mdx_photo_shape','none'))
                                 + ' / detail='+str(item.get('mdx_photo_detail','NOT_RUN'))
                                 + ' / fields='+str(item.get('mdx_detail_shape','none')))})
            mdx_ui('항목 실패',f'{index}/{len(work)} · IG-MUSIC-PHOTO-404 · '+reason)
            mdx_debug('music photo not saved · '+str(music.get('photo_state')))
            continue
        wants_audio = item['kind'] == 'photo' and item_mode == 'with_audio' and music.get('detected')
        marker_suffix = '_audio' if music_mode=='both' and (wants_audio or
            (item['kind']=='video' and item_mode=='with_audio' and music.get('photo_state') in ('missing','unverified'))) else ''
        extension = '.mp4' if item['kind']=='video' or wants_audio else '.jpg'
        filename = mdx_filename(item, manifest, extension)
        result = dest / filename
        kind = 'video' if extension == '.mp4' else 'photo'
        mdx_ui_item=f'{index}/{len(work)} · '+('영상' if kind=='video' else '사진')
        mdx_ui_format=f'선택 {len(selected_items)}개 / 전체 {len(items)}개'
        mdx_ui('02 DOWNLOAD','미디어 다운로드 준비')
        try:
            if wants_audio:
                converted = False
                ready = music.get('ready_video_url')
                if isinstance(ready,str) and mdx_media_url_ok(ready):
                    try:
                        mdx_download_file(loader, ready, result, progress_label=f'{index}/{len(work)}')
                        converted = {'video','audio'}.issubset(mdx_probe_streams(result))
                    except Exception as exc:
                        mdx_debug('ready music video '+type(exc).__name__)
                    if not converted: result.unlink(missing_ok=True)
                if not converted and music.get('url'):
                    photo = dest / f'_mdx_photo_{item_id}.jpg'
                    sound = dest / f'_mdx_sound_{item_id}.m4a'
                    try:
                        previous = next((x for x in outputs if x['mdx_id']==item_id and x['mdx_kind']=='photo'),None)
                        cached = ROOT.parent / previous['mdx_path'] if previous else None
                        if cached and cached.is_file(): shutil.copyfile(cached,photo)
                        else: mdx_best(loader,item,photo,job,quality)
                        mdx_inspect(photo,'photo')
                        mdx_download_file(loader, music['url'], sound, 100*1024**2)
                        mdx_ui('음악 포함 MP4 제작', f'{index}/{len(work)} 영상 인코딩 중')
                        mdx_photo_video(photo, sound, result, music)
                        converted = True
                    except Exception as exc:
                        mdx_debug('music synthesis '+type(exc).__name__)
                        result.unlink(missing_ok=True)
                    finally:
                        photo.unlink(missing_ok=True)
                        sound.unlink(missing_ok=True)
                if not converted and item.get('story_url'):
                    mdx_ui('음악 소스 확인', '추가 영상 소스 탐색 중')
                    converted = mdx_try_gallery_video(loader, item, dest, result)
                if not converted:
                    # Do not fabricate a silent video or claim that the music was saved.
                    warnings_out.append({'id':item_id, 'code':'IG-MUSIC-UNAVAILABLE',
                                         'message':'음악 포함 영상 미제공 · 사진으로 대체하지 않음'})
                    failures.append({'id':item_id,'code':'IG-MUSIC-UNAVAILABLE','reason':'음악 포함 영상 미제공'})
                    result.unlink(missing_ok=True)
                    continue
            else:
                result, measured = mdx_best(loader, item, result, job, quality)
                if kind == 'video' and item_mode == 'with_audio' and music.get('detected'):
                    if shutil.which('ffprobe'):
                        has_audio = 'audio' in mdx_probe_streams(result)
                        if not has_audio and music.get('url'):
                            track = dest / f'_mdx_attached_music_{item_id}.m4a'
                            try:
                                mdx_download_file(loader, music['url'], track, 100*1024**2)
                                mdx_ui('스토리 음원 결합', f'{index}/{len(work)}')
                                mdx_mux_video_music(result, track)
                            except Exception as mux_error:
                                warnings_out.append({'id':item_id, 'code':'IG-MUSIC-UNAVAILABLE',
                                                     'message':'영상 원본 저장됨 · 추가 음원 결합 실패'})
                            finally:
                                track.unlink(missing_ok=True)
                        elif not has_audio:
                            warnings_out.append({'id':item_id, 'code':'IG-MUSIC-UNAVAILABLE',
                                                 'message':'별도 음원 미제공 · 원본 영상 저장'})
                    else:
                        warnings_out.append({'id':item_id, 'code':'IG-MUSIC-UNVERIFIED',
                                             'message':'음성 트랙 검증 도구 없음 · 원본 영상 저장'})
            if kind=='video' and item_mode=='with_audio' and music.get('detected') and (wants_audio or music.get('photo_state') in ('missing','unverified')):
                if 'audio' not in mdx_probe_streams(result):
                    failures.append({'id':item_id,'code':'IG-MUSIC-UNAVAILABLE','reason':'음악 포함 영상의 음성 트랙을 확인하지 못했어요.'})
                    result.unlink(missing_ok=True)
                    continue
            result = mdx_actual_extension(result, kind)
            if bridge is not None: result = mdx_compatible(result,kind)
            filename = result.name
            mdx_ui('05 VERIFY','미디어 검증 중')
            final = mdx_inspect(result, kind)
            quality.append({'id':item_id,'role':kind,'stage':'final',**final})
            if item.get('mdx_profile') and min(final['width'],final['height'])<=150:
                warnings_out.append({'id':item_id,'code':'IG-PROFILE-LOW','message':'작은 프로필 사진만 확보됨'})
            mdx_json(job / 'mdx_quality.json', quality)
            mdx_ui_format=f"{final['width']}×{final['height']} · {final['codec'].upper()}" + (f" · {final['fps']:g}fps" if kind=='video' else '')
            mdx_ui('05 VERIFY','미디어 검증 완료')
            outputs.append({
                'mdx_id': item_id, 'mdx_kind': kind, 'mdx_role': kind,
                'mdx_path': f'mdx_instagram/mdx_jobs/{job.name}/media/{filename}',
                'mdx_marker': f'mdx_instagram/mdx_jobs/{job.name}/saved/mdx_saved_{item_id}{marker_suffix}.txt',
                'published_at': item.get('published_at'),
                'mdx_format_info': {k:final.get(k) for k in ('codec','video_tag','audio_codec','pix_fmt','width','height','fps','format','profile','level')},
            })
            mdx_ui('파일 준비 완료', f'{index}/{len(work)}')
        except Exception as exc:
            # Retain downloaded data for diagnosis/recovery.
            error = mdx_error_info(exc, 'download')
            diagnostic = (list(exc.diagnostics) if isinstance(exc,MdxCandidateError)
                          else [mdx_safe_candidate_failure(exc,result)])
            failures.append({'id':item_id, 'code':error['mdx_error_code'],
                             'reason':error['mdx_error_title'],
                             'media_diagnostic':{'index':index,'planned':len(work),'selected':len(selected_items),
                                 'requested':music_mode,'mode':item_mode,'kind':kind,
                                 'photo_state':str(music.get('photo_state','normal')),
                                 'native':str(item.get('mdx_photo_retry','NOT_RUN')),
                                 'tray':str(item.get('mdx_photo_shape','none')),
                                 'detail':str(item.get('mdx_photo_detail','NOT_RUN')),
                                 'fields':str(item.get('mdx_detail_shape','none')),
                                 'candidates':diagnostic}})
            with (job / 'mdx_debug.log').open('a',encoding='utf-8') as log:
                log.write('\n[Media '+item_id+'] '+type(exc).__name__+'\n')
            mdx_ui('항목 실패', f'{index}/{len(work)} · {error["mdx_error_code"]}')
            continue
        # Reel cover is an additional user-requested file, not a duplicate media item.
        if is_reel and item['kind'] == 'video':
            cover_name=mdx_filename(item, manifest, '.jpg', cover=True)
            cover_path=dest/cover_name
            try:
                mdx_ui('02 DOWNLOAD','릴스 표지 준비 중')
                cached=ROOT.parent/item['thumb_path'] if item.get('thumb_path') else None
                if cached and cached.is_file() and cached.resolve().parent==(job/'thumbnails').resolve(): shutil.copyfile(cached,cover_path)
                else: mdx_download_file(loader, item['thumbnail'], cover_path, 20*1024**2)
                cover_path = mdx_actual_extension(cover_path, 'photo')
                cover_path = mdx_compatible(cover_path,'photo')
                cover_name = cover_path.name
                quality.append({'id':item_id,'role':'cover','stage':'final',**mdx_inspect(cover_path,'photo')})
                mdx_json(job / 'mdx_quality.json', quality)
                outputs.append({
                    'mdx_id':item_id, 'mdx_kind':'photo','mdx_role':'cover',
                    'mdx_path':f'mdx_instagram/mdx_jobs/{job.name}/media/{cover_name}',
                    'mdx_marker':f'mdx_instagram/mdx_jobs/{job.name}/saved/mdx_saved_{item_id}_cover.txt',
                    'published_at': item.get('published_at'),
                })
                mdx_ui('릴스 표지 준비', f'{index}/{len(work)}')
            except Exception as exc:
                cover_path.unlink(missing_ok=True)
                warnings_out.append({'id':item_id,'code':'IG-COVER-UNAVAILABLE',
                                     'message':'표지 URL 미제공 또는 이미지 수신 실패'})
    clip = '\n\n'.join(x for x in (manifest.get('mdx_caption'), manifest['mdx_url']) if x)
    mdx_save_outputs(job, manifest, outputs, failures, warnings_out, clip, bridge, started)

# F ZONE · NATIVE AUTHENTICATION
# Explicit local user connection only.





def mdx_browser_verified_loader():
    """Create a browser-cookie client without the fragile GraphQL test_login().

    "COOKIE_PRESENT" is intentionally NOT proof of an authenticated account:
    Instagram itself checks authorization on each media retrieval. We do not
    prompt for credentials again just because Instaloader's legacy login
    GraphQL endpoint is broken/redirecting. The session ID is read directly
    from the browser each run, retained in memory only and never logged.
    """
    try:
        values = mdx_browser_cookies()
    except (OSError, ImportError, ValueError) as exc:
        mdx_debug('브라우저 쿠키 확인 불가: '+type(exc).__name__)
        return None, 'COOKIES_UNAVAILABLE'
    except Exception as exc:
        mdx_debug('브라우저 쿠키 읽기 오류: '+type(exc).__name__)
        return None, 'COOKIES_UNAVAILABLE'
    if not values.get('sessionid'):
        return None, 'NO_SESSION'

    loader = mdx_loader(restore=False)
    # Instaloader's logged-in flag is an internal routing hint, NOT proof of
    # server authentication. Never use the marker as an account identity.
    # requests.Session.cookies.update(dict) creates domainless cookies.
    # Preserve the browser session's Instagram scope so gallery-dl can
    # actually receive the same authenticated cookies in memory.
    jar = loader.context._session.cookies
    for cookie in list(jar):
        if cookie.name in values and not cookie.domain:
            jar.clear(domain=cookie.domain, path=cookie.path, name=cookie.name)
    for name, value in values.items():
        jar.set(name, value, domain='.instagram.com', path='/')
    loader.context.username = 'mdx_cookie_session'
    try:
        loader.context._session.headers.update(loader.context._default_http_header())
        if values.get('csrftoken'):
            loader.context._session.headers.update({'X-CSRFToken': values['csrftoken']})
    except (AttributeError, KeyError, TypeError):
        # Header setup is best effort; media fetches still enforce permission.
        pass
    loader._mdx_browser_cookie_pending = True
    return loader, 'COOKIE_PRESENT'

# F ZONE · single native authentication lifecycle.
AUTH_STATE = AUTH / 'mdx_connection.json'
AUTH_PENDING = AUTH / 'mdx_login_pending.json'
MDX_NATIVE_KEEP = []










def mdx_login(job):
    MdxSessionManager.action(job)


def mdx_logout(job):
    MdxSessionManager.action(job,logout=True)


def mdx_auth_gate(request, job):
    entry = str(request.get('mdx_entry_text') or '')[:4096]
    if AUTH_PENDING.exists():
        # A prior process may have been killed; preserve WebKit storage but
        # require explicit confirmation of connection in the same login UI.
        mdx_json(AUTH_STATE, {'schema':3,'connected':False})
        AUTH_PENDING.unlink(missing_ok=True)
        mdx_debug('AUTH_PREVIOUS_INTERRUPTED')
    mdx_report(job,'auth_ready','입력 준비 완료',mdx_entry_text=entry,
               mdx_shared='yes' if entry else 'no',mdx_auth_state='connection_available' if MdxSessionManager.connected() else 'disconnected',
               mdx_date_pref=mdx_settings().get('date','ask'))




def mdx_cleanup_cache(active=None, manual=False):
    # Called under existing engine flock. Keep result/checkpoint and never touch recovery or dependencies.
    removed=0; jobs=0; now=time.time()
    for folder in JOBS.iterdir():
        try:
            if folder.is_symlink() or not folder.is_dir() or not JOB_ID.fullmatch(folder.name): continue
            if active is not None and folder==active: continue
            result_path=folder/'mdx_result.json'
            if result_path.is_symlink() or not result_path.is_file(): continue
            result=json.loads(result_path.read_text(encoding='utf-8'))
            if result.get('mdx_schema')!=1 or result.get('mdx_job_id')!=folder.name: continue
            storage_path=folder/'mdx_storage.json'
            if result.get('mdx_status')=='saved_complete' and storage_path.is_file() and not storage_path.is_symlink():
                st=json.loads(storage_path.read_text(encoding='utf-8'))
                files=st.get('files',[])
                if st.get('job_id')!=folder.name or not files or st.get('failed') or result.get('mdx_failed_count') or result.get('mdx_unknown_count'): continue
                if any(f.get('state') not in ('saved','saved_warning') for f in files): continue
                valid=True
                for f in files:
                    marker=ROOT.parent/str(f.get('mdx_marker',''))
                    if marker.is_symlink() or marker.resolve().parent!=(folder/'saved').resolve() or not marker.is_file() or marker.read_text().strip()!='saved': valid=False; break
                if not valid: continue
                targets=[folder/'media',folder/'thumbnails']
                ack=folder/'mdx_callback_ack.txt'
                if ack.is_file() and not ack.is_symlink() and not any(x.is_symlink() for x in folder.rglob('*')):
                    logdir=ROOT/'mdx_recent_logs'; logdir.mkdir(exist_ok=True)
                    if logdir.is_symlink(): continue
                    # Retain sanitized support report, not raw URLs/caption/manifest.
                    support=str(result.get('mdx_support_report') or '')
                    (logdir/(folder.name+'.log')).write_text(support,encoding='utf-8')
                    size=sum(x.stat().st_size for x in folder.rglob('*') if x.is_file())
                    shutil.rmtree(folder); removed+=size; jobs+=1; continue
            elif result.get('mdx_status')=='scan_ready' and not storage_path.exists() and now-result_path.stat().st_mtime>86400:
                # Expired selection only; no completed or uncertain PhotoKit mutation.
                if (folder/'saved').exists() or (folder/'media').exists(): continue
                targets=[folder/'thumbnails']
            else: continue
            changed=False
            for target in targets:
                if not target.is_dir() or target.is_symlink() or any(x.is_symlink() for x in target.rglob('*')): continue
                size=sum(x.stat().st_size for x in target.rglob('*') if x.is_file())
                shutil.rmtree(target); removed+=size; changed=True
            jobs+=int(changed)
        except (OSError,ValueError,TypeError,KeyError): continue
    logdir=ROOT/'mdx_recent_logs'
    try:
        if logdir.is_dir() and not logdir.is_symlink():
            logs=[x for x in logdir.glob('*.log') if x.is_file() and not x.is_symlink() and JOB_ID.fullmatch(x.stem)]
            for path in sorted(logs,key=lambda x:x.stat().st_mtime,reverse=True)[10:]: path.unlink(missing_ok=True)
    except OSError: pass
    return removed,jobs





mdx_photo_blocks = []





# v1.1.2 integration helpers. No session credentials written to disk.
def mdx_settings():
    try:
        value = json.loads(SETTINGS.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def mdx_prepare_scan(request,job):
    req = dict(request)
    connected = MdxSessionManager.connected()
    authenticated = None
    try:
        url = mdx_url(req.get('mdx_url'))
    except MdxShareResolutionError:
        if not connected: raise
        authenticated = MdxSessionManager.loader()
        url = mdx_url(req.get('mdx_url'),loader=authenticated)
    req['mdx_url']=url
    if mdx_profile_name(url):
        req['mdx_date_mode']='download'
        # HD avatar endpoints depend on authorization; anonymous remains
        # available when the user has not connected an account.
        return mdx_scan((authenticated or MdxSessionManager.loader()) if connected else mdx_loader(False),req,job)
    date = req.get('mdx_date_mode') or 'original'
    prefs = mdx_settings()
    if date in ('always_original','always_download'):
        date=date.removeprefix('always_'); prefs['date']=date; mdx_json(SETTINGS,prefs)
    elif date=='auto': date=prefs.get('date','original')
    req['mdx_date_mode']=date
    if authenticated is not None: return mdx_scan(authenticated,req,job)
    if mdx_story_scope(url)!='post':
        return mdx_scan(MdxSessionManager.loader(),req,job)
    if connected and urllib.parse.urlsplit(url).path.strip('/').split('/')[0] in ('reel','reels','tv'):
        return mdx_scan(MdxSessionManager.loader(),req,job)
    # Ordinary public posts do not require account traffic when successful.
    try: return mdx_scan(mdx_loader(False),req,job)
    except Exception as exc:
        code=mdx_scan_error_code(exc)
        mdx_debug('공개 조회 실패: '+code)
        if not connected or code not in ('IG-AUTH-201','IG-ACCESS-404','IG-SCAN-101','IG-SCAN-102','IG-SCAN-103'): raise
        if any(r.rsplit(':',1)[-1] in ('IG-RATE-429','IG-AUTH-202','IG-ACCESS-403') for r in MDX_SCAN_ROUTES): raise
        # A single ordinary lookup within the explicitly connected session.
        return mdx_scan(MdxSessionManager.loader(),req,job)


def mdx_add_candidate(item, url, route, width=0, height=0):
    if not isinstance(url,str) or not mdx_media_url_ok(url):
        return
    candidates = item.setdefault('candidates', [])
    try:
        area = int(width or 0) * int(height or 0)
    except (ValueError,TypeError):
        area = 0
    for c in candidates:
        if c['url']==url and not c.get('audio_url'):
            c['declared_pixels']=max(c.get('declared_pixels',0),area); return
    candidates.append({'url':url, 'route':route, 'declared_pixels':area})


def mdx_metadata(item, info):
    # Only same-item metadata, never traverse a carousel's sibling media.
    for value in (info.get('username'), info.get('owner_username'), info.get('owner'), info.get('user'), info.get('author')):
        if isinstance(value,dict):
            value = value.get('username')
        if isinstance(value,str) and USERNAME.fullmatch(value):
            item['owner'] = value
            break
    versions = info.get('video_versions') if item['kind']=='video' else info.get('image_versions2')
    if isinstance(versions,dict):
        versions = versions.get('candidates')
    if isinstance(versions,list):
        for c in versions:
            if isinstance(c,dict):
                mdx_add_candidate(item,c.get('url'),'gallery-metadata',c.get('width'),c.get('height'))
    key = 'video_url' if item['kind']=='video' else 'display_url'
    mdx_add_candidate(item, info.get(key), 'gallery-metadata')
    if item['kind']=='video':
        dash = info.get('dash_info') or {}
        manifest = info.get('_ytdl_manifest_data') or info.get('video_dash_manifest') or (dash.get('video_dash_manifest') if isinstance(dash,dict) else None)
        if isinstance(manifest,str):
            mdx_dash_metadata(item,manifest)



def mdx_num(value):
    try: return max(0,float(value or 0))
    except (TypeError,ValueError): return 0


def mdx_dash_metadata(item, xml):
    # Static single-resource MPD only: no segment guessing, DRM or external hosts.
    import xml.etree.ElementTree as ET
    if not isinstance(xml,str) or len(xml)>1024*1024 or re.search(r'<!\s*(DOCTYPE|ENTITY)',xml,re.I): return
    try: root=ET.fromstring(xml)
    except (ET.ParseError,ValueError): return
    def name(e): return e.tag.rsplit('}',1)[-1]
    if name(root)!='MPD' or root.get('type','static')!='static': return
    if any(name(e) in ('ContentProtection','SegmentTemplate','SegmentList') for e in root.iter()): return
    periods=[e for e in root if name(e)=='Period']
    if len(periods)!=1: return
    video=[]; audio=[]
    for aset in periods[0]:
        if name(aset)!='AdaptationSet': continue
        for rep in aset:
            if name(rep)!='Representation': continue
            mime=rep.get('mimeType') or aset.get('mimeType') or ''
            kind=rep.get('contentType') or aset.get('contentType') or mime.split('/')[0]
            codec=rep.get('codecs') or aset.get('codecs') or ''
            # No relative URL or multiple segments; use only explicit HTTPS CDN assets.
            base=next((e.text.strip() for e in rep if name(e)=='BaseURL' and e.text), '')
            if not mdx_media_url_ok(base): continue
            if kind=='video':
                pixels=mdx_num(rep.get('width') or aset.get('width'))*mdx_num(rep.get('height') or aset.get('height'))
                if pixels: video.append({'url':base,'route':'instagram-dash','declared_pixels':int(pixels),
                     'declared_bitrate':mdx_num(rep.get('bandwidth')),'codec_hint':codec})
            elif kind=='audio': audio.append({'url':base,'rate':mdx_num(rep.get('bandwidth')),'codec':codec})
    # Prefer a compatible audio rendition; don't mix unrelated periods or media items.
    audio.sort(key=lambda x:(x['codec'].startswith('mp4a'),x['rate']),reverse=True)
    for v in video:
        if audio: v['audio_url']=audio[0]['url']
        v['dash']=True
        candidates=item.setdefault('candidates',[])
        if not any(c['url']==v['url'] and c.get('audio_url')==v.get('audio_url') for c in candidates): candidates.append(v)


def mdx_extra_candidates(items,url,job):
    # Only selected single post/reel, only if original metadata lacks DASH/other video options.
    if mdx_story_scope(url)!='post' or len(items)!=1 or items[0]['kind']!='video': return
    item=items[0]
    if len(item.get('candidates',[]))>1: return
    route={'route':'yt-dlp-public','status':'EMPTY'}; started=time.monotonic()
    mdx_ui('01 PREPARE','추가 화질 확인 중')
    # Suppress raw library output and bound the optional route's wall clock.
    script="""import json,sys,yt_dlp
class Quiet:
 def debug(self,*a): pass
 def warning(self,*a): pass
 def error(self,*a): pass
with yt_dlp.YoutubeDL(dict(quiet=True,no_warnings=True,logger=Quiet(),socket_timeout=7,retries=0,extractor_retries=0,noplaylist=True,skip_download=True)) as y:
 d=y.extract_info(sys.argv[1],download=False)
if d and not d.get('entries'):
 print(json.dumps([{k:f.get(k) for k in ('url','protocol','width','height','vcodec','acodec','tbr','abr','has_drm')} for f in d.get('formats',[])]))
"""
    try:
        proc=subprocess.run([sys.executable,'-c',script,url],capture_output=True,text=True,timeout=14)
        if proc.returncode or not proc.stdout.strip(): raise MdxError('optional extraction unavailable')
        formats=json.loads(proc.stdout); before=len(item['candidates']); audio=[]; video=[]
        for c in formats:
            if c.get('has_drm') or c.get('protocol') not in ('http','https') or not mdx_media_url_ok(c.get('url')): continue
            v=c.get('vcodec') not in (None,'none'); a=c.get('acodec') not in (None,'none')
            if v and a: mdx_add_candidate(item,c['url'],'yt-dlp-public',c.get('width'),c.get('height'))
            # Separate streams without an explicit common MPD are intentionally not paired.
        route['count']=len(item['candidates'])-before; route['status']='PASS' if route['count'] else 'EMPTY'
    except Exception as exc: route.update(status='FAIL',error=type(exc).__name__)
    route['seconds']=round(time.monotonic()-started,2)
    mdx_json(job/'mdx_routes.json',[route])


def mdx_filename(item,manifest,extension,cover=False):
    parts=urllib.parse.urlsplit(manifest['mdx_url']).path.strip('/').split('/')
    kind='highlight' if parts[:2]==['stories','highlights'] else 'story' if parts[0]=='stories' else 'reel' if parts[0] in ('reel','reels') else 'post'
    if item.get('mdx_profile'): kind='profile'
    owner=str(item.get('owner') or '')
    if not USERNAME.fullmatch(owner):
        if kind=='story' and USERNAME.fullmatch(parts[1]):
            owner=parts[1]
        else:
            owner='instagram_'+re.sub(r'[^A-Za-z0-9_-]','',parts[-1])[:40]
    stamp=mdx_epoch(item.get('published_at'), 'original')
    day=dt.datetime.fromtimestamp(stamp).strftime('%Y%m%d')
    seq='_'+str(int(item['id'])).zfill(2) if len(manifest['mdx_items'])>1 else ''
    stem=owner+'_'+day+'_'+kind+seq+('_cover' if cover else '')
    registry=ROOT/'mdx_filename_index.json'
    try: names=json.loads(registry.read_text())
    except (OSError,ValueError): names={}
    if not isinstance(names,dict): names={}
    identity=manifest['mdx_url']+'|'+str(item.get('source_id') or item.get('story_media_pk') or item['id'])
    digest=hashlib.sha256(identity.encode()).hexdigest()
    key=stem.lower()
    if key in names and names[key]!=digest:
        suffix=re.sub(r'[^A-Za-z0-9_-]','',str(item.get('story_media_pk') or parts[-1]))[:24]
        stem+='_'+(suffix or digest[:8]); key=stem.lower()
        if key in names and names[key]!=digest: stem+='_'+digest[:8]; key=stem.lower()
    names[key]=digest; mdx_json(registry,names)
    return stem+extension


def mdx_epoch(stamp, mode):
    if mode=='original' and stamp:
        try:
            when=dt.datetime.fromisoformat(stamp.replace('Z','+00:00'))
            if when.tzinfo is None:
                when=when.replace(tzinfo=dt.timezone.utc)
            return when.timestamp()
        except (ValueError,TypeError,OverflowError):
            pass
    return time.time()


MDX_INSPECT_CACHE = {}

def mdx_parse_probe_flat(raw):
    streams={}; fmt={}
    stream_fields={'codec_type','codec_name','codec_tag_string','profile','level','width','height','pix_fmt','color_transfer','color_primaries','color_space','avg_frame_rate','bit_rate','duration','channels','nb_read_frames'}
    for line in raw.splitlines():
        key, sep, value=line.strip().partition('=')
        if not sep: continue
        try: val=json.loads(value)
        except (ValueError,TypeError): continue
        if not isinstance(val,(str,int,float)) or isinstance(val,bool): continue
        m=re.fullmatch(r'streams\.stream\.(\d+)\.([a-z_]+)',key)
        if m and int(m[1])<64 and m[2] in stream_fields:
            streams.setdefault(int(m[1]),{})[m[2]]=val; continue
        m=re.fullmatch(r'streams\.stream\.(\d+)\.disposition\.attached_pic',key)
        if m and int(m[1])<64 and val in (0,1):
            streams.setdefault(int(m[1]),{}).setdefault('disposition',{})['attached_pic']=val; continue
        m=re.fullmatch(r'streams\.stream\.(\d+)\.side_data_list\.side_data\.\d+\.rotation',key)
        if m and int(m[1])<64 and isinstance(val,(int,float)):
            streams.setdefault(int(m[1]),{}).setdefault('side_data_list',[]).append({'rotation':val}); continue
        if key in ('format.duration','format.bit_rate','format.format_name'): fmt[key.split('.')[1]]=val
    valid=[v for _,v in sorted(streams.items()) if v.get('codec_type') in ('video','audio') and isinstance(v.get('codec_name'),str) and v['codec_name']]
    if not valid: raise MdxError('미디어 검증 실패: PROBE_FLAT')
    return {'streams':valid,'format':fmt}


def mdx_probe_data(path):
    proc=subprocess.run(['ffprobe','-hide_banner','-v','error','-show_streams','-show_format','-of','flat','-i',str(Path(path).resolve())],stdin=subprocess.DEVNULL,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=120)
    if proc.returncode: raise MdxError('미디어 검증 실패: PROBE_EXIT')
    return mdx_parse_probe_flat(proc.stdout or '')


def mdx_inspect(path,kind):
    stat=path.stat()
    key=(stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns,kind)
    if key in MDX_INSPECT_CACHE:
        return dict(MDX_INSPECT_CACHE[key])
    if not shutil.which('ffprobe'):
        raise MdxError('ffprobe 품질 검사 도구가 없어요.')
    data=mdx_probe_data(path)
    streams=data.get('streams',[]); fmt=data.get('format',{})
    v=next((x for x in streams if x.get('codec_type')=='video' and not x.get('disposition',{}).get('attached_pic')),None)
    if not v or not v.get('width') or not v.get('height'):
        raise MdxError('미디어 검증 실패: NO_VISUAL_STREAM')
    a=next((x for x in streams if x.get('codec_type')=='audio'),{})
    def num(x):
        try: return float(x or 0)
        except (ValueError,TypeError): return 0
    duration=num(fmt.get('duration') or v.get('duration'))
    if kind=='video' and duration<=0:
        raise MdxError('영상 재생 시간 확인 실패')
    fps=0
    try:
        n,d=map(float,v.get('avg_frame_rate','0/0').split('/')); fps=n/d if d else 0
    except (ValueError,TypeError,AttributeError): pass
    if kind=='photo':
        codec = v.get('codec_name','')
        container = set(str(fmt.get('format_name','')).split(','))
        still_formats = {'image2','image2pipe','jpeg_pipe','png_pipe','webp_pipe','bmp_pipe','tiff_pipe','gif','apng','mjpeg','heif','avif'}
        with path.open('rb') as stream: head = stream.read(32)
        heic = head[4:8]==b'ftyp' and head[8:12] in (b'heic',b'heix',b'hevc',b'hevx',b'mif1',b'msf1') and codec=='hevc'
        if a or not (container & still_formats or heic) or (kind=='photo' and codec=='hevc' and not heic):
            raise MdxError('이미지 손상 또는 사진 대신 영상 수신: PHOTO_TYPE_MISMATCH')
        # Decode the complete still image, not just its header.
        if not shutil.which('ffmpeg'):
            raise MdxError('ffmpeg 이미지 검증 도구가 없어요.')
        verify=subprocess.run(['ffmpeg','-v','error','-xerror','-nostdin','-i',str(path),'-frames:v','1','-f','null','-'],capture_output=True,timeout=30)
        if verify.returncode:
            raise MdxError('이미지 손상 확인: IMAGE_DECODE_EXIT')
    if kind=='video' and shutil.which('ffmpeg'):
        verify=subprocess.run(['ffmpeg','-v','error','-xerror','-nostdin','-i',str(path),'-map','0:v:0','-map','0:a?','-c','copy','-f','null','-'],capture_output=True,timeout=120)
        if verify.returncode: raise MdxError('미디어 검증 실패: VIDEO_VERIFY_EXIT')
    h=hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''): h.update(block)
    measured={'width':int(v['width']),'height':int(v['height']),'fps':fps if kind=='video' else 0,
            'codec':v.get('codec_name','unknown'),'audio_codec':a.get('codec_name',''),
            'video_tag':v.get('codec_tag_string',''),'profile':v.get('profile',''),'level':v.get('level',0),'audio_profile':a.get('profile',''),
            'audio_channels':a.get('channels',0),'rotation':next((x.get('rotation',0) for x in v.get('side_data_list',[]) if 'rotation' in x),0),
            'video_bitrate':num(v.get('bit_rate')),'total_bitrate':num(fmt.get('bit_rate')),
            'color_transfer':v.get('color_transfer',''),'color_primaries':v.get('color_primaries',''),
            'color_space':v.get('color_space',''),'pix_fmt':v.get('pix_fmt',''),
            'duration':duration,'bytes':path.stat().st_size,'sha256':h.hexdigest(),
            'format':fmt.get('format_name',''),'stream_count':len(streams)}
    if len(MDX_INSPECT_CACHE)>=256: MDX_INSPECT_CACHE.clear()
    MDX_INSPECT_CACHE[key]=measured
    return dict(measured)


def mdx_actual_extension(path,kind):
    info=mdx_inspect(path,kind)
    if kind=='photo':
        ext={'mjpeg':'.jpg','png':'.png','webp':'.webp','gif':'.gif','bmp':'.bmp','tiff':'.tiff','hevc':'.heic'}.get(info['codec'])
        if not ext: raise MdxError('지원하지 않는 이미지 형식')
    else:
        fmt=info['format'].split(',')
        if 'mp4' in fmt or 'mov' in fmt:
            with path.open('rb') as f: head=f.read(16)
            ext='.mov' if head[8:12]==b'qt  ' else '.mp4'
        elif 'webm' in fmt: ext='.webm'
        elif 'matroska' in fmt: ext='.mkv'
        else: raise MdxError('지원하지 않는 영상 컨테이너')
    new=path.with_suffix(ext)
    if new!=path: path.replace(new)
    return new


def mdx_rank(m,kind):
    pixels=m['width']*m['height']
    if kind=='photo': return (pixels,m['bytes'])
    hdr=m['color_transfer'] in ('smpte2084','arib-std-b67')
    return (pixels,round(m['fps'],2),int(hdr),m['video_bitrate'])


def mdx_fetch_candidate(loader,item,c,temp):
    if not c.get('dash'):
        mdx_download_file(loader,c['url'],temp,progress_label='') if item['kind']=='photo' else mdx_download_file(loader,c['url'],temp,progress_label='영상')
        mdx_ui('03 INSPECT','미디어 품질 확인 중')
        return mdx_inspect(temp,item['kind'])
    v=temp.with_name(temp.stem+'_video.mp4'); a=temp.with_name(temp.stem+'_audio.m4a')
    try:
        mdx_download_file(loader,c['url'],v,progress_label='영상 스트림')
        mdx_ui('03 INSPECT','영상 스트림 확인 중')
        vm=mdx_inspect(v,'video')
        if c.get('audio_url') and not vm['audio_codec']:
            mdx_ui('02 DOWNLOAD','음원 스트림 다운로드 중')
            mdx_download_file(loader,c['audio_url'],a,100*1024**2,progress_label='음원 스트림')
            mdx_ui('04 PROCESS','영상·음원 무손실 결합 중')
            proc=subprocess.run(['ffmpeg','-v','error','-nostdin','-y','-i',str(v),'-i',str(a),'-map','0:v:0','-map','1:a:0','-c','copy','-movflags','+faststart',str(temp)],capture_output=True,timeout=60)
            if proc.returncode: raise MdxError('DASH 스트림 결합 실패')
            out=mdx_inspect(temp,'video')
            if not out['audio_codec'] or (out['width'],out['height'])!=(vm['width'],vm['height']) or abs(out['fps']-vm['fps'])>.05 or abs(out['duration']-vm['duration'])>1:
                raise MdxError('DASH 결합 검증 실패')
            return out
        v.replace(temp)
        return vm
    finally:
        v.unlink(missing_ok=True); a.unlink(missing_ok=True)


def mdx_safe_candidate_failure(exc, path=None):
    """Only fixed labels, HTTP status, byte count and file signature; no raw errors/URLs."""
    exact = {
        '미디어 검증 실패: PROBE_EXIT':'PROBE_EXIT',
        '미디어 검증 실패: PROBE_JSON':'PROBE_JSON',
        '미디어 검증 실패: PROBE_FLAT':'PROBE_FLAT',
        '미디어 검증 실패: NO_VISUAL_STREAM':'NO_VISUAL_STREAM',
        '미디어 검증 실패: VIDEO_VERIFY_EXIT':'VIDEO_VERIFY_EXIT',
        '이미지 손상 또는 사진 대신 영상 수신: PHOTO_TYPE_MISMATCH':'PHOTO_TYPE_MISMATCH',
        '이미지 손상 확인: IMAGE_DECODE_EXIT':'IMAGE_DECODE_EXIT',
        '미디어 검증 실패: 전송 길이 불일치':'LENGTH_MISMATCH',
        '미디어가 비어 있거나 손상되었어요.':'EMPTY_OR_SHORT',
        '미디어 대신 오류 페이지가 도착했어요.':'ERROR_PAGE',
        '허용되지 않은 Instagram 미디어 주소예요.':'URL_REJECTED',
        '미디어 리디렉션 제한 초과':'REDIRECT_LIMIT',
        '저장 공간 부족':'NO_SPACE',
        '영상 재생 시간 확인 실패':'NO_DURATION',
        'ffprobe 품질 검사 도구가 없어요.':'NO_FFPROBE',
        'ffmpeg 이미지 검증 도구가 없어요.':'NO_FFMPEG',
        'DASH 스트림 결합 실패':'DASH_MUX',
        'DASH 결합 검증 실패':'DASH_VERIFY',
        '지원하지 않는 이미지 형식':'UNSUPPORTED_IMAGE',
        '지원하지 않는 영상 컨테이너':'UNSUPPORTED_VIDEO',
    }
    reason=exact.get(str(exc)) if isinstance(exc,MdxError) else None
    if not reason:
        response=getattr(exc,'response',None)
        status=getattr(response,'status_code',None)
        if type(status) is int and 100<=status<=599: reason='HTTP_'+str(status)
        elif isinstance(exc,(TimeoutError,subprocess.TimeoutExpired)) or type(exc).__name__ in ('Timeout','ReadTimeout','ConnectTimeout'): reason='TIMEOUT'
        elif isinstance(exc,FileNotFoundError): reason='FILE_MISSING'
        elif isinstance(exc,PermissionError): reason='PERMISSION'
        elif isinstance(exc,OSError): reason='IO_ERROR'
        elif type(exc).__name__ in ('ConnectionError','SSLError','ChunkedEncodingError','ContentDecodingError'): reason='TRANSPORT_ERROR'
        else: reason='OTHER_'+mdx_error_info(exc,'download')['mdx_error_code']
    size=0; signature='NONE'
    try:
        if path is not None and path.is_file():
            size=path.stat().st_size
            with path.open('rb') as f: head=f.read(32)
            if head.startswith(b'\xff\xd8\xff'): signature='JPEG'
            elif head.startswith(b'\x89PNG\r\n\x1a\n'): signature='PNG'
            elif head[:4]==b'RIFF' and head[8:12]==b'WEBP': signature='WEBP'
            elif head.startswith((b'GIF87a',b'GIF89a')): signature='GIF'
            elif head[4:8]==b'ftyp': signature='ISO_BMFF'
            elif head.startswith(b'\x1a\x45\xdf\xa3'): signature='EBML'
            elif head.lstrip().startswith(b'<'): signature='MARKUP'
            elif head.lstrip().startswith((b'{',b'[')): signature='JSON_LIKE'
            else: signature='OTHER' if head else 'EMPTY'
    except OSError: signature='UNREADABLE'
    return {'reason':reason,'bytes':size,'signature':signature}


def mdx_best(loader,item,result,job,quality):
    candidates=item.get('candidates') or [{'url':item['url'],'route':'baseline'}]
    baseline=next((c for c in candidates if c.get('route')=='baseline'),candidates[0])
    others=sorted((c for c in candidates if c is not baseline),key=lambda c:(c.get('declared_pixels',0),c.get('declared_bitrate',0),bool(c.get('dash'))),reverse=True)
    # Retain verified baseline; inspect at most one promising additional video per item on the fast path.
    best=None; hashes=set(); expected_audio=False; tested=0; alternatives=0; candidate_failures=[]
    queue=[baseline]+others
    for n,c in enumerate(queue):
        is_video=item['kind']=='video'; declared=c.get('declared_pixels',0)
        if best is not None and n and not item.get('mdx_profile'):
            if declared and declared < best[1]['width']*best[1]['height']:
                quality.append({'id':item['id'],'route':c['route'],'stage':'candidate','status':'SKIP','reason':'lower_declared_resolution'}); continue
            if alternatives >= (1 if is_video else 3):
                quality.append({'id':item['id'],'route':c['route'],'stage':'candidate','status':'SKIP','reason':'bounded_alternatives'}); continue
            # Avoid unrankable duplicate routes for still images, retain old photo fallback if first fails.
        if n: alternatives+=1
        if tested>=(12 if item.get('mdx_profile') else 4): break
        tested+=1
        temp=result.with_name('_candidate_'+item['id']+'_'+str(n)+result.suffix)
        try:
            if shutil.disk_usage(result.parent).free < 64*1024**2: raise MdxError('저장 공간 부족')
            mdx_ui('02 DOWNLOAD','영상 다운로드 중' if is_video else '사진 다운로드 중')
            if n==0 and item['kind']=='photo' and item.get('thumbnail')==c['url'] and item.get('thumb_path'):
                cached=ROOT.parent/item['thumb_path']
                if cached.is_file() and cached.resolve().parent==(job/'thumbnails').resolve():
                    shutil.copyfile(cached,temp); m=mdx_inspect(temp,'photo')
                else: m=mdx_fetch_candidate(loader,item,c,temp)
            else: m=mdx_fetch_candidate(loader,item,c,temp)
            mdx_ui('03 INSPECT','미디어 품질 확인 중')
            duplicate=m['sha256'] in hashes; hashes.add(m['sha256'])
            quality.append({'id':item['id'],'route':c['route'],'stage':'candidate','status':'DUPLICATE' if duplicate else 'PASS',**m})
            if c is baseline: expected_audio=bool(m['audio_codec'])
            comparable=not is_video or not best or abs(best[1]['duration']-m['duration'])<=max(.5,best[1]['duration']*.02)
            if is_video and best:
                old=best[1]; comparable=comparable and abs((m['width']/m['height'])/(old['width']/old['height'])-1)<=.015
            audio_ok=not expected_audio or bool(m['audio_codec'])
            # Keep HDR and audible baseline if alternative cannot preserve either.
            hdr_ok=not best or best[1]['color_transfer'] not in ('smpte2084','arib-std-b67') or m['color_transfer'] in ('smpte2084','arib-std-b67')
            if not duplicate and comparable and audio_ok and hdr_ok and (best is None or mdx_rank(m,item['kind'])>mdx_rank(best[1],item['kind'])):
                if best: best[0].unlink(missing_ok=True)
                best=(temp,m,c['route'])
            else: temp.unlink(missing_ok=True)
        except Exception as exc:
            diagnostic=mdx_safe_candidate_failure(exc,temp)
            diagnostic['attempt']=tested
            candidate_failures.append(diagnostic)
            temp.unlink(missing_ok=True)
            quality.append({'id':item['id'],'route':c['route'],'stage':'candidate','status':'FAIL',**diagnostic})
        finally: mdx_json(job/'mdx_quality.json',quality)
        if n==0 and not others and is_video and item.get('mdx_optional_quality_url'):
            if best is None or min(best[1]['width'],best[1]['height'])<1080:
                mdx_extra_candidates([item],item['mdx_optional_quality_url'],job)
                queue.extend(sorted((x for x in item.get('candidates',[]) if x is not baseline),
                                    key=lambda x:x.get('declared_pixels',0),reverse=True))
    if best is None: raise MdxCandidateError(candidate_failures)
    best[0].replace(result)
    quality.append({'id':item['id'],'stage':'selected','route':best[2],'candidate_count':len(candidates),'tested_count':tested,**best[1]})
    mdx_json(job/'mdx_quality.json',quality)
    return result,best[1]


def mdx_is_shared(value):
    return value is True or str(value).strip().lower() in ('yes','1','true')


def mdx_safe_return(value):
    if not isinstance(value,str): return ''
    if value.startswith('https://www.instagram.com/') and mdx_profile_name(value) and value=='https://www.instagram.com/'+mdx_profile_name(value)+'/': return value
    if re.fullmatch(r'https://www\.instagram\.com/(?:(?:p|reel|reels|tv)/[A-Za-z0-9_-]{5,}|stories/(?:highlights/\d+|(?!highlights/)[A-Za-z0-9._]{1,30}(?:/\d+)?))/',value):
        return value
    return ''


def mdx_display_dates(good):
    dates = {}
    for f in good:
        epoch=f.get('saved_epoch')
        if epoch is None: continue
        day=dt.datetime.fromtimestamp(epoch).strftime('%Y.%m.%d')
        mode=f.get('saved_date_mode','download')
        dates.setdefault(mode,set()).add(day)
    if not dates: return ''
    if len(dates)>1: return '저장 날짜: 항목별 게시일 및 다운로드 날짜'
    mode, days=next(iter(dates.items()))
    days=sorted(days)
    span=days[0] if len(days)==1 else days[0]+' ~ '+days[-1]
    return span+'\n('+('원본 게시일' if mode=='original' else '다운로드 날짜')+')'




def mdx_resume_result(job):
    storage=json.loads((job/'mdx_storage.json').read_text())
    if storage.get('job_id')!=job.name or storage.get('build')!=MDX_BUILD:
        raise MdxError('잘못된 작업 번호예요.')
    good=[x for x in storage['files'] if x.get('state') in ('saved','saved_warning')]
    failed=len(storage['failed'])+sum(x.get('state')=='failed' for x in storage['files'])
    unknown=sum(x.get('state') not in ('saved','saved_warning','failed') for x in storage['files'])
    exported=sum(bool(x.get('recovery')) for x in storage['files'])
    warn=len(storage['warnings'])+sum(x.get('state')=='saved_warning' for x in good)
    photos=sum(x['mdx_kind']=='photo' for x in good); videos=sum(x['mdx_kind']=='video' for x in good)
    if good and (failed or unknown): title='일부 저장 완료'
    elif not good: title='저장 결과를 확인해 주세요.'
    else: title='저장 완료!'
    counts='과 '.join(x for x in (f'사진 {photos}장' if photos else '',f'영상 {videos}개' if videos else '') if x)
    particle='을' if photos and not videos else '를'
    message=title+'\n\n'+(counts+particle+' 갤러리 폴더에 저장했어요.' if counts else '갤러리 폴더에 저장된 항목이 확인되지 않았어요.')
    owner=storage.get('owner','')
    if good and owner and USERNAME.fullmatch(owner): message+='\n\n@'+owner
    if good and not any(x.get('state')=='saved_warning' for x in good):
        date_text=mdx_display_dates(good)
        if date_text: message+='\n\n'+date_text
    codes=sorted({str(x.get('code')) for x in storage['failed']+storage['warnings']+storage['files'] if x.get('code')})
    if exported: message+=f'\n\n파일 앱에 보관: {exported}개\nDownload > MANDOO STUDIO > Instagram Recovery'
    if failed: message+=f'\n\n저장 실패 {failed}개'
    if unknown: message+=f'\n저장 확인 필요 {unknown}개 (자동 재저장하지 않아요.)'
    if any(x.get('state')=='saved_warning' for x in good): message+='\n일부 항목의 날짜 적용 여부를 확인해 주세요.'
    reasons={'IG-PROFILE-LOW':'고해상도 프로필 사진은 확인하지 못했어요. 확보한 작은 사진을 저장했어요.', 'IG-SAVE-CONVERT':'호환 변환에 실패했어요. 원본은 보존했어요.', 'IG-SAVE-HDR':'HDR 호환 변환에 필요한 색상 변환 기능이 없어요. 원본은 보존했어요.', 'IG-SAVE-PERMISSION':'내장 저장공간 Pictures 또는 Movies 폴더 권한을 확인해 주세요.', 'IG-SAVE-FORMAT':'갤러리 호환 형식으로 저장하지 못했어요.', 'IG-SAVE-802':'갤러리에서 저장 요청을 완료하지 못했어요.', 'IG-DATE-UNKNOWN':'게시일을 확인할 수 없는 항목은 다운로드 날짜로 저장했어요.', 'IG-MUSIC-PHOTO-404':'원본 사진 후보를 확보하지 못했어요. 영상으로 대신 저장하지 않았어요.', 'IG-MUSIC-UNAVAILABLE':'일부 음원을 확보하지 못했어요.', 'IG-MUSIC-UNVERIFIED':'일부 음원은 확인하지 못했어요.', 'IG-COVER-UNAVAILABLE':'릴스 커버를 확보하지 못했어요.', 'IG-BROWSER-LIMITED':'브라우저에서 확인한 항목만 저장했어요. 전체 미디어·원본 화질·별도 음원은 확인되지 않았어요.'}
    for code in codes:
        if code in reasons: message+='\n'+reasons[code]
    if failed or unknown:
        message+='\n오류 코드: '+('IG-PARTIAL-302' if good else (codes[0] if codes else 'IG-PARTIAL-302'))
    support=('제품: '+SHORTCUT+'\n공개 버전: '+MDX_VERSION+'\n엔진 빌드: '+MDX_BUILD+'\n작업 ID: '+job.name+'\n단계: SAVE\n저장: '+str(len(good))+' · 실패: '+str(failed)+' · 확인 필요: '+str(unknown)+'\n상세 코드: '+(', '.join(codes) or '없음'))
    for f in good:
        if f.get('mdx_format_info') and 'IG-PROFILE-LOW' in codes:
            fmt=f['mdx_format_info']; support+='\n저장 해상도: '+str(fmt.get('width'))+'x'+str(fmt.get('height'))
    for failure in storage['failed']:
        if failure.get('code')=='IG-MUSIC-PHOTO-404':
            support+='\n사진 탐색: '+str(failure.get('photo_diagnostic','unknown'))
    for failure in storage['failed'][:20]:
        d=failure.get('media_diagnostic')
        if not d: continue
        support+=('\n항목 '+str(d['index'])+'/'+str(d['planned'])+' (선택 '+str(d['selected'])+')'
                  +' · 요청='+d['requested']+' · 처리='+d['mode']+' · 형식='+d['kind']
                  +'\n사진 탐색: '+d['photo_state']+' / native='+d['native']+' / tray='+d['tray']
                  +' / detail='+d['detail']+' / fields='+d['fields'])
        for c in d['candidates'][:4]:
            support+=('\n후보 '+str(c.get('attempt','final'))+': '+c['reason']
                      +' / '+c['signature']+' / '+str(c['bytes'])+' bytes')
    if len(storage['failed'])>20: support+='\n추가 실패 진단은 생략했어요.'
    for f in storage['files']:
        if f.get('state')=='failed' and f.get('mdx_image_compat'):
            support+='\n이미지 호환 변환: '+f['mdx_image_compat']
        if f.get('state')=='failed' and f.get('mdx_format_info'):
            fmt=f['mdx_format_info']
            support+='\n실패 형식: '+str(f.get('mdx_kind'))+' · '+str(fmt.get('codec'))+' · '+str(fmt.get('video_tag'))+' · '+str(fmt.get('pix_fmt'))+' · '+str(fmt.get('audio_codec'))+' · '+str(fmt.get('width'))+'x'+str(fmt.get('height'))+' · level='+str(fmt.get('level'))+' · '+str(fmt.get('fps'))+'fps'
    mdx_report(job,'saved_complete',message,mdx_files=[],mdx_clipboard=storage['clipboard'],
               mdx_return_url=mdx_safe_return(storage['return_url']) if good and not unknown else '',
               mdx_saved_photo=photos,mdx_saved_video=videos,mdx_failed_count=failed,mdx_unknown_count=unknown,
               mdx_support_report=support)

def mdx_safe_media_response(url):
    import requests
    for _ in range(6):
        if not mdx_media_url_ok(url):
            raise MdxError('허용되지 않은 Instagram 미디어 주소예요.')
        # Signed CDN links need no Instagram authentication cookies.
        response=requests.get(url,stream=True,allow_redirects=False,timeout=(10,30),
                              headers={'Accept-Encoding':'identity'})
        if response.status_code in (301,302,303,307,308):
            target=urllib.parse.urljoin(url,response.headers.get('Location',''))
            response.close(); url=target; continue
        return response
    raise MdxError('미디어 리디렉션 제한 초과')


MDX_COMPAT_FAILURES = {}


def mdx_stream_policy(m):
    hdr=m.get('color_transfer') in ('smpte2084','arib-std-b67')
    codec=m.get('codec'); pix=m.get('pix_fmt')
    video=(codec in ('h264','hevc') and pix in ('yuv420p','nv12') and not hdr) or (codec=='hevc' and hdr and pix in ('yuv420p10le','p010le'))
    audio=m.get('audio_codec','') in ('','aac','alac')
    return video,audio,hdr




def mdx_compat_ffmpeg(args,duration,folder,label):
    progress=folder/('_mdx_progress_'+uuid.uuid4().hex+'.txt')
    proc=None; started=time.monotonic()
    try:
        mdx_ui('04 PROCESS',label)
        proc=subprocess.Popen(['ffmpeg','-hide_banner','-v','error','-nostdin','-y','-nostats','-progress',str(progress)]+args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        while proc.poll() is None:
            rows=['04  /  '+label]
            if mdx_ui_item: rows.append(mdx_ui_item)
            try: info=dict(x.split('=',1) for x in progress.read_text().splitlines() if '=' in x)
            except OSError: info={}
            try: seconds=max(0,float(info.get('out_time_us',info.get('out_time_ms','0')))/1e6)
            except ValueError: seconds=0
            if seconds>0 and duration>0:
                ratio=min(.99,seconds/duration); rows.extend([f'진행  {ratio*100:.0f}%',mdx_bar(ratio),'처리 분량  '+mdx_clock(seconds)+' / '+mdx_clock(duration)])
                try: speed=float(info.get('speed','').strip().rstrip('x'))
                except ValueError: speed=0
                if speed>0: rows.append('남은 시간  '+mdx_clock(max(0,duration-seconds)/speed))
            mdx_line('\n'.join(rows))
            if time.monotonic()-started>900: raise subprocess.TimeoutExpired('ffmpeg',900)
            time.sleep(.35)
        mdx_debug('compatibility ffmpeg exit='+str(proc.returncode))
        return proc.returncode==0
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try: proc.wait(timeout=5)
            except subprocess.TimeoutExpired: proc.kill(); proc.wait()
        progress.unlink(missing_ok=True)


# WebP is a RIFF image, not a timed video stream. Prove static structure
# before decoding, independently of ffprobe's synthetic duration/frame count.
MDX_IMAGE_DIAGNOSTICS = {}


def mdx_webp_structure(path):
    size=path.stat().st_size
    metadata={}; primary=0; extended=False; alpha=False; flags=0
    with path.open('rb') as f:
        h=f.read(12)
        if len(h)!=12 or h[:4]!=b'RIFF' or h[8:]!=b'WEBP' or int.from_bytes(h[4:8],'little')+8!=size:
            raise MdxError('RIFF_INVALID')
        offset=12
        for _ in range(4096):
            if offset==size: break
            if offset+8>size: raise MdxError('CHUNK_TRUNCATED')
            f.seek(offset); h=f.read(8); tag=h[:4]; n=int.from_bytes(h[4:],'little')
            end=offset+8+n+(n&1)
            if end>size: raise MdxError('CHUNK_TRUNCATED')
            if tag in (b'ANIM',b'ANMF'): raise MdxError('ANIMATED')
            if tag==b'VP8X':
                if extended or offset!=12 or n!=10: raise MdxError('VP8X_INVALID')
                extended=True; flags=f.read(1)[0]
                if flags&2: raise MdxError('ANIMATED')
                alpha=bool(flags&16)
            elif tag in (b'VP8 ',b'VP8L'):
                primary+=1
                if primary!=1 or n<5: raise MdxError('PRIMARY_INVALID')
                if tag==b'VP8L':
                    head=f.read(5)
                    if head[0]!=0x2f: raise MdxError('VP8L_INVALID')
                    alpha=alpha or bool(int.from_bytes(head[1:],'little')&(1<<28))
            elif tag==b'ALPH': alpha=True
            elif tag in (b'ICCP',b'EXIF',b'XMP '):
                if tag in metadata or n>8*1024**2 or n==0: raise MdxError('METADATA_INVALID')
                metadata[tag]=f.read(n)
            offset=end
        else: raise MdxError('CHUNK_LIMIT')
        if offset!=size or primary!=1: raise MdxError('PRIMARY_INVALID')
    return alpha,metadata


def mdx_webp_png_metadata(path,metadata):
    # Keep source color profile / EXIF / XMP when present, rather than rely
    # on the platform ffmpeg build to carry WebP metadata into PNG.
    if not metadata: return
    import struct,zlib
    def chunk(tag,data):
        return struct.pack('>I',len(data))+tag+data+struct.pack('>I',zlib.crc32(tag+data)&0xffffffff)
    add=[]; drop=set()
    if b'ICCP' in metadata:
        icc=metadata[b'ICCP']
        if len(icc)<128 or icc[36:40]!=b'acsp' or icc[16:20]!=b'RGB ': raise MdxError('ICC_INVALID')
        add.append(chunk(b'iCCP',b'ICC Profile\x00\x00'+zlib.compress(icc)))
        drop.update((b'iCCP',b'sRGB'))
    if b'EXIF' in metadata:
        exif=metadata[b'EXIF']
        if exif.startswith(b'Exif\x00\x00'): exif=exif[6:]
        if exif[:4] not in (b'II*\x00',b'MM\x00*'): raise MdxError('EXIF_INVALID')
        add.append(chunk(b'eXIf',exif)); drop.add(b'eXIf')
    if b'XMP ' in metadata:
        add.append(chunk(b'iTXt',b'XML:com.adobe.xmp\x00\x00\x00\x00\x00'+metadata[b'XMP ']))
    tmp=path.with_name('_mdx_meta_'+uuid.uuid4().hex+'.png')
    try:
        with path.open('rb') as f,tmp.open('xb') as out:
            magic=f.read(8)
            if magic!=b'\x89PNG\r\n\x1a\n': raise MdxError('PNG_INVALID')
            out.write(magic); first=True; done=False
            while not done:
                h=f.read(8)
                if len(h)!=8: raise MdxError('PNG_TRUNCATED')
                n=int.from_bytes(h[:4],'big'); tag=h[4:]
                if first and (tag!=b'IHDR' or n!=13): raise MdxError('PNG_INVALID')
                # Stream chunks to avoid buffering the decoded image.
                keep=tag not in drop
                if keep: out.write(h)
                left=n+4
                while left:
                    block=f.read(min(left,1024*1024))
                    if not block: raise MdxError('PNG_TRUNCATED')
                    if keep: out.write(block)
                    left-=len(block)
                if first:
                    for entry in add: out.write(entry)
                    first=False
                done=tag==b'IEND'
            if f.read(1): raise MdxError('PNG_TRAILING')
        tmp.replace(path)
    finally: tmp.unlink(missing_ok=True)


def mdx_convert_static_webp(path,m):
    def fail(reason,code='IG-SAVE-FORMAT'):
        MDX_IMAGE_DIAGNOSTICS[str(path)]=reason
        MDX_COMPAT_FAILURES[str(path)]=code
        mdx_debug('webp compatibility '+reason)
        return path
    if m.get('stream_count')!=1: return fail('STREAM_COUNT')
    if m.get('color_transfer') in ('smpte2084','arib-std-b67') or m.get('rotation'):
        return fail('HDR_OR_ROTATION')
    try: alpha,metadata=mdx_webp_structure(path)
    except MdxError as exc: return fail(str(exc))
    except OSError: return fail('RIFF_READ','IG-SAVE-CONVERT')
    new=path.with_suffix('.png')
    if new.exists(): new=path.with_name(path.stem+'_compat_'+uuid.uuid4().hex[:8]+'.png')
    tmp=path.with_name('_mdx_webp_'+uuid.uuid4().hex+'.png')
    stage='FFMPEG'
    try:
        if not mdx_compat_ffmpeg(['-noautorotate','-i',str(path),'-map','0:v:0','-c:v','png','-pix_fmt','rgba' if alpha else 'rgb24','-frames:v','1',str(tmp)],0,path.parent,'사진 호환 변환 중'):
            return fail('FFMPEG_EXIT','IG-SAVE-CONVERT')
        stage='METADATA'
        mdx_webp_png_metadata(tmp,metadata)
        stage='VERIFY'
        after=mdx_inspect(tmp,'photo')
        if after.get('codec')!='png' or (after['width'],after['height'])!=(m['width'],m['height']):
            return fail('PNG_DIMENSIONS_OR_CODEC','IG-SAVE-CONVERT')
        if alpha and after.get('pix_fmt') not in ('rgba','bgra','argb','abgr','rgba64be','rgba64le','ya8','ya16be','ya16le'):
            return fail('PNG_ALPHA','IG-SAVE-CONVERT')
        stage='PUBLISH'
        if new.exists(): return fail('PNG_COLLISION','IG-SAVE-CONVERT')
        tmp.replace(new)
        mdx_debug('webp compatibility PASS static PNG')
        # Leave the verified WebP source intact in this job.
        return new
    except Exception as exc:
        return fail(stage+'_'+type(exc).__name__,'IG-SAVE-CONVERT')
    finally: tmp.unlink(missing_ok=True)






def mdx_ack_cleanup(jobid):
    # The callback has already loaded its result. A cleanup failure must not
    # prevent the remaining Shortcut actions (including return URL) from running.
    import fcntl
    try:
        with (ROOT / 'mdx_busy.lock').open('a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not isinstance(jobid, str) or not JOB_ID.fullmatch(jobid):
                return 'SKIP_INVALID'
            folder = JOBS / jobid
            if folder.is_symlink() or not folder.is_dir():
                return 'SKIP_MISSING'
            job = mdx_job(jobid)
            result_path = job / 'mdx_result.json'
            if result_path.is_symlink() or not result_path.is_file():
                return 'SKIP_RESULT'
            result = json.loads(result_path.read_text(encoding='utf-8'))
            if (not isinstance(result, dict) or result.get('mdx_schema') != 1
                    or result.get('mdx_job_id') != job.name
                    or result.get('mdx_status') != 'saved_complete'
                    or result.get('mdx_failed_count') or result.get('mdx_unknown_count')):
                return 'SKIP_INCOMPLETE'
            ack = job / 'mdx_callback_ack.txt'
            if ack.is_symlink():
                return 'SKIP_UNSAFE'
            ack.write_text('ack', encoding='utf-8')
            mdx_cleanup_cache()
            return 'DEFERRED' if job.exists() else 'PASS'
    except BlockingIOError:
        return 'DEFERRED_BUSY'
    except Exception as exc:
        # No raw exception details, URLs, or account data in the callback output.
        return 'DEFERRED_' + type(exc).__name__


# MDX_EOF ig-120-rc.001

# Android platform contracts (lazy imports avoid circular initialization)
from android import bind_engine
bind_engine(sys.modules[__name__])
