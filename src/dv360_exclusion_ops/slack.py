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


def _delivery_tail(row: dict, added: int) -> str:
  if row.get('no_delivery'):
    return 'yayın yok'
  if added:
    return f'Eklenenlerin {_share(row.get("impression_share"))}.'
  return ''


def _brand_block(row: dict, kind: str) -> str:
  name = row.get('display_name') or row['advertiser_id']
  error = (row.get('error') or '').strip()
  if kind == 'daily':
    added = int(row.get('added') or 0)
    total = int(row.get('total') or 0)
    if error:
      body = f'Hata: {error}'
    elif added == 0:
      body = f'Bugün yeni kanal eklenmedi. Listede {total} negatif kanal var.'
    else:
      body = f'Bugün {added} kanal eklendi. Listede {total} negatif kanal var.'
    tail = '' if error else _delivery_tail(row, added)
    if tail:
      body = f'{body} {tail}'
  else:
    if row.get('blocked'):
      body = 'Silme yapılmadı.'
    else:
      removed = int(row.get('removed') or 0)
      total = int(row.get('total') or 0)
      body = f'{removed} kanal listeden çıkarıldı. Listede {total} negatif kanal var.'
    if row.get('no_delivery'):
      body = f'{body} yayın yok'
    if error:
      body = f'{body} Hata: {error}'
  return f'{name}\n{body}'


def _common_daily(common: dict) -> str:
  added = int(common.get('added') or 0)
  total = int(common.get('total') or 0)
  if added == 0:
    body = f'Bugün yeni kanal eklenmedi. Ortak listede {total} kanal var.'
  else:
    body = f'Bugün {added} kanal eklendi. Ortak listede {total} kanal var.'
  return f'Ortak liste\n{body}'


def _common_monthly(common: dict) -> str:
  if common.get('blocked'):
    body = (
        f'Uyarı: {int(common.get("would_remove") or 0)} kanal muaf görünüyor, '
        f'güvenlik sınırı {int(common.get("cap") or 0)}. Silme yapılmadı.'
    )
  else:
    removed = int(common.get('removed') or 0)
    reasons = common.get('reasons') or {}
    reason_text = ', '.join(
        f'{label} ({count})' for label, count in reasons.items()
    ) or 'yok'
    names = ', '.join(common.get('sample_names') or []) or 'yok'
    body = (
        f'{removed} kanal ortak listeden çıkarıldı. Nedenler: {reason_text}. '
        f'İlk kanallar: {names}.'
    )
  error = (common.get('error') or '').strip()
  if error:
    body = f'{body} Hata: {error}'
  return f'Ortak liste\n{body}'


def daily_summary(
    rows: list[dict],
    common: dict | None = None,
    title: str = 'DV360 kanal hariç tutma',
) -> str:
  """One message. ``rows`` stay in the configured advertiser order.

  ``common`` is the shared list. Brand names are the caller's display names.
  """
  blocks = []
  if common is not None:
    blocks.append(_common_daily(common))
  blocks.extend(_brand_block(row, 'daily') for row in rows)
  return title + '\n\n' + '\n\n'.join(blocks)


def monthly_summary(
    rows: list[dict],
    common: dict | None = None,
    title: str = 'DV360 aylık denetim',
) -> str:
  """One message. The cap in ``common`` is the shared list, not one brand."""
  blocks = []
  if common is not None:
    blocks.append(_common_monthly(common))
  blocks.extend(_brand_block(row, 'monthly') for row in rows)
  return title + '\n\n' + '\n\n'.join(blocks)


def reason_counts(removals: list[dict]) -> dict[str, int]:
  counts: dict[str, int] = {}
  for row in removals:
    label = str(row.get('hold_reason') or 'muaf')
    counts[label] = counts.get(label, 0) + 1
  return counts
