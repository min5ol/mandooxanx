#!/usr/bin/env python3
"""MANDOO STUDIO | MDX Canary Probe.

Public-path smoke tests that detect platform or extractor-library changes
before users hit them. Every probe is anonymous: no cookies, no credentials,
no private endpoints, and no media files are downloaded.

Checks:
  * PyPI latest version + import/version check for yt-dlp and instaloader
  * YouTube   public extract via yt-dlp (download=False)
  * RedNote   public /discovery/item/ page (iPhone UA) SSR state + media structure
  * Twitter/X public syndication tweet-result (+ public oEmbed fallback)
  * TikTok    public oEmbed + web page metadata
  * Instagram instaloader anonymous lookup + public oEmbed
  * Weverse   public main page + signed public artist API

Exit code is 1 when any check is FAIL, otherwise 0. With --report, FAIL items
are grouped per platform and POSTed to the minsol-os error inbox API.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import math
import os
import platform
import re
import sys
import time
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit

try:
    import requests
except Exception as exc:  # noqa: BLE001 - reported per check instead of crashing
    requests = None
    REQUESTS_IMPORT_ERROR = exc
else:
    REQUESTS_IMPORT_ERROR = None

try:
    import yt_dlp
except Exception as exc:  # noqa: BLE001
    yt_dlp = None
    YTDLP_IMPORT_ERROR = exc
else:
    YTDLP_IMPORT_ERROR = None

try:
    import instaloader
except Exception as exc:  # noqa: BLE001
    instaloader = None
    INSTALOADER_IMPORT_ERROR = exc
else:
    INSTALOADER_IMPORT_ERROR = None

REPORT_URL = "https://minsol-os.vercel.app/api/mdx/report"
REPORT_SHORTCUT = "MDX Canary Probe"
REPORT_VERSION = "canary"
REPORT_STAGE = "canary"

KST = timezone(timedelta(hours=9))

PLATFORMS = {
    "youtube": {"label": "YouTube", "pfx": "YT"},
    "rednote": {"label": "RedNote", "pfx": "RN"},
    "twitter": {"label": "Twitter/X", "pfx": "TW"},
    "tiktok": {"label": "TikTok", "pfx": "TT"},
    "instagram": {"label": "Instagram", "pfx": "IG"},
    "weverse": {"label": "Weverse", "pfx": "WV"},
}

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"

UA_DESKTOP = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
UA_IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
)

YOUTUBE_SAMPLES = (
    ("Big Buck Bunny", "https://www.youtube.com/watch?v=aqz-KE-bpKQ"),
    ("Me at the zoo", "https://www.youtube.com/watch?v=jNQXAC9IVRw"),
)
YOUTUBE_BLOCK_HINTS = (
    "sign in to confirm",
    "not a bot",
    "confirm you",
    "use --cookies",
    "cookies-for-browser",
    "timed out",
    "timeout",
    "http error 429",
    "http error 403",
    "http error 5",
    "too many requests",
    "rate limit",
    "unable to download webpage",
    "connection error",
    "connection refused",
    "connection reset",
    "name or service",
    "temporary failure",
    "network",
    "proxy",
    "ssl",
    "video unavailable",
    "this video is unavailable",
    "private video",
    "members-only",
    "sign in",
)
YOUTUBE_SAMPLE_GONE_HINTS = (
    "video unavailable",
    "this video is unavailable",
    "private video",
    "members-only",
    "removed",
    "does not exist",
)

REDNOTE_SAMPLES = (
    "6aedec04000000002a03ec3b",
    "69ce30d3000000002100791c",
)

X_SAMPLE_ID = "20"
X_SAMPLE_URL = "https://twitter.com/jack/status/20"
X_SYNDICATION_URL = "https://cdn.syndication.twimg.com/tweet-result"

TIKTOK_SAMPLE_ID = "6718335390845095173"
TIKTOK_SAMPLE_URL = "https://www.tiktok.com/@scout2015/video/6718335390845095173"

IG_SAMPLE_SHORTCODE = "DgX8EUzjaaS"
IG_SAMPLE_URL = f"https://www.instagram.com/p/{IG_SAMPLE_SHORTCODE}/"

WEVERSE_ARTIST = "bts"
WEVERSE_APP_ID = "be4d79eb8fc7bd008ee82c8ec4ff6fd4"
WEVERSE_SIGNING_KEY = b"1b9cb6378d959b45714bec49971ade22e6e24e42"


class NetError(Exception):
    """Raised when a public HTTP request cannot be completed."""


@dataclass
class HttpResult:
    status: int
    url: str
    headers: dict
    text: str
    history: list


def one_line(value: object, limit: int = 600) -> str:
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text[:limit]


def _row(
    platform_key: str,
    check: str,
    status: str,
    detail: str,
    *,
    http_status: int | None = None,
    error: str | None = None,
    started: float | None = None,
    extra: dict | None = None,
) -> dict:
    row = {
        "platform": platform_key,
        "check": check,
        "status": status,
        "detail": one_line(detail),
    }
    if http_status is not None:
        row["http_status"] = int(http_status)
    if error:
        row["error"] = one_line(error, 300)
    if started is not None:
        row["duration_ms"] = int((time.monotonic() - started) * 1000)
    if extra:
        row["extra"] = extra
    return row


def http_request(
    method: str,
    url: str,
    *,
    headers: dict | None = None,
    timeout: float = 15.0,
    allow_redirects: bool = True,
    params: dict | None = None,
    max_bytes: int = 4 * 1024 * 1024,
) -> HttpResult:
    """Perform one anonymous request in a fresh session (no reused cookies)."""
    if requests is None:
        raise NetError(f"requests 모듈 없음: {REQUESTS_IMPORT_ERROR}")
    merged = {"User-Agent": UA_DESKTOP, "Accept": "*/*"}
    if headers:
        merged.update(headers)
    session = requests.Session()
    try:
        response = session.request(
            method,
            url,
            headers=merged,
            timeout=(min(5.0, timeout), timeout),
            allow_redirects=allow_redirects,
            params=params,
            stream=True,
        )
        try:
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_content(64 * 1024):
                if not chunk:
                    continue
                chunks.append(chunk)
                total += len(chunk)
                if total >= max_bytes:
                    break
            raw = b"".join(chunks)
        finally:
            response.close()

        content_type = response.headers.get("Content-Type", "")
        match = re.search(r"charset=([^\s;]+)", content_type, re.I)
        encoding = match.group(1).strip("\"'") if match else None
        try:
            text = raw.decode(encoding or "utf-8", errors="replace")
        except LookupError:
            text = raw.decode("utf-8", errors="replace")
        history = [
            {
                "status": item.status_code,
                "url": item.url,
                "location": item.headers.get("Location", ""),
            }
            for item in response.history
        ]
        return HttpResult(
            status=response.status_code,
            url=response.url,
            headers=dict(response.headers),
            text=text,
            history=history,
        )
    except requests.RequestException as exc:
        raise NetError(f"{type(exc).__name__}: {one_line(exc, 200)}") from exc
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Library checks (PyPI + current environment)
# ---------------------------------------------------------------------------


def pypi_latest(package: str, timeout: float) -> tuple[str | None, str | None, str | None, int | None]:
    """Return (latest_version, error_kind, detail, http_status)."""
    try:
        result = http_request(
            "GET",
            f"https://pypi.org/pypi/{package}/json",
            headers={"Accept": "application/json"},
            timeout=timeout,
        )
    except NetError as exc:
        return None, "net", f"PyPI 조회 실패: {exc}", None
    if result.status != 200:
        return None, "net", f"PyPI HTTP {result.status}", result.status
    try:
        data = json.loads(result.text)
        version = data["info"]["version"]
        if not isinstance(version, str) or not version.strip():
            raise ValueError("info.version 비어 있음")
        return version.strip(), None, None, result.status
    except Exception as exc:  # noqa: BLE001
        return None, "shape", f"PyPI 응답 구조 이상: {type(exc).__name__}: {one_line(exc, 120)}", result.status


def check_library(
    platform_key: str,
    check_name: str,
    package: str,
    module: object,
    import_error: Exception | None,
    installed_version,
    required_attrs: tuple[str, ...],
    timeout: float,
) -> tuple[dict, dict]:
    started = time.monotonic()
    installed: str | None = None
    try:
        installed = installed_version(module) if module is not None else None
        installed = str(installed) if installed else None
    except Exception:  # noqa: BLE001
        installed = None

    latest, kind, pypi_detail, pypi_status = pypi_latest(package, timeout)
    versions = {"installed": installed, "latest": latest}

    if module is None:
        message = f"{package} import 실패: {type(import_error).__name__}: {import_error}"
        row = _row(
            platform_key,
            check_name,
            FAIL,
            message,
            error=message,
            started=started,
            extra={"installed": installed, "latest": latest},
        )
        return row, versions
    missing = [attr for attr in required_attrs if not hasattr(module, attr)]
    if missing:
        row = _row(
            platform_key,
            check_name,
            FAIL,
            f"{package} 모듈 API 누락: {', '.join(missing)}",
            started=started,
            extra={"installed": installed, "latest": latest},
        )
        return row, versions
    if installed is None:
        row = _row(
            platform_key,
            check_name,
            FAIL,
            f"{package} 버전 확인 실패 (import는 성공)",
            started=started,
            extra={"installed": installed, "latest": latest},
        )
        return row, versions
    if kind == "shape":
        row = _row(
            platform_key,
            check_name,
            FAIL,
            f"{package} {installed} import OK · {pypi_detail}",
            http_status=pypi_status,
            started=started,
            extra={"installed": installed, "latest": latest},
        )
        return row, versions
    if kind == "net":
        row = _row(
            platform_key,
            check_name,
            WARN,
            f"{package} {installed} import OK · {pypi_detail}",
            http_status=pypi_status,
            started=started,
            extra={"installed": installed, "latest": latest},
        )
        return row, versions
    if latest and latest != installed:
        row = _row(
            platform_key,
            check_name,
            WARN,
            f"{package} 설치 {installed} · PyPI 최신 {latest} (업데이트 있음)",
            http_status=pypi_status,
            started=started,
            extra={"installed": installed, "latest": latest},
        )
        return row, versions
    row = _row(
        platform_key,
        check_name,
        PASS,
        f"{package} {installed} · PyPI 최신 {latest} · import OK",
        http_status=pypi_status,
        started=started,
        extra={"installed": installed, "latest": latest},
    )
    return row, versions


def check_libraries(timeout: float) -> tuple[list[dict], dict]:
    rows: list[dict] = []
    versions: dict = {
        "python": platform.python_version(),
        "requests": getattr(requests, "__version__", None) if requests is not None else None,
    }

    def ytdlp_version(module) -> str | None:
        return getattr(getattr(module, "version", None), "__version__", None) or getattr(module, "__version__", None)

    def instaloader_version(module) -> str | None:
        return getattr(module, "__version__", None)

    row, info = check_library(
        "youtube", "library:yt-dlp", "yt-dlp", yt_dlp, YTDLP_IMPORT_ERROR,
        ytdlp_version, ("YoutubeDL",), timeout,
    )
    rows.append(row)
    versions["yt-dlp"] = info

    row, info = check_library(
        "instagram", "library:instaloader", "instaloader", instaloader, INSTALOADER_IMPORT_ERROR,
        instaloader_version, ("Instaloader", "Post"), timeout,
    )
    rows.append(row)
    versions["instaloader"] = info
    return rows, versions


# ---------------------------------------------------------------------------
# YouTube
# ---------------------------------------------------------------------------


class _YdlLogger:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def debug(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        self.messages.append(str(msg))

    def error(self, msg: str) -> None:
        self.messages.append(str(msg))


def probe_youtube(timeout: float) -> list[dict]:
    started = time.monotonic()
    if yt_dlp is None:
        return [
            _row(
                "youtube",
                "youtube:yt-dlp",
                FAIL,
                f"yt_dlp 모듈을 불러오지 못해 YouTube 검사를 실행할 수 없습니다 ({type(YTDLP_IMPORT_ERROR).__name__})",
                error=f"{type(YTDLP_IMPORT_ERROR).__name__}: {YTDLP_IMPORT_ERROR}",
                started=started,
            )
        ]
    last_warn: dict | None = None
    for label, url in YOUTUBE_SAMPLES:
        logger = _YdlLogger()
        options = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "noplaylist": True,
            "socket_timeout": timeout,
            "retries": 1,
            "extractor_retries": 1,
            "fragment_retries": 0,
            "cachedir": False,
            "logger": logger,
        }
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:  # noqa: BLE001
            message = one_line(str(exc), 300)
            lowered = message.lower()
            if any(hint in lowered for hint in YOUTUBE_BLOCK_HINTS):
                last_warn = _row(
                    "youtube",
                    "youtube:yt-dlp",
                    WARN,
                    f"{label}: 차단/네트워크로 추출 실패 ({message[:220]})",
                    error=f"{type(exc).__name__}: {message[:200]}",
                    started=started,
                )
                if any(hint in lowered for hint in YOUTUBE_SAMPLE_GONE_HINTS):
                    continue  # sample removed; try the next public video
                return [last_warn]
            return [
                _row(
                    "youtube",
                    "youtube:yt-dlp",
                    FAIL,
                    f"{label}: yt-dlp 추출 오류 ({type(exc).__name__}: {message[:260]})",
                    error=f"{type(exc).__name__}: {message[:200]}",
                    started=started,
                )
            ]
        if not isinstance(info, dict):
            return [
                _row(
                    "youtube",
                    "youtube:yt-dlp",
                    FAIL,
                    f"{label}: extract_info 결과 형식 이상 ({type(info).__name__})",
                    started=started,
                )
            ]
        formats = info.get("formats")
        if not isinstance(formats, list) or not formats:
            return [
                _row(
                    "youtube",
                    "youtube:yt-dlp",
                    FAIL,
                    f"{label}: formats 비어 있음 (추출 구조 변경)",
                    started=started,
                )
            ]
        fmt_dicts = [fmt for fmt in formats if isinstance(fmt, dict)]
        videos = [
            fmt
            for fmt in fmt_dicts
            if (fmt.get("vcodec") or "none") != "none" and (fmt.get("url") or fmt.get("format_id"))
        ]
        audios = [fmt for fmt in fmt_dicts if (fmt.get("acodec") or "none") != "none"]
        if not videos or not audios:
            return [
                _row(
                    "youtube",
                    "youtube:yt-dlp",
                    FAIL,
                    f"{label}: 포맷 구조 이상 (formats {len(fmt_dicts)}, video {len(videos)}, audio {len(audios)})",
                    started=started,
                )
            ]
        title = one_line(info.get("title") or "", 80)
        return [
            _row(
                "youtube",
                "youtube:yt-dlp",
                PASS,
                f"{label}: {title} · formats {len(fmt_dicts)} (video {len(videos)}, audio {len(audios)})",
                started=started,
                extra={"video_id": info.get("id"), "formats": len(fmt_dicts), "video": len(videos), "audio": len(audios)},
            )
        ]
    return [last_warn or _row("youtube", "youtube:yt-dlp", WARN, "샘플 영상 확인 불가", started=started)]


# ---------------------------------------------------------------------------
# RedNote (샤오홍슈 / Xiaohongshu)
# ---------------------------------------------------------------------------


def _parse_initial_state(html: str) -> tuple[dict | None, str | None]:
    match = re.search(r"window\.__INITIAL_STATE__\s*=\s*", html)
    if not match:
        return None, "missing_marker"
    fragment = html[match.end():].split("</script>", 1)[0].lstrip()
    fragment = re.sub(
        r'"(?:\\.|[^"\\])*"|\bundefined\b',
        lambda token: "null" if token.group() == "undefined" else token.group(),
        fragment,
    )
    try:
        state, _ = json.JSONDecoder().raw_decode(fragment)
    except Exception as exc:  # noqa: BLE001
        return None, f"json_error:{type(exc).__name__}"
    if not isinstance(state, dict):
        return None, "state_not_object"
    return state, None


def _rednote_note(state: dict, note_id: str) -> tuple[dict | None, str | None]:
    root = state.get("noteData")
    data = root.get("data") if isinstance(root, dict) else None
    mobile = data.get("noteData") if isinstance(data, dict) else None
    if isinstance(mobile, dict) and mobile:
        ident = mobile.get("noteId")
        if ident is None or str(ident).lower() == note_id:
            return mobile, "mobile"
    note_root = state.get("note")
    note_map = note_root.get("noteDetailMap") if isinstance(note_root, dict) else None
    entry = note_map.get(note_id) if isinstance(note_map, dict) else None
    desktop = entry.get("note") if isinstance(entry, dict) else None
    if isinstance(desktop, dict) and desktop:
        ident = desktop.get("noteId")
        if ident is None or str(ident).lower() == note_id:
            return desktop, "desktop"
    return None, None


def probe_rednote(timeout: float) -> list[dict]:
    started = time.monotonic()
    last_warn: dict | None = None
    headers = {
        "User-Agent": UA_IPHONE,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    for note_id in REDNOTE_SAMPLES:
        url = f"https://www.xiaohongshu.com/discovery/item/{note_id}"
        try:
            result = http_request("GET", url, headers=headers, timeout=timeout)
        except NetError as exc:
            return [
                _row("rednote", "rednote:discovery", WARN, f"네트워크 오류: {exc}", error=str(exc), started=started)
            ]
        path = urlsplit(result.url).path
        host = urlsplit(result.url).hostname or ""
        if result.status in (401, 403, 429) or result.status >= 500:
            return [
                _row(
                    "rednote",
                    "rednote:discovery",
                    WARN,
                    f"HTTP {result.status} 차단/요청 제한 (final={host}{path[:60]})",
                    http_status=result.status,
                    started=started,
                )
            ]
        if result.status == 404 or "/404/" in path or path.startswith("/login") or "website-login" in path:
            last_warn = _row(
                "rednote",
                "rednote:discovery",
                WARN,
                f"노트 {note_id[:8]}… 응답 없음/로그인 경로 (HTTP {result.status}, {path[:60]})",
                http_status=result.status,
                started=started,
            )
            continue
        if result.status != 200:
            return [
                _row(
                    "rednote",
                    "rednote:discovery",
                    WARN,
                    f"HTTP {result.status}",
                    http_status=result.status,
                    started=started,
                )
            ]
        html = result.text
        state, error = _parse_initial_state(html)
        if state is None:
            if error == "missing_marker":
                lowered = html.lower()
                if any(
                    marker in lowered
                    for marker in ("captcha", "verify", "安全验证", "验证码", "website-login", "login-container")
                ):
                    return [
                        _row(
                            "rednote",
                            "rednote:discovery",
                            WARN,
                            "캡차/로그인 페이지 응답 (SSR 상태 없음)",
                            http_status=result.status,
                            started=started,
                        )
                    ]
                return [
                    _row(
                        "rednote",
                        "rednote:discovery",
                        FAIL,
                        f"SSR __INITIAL_STATE__ 없음 (구조 변경) · {len(html)} bytes",
                        http_status=result.status,
                        started=started,
                    )
                ]
            return [
                _row(
                    "rednote",
                    "rednote:discovery",
                    FAIL,
                    f"SSR 상태 JSON 파싱 실패 ({error})",
                    http_status=result.status,
                    started=started,
                )
            ]
        note, route = _rednote_note(state, note_id)
        if note is None:
            if "noteData" not in state and "note" not in state:
                return [
                    _row(
                        "rednote",
                        "rednote:discovery",
                        FAIL,
                        "상태 JSON 스키마 변경 (noteData/note 키 없음)",
                        http_status=result.status,
                        started=started,
                    )
                ]
            if note_id in json.dumps(state, ensure_ascii=False) or note_id.lower() in html.lower():
                return [
                    _row(
                        "rednote",
                        "rednote:discovery",
                        FAIL,
                        f"노트 {note_id[:8]}… 경로 구조 변경 (noteData/noteDetailMap에서 미발견)",
                        http_status=result.status,
                        started=started,
                    )
                ]
            last_warn = _row(
                "rednote",
                "rednote:discovery",
                WARN,
                f"노트 {note_id[:8]}… 상태에 없음 (삭제/이동 추정)",
                http_status=result.status,
                started=started,
            )
            continue

        note_type = str(note.get("type") or "")
        video = note.get("video") if isinstance(note.get("video"), dict) else {}
        image_list = note.get("imageList") if isinstance(note.get("imageList"), list) else []
        if note_type == "video":
            if not video:
                return [
                    _row(
                        "rednote",
                        "rednote:discovery",
                        FAIL,
                        f"노트 {note_id[:8]}… video 필드 없음 (구조 변경)",
                        http_status=result.status,
                        started=started,
                    )
                ]
        elif not image_list and not video:
            return [
                _row(
                    "rednote",
                    "rednote:discovery",
                    FAIL,
                    f"노트 {note_id[:8]}… 미디어 필드 없음 (type={note_type or '?'})",
                    http_status=result.status,
                    started=started,
                )
            ]
        serialized = json.dumps(note, ensure_ascii=False)
        has_258 = bool(re.search(r'"streamTypes?"\s*:\s*(?:\[[^\]]*\b258\b|"?258\b)', serialized))
        detail = (
            f"노트 {note_id[:8]}… route={route} type={note_type or '?'} · state OK · "
            f"imageList {len(image_list)} · video {bool(video)} · streamType258 {'OK' if has_258 else '미발견'}"
        )
        status = PASS if (has_258 or not video) else WARN
        return [
            _row(
                "rednote",
                "rednote:discovery",
                status,
                detail,
                http_status=result.status,
                started=started,
                extra={"note_id": note_id, "route": route, "stream_type_258": has_258, "video": bool(video), "images": len(image_list)},
            )
        ]
    return [last_warn or _row("rednote", "rednote:discovery", WARN, "샘플 노트 확인 불가", started=started)]


# ---------------------------------------------------------------------------
# Twitter / X
# ---------------------------------------------------------------------------


def _x_syndication_token(tweet_id: str) -> str:
    """Mirror the public widget token: ((id/1e15)*PI).toString(36).replace(/(0+|\\.)/g,'')."""
    value = (float(tweet_id) / 1e15) * math.pi
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    whole = int(value)
    fraction = value - whole
    whole_part = ""
    while whole:
        whole_part = digits[whole % 36] + whole_part
        whole //= 36
    whole_part = whole_part or "0"
    frac_part = ""
    for _ in range(18):
        fraction *= 36
        digit = int(fraction)
        frac_part += digits[digit]
        fraction -= digit
    return re.sub(r"(0+|\.)", "", whole_part + "." + frac_part)


def _x_structure_problems(data: object) -> list[str]:
    if not isinstance(data, dict):
        return ["응답이 JSON 객체가 아님"]
    problems = []
    if not (data.get("id_str") or data.get("id")):
        problems.append("id 없음")
    text = data.get("text") if isinstance(data.get("text"), str) else None
    if text is None and isinstance(data.get("full_text"), str):
        text = data.get("full_text")
    if text is None:
        problems.append("text 없음")
    user = data.get("user") if isinstance(data.get("user"), dict) else None
    if user is None and isinstance(data.get("author"), dict):
        user = data.get("author")
    if not user or not (user.get("screen_name") or user.get("name")):
        problems.append("user 없음")
    return problems


def _x_oembed_probe(timeout: float) -> tuple[str, str]:
    try:
        result = http_request(
            "GET",
            "https://publish.twitter.com/oembed",
            params={"url": X_SAMPLE_URL},
            headers={"User-Agent": UA_DESKTOP, "Accept": "application/json"},
            timeout=timeout,
        )
    except NetError as exc:
        return WARN, f"네트워크 오류: {exc}"
    if result.status != 200:
        return WARN, f"HTTP {result.status}"
    try:
        data = json.loads(result.text)
    except Exception as exc:  # noqa: BLE001
        return FAIL, f"JSON 파싱 실패 ({type(exc).__name__})"
    if not isinstance(data, dict):
        return FAIL, "JSON 객체 아님"
    problems = []
    if not data.get("author_name"):
        problems.append("author_name 없음")
    html_snippet = data.get("html") if isinstance(data.get("html"), str) else ""
    if not html_snippet or "twitter-tweet" not in html_snippet:
        problems.append("html 없음")
    if problems:
        return FAIL, "구조 변경: " + ", ".join(problems)
    return PASS, f"author={data.get('author_name')}"


def probe_twitter(timeout: float) -> list[dict]:
    started = time.monotonic()
    token = _x_syndication_token(X_SAMPLE_ID)
    url = f"{X_SYNDICATION_URL}?{urlencode({'id': X_SAMPLE_ID, 'lang': 'en', 'token': token})}"
    try:
        result = http_request(
            "GET",
            url,
            headers={"User-Agent": UA_DESKTOP, "Accept": "application/json"},
            timeout=timeout,
        )
    except NetError as exc:
        return [
            _row("twitter", "twitter:syndication", WARN, f"네트워크 오류: {exc}", error=str(exc), started=started)
        ]
    if result.status == 200:
        try:
            data = json.loads(result.text)
        except Exception as exc:  # noqa: BLE001
            return [
                _row(
                    "twitter",
                    "twitter:syndication",
                    FAIL,
                    f"syndication JSON 파싱 실패 ({type(exc).__name__})",
                    http_status=result.status,
                    started=started,
                )
            ]
        if isinstance(data, dict) and data.get("error") and not data.get("text"):
            return [
                _row(
                    "twitter",
                    "twitter:syndication",
                    WARN,
                    f"syndication 오류 응답: {one_line(data.get('error'), 80)}",
                    http_status=result.status,
                    started=started,
                )
            ]
        problems = _x_structure_problems(data)
        if problems:
            return [
                _row(
                    "twitter",
                    "twitter:syndication",
                    FAIL,
                    "syndication 응답 구조 변경: " + ", ".join(problems),
                    http_status=result.status,
                    started=started,
                )
            ]
        return [
            _row(
                "twitter",
                "twitter:syndication",
                PASS,
                f"tweet {X_SAMPLE_ID} 공개 메타 구조 OK (id/text/user)",
                http_status=result.status,
                started=started,
            )
        ]
    if result.status in (401, 403, 404, 410, 429) or result.status >= 500:
        blocked = f"syndication HTTP {result.status}"
        fallback_status, fallback_detail = _x_oembed_probe(timeout)
        if fallback_status == PASS:
            return [
                _row(
                    "twitter",
                    "twitter:syndication",
                    WARN,
                    f"{blocked} (차단/제한 추정) · 공개 oEmbed 구조 OK ({fallback_detail})",
                    http_status=result.status,
                    started=started,
                )
            ]
        if fallback_status == FAIL:
            return [
                _row(
                    "twitter",
                    "twitter:syndication",
                    FAIL,
                    f"{blocked} · 공개 oEmbed 구조 이상: {fallback_detail}",
                    http_status=result.status,
                    started=started,
                )
            ]
        return [
            _row(
                "twitter",
                "twitter:syndication",
                WARN,
                f"{blocked} · 공개 oEmbed 확인 불가 ({fallback_detail})",
                http_status=result.status,
                started=started,
            )
        ]
    return [
        _row(
            "twitter",
            "twitter:syndication",
            WARN,
            f"syndication HTTP {result.status}",
            http_status=result.status,
            started=started,
        )
    ]


# ---------------------------------------------------------------------------
# TikTok
# ---------------------------------------------------------------------------


def probe_tiktok(timeout: float) -> list[dict]:
    rows: list[dict] = []

    # 1) public oEmbed
    started = time.monotonic()
    try:
        result = http_request(
            "GET",
            "https://www.tiktok.com/oembed",
            params={"url": TIKTOK_SAMPLE_URL},
            headers={"User-Agent": UA_DESKTOP, "Accept": "application/json"},
            timeout=timeout,
        )
        if result.status != 200:
            rows.append(
                _row(
                    "tiktok",
                    "tiktok:oembed",
                    WARN,
                    f"oEmbed HTTP {result.status}",
                    http_status=result.status,
                    started=started,
                )
            )
        else:
            try:
                data = json.loads(result.text)
            except Exception as exc:  # noqa: BLE001
                rows.append(
                    _row(
                        "tiktok",
                        "tiktok:oembed",
                        FAIL,
                        f"oEmbed JSON 파싱 실패 ({type(exc).__name__})",
                        http_status=result.status,
                        started=started,
                    )
                )
            else:
                problems: list[str] = []
                if not isinstance(data, dict):
                    problems.append("JSON 객체 아님")
                else:
                    if not str(data.get("provider_name") or "").lower().startswith("tiktok"):
                        problems.append("provider_name 없음")
                    if data.get("type") not in ("video", "photo"):
                        problems.append(f"type={data.get('type')!r}")
                    html_snippet = data.get("html") if isinstance(data.get("html"), str) else ""
                    product_id = str(data.get("embed_product_id") or "")
                    if not html_snippet or not (
                        "tiktok.com/player" in html_snippet
                        or TIKTOK_SAMPLE_ID in html_snippet
                        or product_id == TIKTOK_SAMPLE_ID
                    ):
                        problems.append("html/embed_product_id 없음")
                if problems:
                    rows.append(
                        _row(
                            "tiktok",
                            "tiktok:oembed",
                            FAIL,
                            "oEmbed 응답 구조 변경: " + ", ".join(problems),
                            http_status=result.status,
                            started=started,
                        )
                    )
                else:
                    rows.append(
                        _row(
                            "tiktok",
                            "tiktok:oembed",
                            PASS,
                            f"oEmbed 구조 OK (type={data.get('type')}, provider={data.get('provider_name')})",
                            http_status=result.status,
                            started=started,
                        )
                    )
    except NetError as exc:
        rows.append(
            _row("tiktok", "tiktok:oembed", WARN, f"네트워크 오류: {exc}", error=str(exc), started=started)
        )

    # 2) public web metadata
    started = time.monotonic()
    try:
        result = http_request(
            "GET",
            TIKTOK_SAMPLE_URL,
            headers={
                "User-Agent": UA_DESKTOP,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "en-US,en;q=0.9",
            },
            timeout=timeout,
        )
        if result.status != 200:
            rows.append(
                _row(
                    "tiktok",
                    "tiktok:web",
                    WARN,
                    f"웹 메타 HTTP {result.status}",
                    http_status=result.status,
                    started=started,
                )
            )
        else:
            match = re.search(
                r'<script[^>]+id=["\']__UNIVERSAL_DATA_FOR_REHYDRATION__["\'][^>]*>(.*?)</script>',
                result.text,
                re.S,
            )
            if not match:
                lowered = result.text[:20000].lower()
                if "captcha" in lowered or "verify" in lowered or "tiktok-verify" in lowered:
                    rows.append(
                        _row(
                            "tiktok",
                            "tiktok:web",
                            WARN,
                            "캡차/확인 페이지 응답",
                            http_status=result.status,
                            started=started,
                        )
                    )
                else:
                    rows.append(
                        _row(
                            "tiktok",
                            "tiktok:web",
                            FAIL,
                            "__UNIVERSAL_DATA_FOR_REHYDRATION__ 없음 (구조 변경)",
                            http_status=result.status,
                            started=started,
                        )
                    )
            else:
                try:
                    data = json.loads(match.group(1))
                except Exception as exc:  # noqa: BLE001
                    rows.append(
                        _row(
                            "tiktok",
                            "tiktok:web",
                            FAIL,
                            f"웹 메타 JSON 파싱 실패 ({type(exc).__name__})",
                            http_status=result.status,
                            started=started,
                        )
                    )
                else:
                    scope = data.get("__DEFAULT_SCOPE__") if isinstance(data, dict) else None
                    video_detail = scope.get("webapp.video-detail") if isinstance(scope, dict) else None
                    item = None
                    if isinstance(video_detail, dict):
                        item_info = video_detail.get("itemInfo")
                        if isinstance(item_info, dict) and isinstance(item_info.get("itemStruct"), dict):
                            item = item_info["itemStruct"]
                    if not isinstance(item, dict):
                        rows.append(
                            _row(
                                "tiktok",
                                "tiktok:web",
                                FAIL,
                                "__DEFAULT_SCOPE__.webapp.video-detail.itemInfo.itemStruct 없음 (구조 변경)",
                                http_status=result.status,
                                started=started,
                            )
                        )
                    else:
                        ident = str(item.get("id") or "")
                        video = item.get("video") if isinstance(item.get("video"), dict) else {}
                        media_markers = [
                            key for key in ("playAddr", "downloadAddr", "bitrateInfo", "PlayAddrStruct") if video.get(key)
                        ]
                        if ident and ident != TIKTOK_SAMPLE_ID:
                            rows.append(
                                _row(
                                    "tiktok",
                                    "tiktok:web",
                                    FAIL,
                                    f"video id 불일치 ({ident})",
                                    http_status=result.status,
                                    started=started,
                                )
                            )
                        elif not video or not media_markers:
                            rows.append(
                                _row(
                                    "tiktok",
                                    "tiktok:web",
                                    FAIL,
                                    "itemStruct.video 미디어 필드 없음 (구조 변경)",
                                    http_status=result.status,
                                    started=started,
                                )
                            )
                        else:
                            rows.append(
                                _row(
                                    "tiktok",
                                    "tiktok:web",
                                    PASS,
                                    f"web 메타 구조 OK (id={ident}, fields={','.join(media_markers)})",
                                    http_status=result.status,
                                    started=started,
                                )
                            )
    except NetError as exc:
        rows.append(
            _row("tiktok", "tiktok:web", WARN, f"네트워크 오류: {exc}", error=str(exc), started=started)
        )
    return rows


# ---------------------------------------------------------------------------
# Instagram
# ---------------------------------------------------------------------------

INSTAGRAM_WARN_EXCEPTIONS = {
    "LoginRequiredException",
    "LoginException",
    "BadCredentialsException",
    "TwoFactorAuthRequiredException",
    "TooManyRequestsException",
    "ConnectionException",
    "QueryReturnedNotFoundException",
    "QueryReturnedBadRequestException",
    "QueryReturnedForbiddenException",
    "ProfileNotExistsException",
    "PostChangedException",
    "PrivateProfileNotFollowedException",
    "IPhoneSupportDisabledException",
}


def probe_instagram(timeout: float) -> list[dict]:
    rows: list[dict] = []

    # 1) public oEmbed endpoint (no redirect following so login walls are visible)
    started = time.monotonic()
    try:
        result = http_request(
            "GET",
            "https://www.instagram.com/oembed/",
            params={"url": IG_SAMPLE_URL},
            headers={"User-Agent": UA_DESKTOP, "Accept": "application/json"},
            timeout=timeout,
            allow_redirects=False,
        )
        if result.status in (301, 302, 303, 307, 308):
            location = str(result.headers.get("Location") or "")
            if "login" in location.lower():
                rows.append(
                    _row(
                        "instagram",
                        "instagram:web",
                        WARN,
                        f"oEmbed 로그인 리다이렉트 (HTTP {result.status}, IP 차단 가능)",
                        http_status=result.status,
                        started=started,
                    )
                )
            else:
                rows.append(
                    _row(
                        "instagram",
                        "instagram:web",
                        WARN,
                        f"oEmbed 리다이렉트 (HTTP {result.status}) → {urlsplit(location).hostname or location[:60]}",
                        http_status=result.status,
                        started=started,
                    )
                )
        elif result.status == 200:
            try:
                data = json.loads(result.text)
            except Exception as exc:  # noqa: BLE001
                rows.append(
                    _row(
                        "instagram",
                        "instagram:web",
                        FAIL,
                        f"oEmbed JSON 파싱 실패 ({type(exc).__name__})",
                        http_status=result.status,
                        started=started,
                    )
                )
            else:
                problems: list[str] = []
                if not isinstance(data, dict):
                    problems.append("JSON 객체 아님")
                else:
                    if not data.get("author_name"):
                        problems.append("author_name 없음")
                    html_snippet = data.get("html") if isinstance(data.get("html"), str) else ""
                    if not html_snippet or "instagram" not in html_snippet.lower():
                        problems.append("html 없음")
                    if data.get("type") and data.get("type") not in ("rich", "photo", "video"):
                        problems.append(f"type={data.get('type')!r}")
                if problems:
                    rows.append(
                        _row(
                            "instagram",
                            "instagram:web",
                            FAIL,
                            "oEmbed 응답 구조 변경: " + ", ".join(problems),
                            http_status=result.status,
                            started=started,
                        )
                    )
                else:
                    rows.append(
                        _row(
                            "instagram",
                            "instagram:web",
                            PASS,
                            f"oEmbed 구조 OK (author={data.get('author_name')})",
                            http_status=result.status,
                            started=started,
                        )
                    )
        elif result.status == 429:
            rows.append(
                _row(
                    "instagram",
                    "instagram:web",
                    WARN,
                    "oEmbed 요청 제한 (HTTP 429)",
                    http_status=result.status,
                    started=started,
                )
            )
        else:
            rows.append(
                _row(
                    "instagram",
                    "instagram:web",
                    WARN,
                    f"oEmbed HTTP {result.status}",
                    http_status=result.status,
                    started=started,
                )
            )
    except NetError as exc:
        rows.append(
            _row("instagram", "instagram:web", WARN, f"네트워크 오류: {exc}", error=str(exc), started=started)
        )

    # 2) Instaloader anonymous module lookup
    started = time.monotonic()
    if instaloader is None:
        rows.append(
            _row(
                "instagram",
                "instagram:instaloader",
                FAIL,
                f"instaloader 모듈을 불러오지 못했습니다 ({type(INSTALOADER_IMPORT_ERROR).__name__})",
                error=f"{type(INSTALOADER_IMPORT_ERROR).__name__}: {INSTALOADER_IMPORT_ERROR}",
                started=started,
            )
        )
        return rows
    try:
        loader = instaloader.Instaloader(
            quiet=True,
            download_pictures=False,
            download_videos=False,
            download_video_thumbnails=False,
            download_comments=False,
            save_metadata=False,
            post_metadata_txt_pattern="",
            max_connection_attempts=1,
            request_timeout=timeout,
        )
        post = instaloader.Post.from_shortcode(loader.context, IG_SAMPLE_SHORTCODE)
        owner = getattr(post, "owner_username", None)
        rows.append(
            _row(
                "instagram",
                "instagram:instaloader",
                PASS,
                f"익명 조회 OK (shortcode={IG_SAMPLE_SHORTCODE}, owner={owner})",
                started=started,
            )
        )
    except Exception as exc:  # noqa: BLE001
        name = type(exc).__name__
        if name in INSTAGRAM_WARN_EXCEPTIONS:
            rows.append(
                _row(
                    "instagram",
                    "instagram:instaloader",
                    WARN,
                    f"익명 조회 차단/로그인 요구 ({name}: {one_line(exc, 160)})",
                    error=f"{name}: {str(exc)[:200]}",
                    started=started,
                )
            )
        else:
            rows.append(
                _row(
                    "instagram",
                    "instagram:instaloader",
                    FAIL,
                    f"Instaloader 파싱/모듈 오류 ({name}: {one_line(exc, 160)})",
                    error=f"{name}: {str(exc)[:200]}",
                    started=started,
                )
            )
    return rows


# ---------------------------------------------------------------------------
# Weverse
# ---------------------------------------------------------------------------


def probe_weverse(timeout: float) -> list[dict]:
    rows: list[dict] = []

    # 1) public main page
    started = time.monotonic()
    try:
        result = http_request(
            "GET",
            "https://weverse.io/",
            headers={"User-Agent": UA_DESKTOP, "Accept": "text/html,application/xhtml+xml"},
            timeout=timeout,
        )
        if result.status != 200:
            rows.append(
                _row(
                    "weverse",
                    "weverse:web",
                    WARN,
                    f"메인 페이지 HTTP {result.status}",
                    http_status=result.status,
                    started=started,
                )
            )
        else:
            title_match = re.search(r"<title[^>]*>(.*?)</title>", result.text, re.S | re.I)
            title = one_line(re.sub(r"<[^>]+>", "", title_match.group(1)), 80) if title_match else ""
            lowered = result.text.lower()
            shell_ok = "cdn-v2pstatic.weverse.io" in result.text and "weverse" in title.lower()
            if shell_ok:
                rows.append(
                    _row(
                        "weverse",
                        "weverse:web",
                        PASS,
                        f"메인 페이지 구조 OK (title={title})",
                        http_status=result.status,
                        started=started,
                    )
                )
            elif "access denied" in lowered or "captcha" in lowered:
                rows.append(
                    _row(
                        "weverse",
                        "weverse:web",
                        WARN,
                        "차단/캡차 페이지 응답",
                        http_status=result.status,
                        started=started,
                    )
                )
            else:
                rows.append(
                    _row(
                        "weverse",
                        "weverse:web",
                        FAIL,
                        "메인 페이지 앱 셸 마커 없음 (구조 변경)",
                        http_status=result.status,
                        started=started,
                    )
                )
    except NetError as exc:
        rows.append(
            _row("weverse", "weverse:web", WARN, f"네트워크 오류: {exc}", error=str(exc), started=started)
        )

    # 2) signed public artist API (same public appId/signing scheme yt-dlp uses)
    started = time.monotonic()
    try:
        api_path = (
            f"/community/v1.0/communityIdUrlPathByUrlPathArtistCode?keyword={WEVERSE_ARTIST}"
            f"&appId={WEVERSE_APP_ID}&language=en&os=WEB&platform=WEB&wpf=pc"
        )
        wmsgpad = int(time.time() * 1000)
        signature = hmac.new(
            WEVERSE_SIGNING_KEY, f"{api_path[:255]}{wmsgpad}".encode("utf-8"), hashlib.sha1
        ).digest()
        wmd = base64.b64encode(signature).decode("ascii")
        url = f"https://global.apis.naver.com/weverse/wevweb{api_path}&{urlencode({'wmsgpad': wmsgpad, 'wmd': wmd})}"
        result = http_request(
            "GET",
            url,
            headers={
                "User-Agent": UA_DESKTOP,
                "Accept": "application/json",
                "Origin": "https://weverse.io",
                "Referer": "https://weverse.io/",
                "WEV-device-Id": str(uuid.uuid4()),
            },
            timeout=timeout,
        )
        if result.status == 200:
            try:
                data = json.loads(result.text)
            except Exception as exc:  # noqa: BLE001
                rows.append(
                    _row(
                        "weverse",
                        "weverse:api",
                        FAIL,
                        f"아티스트 API JSON 파싱 실패 ({type(exc).__name__})",
                        http_status=result.status,
                        started=started,
                    )
                )
            else:
                community_id = data.get("communityId") if isinstance(data, dict) else None
                if community_id:
                    rows.append(
                        _row(
                            "weverse",
                            "weverse:api",
                            PASS,
                            f"아티스트 API 구조 OK ({WEVERSE_ARTIST} communityId={community_id})",
                            http_status=result.status,
                            started=started,
                        )
                    )
                else:
                    rows.append(
                        _row(
                            "weverse",
                            "weverse:api",
                            FAIL,
                            "아티스트 API 응답 구조 변경 (communityId 없음)",
                            http_status=result.status,
                            started=started,
                        )
                    )
        elif result.status in (401, 403, 429):
            message = ""
            try:
                data = json.loads(result.text)
                if isinstance(data, dict):
                    message = str(data.get("message") or data.get("errorCode") or "")
            except Exception:  # noqa: BLE001
                pass
            suffix = f": {one_line(message, 80)}" if message else ""
            rows.append(
                _row(
                    "weverse",
                    "weverse:api",
                    WARN,
                    f"아티스트 API 차단/인증 거부 (HTTP {result.status}{suffix})",
                    http_status=result.status,
                    started=started,
                )
            )
        else:
            rows.append(
                _row(
                    "weverse",
                    "weverse:api",
                    WARN,
                    f"아티스트 API HTTP {result.status}",
                    http_status=result.status,
                    started=started,
                )
            )
    except NetError as exc:
        rows.append(
            _row("weverse", "weverse:api", WARN, f"네트워크 오류: {exc}", error=str(exc), started=started)
        )
    return rows


# ---------------------------------------------------------------------------
# Orchestration, reporting, summary
# ---------------------------------------------------------------------------

def run_checks(timeout: float) -> tuple[list[dict], dict]:
    rows, versions = check_libraries(timeout)
    probes = (probe_youtube, probe_rednote, probe_twitter, probe_tiktok, probe_instagram, probe_weverse)
    for probe in probes:
        try:
            rows.extend(probe(timeout))
        except Exception as exc:  # noqa: BLE001 - one broken probe must not stop the rest
            platform_key = probe.__name__.removeprefix("probe_")
            message = f"프로브 실행 중 예외 ({type(exc).__name__}: {one_line(exc, 200)})"
            rows.append(
                _row(
                    platform_key,
                    f"{platform_key}:probe",
                    FAIL,
                    message,
                    error=f"{type(exc).__name__}: {exc}",
                )
            )
    return rows, versions


def summarize(rows: list[dict]) -> dict:
    summary = {PASS: 0, WARN: 0, FAIL: 0}
    for row in rows:
        summary[row["status"]] = summary.get(row["status"], 0) + 1
    return summary


def _run_url() -> str | None:
    server = os.environ.get("GITHUB_SERVER_URL")
    repository = os.environ.get("GITHUB_REPOSITORY")
    run_id = os.environ.get("GITHUB_RUN_ID")
    if server and repository and run_id:
        return f"{server}/{repository}/actions/runs/{run_id}"
    return os.environ.get("GITHUB_RUN_URL") or None


def build_reports(checks: list[dict], versions: dict, run_url: str | None) -> list[dict]:
    grouped: dict[str, list[dict]] = {}
    for row in checks:
        if row["status"] == FAIL:
            grouped.setdefault(row["platform"], []).append(row)
    reports: list[dict] = []
    for platform_key in [key for key in PLATFORMS if key in grouped]:
        pfx = PLATFORMS[platform_key]["pfx"]
        items = grouped[platform_key]
        detail = []
        for row in items:
            entry = {"check": row["check"], "status": row["status"], "detail": row["detail"]}
            if row.get("http_status") is not None:
                entry["http_status"] = row["http_status"]
            if row.get("error"):
                entry["error"] = row["error"]
            detail.append(entry)
        summary = "; ".join(f"{row['check']}: {one_line(row['detail'], 160)}" for row in items)
        message = f"[MDX Canary] {PLATFORMS[platform_key]['label']} 실패 {len(items)}건 — {summary}"
        if len(message) > 600:
            message = message[:597] + "..."
        report = {
            "platform": platform_key,
            "shortcut_name": REPORT_SHORTCUT,
            "version": REPORT_VERSION,
            "error_code": f"{pfx}-CANARY-901",
            "stage": REPORT_STAGE,
            "message": message,
            "debug": {"run_url": run_url, "versions": versions, "detail": detail},
        }
        reports.append(_fit_report(report))
    return reports


def _fit_report(payload: dict, limit: int = 15000) -> dict:
    """Keep the report comfortably under the inbox API's 16KB body limit."""

    def size() -> int:
        return len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    detail = payload["debug"]["detail"]
    while size() > limit and len(detail) > 1:
        detail.pop()
    while size() > limit and len(payload["message"]) > 120:
        payload["message"] = payload["message"][:-40] + "..."
    while size() > limit and detail and len(detail[0]["detail"]) > 120:
        detail[0]["detail"] = detail[0]["detail"][:120] + "..."
    return payload


def send_reports(reports: list[dict], timeout: float) -> list[dict]:
    results: list[dict] = []
    for report in reports:
        entry = {
            "platform": report["platform"],
            "error_code": report["error_code"],
            "sent": False,
            "http_status": None,
            "error": None,
        }
        if requests is None:
            entry["error"] = f"requests 모듈 없음: {REQUESTS_IMPORT_ERROR}"
            print(f"[WARN] 오류 제보 전송 실패 ({report['platform']}): {entry['error']}")
            results.append(entry)
            continue
        try:
            response = requests.post(
                REPORT_URL,
                json=report,
                headers={"Content-Type": "application/json", "User-Agent": UA_DESKTOP},
                timeout=(min(5.0, timeout), timeout),
            )
            entry["http_status"] = response.status_code
            if 200 <= response.status_code < 300:
                entry["sent"] = True
                try:
                    data = response.json()
                    if isinstance(data, dict) and data.get("id"):
                        entry["id"] = data["id"]
                except Exception:  # noqa: BLE001
                    pass
            else:
                entry["error"] = f"HTTP {response.status_code}: {one_line(response.text, 200)}"
                print(f"[WARN] 오류 제보 전송 실패 ({report['platform']}): {entry['error']}")
        except Exception as exc:  # noqa: BLE001 - reporting failure never breaks the probe
            entry["error"] = f"{type(exc).__name__}: {one_line(exc, 200)}"
            print(f"[WARN] 오류 제보 전송 실패 ({report['platform']}): {entry['error']}")
        results.append(entry)
    return results


def _display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in ("W", "F") else 1 for char in text)


def _truncate_width(text: str, limit: int) -> str:
    if _display_width(text) <= limit:
        return text
    out = ""
    width = 0
    for char in text:
        char_width = 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        if width + char_width > limit - 1:
            break
        out += char
        width += char_width
    return out + "…"


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _display_width(text))


def _md_cell(text: object) -> str:
    return one_line(text).replace("|", "\\|").replace("\n", " ")


def print_console(rows: list[dict], versions: dict, summary: dict, output_path: str, duration_s: float) -> None:
    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")
    print(f"MDX Canary Probe · {now}")
    ytdlp_info = versions.get("yt-dlp") or {}
    insta_info = versions.get("instaloader") or {}
    print(
        f"Python {versions.get('python')} · requests {versions.get('requests')} · "
        f"yt-dlp {ytdlp_info.get('installed')} (latest {ytdlp_info.get('latest')}) · "
        f"instaloader {insta_info.get('installed')} (latest {insta_info.get('latest')})"
    )
    print()
    headers = ["STATUS", "PLATFORM", "CHECK", "DETAIL"]
    table = [
        [row["status"], row["platform"], row["check"], _truncate_width(row["detail"], 150)]
        for row in rows
    ]
    widths = [
        max(_display_width(headers[idx]), *(_display_width(line[idx]) for line in table))
        for idx in range(len(headers))
    ]
    print("  ".join(_pad(headers[idx], widths[idx]) for idx in range(len(headers))).rstrip())
    print("  ".join("-" * widths[idx] for idx in range(len(headers))))
    for line in table:
        print("  ".join(_pad(line[idx], widths[idx]) for idx in range(len(headers))).rstrip())
    print()
    print(
        f"결과: PASS {summary[PASS]} · WARN {summary[WARN]} · FAIL {summary[FAIL]} · "
        f"{len(rows)}개 검사 · {duration_s:.1f}초"
    )
    print(f"결과 JSON: {output_path}")


def write_step_summary(
    rows: list[dict],
    versions: dict,
    summary: dict,
    duration_s: float,
    report_results: list[dict] | None,
) -> bool:
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if not target:
        return False
    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")
    ytdlp_info = versions.get("yt-dlp") or {}
    insta_info = versions.get("instaloader") or {}
    lines = [
        "## 🛰️ MDX Canary Probe",
        "",
        f"**{now}** · PASS {summary[PASS]} · WARN {summary[WARN]} · FAIL {summary[FAIL]} · "
        f"{len(rows)}개 검사 · {duration_s:.1f}초",
        "",
        "> PASS 정상 · WARN 차단/환경 제한(구조 변경 아님) · FAIL 구조 변경·추출 오류(오류 제보 전송)",
        "",
        "| 플랫폼 | 검사 | 상태 | 상세 |",
        "| --- | --- | --- | --- |",
    ]
    for row in rows:
        lines.append(
            f"| {_md_cell(row['platform'])} | {_md_cell(row['check'])} | "
            f"**{_md_cell(row['status'])}** | {_md_cell(row['detail'])} |"
        )
    lines += [
        "",
        f"- Python `{versions.get('python')}` · requests `{versions.get('requests')}`",
        f"- yt-dlp 설치 `{ytdlp_info.get('installed')}` / PyPI 최신 `{ytdlp_info.get('latest')}`",
        f"- instaloader 설치 `{insta_info.get('installed')}` / PyPI 최신 `{insta_info.get('latest')}`",
    ]
    if report_results:
        lines += ["", "### 오류 제보", ""]
        for item in report_results:
            if item.get("sent"):
                lines.append(
                    f"- `{item['platform']}` `{item['error_code']}`: 전송 성공 "
                    f"(HTTP {item.get('http_status')}, id={item.get('id', '-')})"
                )
            else:
                lines.append(
                    f"- `{item['platform']}` `{item['error_code']}`: 전송 실패 — {_md_cell(item.get('error') or '')}"
                )
    lines.append("")
    with open(target, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="MANDOO STUDIO MDX public canary smoke tests",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--report",
        dest="report",
        action="store_true",
        help="FAIL 항목이 있으면 minsol-os 오류 제보 API로 전송합니다",
    )
    parser.add_argument(
        "--no-report",
        dest="report",
        action="store_false",
        help="FAIL 사항을 제보하지 않습니다 (기본값)",
    )
    parser.set_defaults(report=False)
    parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="개별 네트워크 요청 타임아웃(초, 기본 15)",
    )
    parser.add_argument(
        "--output",
        default="canary_result.json",
        help="결과 JSON 저장 경로 (기본 canary_result.json)",
    )
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass

    started = time.monotonic()
    rows, versions = run_checks(max(1.0, float(args.timeout)))
    summary = summarize(rows)
    duration_s = time.monotonic() - started

    report_results: list[dict] | None = None
    if args.report and summary[FAIL] > 0:
        reports = build_reports(rows, versions, _run_url())
        report_results = send_reports(reports, max(1.0, float(args.timeout)))
    elif args.report:
        report_results = []

    result_payload = {
        "schema": 1,
        "tool": "MDX Canary Probe",
        "generated_at": datetime.now(KST).isoformat(timespec="seconds"),
        "ok": summary[FAIL] == 0,
        "summary": summary,
        "versions": versions,
        "checks": rows,
    }
    if report_results is not None:
        result_payload["reports"] = report_results

    output_path = Path(args.output)
    if output_path.parent and str(output_path.parent) not in ("", "."):
        output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(result_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    write_step_summary(rows, versions, summary, duration_s, report_results)
    print_console(rows, versions, summary, str(output_path), duration_s)
    return 1 if summary[FAIL] > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
