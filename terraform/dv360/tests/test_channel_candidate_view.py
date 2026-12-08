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
"""The sheet view keeps kids and holds back series, documentaries, and Shorts."""

import pathlib

_KEYWORD = pathlib.Path(__file__).resolve().parents[1] / 'keyword.tf'
_VARIABLES = pathlib.Path(__file__).resolve().parents[1] / 'variables.tf'
_IAM = pathlib.Path(__file__).resolve().parents[1] / 'iam.tf'


def _between(text: str, start: str, end: str) -> str:
  return text.split(start, 1)[1].split(end, 1)[0]


def test_sheet_view_columns_and_kids_priority():
  text = _KEYWORD.read_text(encoding='utf-8')
  sheet = _between(
      text,
      'table_id            = "ChannelsToExclude"',
      'table_id            = "ChannelsAllowlisted"',
  )
  for column in (
      'title',
      'url',
      'matched_keywords',
      'match_location',
      'impressions_7d',
      'impression_share',
      'channel_video_type',
      'shorts_ratio',
      'fallback_share',
      'made_for_kids',
      'content_class',
      'already_excluded',
      'exclude_reason',
      "'mustehcen'",
      "'cocuk'",
      "'kumar'",
      "'ulke'",
      "'keyword'",
  ):
    assert column in sheet
  assert 'subscriber_count' not in sheet
  assert 'view_count' not in sheet
  assert "content_class = 'mustehcen'" in sheet
  assert 'OR made_for_kids' in sheet
  assert 'south_asia_source IS NOT NULL' in sheet
  assert 'NOT content_allowlisted' in sheet
  assert 'NOT manually_allowlisted' in sheet
  assert "NOT is_short" in sheet


def _render_allowlist_sql(tokens: list[str]) -> str:
  """Applies the same empty and non-empty branches as views.tf."""
  text = (
      pathlib.Path(__file__).resolve().parents[1] / 'views.tf'
  ).read_text(encoding='utf-8')
  block = text.split('manual_allowlist_sql = (', 1)[1].split('\n}', 1)[0]
  empty = 'SELECT token FROM UNNEST(CAST([] AS ARRAY<STRING>)) AS token'
  assert empty in block
  assert 'WHERE FALSE' not in block
  cleaned = [item.strip() for item in tokens if item.strip()]
  if not cleaned:
    return empty
  quoted = ', '.join("'" + item.replace("'", "''") + "'" for item in cleaned)
  assert 'SELECT token FROM UNNEST([%s]) AS token' in block
  return f'SELECT token FROM UNNEST([{quoted}]) AS token'


def test_manual_allowlist_sql_empty_and_nonempty():
  empty = _render_allowlist_sql([])
  assert empty == (
      'SELECT token FROM UNNEST(CAST([] AS ARRAY<STRING>)) AS token'
  )
  assert 'WHERE' not in empty
  titled = _render_allowlist_sql(["Yargı", "Didem Arslan Yılmaz'la Vazgeçme"])
  assert titled.startswith('SELECT token FROM UNNEST([')
  assert "'Yargı'" in titled
  assert "Yılmaz''la" in titled
  assert 'WHERE' not in titled


def test_allowlist_view_holds_series_and_shorts_but_not_kids():
  text = _KEYWORD.read_text(encoding='utf-8')
  base = _between(
      text,
      'table_id            = "ChannelCandidateBase"',
      'table_id            = "ChannelsToExclude"',
  )
  held = text.split('table_id            = "ChannelsAllowlisted"', 1)[1]
  assert "'turkish_tv_series', 'tv', 'documentary', 'morning_show'" in base
  assert "UPPER(TRIM(IFNULL(c.country, ''))) = 'TR'" in base
  assert "'IN', 'PK', 'BD', 'NP', 'LK', 'BT', 'MV', 'AF'" in base
  assert 'NOT made_for_kids' in held
  assert "content_class IS DISTINCT FROM 'mustehcen'" in held
  assert "'manual_allowlist'" in held
  assert "'shorts'" in held
  assert 'channel_allowlist' in _VARIABLES.read_text(encoding='utf-8')
  assert 'roles/aiplatform.user' in _IAM.read_text(encoding='utf-8')
