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
"""Mocked tests for the advertiser YouTube-channel excluder."""

import io
import json
from argparse import Namespace
from unittest import mock

import pytest
from dv360_excluder import plan
from dv360_excluder.__main__ import apply_channels
from dv360_excluder.__main__ import rollback
from dv360_excluder.__main__ import run

_NEW = 'UC' + 'a' * 22
_OLD = 'UC' + 'b' * 22
_OTHER = 'UC' + 'c' * 22


def _option(channel_id: str, option_id: str, negative: bool = True) -> dict:
  return {
      'targetingType': plan.TARGETING_TYPE,
      'assignedTargetingOptionId': option_id,
      'youtubeChannelDetails': {
          'channelId': channel_id,
          'negative': negative,
      },
  }


def test_parse_keeps_uc_ids_and_reports_invalid():
  text = 'channel_id\n' + _NEW + '\nnot-a-channel\n' + _NEW + '\n'
  valid, invalid = plan.parse_channel_csv(text)
  assert valid == [_NEW]
  assert invalid == ['not-a-channel']


def test_plan_skips_existing_negatives_and_builds_body():
  to_add = plan.ids_to_add([_NEW, _OLD], {_OLD})
  assert to_add == [_NEW]
  body = plan.create_edit_body(to_add)
  assert body['createRequests'][0]['targetingType'] == plan.TARGETING_TYPE
  option = body['createRequests'][0]['assignedTargetingOptions'][0]
  assert option['youtubeChannelDetails'] == {
      'channelId': _NEW,
      'negative': True,
  }
  assert plan.negative_channel_ids([
      _option(_OLD, '11'),
      _option(_OTHER, '12', negative=False),
  ]) == {_OLD}


def test_other_advertiser_is_rejected_before_any_call():
  service = mock.Mock()
  args = Namespace(
      advertiser='111',
      csv_file=io.StringIO('channel_id\n' + _NEW + '\n'),
      batch_size=100,
      apply=False,
      dry_run=True,
      log_csv='',
      rollback='',
      secret_id='dv360-3gen-automations',
      project='p',
  )
  with pytest.raises(plan.AdvertiserNotAllowed):
    run(args, service=service)
  service.advertisers.assert_not_called()


def test_dry_run_lists_and_does_not_edit():
  service = mock.Mock()
  service.advertisers.return_value.targetingTypes.return_value.assignedTargetingOptions.return_value.list.return_value.execute.return_value = {
      'assignedTargetingOptions': [_option(_OLD, '11')],
  }
  args = Namespace(
      advertiser='6791933647',
      csv_file=io.StringIO(
          'channel_id\n' + _NEW + '\n' + _OLD + '\nbad\n'
      ),
      batch_size=1,
      apply=False,
      dry_run=True,
      log_csv='',
      rollback='',
      secret_id='dv360-3gen-automations',
      project='p',
  )
  out = io.StringIO()
  assert run(args, service=service, stdout=out) == 0
  report = json.loads(out.getvalue())
  assert report['mode'] == 'dry-run'
  assert report['to_add'] == 1
  assert report['already_negative'] == 1
  assert report['invalid'] == ['bad']
  assert report['batches'] == [1]
  assert report['sample_request']['createRequests'][0]['assignedTargetingOptions'][0][
      'youtubeChannelDetails'
  ]['channelId'] == _NEW
  service.advertisers.return_value.editAssignedTargetingOptions.assert_not_called()


def test_apply_logs_ids_and_stops_after_a_failed_batch(tmp_path):
  service = mock.Mock()
  service.advertisers.return_value.targetingTypes.return_value.assignedTargetingOptions.return_value.list.return_value.execute.return_value = {
      'assignedTargetingOptions': [],
  }
  created = {
      'createdAssignedTargetingOptions': [
          _option(_NEW, 'opt-1'),
      ]
  }
  service.advertisers.return_value.editAssignedTargetingOptions.return_value.execute.side_effect = [
      created,
      RuntimeError('quota'),
  ]
  log_path = tmp_path / 'applied.csv'
  args = Namespace(
      advertiser='6791933647',
      csv_file=io.StringIO('channel_id\n' + _NEW + '\n' + _OTHER + '\n'),
      batch_size=1,
      apply=True,
      dry_run=False,
      log_csv=str(log_path),
      rollback='',
      secret_id='dv360-3gen-automations',
      project='p',
  )
  with pytest.raises(RuntimeError, match='batch 2'):
    run(args, service=service, stdout=io.StringIO())
  text = log_path.read_text(encoding='utf-8')
  assert 'opt-1' in text
  assert _NEW in text
  assert _OTHER not in text
  assert service.advertisers.return_value.editAssignedTargetingOptions.call_count == 2


def test_rollback_deletes_only_logged_ids():
  service = mock.Mock()
  service.advertisers.return_value.editAssignedTargetingOptions.return_value.execute.return_value = {}
  handle = io.StringIO(
      'advertiser_id,channel_id,assigned_targeting_option_id,action,batch_index\n'
      f'6791933647,{_NEW},opt-1,create,1\n'
  )
  with mock.patch(
      'dv360_excluder.__main__._read_log_rows',
      return_value=[{
          'advertiser_id': '6791933647',
          'channel_id': _NEW,
          'assigned_targeting_option_id': 'opt-1',
          'action': 'create',
          'batch_index': '1',
      }],
  ):
    deleted = rollback(service, 'ignored.csv', batch_size=100)
  assert deleted == 1
  body = service.advertisers.return_value.editAssignedTargetingOptions.call_args.kwargs['body']
  assert body == plan.delete_edit_body(['opt-1'])
  del handle


def test_build_service_uses_live_discovery_and_local_key(monkeypatch, tmp_path):
  key_path = tmp_path / 'sa.json'
  key_path.write_text(json.dumps({
      'type': 'service_account',
      'client_email': 'sa@example.iam.gserviceaccount.com',
      'private_key': 'DO-NOT-LOG-THIS-KEY',
      'token_uri': 'https://oauth2.googleapis.com/token',
  }), encoding='utf-8')
  built = {}

  def fake_build(*args, **kwargs):
    built['args'] = args
    built['kwargs'] = kwargs
    return mock.Mock()

  monkeypatch.setattr(
      'google.oauth2.service_account.Credentials.from_service_account_info',
      lambda info, scopes=None: mock.Mock(),
  )
  import googleapiclient.discovery
  monkeypatch.setattr(googleapiclient.discovery, 'build', fake_build)
  from dv360_excluder.__main__ import build_service
  build_service('unused-secret', 'p', key_file=str(key_path))
  assert built['args'][:2] == ('displayvideo', 'v5')
  assert built['kwargs']['static_discovery'] is False
  assert built['kwargs']['cache_discovery'] is False


def test_bq_check_warns_when_snapshot_differs_from_live_list():
  service = mock.Mock()
  service.advertisers.return_value.targetingTypes.return_value.assignedTargetingOptions.return_value.list.return_value.execute.return_value = {
      'assignedTargetingOptions': [_option(_OLD, '11')],
  }
  args = Namespace(
      advertiser='6791933647',
      csv_file=io.StringIO('channel_id\n' + _NEW + '\n'),
      batch_size=100,
      apply=False,
      dry_run=True,
      log_csv='',
      rollback='',
      secret_id='dv360-3gen-automations',
      project='p',
      key_file='',
      bq_check=True,
      bq_dataset='video_exclusion_toolbox_dv360',
  )
  out = io.StringIO()
  with mock.patch(
      'dv360_excluder.__main__._bigquery_client',
      return_value=mock.Mock(),
  ), mock.patch(
      'dv360_excluder.__main__.snapshot_negative_channel_count',
      return_value=404,
  ) as snapshot:
    assert run(args, service=service, stdout=out) == 0
  snapshot.assert_called_once()
  report = json.loads(out.getvalue())
  assert report['bq_snapshot_negative_channels'] == 404
  assert report['existing_negative_channels'] == 1
  assert '404' in report['bq_check_warning']
  assert '1' in report['bq_check_warning']
  service.advertisers.return_value.editAssignedTargetingOptions.assert_not_called()


def test_snapshot_query_counts_negative_youtube_channels():
  from dv360_excluder.__main__ import format_dry_run
  from dv360_excluder.__main__ import snapshot_negative_channel_count

  client = mock.Mock()
  job = mock.Mock()
  row = mock.Mock()
  row.n = 404
  job.result.return_value = [row]
  client.query.return_value = job
  assert snapshot_negative_channel_count(
      client, 'my-project', 'video_exclusion_toolbox_dv360', '6791933647'
  ) == 404
  sql = client.query.call_args[0][0]
  assert 'dv360_exclusions' in sql
  assert "exclusion_type = 'YOUTUBE_CHANNEL'" in sql
  matched = format_dry_run('6791933647', [], [], 404, [], 100, 404)
  assert 'bq_check_warning' not in matched


def test_apply_channels_records_returned_ids(tmp_path):
  service = mock.Mock()
  service.advertisers.return_value.editAssignedTargetingOptions.return_value.execute.return_value = {
      'createdAssignedTargetingOptions': [_option(_NEW, 'opt-9')],
  }
  rows = apply_channels(service, '6791933647', [_NEW], 100, str(tmp_path / 'log.csv'))
  assert rows[0]['assigned_targeting_option_id'] == 'opt-9'
