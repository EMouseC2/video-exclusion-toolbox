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
      "'made_for_kids'",
      "'keyword'",
  ):
    assert column in sheet
  assert 'subscriber_count' not in sheet
  assert 'view_count' not in sheet
  assert 'WHERE made_for_kids' in sheet
  assert 'NOT content_allowlisted' in sheet
  assert 'NOT manually_allowlisted' in sheet
  assert "NOT is_short" in sheet


def test_allowlist_view_holds_series_and_shorts_but_not_kids():
  text = _KEYWORD.read_text(encoding='utf-8')
  base = _between(
      text,
      'table_id            = "ChannelCandidateBase"',
      'table_id            = "ChannelsToExclude"',
  )
  held = text.split('table_id            = "ChannelsAllowlisted"', 1)[1]
  assert "'turkish_tv_series', 'documentary', 'morning_show'" in base
  assert 'NOT made_for_kids' in held
  assert "'manual_allowlist'" in held
  assert "'shorts'" in held
  assert 'channel_allowlist' in _VARIABLES.read_text(encoding='utf-8')
  assert 'roles/aiplatform.user' in _IAM.read_text(encoding='utf-8')
