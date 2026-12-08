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
"""The aggregated views must hide stored Bid Manager footer rows."""

import pathlib

_VIEWS = pathlib.Path(__file__).resolve().parents[1] / 'views.tf'
_EXAMPLE = pathlib.Path(__file__).resolve().parents[1] / 'tfvars.example'


def _footer_clause(text: str, name: str) -> str:
  return text.split(f'{name} = <<-EOT', 1)[1].split('EOT', 1)[0]


def test_aggregated_views_drop_empty_footer_and_total_labels():
  text = _VIEWS.read_text(encoding='utf-8')
  assert text.count('video_report_not_footer') >= 2
  assert text.count('channel_report_not_footer') >= 2
  for snippet in (
      "TRIM(IFNULL(currency, '')) = ''",
      "TRIM(IFNULL(placement_url, '')) = ''",
      "TRIM(IFNULL(video_id, '')) = ''",
      "TRIM(IFNULL(channel_url, '')) = ''",
      "TRIM(IFNULL(channel_id, '')) = ''",
      'LOWER(TRIM(currency)) IN',
      'LOWER(TRIM(placement_url)) IN',
      'LOWER(TRIM(channel_url)) IN',
      "'toplam'",
      "'genel toplam'",
      "'total'",
  ):
    assert snippet in text
  channel_footer = _footer_clause(text, 'channel_report_not_footer')
  video_footer = _footer_clause(text, 'video_report_not_footer')
  # Names are not a footer signal. Prefix matches would drop real channels.
  assert 'channel_name' not in channel_footer
  assert 'STARTS_WITH' not in channel_footer
  assert 'STARTS_WITH' not in video_footer
  assert 'filtresiz' not in channel_footer
  assert 'DV360ReportVideoAggregated' in text
  assert 'FROM `${local.dv360_dataset}.DV360ReportVideoAggregated`' in text
  assert 'FROM `${local.dv360_dataset}.DV360ReportChannelAggregated`' in text


def test_quota_example_is_per_fetcher():
  example = _EXAMPLE.read_text(encoding='utf-8')
  assert 'youtube_daily_quota_units           = 4000' in example
  assert 'each' in example.lower()
  variables = (
      pathlib.Path(__file__).resolve().parents[1] / 'variables.tf'
  ).read_text(encoding='utf-8')
  assert 'not a shared pool' in variables
  assert 'default     = 8000' in variables
