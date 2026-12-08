# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Pure rules for channel exclusion candidates.

Kids (YouTube ``madeForKids``) always stay on the candidate list. A content
class of turkish_tv_series, documentary, or morning_show, a manual allowlist
hit, or a Shorts-heavy channel removes a keyword match. Kids overrides those
holds.

Short detection is not a YouTube Data API field. A video longer than
``max_seconds`` (default 180) is a Video and is not checked further. A shorter
video is checked with an unofficial request to
``https://www.youtube.com/shorts/{video_id}`` that does not follow redirects:
HTTP 200 means Short, a 3xx to ``/watch`` means Video. If that check is
blocked or fails, the duration heuristic is used and the video is recorded as
``duration_fallback``.
"""

import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional, Sequence

CONTENT_ALLOWLIST = frozenset({
    'turkish_tv_series',
    'documentary',
    'morning_show',
})
CONTENT_CLASSES = CONTENT_ALLOWLIST | frozenset({'news', 'kids', 'other'})

SHORT_DETECTION_URL = 'shorts_url'
SHORT_DETECTION_DURATION = 'duration'
SHORT_DETECTION_FALLBACK = 'duration_fallback'

_DURATION_RE = re.compile(
    r'^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$',
    re.IGNORECASE,
)
_CONSENT_MARKERS = (
    'consent.youtube.com',
    'consent.google.com',
    'before you continue',
)
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
CONNECT_TIMEOUT_SECONDS = 5
READ_TIMEOUT_SECONDS = 10
SHORTS_HTTP_FAILURE_LIMIT = 20
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

CLASSIFIER_PROMPT = """Classify this YouTube channel for an advertising exclusion review.
Return JSON only: {"content_class": "<label>", "reason": "<one short sentence>"}.
content_class must be exactly one of: turkish_tv_series, documentary, morning_show, news, kids, other.

turkish_tv_series: a Turkish TV series (türk dizisi). Examples: Yargı, Karadayı, and host-led series such as Didem Arslan Yılmaz'la Vazgeçme. A crime word in the description, including cinayet, does not change a series into something else.
documentary: a documentary channel (belgesel), including crime documentaries such as TLC Suç ve Araştırma.
morning_show: a morning or daytime TV show (sabah programı).
news: a news channel that is none of the three above.
kids: the channel's own content is for children. This label does not replace the YouTube made-for-kids flag.
other: everything else.

Do not treat the exclusion keyword kumar as a content class. Classify the channel, not the keyword that matched it.
"""


def parse_iso8601_duration(value: Optional[str]) -> Optional[int]:
  """Returns seconds for a YouTube ``PT#H#M#S`` duration, or None."""
  if not value:
    return None
  match = _DURATION_RE.fullmatch(str(value).strip())
  if not match:
    return None
  hours = int(match.group(1) or 0)
  minutes = int(match.group(2) or 0)
  seconds = int(match.group(3) or 0)
  return hours * 3600 + minutes * 60 + seconds


def channel_video_type(
    ratio: Optional[float],
    short_at: float = 0.7,
    video_at: float = 0.3,
) -> Optional[str]:
  """Maps a shorts ratio to Short, Video, or Hibrit."""
  if ratio is None:
    return None
  if ratio >= short_at:
    return 'Short'
  if ratio <= video_at:
    return 'Video'
  return 'Hibrit'


def manually_allowlisted(
    channel_id: Optional[str],
    title: Optional[str],
    tokens: Sequence[str],
) -> bool:
  """True when the id or the title equals an allowlist entry, case-insensitively."""
  wanted = {item.strip().lower() for item in tokens if item and item.strip()}
  if not wanted:
    return False
  if (channel_id or '').strip().lower() in wanted:
    return True
  return (title or '').strip().lower() in wanted


def decide_candidate(
    *,
    keyword_match: bool,
    made_for_kids: bool,
    content_class: Optional[str],
    manually_allowlisted_channel: bool,
    channel_video_type_value: Optional[str],
) -> dict[str, Optional[str]]:
  """Applies the priority rules and returns included, reason, and hold_reason.

  ``made_for_kids`` wins over the content allowlist, the manual allowlist, and
  a Shorts-heavy channel. Those holds apply only to keyword matches.
  """
  if made_for_kids:
    return {
        'included': True,
        'reason': 'made_for_kids',
        'hold_reason': None,
    }
  if keyword_match and content_class in CONTENT_ALLOWLIST:
    return {
        'included': False,
        'reason': None,
        'hold_reason': content_class,
    }
  if keyword_match and manually_allowlisted_channel:
    return {
        'included': False,
        'reason': None,
        'hold_reason': 'manual_allowlist',
    }
  if keyword_match and channel_video_type_value == 'Short':
    return {
        'included': False,
        'reason': None,
        'hold_reason': 'shorts',
    }
  if keyword_match:
    return {'included': True, 'reason': 'keyword', 'hold_reason': None}
  return {'included': False, 'reason': None, 'hold_reason': None}


def parse_content_class(text: Optional[str]) -> Optional[dict[str, str]]:
  """Parses a Gemini JSON object into a known content class."""
  if not text:
    return None
  raw = text.strip()
  if raw.startswith('```'):
    raw = re.sub(r'^```(?:json)?', '', raw, flags=re.IGNORECASE).strip()
    raw = re.sub(r'```$', '', raw).strip()
  try:
    payload = json.loads(raw)
  except json.JSONDecodeError:
    match = re.search(r'\{.*\}', raw, re.DOTALL)
    if not match:
      return None
    try:
      payload = json.loads(match.group(0))
    except json.JSONDecodeError:
      return None
  if not isinstance(payload, dict):
    return None
  label = str(payload.get('content_class') or '').strip().lower()
  if label not in CONTENT_CLASSES:
    return None
  reason = str(payload.get('reason') or '').strip()[:500]
  return {'content_class': label, 'reason': reason}


def build_classifier_prompt(
    title: str,
    description: str,
    topics: str,
) -> str:
  """Prompt for one channel. Description is truncated so a call stays small."""
  body = (description or '').strip()
  if len(body) > 4000:
    body = body[:4000]
  return (
      CLASSIFIER_PROMPT
      + '\nChannel title: '
      + (title or '').strip()
      + '\nTopics: '
      + (topics or '').strip()
      + '\nDescription:\n'
      + body
  )


def interpret_shorts_response(
    status: int,
    location: str = '',
    body: str = '',
) -> str:
  """Maps an HTTP result to short, video, fallback, or retry.

  Redirects are not followed. ``short`` and ``video`` both mean the unofficial
  ``/shorts`` URL answered (``shorts_url``). ``fallback`` means use duration.
  """
  loc = (location or '').lower()
  text = (body or '').lower()
  if any(marker in loc or marker in text for marker in _CONSENT_MARKERS):
    return 'fallback'
  if status in _RETRY_STATUSES:
    return 'retry'
  if status in _REDIRECT_STATUSES:
    if '/watch' in loc:
      return 'video'
    if '/shorts/' in loc:
      return 'short'
    return 'fallback'
  if status == 200:
    return 'short'
  return 'fallback'


class ShortsCircuitBreaker:
  """Stops /shorts HTTP after too many failures in a row.

  A successful URL answer resets the count. Long videos that never call HTTP
  do not count. Once open, the rest of the run uses the duration heuristic.
  """

  def __init__(self, limit: int = SHORTS_HTTP_FAILURE_LIMIT):
    self.limit = max(int(limit), 1)
    self.consecutive = 0
    self.open = False
    self._lock = threading.Lock()

  def note(self, http_failed: bool) -> None:
    with self._lock:
      if self.open:
        return
      if http_failed:
        self.consecutive += 1
        if self.consecutive >= self.limit:
          self.open = True
      else:
        self.consecutive = 0


class _TimeoutHTTPSConnection(http.client.HTTPSConnection):
  """TCP and TLS use the connect timeout. The later read uses the read timeout."""

  def __init__(self, host, connect_timeout=CONNECT_TIMEOUT_SECONDS,
               read_timeout=READ_TIMEOUT_SECONDS, **kwargs):
    self._connect_timeout = connect_timeout
    self._read_timeout = read_timeout
    kwargs['timeout'] = connect_timeout
    super().__init__(host, **kwargs)

  def connect(self):
    super().connect()
    if self.sock is not None:
      self.sock.settimeout(self._read_timeout)


class _TimeoutHTTPSHandler(urllib.request.HTTPSHandler):
  def __init__(self, connect_timeout, read_timeout):
    super().__init__()
    self._connect_timeout = connect_timeout
    self._read_timeout = read_timeout

  def https_open(self, req):
    def factory(host, **kwargs):
      kwargs.pop('timeout', None)
      return _TimeoutHTTPSConnection(
          host,
          connect_timeout=self._connect_timeout,
          read_timeout=self._read_timeout,
          **kwargs,
      )

    return self.do_open(factory, req)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
  """Returns the 3xx response instead of requesting the Location URL."""

  def redirect_request(self, req, fp, code, msg, headers, newurl):
    del req, fp, code, msg, headers, newurl
    return None

  def http_error_302(self, req, fp, code, msg, headers):
    del req, code, msg
    return fp

  http_error_301 = http_error_303 = http_error_307 = http_error_302
  http_error_308 = http_error_302


def no_redirect_opener(
    connect_timeout: float = CONNECT_TIMEOUT_SECONDS,
    read_timeout: float = READ_TIMEOUT_SECONDS,
) -> urllib.request.OpenerDirector:
  return urllib.request.build_opener(
      _NoRedirect(),
      _TimeoutHTTPSHandler(connect_timeout, read_timeout),
  )


def probe_shorts_url(
    video_id: str,
    opener: urllib.request.OpenerDirector,
    timeout: float = 10,
) -> tuple[int, str, str]:
  """HEAD, then GET if needed. Does not follow redirects."""
  url = f'https://www.youtube.com/shorts/{video_id}'
  headers = {
      'User-Agent': 'vet-dv360-channel-classifier',
      'Accept': 'text/html',
  }
  for method in ('HEAD', 'GET'):
    request = urllib.request.Request(url, method=method, headers=headers)
    try:
      response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as err:
      if err.code == 405 and method == 'HEAD':
        continue
      location = ''
      if err.headers is not None:
        location = err.headers.get('Location', '') or ''
      return err.code, location, ''
    try:
      status = int(getattr(response, 'status', None) or response.getcode())
      header_map = getattr(response, 'headers', None)
      location = ''
      if header_map is not None:
        location = header_map.get('Location', '') or ''
      if status in _REDIRECT_STATUSES:
        return status, location, ''
      if status == 405 and method == 'HEAD':
        continue
      body = ''
      if method == 'GET' and status == 200:
        raw = response.read(8192)
        try:
          body = raw.decode('utf-8')
        except UnicodeDecodeError:
          body = ''
      if status == 200 and method == 'HEAD':
        continue
      return status, location, body
    finally:
      close = getattr(response, 'close', None)
      if close:
        close()
  return 0, '', ''


def check_shorts_url(
    video_id: str,
    fetch: Callable[[str], tuple[int, str, str]],
    retries: int = 3,
    sleep: Callable[[float], None] = time.sleep,
    backoff: float = 0.5,
) -> str:
  """Returns short, video, or fallback after retries on 429 and 5xx."""
  delay = backoff
  attempts = max(retries, 1)
  for attempt in range(attempts):
    try:
      status, location, body = fetch(video_id)
    except OSError:
      # SSL handshake, timeout, ConnectionError, and URLError.
      kind = 'retry'
    else:
      kind = interpret_shorts_response(status, location, body)
    if kind != 'retry':
      return kind
    if attempt + 1 < attempts:
      sleep(delay)
      delay = delay * 2 if delay else 0.5
  return 'fallback'


def _fallback_sample(video: dict) -> dict:
  """At or under the short limit, with no usable /shorts answer."""
  return {
      'video_id': video['video_id'],
      'duration_seconds': int(video['duration']),
      'is_short': True,
      'short_detection': SHORT_DETECTION_FALLBACK,
  }


def classify_videos(
    videos: Sequence[dict],
    *,
    fetch: Callable[[str], tuple[int, str, str]],
    max_seconds: int = 180,
    workers: int = 4,
    retries: int = 3,
    sleep: Callable[[float], None] = time.sleep,
    backoff: float = 0.5,
    breaker: Optional[ShortsCircuitBreaker] = None,
) -> list[dict]:
  """Labels each video. Duration above ``max_seconds`` does not call ``fetch``.

  A fetch error becomes ``duration_fallback`` for that video. It does not
  raise. After ``breaker`` opens, later videos skip HTTP and use duration.
  """
  results: list[dict] = []
  pending: list[dict] = []
  for video in videos:
    duration = video.get('duration')
    if duration is None:
      continue
    if int(duration) > max_seconds:
      results.append({
          'video_id': video['video_id'],
          'duration_seconds': int(duration),
          'is_short': False,
          'short_detection': SHORT_DETECTION_DURATION,
      })
      continue
    pending.append(video)

  def _one(video: dict) -> dict:
    if breaker is not None and breaker.open:
      return _fallback_sample(video)
    try:
      kind = check_shorts_url(
          video['video_id'],
          fetch,
          retries=retries,
          sleep=sleep,
          backoff=backoff,
      )
    except Exception:  # pylint: disable=broad-exception-caught
      kind = 'fallback'
    if kind == 'short':
      is_short = True
      detection = SHORT_DETECTION_URL
      if breaker is not None:
        breaker.note(False)
    elif kind == 'video':
      is_short = False
      detection = SHORT_DETECTION_URL
      if breaker is not None:
        breaker.note(False)
    else:
      is_short = True
      detection = SHORT_DETECTION_FALLBACK
      if breaker is not None:
        breaker.note(True)
    return {
        'video_id': video['video_id'],
        'duration_seconds': int(video['duration']),
        'is_short': is_short,
        'short_detection': detection,
    }

  if not pending:
    return results
  if workers <= 1 or len(pending) == 1:
    results.extend(_one(video) for video in pending)
    return results
  with ThreadPoolExecutor(max_workers=max(workers, 1)) as pool:
    results.extend(pool.map(_one, pending))
  return results


def rollup_samples(
    samples: Sequence[dict],
    short_at: float = 0.7,
    video_at: float = 0.3,
) -> dict:
  """Channel-level shorts ratio, type, and the share that used the fallback."""
  total = len(samples)
  shorts = sum(1 for sample in samples if sample.get('is_short'))
  fallback = sum(
      1
      for sample in samples
      if sample.get('short_detection') == SHORT_DETECTION_FALLBACK
  )
  url_checks = sum(
      1
      for sample in samples
      if sample.get('short_detection') == SHORT_DETECTION_URL
  )
  duration_long = sum(
      1
      for sample in samples
      if sample.get('short_detection') == SHORT_DETECTION_DURATION
  )
  ratio = (shorts / total) if total else None
  return {
      'sampled_videos': total,
      'shorts_count': shorts,
      'shorts_ratio': ratio,
      'channel_video_type': channel_video_type(ratio, short_at, video_at),
      'duration_fallback_count': fallback,
      'shorts_url_count': url_checks,
      'duration_count': duration_long,
      'fallback_share': (fallback / total) if total else None,
  }
