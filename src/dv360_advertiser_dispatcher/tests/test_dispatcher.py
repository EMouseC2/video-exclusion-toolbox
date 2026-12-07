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
"""Dispatcher tests. Sheets and Pub/Sub are mocked."""

import json
from unittest import mock

import flask
from dv360_advertiser_dispatcher import main


def test_parse_advertiser_rows_skips_disabled_and_header():
  rows = [
      ['advertiser_id', 'status', 'lookback_days', 'channel_query_id', 'video_query_id'],
      ['6791933647', 'Enabled', '30', '1830460863', '1830461518'],
      ['111', 'Disabled', '7', '', ''],
      ['222'],
  ]
  configs = main.parse_advertiser_rows(
      rows=rows,
      default_lookback_days=14,
      default_channel_query_id='default-channel',
      default_video_query_id='default-video',
      sheet_id='sheet-1',
  )
  assert configs == [
      {
          'sheet_id': 'sheet-1',
          'advertiser_id': '6791933647',
          'lookback_days': 30,
          'channel_query_id': '1830460863',
          'video_query_id': '1830461518',
      },
      {
          'sheet_id': 'sheet-1',
          'advertiser_id': '222',
          'lookback_days': 14,
          'channel_query_id': 'default-channel',
          'video_query_id': 'default-video',
      },
  ]


def test_advertisers_from_env(monkeypatch):
  monkeypatch.setenv('DV360_ADVERTISER_IDS', '6791933647, 222-333')
  monkeypatch.setenv('DV360_LOOKBACK_DAYS', '14')
  monkeypatch.setenv('DV360_CHANNEL_QUERY_ID', '1830460863')
  monkeypatch.setenv('DV360_VIDEO_QUERY_ID', '1830461518')
  configs = main.advertisers_from_env(sheet_id='')
  assert [item['advertiser_id'] for item in configs] == ['6791933647', '222333']
  assert configs[0]['lookback_days'] == 14
  assert configs[0]['channel_query_id'] == '1830460863'


@mock.patch.object(main, 'publish_batch')
@mock.patch.object(main, '_read_sheet_rows')
def test_run_reads_sheet_range_and_publishes(mock_rows, mock_publish, monkeypatch):
  monkeypatch.setenv('GOOGLE_CLOUD_PROJECT', 'example-project')
  monkeypatch.setenv('VET_DV360_ADVERTISER_TOPIC', 'vet-dv360-advertiser')
  monkeypatch.setenv('DV360_LOOKBACK_DAYS', '30')
  mock_rows.return_value = [
      ['6791933647', 'Enabled', '30', '1830460863', '1830461518'],
  ]
  count = main.run(sheet_id='sheet-1')
  assert count == 1
  mock_rows.assert_called_once_with('sheet-1')
  messages = mock_publish.call_args.kwargs['messages']
  assert messages[0]['advertiser_id'] == '6791933647'
  assert mock_publish.call_args.kwargs['topic_id'] == 'vet-dv360-advertiser'


@mock.patch.object(main, 'publish_batch')
def test_http_without_sheet_uses_env(mock_publish, monkeypatch):
  monkeypatch.setenv('GOOGLE_CLOUD_PROJECT', 'example-project')
  monkeypatch.setenv('VET_DV360_ADVERTISER_TOPIC', 'vet-dv360-advertiser')
  monkeypatch.setenv('DV360_ADVERTISER_IDS', '6791933647')
  monkeypatch.setenv('DV360_LOOKBACK_DAYS', '30')
  monkeypatch.delenv('DV360_CONFIG_SHEET_ID', raising=False)
  app = flask.Flask(__name__)
  with app.test_request_context(json={}):
    response = main.main(flask.request)
  body = json.loads(response.get_data(as_text=True))
  assert response.status_code == 200
  assert body['advertisers'] == 1
  mock_publish.assert_called_once()
