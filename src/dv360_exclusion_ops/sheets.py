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
"""Values for the shared Aday, Çocuk, and Muaf tabs, plus brand rows on Özet."""

COMMON_TABS = ('Aday', 'Çocuk', 'Muaf', 'Özet')

_INVALID = str.maketrans({':': ' ', '\\': ' ', '/': ' ', '?': ' ', '*': ' ',
                          '[': ' ', ']': ' '})


def tab_name(display_name: str, suffix: str) -> str:
  cleaned = (display_name or 'advertiser').translate(_INVALID).strip()
  if not cleaned:
    cleaned = 'advertiser'
  title = f'{cleaned} — {suffix}'
  return title[:100]


def candidate_values(rows: list[dict]) -> list[list]:
  header = [
      'advertiser_id', 'channel_id', 'title', 'url', 'exclude_reason',
      'impressions_7d', 'impression_share',
  ]
  body = [[
      row.get('advertiser_id', ''),
      row.get('channel_id', ''),
      row.get('title', ''),
      row.get('url', ''),
      row.get('exclude_reason') or row.get('reason') or '',
      row.get('impressions_7d', ''),
      row.get('impression_share', ''),
  ] for row in rows]
  return [header, *body]


def summary_values(rows: list[dict]) -> list[list]:
  header = [
      'advertiser_id', 'display_name', 'added', 'removed', 'total',
      'impression_share', 'note',
  ]
  body = [[
      row.get('advertiser_id', ''),
      row.get('display_name', ''),
      row.get('added', ''),
      row.get('removed', ''),
      row.get('total', ''),
      row.get('impression_share', ''),
      row.get('error') or row.get('note') or '',
  ] for row in rows]
  return [header, *body]
