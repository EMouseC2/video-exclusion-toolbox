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
"""Unit tests for DV360 CSV parsing and Bid Manager query bodies."""

import datetime
import logging
import pathlib

import pytest
from dv360_common.auth import secret_version_name
from dv360_common.bidmanager import CHANNEL_GROUP_BYS
from dv360_common.bidmanager import FORBIDDEN_METRIC_TOKENS
from dv360_common.bidmanager import REPORT_METRICS
from dv360_common.bidmanager import VIDEO_GROUP_BYS
from dv360_common.bidmanager import build_query_body
from dv360_common.bidmanager import poll_for_done_report
from dv360_common.bidmanager import select_latest_done_report
from dv360_common.parsing import extract_channel_id
from dv360_common.parsing import extract_video_id
from dv360_common.parsing import parse_number
from dv360_common.parsing import parse_report_csv

_FIXTURES = (
    pathlib.Path(__file__).resolve().parents[2]
    / 'dv360_youtube_report_fetcher'
    / 'tests'
    / 'fixtures'
)


def _report(report_id, state, finish, path=''):
  return {
      'key': {'queryId': '1830460863', 'reportId': report_id},
      'metadata': {
          'status': {
              'state': state,
              'finishTime': finish,
              'googleCloudStoragePath': path,
          }
      },
  }


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        ('1,234', 1234),
        ('1,234.50', 1234.50),
        ('1.234,56', 1234.56),
        ('₺56.78', 56.78),
        ('TRY 12.5', 12.5),
        ('', 0),
        ('--', 0),
    ],
)
def test_parse_number_currency_and_separators(raw, expected):
  assert parse_number(raw) == expected


def test_extract_ids_and_keep_aggregate_rows():
  channel_id, unattributed = extract_channel_id(
      'www.youtube.com/channel/UC1111111111111111111111'
  )
  assert channel_id == 'UC1111111111111111111111'
  assert unattributed is False

  video_id, unattributed = extract_video_id('www.youtube.com/video/aaBbCcDdEe1')
  assert video_id == 'aaBbCcDdEe1'
  assert unattributed is False

  # youtube.com is 11 characters and must not be treated as a video id.
  video_id, unattributed = extract_video_id('youtube.com')
  assert video_id == ''
  assert unattributed is True

  video_id, unattributed = extract_video_id('')
  assert video_id == ''
  assert unattributed is True


def test_parse_channel_fixture_skips_footer_and_flags_unattributed():
  text = (_FIXTURES / 'channel_report_example.csv').read_text(encoding='utf-8')
  rows = parse_report_csv(text, 'channel', '6791933647', '2026-01-15T06:00:00+00:00')
  by_url = {row['channel_url']: row for row in rows}
  assert len(rows) == 4
  first = by_url['www.youtube.com/channel/UC1111111111111111111111']
  assert first['channel_id'] == 'UC1111111111111111111111'
  assert first['impressions'] == 1234
  assert first['revenue'] == 56.78
  assert first['currency'] == 'TRY'
  assert first['unattributed'] is False
  assert first['advertiser_id'] == '6791933647'
  missing = by_url['']
  assert missing['unattributed'] is True
  assert missing['channel_id'] == ''
  assert missing['channel_name'] == 'Missing Channel'
  aggregate = by_url['youtube.com']
  assert aggregate['unattributed'] is True
  assert aggregate['views'] == 2
  assert all('Report Time' not in row['channel_name'] for row in rows)


def test_parse_video_fixture_keeps_aggregate_and_skips_total():
  text = (_FIXTURES / 'video_report_example.csv').read_text(encoding='utf-8')
  rows = parse_report_csv(text, 'video', '6791933647', '2026-01-15T06:00:00+00:00')
  assert len(rows) == 5
  by_url = {row['placement_url']: row for row in rows}
  attributed = by_url['www.youtube.com/video/aaBbCcDdEe1']
  assert attributed['video_id'] == 'aaBbCcDdEe1'
  assert attributed['revenue'] == 1250.50
  assert attributed['unattributed'] is False
  watch = by_url['www.youtube.com/watch?v=zzYyXxWwVv0']
  assert watch['video_id'] == 'zzYyXxWwVv0'
  aggregate = by_url['youtube.com']
  assert aggregate['video_id'] == ''
  assert aggregate['unattributed'] is True
  assert aggregate['impressions'] == 500
  empty = by_url['']
  assert empty['unattributed'] is True
  assert empty['impressions'] == 3
  assert sum(row['impressions'] for row in rows) == 618


def test_unlabeled_total_row_is_dropped_and_does_not_double_metrics():
  """The live CSV total has empty currency and placement and equals the sum."""
  csv_text = """
Advertiser Currency,Placement (All),Impressions,Clicks,Revenue (Advertiser Currency),TrueView: Views
TRY,www.youtube.com/video/aaBbCcDdEe1,100,5,10,40
TRY,www.youtube.com/video/1234567890a,8,0,1,1
,,,108,5,11,41

Report Time: 2026/01/15 06:00 GMT
Date Range: 2025/12/16 to 2026/01/15
""".strip()
  rows = parse_report_csv(
      csv_text, 'video', '6791933647', '2026-01-15T06:00:00+00:00'
  )
  assert len(rows) == 2
  assert sum(row['impressions'] for row in rows) == 108
  assert all(row['currency'] == 'TRY' for row in rows)
  assert all(row['placement_url'] for row in rows)


def test_toplam_label_stops_the_report_before_metadata():
  csv_text = """
Advertiser Currency,Placement (All YouTube Channels),Placement Name (All YouTube Channels),Impressions,Clicks,Revenue (Advertiser Currency),TrueView: Views
TRY,www.youtube.com/channel/UC1111111111111111111111,Example,10,1,1,2
,Toplam,,10,1,1,2
Rapor Zamanı: 2026/01/15
""".strip()
  rows = parse_report_csv(
      csv_text, 'channel', '6791933647', '2026-01-15T06:00:00+00:00'
  )
  assert len(rows) == 1
  assert rows[0]['impressions'] == 10
  assert rows[0]['channel_id'] == 'UC1111111111111111111111'


def test_channel_names_do_not_truncate_the_report():
  """Names that used to match footer prefixes must not stop the parse.

  filtresizgunlugum starts with "filtre", Totally Handy starts with "total",
  and "karışık videolar(:" ends with a colon. Rows after them are real
  channels. The trailing metadata block is still dropped.
  """
  csv_text = """
Advertiser Currency,Placement (All YouTube Channels),Placement Name (All YouTube Channels),Impressions,Clicks,Revenue (Advertiser Currency),TrueView: Views
TRY,www.youtube.com/channel/UC1111111111111111111111,Example,10,1,1,2
TRY,www.youtube.com/channel/UC3333333333333333333333,filtresizgunlugum,20,2,2,3
TRY,www.youtube.com/channel/UC4444444444444444444444,Totally Handy,30,3,3,4
TRY,www.youtube.com/channel/UC5555555555555555555555,karışık videolar(:,40,4,4,5
TRY,www.youtube.com/channel/UC6666666666666666666666,After those names,50,5,5,6
TRY,www.youtube.com/channel/UC7777777777777777777777,Total,60,6,6,7
,,,210,21,21,27

Report Time: 2026/01/15 06:00 GMT
Date Range: 2025/12/16 to 2026/01/15
Group By: Advertiser Currency
MRC Accredited Metrics
Filter by: Advertiser ID
""".strip()
  rows = parse_report_csv(
      csv_text, 'channel', '6791933647', '2026-01-15T06:00:00+00:00'
  )
  by_name = {row['channel_name']: row for row in rows}
  assert set(by_name) == {
      'Example',
      'filtresizgunlugum',
      'Totally Handy',
      'karışık videolar(:',
      'After those names',
      'Total',
  }
  assert by_name['filtresizgunlugum']['impressions'] == 20
  assert by_name['Totally Handy']['impressions'] == 30
  assert by_name['karışık videolar(:']['impressions'] == 40
  assert by_name['After those names']['impressions'] == 50
  assert by_name['Total']['channel_id'] == 'UC7777777777777777777777'
  assert sum(row['impressions'] for row in rows) == 210
  assert all('Report Time' not in row['channel_name'] for row in rows)
  assert all('Date Range' not in row['channel_name'] for row in rows)
  assert all('Filter by' not in row['channel_name'] for row in rows)


def test_duplicate_placement_rows_are_summed():
  csv_text = """
Advertiser Currency,Placement (All),Impressions,Clicks,Revenue (Advertiser Currency),TrueView: Views
TRY,www.youtube.com/video/aaBbCcDdEe1,10,1,1.5,2
TRY,www.youtube.com/video/aaBbCcDdEe1,5,1,0.5,3
""".strip()
  rows = parse_report_csv(csv_text, 'video', '1', '2026-01-15T00:00:00+00:00')
  assert len(rows) == 1
  assert rows[0]['impressions'] == 15
  assert rows[0]['clicks'] == 2
  assert rows[0]['revenue'] == 2.0
  assert rows[0]['views'] == 5


def test_query_body_uses_verified_fields_and_daily_schedule():
  today = datetime.date(2026, 1, 15)
  channel = build_query_body(
      kind='channel',
      advertiser_id='6791933647',
      lookback_days=30,
      title='channels',
      today=today,
  )
  video = build_query_body(
      kind='video',
      advertiser_id='6791933647',
      lookback_days=30,
      title='placements',
      today=today,
  )
  assert channel['params']['type'] == 'YOUTUBE'
  assert channel['params']['groupBys'] == list(CHANNEL_GROUP_BYS)
  assert 'FILTER_ADVERTISER_CURRENCY' in channel['params']['groupBys']
  assert video['params']['groupBys'] == list(VIDEO_GROUP_BYS)
  assert channel['params']['metrics'] == list(REPORT_METRICS)
  assert video['params']['metrics'] == list(REPORT_METRICS)
  blob = str(channel) + str(video)
  for token in FORBIDDEN_METRIC_TOKENS:
    assert token not in blob
  assert channel['schedule']['frequency'] == 'DAILY'
  assert channel['params']['filters'] == [{
      'type': 'FILTER_ADVERTISER',
      'value': '6791933647',
  }]
  assert channel['metadata']['format'] == 'CSV'
  assert channel['metadata']['dataRange']['customStartDate'] == {
      'year': 2025,
      'month': 12,
      'day': 16,
  }


def test_select_latest_done_prefers_finish_time_and_target_id():
  older = _report('10', 'DONE', '2026-01-01T00:00:00Z', 'gs://bucket/old.csv')
  newer = _report('11', 'DONE', '2026-01-15T00:00:00Z', 'gs://bucket/new.csv')
  running = _report('12', 'RUNNING', '', '')
  chosen = select_latest_done_report([older, running, newer])
  assert chosen['key']['reportId'] == '11'
  targeted = select_latest_done_report(
      [older, newer], target_report_id='10'
  )
  assert targeted['key']['reportId'] == '10'
  assert select_latest_done_report([running]) is None


def test_poll_uses_exponential_backoff_then_returns_done():
  states = [
      [_report('9', 'RUNNING', '')],
      [_report('9', 'QUEUED', '')],
      [_report('9', 'DONE', '2026-01-15T00:00:00Z', 'https://storage.googleapis.com/b/r.csv?sig=secret')],
  ]

  def list_reports():
    return states.pop(0)

  sleeps = []
  chosen = poll_for_done_report(
      list_reports,
      target_report_id='9',
      max_attempts=5,
      base_delay_seconds=2,
      sleep_fn=sleeps.append,
      logger=logging.getLogger('test-poll'),
  )
  assert chosen['key']['reportId'] == '9'
  assert sleeps == [2, 4]


def test_poll_raises_when_report_failed():
  def list_reports():
    return [_report('3', 'FAILED', '')]

  with pytest.raises(RuntimeError, match='failed'):
    poll_for_done_report(
        list_reports,
        target_report_id='3',
        max_attempts=2,
        sleep_fn=lambda _seconds: None,
    )


def test_secret_version_name_accepts_short_and_full_ids():
  assert secret_version_name('dv360-sa-key', 'my-project') == (
      'projects/my-project/secrets/dv360-sa-key/versions/latest'
  )
  full = 'projects/p/secrets/dv360-sa-key/versions/3'
  assert secret_version_name(full, 'other') == full
  assert secret_version_name('projects/p/secrets/dv360-sa-key', 'other').endswith(
      '/versions/latest'
  )
