import base64
import datetime
import errno
import math
import hashlib
import html
try:
    import fcntl  # Unix 파일 잠금: 프로세스 종료 시 자동 해제
except ImportError:
    fcntl = None  # 일부 iOS Python 빌드용 보수적 fallback
import importlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
import unicodedata
import urllib.parse
import urllib.request
import uuid
from pathlib import Path


# v1.1.6: @mandooxanx / YOUTUBE 브랜드, YouTube Red UI.
#         H.264 하드웨어 인코딩 속도 우선 옵션을 지원할 때만 사용.
#         v1.1.5의 안정화된 FFprobe v6, WebKit/EJS 패치,
#         다운로드/변환/콜백/클립보드 JSON 구조는 그대로 유지.
# 주의: 클립보드 실제 복사는 단축어 B zone에서 처리.
MDX_VERSION = '1.1.0-rc.003'
MDX_VERSION_CODE = 1001000
MDX_BUILD = 'yt-android-110-rc.003'

# 대외 공개 버전(내부 Python 엔진 버전과 별도로 관리).
MDX_PUBLIC_VERSION = '1.1.0'
MDX_PUBLIC_VERSION_CODE = 1001000
MDX_TARGET_PUBLIC_VERSION = '1.1.0'
MDX_TARGET_PUBLIC_VERSION_CODE = 1001000
MDX_PUBLIC_SHORTCUT_ID = 'youtube_downloader_android'
# GitHub 저장소 생성 및 Pages 활성화 전까지 조회는 조용히 실패합니다.
MDX_UPDATE_MANIFEST_URL = (
    'https://min5ol.github.io/mandooxanx/updates.json'
)
MDX_UPDATE_CHECK_INTERVAL = 24 * 60 * 60
MDX_UPDATE_REMIND_INTERVAL = 3 * 24 * 60 * 60

MDX_BRAND = 'MANDOO STUDIO  /  YOUTUBE'
MDX_RED = '\033[38;2;255;0;51m'  # #FF0033
MDX_DARKRED = '\033[38;2;195;0;42m'
MDX_GRAY = '\033[38;2;140;140;140m'
MDX_BOLD = '\033[1m'
MDX_RESET = '\033[0m'

# 인코딩 속도 우선 정책: 지원되는 VideoToolbox에서만 활성화.
# 4K 인코딩 속도는 개선될 가능성이 있지만 화질 영향이 있을 수 있음.
# 화질을 더 중시할 경우 False로 바꿀 수 있음.
MDX_FAST_H264_ENCODING = False


mdx_documents = Path(__file__).resolve().parent
mdx_root = mdx_documents / 'mdx_youtube'
mdx_jobs = mdx_root / 'mdx_jobs'
mdx_jobs.mkdir(parents=True, exist_ok=True)

mdx_now = datetime.datetime.now().astimezone()
mdx_warnings = []
mdx_files = []
mdx_paths = {}
mdx_selected = {}
mdx_last_update = 0.0
mdx_download_started_global = None
mdx_job = None
mdx_expected_duration = 0.0
mdx_allow_transcode = False
mdx_active_request = {}
mdx_stage = "ENV"
mdx_last_capacity = {}
mdx_capacity_cache = {}
mdx_diagnostic = ""
mdx_refresh_attempts = 0
mdx_retry_events = 0
mdx_launch_id = None
mdx_date_source = "unknown"
mdx_lock_owned = False
mdx_flock_handle = None


# [v1.1.8] a-Shell 강제 종료/앱 종료 후 남는 잠금 안전 복구.
# 실행 중인 PID가 확인되면 어떤 경우에도 기존 작업을 건드리지 않는다.
MDX_BUSY_PATH = mdx_root / 'mdx_busy'
MDX_FLOCK_PATH = mdx_root / 'mdx_busy_v2.lock'
MDX_OWNER_PATH = MDX_BUSY_PATH / 'mdx_owner.txt'
MDX_OWNER_GRACE_SECONDS = 60
MDX_LEGACY_EXPIRY_SECONDS = 24 * 60 * 60


def mdx_lock_age():
    try:
        return max(0.0, time.time() - MDX_BUSY_PATH.stat().st_mtime)
    except OSError:
        return 0.0


def mdx_pid_alive(mdx_pid):
    """True=살아 있음, False=종료됨, None=확인 불가."""
    if type(mdx_pid) is not int or mdx_pid <= 0:
        return None
    try:
        os.kill(mdx_pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # 접근 제한된 살아 있는 프로세스는 보호
    except (OSError, ValueError):
        return None


def mdx_lock_is_abandoned():
    """확실히 버려진 잠금만 참. 애매하면 안전하게 차단한다."""
    if not MDX_BUSY_PATH.exists():
        return False
    if MDX_BUSY_PATH.is_symlink() or not MDX_BUSY_PATH.is_dir():
        return False

    mdx_age = mdx_lock_age()
    try:
        mdx_owner = MDX_OWNER_PATH.read_text(encoding='utf-8').strip()
    except OSError:
        # mkdir 직후 owner를 쓰는 정상 실행과 충돌하지 않도록 유예.
        return mdx_age >= MDX_OWNER_GRACE_SECONDS

    mdx_job_id = None
    mdx_pid = None
    try:
        mdx_data = json.loads(mdx_owner)
        if isinstance(mdx_data, dict):
            mdx_job_id = mdx_data.get('job_id')
            mdx_pid = mdx_data.get('pid')
    except (ValueError, TypeError):
        # 구 엔진의 owner 형식(32자리 작업 ID) 호환.
        mdx_job_id = mdx_owner

    if not isinstance(mdx_job_id, str) or not re.fullmatch(r'[0-9a-f]{32}', mdx_job_id):
        # 손상되었거나 소유자가 불명확한 잠금은 충분히 오래된 경우에만 회수.
        return mdx_age >= MDX_LEGACY_EXPIRY_SECONDS

    mdx_alive = mdx_pid_alive(mdx_pid)
    if mdx_alive is True:
        return False
    if mdx_alive is False:
        return mdx_age >= 2.0

    # 구 엔진 잠금: 이전 작업 결과 파일이 있으면 이미 종료된 작업.
    mdx_result = mdx_jobs / mdx_job_id / 'mdx_result.json'
    if mdx_result.is_file() and mdx_age >= MDX_OWNER_GRACE_SECONDS:
        return True
    # 구 엔진의 장시간 작업을 조기에 종료하지 않도록 오래된 것만 만료.
    return mdx_age >= MDX_LEGACY_EXPIRY_SECONDS


def mdx_recover_stale_lock():
    """일반 파일 하나만 소유한 단독 디렉터리 잠금을 회수한다."""
    if not mdx_lock_is_abandoned():
        return False
    try:
        mdx_owner_before = MDX_OWNER_PATH.read_bytes() if MDX_OWNER_PATH.is_file() else None
        # 소유자 파일이 바뀌었다면 다른 실행이 시작된 것이므로 중단.
        if not mdx_lock_is_abandoned():
            return False
        mdx_owner_now = MDX_OWNER_PATH.read_bytes() if MDX_OWNER_PATH.is_file() else None
        if mdx_owner_before != mdx_owner_now:
            return False
        # 알 수 없는 파일이 있으면 무리해서 삭제하지 않는다.
        if any(mdx_child.name != 'mdx_owner.txt' for mdx_child in MDX_BUSY_PATH.iterdir()):
            return False
        if MDX_OWNER_PATH.exists():
            MDX_OWNER_PATH.unlink()
        MDX_BUSY_PATH.rmdir()
        mdx_line('01  /  작업 환경 복구\n\n이전 작업 잠금을 정리했어요.')
        return True
    except OSError:
        # 다른 프로세스가 먼저 정리했거나 파일 상태가 바뀐 경우.
        return False


def mdx_flock_active():
    """새 엔진이 실행 중인 경우만 검사; 잠금 파일 존재 자체는 무시."""
    if fcntl is None:
        return False
    with MDX_FLOCK_PATH.open('a+b') as mdx_handle:
        try:
            fcntl.flock(mdx_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            return True
        finally:
            # with 블록이 닫히면서 커널의 잠금도 반드시 정리된다.
            pass
    return False


def mdx_legacy_lock_blocking():
    """구 버전 작업이 살아 있을 가능성이 있으면 방해하지 않는다."""
    if not MDX_BUSY_PATH.exists():
        return False
    mdx_recover_stale_lock()
    return MDX_BUSY_PATH.exists()


def mdx_acquire_lock(mdx_job_id):
    """가능하면 OS 파일 잠금을 사용하여 강제 종료에도 잔여 잠금 방지."""
    global mdx_lock_owned, mdx_flock_handle
    if fcntl is not None:
        mdx_handle = MDX_FLOCK_PATH.open('a+b')
        try:
            fcntl.flock(mdx_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as mdx_problem:
            mdx_handle.close()
            raise mdx_Error(
                '⏳ 다른 다운로드 작업이 실제로 실행 중이에요. '
                '먼저 시작한 작업을 마쳐 주세요.'
            ) from mdx_problem
        except OSError:
            mdx_handle.close()
            raise
        mdx_flock_handle = mdx_handle
        mdx_lock_owned = True
        return
    # fcntl을 제공하지 않는 기기에서는 이전 호환 잠금 방식을 사용.
    for mdx_attempt in range(2):
        try:
            MDX_BUSY_PATH.mkdir()
            mdx_lock_owned = True
            MDX_OWNER_PATH.write_text(
                json.dumps({
                    'job_id': mdx_job_id,
                    'pid': os.getpid(),
                    'started_at': time.time(),
                    'owner_schema': 2
                }, ensure_ascii=False),
                encoding='utf-8'
            )
            return
        except FileExistsError:
            if mdx_attempt == 0 and mdx_recover_stale_lock():
                continue
            raise mdx_Error(
                '⏳ 이미 처리 중이에요. a-Shell에서 실행 중인 작업을 확인해 주세요.'
            )
    raise mdx_Error('작업 잠금 획득을 완료하지 못했어요.')


def mdx_release_lock(mdx_job_id):
    """현재 실행이 소유한 커널/디렉터리 잠금만 해제."""
    global mdx_lock_owned, mdx_flock_handle
    if mdx_flock_handle is not None:
        try:
            mdx_flock_handle.close()  # OS flock 자동 해제
        finally:
            mdx_flock_handle = None
            mdx_lock_owned = False
        return
    if not mdx_lock_owned:
        return
    try:
        mdx_owner = MDX_OWNER_PATH.read_text(encoding='utf-8').strip()
        try:
            mdx_meta = json.loads(mdx_owner)
            mdx_owner_id = mdx_meta.get('job_id') if isinstance(mdx_meta, dict) else None
        except (ValueError, TypeError):
            mdx_owner_id = mdx_owner
        if mdx_owner_id == mdx_job_id:
            MDX_OWNER_PATH.unlink(missing_ok=True)
            MDX_BUSY_PATH.rmdir()
    except OSError:
        mdx_log('[mdx_lock] cleanup error\n' + traceback.format_exc())
    finally:
        mdx_lock_owned = False


class mdx_Error(Exception):
    pass


def mdx_write(mdx_path, mdx_value):
    mdx_temp = mdx_path.with_suffix('.tmp')
    mdx_temp.write_text(
        json.dumps(mdx_value, ensure_ascii=False),
        encoding='utf-8'
    )
    mdx_temp.replace(mdx_path)


def mdx_redact(mdx_text):
    mdx_safe = re.sub(r"https?://[^\s\"<>]+", '[URL]', str(mdx_text))
    return '\n'.join(
        '[REDACTED]' if re.search(
            r'(?i)\b(?:cookie|authorization|password|access_token|refresh_token|token)\b', row
        ) else row for row in mdx_safe.splitlines()
    )


def mdx_log(mdx_text):
    if mdx_job is not None:
        try:
            with (mdx_job / 'mdx_debug.log').open('a', encoding='utf-8') as mdx_handle:
                mdx_handle.write(mdx_redact(mdx_text) + '\n')
        except OSError:
            pass


class mdx_Logger:
    def debug(self, mdx_message):
        # yt-dlp가 매 순간 출력하는 다운로드 퍼센트는 mdx_hook이 이미
        # 화면에 표시한다. 수백 번의 파일 open/write/close를 피한다.
        mdx_text = str(mdx_message)
        if mdx_text.startswith('[download]') and ' of ' in mdx_text:
            return
        global mdx_retry_events
        if re.search(r'(?i)retrying|retry attempt',mdx_text): mdx_retry_events += 1
        mdx_log(mdx_text)

    def warning(self, mdx_message):
        global mdx_retry_events
        if re.search(r'(?i)retrying|retry attempt',str(mdx_message)): mdx_retry_events += 1
        mdx_log(mdx_message)

    def error(self, mdx_message):
        mdx_log(mdx_message)


# MANDOO STUDIO / Console UI 1.0
# Presentation only. No terminal input, worker thread, or additional dependencies.
MDX_UI_VERSION = '1.0'
MDX_UI_ACCENT = MDX_RED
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
    return (mdx_ui_color('MANDOO STUDIO', MDX_BOLD) + '\n'
            + mdx_ui_color('YOUTUBE / 다운로드', MDX_UI_ACCENT + MDX_BOLD)
            + '\n' + mdx_ui_color(mdx_ui_fit('v' + MDX_TARGET_PUBLIC_VERSION + ' / ' + MDX_BUILD, width), MDX_GRAY))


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
        mode = {'video':'영상','both':'영상 + 썸네일','thumbnail':'썸네일',
                'm4a':'M4A','mp3':'MP3'}.get(req.get('mdx_mode'), '')
        date = {'original':'게시일','download':'저장일'}.get(req.get('mdx_date'), '')
        if mode:
            options = ' / '.join(x for x in (mode,date) if x)
            if mdx_ui_cells(options)>width:
                lines.extend([mode,date] if date else [mode])
            else:
                lines.append(options)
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


def mdx_ui_handoff(job_id):
    try:
        d = json.loads((mdx_jobs/job_id/'mdx_result.json').read_text(encoding='utf-8'))
        items = d.get('mdx_files', [])
        expected = {'video':1,'both':2,'thumbnail':1,'m4a':1,'mp3':1}.get(d.get('mdx_request',{}).get('mdx_mode'),len(items))
        saved = sum(i.get('mdx_save_state') in ('saved','saved_warning') and i.get('mdx_kind')=='photo' for i in items)
        pending = sum(i.get('mdx_kind') in ('audio','file') and not (mdx_documents/i['mdx_marker']).is_file() for i in items)
        audio_saved = sum(i.get('mdx_kind') in ('audio','file') and (mdx_documents/i['mdx_marker']).is_file() for i in items)
        failed = max(0,expected-len(items))+sum(i.get('mdx_save_state')=='failed' and i.get('mdx_kind')=='photo' for i in items)
        unknown = sum(i.get('mdx_kind')=='photo' and i.get('mdx_save_state') not in ('saved','saved_warning','failed') for i in items)
        rows = ['07  /  결과 전달','']
        if d.get('mdx_status')!='ready':
            rows += ['작업을 완료하지 못했어요.', d.get('mdx_error_code') or '단축어에서 오류 확인']
            status='ERROR'
        else:
            if saved: rows.append('사진 앱 저장  '+str(saved)+'개')
            if audio_saved: rows.append('파일 앱 저장  '+str(audio_saved)+'개')
            if pending: rows.append('파일 앱 저장 대기  '+str(pending)+'개')
            if failed: rows.append('실패  '+str(failed)+'개')
            if unknown: rows.append('확인 필요  '+str(unknown)+'개')
            if any(i.get('mdx_save_state')=='saved_warning' for i in items): rows.append('날짜 확인 필요')
            status='CHECK' if failed or unknown or any(i.get('mdx_save_state')=='saved_warning' for i in items) else 'HANDOFF'
        rows += ['', '단축어 복귀 준비 완료']
        mdx_line('\n'.join(rows),status)
    except Exception:
        mdx_line('07  /  결과 전달\n\n단축어에서 결과를 확인해 주세요.','HANDOFF')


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


def mdx_human_size(mdx_bytes):
    return f'{max(0, mdx_bytes) / 1048576:.1f} MiB'

def mdx_hook(mdx_data):
    global mdx_last_update
    mdx_id = str(mdx_data.get('info_dict', {}).get('format_id', ''))
    if mdx_data.get('status') == 'finished':
        mdx_paths[mdx_id] = Path(mdx_data['filename'])
        mdx_log(
            '[mdx_download] completed format=' + mdx_id
            + ' path=' + str(mdx_paths[mdx_id])
        )
        label='음원' if (mdx_data.get('info_dict') or {}).get('vcodec')=='none' else '영상'
        mdx_line('02  /  '+label+' 소스 확보 완료\n\n현재 소스 100%\n' + mdx_bar(1) + '\n\n다음 작업을 준비하고 있어요.')
        return
    if mdx_data.get('status') != 'downloading':
        return
    mdx_clock_now = time.monotonic()
    if mdx_clock_now - mdx_last_update < 0.6:
        return
    mdx_last_update = mdx_clock_now
    mdx_space_check(mdx_root, 32 * 1048576, "download", hard=True)

    mdx_info = mdx_data.get('info_dict') or {}
    mdx_label = '음성' if mdx_info.get('vcodec') == 'none' else '영상'
    mdx_size = mdx_data.get('downloaded_bytes') or 0
    mdx_exact_total = mdx_data.get('total_bytes')
    mdx_total = mdx_exact_total or mdx_data.get('total_bytes_estimate')
    mdx_speed = (mdx_data.get('speed') or 0) / 1048576
    mdx_eta = mdx_data.get('eta')
    mdx_details = ['02  /  ' + mdx_label + ' 다운로드']
    if mdx_total:
        mdx_ratio = min(0.999, mdx_size / mdx_total)
        mdx_details.append('')
        mdx_details.append(('진행  ' if mdx_exact_total else '예상 진행  ') + f'{min(99, int(mdx_ratio*100))}%')
        mdx_details.append(mdx_bar(mdx_ratio))
        mdx_details.append(
            mdx_human_size(mdx_size) + ' / ' + ('약 ' if not mdx_exact_total else '') + mdx_human_size(mdx_total)
        )
    else:
        mdx_details.append('')
        mdx_details.append('받은 데이터  ' + mdx_human_size(mdx_size))
        mdx_details.append('전체 크기 확인 중')
    mdx_details.append('전송 속도  ' + (f'{mdx_speed:.1f} MiB/s' if mdx_data.get('speed') is not None else '측정 중'))
    if mdx_download_started_global is not None:
        mdx_details.append(
            '단계 경과  ' + mdx_clock(mdx_clock_now - mdx_download_started_global)
        )
    if mdx_eta is not None:
        mdx_details.append('남은 시간  약 ' + mdx_clock(mdx_eta))
    mdx_line('\n'.join(mdx_details))

def mdx_run(mdx_args):
    mdx_result = subprocess.run(
        mdx_args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding='utf-8',
        errors='replace'
    )
    if mdx_result.returncode:
        mdx_log(mdx_result.stderr)
        raise mdx_Error(
            '미디어 처리 명령을 실행하지 못했어요. '
            'mdx_debug.log를 확인해 주세요.'
        )
    return mdx_result.stdout


def mdx_parse_ffprobe_flat(mdx_raw):
    """Read only FFprobe flat-writer data; ignore a-Shell diagnostic chatter.

    a-Shell mini can inject `Opening...`/`Probing...` and even an
    `Input #0` summary into stdout despite `-v error`. The former JSON
    output was therefore not valid JSON. Flat entries are self-contained
    lines, so unrelated lines do not corrupt the structured fields.
    """
    mdx_accepted = {
        'codec_type', 'codec_name', 'width', 'height',
        'pix_fmt', 'color_transfer', 'avg_frame_rate', 'bit_rate',
    }
    mdx_found = {}
    mdx_format = {}
    mdx_valid_lines = 0

    for mdx_row in mdx_raw.splitlines():
        mdx_line_value = mdx_row.strip()
        mdx_key, mdx_separator, mdx_value = mdx_line_value.partition('=')
        if not mdx_separator:
            continue

        mdx_stream_match = re.fullmatch(
            r'streams\.stream\.(\d+)\.([a-z_]+)', mdx_key
        )
        if mdx_stream_match and mdx_stream_match.group(2) in mdx_accepted:
            mdx_index = int(mdx_stream_match.group(1))
            if mdx_index > 63:
                continue
            mdx_field = mdx_stream_match.group(2)
            try:
                # Flat writer uses quoted strings and unquoted numbers.
                mdx_parsed = json.loads(mdx_value)
            except (json.JSONDecodeError, ValueError):
                continue

            if mdx_field in ('width', 'height'):
                try:
                    mdx_parsed = int(mdx_parsed)
                except (TypeError, ValueError):
                    continue
                if mdx_parsed <= 0 or mdx_parsed > 32768:
                    continue
            elif mdx_field == 'bit_rate':
                try:
                    mdx_parsed = int(mdx_parsed)
                except (ValueError, TypeError):
                    continue
                if mdx_parsed <= 0:
                    continue
            elif not isinstance(mdx_parsed, str):
                continue

            mdx_found.setdefault(mdx_index, {})[mdx_field] = mdx_parsed
            mdx_valid_lines += 1
            continue

        if mdx_key == 'format.duration':
            try:
                mdx_parsed = json.loads(mdx_value)
                mdx_duration = float(mdx_parsed)
            except (json.JSONDecodeError, ValueError, TypeError):
                continue
            if 0 <= mdx_duration < 1e9:
                mdx_format['duration'] = str(mdx_duration)
                mdx_valid_lines += 1

    mdx_streams = [
        mdx_found[mdx_index] for mdx_index in sorted(mdx_found)
        if (
            mdx_found[mdx_index].get('codec_type') in ('video', 'audio')
            and isinstance(mdx_found[mdx_index].get('codec_name'), str)
            and bool(mdx_found[mdx_index]['codec_name'])
        )
    ]
    if not mdx_streams:
        raise mdx_Error(
            '미디어 검사에서 영상·음성 코덱 정보를 찾지 못했어요. '
            'mdx_debug.log의 mdx_probe_v6 출력을 확인해 주세요.'
        )
    return {'streams': mdx_streams, 'format': mdx_format}, mdx_valid_lines


def mdx_probe(mdx_path, mdx_stage='03  /  원본 미디어 검사'):
    """Inspect codecs with the FFprobe flat writer, tolerant of noisy iOS stdout."""
    mdx_path = Path(mdx_path).resolve()
    mdx_args = [
        'ffprobe', '-hide_banner', '-v', 'error',
        '-show_entries',
        'stream=codec_type,codec_name,width,height,pix_fmt,'
        'color_transfer,avg_frame_rate,bit_rate:format=duration',
        '-of', 'flat', '-i', str(mdx_path)
    ]
    mdx_started = time.monotonic()
    mdx_log('[mdx_probe_v6] input=' + str(mdx_path))

    if not mdx_path.is_file() or mdx_path.stat().st_size <= 0:
        raise mdx_Error(
            '미디어 원본 파일이 없거나 비어 있어요. '
            '작업 기록을 확인해 주세요.'
        )

    mdx_line(
        mdx_stage + '\n\n영상·음성 코덱을 검사하고 있어요.\n'
        '검사 결과를 확인하는 중'
    )

    try:
        mdx_process = subprocess.run(
            mdx_args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=120,
            check=False
        )
    except subprocess.TimeoutExpired as mdx_error:
        mdx_log('[mdx_probe_v6] timeout=' + repr(mdx_error))
        raise mdx_Error(
            '미디어 검사 시간이 초과됐어요. '
            'mdx_debug.log를 확인해 주세요.'
        ) from mdx_error
    except (OSError, subprocess.SubprocessError) as mdx_error:
        mdx_log('[mdx_probe_v6] launch_error=' + repr(mdx_error))
        raise mdx_Error(
            '미디어 검사 도구를 실행하지 못했어요. '
            'mdx_debug.log를 확인해 주세요.'
        ) from mdx_error

    mdx_raw = mdx_process.stdout or ''
    mdx_diagnostics = mdx_process.stderr or ''
    mdx_log(
        '[mdx_probe_v6] exit_code='
        + str(mdx_process.returncode)
        + ' output_chars=' + str(len(mdx_raw))
        + f' elapsed={time.monotonic() - mdx_started:.2f}'
    )
    if mdx_diagnostics.strip():
        mdx_log('[mdx_probe_v6] stderr=\n' + mdx_diagnostics[-4000:])

    if mdx_process.returncode != 0 or not mdx_raw.strip():
        mdx_log('[mdx_probe_v6] failed_stdout=' + repr(mdx_raw[:3000]))
        raise mdx_Error(
            '미디어 검사 결과를 받지 못했어요. '
            'mdx_debug.log를 확인해 주세요.'
        )

    try:
        mdx_result, mdx_valid_lines = mdx_parse_ffprobe_flat(mdx_raw)
    except mdx_Error:
        mdx_log('[mdx_probe_v6] invalid_flat=' + repr(mdx_raw[:4000]))
        raise

    mdx_log(
        '[mdx_probe_v6] verified_streams='
        + ', '.join(
            mdx_stream['codec_type'] + ':'
            + mdx_stream['codec_name']
            for mdx_stream in mdx_result['streams']
        )
        + f' valid_fields={mdx_valid_lines}'
    )
    return mdx_result

def mdx_ffmpeg(mdx_args, mdx_duration=0, mdx_task='파일 변환', mdx_wall_limit=None):
    """변환 진행률을 파일로 받아 iOS에서도 주기적으로 화면을 갱신한다."""
    global mdx_ffmpeg_failure
    mdx_ffmpeg_failure=None
    mdx_started = time.monotonic()
    mdx_duration = max(0.0, float(mdx_duration or 0))
    mdx_progress_path = mdx_job / (
        'mdx_ffmpeg_progress_' + uuid.uuid4().hex + '.txt'
    )
    mdx_error_path = mdx_job / (
        'mdx_ffmpeg_error_' + uuid.uuid4().hex + '.log'
    )
    mdx_elapsed = 0.0
    mdx_speed = 0.0
    mdx_progress_seen = False
    mdx_last_progress = ''
    mdx_samples = 0
    mdx_code = None
    mdx_process = None

    def mdx_read_progress():
        nonlocal mdx_elapsed, mdx_speed, mdx_progress_seen
        nonlocal mdx_last_progress, mdx_samples

        try:
            mdx_raw = mdx_progress_path.read_text(
                encoding='utf-8', errors='replace'
            )
        except (FileNotFoundError, OSError):
            return

        if not mdx_raw or mdx_raw == mdx_last_progress:
            return

        mdx_last_progress = mdx_raw
        mdx_samples += 1
        mdx_values = {}
        for mdx_row in mdx_raw.splitlines():
            mdx_key, mdx_separator, mdx_value = mdx_row.partition('=')
            if mdx_separator:
                mdx_values[mdx_key.strip()] = mdx_value.strip()

        # FFmpeg 버전에 따라 out_time_us, out_time_ms 또는
        # out_time(HH:MM:SS.ffffff)가 제공된다.
        for mdx_key in ('out_time_us', 'out_time_ms'):
            mdx_value = mdx_values.get(mdx_key)
            if mdx_value and mdx_value != 'N/A':
                try:
                    mdx_seconds = float(mdx_value) / 1000000.0
                    if mdx_seconds >= 0:
                        mdx_elapsed = max(mdx_elapsed, mdx_seconds)
                        mdx_progress_seen = True
                        break
                except ValueError:
                    pass
        else:
            mdx_value = mdx_values.get('out_time', '')
            mdx_parts = mdx_value.split(':')
            if len(mdx_parts) == 3:
                try:
                    mdx_seconds = (
                        int(mdx_parts[0]) * 3600
                        + int(mdx_parts[1]) * 60
                        + float(mdx_parts[2])
                    )
                    if mdx_seconds >= 0:
                        mdx_elapsed = max(mdx_elapsed, mdx_seconds)
                        mdx_progress_seen = True
                except ValueError:
                    pass

        mdx_value = mdx_values.get('speed', '')
        if mdx_value.endswith('x'):
            try:
                mdx_speed = max(0.0, float(mdx_value[:-1]))
            except ValueError:
                pass

    def mdx_draw(mdx_finished=False):
        mdx_wall = time.monotonic() - mdx_started
        mdx_lines = ['04  /  ' + mdx_task, '']
        if mdx_finished:
            mdx_lines.extend([
                '진행  100%',
                mdx_bar(1.0),
                '처리 완료  /  ' + mdx_clock(mdx_wall)
            ])
        elif mdx_duration > 0 and mdx_progress_seen:
            mdx_ratio = min(0.99, mdx_elapsed / mdx_duration)
            mdx_lines.extend([
                f'진행  {min(99,int(mdx_ratio*100))}%',
                mdx_bar(mdx_ratio),
                '처리 분량  ' + mdx_clock(mdx_elapsed)
                + ' / ' + mdx_clock(mdx_duration),
                '단계 경과  ' + mdx_clock(mdx_wall),
            ])
            if mdx_speed > 0 and mdx_elapsed > 0:
                mdx_eta = max(0, (mdx_duration - mdx_elapsed) / mdx_speed)
                mdx_lines.append('남은 시간  약 ' + mdx_clock(mdx_eta))
                mdx_lines.append('처리 속도  ' + f'{mdx_speed:.1f}x')
            elif not mdx_progress_seen:
                mdx_lines.append('진행 신호 대기 중 · 자동 갱신')
        else:
            mdx_lines.extend([
                ('처리 분량  ' + mdx_clock(mdx_elapsed) if mdx_progress_seen else '처리 시작 대기'),
                '단계 경과  ' + mdx_clock(mdx_wall),
                ('진행 신호 대기 중' if not mdx_progress_seen
                 else '원본 길이 정보가 없어 시간만 표시해요.')
            ])
        mdx_line('\n'.join(mdx_lines))

    mdx_log(
        '[mdx_ffmpeg_progress_v4] '
        f'start duration={mdx_duration:.3f} '
        f'progress_file={mdx_progress_path.name}'
    )
    # 프로세스의 첫 진행률을 받기 전부터 0% 바를 표시한다.
    mdx_draw()

    try:
        # pipe:1을 Python for-line으로 읽으면 iOS 앱 실행 환경에 따라
        # 첫 줄을 받을 때까지 화면 갱신이 지연될 수 있다.
        # -progress가 별도 파일에 쓰게 하고 Python이 폴링한다.
        with mdx_error_path.open('wb') as mdx_error_handle:
            mdx_process = subprocess.Popen(
                [
                    'ffmpeg', '-y', '-nostdin', '-hide_banner',
                    '-loglevel', 'error', '-nostats',
                    '-progress', str(mdx_progress_path)
                ] + mdx_args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=mdx_error_handle
            )
            while True:
                if mdx_wall_limit and time.monotonic()-mdx_started>mdx_wall_limit:
                    raise mdx_Error('녹화 제한 시간이 초과됐어요. 불완전 파일은 보존해요.\n\n오류 코드: YT-NET-501')
                mdx_read_progress()
                if 'h264_mediacodec' in mdx_args and time.monotonic()-mdx_started>30 and not mdx_progress_seen:
                    raise mdx_Error('하드웨어 인코딩 시작 지연')
                mdx_code = mdx_process.poll()
                if mdx_code is not None:
                    break
                mdx_draw()
                time.sleep(0.6)

            mdx_read_progress()
            mdx_code = mdx_process.wait()

    except BaseException:
        if mdx_process is not None and mdx_process.poll() is None:
            mdx_process.terminate()
            try:
                mdx_process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                mdx_process.kill()
                mdx_process.wait()
        raise

    mdx_wall = time.monotonic() - mdx_started
    mdx_log(f'[mdx_perf] ffmpeg_seconds={mdx_wall:.2f}')
    mdx_log(
        '[mdx_ffmpeg_progress_v4] '
        f'exit_code={mdx_code} samples={mdx_samples} '
        f'progress_seen={mdx_progress_seen} '
        f'media_seconds={mdx_elapsed:.3f}'
    )

    mdx_diagnostics = ''
    try:
        mdx_diagnostics = mdx_error_path.read_text(
            encoding='utf-8', errors='replace'
        )
    except OSError:
        pass

    if mdx_diagnostics.strip():
        mdx_log('[mdx_ffmpeg_progress_v4] stderr:\n' + mdx_redact(mdx_diagnostics[-10000:]))
        try: mdx_error_path.write_text(mdx_redact(mdx_diagnostics),encoding='utf-8')
        except OSError: pass

    if mdx_code != 0:
        checks={'http_403':r'(?i)403 forbidden|HTTP error 403','http_401':r'(?i)401 unauthorized|HTTP error 401','http_429':r'(?i)429 too many|HTTP error 429','protocol':r'(?i)protocol.*not on whitelist|protocol not found','stream_mapping':r'(?i)matches no streams|stream map','invalid_data':r'(?i)invalid data|invalid argument','timeout':r'(?i)timed out|timeout','codec':r'(?i)codec.*not supported|could not find codec','network':r'(?i)connection reset|connection refused|network is unreachable'}
        mdx_ffmpeg_failure={'exit':mdx_code,'categories':[k for k,v in checks.items() if re.search(v,mdx_diagnostics)],'media_seconds':round(mdx_elapsed,3)}
        for key,code in (('http_403','YT-ACCESS-403'),('http_401','YT-ACCESS-401'),('http_429','YT-RATE-429')):
            if mdx_active_request.get('mdx_mode') in ('clip','live') and key in mdx_ffmpeg_failure['categories']: raise mdx_Error('미디어 서버 접근 오류.\n\n오류 코드: '+code)
        if re.search(r'(?i)no space left on device|disk quota exceeded|not enough space',mdx_diagnostics):
            raise mdx_Error('파일 생성 중 저장 공간이 부족해요.\n\n오류 코드: YT-STORAGE-102')
        # 오류 시 로그를 남겨 원인을 재현할 수 있게 한다.
        raise mdx_Error(
            f'파일 변환 실패 (FFmpeg 종료 코드 {mdx_code}). '
            'mdx_debug.log와 mdx_ffmpeg_error_*.log를 확인해 주세요.'
        )

    if not mdx_progress_seen:
        mdx_log(
            '[mdx_ffmpeg_progress_v4] '
            'notice=no timed progress; check ffmpeg progress file'
        )

    mdx_draw(mdx_finished=True)

    # 정상 완료 시 진단용 임시 파일만 지운다.
    for mdx_temporary in (mdx_progress_path, mdx_error_path):
        try:
            mdx_temporary.unlink(missing_ok=True)
        except OSError:
            pass


def mdx_url(mdx_input):
    mdx_input = mdx_input.strip()
    if not re.match(r'^https?://', mdx_input, re.I):
        mdx_input = 'https://' + mdx_input
    mdx_parts = urllib.parse.urlsplit(mdx_input)
    mdx_host = (mdx_parts.hostname or '').lower()
    try:
        mdx_invalid_port = mdx_parts.port not in (None, 443, 80)
    except ValueError:
        mdx_invalid_port = True
    if mdx_parts.username or mdx_parts.password or mdx_invalid_port:
        raise mdx_Error('올바른 YouTube 영상 링크를 보내 주세요.')

    mdx_path = mdx_parts.path.strip('/').split('/')
    if mdx_host in ('youtube.com','www.youtube.com','m.youtube.com') and len(mdx_path)==2 and mdx_path[0]=='post' and re.fullmatch(r'[A-Za-z0-9_-]{16,100}',mdx_path[1]):
        return 'https://www.youtube.com/post/'+mdx_path[1]
    if (
        mdx_host in ('youtu.be', 'www.youtu.be')
        and len(mdx_path) == 1
    ):
        mdx_id = mdx_path[0]
    elif mdx_host in (
        'youtube.com', 'www.youtube.com',
        'm.youtube.com', 'music.youtube.com'
    ):
        if mdx_parts.path == '/watch':
            mdx_id = urllib.parse.parse_qs(mdx_parts.query).get('v', [''])[0]
        elif (
            len(mdx_path) == 2
            and mdx_path[0] in ('shorts', 'live', 'embed')
        ):
            mdx_id = mdx_path[1]
        else:
            mdx_id = ''
    else:
        mdx_id = ''

    if not re.fullmatch(r'[A-Za-z0-9_-]{11}', mdx_id):
        raise mdx_Error(
            'YouTube의 개별 영상·쇼츠·라이브 '
            '다시보기 링크를 사용해 주세요.'
        )
    return 'https://www.youtube.com/watch?v=' + mdx_id


def mdx_return_url(raw, canonical):
    # Only reconstruct from a validated YouTube ID, never from arbitrary result input.
    if '/post/' in canonical: return canonical
    ident = urllib.parse.parse_qs(urllib.parse.urlsplit(canonical).query)['v'][0]
    parts = urllib.parse.urlsplit(raw if '://' in raw else 'https://' + raw)
    if parts.hostname in ('youtube.com', 'www.youtube.com', 'm.youtube.com') and parts.path.startswith('/shorts/'):
        return 'https://www.youtube.com/shorts/' + ident
    if parts.hostname == 'music.youtube.com':
        return 'https://music.youtube.com/watch?v=' + ident
    return canonical


def mdx_error_code(error, stage):
    message = str(error)
    if getattr(error, 'errno', None) in (errno.ENOSPC, getattr(errno,'EDQUOT',-1)) or re.search(r'(?i)no space left on device|disk quota exceeded|not enough space',message):
        return 'YT-STORAGE-102'
    explicit = re.search(r'\bYT-[A-Z]+-\d{3}\b', message)
    if explicit:
        return explicit.group(0)
    status = getattr(error, 'status', None) or getattr(error, 'code', None)
    if status not in (401,403,404,429):
        match = re.search(r'(?i)HTTP(?: Error)?\s+(401|403|404|429)\b', message)
        status = int(match.group(1)) if match else None
    if status in (401,403,404,429):
        return 'YT-' + ('RATE' if status==429 else 'ACCESS') + '-' + str(status)
    if re.search(r'(?i)not available in your country|geo.?restricted|not available in your region',message): return 'YT-ACCESS-451'
    if re.search(r'(?i)members.only|private video|sign in to|login required|age.restricted',message): return 'YT-ACCESS-401'
    if re.search(r'(?i)javascript runtime|signature extraction|n challenge|challenge solving',message): return 'YT-SCAN-202'
    if isinstance(error, (TimeoutError, ConnectionError)) or re.search(r'(?i)timed out|connection reset|network is unreachable',message):
        return 'YT-NET-501'
    if isinstance(error, (ImportError, importlib.metadata.PackageNotFoundError)):
        return 'YT-ENV-101'
    return {'INPUT':'YT-INPUT-001','ENV':'YT-ENV-101','SCAN':'YT-SCAN-201','DOWNLOAD':'YT-DOWNLOAD-601','MEDIA':'YT-MEDIA-701','SAVE':'YT-SAVE-802','CALLBACK':'YT-CALLBACK-901'}.get(stage,'YT-UNKNOWN-999')


def mdx_error_info(code, stage):
    # Stable, user-safe descriptions. Do not infer a specific cause from HTTP status alone.
    phase={'INPUT':'입력 확인','ENV':'실행 환경','SCAN':'콘텐츠 탐색','DOWNLOAD':'다운로드',
        'MEDIA':'미디어 처리','SAVE':'저장','CALLBACK':'결과 전달'}.get(stage,'실행 확인')
    messages={
        'YT-INPUT-001':('입력 정보를 확인해 주세요.','링크 또는 요청 옵션을 읽지 못했어요.','유튜브 앱에서 개별 영상 링크를 다시 공유해 주세요.',False),
        'YT-ENV-101':('실행 환경을 준비하지 못했어요.','필요한 구성요소를 사용할 수 없어요.','설치 페이지에서 실행 환경을 복구한 뒤 다시 실행해 주세요.',True),
        'YT-ENV-103':('다른 작업이 실행 중이에요.','기존 작업이 끝나지 않았어요.','기존 작업을 완료한 뒤 다시 실행해 주세요.',True),
        'YT-ACCESS-401':('접근 권한을 확인해 주세요.','로그인 또는 별도 접근 권한이 필요한 콘텐츠예요.','공개 영상인지 확인해 주세요.',False),
        'YT-ACCESS-451':('지역 제한 콘텐츠예요.','서버에서 지역 제한을 안내했어요.','서비스에서 허용하는 지역 및 콘텐츠인지 확인해 주세요.',False),
        'YT-SCAN-202':('영상 추출 구성요소를 확인해 주세요.','JavaScript 처리 또는 서명 해석 과정에서 문제가 발생했어요.','오류 정보를 제작자에게 보내 주세요.',True),
        'YT-CLIP-201':('부분 다운로드를 지원하는 소스를 찾지 못했어요.','전체 다운로드로 대체하지 않았어요.','다른 화질 또는 영상을 사용해 주세요.',False),
        'YT-CLIP-202':('구간 다운로드를 완료하지 못했어요.','부분 수신 또는 구간 검증에 실패했어요. 전체 다운로드로 대체하지 않았어요.','다른 구간 또는 화질을 사용해 주세요.',True),
        'YT-SUB-201':('선택한 자막을 찾지 못했어요.','제작자 또는 자동 생성 자막 후보가 없어요.','제공되는 언어와 자막 종류를 확인해 주세요.',False),
        'YT-SUB-202':('자막을 저장하지 못했어요.','자막 후보의 수신 또는 변환에 실패했어요.','다른 자막 종류나 오류 정보를 확인해 주세요.',True),
        'YT-LIVE-201':('녹화 가능한 소스를 찾지 못했어요.','지원되는 공개 HLS 후보가 없어요.','방송 상태와 오류 정보를 확인해 주세요.',False),
        'YT-LIVE-202':('녹화를 완료하지 못했어요.','미디어 수신 또는 녹화 검증에 실패했어요.','오류 정보를 보내 주세요.',True),
        'YT-SCAN-203':('라이브 다시보기를 준비 중이에요.','완전한 다시보기 소스를 아직 확보하지 못했어요.','다시보기가 공개된 뒤 실행해 주세요.',True),
        'YT-ACCESS-403':('콘텐츠에 접근하지 못했어요.','서버가 요청을 거부했어요. 정확한 원인은 확인되지 않았어요.','유튜브에서 콘텐츠 접근 가능 여부를 확인해 주세요.',False),
        'YT-ACCESS-404':('콘텐츠를 찾지 못했어요.','요청한 콘텐츠 또는 소스를 찾을 수 없어요.','영상 링크와 공개 상태를 확인해 주세요.',False),
        'YT-RATE-429':('요청이 일시적으로 제한됐어요.','서버가 추가 요청을 제한했어요.','반복 실행하지 말고 나중에 다시 시도해 주세요.',True),
        'YT-NET-501':('네트워크 연결에 실패했어요.','통신 연결이 끊겼거나 응답이 지연됐어요.','네트워크를 확인하고 같은 링크로 다시 실행해 주세요.',True),
        'YT-SCAN-201':('영상 정보를 불러오지 못했어요.','콘텐츠 정보를 정상적으로 확보하지 못했어요.','유튜브에서 재생되는지 확인한 뒤 다시 시도해 주세요.',True),
        'YT-DOWNLOAD-601':('다운로드를 마치지 못했어요.','미디어 파일 수신 중 오류가 발생했어요.','연결을 확인하고 같은 링크와 옵션으로 다시 실행해 주세요.',True),
        'YT-MEDIA-701':('미디어 파일을 완성하지 못했어요.','검사, 병합 또는 변환에 실패했어요.','같은 링크와 옵션으로 다시 실행하거나 오류 정보를 보내 주세요.',True),
        'YT-MEDIA-702':('미디어 품질 검증에 실패했어요.','소스 또는 완성 파일 정보가 예상 조건과 일치하지 않아요.','다른 화질을 선택하거나 오류 정보를 보내 주세요.',False),
        'YT-MEDIA-703':('호환 변환이 필요해요.','선택한 미디어를 현재 설정으로 호환 처리할 수 없어요.','변환을 허용하거나 다른 화질을 선택해 주세요.',False),
        'YT-STORAGE-101':('저장 공간이 부족해요.','다운로드에 필요한 예상 공간을 확보하지 못했어요.','여유 공간을 확보한 뒤 다시 실행해 주세요.',True),
        'YT-STORAGE-102':('저장 공간이 부족해요.','완성 파일 생성 및 저장을 위한 공간이 부족해요.','여유 공간을 확보한 뒤 같은 링크와 옵션으로 다시 실행해 주세요.',True),
        'YT-FILE-801':('완성 파일을 찾지 못했어요.','저장할 파일이 없거나 유효하지 않아요.','같은 링크와 옵션으로 다시 실행해 주세요.',True),
        'YT-SAVE-802':('파일을 저장하지 못했어요.','저장 요청이 정상적으로 완료되지 않았어요.','사진 추가 권한과 여유 공간을 확인해 주세요.',True),
        'YT-SAVE-803':('저장 여부를 확인해 주세요.','저장 요청의 결과를 확인할 수 없어요.','사진 앱에서 해당 파일이 이미 저장됐는지 확인해 주세요.',False),
        'YT-CALLBACK-901':('결과를 전달하지 못했어요.','단축어로 결과를 전달하는 단계에서 문제가 발생했어요.','오류 정보를 제작자에게 보내 주세요.',False),
    }
    title,reason,action,retry=messages.get(code,('작업을 완료하지 못했어요.','정확한 오류 원인을 자동으로 구분하지 못했어요.','오류 정보를 제작자에게 보내 주세요.',False))
    return {'mdx_error_code':code,'mdx_stage':phase,'mdx_error_title':title,'mdx_error_reason':reason,'mdx_user_action':action,'mdx_retryable':retry}


def mdx_error_message(info, detail=''):
    # Keep curated engine detail when available, but suppress duplicate code lines.
    detail=re.sub(r'(?m)^오류 코드: YT-[A-Z]+-\d{3}\s*$', '', str(detail)).strip()
    rows=[info['mdx_error_title'],'원인: '+info['mdx_error_reason']]
    if detail and detail not in (info['mdx_error_title'],info['mdx_error_reason']): rows.append('상세: '+detail)
    rows.extend(['해결 방법: '+info['mdx_user_action'],'오류 코드: '+info['mdx_error_code']])
    return '\n\n'.join(rows)


def mdx_package_version(package):
    try: return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError: return 'missing'


def mdx_error_report(manifest, code, stage, error=None):
    request = manifest.get('mdx_request', {})
    ident = urllib.parse.parse_qs(urllib.parse.urlsplit(request.get('mdx_url','')).query).get('v',[''])[0]
    return '\n'.join(['MANDOO STUDIO | YouTube', 'version='+MDX_PUBLIC_VERSION,
        'build='+MDX_BUILD, 'job='+str(manifest.get('mdx_job_id','')),
        'video_id='+(ident if re.fullmatch(r'[A-Za-z0-9_-]{11}',ident) else ''), 'mode='+str(request.get('mdx_mode','') if request.get('mdx_mode') in ('video','both','thumbnail','m4a','mp3','subtitle','clip','community','live') else 'invalid'),
        'quality='+str(request.get('mdx_limit',0) if str(request.get('mdx_limit',0)) in ('0','480','720','1080','1440','2160') else 'invalid'), 'stage='+stage, 'code='+code,
        'exception='+ (type(error).__name__ if error else 'none'),
        'python='+sys.version.split()[0], 'http_status='+ (code.rsplit('-',1)[-1] if code in ('YT-ACCESS-403','YT-ACCESS-404','YT-RATE-429') else 'unknown'),
        'retry_events_observed='+str(mdx_retry_events), 'refresh_attempts='+str(mdx_refresh_attempts),
        'dependencies='+','.join(p+'='+mdx_package_version(p) for p in ('yt-dlp','yt-dlp-ejs','piexif','packaging')),
        'storage='+json.dumps(mdx_last_capacity,separators=(',',':')), 'detail_class='+mdx_error_code(error,stage) if error else 'detail_class=none',
        'feature_diagnostic='+ (mdx_diagnostic or 'none'),
        'diagnostic='+({'INPUT':'request validation','ENV':'environment/setup','SCAN':'metadata extraction','DOWNLOAD':'media transfer','MEDIA':'probe/merge/encode','SAVE':'destination save','CALLBACK':'handoff'}.get(stage,'unclassified'))])


def mdx_resume_fingerprint(f):
    # Only direct HTTP(S) objects with a stable server version and exact size.
    # Never persist signed URLs, cookies, or CDN credentials.
    try:
        parts=urllib.parse.urlsplit(f.get('url') or '')
        size=int(f.get('filesize') or 0)
        version=urllib.parse.parse_qs(parts.query).get('lmt',[''])[0]
        if (parts.scheme!='https' or f.get('protocol')!='https' or size<=0
            or not (parts.hostname=='googlevideo.com' or (parts.hostname or '').endswith('.googlevideo.com'))
            or not re.fullmatch(r'[0-9]{6,24}',version)
            or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',str(f.get('format_id','')))
            or not re.fullmatch(r'[A-Za-z0-9]{1,10}',str(f.get('ext','')))):
            return None
        return {'id':str(f['format_id']),'ext':f['ext'],'size':size,'version':version,
                'vcodec':f.get('vcodec'),'acodec':f.get('acodec'),'width':f.get('width'),
                'height':f.get('height'),'fps':f.get('fps'),'language':f.get('language')}
    except (ValueError,TypeError):
        return None


def mdx_restore_sources(formats):
    # Called under the existing job lock, before yt-dlp starts reading the body.
    if not mdx_active_request or mdx_job is None:
        return
    entries={f['id']:f for raw in formats if raw for f in [mdx_resume_fingerprint(raw)] if f}
    plan={'schema':1,'url':mdx_active_request['mdx_url'],'formats':entries}
    current_plan=mdx_job/'mdx_resume.json'
    try:
        prior_current=json.loads(current_plan.read_text())
    except (OSError,ValueError):
        prior_current={}
    # Do not let yt-dlp silently reuse a file with an unverified identity in a recovered job.
    for old_file in mdx_job.glob('mdx_source.*'):
        if not old_file.is_file() or old_file.is_symlink():
            continue
        keep=False
        for ident,fp in entries.items():
            name='mdx_source.'+ident+'.'+fp['ext']
            if old_file.name not in (name,name+'.part') or prior_current.get('url')!=plan['url'] or prior_current.get('formats',{}).get(ident)!=fp:
                continue
            n=old_file.stat().st_size
            keep=(n==fp['size'] if old_file.name==name else 0<n<fp['size'])
            break
        if not keep:
            archive=mdx_job/'mdx_unverified_sources'/uuid.uuid4().hex
            archive.mkdir(parents=True)
            old_file.replace(archive/old_file.name)
    mdx_write(current_plan,plan)
    if not entries:
        return
    for old in sorted(mdx_jobs.glob('*/mdx_resume.json'),key=lambda p:p.stat().st_mtime,reverse=True):
        parent=old.parent
        if parent==mdx_job or parent.is_symlink() or not re.fullmatch(r'[0-9a-f]{32}',parent.name):
            continue
        try:
            prior=json.loads(old.read_text())
            if prior.get('schema')!=1 or prior.get('url')!=plan['url']:
                continue
            result=parent/'mdx_result.json'
            if result.exists():
                state=json.loads(result.read_text())
                if state.get('mdx_status')=='ready' or any(i.get('mdx_save_state') in ('saved','saved_warning','unknown','in_flight') for i in state.get('mdx_files',[])):
                    continue
            for ident, fp in entries.items():
                if prior.get('formats',{}).get(ident)!=fp:
                    continue
                name='mdx_source.'+ident+'.'+fp['ext']
                dest=mdx_job/name
                part=mdx_job/(name+'.part')
                if dest.exists() or part.exists():
                    continue
                for suffix in ('','.part'):
                    candidate=parent/(name+suffix)
                    if candidate.is_symlink() or not candidate.is_file():
                        continue
                    n=candidate.stat().st_size
                    if (not suffix and n==fp['size']) or (suffix and 0<n<fp['size']):
                        # Rename within the same work filesystem; no duplicate GB copy.
                        candidate.replace(mdx_job/candidate.name)
                        mdx_log('[mdx_resume] '+ident+' '+('partial' if suffix else 'complete')+' bytes='+str(n))
                        break
        except (OSError,ValueError,KeyError,TypeError):
            continue


def mdx_prepare_setup():
    try:
        mdx_check_setup()
        return
    except Exception as err:
        (mdx_root/'mdx_ready_yt110_dev002.txt').unlink(missing_ok=True)
        mdx_log('[mdx_setup] repair required: '+type(err).__name__)
        repair={'yt_dlp':'yt-dlp>=2025.11.12','yt_dlp_ejs':None,'rubicon':'rubicon-objc==0.5.7','piexif':'piexif','packaging':'packaging'}.get((getattr(err,'name','') or '').split('.')[0]) if isinstance(err,ImportError) else None
    mdx_line('01  /  실행 환경 복구\n\n필요한 구성요소를 다시 확인해요.')
    # One bounded automatic repair; no blanket upgrade of working dependencies.
    subprocess.run(['python3','-m','pip','install','--disable-pip-version-check','--quiet','--no-cache-dir',
        'yt-dlp>=2025.11.12','yt-dlp-apple-webkit-jsi==0.1.1','piexif','packaging','rubicon-objc==0.5.7'],check=True,timeout=300)
    if repair:
        subprocess.run(['python3','-m','pip','install','--disable-pip-version-check','--quiet','--no-cache-dir','--force-reinstall','--no-deps',repair],check=True,timeout=300)
    importlib.invalidate_caches()
    requirement=mdx_ejs_requirement()
    subprocess.run(['python3','-m','pip','install','--disable-pip-version-check','--quiet','--no-cache-dir',requirement.name+str(requirement.specifier)],check=True,timeout=300)
    importlib.invalidate_caches()
    mdx_check_setup()


def mdx_ejs_requirement():
    from packaging.requirements import Requirement

    for mdx_text in (importlib.metadata.requires('yt-dlp') or []):
        mdx_requirement = Requirement(mdx_text)
        if (
            mdx_requirement.name.replace('_', '-').lower()
            == 'yt-dlp-ejs'
        ):
            return mdx_requirement
    raise mdx_Error(
        '설치된 yt-dlp의 JavaScript 구성 정보를 '
        '확인하지 못했어요. 초기 설정을 다시 진행해 주세요.'
    )


def mdx_check_setup():
    from packaging.version import Version

    for mdx_package in (
        'yt-dlp', 'yt-dlp-ejs',
        'yt-dlp-apple-webkit-jsi', 'piexif', 'packaging', 'rubicon-objc'
    ):
        mdx_log(
            f'{mdx_package}: '
            f'{importlib.metadata.version(mdx_package)}'
        )
    if (
        Version(importlib.metadata.version('yt-dlp'))
        < Version('2025.11.12')
    ):
        raise mdx_Error('yt-dlp를 업데이트한 뒤 다시 실행해 주세요.')
    if (
        importlib.metadata.version('yt-dlp-ejs')
        not in mdx_ejs_requirement().specifier
    ):
        raise mdx_Error(
            'yt-dlp와 JavaScript 구성요소 버전이 맞지 않아요. '
            '초기 설정을 다시 진행해 주세요.'
        )
    if importlib.metadata.version('rubicon-objc') != '0.5.7':
        raise mdx_Error('사진 저장 구성요소 버전이 맞지 않아요. 다시 실행해 주세요.')
    if importlib.metadata.version('yt-dlp-apple-webkit-jsi') != '0.1.1':
        raise mdx_Error('웹뷰 구성요소 버전이 맞지 않아요. 다시 실행해 주세요.')
    from rubicon.objc import ObjCClass, Block
    import piexif
    from yt_dlp import YoutubeDL
    import yt_dlp_ejs
    mdx_log(mdx_run(['ffmpeg', '-version']))
    mdx_log(mdx_run(['ffprobe', '-version']))
    (mdx_root / 'mdx_ready_yt110_dev002.txt').write_text(
        'mdx-v' + MDX_VERSION,
        encoding='utf-8'
    )


def mdx_date(mdx_info, mdx_policy):
    global mdx_date_source
    if mdx_policy == 'download':
        mdx_date_source = 'download'
        return mdx_now
    for mdx_key in ('release_timestamp', 'timestamp'):
        mdx_value = mdx_info.get(mdx_key)
        if (
            isinstance(mdx_value, (int, float))
            and 0 < mdx_value <= time.time() + 86400
        ):
            mdx_date_source = 'original_timestamp'
            return datetime.datetime.fromtimestamp(
                mdx_value, datetime.timezone.utc
            ).astimezone()
    for mdx_key in ('release_date', 'upload_date'):
        try:
            mdx_value = datetime.datetime.strptime(
                mdx_info.get(mdx_key) or '', '%Y%m%d'
            )
            mdx_warnings.append(
                '게시 날짜만 제공되어 시각은 '
                '기기 시간대의 12:00으로 기록했어요.'
            )
            mdx_date_source = 'original_date'
            return mdx_value.replace(hour=12).astimezone()
        except ValueError:
            pass
    mdx_warnings.append(
        '원본 게시 날짜를 찾지 못해 다운로드 시점으로 기록했어요.'
    )
    mdx_date_source = 'download_fallback'
    return mdx_now


def mdx_metadata(mdx_info, mdx_when, mdx_mp3=False):
    mdx_iso = mdx_when.isoformat(timespec='seconds')
    mdx_args = [
        '-map_metadata', '-1',
        '-metadata', 'title=' + str(mdx_info.get('title') or ''),
        '-metadata', 'artist=' + str(mdx_info.get('uploader') or ''),
        '-metadata', 'comment=Saved with @mandooxanx | '
        + str(mdx_info['webpage_url']),
        '-metadata', 'date=' + mdx_iso,
        '-metadata', 'creation_time=' + mdx_iso
    ]
    if mdx_mp3:
        return mdx_args + ['-id3v2_version', '4']
    return mdx_args + [
        '-metadata', 'com.apple.quicktime.creationdate=' + mdx_iso,
        '-metadata:s', 'creation_time=' + mdx_iso,
        '-movflags', '+use_metadata_tags'
    ]


def mdx_capacity(path, fresh=False):
    """POSIX free and iOS reclaimable capacity are distinct observations."""
    global mdx_last_capacity
    path = Path(path).resolve()
    key = str(path)
    now = time.monotonic()
    cached = mdx_capacity_cache.get(key)
    if not fresh and cached and now-cached[0] < 3:
        return cached[1]
    free = shutil.disk_usage(path).free
    important = None
    if sys.platform in ('darwin', 'ios') and os.environ.get('MDX_NATIVE_CAPACITY_PROBE') == '1':
        try:
            from rubicon.objc import ObjCClass, objc_id
            import ctypes
            url = ObjCClass('NSURL').fileURLWithPath_(str(path))
            # NSURLResourceKey is an exported NSString* constant.
            lib = ctypes.CDLL('/System/Library/Frameworks/Foundation.framework/Foundation')
            key_ptr = objc_id.in_dll(lib, 'NSURLVolumeAvailableCapacityForImportantUsageKey')
            from rubicon.objc import ObjCInstance
            value, error = objc_id(), objc_id()
            ok = url.getResourceValue_forKey_error_(ctypes.byref(value), ObjCInstance(key_ptr), ctypes.byref(error))
            if ok and value.value:
                n = int(ObjCInstance(value).longLongValue)
                if n >= 0: important = n
        except Exception:
            pass
    result = {'posix': free, 'important': important, 'effective': max(free, important or 0)}
    mdx_last_capacity = result
    mdx_capacity_cache[key] = (now, result)
    return result


def mdx_space_check(path, required, phase, hard=False):
    cap = mdx_capacity(path)
    if not hard or cap['effective'] < required:
        mdx_log(f'[mdx_space] phase={phase} required={required} posix={cap["posix"]} important={cap["important"]} hard={hard}')
    if hard and cap['effective'] < required:
        raise mdx_Error('작업 파일을 기록할 여유 공간이 부족해요. '
            f'즉시 사용 가능 {mdx_human_size(cap["posix"])}.\n\n오류 코드: YT-STORAGE-102')
    return cap


def mdx_storage_preflight(formats, mode, duration):
    # Metadata estimates never block a transfer. Actual writes/ENOSPC are authoritative.
    unique = {str(f.get('format_id')): f for f in formats if f}
    source = 0
    for f in unique.values():
        try:
            n = float(f.get('filesize') or f.get('filesize_approx') or 0)
            if not n: n = float(f.get('tbr') or 0)*1000*duration/8
            if math.isfinite(n) and n>0: source += n
        except (ValueError, TypeError, OverflowError): pass
    cap = mdx_space_check(mdx_root, int(source), 'metadata_estimate')
    if source > cap['effective']:
        mdx_line('02  /  저장 공간 확인\n\n예상 크기가 여유 공간보다 커요. 실제 기록 가능 용량을 확인하며 진행해요.','CHECK')
    mdx_space_check(mdx_root, 32*1048576, 'download_start', hard=True)


def mdx_selector(mdx_mode, mdx_limit, partial=False):
    def mdx_select(mdx_context):
        mdx_formats = [
            mdx_format
            for mdx_format in mdx_context['formats']
            if not mdx_format.get('has_drm')
        ]
        if mdx_mode == 'thumbnail':
            if mdx_formats:
                yield mdx_formats[-1]
            return

        mdx_audio = [
            mdx_format
            for mdx_format in mdx_formats
            if (
                mdx_format.get('vcodec') == 'none'
                and mdx_format.get('acodec') not in (None, 'none')
            )
        ]
        if mdx_audio:
            mdx_preference = max(
                (
                    mdx_format.get('language_preference', -1)
                    if mdx_format.get('language_preference') is not None
                    else -1
                )
                for mdx_format in mdx_audio
            )
            mdx_audio = [
                mdx_format
                for mdx_format in mdx_audio
                if (
                    mdx_format.get('language_preference', -1)
                    if mdx_format.get('language_preference') is not None
                    else -1
                ) == mdx_preference
            ]
            mdx_language = mdx_audio[-1].get('language')
            mdx_audio = [
                mdx_format
                for mdx_format in mdx_audio
                if mdx_format.get('language') == mdx_language
            ]
            if mdx_mode != 'mp3':
                mdx_aac = [
                    mdx_format
                    for mdx_format in mdx_audio
                    if str(mdx_format.get('acodec', '')).startswith(
                        ('mp4a', 'aac')
                    )
                ]
                mdx_audio = mdx_aac or mdx_audio

        if mdx_mode in ('m4a', 'mp3'):
            if not mdx_audio:
                raise mdx_Error(
                    '음성 전용 소스를 확인하지 못했어요. '
                    '잠시 후 다시 시도해 주세요.'
                )
            mdx_selected['mdx_audio'] = mdx_audio[-1]
            mdx_restore_sources([mdx_audio[-1]])
            mdx_storage_preflight([mdx_audio[-1]], mdx_mode, mdx_expected_duration)
            yield mdx_audio[-1]
            return

        mdx_video = [
            mdx_format
            for mdx_format in mdx_formats
            if (
                mdx_format.get('vcodec') not in (None, 'none')
                and (mdx_format.get('width') or 0) > 0
                and (mdx_format.get('height') or 0) > 0
            )
        ]
        if mdx_limit:
            mdx_video = [
                mdx_format
                for mdx_format in mdx_video
                if min(
                    mdx_format['width'],
                    mdx_format['height']
                ) <= mdx_limit
            ]
        if not mdx_video:
            raise mdx_Error(
                '선택한 화질 범위의 영상이 없어요. '
                '다른 화질을 선택해 주세요.'
            )

        def mdx_rank(mdx_format):
            mdx_codec = str(mdx_format.get('vcodec', ''))
            return (
                min(mdx_format['width'], mdx_format['height']),
                mdx_format.get('fps') or 0,
                mdx_format.get('dynamic_range') in (None, 'SDR'),
                mdx_codec.startswith(('avc1', 'h264','hev1','hvc1','hevc')),
                mdx_formats.index(mdx_format)
            )

        mdx_best = max(mdx_video, key=mdx_rank)
        def comparable_key(f):
            return (f.get('width'),f.get('height'),f.get('fps'),f.get('dynamic_range'),f.get('vcodec'))
        def declared_video_rate(f):
            try:
                return max(0.0,float(f.get('vbr') or (f.get('tbr') if f.get('acodec')=='none' else 0) or 0))
            except (ValueError,TypeError):
                return 0.0
        group=[f for f in mdx_video if comparable_key(f)==comparable_key(mdx_best)]
        if declared_video_rate(mdx_best)>0:
            mdx_best=max(group,key=lambda f:(declared_video_rate(f),mdx_formats.index(f)))
        mdx_selected['mdx_video'] = mdx_best
        mdx_log(
            '[mdx_source] video_id=' + str(mdx_best.get('format_id'))
            + ' protocol=' + str(mdx_best.get('protocol'))
            + ' ext=' + str(mdx_best.get('ext'))
            + ' size=' + str(mdx_best.get('filesize') or mdx_best.get('filesize_approx'))
            + ' tbr=' + str(mdx_best.get('tbr'))
        )
        global mdx_ui_format
        mdx_ui_format = (f"소스 {mdx_best['width']}×{mdx_best['height']}"
                         + (f" / {mdx_best['fps']}fps" if mdx_best.get('fps') else ''))
        mdx_line('02  /  소스 선택 완료\n\n다운로드를 준비하고 있어요.')
        if (
            mdx_limit
            and min(mdx_best['width'], mdx_best['height']) < mdx_limit
        ):
            mdx_warnings.append(
                f"{mdx_limit}p 이하에서 제공되는 최고 해상도 "
                f"{mdx_best['width']}×{mdx_best['height']}를 사용했어요."
            )

        if mdx_audio:
            mdx_selected['mdx_audio'] = mdx_audio[-1]
            mdx_log(
                '[mdx_source] audio_id=' + str(mdx_audio[-1].get('format_id'))
                + ' protocol=' + str(mdx_audio[-1].get('protocol'))
            )
        elif mdx_best.get('acodec') not in (None, 'none'):
            mdx_selected['mdx_audio'] = mdx_best
        else:
            mdx_combined = [
                mdx_format
                for mdx_format in mdx_formats
                if (
                    mdx_format.get('vcodec') not in (None, 'none')
                    and mdx_format.get('acodec') not in (None, 'none')
                )
            ]
            if not mdx_combined:
                raise mdx_Error(
                    '영상의 음성 소스를 확인하지 못했어요. '
                    '무음으로 저장하지 않고 중단했어요.'
                )
            mdx_audio = [mdx_combined[-1]]
            mdx_selected['mdx_audio'] = mdx_audio[-1]

        if not partial:
            mdx_restore_sources([mdx_best, mdx_selected.get('mdx_audio')])
            mdx_storage_preflight([mdx_best, mdx_selected.get('mdx_audio')], mdx_mode, mdx_expected_duration)
        yield mdx_best
        if mdx_audio and str(mdx_audio[-1].get('format_id')) != str(mdx_best.get('format_id')):
            yield mdx_audio[-1]

    return mdx_select


def mdx_source(mdx_key):
    mdx_format = mdx_selected.get(mdx_key)
    if not mdx_format:
        return None
    mdx_path = mdx_paths.get(str(mdx_format['format_id']))
    if mdx_path is None or not mdx_path.is_file():
        fp=mdx_resume_fingerprint(mdx_format)
        if fp:
            candidate=mdx_job / ('mdx_source.'+fp['id']+'.'+fp['ext'])
            if not candidate.is_symlink() and candidate.is_file() and candidate.stat().st_size==fp['size']:
                mdx_path=candidate
    if mdx_path is None or not mdx_path.is_file():
        raise mdx_Error(
            '다운로드한 파일을 찾지 못했어요. 작업 기록을 확인해 주세요.'
        )
    fp=mdx_resume_fingerprint(mdx_format)
    if fp and mdx_path.stat().st_size!=fp['size']:
        raise mdx_Error('받은 소스 크기가 예상과 달라요. 파일은 보존했어요.\n\n오류 코드: YT-MEDIA-702')
    return mdx_path


def mdx_add_file(mdx_path, mdx_kind, mdx_when, mdx_probe_data=None):
    if not mdx_path.is_file() or mdx_path.stat().st_size == 0:
        raise mdx_Error('완성 파일이 비어 있어 저장을 진행하지 않았어요.')
    os.utime(
        mdx_path,
        (mdx_when.timestamp(), mdx_when.timestamp())
    )
    mdx_index = len(mdx_files) + 1
    mdx_files.append({
        'mdx_path': mdx_path.relative_to(mdx_documents).as_posix(),
        'mdx_kind': mdx_kind,
        'mdx_filename': mdx_path.name,
        'mdx_save_state': 'pending',
        'mdx_size_bytes': mdx_path.stat().st_size,
        'mdx_media_info': mdx_probe_data or {},
        'mdx_marker': (
            mdx_job / f'mdx_saved_{mdx_index}.txt'
        ).relative_to(mdx_documents).as_posix()
    })


def mdx_quality_record(video, audio, video_probe, audio_probe, output, final, video_copy, audio_copy):
    """Best-effort evidence from existing probes; no extra network or media reads."""
    def measured(path, probe):
        if not path or not probe:
            return None
        size = path.stat().st_size
        streams = [{k: v for k, v in st.items() if k in (
            'codec_type','codec_name','width','height','pix_fmt','color_transfer',
            'avg_frame_rate','bit_rate')} for st in probe.get('streams', [])]
        try:
            duration = float(probe.get('format', {}).get('duration', 0))
            if not 0 < duration < 1e9: duration = None
        except (TypeError, ValueError): duration = None
        return {'size_bytes':size, 'duration_seconds':duration, 'streams':streams,
                'average_container_bps':round(size*8/duration) if duration else None}
    def stream(data, kind):
        return next((st for st in (data or {}).get('streams',[]) if st.get('codec_type')==kind), {})
    def comparison(left, right, key):
        a,b=left.get(key),right.get(key)
        return 'unverified' if a is None or b is None or a=='' or b=='' else 'match' if a==b else 'different'
    try:
        before_v=measured(video,video_probe)
        before_a=measured(audio,audio_probe)
        after=measured(output,final)
        v0,v1=stream(before_v,'video'),stream(after,'video')
        a0,a1=stream(before_a,'audio'),stream(after,'audio')
        record={'mdx_schema':1,'mdx_build':MDX_BUILD,'mdx_job_id':mdx_job.name,
            'source_video':before_v,'source_audio':before_a,'same_source_file':bool(video and audio and video==audio),
            'final':after,'video_method':('stream_copy' if video_copy else 'transcode') if video else 'not_requested',
            'audio_method':('stream_copy' if audio_copy else 'transcode') if audio else 'not_requested',
            'video_comparison':{k:comparison(v0,v1,k) for k in ('width','height','codec_name','pix_fmt','color_transfer','avg_frame_rate')} if video else {},
            'audio_comparison':{'codec_name':comparison(a0,a1,'codec_name')} if audio else {},
            'verification_scope':'existing_ffprobe_metadata_and_file_size','packet_identity':'not_tested',
            'full_decode':'not_tested','upload_original':'not_proven'}
        mdx_write(mdx_job/'mdx_quality.json',record)
        mdx_log('[mdx_quality] metadata evidence recorded')
        return record
    except Exception:
        # Optional diagnostics cannot prevent a successful save, even on a full disk.
        return None


def mdx_fast_h264_options():
    """Use VideoToolbox speed priority only if installed FFmpeg supports it.

    Safe fallback is current production encoder arguments, unchanged.
    """
    if not MDX_FAST_H264_ENCODING:
        mdx_log('[mdx_encode_speed_v1] disabled by configuration')
        return []

    try:
        mdx_result = subprocess.run(
            ['ffmpeg', '-hide_banner', '-h', 'encoder=h264_videotoolbox'],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as mdx_error:
        mdx_log('[mdx_encode_speed_v1] probe_failed=' + repr(mdx_error))
        return []

    if mdx_result.returncode == 0 and re.search(
        r'(?m)^\s*-prio_speed\b', mdx_result.stdout
    ):
        mdx_log('[mdx_encode_speed_v1] priority_speed=enabled')
        return ['-prio_speed', '1']

    mdx_log('[mdx_encode_speed_v1] priority_speed=unsupported; using defaults')
    return []


def mdx_media(mdx_mode, mdx_info, mdx_when, mdx_name):
    global mdx_ui_method
    mdx_video = mdx_source('mdx_video')
    mdx_audio = mdx_source('mdx_audio')
    mdx_video_stream = None
    mdx_audio_stream = None
    mdx_args = []
    mdx_video_probe = None

    if mdx_video:
        mdx_video_probe = mdx_probe(
            mdx_video, '03  /  원본 영상 분석'
        )
        mdx_video_stream = next(
            mdx_stream
            for mdx_stream in mdx_video_probe['streams']
            if mdx_stream['codec_type'] == 'video'
        )
        mdx_args += ['-i', str(mdx_video)]

    if mdx_audio:
        mdx_audio_probe = (
            mdx_video_probe if mdx_video and mdx_audio == mdx_video
            else mdx_probe(mdx_audio, '03  /  원본 음성 분석')
        )
        mdx_audio_stream = next(
            mdx_stream
            for mdx_stream in mdx_audio_probe['streams']
            if mdx_stream['codec_type'] == 'audio'
        )
        mdx_audio_index = (
            0 if not mdx_video or mdx_audio == mdx_video else 1
        )
        if not mdx_video or mdx_audio != mdx_video:
            mdx_args += ['-i', str(mdx_audio)]

    mdx_exact_clip = mdx_active_request.get('mdx_mode')=='clip' and mdx_active_request.get('mdx_clip_policy')=='exact'
    mdx_duration = float(mdx_info.get('duration') or 0)
    if mdx_duration <= 0 and (mdx_video or mdx_audio):
        try:
            mdx_duration = float(
                (mdx_video_probe if mdx_video else mdx_audio_probe)
                .get('format', {}).get('duration') or 0
            )
        except (TypeError, ValueError):
            pass

    if mdx_duration>0:
        for probe in (mdx_video_probe if mdx_video else None, mdx_audio_probe if mdx_audio else None):
            if not probe: continue
            try:
                length=float(probe['format']['duration'])
            except (KeyError,TypeError,ValueError):
                continue
            if length>0 and abs(length-mdx_duration)>max(3,mdx_duration*0.015):
                raise mdx_Error('받은 소스 재생 시간이 영상 정보와 일치하지 않아요.\n\n오류 코드: YT-MEDIA-702')
    if mdx_video:
        mdx_args += ['-map', '0:v:0']
        mdx_hdr = mdx_video_stream.get('color_transfer') in (
            'smpte2084', 'arib-std-b67'
        )
        mdx_copy = (
            mdx_video_stream.get('codec_name') in ('h264', 'hevc')
            and mdx_video_stream.get('pix_fmt') in ('yuv420p', 'nv12')
            and not mdx_hdr
        ) or (mdx_video_stream.get('codec_name')=='hevc' and mdx_hdr
            and mdx_video_stream.get('pix_fmt') in ('yuv420p10le','p010le'))
        if mdx_exact_clip:
            if mdx_hdr: raise mdx_Error('HDR 영상은 원본 품질 우선 구간 추출을 선택해 주세요.\n\n오류 코드: YT-MEDIA-703')
            mdx_copy=False
        if mdx_copy and mdx_allow_transcode and mdx_video_stream.get('codec_name') == 'hevc':
            mdx_copy = False  # Editing apps may reject HEVC; authorized HDR conversion requires explicit SDR tone mapping.
        if mdx_copy:
            mdx_codec = mdx_video_stream['codec_name']
            mdx_ui_method = mdx_codec.upper() + ' 영상 스트림 보존'
            mdx_args += ['-c:v', 'copy']
            if mdx_codec == 'hevc':
                mdx_args += ['-tag:v', 'hvc1']
        else:
            if not mdx_allow_transcode:
                raise mdx_Error('이 영상은 편집 앱 호환 변환이 필요해요. 받은 소스는 보존했어요. 변환을 허용하고 다시 실행해 주세요.\n\n오류 코드: YT-MEDIA-703')
            mdx_width = mdx_video_stream['width']
            mdx_height = mdx_video_stream['height']
            mdx_rate = mdx_video_stream.get('avg_frame_rate') or '30/1'
            try:
                mdx_n, mdx_d = map(float, mdx_rate.split('/'))
                mdx_fps = mdx_n / mdx_d if mdx_d else 30
            except (ValueError, ZeroDivisionError):
                mdx_fps = 30
            mdx_bitrate = int(max(
                3000000,
                min(200000000, mdx_width * mdx_height * mdx_fps * 0.18)
            ))
            mdx_filter = (
                'format=yuv420p'
            )
            if mdx_hdr:
                mdx_warnings.append('HDR 소스를 SDR로 변환했어요.')
                mdx_filters = mdx_run(['ffmpeg', '-hide_banner', '-filters'])
                if 'zscale' not in mdx_filters or 'tonemap' not in mdx_filters:
                    raise mdx_Error(
                        '이 화질에는 HDR 원본만 있고 현재 변환기에 '
                        '필요한 색상 변환 기능이 없어요. '
                        'SDR이 제공되는 다른 화질을 선택해 주세요.'
                    )
                mdx_filter = (
                    'zscale=t=linear:npl=100,'
                    'format=gbrpf32le,'
                    'zscale=p=bt709,'
                    'tonemap=hable:desat=0,'
                    'zscale=t=bt709:m=bt709:r=tv,'
                    + mdx_filter
                )
                mdx_args += [
                    '-color_primaries', 'bt709',
                    '-color_trc', 'bt709',
                    '-colorspace', 'bt709'
                ]
            mdx_ui_method = '영상 → H.264 호환 변환'
            mdx_warnings.append('편집 앱 호환을 위해 영상 코덱을 변환했어요.')
            mdx_args += [
                '-vf', mdx_filter,
                '-c:v', 'libx264',
                '-preset', 'veryfast',
                '-profile:v', 'high',
                '-pix_fmt', 'yuv420p',
                '-b:v', str(mdx_bitrate)
            ]
            # 기존 H.264/AAC/하드웨어 인코더 설정을 보존하면서
            # 지원하는 장치에서만 속도 우선 옵션을 추가한다.
            mdx_args += mdx_fast_h264_options()
            mdx_args += ['-fps_mode:v','passthrough']

    if mdx_audio:
        mdx_args += ['-map', f'{mdx_audio_index}:a:0']
        if mdx_mode == 'mp3':
            mdx_args += ['-c:a', 'libmp3lame', '-q:a', '2', '-ac', '2']
        elif mdx_audio_stream.get('codec_name') == 'aac' and not mdx_exact_clip:
            mdx_ui_method = (mdx_ui_method + ' / ' if mdx_ui_method else '') + 'AAC 보존'
            mdx_args += ['-c:a', 'copy']
        else:
            if not mdx_allow_transcode:
                raise mdx_Error('호환 음성 변환이 필요해요. 변환을 허용한 뒤 다시 실행해 주세요.\n\n오류 코드: YT-MEDIA-703')
            mdx_args += [
                '-c:a', 'aac', '-profile:a', 'aac_low', '-b:a', '256k'
            ]

    if mdx_exact_clip:
        mdx_duration=mdx_active_request['mdx_end']-mdx_active_request['mdx_start']
        mdx_args += ['-ss',str(mdx_active_request['mdx_start']),'-t',str(mdx_duration)]
    mdx_extension = 'mp4' if mdx_video else mdx_mode
    mdx_output = mdx_job / (mdx_name + '.' + mdx_extension)
    mdx_args += (
        mdx_metadata(mdx_info, mdx_when, mdx_mode == 'mp3')
        + [str(mdx_output)]
    )
    mdx_fast_mux = bool(mdx_video) and mdx_copy and (
        not mdx_audio or mdx_audio_stream.get('codec_name') == 'aac'
    )
    mdx_operation = (
        '고속 합치기 · 무손실 복사' if mdx_fast_mux
        else 'MP3 변환' if mdx_mode == 'mp3'
        else 'H.264 · AAC 변환' if mdx_video
        else 'AAC 음성 변환'
    )
    mdx_log(
        '[mdx_perf] source_video_codec='
        + str(mdx_video_stream.get('codec_name') if mdx_video_stream else 'none')
        + ' source_audio_codec='
        + str(mdx_audio_stream.get('codec_name') if mdx_audio_stream else 'none')
        + ' fast_copy=' + str(mdx_fast_mux)
    )
    mdx_src_bytes = sum(p.stat().st_size for p in set(p for p in (mdx_video, mdx_audio) if p))
    mdx_output_est = mdx_src_bytes
    if mdx_video and not mdx_copy and mdx_duration > 0:
        mdx_output_est = max(mdx_output_est, int((mdx_bitrate + 256000)*mdx_duration/8))
    elif not mdx_video and mdx_duration > 0:
        mdx_output_est = max(mdx_output_est, int(320000*mdx_duration/8))
    mdx_space_check(mdx_job, mdx_output_est, 'output_estimate')
    mdx_space_check(mdx_job, 32*1048576, 'output_start', hard=True)
    mdx_ui_method = '영상 ' + ('복사' if mdx_copy else 'H.264 변환') if mdx_video else ''
    if mdx_audio:
        mdx_ui_method += (' / ' if mdx_ui_method else '') + ('MP3 변환' if mdx_mode=='mp3' else 'AAC 복사' if mdx_audio_stream.get('codec_name')=='aac' else 'AAC 변환')
    if mdx_video and not mdx_copy and mdx_android_hw_probe(mdx_video_stream,mdx_bitrate):
        hardware_args=mdx_android_hw_args(mdx_args)
        mdx_ui_method='영상 H.264 하드웨어 변환'+(' / AAC 복사' if mdx_audio and mdx_audio_stream.get('codec_name')=='aac' else '')
        try:
            mdx_ffmpeg(hardware_args,mdx_duration,mdx_task='하드웨어 미디어 파일 생성',mdx_wall_limit=max(90,mdx_duration*5+60))
            test=mdx_probe(mdx_output)
            if not mdx_android_hw_valid(test,mdx_video_stream): raise ValueError('hardware output format')
            # Decode the first frames to detect known MediaCodec startup corruption.
            subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(mdx_output),'-map','0:v:0','-frames:v','12','-f','null','-'],check=True,timeout=30,capture_output=True)
        except (mdx_Error,ValueError,OSError,subprocess.SubprocessError) as exc:
            if mdx_error_code(exc,'MEDIA')=='YT-STORAGE-102': raise
            mdx_log('[mdx_android_hw] fallback='+type(exc).__name__)
            mdx_output.unlink(missing_ok=True)
            mdx_ui_method='영상 H.264 소프트웨어 변환'
            mdx_ffmpeg(mdx_args,mdx_duration,mdx_task='고속 소프트웨어 미디어 파일 생성')
    else:
        mdx_ffmpeg(mdx_args, mdx_duration, mdx_task='미디어 파일 생성')

    mdx_final = mdx_probe(
        mdx_output, '05  /  완성 파일 검증'
    )
    mdx_final_video = [
        mdx_stream for mdx_stream in mdx_final['streams']
        if mdx_stream['codec_type'] == 'video'
    ]
    mdx_final_audio = [
        mdx_stream for mdx_stream in mdx_final['streams']
        if mdx_stream['codec_type'] == 'audio'
    ]
    if (
        mdx_video and (
            not mdx_final_video
            or mdx_final_video[0].get('codec_name') != (mdx_video_stream['codec_name'] if mdx_copy else 'h264')
            or mdx_final_video[0].get('pix_fmt') not in (('yuv420p','nv12','yuv420p10le','p010le') if mdx_copy else ('yuv420p','nv12'))
        )
    ):
        raise mdx_Error(
            '완성 파일의 영상 코덱 또는 픽셀 형식을 확인하지 못했어요.'
        )
    mdx_expected = 'mp3' if mdx_mode == 'mp3' else 'aac'
    if (
        mdx_audio and (
            not mdx_final_audio
            or mdx_final_audio[0].get('codec_name') != mdx_expected
        )
    ):
        raise mdx_Error('완성 파일의 음성 코덱을 확인하지 못했어요.')
    if mdx_video:
        if any(mdx_final_video[0].get(k) != mdx_video_stream.get(k) for k in ('width','height')):
            raise mdx_Error('변환 후 영상 크기가 달라졌어요. 원본을 보존했어요.\n\n오류 코드: YT-MEDIA-702')
        def mdx_fps_of(stream):
            try:
                n,d=map(float,(stream.get('avg_frame_rate') or '0/0').split('/'))
                return n/d if d and n>0 else None
            except (ValueError,TypeError,AttributeError):
                return None
        a,b=mdx_fps_of(mdx_video_stream),mdx_fps_of(mdx_final_video[0])
        if not mdx_exact_clip and a and b and abs(a-b)>max(0.2,a*0.01):
            raise mdx_Error('변환 후 평균 FPS가 달라졌어요. 원본을 보존했어요.\n\n오류 코드: YT-MEDIA-702')
        if mdx_copy and mdx_hdr and mdx_final_video[0].get('color_transfer') != mdx_video_stream.get('color_transfer'):
            raise mdx_Error('HDR 색상 정보를 보존하지 못했어요.\n\n오류 코드: YT-MEDIA-702')
    try:
        mdx_reference_duration = float((mdx_video_probe if mdx_video else mdx_audio_probe)['format']['duration'])
        mdx_final_duration = float(mdx_final['format']['duration'])
        if mdx_exact_clip: mdx_reference_duration=mdx_duration
        if mdx_reference_duration > 0 and abs(mdx_final_duration-mdx_reference_duration) > (max(0.25,mdx_reference_duration*0.01) if mdx_exact_clip else max(2,mdx_reference_duration*0.01)):
            raise mdx_Error('완성 파일의 재생 시간이 소스와 일치하지 않아요.\n\n오류 코드: YT-MEDIA-702')
    except (KeyError, TypeError, ValueError):
        mdx_warnings.append('재생 시간을 비교하지 못했어요.')
    if mdx_video:
        mdx_final['mdx_timing'] = {'source':mdx_timing_sample(mdx_video),'output':mdx_timing_sample(mdx_output)}
        mdx_log('[mdx_timing] '+json.dumps(mdx_final['mdx_timing']))
    mdx_log(json.dumps(mdx_final, ensure_ascii=False))
    mdx_add_file(
        mdx_output, 'photo' if mdx_video else 'audio', mdx_when, mdx_final
    )
    mdx_quality = mdx_quality_record(mdx_video, mdx_audio, mdx_video_probe,
        mdx_audio_probe if mdx_audio else None, mdx_output, mdx_final,
        mdx_copy if mdx_video else False,
        bool(mdx_audio and not mdx_exact_clip and mdx_mode != 'mp3' and mdx_audio_stream.get('codec_name') == 'aac'))
    if mdx_quality is not None:
        mdx_files[-1]['mdx_quality'] = mdx_quality



def mdx_thumbnail(mdx_info, mdx_when, mdx_name):
    global mdx_ui_method
    mdx_ui_method = ''
    mdx_line('04  /  썸네일 준비\n\n이미지와 날짜 정보를 정리하고 있어요.')
    import piexif

    mdx_candidates = [
        Path(mdx_thumbnail_item['filepath'])
        for mdx_thumbnail_item in reversed(mdx_info.get('thumbnails') or [])
        if (
            mdx_thumbnail_item.get('filepath')
            and Path(mdx_thumbnail_item['filepath']).is_file()
            and Path(mdx_thumbnail_item['filepath']).stat().st_size > 0
        )
    ]
    if not mdx_candidates:
        mdx_candidates = [
            mdx_candidate
            for mdx_candidate in mdx_job.glob('mdx_thumb.*')
            if (
                mdx_candidate.suffix.lower()
                in ('.jpg', '.jpeg', '.png', '.webp')
                and mdx_candidate.stat().st_size > 0
            )
        ]
    if not mdx_candidates:
        raise mdx_Error('썸네일을 받지 못했어요.')

    mdx_source_image = mdx_candidates[0]
    ident=str(mdx_info.get('id',''))
    if not re.fullmatch(r'[A-Za-z0-9_-]{11}',ident):
        raise mdx_Error('썸네일 영상 ID를 확인하지 못했어요.')
    mdx_output = mdx_job / ('youtube_mdx_'+ident+'.jpg')
    if mdx_source_image.read_bytes()[:2] == b'\xff\xd8':
        shutil.copyfile(mdx_source_image, mdx_output)
    else:
        mdx_ffmpeg([
            '-i', str(mdx_source_image),
            '-frames:v', '1', '-q:v', '2', str(mdx_output)
        ])

    mdx_stamp = mdx_when.strftime('%Y:%m:%d %H:%M:%S').encode('ascii')
    mdx_zone = mdx_when.strftime('%z')
    mdx_zone = (mdx_zone[:3] + ':' + mdx_zone[3:]).encode('ascii')
    mdx_exif = {
        '0th': {
            piexif.ImageIFD.DateTime: mdx_stamp,
            piexif.ImageIFD.Software: b'mdx YouTube Downloader'
        },
        'Exif': {
            piexif.ExifIFD.DateTimeOriginal: mdx_stamp,
            piexif.ExifIFD.DateTimeDigitized: mdx_stamp
        },
        'GPS': {}, '1st': {}, 'thumbnail': None
    }
    for mdx_tag in (36880, 36881, 36882):
        if mdx_tag in piexif.TAGS['Exif']:
            mdx_exif['Exif'][mdx_tag] = mdx_zone
    piexif.insert(piexif.dump(mdx_exif), str(mdx_output))
    if (
        piexif.load(str(mdx_output))['Exif'].get(
            piexif.ExifIFD.DateTimeOriginal
        ) != mdx_stamp
    ):
        raise mdx_Error('썸네일 날짜 정보를 기록하지 못했어요.')
    try:
        mdx_image_info = mdx_probe(mdx_output, '05  /  썸네일 확인')
    except Exception as mdx_problem:
        mdx_log('[mdx_thumbnail] info unavailable: ' + type(mdx_problem).__name__)
        mdx_image_info = {}
    mdx_add_file(mdx_output, 'photo', mdx_when, mdx_image_info)



def mdx_checkpoint(mdx_manifest):
    mdx_write(mdx_job / 'mdx_result.json', mdx_manifest)


def mdx_photo_access():
    import ctypes
    import threading
    from rubicon.objc import ObjCClass, Block

    ctypes.CDLL('/System/Library/Frameworks/Photos.framework/Photos')
    if ctypes.CDLL(None).pthread_main_np() != 0:
        raise mdx_Error('사진 저장은 a-Shell의 작업 스레드에서만 실행할 수 있어요.')
    mdx_library = ObjCClass('PHPhotoLibrary')
    mdx_auth = int(mdx_library.authorizationStatusForAccessLevel_(1))
    if mdx_auth == 0:
        mdx_event = threading.Event()
        mdx_value = {}

        def mdx_authorized(mdx_status):
            try:
                mdx_value['status'] = int(mdx_status)
            finally:
                mdx_event.set()

        mdx_auth_block = Block(mdx_authorized, None, ctypes.c_long)
        # Keep the Python block alive even if the permission wait expires.
        mdx_photo_blocks.append(mdx_auth_block)
        mdx_library.requestAuthorizationForAccessLevel_handler_(1, mdx_auth_block)
        if not mdx_event.wait(120):
            raise mdx_Error('사진 추가 권한 요청의 응답을 받지 못했어요.')
        mdx_auth = mdx_value.get('status', -1)
    if mdx_auth != 3:
        raise mdx_Error('설정에서 a-Shell mini의 사진 추가 권한을 허용해 주세요.')
    return mdx_library.sharedPhotoLibrary, ObjCClass('PHAssetChangeRequest'), ObjCClass('NSURL'), ObjCClass('NSDate'), Block


mdx_photo_blocks = []


def mdx_photo_commit(mdx_bridge, mdx_path, mdx_epoch):
    """Device-tested synchronous PhotoKit call; exceptions are ambiguous after entry."""
    mdx_library, mdx_asset, mdx_url_class, mdx_date_class, mdx_block = mdx_bridge
    mdx_native_url = mdx_url_class.fileURLWithPath_(str(mdx_path))
    mdx_native_date = mdx_date_class.dateWithTimeIntervalSince1970_(float(mdx_epoch))
    mdx_outcome = {}

    def mdx_change():
        try:
            if mdx_path.suffix.lower() in ('.mp4', '.mov'):
                mdx_req = mdx_asset.creationRequestForAssetFromVideoAtFileURL_(mdx_native_url)
            elif mdx_path.suffix.lower() in ('.jpg', '.jpeg', '.png'):
                mdx_req = mdx_asset.creationRequestForAssetFromImageAtFileURL_(mdx_native_url)
            else:
                raise ValueError('unsupported photo format')
            mdx_outcome['created'] = mdx_req is not None
            if mdx_req is not None:
                mdx_req.creationDate = mdx_native_date
                mdx_outcome['date_set'] = True
        except BaseException as mdx_problem:
            # Never let a Python exception cross an Objective-C block boundary.
            mdx_outcome['block_error'] = type(mdx_problem).__name__

    mdx_change_block = mdx_block(mdx_change, None)
    mdx_ok = bool(mdx_library.performChangesAndWait_error_(mdx_change_block, None))
    if mdx_ok and mdx_outcome.get('created') and mdx_outcome.get('date_set'):
        return 'saved'
    if mdx_ok and mdx_outcome.get('created'):
        return 'saved_warning'  # asset may exist; never auto-submit again
    if mdx_ok or mdx_outcome.get('block_error'):
        return 'unknown'
    return 'failed'


def mdx_storage_summary(mdx_manifest):
    items = mdx_manifest['mdx_files']
    states = ('saved','saved_warning','pending','failed','unknown','in_flight')
    counts = {state:0 for state in states}
    for item in items:
        state = item.get('mdx_save_state','pending')
        counts[state if state in counts else 'unknown'] += 1
    mdx_manifest['mdx_storage'] = counts
    audio = [i for i in items if i.get('mdx_kind') in ('audio','file') and i.get('mdx_save_state') in ('saved','saved_warning')]
    mdx_manifest['mdx_audio_files'] = audio
    mode = mdx_manifest.get('mdx_request',{}).get('mdx_mode')
    expected = {'video':1,'both':2,'thumbnail':1,'m4a':1,'mp3':1,'clip':1,'subtitle':1,'live':1}.get(mode,mdx_manifest.get('mdx_expected_count',len(items)))
    mdx_manifest['mdx_expected_count'] = expected
    photo = items  # SAF verifies every media type before completion.
    good = [i for i in photo if i.get('mdx_save_state') in ('saved','saved_warning')]
    missing = max(0, expected-len(items))
    failed = missing + sum(i.get('mdx_save_state')=='failed' for i in photo)
    unknown = sum(i.get('mdx_save_state') not in ('saved','saved_warning','failed') for i in photo)
    date_warning = any(i.get('mdx_save_state')=='saved_warning' for i in good)
    title = '저장 완료!' if not (failed or unknown or date_warning) else ('일부만 저장했어요.' if good and (failed or unknown) else '저장을 확인해 주세요.')
    def label(i):
        ext=Path(i['mdx_path']).suffix.lower()
        return '자막' if i.get('mdx_kind')=='file' else '음원' if i.get('mdx_kind')=='audio' else '영상' if ext in ('.mp4','.mov') else '사진' if mode=='community' else '썸네일'
    def details(i):
        ext=Path(i['mdx_path']).suffix.lower()
        streams=i.get('mdx_media_info',{}).get('streams',[])
        v=next((x for x in streams if x.get('codec_type')=='video'),{})
        a=next((x for x in streams if x.get('codec_type')=='audio'),{})
        fields=[]
        if label(i)=='영상':
            w,h=v.get('width'),v.get('height')
            if w and h: fields.append(f'{min(w,h)}p')
            try:
                n,d=map(float,v.get('avg_frame_rate','0/0').split('/'))
                if d and n>0: fields.append(f'{n/d:.2f}'.rstrip('0').rstrip('.')+'FPS')
            except (TypeError,ValueError,AttributeError): pass
            if v.get('codec_name'): fields.append(v['codec_name'].upper().replace('H264','H.264'))
        elif label(i) in ('썸네일','사진'):
            if v.get('width') and v.get('height'): fields.append(f"{v['width']}×{v['height']}")
            fields.append(ext.lstrip('.').upper())
        else:
            fields.append(ext.lstrip('.').upper())
            codec=a.get('codec_name','').upper()
            if codec and codec not in fields: fields.append(codec)
            if a.get('bit_rate'): fields.append(f"{int(a['bit_rate'])/1000:.0f}kbps")
        size=i.get('mdx_size_bytes')
        if isinstance(size,(int,float)) and size>0:
            fields.append(f'{size/1000000000:.2f}GB' if size>=1000000000 else f'{size/1000000:.1f}MB')
        if label(i)=='영상' and len(fields)>=3:
            # Keep the native iOS alert compact; resolution/FPS then codec/size.
            split_at = next((j for j,f in enumerate(fields) if f in ('H.264','HEVC','AV1','VP9')), len(fields)-1)
            if split_at > 0:
                return ' · '.join(fields[:split_at])+'\n'+' · '.join(fields[split_at:])
        return ' · '.join(fields)
    rows=[]
    if not (failed or unknown):
        if audio: rows.append(('자막 파일을 내 파일의 Documents 폴더에 저장했어요.' if mode=='subtitle' else '음원 파일을 내 파일의 Music 폴더에 저장했어요.'))
        elif len(good)==2 and mode=='both': rows.append('영상과 썸네일을 갤러리에 저장했어요.')
        elif good: rows.append(f'사진 {len(good)}장을 갤러리에 저장했어요.' if mode=='community' else label(good[0])+'을 갤러리에 저장했어요.' if label(good[0])=='썸네일' else '영상을 갤러리에 저장했어요.')
        if mode=='community' and len(good)>1:
            total=sum(i.get('mdx_size_bytes') or 0 for i in good)
            rows.append(' · '.join(sorted({Path(i['mdx_path']).suffix[1:].upper() for i in good}))+' · 총 '+mdx_human_size(total))
        for i in ([] if mode=='community' and len(good)>1 else good):
            d=details(i)
            if d: rows.append((label(i)+' · ' if len(items)>1 else '')+d)
    else:
        for i in photo:
            st=i.get('mdx_save_state')
            status={'saved':'저장 완료','saved_warning':'저장 완료 (날짜 확인 필요)','failed':'저장 실패','unknown':'저장 여부 확인 필요','in_flight':'저장 여부 확인 필요','pending':'저장 대기'}.get(st,'확인 필요')
            rows.append(label(i)+': '+status+(' · '+i['mdx_save_error'] if i.get('mdx_save_error') else ''))
        wanted={'video':['영상'],'both':['영상','썸네일'],'thumbnail':['썸네일'],'m4a':['음원'],'mp3':['음원'],'clip':['영상'],'live':['영상'],'subtitle':['자막']}.get(mode,[])
        for name in wanted:
            if not any(label(i)==name for i in items): rows.append(name+': 준비 실패')
        if failed: rows.append('실패 '+str(failed)+'개')
        if unknown: rows.append('확인 필요 '+str(unknown)+'개 · 중복 저장 방지를 위해 자동 재저장하지 않아요.')
        if any(i.get('mdx_recovery_file') for i in photo):
            rows.append('복구용 파일은 Termux 작업 폴더에 보존해요.')
        else:
            rows.append('완성된 파일이 있으면 작업 폴더에 보존해요.')
    date=mdx_manifest.get('mdx_recorded_date')
    source=mdx_manifest.get('mdx_date_source')
    if date and (good or audio) and not date_warning:
        desc={'original_timestamp':'원본 게시일','original_date':'원본 게시일','download':'다운로드 날짜','download_fallback':'게시일 미확인 · 다운로드 날짜'}.get(source,'기록 날짜')
        rows.append(date+' ('+desc+')')
    if date_warning: rows.append('날짜 지정 여부를 확인해 주세요.')
    if good and not audio: rows.append('갤러리의 최근 저장된 항목에서 확인해 주세요.')
    warnings=mdx_manifest.get('mdx_warnings')
    if warnings is None:
        # Older results have a raw message; preserve warning lines but omit redundant timestamp.
        warnings=[x for x in mdx_manifest.get('mdx_message','').splitlines() if x.strip() and not x.startswith('파일에 기록한 날짜:')]
    for w in dict.fromkeys(warnings):
        if w.startswith('게시 날짜만 제공되어') or (source=='download_fallback' and w.startswith('원본 게시 날짜를 찾지 못해')): continue
        rows.append(w)
    mdx_manifest['mdx_return_url'] = mdx_manifest.get('mdx_return_target','') if (good or audio) else ''
    if failed or unknown:
        warning_code=next((m.group(0) for w in (mdx_manifest.get('mdx_warnings') or []) for m in [re.search(r'\bYT-[A-Z]+-\d{3}\b',str(w))] if m), 'YT-MEDIA-701')
        save_code=next((i.get('mdx_save_error') for i in photo if i.get('mdx_save_error')),None)
        mdx_manifest['mdx_error_report'] = mdx_error_report(mdx_manifest,save_code or warning_code,'SAVE' if save_code else 'MEDIA')
        mdx_guidance=mdx_error_info(save_code or warning_code,'SAVE' if save_code else 'MEDIA')
        mdx_manifest.update(mdx_guidance)
        rows.append('해결 방법: '+mdx_guidance['mdx_user_action'])
        if not any(mdx_guidance['mdx_error_code'] in str(row) for row in rows): rows.append('오류 코드: '+mdx_guidance['mdx_error_code'])
    else:
        mdx_manifest['mdx_error_report'] = ''
        for key in ('mdx_error_code','mdx_stage','mdx_error_title','mdx_error_reason','mdx_user_action','mdx_retryable'):
            mdx_manifest.pop(key,None)
    mdx_manifest['mdx_completion_title']=title
    mdx_manifest['mdx_completion_message']='\n\n'.join(rows)
    return counts


def mdx_recovery_export(item):
    # Keep original job file for photo retry; create a separate Files-visible candidate.
    try:
        src=(mdx_documents/item['mdx_path']).resolve()
        if src.parent!=mdx_job.resolve() or not src.is_file() or src.stat().st_size<=0:
            return
        folder=(Path.home()/'Documents'/'mdx_youtube_recovery'/mdx_job.name)
        folder.mkdir(parents=True,exist_ok=True)
        dest=folder/src.name
        size=src.stat().st_size
        if dest.is_file() and not dest.is_symlink() and dest.stat().st_size==size:
            import hashlib
            with src.open('rb') as a, dest.open('rb') as b:
                if hashlib.file_digest(a,'sha256').digest()!=hashlib.file_digest(b,'sha256').digest():
                    return
            item['mdx_recovery_file']='mdx_youtube_recovery/'+mdx_job.name+'/'+src.name
            return
        if dest.exists() or mdx_capacity(folder)['effective']<size:
            return
        temp=folder/('mdx_copy_'+uuid.uuid4().hex+'.tmp')
        try:
            shutil.copyfile(src,temp)
            if temp.stat().st_size!=size:
                return
            os.utime(temp,(src.stat().st_atime,src.stat().st_mtime))
            temp.replace(dest)
            item['mdx_recovery_file']='mdx_youtube_recovery/'+mdx_job.name+'/'+src.name
        finally:
            temp.unlink(missing_ok=True)
    except (OSError,ValueError,KeyError):
        mdx_log('[mdx_recovery_export] copy unavailable')


def mdx_store_photos(mdx_manifest, mdx_when):
    mdx_manifest['mdx_storage_contract'] = 1
    mdx_manifest['mdx_status'] = 'ready'
    mdx_storage_summary(mdx_manifest)
    mdx_checkpoint(mdx_manifest)
    mdx_photos = [i for i in mdx_manifest['mdx_files'] if i['mdx_kind'] == 'photo' and i.get('mdx_save_state') in ('pending','failed')] 
    if not mdx_photos:
        mdx_storage_summary(mdx_manifest)
        mdx_checkpoint(mdx_manifest)
        return
    try:
        mdx_bridge = mdx_photo_access()
    except Exception as mdx_problem:
        mdx_log('[mdx_photokit] setup_failed=' + type(mdx_problem).__name__)
        for mdx_item in mdx_photos:
            mdx_item.update(mdx_save_state='failed', mdx_save_error='YT-SAVE-802')
            mdx_recovery_export(mdx_item)
        mdx_storage_summary(mdx_manifest)
        mdx_checkpoint(mdx_manifest)
        return
    for mdx_item in mdx_photos:
        mdx_path = (mdx_documents / mdx_item['mdx_path']).resolve()
        if mdx_path.parent != mdx_job.resolve() or not mdx_path.is_file() or mdx_path.stat().st_size <= 0:
            mdx_item.update(mdx_save_state='failed', mdx_save_error='YT-FILE-801')
            mdx_checkpoint(mdx_manifest)
            continue
        # Conservative experimental reserve, not a claim about PhotoKit disk allocation.
        mdx_space_check(mdx_path.parent, mdx_path.stat().st_size, 'photokit_estimate')
        mdx_line('06  /  사진 앱 저장\n\n' + ('영상' if mdx_path.suffix.lower() in ('.mp4','.mov') else '이미지') + '  /  ' + mdx_human_size(mdx_path.stat().st_size) + '\n저장 요청 처리 중')
        mdx_item['mdx_save_state'] = 'in_flight'
        mdx_storage_summary(mdx_manifest)
        mdx_checkpoint(mdx_manifest)
        mdx_start = time.monotonic()
        try:
            mdx_state = mdx_photo_commit(mdx_bridge, mdx_path, mdx_when.timestamp())
        except BaseException as mdx_problem:
            mdx_log('[mdx_photokit] ambiguous=' + type(mdx_problem).__name__)
            mdx_state = 'unknown'
        mdx_item['mdx_save_state'] = mdx_state
        if mdx_state in ('saved','saved_warning'):
            mdx_item.pop('mdx_save_error',None)
        if mdx_state not in ('saved', 'saved_warning'):
            mdx_item['mdx_save_error'] = 'YT-SAVE-803' if mdx_state == 'unknown' else 'YT-SAVE-802'
        if mdx_state=='failed':
            mdx_recovery_export(mdx_item)
        mdx_log('[mdx_photokit] state=' + mdx_state + f' seconds={time.monotonic()-mdx_start:.2f}')
        mdx_storage_summary(mdx_manifest)
        mdx_checkpoint(mdx_manifest)
        if mdx_state in ('saved', 'saved_warning'):
            # B Zone must skip these items regardless of marker availability.
            (mdx_documents / mdx_item['mdx_marker']).write_text('saved', encoding='utf-8')
    mdx_storage_summary(mdx_manifest)
    mdx_checkpoint(mdx_manifest)


def mdx_reconcile_storage(mdx_previous, mdx_result_path):
    """Only a new, compatible callback can consume storage contract 2."""
    mdx_changed = False
    for mdx_item in mdx_previous.get('mdx_files', []):
        if mdx_item.get('mdx_save_state') == 'in_flight':
            mdx_item.update(mdx_save_state='unknown', mdx_save_error='YT-SAVE-803')
            mdx_changed = True
        elif mdx_item.get('mdx_kind') == 'photo' and mdx_item.get('mdx_save_state') == 'pending':
            # A crash may have occurred before this item was submitted; never auto-submit on recovery.
            mdx_item.update(mdx_save_state='failed', mdx_save_error='YT-SAVE-802')
            mdx_changed = True
    mdx_storage_summary(mdx_previous)
    mdx_write(mdx_result_path, mdx_previous)
    return mdx_previous


def mdx_acknowledged(mdx_manifest):
    return (
        bool(mdx_manifest.get('mdx_files'))
        and all(
            (mdx_documents / mdx_item['mdx_marker']).is_file()
            for mdx_item in mdx_manifest['mdx_files']
        )
    )


def mdx_callback(mdx_id):
    import shlex

    mdx_query = urllib.parse.urlencode({
        'name': '유튜브 다운로드',
        'input': 'text',
        'text': 'mdx-return:' + mdx_id
    }, quote_via=urllib.parse.quote)
    mdx_callback_url = 'shortcuts://run-shortcut?' + mdx_query
    mdx_callback_log = mdx_jobs / mdx_id / 'mdx_debug.log'
    mdx_return_file = mdx_root / ('mdx_return_'+mdx_launch_id+'.sh' if mdx_launch_id else 'mdx_return.sh')
    mdx_return_temp = (
        mdx_root / f'mdx_return_{uuid.uuid4().hex}.tmp'
    )
    with mdx_callback_log.open('a', encoding='utf-8') as mdx_handle:
        mdx_handle.write(
            '[mdx_callback_v3] preparing native handoff\n'
        )
        mdx_handle.write(mdx_callback_url + '\n')
    mdx_return_script = (
        "echo '[mdx_callback_v3] native open requested' >> "
        + shlex.quote(str(mdx_callback_log))
        + '\nopen ' + shlex.quote(mdx_callback_url) + '\n'
    )
    mdx_return_temp.write_text(mdx_return_script, encoding='utf-8')
    mdx_return_temp.replace(mdx_return_file)
    mdx_ui_handoff(mdx_id)


def mdx_patch_webkit_navigation():
    # 기존에 실제 성공한 navigation 패치를 유지한다.
    import textwrap

    mdx_dist = importlib.metadata.distribution('yt-dlp-apple-webkit-jsi')
    if mdx_dist.version != '0.1.1':
        raise mdx_Error(
            '웹뷰 구성요소 버전이 달라요. 화면 이동 수정 코드를 확인해 주세요.'
        )
    if 'yt_dlp_plugins.webkit_jsi.lib.api' in sys.modules:
        raise mdx_Error(
            '웹뷰 구성요소가 먼저 실행됐어요. '
            'a-Shell mini를 완전히 종료한 뒤 다시 실행해 주세요.'
        )
    mdx_path = Path(mdx_dist.locate_file(
        'yt_dlp_plugins/webkit_jsi/lib/api.py'
    ))
    mdx_original = mdx_path.read_text(encoding='utf-8')
    mdx_checks = (
        '# mdx_webkit_navigation_v1',
        'mdx_nav = {"mdx_ready": set()}',
        'def mdx_decide_navigation(',
        'mdx_nav["mdx_callback"] = CFUNCTYPE(',
        "pa.sel_registerName(b'webView:decidePolicyForNavigationAction:decisionHandler:')",
        'mdx_nav["mdx_ready"].discard(webview)',
        'mdx_nav["mdx_ready"].add(webview)',
        'mdx_nav["mdx_ready"].discard(wv)',
    )
    if any(mdx_check in mdx_original for mdx_check in mdx_checks):
        if not all(
            mdx_original.count(mdx_check) == 1
            for mdx_check in mdx_checks
        ):
            raise mdx_Error(
                '화면 이동 수정 내용이 일부만 있어요. mdx_debug.log를 확인해 주세요.'
            )
        compile(mdx_original, str(mdx_path), 'exec')
        mdx_log('[mdx_webkit_navigation_v1] already installed')
        return

    mdx_lines = mdx_original.splitlines(keepends=True)

    def mdx_insert(mdx_anchor, mdx_code, mdx_after=False, mdx_extra=0):
        mdx_hits = [
            mdx_i
            for mdx_i, mdx_line in enumerate(mdx_lines)
            if mdx_line.strip() == mdx_anchor
        ]
        if len(mdx_hits) != 1:
            mdx_log('WebKit anchor mismatch: ' + mdx_anchor)
            raise mdx_Error(
                '웹뷰 코드의 구조가 예상과 달라요. mdx_debug.log를 확인해 주세요.'
            )
        mdx_i = mdx_hits[0]
        mdx_line = mdx_lines[mdx_i]
        mdx_indent = mdx_line[:len(mdx_line) - len(mdx_line.lstrip())]
        mdx_code = textwrap.dedent(mdx_code).strip('\n') + '\n'
        mdx_lines[
            mdx_i + int(mdx_after):mdx_i + int(mdx_after)
        ] = textwrap.indent(
            mdx_code, mdx_indent + ' ' * mdx_extra
        ).splitlines(keepends=True)

    mdx_insert(
        'meth_list: PyNeApple.METH_LIST_TYPE = (',
        '''
        # mdx_webkit_navigation_v1
        from ctypes import c_ssize_t as mdx_ns_integer
        mdx_nav = {"mdx_ready": set()}

        def mdx_decide_navigation(mdx_self, mdx_sel, mdx_webview, mdx_action, mdx_handler):
            mdx_block = cast(mdx_handler, POINTER(ObjCBlock)).contents
            mdx_decide = mdx_block.as_pycb(None, mdx_ns_integer)
            mdx_decide(0 if mdx_webview in mdx_nav["mdx_ready"] else 1)

        mdx_nav["mdx_callback"] = CFUNCTYPE(
            None, c_void_p, c_void_p, c_void_p, c_void_p, c_void_p
        )(mdx_decide_navigation)
        '''
    )
    mdx_insert(
        'meth_list: PyNeApple.METH_LIST_TYPE = (',
        '''
        (
            pa.sel_registerName(b'webView:decidePolicyForNavigationAction:decisionHandler:'),
            mdx_nav["mdx_callback"],
            b'v@:@@@?',
        ),
        ''',
        mdx_after=True,
        mdx_extra=4
    )
    mdx_insert(
        'fut_navidone: CFRL_Future[None] = CFRL_Future()',
        'mdx_nav["mdx_ready"].discard(webview)'
    )
    mdx_insert(
        'await fut_navidone',
        'mdx_nav["mdx_ready"].add(webview)',
        mdx_after=True
    )
    mdx_insert(
        'pa.release_obj(c_void_p(wv))',
        'mdx_nav["mdx_ready"].discard(wv)'
    )
    mdx_patched = ''.join(mdx_lines)
    compile(mdx_patched, str(mdx_path), 'exec')
    mdx_backup = mdx_path.with_name('api.pi.mdx_navigation_v1.bak')
    if not mdx_backup.exists():
        mdx_backup.write_bytes(mdx_path.read_bytes())
    mdx_temp = mdx_path.with_name(
        'mdx_navigation_' + uuid.uuid4().hex + '.tmp'
    )
    try:
        mdx_temp.write_text(mdx_patched, encoding='utf-8')
        mdx_temp.replace(mdx_path)
    finally:
        mdx_temp.unlink(missing_ok=True)
    importlib.invalidate_caches()
    mdx_log('[mdx_webkit_navigation_v1] installed')


def mdx_patch_ejs_navigation():
    # 실제 사용자가 성공한 v1 패치. 의도적으로 변경하지 않는다.
    import textwrap

    mdx_dist = importlib.metadata.distribution('yt-dlp-apple-webkit-jsi')
    if mdx_dist.version != '0.1.1':
        raise mdx_Error(
            'WebKit 구성요소 버전이 변경됐어요. '
            'EJS 이동 차단 패치를 확인해야 해요.'
        )
    mdx_path = Path(mdx_dist.locate_file(
        'yt_dlp_plugins/webkit_jsi/lib/api.py'
    ))
    mdx_original = mdx_path.read_text(encoding='utf-8')
    mdx_marker = '# mdx_ejs_location_guard_v1'

    if mdx_marker in mdx_original:
        if mdx_original.count(mdx_marker) != 1:
            raise mdx_Error('EJS 이동 차단 패치가 중복됐어요.')
        compile(mdx_original, str(mdx_path), 'exec')
        mdx_log('[mdx_ejs_location_guard_v1] already installed')
        return

    mdx_anchor = (
        'real_script = SCRIPT_TEMPL.replace('
        'SCRIPT_PHOLDER, script)'
    )
    mdx_lines = mdx_original.splitlines(keepends=True)
    mdx_hits = [
        mdx_i
        for mdx_i, mdx_line in enumerate(mdx_lines)
        if mdx_line.strip() == mdx_anchor
    ]
    if len(mdx_hits) != 1:
        raise mdx_Error(
            'WebKit JavaScript 실행 위치를 정확히 확인하지 못했어요.'
        )
    mdx_index = mdx_hits[0]
    mdx_original_line = mdx_lines[mdx_index]
    mdx_indent = mdx_original_line[
        :len(mdx_original_line) - len(mdx_original_line.lstrip())
    ]
    mdx_injection = textwrap.dedent('''
        # mdx_ejs_location_guard_v1
        mdx_synthetic_location = (
            'globalThis.location = new URL('
            '"https://www.youtube.com/watch?v=yt-dlp-wins");'
        )

        if mdx_synthetic_location in script:
            mdx_count = script.count(mdx_synthetic_location)
            mdx_guarded_location = (
                'if (typeof globalThis.location === "undefined") '
                + mdx_synthetic_location
            )
            script = script.replace(
                mdx_synthetic_location,
                mdx_guarded_location
            )
            pa.logger.debug(
                '[mdx_ejs_location_guard_v1] '
                f'protected={mdx_count}'
            )
        elif 'yt-dlp-wins' in script:
            raise RuntimeError(
                'EJS 가짜 주소 처리 구조가 변경됐어요. '
                '안전을 위해 JavaScript 실행을 중단했어요.'
            )
    ''').strip('\n') + '\n'
    mdx_lines.insert(
        mdx_index,
        textwrap.indent(mdx_injection, mdx_indent)
    )
    mdx_patched = ''.join(mdx_lines)
    compile(mdx_patched, str(mdx_path), 'exec')
    mdx_backup = mdx_path.with_name('api.py.mdx_pre_ejs_guard_v1.bak')
    if not mdx_backup.exists():
        mdx_backup.write_bytes(mdx_path.read_bytes())
    mdx_temp = mdx_path.with_name(
        'mdx_ejs_guard_' + uuid.uuid4().hex + '.tmp'
    )
    try:
        mdx_temp.write_text(mdx_patched, encoding='utf-8')
        mdx_temp.replace(mdx_path)
    finally:
        mdx_temp.unlink(missing_ok=True)
    importlib.invalidate_caches()
    mdx_log('[mdx_ejs_location_guard_v1] installed')



# ========== MANDOO Update · public v1.0.0 ==========
# 다운로드 성공 후에만 사용, 실패 시 저장 과정에 영향 없음.
# 알림/설치 UI는 단축어의 파일 저장 완료 구간에서 mdx_update를 읽어 처리.

def mdx_update_version_code(mdx_value):
    """세 자리 숫자 버전만 인정. 1.2.3 -> 1002003"""
    if not isinstance(mdx_value, str):
        return None
    mdx_match = re.fullmatch(r'(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})', mdx_value)
    if not mdx_match:
        return None
    mdx_major, mdx_minor, mdx_patch = map(int, mdx_match.groups())
    return mdx_major * 1000000 + mdx_minor * 1000 + mdx_patch


def mdx_update_install_url(mdx_value):
    if not isinstance(mdx_value, str) or len(mdx_value) > 180:
        return False
    mdx_url_parts = urllib.parse.urlsplit(mdx_value)
    return (
        mdx_url_parts.scheme == 'https'
        and mdx_url_parts.hostname == 'www.icloud.com'
        and mdx_url_parts.username is None
        and mdx_url_parts.password is None
        and mdx_url_parts.port is None
        and mdx_url_parts.query == ''
        and mdx_url_parts.fragment == ''
        and re.fullmatch(r'/shortcuts/[0-9a-fA-F]{32}', mdx_url_parts.path) is not None
    )


def mdx_update_parse(mdx_payload):
    """Untrusted public JSON -> validated upgrade data or None."""
    if not isinstance(mdx_payload, dict) or mdx_payload.get('schema') != 1:
        return None
    mdx_catalog = mdx_payload.get('shortcuts')
    if not isinstance(mdx_catalog, dict):
        return None
    mdx_entry = mdx_catalog.get(MDX_PUBLIC_SHORTCUT_ID)
    if not isinstance(mdx_entry, dict) or mdx_entry.get('status') != 'published':
        return None
    mdx_ver = mdx_entry.get('version')
    mdx_code = mdx_update_version_code(mdx_ver)
    if (
        mdx_code is None
        or mdx_code <= MDX_PUBLIC_VERSION_CODE
        or mdx_entry.get('version_code') != mdx_code
        or not mdx_update_install_url(mdx_entry.get('install_url'))
    ):
        return None
    mdx_raw_notes = mdx_entry.get('notes')
    if not isinstance(mdx_raw_notes, list):
        mdx_raw_notes = []
    mdx_safe_notes = [
        mdx_line[:200] for mdx_line in mdx_raw_notes[:4]
        if isinstance(mdx_line, str) and len(mdx_line) <= 400
    ]
    return {
        'available': True,
        'shortcut_id': MDX_PUBLIC_SHORTCUT_ID,
        'current_version': MDX_PUBLIC_VERSION,
        'latest_version': mdx_ver,
        'install_url': mdx_entry['install_url'],
        'notes': mdx_safe_notes,
        'required': False
    }


def mdx_check_public_update():
    """24시간 확인 / 3일 알림. 네트워크·파일 오류는 모두 무시."""
    mdx_default = {'available': False}
    mdx_current_time = int(time.time())
    mdx_cache_path = mdx_root / 'mdx_update_cache.json'
    mdx_prompt_path = mdx_root / 'mdx_update_prompt.json'
    try:
        try:
            mdx_cache = json.loads(mdx_cache_path.read_text(encoding='utf-8'))
            if not isinstance(mdx_cache, dict):
                mdx_cache = {}
        except (OSError, ValueError, TypeError):
            mdx_cache = {}

        mdx_last_checked = mdx_cache.get('checked_at', 0)
        mdx_fresh = (
            type(mdx_last_checked) is int
            and 0 <= mdx_current_time - mdx_last_checked < MDX_UPDATE_CHECK_INTERVAL
        )
        if not mdx_fresh:
            # 네트워크 실패가 있어도 같은 실행 중 재시도하지 않도록 기록.
            mdx_cache['checked_at'] = mdx_current_time
            mdx_cache.pop('payload', None)
            try:
                with urllib.request.urlopen(
                    urllib.request.Request(
                        MDX_UPDATE_MANIFEST_URL,
                        headers={'Accept': 'application/json', 'User-Agent': 'MANDOO-Update/1.0'}
                    ),
                    timeout=2.5
                ) as mdx_response:
                    mdx_final = urllib.parse.urlsplit(mdx_response.geturl())
                    if (
                        mdx_final.scheme == 'https'
                        and mdx_final.hostname == 'min5ol.github.io'
                        and mdx_final.path == '/mandooxanx/updates.json'
                    ):
                        mdx_bytes = mdx_response.read(131073)
                        if len(mdx_bytes) <= 131072:
                            mdx_payload = json.loads(mdx_bytes.decode('utf-8'))
                            if isinstance(mdx_payload, dict):
                                mdx_cache['payload'] = mdx_payload
            except (OSError, ValueError, UnicodeError, TimeoutError) as mdx_net_error:
                mdx_log('[mdx_update] offline: ' + type(mdx_net_error).__name__)
            try:
                mdx_write(mdx_cache_path, mdx_cache)
            except OSError:
                pass
        mdx_offer = mdx_update_parse(mdx_cache.get('payload'))
        if not mdx_offer:
            return mdx_default
        try:
            mdx_prompt = json.loads(mdx_prompt_path.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            mdx_prompt = {}
        if not isinstance(mdx_prompt, dict):
            mdx_prompt = {}
        mdx_last_prompt = mdx_prompt.get('prompted_at', 0)
        if (
            mdx_prompt.get('latest_version') == mdx_offer['latest_version']
            and type(mdx_last_prompt) is int
            and 0 <= mdx_current_time - mdx_last_prompt < MDX_UPDATE_REMIND_INTERVAL
        ):
            return mdx_default
        # 알림 메시지를 B zone으로 전달하기 직전에 중복 방지 시점을 저장.
        try:
            mdx_write(mdx_prompt_path, {
                'latest_version': mdx_offer['latest_version'],
                'prompted_at': mdx_current_time
            })
        except OSError:
            pass
        mdx_log('[mdx_update] offer ' + mdx_offer['latest_version'])
        return mdx_offer
    except Exception as mdx_problem:
        mdx_log('[mdx_update] skipped: ' + type(mdx_problem).__name__)
        return mdx_default

# ========== END MANDOO Update ==========

def mdx_live_candidates(info,limit,diagnostics=False,clip=False):
    pool=[]; counts={}; details=[]
    for f in info.get('formats') or []:
        if not isinstance(f,dict): continue
        proto=str(f.get('protocol') or 'unknown'); key=proto if proto in ('m3u8','m3u8_native','http_dash_segments','dash','https','http') else 'other'
        counts[key]=counts.get(key,0)+1
        v,a=str(f.get('vcodec') or 'unknown').lower(),str(f.get('acodec') or 'unknown').lower()
        h=int(f.get('height') or 0); w=int(f.get('width') or 0); height=min(w,h) if w and h else h or w
        valid=mdx_media_host(f.get('url')); reasons=[]
        if not valid: reasons.append('host_or_scheme')
        if f.get('has_drm'): reasons.append('drm_or_uncertain')
        if proto not in ('m3u8','m3u8_native'): reasons.append('protocol')
        if v not in ('none','unknown') and not v.startswith(('avc1','avc3','h264','hev1','hvc1','hevc')) and not (clip and mdx_allow_transcode and v.startswith(('vp9','vp09','av01','av1','vp8')) and f.get('dynamic_range') in (None,'SDR')): reasons.append('video_codec')
        if a not in ('none','unknown') and not a.startswith(('mp4a','aac')) and not (clip and mdx_allow_transcode and a.startswith(('opus','vorbis'))): reasons.append('audio_codec')
        if v!='none' and limit and height and height>limit: reasons.append('quality_limit')
        if v==a=='none': reasons.append('no_stream')
        d={'id':re.sub(r'[^A-Za-z0-9_-]','',str(f.get('format_id','')))[:40],'protocol':key,'host':'allowed' if valid else 'other','vcodec':v[:30],'acodec':a[:30],'size':[w,h],'drm':bool(f.get('has_drm')),'rejected':reasons}
        details.append(d)
        if not reasons: pool.append((f,v,a,height,d))
    audio=sorted((x for x in pool if x[1]=='none' and x[2]!='none'),key=lambda x:(x[0].get('language_preference') or 0,x[0].get('abr') or x[0].get('tbr') or 0),reverse=True)
    candidates=[]
    for f,v,a,height,d in pool:
        if v=='none': continue
        matching=[x for x in audio if not f.get('language') or not x[0].get('language') or f.get('language')==x[0].get('language')]
        if a!='none': candidates.append((f,None,height))
        if a in ('none','unknown') and matching:
            for audio_row in matching[:2]: candidates.append((f,audio_row[0],height))
        elif a=='none': d['rejected'].append('no_compatible_audio_pair')
    candidates.sort(key=lambda x:(x[2],x[0].get('fps') or 0,x[0].get('tbr') or 0),reverse=True)
    return (candidates,counts,details[:40]) if diagnostics else (candidates,counts)

def mdx_capture_live(info,when,name,r,limit):
    global mdx_diagnostic
    candidates,counts,details=mdx_live_candidates(info,limit,diagnostics=True)
    mdx_diagnostic=json.dumps({'live_protocols':counts,'hls_candidates':len(candidates),'filters':details},separators=(',',':'))
    mdx_log('[mdx_live] '+mdx_diagnostic)
    if not candidates: raise mdx_Error('호환 가능한 공개 HLS 후보가 없어요. DASH 전용 방송은 아직 지원하지 않아요.\n\n오류 코드: YT-LIVE-201')
    duration=r['mdx_live_minutes']*60
    live_diag=json.loads(mdx_diagnostic); live_diag['attempts']=[]
    def record_live():
        global mdx_diagnostic
        mdx_diagnostic=json.dumps(live_diag,separators=(',',':'))
    # Only fall back for immediate media setup failures; do not record a second long session.
    for i,(f,a,_) in enumerate(candidates[:3]):
        start=time.monotonic(); out=mdx_job/(name+f'_live_{i+1}.mp4')
        attempt={'video':str(f.get('format_id','')),'audio':str((a or {}).get('format_id','')),'phase':'probe'}; live_diag['attempts'].append(attempt); record_live()
        mdx_space_check(mdx_root,int(((f.get('tbr') or 0)+((a or {}).get('tbr') or 0))*1000*duration/8),'live_estimate')
        args=['-rw_timeout','20000000','-protocol_whitelist','https,tls,tcp,crypto','-live_start_index','-1']+mdx_remote_headers(info,f)+['-i',f['url']]
        if a: args+=['-rw_timeout','20000000','-protocol_whitelist','https,tls,tcp,crypto','-live_start_index','-1']+mdx_remote_headers(info,a)+['-i',a['url']]
        args+=['-t',str(duration),'-map','0:v:0','-map','1:a:0' if a else '0:a:0','-c','copy','-movflags','+faststart',str(out)]
        if str(f.get('vcodec','')).startswith(('hev1','hvc1','hevc')): args[-1:-1]=['-tag:v','hvc1']
        try:
            for j,source in enumerate([f]+([a] if a else [])):
                cmd=['ffprobe','-v','error','-rw_timeout','10000000','-protocol_whitelist','https,tls,tcp,crypto','-live_start_index','-1']+mdx_remote_headers(info,source)+['-show_entries','stream=codec_type,codec_name,width,height','-of','flat',source['url']]
                probe_diag={'id':str(source.get('format_id','')),'writer':'flat'}
                attempt.setdefault('probe_runs',[]).append(probe_diag)
                try:
                    result=subprocess.run(cmd,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=18)
                except subprocess.TimeoutExpired as e:
                    probe_diag.update(error='timeout',stdout_chars=len(e.stdout or ''),stderr_chars=len(e.stderr or ''))
                    raise ValueError('live_probe_timeout') from e
                raw=result.stdout or ''; err=result.stderr or ''
                probe_diag.update(exit=result.returncode,stdout_chars=len(raw),stderr_chars=len(err))
                status=re.search(r'(?i)(?:HTTP error |server returned |HTTP Error )(401|403|429)',raw+'\n'+err)
                if status:
                    probe_diag['http_status']=int(status[1])
                    raise mdx_Error('서버 접근 오류. YT-'+('RATE' if status[1]=='429' else 'ACCESS')+'-'+status[1])
                if result.returncode:
                    probe_diag['error']=('protocol' if 'whitelist' in (raw+err).lower() else 'invalid_data' if 'invalid data' in (raw+err).lower() else 'nonzero_exit')
                    raise ValueError('live_probe_exit')
                try:
                    parsed,valid=mdx_parse_ffprobe_flat(raw)
                except mdx_Error as e:
                    probe_diag['error']='empty_stdout' if not raw.strip() else 'no_flat_streams'
                    probe_diag['flat_fields']=0
                    raise ValueError('live_probe_flat') from e
                streams=parsed['streams']; probe_diag['flat_fields']=valid
                attempt.setdefault('probes',[]).append(streams)
                if j==0 and not any(x.get('codec_type')=='video' and x.get('codec_name') in ('h264','hevc') for x in streams): raise ValueError('live_video_codec')
                if (j==1 or a is None) and not any(x.get('codec_type')=='audio' and x.get('codec_name')=='aac' for x in streams): raise ValueError('live_audio_codec')
            attempt['phase']='record'; record_live(); start=time.monotonic()
            mdx_ffmpeg(args,duration,'공개 라이브 녹화 (실험)',mdx_wall_limit=duration+90)
            attempt['phase']='verify'; record_live(); probe=mdx_probe(out,'05  /  녹화 검증')
            streams=probe.get('streams',[])
            video=next((x for x in streams if x.get('codec_type')=='video'),{})
            if not (video.get('width') and video.get('height')) or video.get('codec_name') not in ('h264','hevc') or not any(x.get('codec_name')=='aac' for x in streams): raise mdx_Error('호환 영상·음성 스트림 검증 실패.\n\n오류 코드: YT-LIVE-202')
            actual=float(probe['format']['duration'])
            if not duration-3<=actual<=duration+5 or (limit and min(video.get('width') or 0,video.get('height') or 0)>limit): raise mdx_Error('녹화 길이 또는 화질 검증 실패. 불완전 파일은 보존해요.\n\n오류 코드: YT-LIVE-202')
            mdx_warnings.append(f'실험적 공개 HLS 녹화 · {actual:.1f}초 · 라이브 지연만큼 시작점이 달라질 수 있어요.')
            mdx_add_file(out,'photo',when,probe); attempt['phase']='complete'; record_live(); return
        except Exception as e:
            attempt.update(error_class=type(e).__name__,code=mdx_error_code(e,'DOWNLOAD'),reason=str(e) if isinstance(e,ValueError) and re.fullmatch(r'live_[a-z_]+',str(e)) else '',ffmpeg=globals().get('mdx_ffmpeg_failure') if attempt['phase']=='record' else None); record_live()
            mdx_log('[mdx_live] candidate_failure='+type(e).__name__)
            if mdx_error_code(e,'DOWNLOAD') in ('YT-ACCESS-401','YT-ACCESS-403','YT-RATE-429','YT-STORAGE-102') or (attempt['phase']!='probe' and time.monotonic()-start>15) or (out.exists() and out.stat().st_size>0) or i+1>=min(3,len(candidates)):
                if mdx_error_code(e,'DOWNLOAD') in ('YT-ACCESS-401','YT-ACCESS-403','YT-RATE-429','YT-STORAGE-102'): raise
                raise mdx_Error('녹화 또는 파일 검증에 실패했어요. 불완전 파일은 보존해요.\n\n오류 코드: YT-LIVE-202') from e
    raise mdx_Error('녹화를 시작하지 못했어요.\n\n오류 코드: YT-LIVE-202')


def mdx_validate_options(r):
    mode = r.get('mdx_mode')
    if ('/post/' in r['mdx_url']) != (mode=='community'):
        raise mdx_Error('커뮤니티 사진은 개별 게시물 링크로 실행해 주세요.\n\n오류 코드: YT-INPUT-001')
    if mode=='clip':
        def seconds(v):
            v=re.sub(r'\s+', '', unicodedata.normalize('NFKC',str(v)).replace('∶',':').replace('\u200e','').replace('\u200f',''))
            v=''.join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in v)
            if not re.fullmatch(r'(?:\d{1,5}:){0,2}\d{1,6}(?:\.\d{1,3})?',v): raise ValueError()
            p=list(map(float,v.split(':')))
            if len(p)>1 and any(x>=60 for x in p[1:]): raise ValueError()
            return sum(n*60**i for i,n in enumerate(reversed(p)))
        try:
            a,b=seconds(r.get('mdx_start','')),seconds(r.get('mdx_end',''))
            if not 0<=a<b<=864000: raise ValueError()
        except (TypeError,ValueError):
            raise mdx_Error('시작·종료 시간을 확인해 주세요. 예: 00:01:30\n\n오류 코드: YT-INPUT-001')
        r.update(mdx_start=a,mdx_end=b)
        if r.get('mdx_clip_policy') not in ('copy','exact'): raise mdx_Error('구간 추출 방식을 확인해 주세요.\n\n오류 코드: YT-INPUT-001')
    elif mode=='subtitle':
        lang=str(r.get('mdx_sub_lang','ko')).strip()
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,35}',lang): raise mdx_Error('자막 언어 코드를 확인해 주세요.\n\n오류 코드: YT-INPUT-001')
        r['mdx_sub_lang']=lang
        if r.get('mdx_sub_format') not in ('vtt','srt','txt') or r.get('mdx_sub_source') not in ('manual','auto','prefer_manual','choose'):
            raise mdx_Error('자막 옵션을 확인해 주세요.\n\n오류 코드: YT-INPUT-001')
    elif mode=='live':
        try:
            n=int(r.get('mdx_live_minutes',''))
            if not 1<=n<=60: raise ValueError()
        except (ValueError,TypeError): raise mdx_Error('녹화 시간은 1~60분으로 입력해 주세요.\n\n오류 코드: YT-INPUT-001')
        r['mdx_live_minutes']=n
    elif mode=='community':
        sel=str(r.get('mdx_photo_selection') or 'choose').strip()
        if not re.fullmatch(r'all|choose|[1-9][0-9]*(?:\s*,\s*[1-9][0-9]*)*',sel) or len(sel)>100:
            raise mdx_Error('사진 번호를 쉼표로 구분해 주세요.\n\n오류 코드: YT-INPUT-001')
        r['mdx_photo_selection']='choose'


def mdx_timing_sample(path):
    # bounded first 12 seconds, never claim full-file frame validation
    try:
        cmd=['ffprobe','-v','error','-select_streams','v:0','-read_intervals','%+12','-show_entries','packet=pts_time,dts_time','-of','json',str(path)]
        out=subprocess.run(cmd,capture_output=True,text=True,timeout=25)
        if out.returncode: return {'state':'unavailable'}
        packets=json.loads(out.stdout).get('packets',[])
        pts=sorted(float(x['pts_time']) for x in packets if x.get('pts_time') not in (None,'N/A'))
        dts=[float(x['dts_time']) for x in packets if x.get('dts_time') not in (None,'N/A')]
        diffs=[b-a for a,b in zip(pts,pts[1:])]
        return {'state':'sampled','packets':len(packets),'pts_duplicates':sum(x<=0 for x in diffs),'dts_reversals':sum(b<a for a,b in zip(dts,dts[1:])),'max_pts_gap':round(max(diffs,default=0),6)}
    except Exception: return {'state':'unavailable'}


def mdx_remote_headers(info,f,as_dict=False):
    allowed={'user-agent','accept','accept-language','referer','origin'}
    h={k:v for k,v in {**(info.get('http_headers') or {}),**(f.get('http_headers') or {})}.items() if isinstance(k,str) and k.lower() in allowed and isinstance(v,str) and '\r' not in v and '\n' not in v}
    return h if as_dict else (['-headers',''.join(f'{k}: {v}\r\n' for k,v in h.items())] if h else [])


def mdx_media_host(url):
    try:
        u=urllib.parse.urlsplit(url)
        return u.scheme=='https' and (u.hostname=='googlevideo.com' or (u.hostname or '').endswith('.googlevideo.com')) and not u.username and not u.password and u.port in (None,443)
    except (ValueError,TypeError): return False


def mdx_selection_script(job_id,operation):
    if operation not in ('--community-save','--subtitle-choice'): raise ValueError('operation')
    if not re.fullmatch(r'[0-9a-f]{32}',job_id): raise ValueError('job')
    (mdx_jobs/job_id/'mdx_select.sh').write_text('#!/bin/sh\n'+
        f'python3 -u mdx_youtube_engine.txt {operation} {job_id} "$1"\n'+
        'rc=$?\n'+f'if [ -s mdx_youtube/mdx_return_{job_id}.sh ]; then\n'+
        f'  sh mdx_youtube/mdx_return_{job_id}.sh && rm -f mdx_youtube/mdx_return_{job_id}.sh\n'+
        'else\n  echo "YT-CALLBACK-901: 선택 결과를 확인하지 못했어요."\nfi\n',encoding='utf-8')


def mdx_sub_groups(info):
    manual={}; auto={}
    for kind,entries in (('manual',info.get('subtitles') or {}),('auto',info.get('automatic_captions') or {})):
        for k,tracks in entries.items():
            if k=='live_chat' or not re.fullmatch(r'[A-Za-z0-9_-]{1,35}',k) or not isinstance(tracks,list): continue
            for t in tracks:
                if not isinstance(t,dict) or t.get('ext') not in ('vtt','srt','ttml','dfxp','json3') or not (t.get('url') or t.get('data')): continue
                q=urllib.parse.parse_qs(urllib.parse.urlsplit(t.get('url') or '').query)
                # Release policy: exclude all nonempty translation target parameters.
                # Original ASR tracks are provided without tlang. Do not trust labels alone.
                if any(v.strip() for v in q.get('tlang', [])): continue
                target=manual if kind=='manual' else auto
                target.setdefault(k,[]).append(t)
    return manual,auto


def mdx_subtitle_labels(info):
    groups={}; common={'ko':'한국어','en':'영어','ja':'일본어','zh':'중국어','zh-Hans':'중국어 간체','zh-Hant':'중국어 번체','zh-CN':'중국어 간체','zh-TW':'중국어 번체'}
    for source,entries,label in zip(('manual','auto'),mdx_sub_groups(info),('제작자 등록 자막','자동 생성 자막')):
        options={}
        for k,tracks in sorted(entries.items()):
            if k+'-orig' in entries: continue
            base=k.removesuffix('-orig'); title=common.get(base) or str(tracks[0].get('name') or base).replace('\n',' ').replace('\r',' ')[:80]
            key=title
            if key in options: key+=' ('+base+')'
            if key in options: key+=' ['+k+']'
            options[key]={'mdx_sub_source':source,'mdx_sub_lang':k}
        if options: groups[label]=options
    return groups


def mdx_subtitle_options(groups,stage='root'):
    if stage=='root':
        if len(groups)>1: return {label:{'nav':label} for label in groups}
        stage=next(iter(groups))
    return groups[stage]


def mdx_subtitle_menu(info,r,m):
    groups=mdx_subtitle_labels(info)
    if not groups: raise mdx_Error('제공되는 영상 자막을 찾지 못했어요.\n\n오류 코드: YT-SUB-201')
    options=mdx_subtitle_options(groups)
    m.update(mdx_status='subtitle_select',mdx_subtitle_options=list(options),mdx_subtitle_choices=options,mdx_subtitle_groups=groups,mdx_storage_contract=1)
    mdx_selection_script(mdx_job.name,'--subtitle-choice')


def mdx_subtitle_request(job_id,encoded):
    folder=mdx_jobs/job_id
    if folder.is_symlink() or not folder.is_dir(): raise ValueError('job folder')
    owner=uuid.uuid4().hex
    if mdx_legacy_lock_blocking(): raise mdx_Error('다른 작업이 실행 중이에요.\n\n오류 코드: YT-ENV-103')
    mdx_acquire_lock(owner)
    try:
        path=folder/'mdx_result.json'; m=json.loads(path.read_text(encoding='utf-8'))
        if m.get('mdx_job_id')!=job_id or m.get('mdx_status')!='subtitle_select' or m.get('mdx_engine_build')!=MDX_BUILD or m.get('mdx_schema')!=1: raise ValueError('subtitle selection state')
        choice=base64.b64decode(encoded,validate=True).decode('utf-8').strip()
        selected=m['mdx_subtitle_choices'][choice]
        while 'nav' in selected:
            opts=mdx_subtitle_options(m['mdx_subtitle_groups'],selected['nav'])
            if len(opts)==1: selected=next(iter(opts.values())); continue
            m.update(mdx_subtitle_choices=opts,mdx_subtitle_options=list(opts))
            mdx_write(path,m); mdx_callback(job_id); return None
        r=dict(m['mdx_request']); r.update(selected)
        if r.get('mdx_mode')!='subtitle': raise ValueError('mode')
        if r.get('mdx_sub_source') not in ('manual','auto'): raise ValueError('subtitle source')
        return base64.b64encode(json.dumps(r,ensure_ascii=False).encode()).decode('ascii')
    finally: mdx_release_lock(owner)


class mdx_RangeGateway:
    """A per-job loopback range relay with a measured upstream byte ceiling.
    Does not expose media URLs to FFmpeg or accept arbitrary upstream destinations.
    """
    def __init__(self,formats,info,length,total):
        import threading
        from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
        self.lock=threading.Lock(); self.entries=[]; self.server=None; self.thread=None
        self.failure=None
        class Redirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,req,fp,code,msg,h,newurl):
                if not mdx_media_host(newurl): raise ValueError('redirect host')
                return super().redirect_request(req,fp,code,msg,h,newurl)
        self.opener=urllib.request.build_opener(Redirect())
        for f in formats:
            url=f['url']; headers=mdx_remote_headers(info,f,True)
            if not mdx_media_host(url): raise mdx_Error('지원하지 않는 소스 호스트예요.\n\n오류 코드: YT-CLIP-201')
            with self.opener.open(urllib.request.Request(url,headers={**headers,'Range':'bytes=0-0','Accept-Encoding':'identity'}),timeout=20) as response:
                cr=re.fullmatch(r'bytes 0-0/(\d+)',response.headers.get('Content-Range',''))
                if response.status!=206 or not cr or not mdx_media_host(response.geturl()): raise mdx_Error('서버가 범위 수신을 지원하지 않아요.\n\n오류 코드: YT-CLIP-201')
                size=int(cr.group(1)); initial=len(response.read(1))
                if size<=0 or initial!=1: raise ValueError('range response')
            # For a short clip, even aggregate repeated reads may not consume a complete source.
            # The allowance includes container indexes and a generous GOP / bitrate margin.
            cap=max(4*1048576,int(size*min(1.0,(length+30)/max(total,1))*3))
            cap=min(size-1,cap) if length<total*.5 and size>1 else max(size*2,cap)
            self.entries.append({'url':url,'headers':headers,'size':size,'cap':cap,'received':initial,'requests':1})
        gateway=self
        class Handler(BaseHTTPRequestHandler):
            protocol_version='HTTP/1.1'
            def setup(self):
                super().setup()
                import socket
                self.connection.setsockopt(socket.SOL_SOCKET,socket.SO_SNDBUF,16384)
                self.connection.settimeout(20)
            def log_message(self,*args): pass
            def do_HEAD(self): self.serve(False)
            def do_GET(self): self.serve(True)
            def serve(self,body):
                try:
                    if not re.fullmatch(r'/[0-9]+',self.path): self.send_error(404); return
                    i=int(self.path[1:]); e=gateway.entries[i]; size=e['size']; header=self.headers.get('Range')
                    match=re.fullmatch(r'bytes=(\d+)-(\d*)',header or '')
                    if header and not match: self.send_error(416); return
                    start=int(match.group(1)) if match else 0; end=min(size-1,int(match.group(2))) if match and match.group(2) else size-1
                    if not 0<=start<=end<size: self.send_error(416); return
                    if not body:
                        self.send_response(206 if header else 200); self.send_header('Content-Length',str(end-start+1)); self.send_header('Accept-Ranges','bytes'); self.send_header('Connection','close')
                        if header: self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
                        self.end_headers(); self.close_connection=True; return
                    with gateway.lock:
                        if e['received']>=e['cap']: raise ValueError('range budget')
                        e['requests']+=1
                    req=urllib.request.Request(e['url'],headers={**e['headers'],'Range':f'bytes={start}-{end}','Accept-Encoding':'identity'})
                    with gateway.opener.open(req,timeout=20) as response:
                        if response.status!=206 or response.headers.get('Content-Range')!=f'bytes {start}-{end}/{size}' or not mdx_media_host(response.geturl()): raise ValueError('range response')
                        self.send_response(206 if header else 200); self.send_header('Content-Length',str(end-start+1)); self.send_header('Accept-Ranges','bytes'); self.send_header('Connection','close')
                        if header: self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
                        self.end_headers(); self.close_connection=True
                        remain=end-start+1
                        while remain:
                            with gateway.lock:
                                allowance=min(remain,16384,e['cap']-e['received'])
                                if allowance<=0: raise ValueError('range budget')
                                # Reserve before network read to bound aggregate concurrent reads.
                                e['received']+=allowance
                            data=response.read(allowance)
                            with gateway.lock: e['received']-=allowance-len(data)
                            if not data: raise ValueError('truncated range')
                            remain-=len(data); self.wfile.write(data)
                except (BrokenPipeError,ConnectionResetError): pass # FFmpeg may seek by closing a range.
                except Exception as exc:
                    with gateway.lock: gateway.failure=str(exc) if str(exc) in ('range budget','range response','truncated range') else type(exc).__name__
                    self.close_connection=True
        self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler); self.server.daemon_threads=False
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True); self.thread.start()
    def urls(self): return [f'http://127.0.0.1:{self.server.server_port}/{i}' for i in range(len(self.entries))]
    def stats(self):
        with self.lock: return [{'source_bytes':x['size'],'received_bytes':x['received'],'byte_ceiling':x['cap'],'requests':x['requests']} for x in self.entries]
    def close(self):
        if self.server: self.server.shutdown(); self.server.server_close(); self.thread.join(timeout=3)


def mdx_hls_get(url,info,f,max_bytes):
    if not mdx_media_host(url): raise ValueError('hls_host')
    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,req,fp,code,msg,h,newurl):
            if not mdx_media_host(newurl): raise ValueError('hls_redirect_host')
            return super().redirect_request(req,fp,code,msg,h,newurl)
    opener=urllib.request.build_opener(Redirect())
    with opener.open(urllib.request.Request(url,headers={**mdx_remote_headers(info,f,True),'Accept-Encoding':'identity'}),timeout=25) as response:
        if not mdx_media_host(response.geturl()): raise ValueError('hls_host')
        data=response.read(max_bytes+1); final=response.geturl()
    if len(data)>max_bytes: raise ValueError('hls_byte_limit')
    return data,final


def mdx_hls_playlist(text,base):
    # Conservative complete media playlist support: clear, separate segments, optional fMP4 initialization.
    lines=[x.strip() for x in text.splitlines() if x.strip()]
    if not lines or lines[0]!='#EXTM3U': raise ValueError('hls_header')
    rows=[]; cursor=0.; duration=None; init=None; endlist=False; version=3
    def uri(raw):
        u=urllib.parse.urljoin(base,raw)
        if not mdx_media_host(u): raise ValueError('hls_segment_host')
        return u
    for line in lines[1:]:
        if line.startswith(('#EXT-X-STREAM-INF','#EXT-X-I-FRAME-STREAM-INF','#EXT-X-BYTERANGE','#EXT-X-DISCONTINUITY','#EXT-X-GAP','#EXT-X-PART','#EXT-X-SKIP','#EXT-X-SESSION-KEY')): raise ValueError('hls_unsupported_tag')
        if line.startswith('#EXT-X-KEY:') and line!='#EXT-X-KEY:METHOD=NONE': raise ValueError('hls_encrypted')
        if line.startswith('#EXT-X-VERSION:'): version=int(line.split(':',1)[1])
        if line.startswith('#EXT-X-MAP:'):
            if 'BYTERANGE=' in line: raise ValueError('hls_map_byterange')
            m=re.search(r'URI="([^"]+)"',line)
            if not m: raise ValueError('hls_map')
            init=uri(m.group(1))
        elif line.startswith('#EXTINF:'):
            duration=float(line.split(':',1)[1].split(',',1)[0]);
            if not math.isfinite(duration) or not 0<duration<=600: raise ValueError('hls_duration')
        elif line=='#EXT-X-ENDLIST': endlist=True
        elif not line.startswith('#'):
            if duration is None: raise ValueError('hls_segment_duration')
            rows.append((cursor,cursor+duration,uri(line),init)); cursor+=duration; duration=None
    if not rows: raise ValueError('hls_empty')
    return rows,cursor,endlist,version


def mdx_hls_clip_plan(rows,total,start,end,exact):
    chosen=[x for x in rows if x[1]>start and x[0]<end]
    if not chosen or end>total+.1: raise ValueError('hls_bounds')
    if len(chosen)==len(rows) and (end-start)<total*.95: raise ValueError('hls_would_fetch_all')
    return chosen


def mdx_hls_local_clip(info,when,name,r,limit,min_rank=(0,0)):
    global mdx_diagnostic
    start,end=r['mdx_start'],r['mdx_end']; length=end-start; exact=r['mdx_clip_policy']=='exact'
    candidates,counts,details=mdx_live_candidates(info,limit,diagnostics=True,clip=True)
    candidates=[x for x in candidates if mdx_clip_rank(x[0])>=min_rank]
    diag={'transport':'hls_segments','clip_start':start,'clip_end':end,'protocols':counts,'filters':details,'attempts':[],'streams':[]}
    def record():
        global mdx_diagnostic
        mdx_diagnostic=json.dumps(diag,separators=(',',':')); (mdx_job/'mdx_clip_quality.json').write_text(mdx_diagnostic,encoding='utf-8')
    record()
    if not candidates: raise mdx_Error('HLS 부분 수신 후보가 없어요.\n\n오류 코드: YT-CLIP-201')
    for index,(v,a,_) in enumerate(candidates[:3]):
        attempt={'video':str(v.get('format_id','')),'audio':str((a or {}).get('format_id','')),'phase':'playlist'}; diag['attempts'].append(attempt); record()
        folder=mdx_job/f'mdx_hls_clip_{index}'; folder.mkdir(exist_ok=True)
        try:
            pair=[v]+([a] if a else []); plans=[]
            for f in pair:
                raw,url=mdx_hls_get(f['url'],info,f,8*1024*1024); rows,total,ended,version=mdx_hls_playlist(raw.decode('utf-8-sig'),url)
                if not ended or abs(total-float(info.get('duration') or 0))>max(2,total*.02): raise ValueError('hls_not_complete_vod')
                chosen=mdx_hls_clip_plan(rows,total,start,end,exact); plans.append((f,rows,chosen,version))
            vc=str(v.get('vcodec') or ''); ac=str((a or v).get('acodec') or '')
            copyv=not exact and vc.startswith(('avc1','avc3','h264','hev1','hvc1','hevc'))
            copya=not exact and ac.startswith(('mp4a','aac'))
            if (not copyv or not copya) and not mdx_allow_transcode: raise mdx_Error('구간 호환 변환 동의가 필요해요.\n\n오류 코드: YT-MEDIA-703')
            if not copyv and v.get('dynamic_range') not in (None,'SDR'): raise mdx_Error('HDR 재인코딩 미지원.\n\n오류 코드: YT-MEDIA-703')
            if not exact and a and abs(plans[0][2][0][0]-plans[1][2][0][0])>.12: raise ValueError('hls_unaligned_copy')
            args=[]; attempt['phase']='segments'; record(); diag['streams']=[]
            for j,(f,rows,chosen,version) in enumerate(plans):
                sub=folder/str(j); sub.mkdir(exist_ok=True); init_cache={}; received=0
                manifest=['#EXTM3U','#EXT-X-VERSION:'+str(max(version,7)),'#EXT-X-TARGETDURATION:'+str(math.ceil(max(x[1]-x[0] for x in chosen))),'#EXT-X-MEDIA-SEQUENCE:0','#EXT-X-PLAYLIST-TYPE:VOD']; last_init=None
                for k,(a0,b0,u,init) in enumerate(chosen):
                    if init and init!=last_init:
                        if init not in init_cache:
                            data,_=mdx_hls_get(init,info,f,16*1024*1024); dest=f'init_{len(init_cache)}.mp4'; (sub/dest).write_bytes(data); received+=len(data); init_cache[init]=dest
                        manifest.append('#EXT-X-MAP:URI="'+init_cache[init]+'"'); last_init=init
                    data,_=mdx_hls_get(u,info,f,128*1024*1024); received+=len(data)
                    dest=f'seg_{k:06d}.'+('m4s' if init else 'ts'); (sub/dest).write_bytes(data)
                    manifest.extend([f'#EXTINF:{b0-a0:.6f},',dest]); mdx_space_check(mdx_root,32*1048576,'clip_segments',hard=True)
                manifest.append('#EXT-X-ENDLIST'); path=sub/'clip.m3u8'; path.write_text('\n'.join(manifest)+'\n')
                diag['streams'].append({'received_bytes':received,'selected_segments':len(chosen),'total_segments':len(rows),'segment_start':chosen[0][0]}); record()
                args+=['-protocol_whitelist','file','-allowed_extensions','ALL']
                if exact: args+=['-ss',str(max(0,start-chosen[0][0]))]
                args+=['-i',str(path)]
            out=mdx_job/(name+f'_hls_clip_{index}.mp4'); attempt['phase']='ffmpeg'; record()
            args+=['-t',str(length),'-map','0:v:0','-map','1:a:0' if a else '0:a:0']
            if copyv: args+=['-c:v','copy']+(['-tag:v','hvc1'] if vc.startswith(('hev1','hvc1','hevc')) else [])
            else: args+=mdx_clip_encode_args(v)
            args+=['-c:a','copy'] if copya else ['-c:a','aac','-b:a','256k']
            args+=['-avoid_negative_ts','make_zero']+mdx_metadata(info,when)+[str(out)]
            mdx_ffmpeg(args,length,'HLS 구간 부분 다운로드',mdx_wall_limit=max(120,length*(20 if not copyv else 5)+90))
            attempt['phase']='verify'; probe=mdx_probe(out); video=next((x for x in probe['streams'] if x.get('codec_type')=='video'),{}); audio=next((x for x in probe['streams'] if x.get('codec_type')=='audio'),{}); actual=float(probe['format']['duration'])
            if video.get('codec_name') not in ('h264','hevc') or audio.get('codec_name')!='aac' or abs(actual-length)>(max(.35,length*.01) if exact else max(5,length*.1)): raise ValueError('hls_output_verification')
            if v.get('width') and video.get('width')!=v['width'] or v.get('height') and video.get('height')!=v['height']: raise ValueError('hls_resolution')
            mdx_add_file(out,'photo',when,probe); attempt['phase']='complete'; record()
            mdx_warnings.append('HLS 부분 수신 · '+('정확한 시간' if exact else '세그먼트 경계 기준 · 시작점 오차 가능'))
            if not copyv or not copya: mdx_warnings.append('사용자 동의에 따라 구간 호환 변환을 적용했어요.')
            shutil.rmtree(folder); return
        except Exception as e:
            code=mdx_error_code(e,'DOWNLOAD'); attempt.update(error=code,error_class=type(e).__name__,reason=str(e) if isinstance(e,ValueError) and re.fullmatch(r'hls_[a-z_]+',str(e)) else '',ffmpeg=globals().get('mdx_ffmpeg_failure')); record()
            if code in ('YT-ACCESS-401','YT-ACCESS-403','YT-RATE-429','YT-STORAGE-102','YT-MEDIA-703'): raise
            # No alternative after segment transfers: avoid repeated large downloads.
            if attempt['phase']!='playlist': break
    raise mdx_Error('HLS 구간 수신 또는 검증 실패. 전체 영상으로 대체하지 않았어요.\n\n오류 코드: YT-CLIP-202')


def mdx_clip_rank(f):
    w,h=int(f.get('width') or 0),int(f.get('height') or 0)
    return (min(w,h) if w and h else 0,float(f.get('fps') or 0))


def mdx_clip_range_formats(info,limit):
    # A route may offer a lower resolution than another route. Filter only
    # media we can actually save, preserving the user's conversion consent.
    out=[]
    for f in info.get('formats') or []:
        if f.get('protocol')!='https' or f.get('has_drm') or not mdx_media_host(f.get('url')): continue
        v,a=str(f.get('vcodec') or ''),str(f.get('acodec') or '')
        if v not in ('none','') and (not mdx_clip_rank(f)[0] or (limit and mdx_clip_rank(f)[0]>limit)): continue
        if v not in ('none','') and not v.startswith(('avc1','avc3','h264','hev1','hvc1','hevc')):
            if not mdx_allow_transcode or not v.startswith(('vp9','vp09','av01','av1','vp8')) or f.get('dynamic_range') not in (None,'SDR'): continue
        if a not in ('none','') and not a.startswith(('mp4a','aac')) and not (mdx_allow_transcode and a.startswith(('opus','vorbis'))): continue
        out.append(f)
    return out


def mdx_clip_routes(info,limit):
    candidates,_,_=mdx_live_candidates(info,limit,diagnostics=True,clip=True)
    hls=max((mdx_clip_rank(x[0]) for x in candidates),default=(0,0))
    formats=mdx_clip_range_formats(info,limit)
    has_audio=any(f.get('acodec') not in ('none',None,'') for f in formats)
    direct=max((mdx_clip_rank(f) for f in formats if f.get('vcodec') not in ('none',None,'')),default=(0,0)) if has_audio else (0,0)
    best=max(hls,direct)
    return [name for name,rank in sorted([('range',direct),('hls',hls)],key=lambda x:x[1],reverse=True) if rank==best and rank[0]],best


def mdx_clip_encode_args(v):
    # Preserve dimensions and frame timing, use sufficient bitrate at 4K.
    w,h=mdx_clip_rank(v)[0],max(int(v.get('width') or 0),int(v.get('height') or 0))
    fps=float(v.get('fps') or 30)
    rate=int(max(3000000,min(200000000,w*h*fps*.18),float(v.get('vbr') or v.get('tbr') or 0)*1000))
    return ['-c:v','libx264','-preset','veryfast','-profile:v','high','-b:v',str(min(rate,200000000)),'-pix_fmt','yuv420p','-fps_mode:v','passthrough']


def mdx_remote_clip(info,when,name,r,limit):
    global mdx_diagnostic
    total=float(info.get('duration') or 0)
    if total<=0 or r['mdx_end']>total+.05: raise mdx_Error('전체 영상 길이와 구간을 확인해 주세요.\n\n오류 코드: YT-INPUT-001')
    routes,rank=mdx_clip_routes(info,limit)
    mdx_diagnostic=json.dumps({'transport':'preflight','routes':routes,'target_height':rank[0],'target_fps':rank[1],'clip_start':r['mdx_start'],'clip_end':r['mdx_end']})
    if limit and rank[0] and rank[0]<limit:
        mdx_warnings.append(f'{limit}p 이하의 부분 수신 가능 최고 해상도는 {rank[0]}p예요.')
    for route in routes:
        if route=='range':
            try: return mdx_range_clip(info,when,name,r,limit)
            except Exception as e:
                if mdx_error_code(e,'DOWNLOAD')!='YT-CLIP-201' or (mdx_job/'mdx_clip_quality.json').exists() or 'hls' not in routes: raise
        else: return mdx_hls_local_clip(info,when,name,r,limit,rank)
    raise mdx_Error('지원되는 부분 수신 후보가 없어요. 전체 영상은 다운로드하지 않았어요. 호환 변환 설정을 확인해 주세요.\n\n오류 코드: YT-CLIP-201')


def mdx_range_clip(info,when,name,r,limit):
    global mdx_diagnostic
    start,end=r['mdx_start'],r['mdx_end']; length=end-start; total=float(info.get('duration') or 0)
    if total<=0 or end>total+.05: raise mdx_Error('전체 영상 길이와 구간을 확인해 주세요.\n\n오류 코드: YT-INPUT-001')
    formats=mdx_clip_range_formats(info,limit)
    if not formats: raise mdx_Error('HTTPS 범위 수신 후보가 없어요. 전체 영상은 다운로드하지 않았어요.\n\n오류 코드: YT-CLIP-201')
    try: selected=list(mdx_selector('video',limit,partial=True)({'formats':formats}))
    except mdx_Error as e:
        if mdx_error_code(e,'DOWNLOAD') not in ('YT-SCAN-201','YT-DOWNLOAD-601'): raise
        raise mdx_Error('HTTPS 구간 후보 조합을 확인하지 못했어요. YT-CLIP-201') from e
    v=mdx_selected['mdx_video']; a=mdx_selected['mdx_audio']; pair=[v] if v['format_id']==a['format_id'] else [v,a]
    vc=str(v.get('vcodec') or ''); ac=str(a.get('acodec') or '')
    exact=r['mdx_clip_policy']=='exact'; copyv=not exact and vc.startswith(('avc1','avc3','h264','hev1','hvc1','hevc')); copya=not exact and ac.startswith(('mp4a','aac'))
    if (not copyv or not copya) and not mdx_allow_transcode: raise mdx_Error('선택한 구간의 호환 변환 동의가 필요해요.\n\n오류 코드: YT-MEDIA-703')
    if not copyv and v.get('dynamic_range') not in (None,'SDR'): raise mdx_Error('HDR 구간의 재인코딩은 지원하지 않아요.\n\n오류 코드: YT-MEDIA-703')
    mdx_line(f'02  /  구간 부분 수신\n\n{mdx_clock(start)} ~ {mdx_clock(end)} · {length:.2f}초')
    mdx_diagnostic=json.dumps({'clip_start':start,'clip_end':end,'policy':r['mdx_clip_policy'],'transport':'range_only','phase':'preflight'})
    gateway=None; out=mdx_job/(name+'_clip.mp4')
    try:
        gateway=mdx_RangeGateway(pair,info,length,total)
        args=[]
        for url in gateway.urls(): args+=['-rw_timeout','20000000','-protocol_whitelist','http,tcp','-seekable','1','-ss',str(start),'-i',url]
        args+=['-t',str(length),'-map','0:v:0','-map',('0:a:0' if len(pair)==1 else '1:a:0')]
        if copyv:
            args+=['-c:v','copy']
            if vc.startswith(('hev1','hvc1','hevc')): args+=['-tag:v','hvc1']
        else:
            args+=mdx_clip_encode_args(v)
        args+=['-c:a','copy'] if copya else ['-c:a','aac','-b:a','256k']
        args+=['-avoid_negative_ts','make_zero']+mdx_metadata(info,when)+[str(out)]
        mdx_space_check(mdx_root,max(32*1048576,int(sum(x.get('tbr') or 0 for x in pair)*1000*length/8)), 'clip_estimate')
        mdx_ffmpeg(args,length,'구간 부분 다운로드',mdx_wall_limit=max(120,min(21600,length*(20 if not copyv else 5)+90)))
        if gateway.failure: raise ValueError(gateway.failure)
        probe=mdx_probe(out,'05  /  구간 검증'); streams=probe['streams']; video=next((x for x in streams if x['codec_type']=='video'),{}); audio=next((x for x in streams if x['codec_type']=='audio'),{})
        actual=float(probe['format']['duration']); wantcodec='hevc' if vc.startswith(('hev1','hvc1','hevc')) and copyv else 'h264'
        if video.get('codec_name')!=wantcodec or audio.get('codec_name')!='aac' or any(video.get(k)!=v.get(k) for k in ('width','height')): raise ValueError('stream verification')
        if abs(actual-length)>(max(.35,length*.01) if exact else max(5,length*.1)): raise ValueError('duration verification')
        mdx_warnings.append(f'부분 수신 · 요청 {length:.2f}초 / 결과 {actual:.2f}초'+(' · 키프레임 기준' if not exact else ''))
        if not copyv or not copya: mdx_warnings.append('사용자 동의에 따라 구간 호환 변환을 적용했어요.')
        mdx_add_file(out,'photo',when,probe)
    except Exception as e:
        if isinstance(e,mdx_Error) and mdx_error_code(e,'DOWNLOAD') in ('YT-CLIP-201','YT-ACCESS-403','YT-STORAGE-102','YT-RATE-429'): raise
        if mdx_error_code(e,'DOWNLOAD') in ('YT-ACCESS-401','YT-ACCESS-403','YT-RATE-429','YT-STORAGE-102'): raise
        raise mdx_Error('구간 부분 수신 또는 검증에 실패했어요. 전체 영상으로 대체하지 않았어요.\n\n오류 코드: YT-CLIP-202') from e
    finally:
        if gateway:
            gateway.close(); stats=gateway.stats(); mdx_diagnostic=json.dumps({'clip_start':start,'clip_end':end,'policy':r['mdx_clip_policy'],'transport':'range_only','streams':stats,'relay_error':gateway.failure},separators=(',',':'))
            mdx_log('[mdx_clip] '+mdx_diagnostic)
            (mdx_job/'mdx_clip_quality.json').write_text(mdx_diagnostic,encoding='utf-8')


def mdx_sub_tracks(info,lang,source,fmt):
    manual,auto=mdx_sub_groups(info)
    sources=[('manual',manual),('auto',auto)] if source=='prefer_manual' else [(source,{'manual':manual,'auto':auto}.get(source,{}))]
    lang=lang.lower().replace('_','-')
    preferred=[fmt,'vtt','srt','ttml','dfxp','json3'] if fmt!='txt' else ['json3','vtt','srt','ttml','dfxp']
    rank={x:i for i,x in enumerate(dict.fromkeys(preferred))}
    results=[]
    for kind,entries in sources:
        keys=[]
        for key in entries:
            k=key.lower().replace('_','-')
            if k==lang+'-orig': score=0
            elif k==lang: score=1
            elif k.startswith(lang+'-'): score=2
            else: continue
            keys.append((score,key))
        for _,key in sorted(keys):
            for track in sorted(entries[key],key=lambda x:rank.get(x.get('ext'),99)):
                if track.get('ext') in rank and (isinstance(track.get('url'),str) or isinstance(track.get('data'),str)):
                    results.append((kind,key,track))
    return results


def mdx_sub_timestamp(value):
    parts=value.replace(',','.').split(':')
    return round(sum(float(n)*60**i for i,n in enumerate(reversed(parts)))*1000)


def mdx_sub_cues(text):
    # Timestamps, not empty lines, delimit SRT cues. Some YouTube captions
    # contain empty lines immediately after the timestamp or inside the cue.
    lines=text.replace('\r','').splitlines(); marks=[]
    pat=re.compile(r'^\s*(\d{1,}:\d{2}(?::\d{2})?[.,]\d{3})\s+-->\s+(\d{1,}:\d{2}(?::\d{2})?[.,]\d{3})(?:\s|$)')
    for i,line in enumerate(lines):
        m=pat.match(line)
        if m: marks.append((i,*map(mdx_sub_timestamp,m.groups())))
    cues=[]
    for j,(i,a,b) in enumerate(marks):
        end=marks[j+1][0] if j+1<len(marks) else len(lines)
        chunk=lines[i+1:end]
        # Next numbered SRT cue or VTT identifier follows a blank separator.
        if j+1<len(marks) and len(chunk)>=2 and not chunk[-2].strip() and chunk[-1].strip(): chunk=chunk[:-1]
        # VTT NOTE/STYLE/REGION are metadata, not caption text.
        for k,line in enumerate(chunk):
            if k>0 and not chunk[k-1].strip() and re.match(r'^(NOTE(?:\s|$)|STYLE$|REGION$)',line): chunk=chunk[:k]; break
        content=html.unescape(re.sub(r'<[^>]*>','','\n'.join(chunk))).strip()
        if content and b>a: cues.append((a,b,content))
    return cues


def mdx_sub_clean(cues,rolling=False):
    # For rolling captions remove <=10ms transition cues only if a neighboring cue contains their text.
    kept=[]
    for i,(a,b,t) in enumerate(cues):
        norm=lambda x:' '.join(x.split())
        if rolling and b-a<=10 and any(norm(t) in norm(cues[j][2]) for j in (i-1,i+1) if 0<=j<len(cues)): continue
        if rolling and kept and norm(t)==norm(kept[-1][2]) and a<=kept[-1][1]+10:
            kept[-1]=(kept[-1][0],max(b,kept[-1][1]),kept[-1][2]); continue
        if rolling and kept and a<=kept[-1][1]+25:
            prev=kept[-1][2].splitlines(); lines=t.splitlines()
            n=next((n for n in range(min(len(prev),len(lines)),0,-1) if [norm(x) for x in prev[-n:]]==[norm(x) for x in lines[:n]]),0)
            if n and n<len(lines): t='\n'.join(lines[n:])
        kept.append((a,b,t))
    return kept


def mdx_sub_render(cues,fmt):
    def ts(ms):
        h,ms=divmod(ms,3600000); m,ms=divmod(ms,60000); sec,ms=divmod(ms,1000)
        return f'{h:02}:{m:02}:{sec:02}'+(',' if fmt=='srt' else '.')+f'{ms:03}'
    if fmt=='txt': return '\n'.join(t for _,_,t in cues)+'\n'
    return ('WEBVTT\n\n' if fmt=='vtt' else '')+'\n\n'.join((f'{i}\n' if fmt=='srt' else '')+f'{ts(a)} --> {ts(b)}\n{t}' for i,(a,b,t) in enumerate(cues,1))+'\n'


def mdx_retry_after_seconds(error, now=None):
    from email.utils import parsedate_to_datetime
    response=getattr(error,'response',None)
    headers=getattr(response,'headers',None) or getattr(error,'headers',None)
    if headers is None: return None
    value=headers.get('Retry-After')
    if value is None:
        value=next((v for k,v in headers.items() if str(k).lower()=='retry-after'),None)
    if value is None: return None
    try:
        value=str(value).strip()
        if re.fullmatch(r'[0-9]{1,10}',value): return int(value)
        when=parsedate_to_datetime(value)
        if when.tzinfo is None: return None
        now=now or datetime.datetime.now(datetime.timezone.utc)
        return max(0,math.ceil((when-now).total_seconds()))
    except (ValueError,TypeError,OverflowError): return None


def mdx_subtitle_read(ydl,request,allowed,diag):
    global mdx_retry_events, mdx_diagnostic
    # Respect the server's rate limit; never change hosts or formats on 429.
    for attempt in range(2):
        try:
            with ydl.urlopen(request) as response:
                if not allowed(response.url): raise ValueError('subtitle response host')
                data=response.read(16*1024*1024+1)
            diag['http_attempts']=attempt+1
            mdx_diagnostic=json.dumps(diag,ensure_ascii=True,separators=(',',':'))
            return data
        except Exception as error:
            if mdx_error_code(error,'DOWNLOAD')!='YT-RATE-429': raise
            delay=mdx_retry_after_seconds(error)
            diag.update(http_attempts=attempt+1,http_status=429,retry_after_seconds=delay)
            retry=(attempt==0 and delay is not None and 0<=delay<=15)
            diag['rate_action']='retry_once' if retry else 'stop'
            mdx_diagnostic=json.dumps(diag,ensure_ascii=True,separators=(',',':'))
            if not retry: raise
            mdx_retry_events+=1
            mdx_line(f'02  /  자막 요청 제한\n\n서버가 안내한 대기 시간 후 한 번만 다시 시도해요. ({max(1,delay)}초)')
            time.sleep(max(1,delay))


def mdx_subtitle(ydl,info,when,name,r):
    global mdx_diagnostic
    lang=r['mdx_sub_lang']; fmt=r['mdx_sub_format']; source=r['mdx_sub_source']
    tracks=mdx_sub_tracks(info,lang,source,fmt)
    groups=mdx_sub_groups(info)
    def langs(index): return sorted(groups[index])[:30]
    diag={'subtitle_source':source,'language':lang,'manual_count':len(groups[0]),'auto_count':len(groups[1]),'candidates':len(tracks)}
    mdx_diagnostic=json.dumps(diag,ensure_ascii=True,separators=(',',':'))
    mdx_log('[mdx_subtitle] '+mdx_diagnostic)
    if not tracks: raise mdx_Error('선택한 종류·언어의 자막이 없어요. 제작자 자막: '+(', '.join(langs(0)) or '없음')+' / 자동 자막: '+(', '.join(langs(1)) or '없음')+'\n\n오류 코드: YT-SUB-201')
    hosts={'www.youtube.com','youtube.com','m.youtube.com','video.google.com'}
    def allowed(url):
        p=urllib.parse.urlsplit(url); return p.scheme=='https' and p.hostname in hosts and p.port in (None,443) and not p.username and not p.password
    for kind,key,track in tracks[:12]:
        ext=track['ext']; scratch=mdx_job/('mdx_sub_source.'+ext); converted=mdx_job/'mdx_sub_convert.srt'
        scratch.unlink(missing_ok=True); converted.unlink(missing_ok=True)
        try:
            if isinstance(track.get('data'),str): data=track['data'].encode('utf-8')
            else:
                url=track['url']
                if not allowed(url): continue
                # yt-dlp's public subtitle headers; do not forward credentials.
                headers={k:v for k,v in {**(info.get('http_headers') or {}),**(track.get('http_headers') or {})}.items() if k.lower() in ('user-agent','accept','accept-language','referer','origin') and isinstance(v,str) and '\n' not in v and '\r' not in v}
                if headers:
                    from yt_dlp.networking import Request
                    request=Request(url,headers=headers)
                else: request=url
                data=mdx_subtitle_read(ydl,request,allowed,diag)
            if not data or len(data)>16*1024*1024: raise ValueError('subtitle size')
            raw=data.decode('utf-8-sig')
            if ext=='json3':
                obj=json.loads(raw); cues=[]
                for ev in obj.get('events',[]):
                    if not isinstance(ev,dict): continue
                    a=int(ev.get('tStartMs') or 0); b=a+int(ev.get('dDurationMs') or 0)
                    t=''.join(str(seg.get('utf8','')) for seg in ev.get('segs',[]) if isinstance(seg,dict)).strip()
                    if b>a and t: cues.append((a,b,t))
            elif ext in ('vtt','srt'):
                if ext=='vtt' and not raw.lstrip().startswith('WEBVTT'): raise ValueError('invalid VTT')
                cues=mdx_sub_cues(raw)
            else:
                # Never parse XML with external entities. FFmpeg handles supported TTML/DFXP variants.
                if re.search(r'<!DOCTYPE|<!ENTITY',raw,re.I): raise ValueError('XML entity declaration')
                scratch.write_bytes(data)
                mdx_ffmpeg(['-i',str(scratch),'-c:s','srt',str(converted)],0,'자막 소스 변환')
                cues=mdx_sub_cues(converted.read_text(encoding='utf-8-sig'))
            if not cues: raise ValueError('empty cues')
            safe_key=re.sub(r'[^A-Za-z0-9_-]','_',key)[:35]
            target=mdx_job/(name+'_'+safe_key+'.'+fmt)
            if fmt==ext and (fmt=='vtt' or kind=='manual'): target.write_bytes(data)
            else:
                cleaned=mdx_sub_clean(cues,rolling=kind=='auto')
                if not cleaned: raise ValueError('empty converted cues')
                target.write_text(mdx_sub_render(cleaned,fmt),encoding='utf-8')
            mdx_log('[mdx_subtitle] PASS '+kind+' '+safe_key+' '+ext+' cues='+str(len(cues)))
            if source=='prefer_manual' and kind=='auto': mdx_warnings.append('선택한 언어의 제작자 자막을 확보하지 못해 자동 생성 자막을 저장했어요.')
            mdx_add_file(target,'file',when); return
        except Exception as e:
            mdx_log('[mdx_subtitle] candidate_failed='+kind+'/'+ext+'/'+type(e).__name__)
            if mdx_error_code(e,'DOWNLOAD') in ('YT-ACCESS-401','YT-ACCESS-403','YT-RATE-429','YT-STORAGE-102'): raise
        finally:
            scratch.unlink(missing_ok=True); converted.unlink(missing_ok=True)
    raise mdx_Error('자막 후보를 받았지만 유효한 자막 파일을 확보하지 못했어요.\n\n오류 코드: YT-SUB-202')


def mdx_cut(r,when):
    item=mdx_files[-1]; full=mdx_documents/item['mdx_path']
    start,end=r['mdx_start'],r['mdx_end']; length=end-start
    total=float(item['mdx_media_info']['format']['duration'])
    if end>total+0.05:
        mdx_files.pop()
        raise mdx_Error('종료 시간이 영상 길이를 초과해요.\n\n오류 코드: YT-INPUT-001')
    dest=full.with_name(full.stem+'_clip'+full.suffix)
    exact=r['mdx_clip_policy']=='exact'
    if exact:
        if r.get('mdx_allow_transcode')!=1:
            mdx_files.pop(); raise mdx_Error('정확한 구간 추출은 변환 허용이 필요해요.\n\n오류 코드: YT-MEDIA-703')
        video=next(x for x in item['mdx_media_info']['streams'] if x.get('codec_type')=='video')
        if video.get('color_transfer') in ('smpte2084','arib-std-b67'):
            mdx_files.pop(); raise mdx_Error('HDR은 원본 품질 우선 구간 추출을 사용해 주세요.\n\n오류 코드: YT-MEDIA-703')
        args=['-i',str(full),'-ss',str(start),'-t',str(length),'-map','0:v:0','-map','0:a:0?','-c:v','libx264','-preset','veryfast','-b:v',str(int(video.get('bit_rate') or 12000000)),'-pix_fmt','yuv420p','-fps_mode:v','passthrough','-c:a','aac','-b:a','256k']
    else:
        args=['-ss',str(start),'-i',str(full),'-t',str(length),'-map','0:v:0','-map','0:a:0?','-c','copy','-avoid_negative_ts','make_zero']
    # Do not expose full video as successful clip if processing fails.
    mdx_files.pop()
    srcv=next(x for x in item['mdx_media_info']['streams'] if x.get('codec_type')=='video')
    if not exact and srcv.get('codec_name')=='hevc': args+=['-tag:v','hvc1']
    mdx_ffmpeg(args+['-movflags','+faststart',str(dest)],length,'구간 추출')
    probe=mdx_probe(dest,'05  /  구간 검증')
    actual=float(probe['format']['duration'])
    outv=next((x for x in probe['streams'] if x.get('codec_type')=='video'),{})
    if not outv or any(outv.get(k)!=srcv.get(k) for k in ('width','height')) or (not exact and outv.get('codec_name')!=srcv.get('codec_name')) or not any(x.get('codec_type')=='audio' for x in probe['streams']):
        raise mdx_Error('구간 파일의 영상 또는 음성 검증에 실패했어요.\n\n오류 코드: YT-MEDIA-702')
    if actual<=0: raise mdx_Error('구간 파일이 비어 있어요.\n\n오류 코드: YT-MEDIA-702')
    if exact and abs(actual-length)>max(0.25,length*0.01): raise mdx_Error('구간 길이 검증에 실패했어요.\n\n오류 코드: YT-MEDIA-702')
    if not exact: mdx_warnings.append(f'키프레임 기준 추출 · 요청 {length:.2f}초 / 결과 {actual:.2f}초. 시작점은 다를 수 있어요.')
    mdx_add_file(dest,'photo',when,probe)
    full.unlink(missing_ok=True)


def mdx_public_get(url,hosts,max_bytes):
    def allowed(u):
        p=urllib.parse.urlsplit(u)
        return p.scheme=='https' and p.hostname in hosts and p.port in (None,443) and not p.username and not p.password
    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,req,fp,code,msg,headers,newurl):
            if not allowed(newurl): raise mdx_Error('지원하지 않는 외부 주소예요.')
            return super().redirect_request(req,fp,code,msg,headers,newurl)
    if not allowed(url): raise mdx_Error('지원하지 않는 주소예요.')
    opener=urllib.request.build_opener(Redirect())
    with opener.open(urllib.request.Request(url,headers={'User-Agent':'Mozilla/5.0','Accept-Language':'en-US,en;q=0.8'}),timeout=25) as response:
        data=response.read(max_bytes+1)
    if len(data)>max_bytes: raise mdx_Error('응답 크기가 지원 범위를 초과했어요.')
    return data


def mdx_post_images(data,post_id):
    def walk(v):
        if isinstance(v,dict):
            yield v
            for x in v.values(): yield from walk(x)
        elif isinstance(v,list):
            for x in v: yield from walk(x)
    renderers=[n[k] for n in walk(data) for k in ('backstagePostRenderer','postRenderer') if isinstance(n.get(k),dict) and n[k].get('postId')==post_id]
    if not renderers: return [],''
    post=renderers[0]
    if any(k in n for n in walk(post) for k in ('sponsorOnlyBadge','membersOnlyBadge','membersOnlyRenderer','sponsorshipsOfferRenderer')): return [],''
    images=[]
    for n in walk(post.get('backstageAttachment') or post.get('attachment') or {}):
        image=n.get('backstageImageRenderer')
        if not isinstance(image,dict): continue
        variants=image.get('image',{}).get('thumbnails') or []
        variants=[x for x in variants if isinstance(x,dict) and isinstance(x.get('url'),str) and urllib.parse.urlsplit(x['url']).hostname in ('yt3.ggpht.com','yt3.googleusercontent.com','lh3.googleusercontent.com','i.ytimg.com')]
        if not variants: continue
        images.append(sorted(variants,key=lambda x:(x.get('width') or 0)*(x.get('height') or 0),reverse=True))
    description=''.join(str(x.get('text','')) for x in post.get('contentText',{}).get('runs',[]) if isinstance(x,dict))
    return images,description



def mdx_image_urls(variants):
    seen=set(); rows=[]
    for v in variants[:6]:
        url=v['url']; p=urllib.parse.urlsplit(url)
        if p.scheme!='https' or p.username or p.password or p.port not in (None,443): continue
        # Only change documented-style size suffix on a public Google image host, not query/signed URLs.
        if p.hostname in ('yt3.ggpht.com','yt3.googleusercontent.com','lh3.googleusercontent.com') and not p.fragment and (not p.query or re.fullmatch(r'days_since_epoch=\d{1,8}',p.query)):
            base,sep,suffix=p.path.partition('=')
            if sep and re.fullmatch(r'(?:[swh]\d+)(?:-[A-Za-z0-9_,=]+)*',suffix) and not re.search(r'(?i)(?:token|sig|auth)',suffix):
                for new in ('s0','s0-rj','w0'):
                    original=urllib.parse.urlunsplit(p._replace(path=base+'='+new,query=''))
                    if original not in seen: rows.append((original,True)); seen.add(original)
        if url not in seen: rows.append((url,False)); seen.add(url)
    return rows[:8]


def mdx_community_best(variants,post_id,number):
    hosts={'yt3.ggpht.com','yt3.googleusercontent.com','lh3.googleusercontent.com','i.ytimg.com'}
    best=None; tested=[]
    for j,(url,uncropped) in enumerate(mdx_image_urls(variants)):
        temp=None
        try:
            data=mdx_public_get(url,hosts,64*1024*1024)
            ext='jpg' if data.startswith(b'\xff\xd8\xff') else 'png' if data.startswith(b'\x89PNG\r\n\x1a\n') else None
            if not ext: continue
            temp=mdx_job/f'mdx_image_candidate_{number}_{j}.{ext}'; temp.write_bytes(data)
            probe=mdx_probe(temp,'05  /  사진 후보 검증'); stream=probe['streams'][0]
            w,h=stream.get('width'),stream.get('height')
            if not w or not h: continue
            sha=hashlib.sha256(data).hexdigest(); tested.append({'width':w,'height':h,'bytes':len(data),'sha256':sha,'s0':uncropped})
            # Decode complete image, not just a header, before selecting.
            mdx_run(['ffmpeg','-v','error','-xerror','-i',str(temp),'-f','null','-'])
            # An uncropped candidate wins when aspect differs; same-aspect larger image may be better.
            if best and uncropped != best[4]:
                bv=best[2]['streams'][0]; same=abs(w/h-bv['width']/bv['height']) <= 0.015*max(w/h,bv['width']/bv['height'])
                if same:
                    score=(1,w*h,len(data)); best=((1,bv['width']*bv['height'],best[1].stat().st_size),*best[1:])
                else: score=(int(uncropped),w*h,len(data)); best=((int(best[4]),bv['width']*bv['height'],best[1].stat().st_size),*best[1:])
            else: score=(int(uncropped),w*h,len(data))
            if best is None or score>best[0]:
                if best: best[1].unlink(missing_ok=True)
                best=(score,temp,probe,ext,uncropped); temp=None
        except Exception as e:
            if mdx_error_code(e,'DOWNLOAD') in ('YT-STORAGE-102','YT-ACCESS-401','YT-ACCESS-403','YT-RATE-429'): raise
            mdx_log('[mdx_image] candidate_failed='+type(e).__name__)
        finally:
            if temp: temp.unlink(missing_ok=True)
    if not best: raise mdx_Error('사진 후보 검증에 실패했어요.')
    _,path,probe,ext,uncropped=best
    dest=mdx_job/f'mdx_community_{post_id}_{number:02}.{ext}'; path.replace(dest)
    quality={'uncropped_candidate_selected':uncropped,'original_upload_verified':False,'candidates':tested}
    mdx_log('[mdx_image] '+json.dumps(quality,separators=(',',':')))
    return dest,probe,quality

def mdx_public_post_detail(data,page,post_id):
    # Public, signed-out detail request only. No cookies, account tokens or repeated denied requests.
    def walk(v):
        if isinstance(v,dict):
            yield v
            for x in v.values(): yield from walk(x)
        elif isinstance(v,list):
            for x in v: yield from walk(x)
    posts=[n[k] for n in walk(data) for k in ('backstagePostRenderer','postRenderer') if isinstance(n.get(k),dict) and n[k].get('postId')==post_id]
    if not posts: return None
    post=posts[0]
    if any(k in n for n in walk(post) for k in ('sponsorOnlyBadge','membersOnlyBadge','membersOnlyRenderer','sponsorshipsOfferRenderer')): return None
    channel=post.get('authorEndpoint',{}).get('browseEndpoint',{}).get('browseId','')
    if not re.fullmatch(r'UC[A-Za-z0-9_-]{22}',channel or '') or not re.fullmatch(r'[A-Za-z0-9_-]{16,100}',post_id): return None
    version=re.search(r'"INNERTUBE_CLIENT_VERSION"\s*:\s*"(2\.[0-9.]{6,30})"',page)
    if not version: return None
    def varint(n):
        b=bytearray()
        while n>=128: b.append((n&127)|128); n>>=7
        b.append(n); return bytes(b)
    def field(n,b):
        if isinstance(b,str): b=b.encode('ascii')
        return varint(n*8+2)+varint(len(b))+b
    inner=field(2,channel)+field(3,post_id)+field(11,channel)
    params=base64.urlsafe_b64encode(field(56,inner)).decode('ascii').rstrip('=')
    payload={'context':{'client':{'clientName':'WEB','clientVersion':version[1],'hl':'en'}},'browseId':'FEpost_detail','params':params}
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs): return None
    opener=urllib.request.build_opener(NoRedirect())
    req=urllib.request.Request('https://www.youtube.com/youtubei/v1/browse?prettyPrint=false',data=json.dumps(payload).encode(),headers={'Content-Type':'application/json','User-Agent':'Mozilla/5.0','Origin':'https://www.youtube.com','Referer':'https://www.youtube.com/post/'+post_id,'X-YouTube-Client-Name':'1','X-YouTube-Client-Version':version[1]},method='POST')
    with opener.open(req,timeout=15) as res: raw=res.read(4*1024*1024+1)
    if len(raw)>4*1024*1024: return None
    detail=json.loads(raw); mf=detail.get('microformat',{}).get('microformatDataRenderer',{})
    if not isinstance(mf,dict): return None
    canonical=urllib.parse.urlsplit(mf.get('urlCanonical') or '')
    if canonical.scheme!='https' or canonical.hostname not in ('www.youtube.com','youtube.com') or canonical.path.rstrip('/')!='/post/'+post_id: return None
    if any(k in n for n in walk(detail.get('contents',{})) for k in ('sponsorOnlyBadge','membersOnlyBadge','membersOnlyRenderer','sponsorshipsOfferRenderer')): return None
    return mf


def mdx_community_date(data,page,post_id,policy):
    global mdx_date_source
    if policy=='download': mdx_date_source='download'; return mdx_now
    def walk(v):
        if isinstance(v,dict):
            yield v
            for x in v.values(): yield from walk(x)
        elif isinstance(v,list):
            for x in v: yield from walk(x)
    def parse(v):
        if not isinstance(v,str): return None
        try:
            if re.fullmatch(r'\d{4}-\d{2}-\d{2}',v):
                d=datetime.datetime.strptime(v,'%Y-%m-%d').replace(hour=12).astimezone(); source='original_date'
            elif re.fullmatch(r'\d{4}-\d{2}-\d{2}T[^ ]+(?:Z|[+-]\d{2}:\d{2})',v):
                d=datetime.datetime.fromisoformat(v.replace('Z','+00:00')).astimezone(); source='original_timestamp'
            else: return None
            if 2005<=d.year and d.timestamp()<=time.time()+86400: return d,source
        except (ValueError,OverflowError): pass
        return None
    posts=[n[k] for n in walk(data) for k in ('backstagePostRenderer','postRenderer') if isinstance(n.get(k),dict) and n[k].get('postId')==post_id]
    # Only the matching post or a page-level microformat that identifies the same post.
    candidates=[]
    for post in posts:
        candidates.extend(post.get(k) for k in ('publishDate','publishedAt','datePublished','publishTime'))
    for node in walk(data.get('microformat',{})):
        urls=[node.get(k) for k in ('urlCanonical','canonicalUrl','url')]
        if any(isinstance(u,str) and urllib.parse.urlsplit(u).path.rstrip('/')=='/post/'+post_id and urllib.parse.urlsplit(u).hostname in ('www.youtube.com','youtube.com') for u in urls):
            candidates.extend(node.get(k) for k in ('publishDate','datePublished','publishTime'))
    from html.parser import HTMLParser
    class Meta(HTMLParser):
        def __init__(self): super().__init__(); self.canonical=[]; self.dates=[]; self.ld=[]; self.in_ld=False
        def handle_starttag(self,tag,attrs):
            a=dict(attrs)
            if tag=='link' and a.get('rel')=='canonical': self.canonical.append(a.get('href',''))
            if tag=='meta' and (a.get('property') or a.get('itemprop') or a.get('name')) in ('article:published_time','datePublished','publishDate'): self.dates.append(a.get('content'))
            if tag=='script' and a.get('type')=='application/ld+json': self.in_ld=True
        def handle_endtag(self,tag):
            if tag=='script': self.in_ld=False
        def handle_data(self,d):
            if self.in_ld: self.ld.append(d)
    meta=Meta(); meta.feed(page)
    def same(u):
        if not isinstance(u,str): return False
        p=urllib.parse.urlsplit(u); return p.hostname in ('www.youtube.com','youtube.com') and p.path.rstrip('/')=='/post/'+post_id
    if posts and any(same(u) for u in meta.canonical): candidates.extend(meta.dates)
    for raw in meta.ld:
        try:
            for n in walk(json.loads(raw)):
                if any(same(n.get(k)) for k in ('url','@id','mainEntityOfPage')): candidates.append(n.get('datePublished'))
        except (ValueError,TypeError): pass
    valid=[x for v in candidates if (x:=parse(v))]
    if not valid or not any(src=='original_timestamp' for _,src in valid):
        try:
            mf=mdx_public_post_detail(data,page,post_id)
            if mf:
                forum=mf.get('postDetails',{}).get('discussionForumPosting',{})
                extra=[mf.get('publishDate'),forum.get('datePublished')]
                valid.extend(x for v in extra if (x:=parse(v)))
                mdx_log('[mdx_post_date] public_detail_checked')
        except Exception as exc:
            mdx_log('[mdx_post_date] public_detail_unavailable='+type(exc).__name__)
    # Prefer precise timestamps but do not silently pick conflicting dates.
    precise=[d.timestamp() for d,src in valid if src=='original_timestamp']
    if valid and len({d.date() for d,_ in valid})==1 and (not precise or max(precise)-min(precise)<1):
        d,mdx_date_source=next((x for x in valid if x[1]=='original_timestamp'),valid[0])
        if mdx_date_source=='original_date': mdx_warnings.append('게시 날짜만 제공되어 시각은 기기 시간대의 12:00으로 기록했어요.')
        return d
    mdx_date_source='download_fallback'; mdx_warnings.append('원본 게시 날짜를 찾지 못해 다운로드 시점으로 기록했어요.')
    return mdx_now


def mdx_community(r,m):
    global mdx_date_source
    post_id=r['mdx_url'].rsplit('/',1)[-1]
    page=mdx_public_get(r['mdx_url'],{'www.youtube.com','youtube.com'},12*1024*1024).decode('utf-8','replace')
    match=re.search(r'(?:var\s+ytInitialData|window\["ytInitialData"\])\s*=\s*',page)
    if not match: raise mdx_Error('공개 게시물 데이터를 확인하지 못했어요.\n\n오류 코드: YT-SCAN-201')
    data=json.JSONDecoder().raw_decode(page[match.end():])[0]
    images,desc=mdx_post_images(data,post_id)
    if not images: raise mdx_Error('공개 게시물의 사진을 확인하지 못했어요.\n\n오류 코드: YT-SCAN-201')
    selection=r['mdx_photo_selection']
    indices=list(range(len(images))) if selection in ('all','choose') else list(dict.fromkeys(int(x.strip())-1 for x in selection.split(',')))
    if any(x<0 or x>=len(images) for x in indices): raise mdx_Error(f'이 게시물에는 사진이 {len(images)}장 있어요. 선택 번호를 확인해 주세요.\n\n오류 코드: YT-INPUT-001')
    when=mdx_community_date(data,page,post_id,r['mdx_date'])
    m.update(mdx_title='YouTube 커뮤니티',mdx_clipboard=(desc+'\n\n'+r['mdx_url']).strip(),mdx_recorded_epoch=when.timestamp(),mdx_recorded_date=when.strftime('%Y.%m.%d'),mdx_date_source=mdx_date_source,mdx_expected_count=len(indices))
    for i in indices:
        try:
            dest,probe,quality=mdx_community_best(images[i],post_id,i+1)
            mdx_add_file(dest,'photo',when,probe)
            mdx_files[-1].update(mdx_photo_number=i+1,mdx_image_quality=quality)
            if not quality['uncropped_candidate_selected']:
                mdx_warnings.append('일부 사진의 크롭 없는 최대 크기는 확인하지 못했어요.')
        except Exception as e:
            if mdx_error_code(e,'DOWNLOAD') in ('YT-STORAGE-102','YT-ACCESS-401','YT-ACCESS-403','YT-RATE-429'): raise
            mdx_warnings.append(f'사진 {i+1} 저장 준비 실패: '+mdx_error_code(e,'DOWNLOAD'))
    if len(mdx_files)>1:
        m['mdx_items']=[]
        for item in mdx_files:
            n=item['mdx_photo_number']; preview=mdx_job/f'mdx_preview_{n:03d}.jpg'
            try:
                mdx_ffmpeg(['-i',str(mdx_documents/item['mdx_path']),'-vf','scale=480:480:force_original_aspect_ratio=decrease','-frames:v','1','-q:v','5',str(preview)],0,'선택용 미리보기 생성')
                data=preview.read_bytes()
                if not data or len(data)>512*1024: raise ValueError('preview size')
                m['mdx_items'].append({'id':n,'preview_name':f'mdx_{n:03d}.jpg','preview_b64':base64.b64encode(data).decode('ascii')})
            finally: preview.unlink(missing_ok=True)
        m['mdx_selection_required']=True
        mdx_selection_script(mdx_job.name,'--community-save')
    return when


def mdx_main_locked():
    global mdx_job, mdx_lock_owned, mdx_download_started_global, mdx_expected_duration, mdx_active_request, mdx_allow_transcode, mdx_stage, mdx_date_source, mdx_ui_title, mdx_refresh_attempts

    encoded=sys.argv[1]
    if encoded=='--request-file':
        raise mdx_Error('요청 전달 오류.\n\n오류 코드: YT-INPUT-001')
    mdx_request = json.loads(base64.b64decode(encoded,validate=True).decode('utf-8'))
    if not isinstance(mdx_request,dict) or not isinstance(mdx_request.get('mdx_url'),str):
        raise mdx_Error('영상 링크를 확인해 주세요.\n\n오류 코드: YT-INPUT-001')
    if len(mdx_request['mdx_url'])>8192:
        raise mdx_Error('영상 링크가 너무 길어요.\n\n오류 코드: YT-INPUT-001')
    raw_url=mdx_request['mdx_url']
    mdx_request['mdx_url'] = mdx_url(raw_url)
    # Shortcuts dictionary values may arrive as either integers or text.
    for mdx_flag in ('mdx_return_to_media', 'mdx_allow_transcode'):
        mdx_value = mdx_request.get(mdx_flag)
        mdx_request[mdx_flag] = int(type(mdx_value) in (int, str) and str(mdx_value) == '1')
    return_target=mdx_return_url(raw_url,mdx_request['mdx_url']) if mdx_request['mdx_return_to_media']==1 else ''
    mdx_allow_transcode = mdx_request['mdx_allow_transcode']==1 or mdx_request.get('mdx_mode')=='mp3'
    mdx_active_request=mdx_request
    mdx_mode = mdx_request['mdx_mode']
    mdx_direct = False  # Android SAF owns all external saves.
    mdx_limit = int(mdx_request.get('mdx_limit') or 0)
    if (
        mdx_mode not in ('video', 'both', 'm4a', 'mp3', 'thumbnail', 'subtitle', 'clip', 'community', 'live')
        or mdx_limit not in (0, 480, 720, 1080, 1440, 2160)
    ):
        raise mdx_Error(
            '선택 정보를 읽지 못했어요. 단축어의 사전 설정을 확인해 주세요.'
        )
    mdx_validate_options(mdx_request)
    if mdx_request['mdx_date'] not in ('download', 'original'):
        raise mdx_Error('날짜 선택 정보를 확인해 주세요.')

    # 구 엔진 잠금은 실제 작업이 끝났다고 확인된 경우에만 회수한다.
    # 새 엔진은 잠금 파일의 존재가 아니라 OS 커널 잠금 상태로 판정한다.

    mdx_partial=None
    mdx_previous_results = sorted(
        mdx_jobs.glob('*/mdx_result.json'),
        key=lambda mdx_path: mdx_path.stat().st_mtime,
        reverse=True
    )
    for mdx_result_path in mdx_previous_results:
        try:
            if (
                not re.fullmatch(r'[0-9a-f]{32}', mdx_result_path.parent.name)
                or mdx_result_path.parent.is_symlink()
            ):
                continue
            mdx_previous = json.loads(
                mdx_result_path.read_text(encoding='utf-8')
            )
            if (mdx_previous.get('mdx_status')=='select' and mdx_previous.get('mdx_job_id')==mdx_result_path.parent.name and mdx_previous.get('mdx_schema')==1 and mdx_previous.get('mdx_engine_build')==MDX_BUILD and mdx_previous.get('mdx_request')==mdx_request and mdx_previous.get('mdx_selection_required') is True and (mdx_result_path.parent/'mdx_select.sh').is_file() and all((mdx_documents/i['mdx_path']).resolve().parent==mdx_result_path.parent.resolve() and (mdx_documents/i['mdx_path']).is_file() for i in mdx_previous.get('mdx_files',[]))):
                mdx_job=mdx_result_path.parent
                mdx_callback(mdx_job.name); return
            if (
                mdx_previous.get('mdx_status') != 'ready'
                or mdx_previous.get('mdx_job_id')
                != mdx_result_path.parent.name
                or mdx_previous.get('mdx_schema') != 1
            ):
                continue
            if not all(
                (
                    mdx_documents / mdx_item['mdx_path']
                ).resolve().parent == mdx_result_path.parent.resolve()
                and (
                    mdx_documents / mdx_item['mdx_marker']
                ).resolve().parent == mdx_result_path.parent.resolve()
                for mdx_item in mdx_previous['mdx_files']
            ):
                continue
            if mdx_previous.get('mdx_storage_contract') == 2:
                if not mdx_direct:
                    continue
                mdx_ack = mdx_result_path.parent / 'mdx_callback_ack.txt'
                if (mdx_ack.is_file() and mdx_acknowledged(mdx_previous)
                    and len(mdx_previous['mdx_files']) == mdx_previous.get('mdx_expected_count')
                    and all(i.get('mdx_kind') in ('audio','file') or i.get('mdx_save_state') in ('saved', 'saved_warning') for i in mdx_previous['mdx_files'])):
                    shutil.rmtree(mdx_result_path.parent)
                    continue
                def content_key(r):
                    return tuple(r.get(k) for k in ('mdx_url','mdx_mode','mdx_limit','mdx_date','mdx_storage_contract')) + tuple(r.get(k) or '' for k in ({'clip':('mdx_start','mdx_end','mdx_clip_policy'),'subtitle':('mdx_sub_lang','mdx_sub_format','mdx_sub_source'),'community':('mdx_photo_selection',),'live':('mdx_live_minutes',)}.get(r.get('mdx_mode'),())))
                if content_key(mdx_previous.get('mdx_request',{})) == content_key(mdx_request):
                    mdx_previous['mdx_return_target']=return_target
                    for mdx_flag in ('mdx_return_to_media', 'mdx_allow_transcode'):
                        mdx_previous['mdx_request'][mdx_flag] = mdx_request[mdx_flag]
                    mdx_reconcile_storage(mdx_previous, mdx_result_path)
                    items=mdx_previous['mdx_files']
                    uncertain=any(i.get('mdx_save_state') in ('unknown','in_flight') for i in items)
                    if mdx_ack.is_file() and not uncertain:
                        photos=[i for i in items if i.get('mdx_kind')=='photo']
                        missing_video=mdx_mode=='both' and not any(Path(i['mdx_path']).suffix.lower() in ('.mp4','.mov') for i in photos)
                        missing_thumb=mdx_mode=='both' and not any(Path(i['mdx_path']).suffix.lower() in ('.jpg','.jpeg','.png') for i in photos)
                        retry_failed=any(i.get('mdx_save_state')=='failed' for i in photos)
                        if missing_video or missing_thumb or retry_failed:
                            # Preserve the originally chosen asset date, including a prior download date.
                            epoch=mdx_previous.get('mdx_recorded_epoch')
                            if not isinstance(epoch,(int,float)):
                                try:
                                    epoch=(mdx_documents/items[0]['mdx_path']).stat().st_mtime
                                except (OSError,IndexError):
                                    epoch=None
                            if isinstance(epoch,(int,float)) and epoch>0:
                                mdx_ack.unlink(missing_ok=True)
                                mdx_job=mdx_result_path.parent
                                when=datetime.datetime.fromtimestamp(epoch,datetime.timezone.utc).astimezone()
                                mdx_previous['mdx_request']=mdx_request
                                mdx_previous['mdx_engine_build']=MDX_BUILD
                                mdx_previous['mdx_recorded_epoch']=epoch
                                if missing_video or missing_thumb:
                                    mdx_partial=(mdx_previous,when)
                                    mdx_mode='video' if missing_video else 'thumbnail'
                                    mdx_log('[mdx_recovery] missing '+mdx_mode)
                                    break
                                mdx_store_photos(mdx_previous,when)
                                mdx_callback(mdx_job.name)
                                return
                    mdx_callback(mdx_result_path.parent.name)
                    return
                continue
            if mdx_acknowledged(mdx_previous):
                shutil.rmtree(mdx_result_path.parent)
            elif (
                mdx_previous.get('mdx_request') == mdx_request
                and all(
                    (mdx_documents / mdx_item['mdx_path']).is_file()
                    for mdx_item in mdx_previous['mdx_files']
                )
            ):
                mdx_line('06  /  기존 작업 복구\n\n지난번 준비한 파일을 사용해요.')
                mdx_callback(mdx_result_path.parent.name)
                return
        except (OSError, ValueError, KeyError, TypeError):
            continue

    if mdx_partial is None:
        mdx_job = mdx_jobs / uuid.uuid4().hex
        mdx_job.mkdir()
    else:
        mdx_files.extend(mdx_partial[0]['mdx_files'])
    mdx_perf_started = time.monotonic()
    mdx_manifest = {
        'mdx_schema': 1,
        'mdx_storage_contract': 1,
        'mdx_engine_version': MDX_VERSION,
        'mdx_engine_build': MDX_BUILD,
        'mdx_target_public_version': MDX_TARGET_PUBLIC_VERSION,
        'mdx_version_code': MDX_VERSION_CODE,
        'mdx_job_id': mdx_job.name,
        'mdx_status': 'error',
        'mdx_message': '',
        'mdx_files': mdx_files,
        'mdx_request': mdx_request,
        'mdx_title': '',
        'mdx_url': mdx_request['mdx_url'],
        'mdx_clipboard': '',
        'mdx_public_version': MDX_PUBLIC_VERSION,
        'mdx_return_target': return_target,
        'mdx_return_url': '',
        'mdx_error_report': '',
        'mdx_update': {'available': False}
    }

    if mdx_partial:
        mdx_manifest.update(mdx_partial[0])
        mdx_manifest.update(mdx_request=mdx_request,mdx_files=mdx_files,mdx_engine_build=MDX_BUILD,mdx_engine_version=MDX_VERSION,mdx_return_target=return_target)
        mdx_checkpoint(mdx_manifest)
    try:
        if mdx_mode=='community':
            mdx_stage='ENV'
            mdx_prepare_setup()
            mdx_stage='SCAN'
            mdx_when=mdx_community(mdx_request,mdx_manifest)
        else:
            mdx_stage='ENV'
            mdx_line('01  /  준비 상태 점검\n\n필요한 구성요소를 확인해요.')
            mdx_prepare_setup()
            mdx_patch_webkit_navigation()
            mdx_patch_ejs_navigation()
            from yt_dlp import YoutubeDL
            from yt_dlp.utils import DownloadError

            mdx_stage='SCAN'
            mdx_line('01  /  영상 정보 조회\n\nYouTube 정보를 불러오고 있어요.')
            mdx_options = {
                'format': mdx_selector('video' if mdx_mode=='clip' else mdx_mode, mdx_limit),
                'js_runtimes': {'node': {'path': shutil.which('node')}},
                'outtmpl': {
                    'default': str(
                        mdx_job / 'mdx_source.%(format_id)s.%(ext)s'
                    ),
                    'thumbnail': str(mdx_job / 'mdx_thumb.%(ext)s')
                },
                'noplaylist': True,
                'quiet': True,
                'no_warnings': True,
                'logger': mdx_Logger(),
                'progress_hooks': [mdx_hook],
                # DASH/HLS 분할 다운로드에만 영향. 8로 시작해 비교 측정.
                'concurrent_fragment_downloads': 8,
                # HTTP 단일 스트림에서는 -N 설정이 효과가 없으므로
                # 수신 버퍼를 64KiB부터 시작해 Python 읽기 횟수를 줄여 본다.
                # 속도 개선 폭은 네트워크 환경과 포맷에 따라 달라진다.
                'buffersize': 65536,
                'retries': 5,
                'fragment_retries': 5,
                'skip_unavailable_fragments': False,
                'socket_timeout': 20,
                'continuedl': True,
                'fixup': 'never',
                'postprocessors': [],
                'writethumbnail': mdx_mode in ('both', 'thumbnail'),
                'skip_download': mdx_mode in ('thumbnail','subtitle'),
                'writesubtitles': mdx_mode=='subtitle',
                'writeautomaticsub': mdx_mode=='subtitle',
                'ignore_no_formats_error': mdx_mode in ('thumbnail','subtitle')
            }

            with YoutubeDL(mdx_options) as mdx_ydl:
                mdx_extract_started = time.monotonic()
                mdx_info = mdx_ydl.extract_info(
                    mdx_request['mdx_url'],
                    download=False,
                    process=False
                )
                mdx_log(
                    '[mdx_perf] extract_seconds='
                    f'{time.monotonic() - mdx_extract_started:.2f}'
                )
                if (
                    not mdx_info
                    or mdx_info.get('_type', 'video') != 'video'
                ):
                    raise mdx_Error('개별 영상 링크를 사용해 주세요.')

                if mdx_info.get('availability') in ('subscriber_only','premium_only','private','needs_auth') or mdx_info.get('has_drm') is True:
                    raise mdx_Error('공개적으로 접근 가능한 콘텐츠만 지원해요.\n\n오류 코드: YT-ACCESS-401')
                mdx_live = mdx_info.get('live_status')
                if mdx_mode=='live' and not (mdx_info.get('is_live') or mdx_live=='is_live'):
                    raise mdx_Error('현재 방송 중인 공개 라이브 링크를 사용해 주세요.\n\n오류 코드: YT-INPUT-001')
                if mdx_mode!='live' and (mdx_info.get('is_live') or mdx_live == 'is_live'):
                    raise mdx_Error(
                        '아직 방송 중이에요. 방송이 끝나고 '
                        '다시보기가 준비되면 저장할 수 있어요.'
                    )
                if mdx_live == 'is_upcoming':
                    raise mdx_Error('아직 시작하지 않은 방송이에요.')
                if mdx_live == 'post_live':
                    raise mdx_Error('방송 다시보기를 준비 중이에요.\n\n오류 코드: YT-SCAN-203')

                if mdx_mode=='clip':
                    if mdx_request['mdx_clip_policy']=='exact' and not mdx_allow_transcode:
                        raise mdx_Error('정확한 구간 추출에는 호환 변환 허용이 필요해요.\n\n오류 코드: YT-MEDIA-703')
                    if mdx_info.get('duration') and mdx_request['mdx_end']>float(mdx_info['duration'])+0.05:
                        raise mdx_Error('종료 시간이 영상 길이를 초과해요.\n\n오류 코드: YT-INPUT-001')
                mdx_info['webpage_url'] = mdx_request['mdx_url']
                if mdx_partial:
                    mdx_when=mdx_partial[1]
                    # Preserve existing date-source metadata when restoring the missing item.
                    mdx_date_source=mdx_manifest.get('mdx_date_source','unknown')
                else:
                    mdx_when = mdx_date(mdx_info, mdx_request['mdx_date'])
                mdx_manifest['mdx_recorded_epoch']=mdx_when.timestamp()
                mdx_manifest['mdx_recorded_date'] = mdx_when.strftime('%Y.%m.%d')
                mdx_manifest['mdx_date_source'] = mdx_date_source
                try:
                    mdx_expected_duration = max(0.0, float(mdx_info.get('duration') or 0))
                except (ValueError, TypeError):
                    mdx_expected_duration = 0.0
                mdx_original_title = unicodedata.normalize(
                    'NFC', str(mdx_info.get('title') or 'YouTube')
                )
                # 클립보드에는 원제목(줄바꿈·제어 문자만 공백으로 정리)을 남긴다.
                mdx_clip_title = ''.join(
                    ' ' if unicodedata.category(ch).startswith('C') else ch
                    for ch in mdx_original_title
                ).strip() or 'YouTube'
                mdx_manifest['mdx_title'] = mdx_clip_title
                mdx_ui_title = mdx_clip_title
                mdx_manifest['mdx_clipboard'] = (
                    mdx_clip_title + '\n\n' + mdx_request['mdx_url']
                )
                mdx_title = ''.join(
                    mdx_char
                    for mdx_char in mdx_original_title
                    if not unicodedata.category(mdx_char).startswith('C')
                )
                mdx_title = (
                    re.sub(r'[\\/:*?"<>|]', '_', mdx_title)
                    .strip(' .')[:60]
                    or 'YouTube'
                )
                mdx_name = (
                    f"mdx_{mdx_title}_{mdx_info['id']}_{mdx_job.name[:6]}"
                )
                mdx_space_check(mdx_root, 32*1048576, 'initial', hard=True)

                mdx_stage='DOWNLOAD'
                if mdx_mode=='subtitle':
                    if mdx_request['mdx_sub_source']=='choose':
                        mdx_subtitle_menu(mdx_info,mdx_request,mdx_manifest)
                        choices=mdx_manifest['mdx_subtitle_choices']
                        if len(choices)==1 and 'nav' not in next(iter(choices.values())):
                            mdx_request.update(next(iter(choices.values())))
                            for key in ('mdx_subtitle_choices','mdx_subtitle_options','mdx_subtitle_groups'): mdx_manifest.pop(key,None)
                        else:
                            mdx_checkpoint(mdx_manifest); mdx_callback(mdx_job.name); return
                    mdx_subtitle(mdx_ydl,mdx_info,mdx_when,mdx_name,mdx_request)
                if mdx_mode=='clip':
                    mdx_remote_clip(mdx_info,mdx_when,mdx_name,mdx_request,mdx_limit)
                if mdx_mode=='live':
                    mdx_capture_live(mdx_info,mdx_when,mdx_name,mdx_request,mdx_limit)
                mdx_line('02  /  다운로드 준비\n\n원본 품질을 확인하고 있어요.')
                mdx_download_started = time.monotonic()
                mdx_download_started_global = mdx_download_started
                try:
                    try:
                        mdx_processed = mdx_ydl.process_ie_result(mdx_info, download=True) if mdx_mode not in ('subtitle','live','clip') else None
                    except DownloadError as first:
                        code=mdx_error_code(first,'DOWNLOAD')
                        if code!='YT-NET-501' or mdx_mode=='subtitle': raise
                        mdx_refresh_attempts += 1
                        mdx_paths.clear(); mdx_selected.clear()
                        mdx_line('02  /  연결 복구\n\n영상 정보를 한 번 다시 확인해요.')
                        fresh=mdx_ydl.extract_info(mdx_request['mdx_url'],download=False,process=False)
                        if not fresh or fresh.get('id')!=mdx_info.get('id') or fresh.get('availability') in ('subscriber_only','premium_only','private','needs_auth') or fresh.get('has_drm') is True: raise first
                        fresh['webpage_url']=mdx_request['mdx_url']
                        mdx_processed=mdx_ydl.process_ie_result(fresh,download=True)
                    if mdx_processed:
                        mdx_info = mdx_processed
                except DownloadError as mdx_download_error:
                    if mdx_mode != 'both':
                        raise
                    mdx_log(traceback.format_exc())
                    mdx_warnings.append(
                        '영상 다운로드를 마치지 못했어요. '
                        '썸네일이 있으면 먼저 저장할 수 있어요.\n오류 코드: '+mdx_error_code(mdx_download_error,'DOWNLOAD')
                    )
                finally:
                    mdx_log(
                        '[mdx_perf] download_seconds='
                        f'{time.monotonic() - mdx_download_started:.2f}'
                    )

            mdx_stage='MEDIA'
            if mdx_mode not in ('thumbnail','subtitle','live','clip'):
                try:
                    mdx_media(mdx_mode, mdx_info, mdx_when, mdx_name)
                except Exception as mdx_error:
                    mdx_log(traceback.format_exc())
                    if mdx_mode != 'both':
                        raise
                    mdx_warnings.append('영상 처리 실패: ' + (mdx_redact(str(mdx_error)) if isinstance(mdx_error,mdx_Error) else type(mdx_error).__name__))

            if mdx_mode in ('both', 'thumbnail'):
                try:
                    mdx_thumbnail(mdx_info, mdx_when, mdx_name)
                except Exception as mdx_error:
                    mdx_log(traceback.format_exc())
                    if not mdx_files:
                        raise
                    mdx_warnings.append('썸네일 처리 실패: ' + (mdx_redact(str(mdx_error)) if isinstance(mdx_error,mdx_Error) else type(mdx_error).__name__))

        if not mdx_files:
            raise mdx_Error('저장할 결과를 만들지 못했어요.')
        mdx_manifest['mdx_status'] = 'ready'
        mdx_manifest['mdx_message'] = (
            '파일에 기록한 날짜: '
            + mdx_when.strftime('%Y-%m-%d %H:%M:%S %z')
        )
        if mdx_warnings:
            mdx_manifest['mdx_message'] += (
                '\n\n' + '\n'.join(dict.fromkeys(mdx_warnings))
            )
        mdx_manifest['mdx_files'] = mdx_files
        if mdx_mode=='clip' and (mdx_job/'mdx_clip_quality.json').is_file():
            mdx_manifest['mdx_clip_quality']=json.loads((mdx_job/'mdx_clip_quality.json').read_text())
            q=mdx_manifest['mdx_clip_quality']['streams']
            mdx_warnings.append('실제 미디어 수신: '+mdx_human_size(sum(x['received_bytes'] for x in q))+(' / 전체 소스 '+mdx_human_size(sum(x['source_bytes'] for x in q)) if q and all('source_bytes' in x for x in q) else ' · 선택한 HLS 세그먼트'))
            mdx_manifest['mdx_message']+='\n'+mdx_warnings[-1]
        mdx_manifest['mdx_warnings'] = list(dict.fromkeys(mdx_warnings))
        # 업데이트 조회는 단축어 UPDATE Zone에 위임한다.
        if mdx_manifest.get('mdx_selection_required'):
            mdx_manifest['mdx_status']='select'
            mdx_manifest['mdx_storage_contract']=1
        elif mdx_direct:
            mdx_stage='SAVE'
            mdx_store_photos(mdx_manifest, mdx_when)
        else:
            mdx_manifest['mdx_update'] = mdx_check_public_update()
        if not mdx_direct and not any('실패:' in mdx_note for mdx_note in mdx_warnings):
            mdx_temporary_files = (
                list(mdx_job.glob('mdx_source.*'))
                + list(mdx_job.glob('mdx_thumb.*'))
            )
            for mdx_temporary in mdx_temporary_files:
                mdx_temporary.unlink(missing_ok=True)
        mdx_log(
            '[mdx_perf] total_until_ready_seconds='
            f'{time.monotonic() - mdx_perf_started:.2f}'
        )
        mdx_line('07  /  결과 정리\n\n결과 파일을 기록하고 있어요.')

    except BaseException as mdx_error:
        mdx_log(traceback.format_exc())
        if isinstance(
            mdx_error,
            (ImportError, importlib.metadata.PackageNotFoundError)
        ):
            mdx_manifest['mdx_message'] = (
                '필요한 구성요소를 찾지 못했어요. '
                '유튜브 다운로드에서 추출 구성요소 복구/업데이트를 실행해 주세요.'
            )
        else:
            mdx_manifest['mdx_message'] = (
                mdx_redact(str(mdx_error))
                if isinstance(mdx_error, mdx_Error)
                else (
                    '처리 중 오류가 발생했어요. 오류 종류: '
                    + type(mdx_error).__name__
                    + '. 상세 기록은 mdx_debug.log에 있어요.'
                )
            )
        code=mdx_error_code(mdx_error,mdx_stage)
        mdx_manifest['mdx_error_code']=code
        mdx_manifest['mdx_error_report']=mdx_error_report(mdx_manifest,code,mdx_stage,mdx_error)
        mdx_guidance=mdx_error_info(code,mdx_stage)
        mdx_manifest.update(mdx_guidance)
        mdx_manifest['mdx_message']=mdx_error_message(mdx_guidance,
            mdx_manifest['mdx_message'] if isinstance(mdx_error,mdx_Error) else '')
        mdx_manifest['mdx_return_url']=''
        if mdx_partial:
            mdx_manifest['mdx_status']='ready'
            mdx_manifest['mdx_warnings']=[mdx_manifest['mdx_message']]
            mdx_storage_summary(mdx_manifest)
            mdx_manifest['mdx_error_report']=mdx_error_report(mdx_manifest,code,mdx_stage,mdx_error)
        mdx_line('07  /  작업 상태 확인\n\n' + code + '\n단축어에서 상세 결과를 확인해 주세요.','CHECK')
    finally:
        mdx_write(mdx_job / 'mdx_result.json', mdx_manifest)

    # 기존 성공한 콜백 구조 그대로. 단축어 E zone에서 sh로 호출.
    mdx_callback(mdx_job.name)


def mdx_cleanup(manual=False):
    removed = 0
    now = time.time()
    def erase(folder):
        nonlocal removed
        if any(x.is_symlink() for x in folder.rglob('*')): return
        size = sum(x.stat().st_size for x in folder.rglob('*') if x.is_file())
        shutil.rmtree(folder)
        removed += size
    for folder in list(mdx_jobs.iterdir()):
        if folder.is_symlink() or not folder.is_dir() or not re.fullmatch(r'[0-9a-f]{32}',folder.name): continue
        try:
            result = folder/'mdx_result.json'
            if not result.is_file(): continue  # crash without manifest: preserve
            obj = json.loads(result.read_text())
            if obj.get('mdx_job_id') != folder.name or obj.get('mdx_schema') != 1: continue
            items = obj.get('mdx_files',[])
            if any(i.get('mdx_save_state') in ('unknown','in_flight') for i in items): continue
            ack = (folder/'mdx_callback_ack.txt').is_file()
            complete = bool(items) and len(items)==obj.get('mdx_expected_count') and all(
                (mdx_documents/i['mdx_marker']).resolve().parent == folder.resolve() and
                (mdx_documents/i['mdx_marker']).is_file() and
                (i.get('mdx_kind') in ('audio','file') or i.get('mdx_save_state') in ('saved','saved_warning')) for i in items)
            if ack and complete:
                # Retain diagnostics independently, never copy user media.
                logdir=mdx_root/'mdx_recent_logs'; logdir.mkdir(exist_ok=True)
                if (folder/'mdx_debug.log').is_file(): shutil.copyfile(folder/'mdx_debug.log',logdir/(folder.name+'.log'))
                erase(folder)
            elif obj.get('mdx_status')=='select' and manual and items and all(i.get('mdx_save_state')=='pending' and (mdx_documents/i['mdx_path']).resolve().parent==folder.resolve() and (mdx_documents/i['mdx_marker']).resolve().parent==folder.resolve() and not (mdx_documents/i['mdx_marker']).exists() for i in items):
                erase(folder)
            elif obj.get('mdx_status')=='subtitle_select' and not items and (manual or now-result.stat().st_mtime>86400):
                if all(x.name in ('mdx_result.json','mdx_debug.log','mdx_select.sh') for x in folder.iterdir()): erase(folder)
            elif obj.get('mdx_status')=='error' and not items and (manual or now-result.stat().st_mtime>86400):
                # Only engine-owned incomplete work. Never remove completed but unconfirmed results.
                if not any(x.name.startswith('mdx_saved_') for x in folder.iterdir()):
                    if not any(x.is_file() and not (x.name.startswith(('mdx_source.','mdx_thumb.','mdx_ffmpeg_','mdx_probe_','mdx_resume.','mdx_result.','mdx_debug.','mdx_callback_ack.')) or 'mdx_unverified_sources' in x.parts) for x in folder.rglob('*')):
                        erase(folder)
        except (OSError,ValueError,TypeError,KeyError): continue
    logdir=mdx_root/'mdx_recent_logs'
    if logdir.is_dir():
        for p in sorted(logdir.glob('*.log'),key=lambda p:p.stat().st_mtime,reverse=True)[10:]:
            if not p.is_symlink(): p.unlink(missing_ok=True)
    for p in mdx_root.glob('mdx_return_*'):
        if p.is_file() and not p.is_symlink() and re.fullmatch(r'mdx_return_(?:[0-9]{18}|[0-9a-f]{32})\.(?:sh|tmp)',p.name) and now-p.stat().st_mtime>86400:
            p.unlink(missing_ok=True)
    return removed


def mdx_prune_empty_failures():
    return mdx_cleanup()


def mdx_main():
    global mdx_launch_id
    if len(sys.argv)>2:
        if not re.fullmatch(r'(?:[0-9a-f]{32}|[0-9]{18})',sys.argv[2]):
            raise mdx_Error('실행 식별자가 올바르지 않아요.')
        mdx_launch_id=sys.argv[2]
    owner=uuid.uuid4().hex
    if mdx_legacy_lock_blocking():
        raise mdx_Error('다른 작업을 마친 뒤 실행해 주세요.\n\n오류 코드: YT-ENV-103')
    mdx_acquire_lock(owner)
    try:
        mdx_prune_empty_failures()
        mdx_main_locked()
    finally:
        mdx_release_lock(owner)



def mdx_community_save(job_id,encoded):
    global mdx_job,mdx_launch_id,mdx_active_request
    if not re.fullmatch(r'[0-9a-f]{32}',job_id): raise ValueError('job id')
    mdx_job=mdx_jobs/job_id; mdx_launch_id=job_id
    if mdx_job.is_symlink() or not mdx_job.is_dir(): raise ValueError('job folder')
    owner=uuid.uuid4().hex
    if mdx_legacy_lock_blocking(): raise mdx_Error('다른 작업이 실행 중이에요.')
    mdx_acquire_lock(owner)
    try:
        (mdx_root/('mdx_return_'+job_id+'.sh')).unlink(missing_ok=True)
        result=mdx_job/'mdx_result.json'; m=json.loads(result.read_text(encoding='utf-8'))
        if m.get('mdx_job_id')!=job_id or m.get('mdx_schema')!=1 or m.get('mdx_engine_build')!=MDX_BUILD or m.get('mdx_request',{}).get('mdx_mode')!='community': raise ValueError('manifest')
        if m.get('mdx_status')=='ready':
            # A repeated callback must not create another PhotoKit transaction.
            mdx_storage_summary(m); mdx_checkpoint(m); mdx_callback(job_id); return
        if m.get('mdx_status')!='select' or m.get('mdx_selection_required') is not True: raise ValueError('selection state')
        raw=base64.b64decode(encoded,validate=True).decode('utf-8').strip()
        items=m['mdx_files']
        if raw=='all': chosen=items
        else:
            labels=raw.split(',')
            if not labels or any(not re.fullmatch(r'[0-9]{1,3}',x) for x in labels): raise ValueError('selection values')
            numbers={int(x) for x in labels}
            if not numbers.issubset({x['mdx_photo_number'] for x in items}): raise ValueError('selection ids')
            chosen=[x for x in items if x.get('mdx_photo_number') in numbers]
        if not chosen: raise ValueError('empty selection')
        for item in chosen:
            path=mdx_documents/item['mdx_path']; marker=mdx_documents/item['mdx_marker']
            if item.get('mdx_kind')!='photo' or item.get('mdx_save_state')!='pending' or path.resolve().parent!=mdx_job.resolve() or marker.resolve().parent!=mdx_job.resolve() or path.is_symlink() or marker.exists() or not path.is_file(): raise ValueError('unsafe selection')
        when=datetime.datetime.fromtimestamp(m['mdx_recorded_epoch'],datetime.timezone.utc).astimezone()
        m.update(mdx_files=chosen,mdx_expected_count=len(chosen),mdx_selection_required=False,mdx_status='ready'); m.pop('mdx_items',None)
        # Save checkpoint before any PhotoKit mutation. Unselected files remain in the job until normal acknowledged cleanup.
        mdx_active_request=m['mdx_request']; mdx_checkpoint(m)
        try: mdx_store_photos(m,when)
        except Exception as e:
            mdx_log('[mdx_selection] '+type(e).__name__)
            mdx_storage_summary(m); mdx_checkpoint(m)
        mdx_callback(job_id)
    finally: mdx_release_lock(owner)

def mdx_refresh_dependencies():
    old={p:mdx_package_version(p) for p in ('yt-dlp','yt-dlp-ejs')}
    pip=[sys.executable,'-m','pip','install','--disable-pip-version-check','--quiet']
    try:
        subprocess.run(pip+['--upgrade','yt-dlp[default]','piexif','packaging'],check=True,timeout=300)
        subprocess.run([sys.executable,str(Path(__file__).resolve()),'--verify-setup'],check=True,timeout=120)
        print('구성요소 확인 완료')
    except Exception:
        pins=[k+'=='+v for k,v in old.items() if v!='missing']
        try:
            if pins: subprocess.run(pip+pins,check=True,timeout=300)
            subprocess.run([sys.executable,str(Path(__file__).resolve()),'--verify-setup'],check=True,timeout=120)
        except Exception:
            print('구성요소 복구 실패')
        raise

# Android boundary: original iOS feature engine, Android-only platform adapters.
# No PhotoKit, Apple JSI or shortcuts:// call is permitted at runtime.
def mdx_check_setup():
    from packaging.version import Version
    import piexif
    import yt_dlp
    import yt_dlp_ejs
    for cmd in ('ffmpeg','ffprobe','node'):
        if not shutil.which(cmd):
            raise mdx_Error('실행 구성요소가 없어요. 설치 환경을 복구해 주세요.')
    if Version(importlib.metadata.version('yt-dlp')) < Version('2025.11.12'):
        raise mdx_Error('추출 구성요소를 업데이트해 주세요.')
    if Version(importlib.metadata.version('yt-dlp-ejs')) not in mdx_ejs_requirement().specifier:
        raise mdx_Error('JavaScript 구성요소 버전이 일치하지 않아요.')
    if not re.match(r'^v(?:2[2-9]|[3-9][0-9])\.',mdx_run(['node','--version']).strip()):
        raise mdx_Error('Node.js 22 이상이 필요해요.')
    if 'libx264' not in mdx_run(['ffmpeg','-hide_banner','-encoders']):
        raise mdx_Error('H.264 변환 구성요소를 확인하지 못했어요.')

def mdx_prepare_setup():
    mdx_check_setup()

def mdx_patch_webkit_navigation():
    return None

def mdx_patch_ejs_navigation():
    return None

def mdx_android_hw_args(args):
    args=list(args)
    i=args.index('-c:v'); args[i+1]='h264_mediacodec'
    for opt in ('-preset','-profile:v'):
        if opt in args:
            i=args.index(opt); del args[i:i+2]
    i=args.index('-pix_fmt'); args[i+1]='nv12'
    if '-vf' in args:
        i=args.index('-vf'); args[i+1]=args[i+1].replace('format=yuv420p','format=nv12')
    return args


def mdx_android_hw_valid(probe,source):
    v=next((x for x in probe.get('streams',[]) if x.get('codec_type')=='video'),{})
    return v.get('codec_name')=='h264' and v.get('pix_fmt') in ('yuv420p','nv12') and all(v.get(k)==source.get(k) for k in ('width','height'))


def mdx_android_hw_probe(source,bitrate):
    # Listing an encoder is not proof of device access. Encode and decode a
    # short fixture at actual dimensions and FPS; reject hangs and invalid output.
    import tempfile
    w,h=source['width'],source['height']
    if min(w,h)<1440: return False
    try:
        enc=subprocess.run(['ffmpeg','-hide_banner','-encoders'],capture_output=True,text=True,timeout=8)
        if 'h264_mediacodec' not in enc.stdout: return False
        rate=source.get('avg_frame_rate') or '30/1'
        n,d=map(float,rate.split('/'))
        if not d or not 1<=n/d<=120: rate='30'
        with tempfile.TemporaryDirectory(dir=mdx_job,prefix='mdx_hw_probe_') as folder:
            out=Path(folder)/'probe.mp4'
            start=time.monotonic()
            subprocess.run(['ffmpeg','-v','error','-nostdin','-y','-f','lavfi','-i',f'testsrc2=size={w}x{h}:rate={rate}','-frames:v','12','-an','-c:v','h264_mediacodec','-pix_fmt','nv12','-b:v',str(bitrate),str(out)],check=True,capture_output=True,timeout=12)
            p=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json',str(out)],timeout=8))
            if not mdx_android_hw_valid(p,source): return False
            subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(out),'-f','null','-'],check=True,capture_output=True,timeout=12)
            mdx_log('[mdx_android_hw] probe_pass seconds='+str(round(time.monotonic()-start,2)))
            return True
    except (OSError,ValueError,subprocess.SubprocessError) as exc:
        mdx_log('[mdx_android_hw] probe_failed='+type(exc).__name__)
    return False


def mdx_fast_h264_options():
    return []

def mdx_check_public_update():
    return {'available':False}  # Android launcher owns version checking.

def mdx_store_photos(manifest, when):
    # Only the launcher may write to shared storage, with SAF readback.
    mdx_checkpoint(manifest)

def mdx_callback(job_id):
    if not re.fullmatch(r'[0-9a-f]{32}',job_id):
        raise ValueError('job id')
    launch=mdx_launch_id or job_id
    if not re.fullmatch(r'(?:[0-9a-f]{32}|[0-9]{18})',launch):
        raise ValueError('launch id')
    mdx_write(mdx_root/('mdx_android_result_'+launch+'.json'),{'job_id':job_id,'launch':launch,'build':MDX_BUILD})

def mdx_selection_script(job_id,operation):
    if operation not in ('--community-save','--subtitle-choice') or not re.fullmatch(r'[0-9a-f]{32}',job_id):
        raise ValueError('selection')
    (mdx_jobs/job_id/'mdx_select.sh').write_text('# Android selection is handled by the launcher\n',encoding='utf-8')


if __name__=='__main__' and len(sys.argv)==4 and sys.argv[1]=='--community-save':
    mdx_community_save(sys.argv[2],sys.argv[3])
elif __name__=='__main__' and len(sys.argv)>1 and sys.argv[1]=='--verify-setup':
    mdx_check_setup(); mdx_patch_webkit_navigation(); mdx_patch_ejs_navigation()
elif __name__=='__main__' and len(sys.argv)>1 and sys.argv[1]=='--refresh-deps':
    owner=uuid.uuid4().hex
    if mdx_legacy_lock_blocking(): sys.exit('다른 작업이 실행 중이에요.')
    mdx_acquire_lock(owner)
    try: mdx_refresh_dependencies()
    finally: mdx_release_lock(owner)
elif __name__ == '__main__' and len(sys.argv)>1 and sys.argv[1]=='--cleanup':
    owner=uuid.uuid4().hex
    try:
        if mdx_legacy_lock_blocking(): raise mdx_Error('다른 작업이 실행 중이에요.')
        mdx_acquire_lock(owner)
        try:
            n=mdx_cleanup(manual='--manual' in sys.argv)
            print('정리된 임시 파일: '+mdx_human_size(n))
        finally: mdx_release_lock(owner)
    except Exception as e:
        print('캐시 정리 실패: '+type(e).__name__)
        sys.exit(1)
elif __name__ == '__main__' and len(sys.argv) > 1 and sys.argv[1] == '--requirements':
    mdx_requirement = mdx_ejs_requirement()
    (mdx_root / 'mdx_ejs_requirements.txt').write_text(
        mdx_requirement.name
        + str(mdx_requirement.specifier)
        + '\n',
        encoding='utf-8'
    )
elif __name__ == '__main__':
    mdx_line('00  /  작업 시작\n\n요청을 확인하고 있어요.')
    try:
        if len(sys.argv)==4 and sys.argv[1]=='--request-file':
            request_file=Path(sys.argv[2]); launch=sys.argv[3]
            if not re.fullmatch(r'[0-9a-f]{32}',launch): raise ValueError('launch')
            mdx_launch_id=launch
            encoded=request_file.read_text(encoding='ascii').strip()
            if len(encoded)>65536: raise ValueError('request size')
            sys.argv=[sys.argv[0],encoded,launch]
        elif len(sys.argv)==4 and sys.argv[1]=='--subtitle-choice':
            job_id,encoded=sys.argv[2:4]
            if not re.fullmatch(r'[0-9a-f]{32}',job_id): raise ValueError('job id')
            mdx_launch_id=job_id
            (mdx_root/('mdx_return_'+job_id+'.sh')).unlink(missing_ok=True)
            selection_request=mdx_subtitle_request(job_id,encoded)
            if selection_request is not None: sys.argv=[sys.argv[0],selection_request,job_id]
        if not (len(sys.argv)==4 and sys.argv[1]=='--subtitle-choice'): mdx_main()
    except BaseException as mdx_fatal:
        mdx_log(traceback.format_exc())
        mdx_line('07  /  실행 오류\n\n' + mdx_redact(str(mdx_fatal)), 'ERROR')
        if mdx_launch_id and not (mdx_root/('mdx_return_'+mdx_launch_id+'.sh')).is_file():
            try:
                fatal_job=mdx_jobs/uuid.uuid4().hex
                fatal_job.mkdir()
                code=mdx_error_code(mdx_fatal,'INPUT' if not mdx_active_request else 'ENV')
                manifest={'mdx_schema':1,'mdx_job_id':fatal_job.name,'mdx_status':'error','mdx_message':'실행 준비를 마치지 못했어요. 실행 중인 작업과 입력 정보를 확인한 뒤 다시 시도해 주세요.\n\n오류 코드: '+code,'mdx_request':mdx_active_request,'mdx_files':[],'mdx_return_url':'','mdx_storage_contract':1}
                manifest['mdx_error_report']=mdx_error_report(manifest,code,'INPUT' if not mdx_active_request else 'ENV',mdx_fatal)
                manifest.update(mdx_error_info(code,'INPUT' if not mdx_active_request else 'ENV'))
                manifest['mdx_message']=mdx_error_message(manifest)
                mdx_write(fatal_job/'mdx_result.json',manifest)
                mdx_callback(fatal_job.name)
            except Exception:
                mdx_line('07  /  결과 전달 실패\n\n작업 결과를 단축어로 전달하지 못했어요.','ERROR')
        # 상세 오류는 결과 JSON과 단축어 알림으로 전달합니다.

# MDX_EOF: yt-android-110-rc.003
