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

Priority, highest first: mustehcen, cocuk, kumar (Gemini gambling, not the
surname keyword), ulke (SAARC), a Turkish-only TV exemption, then the
Shorts-heavy drop. The four direct excludes ignore the Turkish exemption and
the Shorts rule. A keyword match on the name Kumar stays ``keyword``.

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

from vet_common.locale import south_asia_source

CONTENT_ALLOWLIST = frozenset({
    'turkish_tv_series',
    'tv',
    'documentary',
    'morning_show',
})
CONTENT_CLASSES = CONTENT_ALLOWLIST | frozenset({
    'mustehcen', 'kids', 'kumar', 'news', 'other',
})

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
Return JSON only:
{"content_class": "<label>", "is_turkish": true or false, "south_asia": true or false, "reason": "<one short sentence>"}.
Choose exactly one content_class, using this priority if more than one fits:
mustehcen, kids, kumar, turkish_tv_series, tv, documentary, morning_show, news, other.

mustehcen: sexual, pornographic, or other adult content. This beats every other label.
kids: the channel's own content is for children. This does not replace the YouTube made-for-kids flag.
kumar: gambling or betting content (bahis, casino, iddaa, betting tips). The Indian surname Kumar is not this label. Do not mark a channel kumar only because that word appears in a person's name.
turkish_tv_series: a TV series. Examples: Yargı, Karadayı, and host-led series such as Didem Arslan Yılmaz'la Vazgeçme. A crime word such as cinayet does not change a series into something else.
tv: other television programming that is not a series, a documentary, or a morning show.
documentary: a documentary (belgesel), including crime documentaries such as TLC Suç ve Araştırma.
morning_show: a morning or daytime TV show (sabah programı).
news: a news channel that is none of the above.
other: everything else.

is_turkish: true when the channel is a Turkish/domestic Turkey channel from its name, description, or language, even if the country field is empty. A foreign series or documentary is is_turkish false.
south_asia: true when the channel is from India, Pakistan, Bangladesh, Nepal, Sri Lanka, Bhutan, Maldives, or Afghanistan, or its language is one of hi, bn, ur, ta, te, ml, kn, mr, gu, pa, ne, si, ps or those scripts. Do not mark Arabic or Persian as south_asia only because of the Arabic script.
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


def _as_bool(value: object) -> bool:
  if isinstance(value, bool):
    return value
  if isinstance(value, str):
    return value.strip().lower() in {'1', 'true', 'yes', 'y'}
  return bool(value)


def is_turkish_channel(country: Optional[str], gemini_is_turkish: bool) -> bool:
  """TR from YouTube, or Gemini's reading of the name, description, and language."""
  if (country or '').strip().upper() == 'TR':
    return True
  return bool(gemini_is_turkish)


def decide_candidate(
    *,
    keyword_match: bool,
    made_for_kids: bool,
    content_class: Optional[str],
    manually_allowlisted_channel: bool,
    channel_video_type_value: Optional[str],
    country: str = '',
    default_language: str = '',
    text: str = '',
    gemini_is_turkish: bool = False,
    gemini_south_asia: bool = False,
) -> dict[str, Optional[str]]:
  """Applies the exclusion priority and returns included, reason, and hold_reason.

  ``reason`` is the sheet exclude_reason when the channel stays on the list.
  Direct excludes are mustehcen, cocuk, kumar, then ulke. A Turkish series,
  TV show, documentary, or morning show is held back only when the channel
  is Turkish. The Shorts drop does not apply to those four direct excludes.
  """
  turkish = is_turkish_channel(country, gemini_is_turkish)
  region = south_asia_source(
      country, default_language, text, gemini_south_asia
  )
  if content_class == 'mustehcen':
    return {'included': True, 'reason': 'mustehcen', 'hold_reason': None,
            'country_source': region}
  if made_for_kids or content_class == 'kids':
    return {'included': True, 'reason': 'cocuk', 'hold_reason': None,
            'country_source': region}
  if content_class == 'kumar':
    return {'included': True, 'reason': 'kumar', 'hold_reason': None,
            'country_source': region}
  if region:
    return {'included': True, 'reason': 'ulke', 'hold_reason': None,
            'country_source': region}
  local_tv = turkish and content_class in CONTENT_ALLOWLIST
  if keyword_match and local_tv:
    return {'included': False, 'reason': None, 'hold_reason': content_class,
            'country_source': None}
  if keyword_match and manually_allowlisted_channel:
    return {'included': False, 'reason': None, 'hold_reason': 'manual_allowlist',
            'country_source': None}
  if keyword_match and channel_video_type_value == 'Short':
    return {'included': False, 'reason': None, 'hold_reason': 'shorts',
            'country_source': None}
  if keyword_match:
    return {'included': True, 'reason': 'keyword', 'hold_reason': None,
            'country_source': None}
  return {'included': False, 'reason': None, 'hold_reason': None,
          'country_source': None}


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
  return {
      'content_class': label,
      'reason': reason,
      'is_turkish': _as_bool(payload.get('is_turkish')),
      'south_asia': _as_bool(payload.get('south_asia')),
  }


def build_classifier_prompt(
    title: str,
    description: str,
    topics: str,
    country: str = '',
    default_language: str = '',
) -> str:
  """Prompt for one channel. Description is truncated so a call stays small."""
  body = (description or '').strip()
  if len(body) > 4000:
    body = body[:4000]
  return (
      CLASSIFIER_PROMPT
      + '\nCountry: '
      + (country or '').strip()
      + '\nDefault language: '
      + (default_language or '').strip()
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
