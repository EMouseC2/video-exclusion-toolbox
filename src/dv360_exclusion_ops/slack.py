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
"""Turkish Slack summaries. Brand names are whatever the caller passes."""


def _share(value) -> str:
  if value is None:
    return 'gösterim payı hesaplanamadı'
  percent = float(value) * 100
  text = f'{percent:.1f}'.replace('.', ',')
  return f'gösterim payı %{text}'


def _brand_block(row: dict, kind: str) -> str:
  name = row.get('display_name') or row['advertiser_id']
  error = (row.get('error') or '').strip()
  if kind == 'daily':
    added = int(row.get('added') or 0)
    total = int(row.get('total') or 0)
    if error:
      body = f'Hata: {error}'
    elif added == 0:
      body = f'Bugün yeni kanal eklenmedi. Listede {total} kanal var.'
    else:
      body = (
          f'Bugün {added} kanal eklendi. Listede {total} kanal var. '
          f'Eklenenlerin {_share(row.get("impression_share"))}.'
      )
  else:
    if row.get('blocked'):
      body = (
          f'Uyarı: {int(row.get("would_remove") or 0)} kanal muaf görünüyor, '
          f'güvenlik sınırı {int(row.get("cap") or 0)}. Silme yapılmadı.'
      )
    else:
      removed = int(row.get('removed') or 0)
      reasons = row.get('reasons') or {}
      reason_text = ', '.join(
          f'{label} ({count})' for label, count in reasons.items()
      ) or 'yok'
      names = ', '.join(row.get('sample_names') or []) or 'yok'
      body = (
          f'{removed} kanal listeden çıkarıldı. Nedenler: {reason_text}. '
          f'İlk kanallar: {names}.'
      )
    if error:
      body = f'{body} Hata: {error}'
  return f'{name}\n{body}'


def daily_summary(rows: list[dict], title: str = 'DV360 kanal hariç tutma') -> str:
  """One message. ``rows`` must already be in the configured advertiser order."""
  blocks = [_brand_block(row, 'daily') for row in rows]
  return title + '\n\n' + '\n\n'.join(blocks)


def monthly_summary(rows: list[dict], title: str = 'DV360 aylık denetim') -> str:
  blocks = [_brand_block(row, 'monthly') for row in rows]
  return title + '\n\n' + '\n\n'.join(blocks)


def reason_counts(removals: list[dict]) -> dict[str, int]:
  counts: dict[str, int] = {}
  for row in removals:
    label = str(row.get('hold_reason') or 'muaf')
    counts[label] = counts.get(label, 0) + 1
  return counts
