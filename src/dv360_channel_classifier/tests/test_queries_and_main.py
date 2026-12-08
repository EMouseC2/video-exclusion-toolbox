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
"""SQL shape and a mocked classifier run."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from dv360_channel_classifier import main
from dv360_channel_classifier.queries import keyword_channels_sql
from dv360_channel_classifier.queries import video_type_channels_sql

_SCHEMAS = Path(__file__).resolve().parents[3] / 'bq_schemas'


def test_keyword_sql_is_limited_to_uncached_channel_matches():
  statement = keyword_channels_sql('gmscopycat', 'video_exclusion_toolbox_dv360')
  assert "entity_type = 'channel'" in statement
  assert 'retracted_at IS NULL' in statement
  assert 'channel_content_class' in statement
  assert 'k.channel_id IS NULL' in statement
  assert 'LIMIT @max_channels' in statement
  assert 'c.country' in statement
  assert 'c.default_language' in statement


def test_reclassify_ignores_the_cache():
  statement = keyword_channels_sql('p', 'd', reclassify=True)
  assert 'channel_content_class' not in statement


def test_video_type_sql_skips_kids_and_orders_by_impressions():
  statement = video_type_channels_sql('p', 'd')
  assert 'IFNULL(c.made_for_kids, FALSE) = FALSE' in statement
  assert 'made_for_kids IS TRUE' not in statement
  assert 'ORDER BY IFNULL(i.impressions_7d, 0) DESC' in statement
  assert statement.index('ORDER BY') < statement.index('LIMIT @max_channels')
  assert 'channel_video_type' in statement
  assert 'INTERVAL @refresh_days DAY' in statement
  assert "entity_type = 'channel'" in statement


def test_upsert_timestamp_column_matches_table_schema(monkeypatch):
  """MERGE orders by a column that exists on that table."""
  monkeypatch.setattr(main, 'GOOGLE_CLOUD_PROJECT', 'p')
  monkeypatch.setattr(main, 'BIGQUERY_DATASET', 'd')
  seen = []

  def _capture(**kwargs):
    seen.append(kwargs)

  monkeypatch.setattr(main, 'upsert_ndjson_to_bq', _capture)
  main._upsert(mock.Mock(), 'channel_content_class', [{'channel_id': 'UC1'}])
  main._upsert(mock.Mock(), 'channel_video_type', [{'channel_id': 'UC2'}])
  assert [item['table_name'] for item in seen] == [
      'channel_content_class',
      'channel_video_type',
  ]
  for item in seen:
    schema = json.loads(
        (_SCHEMAS / f"{item['table_name']}.json").read_text(encoding='utf-8')
    )
    names = {field['name'] for field in schema}
    assert item['timestamp_column'] in names
  assert seen[0]['timestamp_column'] == 'classified_at'
  assert seen[1]['timestamp_column'] == 'datetime_updated'


def test_classifier_ndjson_keeps_emoji_and_styled_letters(monkeypatch):
  monkeypatch.setattr(main, 'GOOGLE_CLOUD_PROJECT', 'p')
  monkeypatch.setattr(main, 'BIGQUERY_DATASET', 'd')
  captured = {}

  def _capture(**kwargs):
    kwargs['ndjson_buffer'].seek(0)
    captured['raw'] = kwargs['ndjson_buffer'].read()

  monkeypatch.setattr(main, 'upsert_ndjson_to_bq', _capture)
  main._upsert(
      mock.Mock(),
      'channel_content_class',
      [{'channel_id': 'UC1', 'reason': '🤣 𝓪', 'classified_at': '2026-12-08T00:00:00+00:00'}],
  )
  text = captured['raw'].decode('utf-8')
  assert '🤣' in text
  assert '𝓪' in text
  assert '\\ud83e' not in text
  assert '\\ud835' not in text


def test_failed_channel_is_skipped_and_the_next_is_kept(monkeypatch):
  rows = [
      SimpleNamespace(channel_id='bad', uploads_playlist_id='UUbad'),
      SimpleNamespace(channel_id='good', uploads_playlist_id='UUgood'),
  ]
  monkeypatch.setattr(main, '_query_rows', lambda *_args, **_kwargs: rows)
  monkeypatch.setattr(main, 'GOOGLE_CLOUD_PROJECT', 'p')
  monkeypatch.setattr(main, 'BIGQUERY_DATASET', 'd')

  def _sample(_youtube, channel_id, playlist_id, **_kwargs):
    if channel_id == 'bad':
      raise RuntimeError('ssl handshake timed out')
    return {'channel_id': channel_id, 'uploads_playlist_id': playlist_id}

  monkeypatch.setattr(main, 'sample_channel_videos', _sample)
  saved = []
  monkeypatch.setattr(
      main, '_upsert', lambda _client, _table, records: saved.append(list(records))
  )
  written = main.sample_candidate_channels(
      mock.Mock(),
      mock.Mock(),
      max_units=10,
      budget_seconds=100,
      flush_every=50,
  )
  assert written == 1
  assert saved[0][0]['channel_id'] == 'good'


def test_time_budget_flushes_and_stops(monkeypatch):
  rows = [
      SimpleNamespace(channel_id='one', uploads_playlist_id='UU1'),
      SimpleNamespace(channel_id='two', uploads_playlist_id='UU2'),
  ]
  monkeypatch.setattr(main, '_query_rows', lambda *_args, **_kwargs: rows)
  monkeypatch.setattr(main, 'GOOGLE_CLOUD_PROJECT', 'p')
  monkeypatch.setattr(main, 'BIGQUERY_DATASET', 'd')
  monkeypatch.setattr(
      main,
      'sample_channel_videos',
      lambda _youtube, channel_id, playlist_id, **_kwargs: {
          'channel_id': channel_id,
          'uploads_playlist_id': playlist_id,
      },
  )
  saved = []
  monkeypatch.setattr(
      main, '_upsert', lambda _client, _table, records: saved.append(list(records))
  )
  ticks = iter([0, 0, 1000])
  monkeypatch.setattr(main.time, 'monotonic', lambda: next(ticks))
  written = main.sample_candidate_channels(
      mock.Mock(),
      mock.Mock(),
      max_units=10,
      budget_seconds=10,
      flush_every=50,
  )
  assert written == 1
  assert [row['channel_id'] for row in saved[0]] == ['one']


def test_samples_flush_in_batches(monkeypatch):
  rows = [
      SimpleNamespace(channel_id='one', uploads_playlist_id='UU1'),
      SimpleNamespace(channel_id='two', uploads_playlist_id='UU2'),
  ]
  monkeypatch.setattr(main, '_query_rows', lambda *_args, **_kwargs: rows)
  monkeypatch.setattr(main, 'GOOGLE_CLOUD_PROJECT', 'p')
  monkeypatch.setattr(main, 'BIGQUERY_DATASET', 'd')
  monkeypatch.setattr(
      main,
      'sample_channel_videos',
      lambda _youtube, channel_id, playlist_id, **_kwargs: {
          'channel_id': channel_id,
      },
  )
  saved = []
  monkeypatch.setattr(
      main, '_upsert', lambda _client, _table, records: saved.append(list(records))
  )
  written = main.sample_candidate_channels(
      mock.Mock(),
      mock.Mock(),
      max_units=10,
      budget_seconds=100,
      flush_every=2,
  )
  assert written == 2
  assert len(saved) == 1
  assert len(saved[0]) == 2


def test_classify_keyword_channels_caches_a_parsed_label(monkeypatch):
  monkeypatch.setattr(main, 'GOOGLE_CLOUD_PROJECT', 'gmscopycat')
  monkeypatch.setattr(main, 'BIGQUERY_DATASET', 'video_exclusion_toolbox_dv360')
  row = SimpleNamespace(
      channel_id='UCabc',
      title='TLC Suç ve Araştırma',
      description='belgesel',
      topics='Documentary',
  )
  bq = mock.Mock()
  job = mock.Mock()
  job.result.return_value = [row]
  bq.query.return_value = job
  gemini = mock.Mock()
  gemini.models.generate_content.return_value = SimpleNamespace(
      text='{"content_class":"documentary","reason":"belgesel"}'
  )
  with mock.patch.object(main, '_upsert') as upsert:
    written = main.classify_keyword_channels(
        bq, gemini, max_channels=10, now_iso='2026-12-08T00:00:00+00:00'
    )
  assert written == 1
  record = upsert.call_args.args[2][0]
  assert record['content_class'] == 'documentary'
  assert record['channel_id'] == 'UCabc'
  assert 'cinayet' in gemini.models.generate_content.call_args.kwargs['contents'] or (
      'belgesel' in gemini.models.generate_content.call_args.kwargs['contents']
  )
