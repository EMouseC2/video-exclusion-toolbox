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
