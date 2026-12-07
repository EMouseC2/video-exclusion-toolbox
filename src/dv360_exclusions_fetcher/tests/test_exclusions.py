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
"""Exclusions fetcher tests. The DV360 client is a mock and only list() is used."""

from unittest import mock

from dv360_exclusions_fetcher import main


class _Exec:
  def __init__(self, payload):
    self.payload = payload

  def execute(self):
    return self.payload


class _ListOnly:
  """Records list() calls and fails if any write method is used."""

  def __init__(self, pages):
    self.pages = list(pages)
    self.calls = []
    self.write_calls = []

  def list(self, **kwargs):
    self.calls.append(kwargs)
    payload = self.pages.pop(0)
    return _Exec(payload)

  def create(self, **kwargs):
    self.write_calls.append(('create', kwargs))
    raise AssertionError('exclusions fetcher must not create targeting options')

  def patch(self, **kwargs):
    self.write_calls.append(('patch', kwargs))
    raise AssertionError('exclusions fetcher must not patch targeting options')

  def delete(self, **kwargs):
    self.write_calls.append(('delete', kwargs))
    raise AssertionError('exclusions fetcher must not delete targeting options')


class _Assigned:
  def __init__(self, api):
    self.api = api

  def assignedTargetingOptions(self):
    return self.api


class _Targeting:
  def __init__(self, api):
    self.api = api

  def targetingTypes(self):
    return _Assigned(self.api)


class _Advertisers:
  def __init__(self, api):
    self.api = api

  def advertisers(self):
    return _Targeting(self.api)


def test_negative_options_only():
  options = [
      {
          'targetingType': 'TARGETING_TYPE_YOUTUBE_CHANNEL',
          'assignedTargetingOptionId': '1',
          'inheritance': 'NOT_INHERITED',
          'youtubeChannelDetails': {
              'channelId': 'UC1111111111111111111111',
              'negative': True,
          },
      },
      {
          'targetingType': 'TARGETING_TYPE_YOUTUBE_CHANNEL',
          'youtubeChannelDetails': {
              'channelId': 'UC2222222222222222222222',
              'negative': False,
          },
      },
      {
          'targetingType': 'TARGETING_TYPE_YOUTUBE_VIDEO',
          'assignedTargetingOptionId': '9',
          'youtubeVideoDetails': {
              'videoId': 'aaBbCcDdEe1',
              'negative': True,
          },
      },
  ]
  rows = main.exclusion_records_from_options(
      options, '6791933647', '2026-01-15T00:00:00+00:00'
  )
  assert [(row['exclusion_type'], row['entity_id']) for row in rows] == [
      ('YOUTUBE_CHANNEL', 'UC1111111111111111111111'),
      ('YOUTUBE_VIDEO', 'aaBbCcDdEe1'),
  ]
  assert all(row['negative'] is True for row in rows)


def test_run_lists_both_types_and_does_not_write(monkeypatch):
  monkeypatch.setenv('GOOGLE_CLOUD_PROJECT', 'example-project')
  monkeypatch.setenv('VID_EXCL_BIGQUERY_DATASET', 'video_exclusion_toolbox_dv360')
  api = _ListOnly([
      {
          'assignedTargetingOptions': [{
              'targetingType': 'TARGETING_TYPE_YOUTUBE_CHANNEL',
              'assignedTargetingOptionId': '1',
              'youtubeChannelDetails': {
                  'channelId': 'UC1111111111111111111111',
                  'negative': True,
              },
          }],
          'nextPageToken': 'page-2',
      },
      {'assignedTargetingOptions': []},
      {
          'assignedTargetingOptions': [{
              'targetingType': 'TARGETING_TYPE_YOUTUBE_VIDEO',
              'assignedTargetingOptionId': '9',
              'youtubeVideoDetails': {
                  'videoId': 'aaBbCcDdEe1',
                  'negative': True,
              },
          }],
      },
  ])
  bq = mock.Mock()
  with mock.patch.object(main, 'upsert_ndjson_to_bq', return_value=2) as upsert:
    written = main.run(
        advertiser_id='6791933647',
        display_video_service=_Advertisers(api),
        bq_client=bq,
    )
  assert written == 2
  assert api.write_calls == []
  kinds = [call['targetingType'] for call in api.calls]
  assert kinds == [
      'TARGETING_TYPE_YOUTUBE_CHANNEL',
      'TARGETING_TYPE_YOUTUBE_CHANNEL',
      'TARGETING_TYPE_YOUTUBE_VIDEO',
  ]
  assert api.calls[1]['pageToken'] == 'page-2'
  delete_query = bq.query.call_args.args[0]
  assert 'DELETE FROM' in delete_query
  assert 'dv360_exclusions' in delete_query
  upsert.assert_called_once()
  assert upsert.call_args.kwargs['key_columns'] == [
      'advertiser_id',
      'exclusion_type',
      'entity_id',
  ]
