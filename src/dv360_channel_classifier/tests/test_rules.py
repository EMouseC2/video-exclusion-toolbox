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
"""Rules, duration parsing, and mocked /shorts HTTP checks."""

import urllib.error
import urllib.request

from dv360_channel_classifier import rules


def test_duration_parser():
  assert rules.parse_iso8601_duration('PT1M30S') == 90
  assert rules.parse_iso8601_duration('PT3M') == 180
  assert rules.parse_iso8601_duration('PT3M1S') == 181
  assert rules.parse_iso8601_duration('PT1H') == 3600
  assert rules.parse_iso8601_duration('PT0S') == 0
  assert rules.parse_iso8601_duration('') is None
  assert rules.parse_iso8601_duration('not-a-duration') is None


def test_video_type_thresholds():
  assert rules.channel_video_type(0.7) == 'Short'
  assert rules.channel_video_type(0.69) == 'Hibrit'
  assert rules.channel_video_type(0.3) == 'Video'
  assert rules.channel_video_type(0.31) == 'Hibrit'
  assert rules.channel_video_type(None) is None


def test_kids_override_allowlist_and_shorts():
  decision = rules.decide_candidate(
      keyword_match=False,
      made_for_kids=True,
      content_class='turkish_tv_series',
      manually_allowlisted_channel=True,
      channel_video_type_value='Short',
      country='TR',
  )
  assert decision['included'] is True
  assert decision['reason'] == 'cocuk'
  assert decision['hold_reason'] is None


def test_series_with_keyword_is_held_back_only_for_turkish_channels():
  """cinayet in a Turkish series does not make it a candidate."""
  decision = rules.decide_candidate(
      keyword_match=True,
      made_for_kids=False,
      content_class='turkish_tv_series',
      manually_allowlisted_channel=False,
      channel_video_type_value='Video',
      country='TR',
  )
  assert decision['included'] is False
  assert decision['hold_reason'] == 'turkish_tv_series'
  foreign = rules.decide_candidate(
      keyword_match=True,
      made_for_kids=False,
      content_class='turkish_tv_series',
      manually_allowlisted_channel=False,
      channel_video_type_value='Video',
      country='US',
  )
  assert foreign['included'] is True
  assert foreign['reason'] == 'keyword'


def test_documentary_and_morning_show_are_held_back_for_turkish_channels():
  for label in ('documentary', 'morning_show', 'tv'):
    decision = rules.decide_candidate(
        keyword_match=True,
        made_for_kids=False,
        content_class=label,
        manually_allowlisted_channel=False,
        channel_video_type_value='Hibrit',
        gemini_is_turkish=True,
    )
    assert decision['hold_reason'] == label


def test_kumar_match_stays_when_class_is_other():
  decision = rules.decide_candidate(
      keyword_match=True,
      made_for_kids=False,
      content_class='other',
      manually_allowlisted_channel=False,
      channel_video_type_value='Video',
  )
  assert decision['included'] is True
  assert decision['reason'] == 'keyword'


def test_shorts_channel_is_held_unless_kids():
  held = rules.decide_candidate(
      keyword_match=True,
      made_for_kids=False,
      content_class='news',
      manually_allowlisted_channel=False,
      channel_video_type_value='Short',
  )
  assert held['hold_reason'] == 'shorts'
  kept = rules.decide_candidate(
      keyword_match=True,
      made_for_kids=True,
      content_class='news',
      manually_allowlisted_channel=False,
      channel_video_type_value='Short',
  )
  assert kept['reason'] == 'cocuk'
  assert kept['included'] is True


def test_manual_title_allowlist():
  assert rules.manually_allowlisted(
      'UC123', 'Yargı', ['yargı', 'UCother']
  )
  decision = rules.decide_candidate(
      keyword_match=True,
      made_for_kids=False,
      content_class='other',
      manually_allowlisted_channel=True,
      channel_video_type_value='Video',
  )
  assert decision['hold_reason'] == 'manual_allowlist'


def test_prompt_names_the_examples_and_keeps_kumar():
  prompt = rules.build_classifier_prompt(
      'Yargı', 'Bir cinayet dizisi', 'Television'
  )
  assert 'Yargı' in prompt
  assert 'cinayet' in prompt
  assert 'TLC Suç ve Araştırma' in prompt
  assert 'kumar' in prompt
  assert 'surname' in prompt
  assert 'is_turkish' in prompt
  assert 'mustehcen' in prompt
  assert 'Bir cinayet dizisi' in prompt


def test_parse_content_class():
  parsed = rules.parse_content_class(
      '```json\n{"content_class":"documentary","reason":"belgesel",'
      '"is_turkish": true, "south_asia": false}\n```'
  )
  assert parsed == {
      'content_class': 'documentary',
      'reason': 'belgesel',
      'is_turkish': True,
      'south_asia': False,
  }
  assert rules.parse_content_class('{"content_class":"nope"}') is None


def test_long_video_skips_the_shorts_url():
  calls = []

  def fetch(video_id):
    calls.append(video_id)
    return 200, '', ''

  samples = rules.classify_videos(
      [
          {'video_id': 'longvideo01', 'duration': 181},
          {'video_id': 'shortvideo1', 'duration': 30},
      ],
      fetch=fetch,
      workers=1,
  )
  assert calls == ['shortvideo1']
  by_id = {sample['video_id']: sample for sample in samples}
  assert by_id['longvideo01']['is_short'] is False
  assert by_id['longvideo01']['short_detection'] == 'duration'
  assert by_id['shortvideo1']['is_short'] is True
  assert by_id['shortvideo1']['short_detection'] == 'shorts_url'


def test_redirect_to_watch_is_a_video():
  def fetch(video_id):
    del video_id
    return 302, 'https://www.youtube.com/watch?v=abcdefghijk', ''

  samples = rules.classify_videos(
      [{'video_id': 'abcdefghijk', 'duration': 20}],
      fetch=fetch,
      workers=1,
  )
  assert samples[0]['is_short'] is False
  assert samples[0]['short_detection'] == 'shorts_url'


def test_retry_then_success_and_exhausted_fallback():
  slept = []

  def flaky(video_id):
    del video_id
    flaky.n += 1
    if flaky.n == 1:
      return 429, '', ''
    return 200, '', '<html></html>'

  flaky.n = 0
  kind = rules.check_shorts_url(
      'abcdefghijk', flaky, retries=3, sleep=slept.append, backoff=0.25
  )
  assert kind == 'short'
  assert slept == [0.25]

  def blocked(video_id):
    del video_id
    return 429, '', ''

  samples = rules.classify_videos(
      [{'video_id': 'blockedvide', 'duration': 15}],
      fetch=blocked,
      workers=1,
      retries=2,
      sleep=lambda _seconds: None,
      backoff=0,
  )
  assert samples[0]['is_short'] is True
  assert samples[0]['short_detection'] == 'duration_fallback'


def test_consent_page_falls_back_to_duration():
  def fetch(video_id):
    del video_id
    return 200, '', 'Before you continue to YouTube'

  samples = rules.classify_videos(
      [{'video_id': 'consentvid1', 'duration': 40}],
      fetch=fetch,
      workers=1,
  )
  assert samples[0]['short_detection'] == 'duration_fallback'


def test_fallback_share():
  def fetch(video_id):
    del video_id
    return 429, '', ''

  samples = rules.classify_videos(
      [
          {'video_id': 'longvideo01', 'duration': 181},
          {'video_id': 'blockedvide', 'duration': 20},
      ],
      fetch=fetch,
      workers=1,
      retries=1,
      sleep=lambda _seconds: None,
  )
  summary = rules.rollup_samples(samples)
  assert summary['sampled_videos'] == 2
  assert summary['shorts_count'] == 1
  assert summary['fallback_share'] == 0.5
  assert summary['channel_video_type'] == 'Hibrit'
  assert summary['duration_count'] == 1


class _Headers(dict):
  def get(self, key, default=None):
    return super().get(key, default)


class _Response:
  def __init__(self, status, location='', body=b''):
    self.status = status
    self.headers = _Headers({'Location': location})
    self._body = body
    self.closed = False

  def read(self, _size):
    return self._body

  def getcode(self):
    return self.status

  def close(self):
    self.closed = True

  def __enter__(self):
    return self

  def __exit__(self, *_exc):
    self.close()


class _Opener:
  def __init__(self, responses):
    self.responses = list(responses)
    self.requests = []

  def open(self, request, timeout=None):
    del timeout
    self.requests.append((request.get_method(), request.full_url))
    status, location, body = self.responses.pop(0)
    if status == 405:
      raise urllib.error.HTTPError(
          request.full_url, 405, 'Method Not Allowed', _Headers(), None
      )
    return _Response(status, location, body)


def test_probe_does_not_follow_redirect_and_tries_get_after_head():
  opener = _Opener([
      (405, '', b''),
      (302, 'https://www.youtube.com/watch?v=abcdefghijk', b''),
  ])
  status, location, body = rules.probe_shorts_url(
      'abcdefghijk', opener, timeout=1
  )
  assert status == 302
  assert '/watch' in location
  assert body == ''
  assert opener.requests[0][0] == 'HEAD'
  assert opener.requests[1][0] == 'GET'
  assert opener.requests[0][1] == (
      'https://www.youtube.com/shorts/abcdefghijk'
  )
  assert rules.interpret_shorts_response(status, location, body) == 'video'


def test_ssl_and_timeout_retry_then_fall_back():
  import ssl

  slept = []

  def fetch(_video_id):
    fetch.n += 1
    raise ssl.SSLError('handshake timed out')

  fetch.n = 0
  kind = rules.check_shorts_url(
      'abcdefghijk', fetch, retries=3, sleep=slept.append, backoff=0.5
  )
  assert kind == 'fallback'
  assert fetch.n == 3
  assert slept == [0.5, 1.0]


def test_one_video_error_does_not_drop_the_next():
  def fetch(video_id):
    if video_id == 'badvideo000':
      raise TimeoutError('read timed out')
    return 200, '', '<html></html>'

  samples = rules.classify_videos(
      [
          {'video_id': 'badvideo000', 'duration': 20},
          {'video_id': 'goodvideo00', 'duration': 20},
      ],
      fetch=fetch,
      workers=1,
      retries=1,
      sleep=lambda _seconds: None,
      backoff=0,
  )
  by_id = {sample['video_id']: sample for sample in samples}
  assert by_id['badvideo000']['short_detection'] == 'duration_fallback'
  assert by_id['goodvideo00']['short_detection'] == 'shorts_url'
  assert by_id['goodvideo00']['is_short'] is True


def test_circuit_breaker_stops_http_after_consecutive_failures():
  breaker = rules.ShortsCircuitBreaker(limit=2)
  calls = []

  def fetch(video_id):
    calls.append(video_id)
    raise ConnectionError('reset')

  samples = rules.classify_videos(
      [{'video_id': f'video{index:07d}', 'duration': 12} for index in range(4)],
      fetch=fetch,
      workers=1,
      retries=1,
      sleep=lambda _seconds: None,
      backoff=0,
      breaker=breaker,
  )
  assert breaker.open
  assert len(calls) == 2
  assert all(
      sample['short_detection'] == 'duration_fallback' for sample in samples
  )


def test_direct_excludes_beat_turkish_exemption_and_shorts():
  adult = rules.decide_candidate(
      keyword_match=False,
      made_for_kids=False,
      content_class='mustehcen',
      manually_allowlisted_channel=True,
      channel_video_type_value='Short',
      country='TR',
  )
  assert adult['reason'] == 'mustehcen'
  gambling = rules.decide_candidate(
      keyword_match=True,
      made_for_kids=False,
      content_class='kumar',
      manually_allowlisted_channel=False,
      channel_video_type_value='Short',
      country='TR',
  )
  assert gambling['reason'] == 'kumar'
  assert gambling['hold_reason'] is None
  region = rules.decide_candidate(
      keyword_match=True,
      made_for_kids=False,
      content_class='turkish_tv_series',
      manually_allowlisted_channel=False,
      channel_video_type_value='Video',
      country='IN',
      gemini_is_turkish=True,
  )
  assert region['reason'] == 'ulke'
  assert region['country_source'] == 'snippet'
  language = rules.decide_candidate(
      keyword_match=False,
      made_for_kids=False,
      content_class='other',
      manually_allowlisted_channel=False,
      channel_video_type_value='Video',
      default_language='hi-IN',
      text='नमस्ते',
  )
  assert language['reason'] == 'ulke'
  assert language['country_source'] == 'language'
  guessed = rules.decide_candidate(
      keyword_match=False,
      made_for_kids=False,
      content_class='news',
      manually_allowlisted_channel=False,
      channel_video_type_value='Video',
      gemini_south_asia=True,
  )
  assert guessed['reason'] == 'ulke'
  assert guessed['country_source'] == 'gemini'


def test_connect_and_read_timeouts_are_separate():
  conn = rules._TimeoutHTTPSConnection(
      'www.youtube.com', connect_timeout=5, read_timeout=10
  )
  assert conn.timeout == 5
  assert conn._read_timeout == 10


def test_probe_reads_a_short_body_on_get_200():
  opener = _Opener([
      (200, '', b''),
      (200, '', b'<html>ok</html>'),
  ])
  status, _location, body = rules.probe_shorts_url('shortvideoid', opener)
  assert status == 200
  assert 'ok' in body
  assert [method for method, _url in opener.requests] == ['HEAD', 'GET']
