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
"""Report fetcher tests. Bid Manager, GCS, and BigQuery are mocked."""

import datetime
import pathlib
from unittest import mock

from dv360_youtube_report_fetcher import main

_FIXTURES = pathlib.Path(__file__).resolve().parent / 'fixtures'


class _Exec:
  def __init__(self, payload):
    self._payload = payload

  def execute(self):
    return self._payload


class _Reports:
  def __init__(self, pages):
    self.pages = pages
    self.calls = 0

  def list(self, **kwargs):
    del kwargs
    page = self.pages[min(self.calls, len(self.pages) - 1)]
    self.calls += 1
    return _Exec(page)


class _Queries:
  def __init__(self, report_pages):
    self.report_api = _Reports(report_pages)
    self.run_calls = []
    self.create_calls = []

  def reports(self):
    return self.report_api

  def run(self, **kwargs):
    self.run_calls.append(kwargs)
    return _Exec({
        'key': {
            'queryId': kwargs['queryId'],
            'reportId': '900',
        }
    })

  def create(self, body=None):
    self.create_calls.append(body)
    return _Exec({'queryId': '555'})

  def list(self, **kwargs):
    del kwargs
    return _Exec({'queries': []})


class _Service:
  def __init__(self, report_pages):
    self.query_api = _Queries(report_pages)

  def queries(self):
    return self.query_api


def _done(query_id, report_id='42'):
  return {
      'reports': [{
          'key': {'queryId': query_id, 'reportId': report_id},
          'metadata': {
              'status': {
                  'state': 'DONE',
                  'finishTime': '2026-01-15T06:00:00Z',
                  'googleCloudStoragePath': (
                      f'https://storage.googleapis.com/bucket/{report_id}.csv'
                      '?X-Goog-Signature=do-not-log'
                  ),
              }
          },
      }]
  }


def _env(monkeypatch):
  monkeypatch.setenv('GOOGLE_CLOUD_PROJECT', 'example-project')
  monkeypatch.setenv('VID_EXCL_BIGQUERY_DATASET', 'video_exclusion_toolbox_dv360')
  monkeypatch.setenv('DV360_CREATE_QUERIES', 'false')
  monkeypatch.setenv('DV360_RUN_QUERY', 'false')
  monkeypatch.setenv(
      'VID_EXCL_YOUTUBE_CHANNEL_PUBSUB_TOPIC', 'vet-dv360-youtube-channel'
  )
  monkeypatch.setenv(
      'VID_EXCL_YOUTUBE_VIDEO_PUBSUB_TOPIC', 'vet-dv360-youtube-video'
  )


@mock.patch.object(main, 'publish_batch')
@mock.patch.object(main, 'upsert_ndjson_to_bq')
@mock.patch.object(main, 'get_existing_partition_ids', return_value=set())
def test_run_merges_latest_done_csv_without_calling_run(
    mock_existing, mock_upsert, mock_publish, monkeypatch
):
  del mock_existing
  _env(monkeypatch)
  channel_csv = (_FIXTURES / 'channel_report_example.csv').read_text(encoding='utf-8')
  video_csv = (_FIXTURES / 'video_report_example.csv').read_text(encoding='utf-8')
  downloads = [channel_csv, video_csv]

  def download(url, credentials):
    del credentials
    assert 'X-Goog-Signature' not in url or url.startswith('https://')
    return downloads.pop(0)

  service = _Service([
      _done('1830460863', '42'),
      _done('1830461518', '43'),
  ])
  counts = main.run(
      advertiser_id='6791933647',
      lookback_days=30,
      channel_query_id='1830460863',
      video_query_id='1830461518',
      bid_manager_service=service,
      credentials=mock.Mock(),
      bq_client=mock.Mock(),
      today=datetime.date(2026, 1, 15),
      download_fn=download,
  )
  assert counts == {'channel_rows': 4, 'video_rows': 5}
  assert service.query_api.run_calls == []
  assert service.query_api.create_calls == []
  assert mock_upsert.call_count == 2
  channel_call, video_call = mock_upsert.call_args_list
  assert channel_call.kwargs['table_name'] == 'dv360_report_channel'
  assert channel_call.kwargs['key_columns'] == [
      'advertiser_id',
      'currency',
      'channel_url',
  ]
  assert video_call.kwargs['table_name'] == 'dv360_report_video'
  assert video_call.kwargs['key_columns'] == [
      'advertiser_id',
      'currency',
      'placement_url',
  ]
  assert mock_publish.call_count == 2
  published = mock_publish.call_args_list[0].kwargs['messages'][0]
  assert published['advertiser_id'] == '6791933647'
  assert published['customer_id'] == '6791933647'
  assert published['date_partition'] == '2026-01-15'


def test_run_polls_after_queries_run(monkeypatch):
  _env(monkeypatch)
  monkeypatch.setenv('DV360_RUN_QUERY', 'true')
  pages = [
      {'reports': [{
          'key': {'queryId': '1830460863', 'reportId': '1'},
          'metadata': {'status': {'state': 'RUNNING'}},
      }]},
      {'reports': [{
          'key': {'queryId': '1830460863', 'reportId': '900'},
          'metadata': {'status': {'state': 'QUEUED'}},
      }]},
      {'reports': [{
          'key': {'queryId': '1830460863', 'reportId': '900'},
          'metadata': {
              'status': {
                  'state': 'DONE',
                  'finishTime': '2026-01-15T07:00:00Z',
                  'googleCloudStoragePath': 'https://storage.googleapis.com/b/c.csv',
              }
          },
      }]},
      {'reports': [{
          'key': {'queryId': '1830461518', 'reportId': '2'},
          'metadata': {'status': {'state': 'RUNNING'}},
      }]},
      {'reports': [{
          'key': {'queryId': '1830461518', 'reportId': '900'},
          'metadata': {
              'status': {
                  'state': 'DONE',
                  'finishTime': '2026-01-15T07:01:00Z',
                  'googleCloudStoragePath': 'https://storage.googleapis.com/b/v.csv',
              }
          },
      }]},
  ]
  channel_csv = (_FIXTURES / 'channel_report_example.csv').read_text(encoding='utf-8')
  video_csv = (_FIXTURES / 'video_report_example.csv').read_text(encoding='utf-8')
  downloads = [channel_csv, video_csv]
  sleeps = []
  service = _Service(pages)
  with mock.patch.object(main, 'upsert_ndjson_to_bq'  ), mock.patch.object(
      main,
      'get_existing_partition_ids',
      return_value={
          'UC1111111111111111111111',
          'UC2222222222222222222222',
          'aaBbCcDdEe1',
          '1234567890a',
          'zzYyXxWwVv0',
      },
  ), mock.patch.object(main, 'publish_batch') as mock_publish:
    main.run(
        advertiser_id='6791933647',
        lookback_days=7,
        channel_query_id='1830460863',
        video_query_id='1830461518',
        bid_manager_service=service,
        credentials=mock.Mock(),
        bq_client=mock.Mock(),
        today=datetime.date(2026, 1, 15),
        sleep_fn=sleeps.append,
        download_fn=lambda url, credentials: downloads.pop(0),
    )
  assert len(service.query_api.run_calls) == 2
  assert service.query_api.run_calls[0]['body']['dataRange']['range'] == 'CUSTOM_DATES'
  metrics = str(service.query_api.run_calls)
  assert 'MEDIA_COST' not in metrics
  assert 'TOTAL_CONVERSIONS' not in metrics
  assert sleeps[:2] == [2.0, 4.0]
  # Existing ids mean nothing is net-new, so YouTube fetchers are not pinged.
  mock_publish.assert_not_called()


def test_create_queries_builds_daily_youtube_query(monkeypatch):
  _env(monkeypatch)
  monkeypatch.setenv('DV360_CREATE_QUERIES', 'true')
  created_pages = [
      {'reports': []},
      {'reports': [{
          'key': {'queryId': '555', 'reportId': '900'},
          'metadata': {
              'status': {
                  'state': 'DONE',
                  'finishTime': '2026-01-15T08:00:00Z',
                  'googleCloudStoragePath': 'https://storage.googleapis.com/b/new.csv',
              }
          },
      }]},
  ]
  # Channel query is created (empty list, then the new report). Video id is set,
  # so only the channel side creates. Provide enough pages for both list calls.
  pages = created_pages + [
      {'reports': [{
          'key': {'queryId': '1830461518', 'reportId': '43'},
          'metadata': {
              'status': {
                  'state': 'DONE',
                  'finishTime': '2026-01-15T08:00:00Z',
                  'googleCloudStoragePath': 'https://storage.googleapis.com/b/v.csv',
              }
          },
      }]}
  ]
  channel_csv = (_FIXTURES / 'channel_report_example.csv').read_text(encoding='utf-8')
  video_csv = (_FIXTURES / 'video_report_example.csv').read_text(encoding='utf-8')
  downloads = [channel_csv, video_csv]
  service = _Service(pages)
  with mock.patch.object(main, 'upsert_ndjson_to_bq'), mock.patch.object(
      main, 'get_existing_partition_ids', return_value=set()
  ), mock.patch.object(main, 'publish_batch'):
    main.run(
        advertiser_id='6791933647',
        lookback_days=30,
        channel_query_id='',
        video_query_id='1830461518',
        bid_manager_service=service,
        credentials=mock.Mock(),
        bq_client=mock.Mock(),
        today=datetime.date(2026, 1, 15),
        sleep_fn=lambda _seconds: None,
        download_fn=lambda url, credentials: downloads.pop(0),
    )
  assert len(service.query_api.create_calls) == 1
  created = service.query_api.create_calls[0]
  assert created['schedule']['frequency'] == 'DAILY'
  assert created['params']['type'] == 'YOUTUBE'
  assert created['params']['metrics'] == [
      'METRIC_IMPRESSIONS',
      'METRIC_CLICKS',
      'METRIC_REVENUE_ADVERTISER',
      'METRIC_TRUEVIEW_VIEWS',
  ]
  assert 'METRIC_MEDIA_COST' not in created['params']['metrics']
  assert 'METRIC_TOTAL_CONVERSIONS' not in created['params']['metrics']
