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
"""Parse Bid Manager YouTube CSV reports into DV360 BigQuery rows.

Sample fixtures under tests/fixtures are synthetic example data, not exports.
"""

import csv
import io
import re
from typing import Iterable, Optional

# Report Builder names from the Bid Manager v2 filters-metrics reference.
# https://developers.google.com/bid-manager/reference/rest/v2/filters-metrics
_CHANNEL_URL_HEADERS = {
    'placement (all youtube channels)',
    'filter_placement_all_youtube_channels',
    'youtube channel',
}
_CHANNEL_NAME_HEADERS = {
    'placement name (all youtube channels)',
    'filter_placement_name_all_youtube_channels',
    'youtube channel name',
}
_VIDEO_URL_HEADERS = {
    'placement (all)',
    'filter_trueview_url',
    'trueview url',
}
_CURRENCY_HEADERS = {
    'advertiser currency',
    'filter_advertiser_currency',
    'currency',
}
_IMPRESSION_HEADERS = {'impressions', 'metric_impressions'}
_CLICK_HEADERS = {'clicks', 'metric_clicks'}
_REVENUE_HEADERS = {
    'revenue (advertiser currency)',
    'revenue (adv currency)',
    'metric_revenue_advertiser',
}
_VIEW_HEADERS = {
    'trueview: views',
    'trueview views',
    'metric_trueview_views',
    'views',
}

# Trailing Bid Manager metadata. Matched as a whole label, or "label:" / "label rest".
# Bare prefixes such as "total" and "filtre" are not labels: they are real
# channel names ("Totally Handy", "filtresizgunlugum").
_METADATA_LABELS = (
    'report time',
    'date range',
    'group by',
    'filter by',
    'filters',
    'filtre',
    'mrc accredited',
    'disclaimer',
    'reporting time zone',
    'time zone',
    'partner name',
    'rapor zamanı',
    'rapor zamani',
    'rapor tarihi',
    'tarih aralığı',
    'tarih araligi',
    'gruplama',
)
_TOTAL_LABELS = {
    'total',
    'totals',
    'grand total',
    'toplam',
    'genel toplam',
}

_CHANNEL_ID_RE = re.compile(r'channel/(UC[A-Za-z0-9_-]{22})', re.IGNORECASE)
_VIDEO_ID_RE = re.compile(
    r'(?:(?:video|embed|shorts)/|watch\?v=|youtu\.be/)([A-Za-z0-9_-]{11})',
    re.IGNORECASE,
)
_AGGREGATE_HOSTS = {'youtube.com', 'www.youtube.com', 'm.youtube.com'}


def parse_number(raw: Optional[str]) -> float:
  """Parses a Bid Manager metric cell, including currency and separators.

  Accepts ``1,234.50``, ``1.234,50``, ``₺56.78`` and ``TRY 12.5``. Empty cells
  and placeholders become 0.

  Args:
      raw: Cell text.

  Returns:
      The numeric value.
  """
  if raw is None:
    return 0.0
  text = str(raw).strip()
  if not text or text.lower() in {'--', 'n/a', 'na', '-'}:
    return 0.0
  text = text.replace('\u00a0', '').replace(' ', '')
  text = re.sub(r'[^\d,.\-]', '', text)
  if not text or text in {'-', '.', ',', '-.', '-,'}:
    return 0.0
  if ',' in text and '.' in text:
    if text.rfind(',') > text.rfind('.'):
      text = text.replace('.', '').replace(',', '.')
    else:
      text = text.replace(',', '')
  elif ',' in text:
    parts = text.split(',')
    if len(parts) == 2 and 1 <= len(parts[1]) <= 2:
      text = text.replace(',', '.')
    else:
      text = text.replace(',', '')
  try:
    return float(text)
  except ValueError:
    return 0.0


def parse_int(raw: Optional[str]) -> int:
  """Parses a metric cell as an integer."""
  return int(round(parse_number(raw)))


def _normalize_header(value: str) -> str:
  cleaned = value.replace('\ufeff', '').strip().lower()
  return re.sub(r'\s+', ' ', cleaned)


def _is_aggregate_placement(text: str) -> bool:
  lowered = text.strip().lower().rstrip('/')
  lowered = re.sub(r'^https?://', '', lowered)
  return lowered in _AGGREGATE_HOSTS


def extract_channel_id(url: Optional[str]) -> tuple[str, bool]:
  """Extracts a UC channel id from a placement URL.

  Args:
      url: Bid Manager placement cell. Channel rows look like
        ``www.youtube.com/channel/UC...``.

  Returns:
      ``(channel_id, unattributed)``. Aggregate hosts such as ``youtube.com``,
      empty cells, and URLs without a channel id are kept as unattributed.
  """
  text = (url or '').strip()
  if not text or _is_aggregate_placement(text):
    return '', True
  match = _CHANNEL_ID_RE.search(text)
  if not match:
    return '', True
  return match.group(1), False


def extract_video_id(url: Optional[str]) -> tuple[str, bool]:
  """Extracts an 11-character video id from a Placement (All) cell.

  ``youtube.com`` is the Bid Manager aggregate row and is not treated as an id
  even though it is 11 characters long. Empty cells are unattributed too.

  Args:
      url: Placement cell, for example ``www.youtube.com/video/<11-char id>``.

  Returns:
      ``(video_id, unattributed)``.
  """
  text = (url or '').strip()
  if not text or _is_aggregate_placement(text):
    return '', True
  match = _VIDEO_ID_RE.search(text)
  if not match:
    return '', True
  return match.group(1), False


def _is_blank_row(cells: list[str]) -> bool:
  return not any(cell.strip() for cell in cells)


def _is_exact_total_label(value: str) -> bool:
  return _normalize_header(value) in _TOTAL_LABELS


def _is_metadata_cell(cell: str) -> bool:
  """True when a cell is report metadata, not a placement or channel name.

  ``filtre:`` matches. ``filtresizgunlugum`` does not. A trailing colon on a
  channel name is not metadata.
  """
  head = _normalize_header(cell)
  if not head:
    return False
  for label in _METADATA_LABELS:
    if (
        head == label
        or head.startswith(label + ':')
        or head.startswith(label + ' ')
    ):
      return True
  return False


def _has_numeric_impressions(row: list[str], impressions_index: Optional[int]) -> bool:
  """True when the impressions cell contains a digit.

  Metadata lines do not. A channel row does, including ``0`` and ``1,234``.
  That row is data even when its name looks like a footer.
  """
  raw = _cell(row, impressions_index)
  if not raw or raw.lower() in {'--', 'n/a', 'na', '-'}:
    return False
  return bool(re.search(r'\d', raw))


def _is_summary_total(row: list[str], column_map: dict[str, Optional[int]]) -> bool:
  """True for an exact Total/Toplam line that has no real placement.

  The label may sit in the currency column (``Total,,618,...``) or the
  placement column (``,Toplam,,10,...``). A channel named Total with a URL
  and a currency is not this row.
  """
  currency = _cell(row, column_map.get('currency'))
  placement = _cell(row, column_map.get('placement'))
  name = ''
  if 'channel_name' in column_map:
    name = _cell(row, column_map.get('channel_name'))
  label_present = any(
      _is_exact_total_label(value) for value in (currency, placement, name) if value
  ) or any(_is_exact_total_label(cell) for cell in row)
  if not label_present:
    return False
  if placement and not _is_exact_total_label(placement):
    return False
  if currency and not _is_exact_total_label(currency):
    return False
  return True


def _is_unlabeled_total(currency: str, placement: str) -> bool:
  """True when a row has no currency and no placement.

  Real rows in this report always carry advertiser currency. The unlabeled
  grand total does not, and its metrics are the sum of the rows above it.
  """
  return not (currency or '').strip() and not (placement or '').strip()


def _match_header(header: str, choices: set[str]) -> bool:
  return _normalize_header(header) in choices


def _column_index(
    headers: list[str],
    choices: set[str],
    fallback_contains: Optional[tuple[str, ...]] = None,
) -> Optional[int]:
  for index, header in enumerate(headers):
    if _match_header(header, choices):
      return index
  if not fallback_contains:
    return None
  for index, header in enumerate(headers):
    normalized = _normalize_header(header)
    if all(part in normalized for part in fallback_contains):
      return index
  return None


def _map_columns(headers: list[str], kind: str) -> dict[str, int]:
  """Maps logical fields to CSV column indexes."""
  if kind == 'channel':
    placement = _column_index(
        headers,
        _CHANNEL_URL_HEADERS,
        ('placement', 'youtube', 'channel'),
    )
    # "Placement Name (All YouTube Channels)" also contains those tokens.
    # Prefer the explicit name set, then a header that also says "name".
    name = _column_index(headers, _CHANNEL_NAME_HEADERS, ('placement', 'name'))
    if placement is not None and placement == name:
      placement = None
      for index, header in enumerate(headers):
        normalized = _normalize_header(header)
        if (
            'channel' in normalized
            and 'name' not in normalized
            and 'placement' in normalized
        ):
          placement = index
          break
  elif kind == 'video':
    placement = _column_index(
        headers, _VIDEO_URL_HEADERS, ('placement', 'all')
    )
    name = None
  else:
    raise ValueError(f'Unknown report kind: {kind}')

  mapping = {
      'currency': _column_index(headers, _CURRENCY_HEADERS),
      'placement': placement,
      'impressions': _column_index(headers, _IMPRESSION_HEADERS),
      'clicks': _column_index(headers, _CLICK_HEADERS),
      'revenue': _column_index(headers, _REVENUE_HEADERS, ('revenue',)),
      'views': _column_index(headers, _VIEW_HEADERS),
  }
  if kind == 'channel':
    mapping['channel_name'] = name

  # Currency must not be the revenue column when both contain "currency".
  if mapping['currency'] is not None and mapping['currency'] == mapping['revenue']:
    mapping['currency'] = None
    for index, header in enumerate(headers):
      normalized = _normalize_header(header)
      if normalized in _CURRENCY_HEADERS and 'revenue' not in normalized:
        mapping['currency'] = index
        break

  required = ('currency', 'placement', 'impressions', 'clicks', 'revenue', 'views')
  missing = [field for field in required if mapping.get(field) is None]
  if missing:
    raise ValueError(
        f'{kind} report CSV is missing columns: {", ".join(missing)}.'
        f' Headers were: {headers}'
    )
  return mapping


def _cell(row: list[str], index: Optional[int]) -> str:
  if index is None or index >= len(row):
    return ''
  return row[index].strip()


def _row_kind(row: list[str], column_map: dict[str, Optional[int]]) -> str:
  """Classifies a body row as data, a summary total, or trailing metadata.

  A numeric impressions cell is data, except an exact grand-total line with
  no placement. Channel names are never consulted.
  """
  currency = _cell(row, column_map.get('currency'))
  placement = _cell(row, column_map.get('placement'))
  if _is_summary_total(row, column_map) or _is_unlabeled_total(currency, placement):
    return 'total'
  if _has_numeric_impressions(row, column_map.get('impressions')):
    return 'data'
  if _is_blank_row(row) or any(_is_metadata_cell(cell) for cell in row):
    return 'metadata'
  return 'data'


def _footer_start(kinds: list[str]) -> Optional[int]:
  """Index of the trailing non-data block, if every row after it is non-data.

  A blank line or a metadata line in the middle of the file is not the footer
  when a later row is still a placement. Prefix checks do not decide this.
  """
  for index, kind in enumerate(kinds):
    if kind == 'data':
      continue
    if all(item != 'data' for item in kinds[index:]):
      return index
  return None


def parse_report_csv(
    csv_text: str,
    kind: str,
    advertiser_id: str,
    updated_at: str,
) -> list[dict]:
  """Parses a Bid Manager CSV into rows ready for a BigQuery MERGE.

  Comment lines that start with ``#`` are ignored so synthetic fixtures can be
  labelled. Parsing stops at the trailing metadata block only: a blank line,
  a ``Report Time`` / ``Date Range`` / ``Group By`` / ``Filter by`` /
  ``MRC Accredited Metrics`` line, or an exact Total/Toplam row with no
  placement, once every row after that point is the same kind of trailer.
  A channel name is not a footer. Rows with a numeric impressions cell stay,
  including names such as ``filtresizgunlugum``, ``Totally Handy``, and names
  that end with ``:``. Aggregate ``youtube.com`` rows and rows with no
  extractable id are kept and flagged ``unattributed``.

  Args:
      csv_text: Full CSV document, including the header.
      kind: ``channel`` or ``video``.
      advertiser_id: DV360 advertiser id stored on every row.
      updated_at: ISO-8601 timestamp stored in ``datetime_updated``.

  Returns:
      Deduped row dicts keyed by advertiser, currency and placement URL.
  """
  if kind not in {'channel', 'video'}:
    raise ValueError(f'Unknown report kind: {kind}')

  lines = []
  for line in csv_text.splitlines():
    stripped = line.strip()
    if stripped.startswith('#'):
      continue
    lines.append(line)
  reader = csv.reader(io.StringIO('\n'.join(lines)))

  headers: Optional[list[str]] = None
  column_map: Optional[dict[str, int]] = None
  body: list[list[str]] = []
  for row in reader:
    if headers is None:
      if not any(cell.strip() for cell in row):
        continue
      headers = [cell.strip() for cell in row]
      column_map = _map_columns(headers, kind)
      continue
    body.append(row)
  if headers is None or column_map is None:
    raise ValueError(f'{kind} report CSV has no header row.')

  kinds = [_row_kind(row, column_map) for row in body]
  footer_at = _footer_start(kinds)
  limit = footer_at if footer_at is not None else len(body)
  records: list[dict] = []
  for row, row_kind in zip(body[:limit], kinds[:limit]):
    if row_kind != 'data':
      continue
    placement = _cell(row, column_map['placement'])
    currency = _cell(row, column_map['currency'])
    if kind == 'channel':
      entity_id, unattributed = extract_channel_id(placement)
      record = {
          'advertiser_id': str(advertiser_id),
          'currency': currency,
          'channel_id': entity_id,
          'channel_url': placement,
          'channel_name': _cell(row, column_map.get('channel_name')),
          'impressions': parse_int(_cell(row, column_map['impressions'])),
          'clicks': parse_int(_cell(row, column_map['clicks'])),
          'revenue': parse_number(_cell(row, column_map['revenue'])),
          'views': parse_int(_cell(row, column_map['views'])),
          'unattributed': unattributed,
          'datetime_updated': updated_at,
      }
    else:
      entity_id, unattributed = extract_video_id(placement)
      record = {
          'advertiser_id': str(advertiser_id),
          'currency': currency,
          'video_id': entity_id,
          'placement_url': placement,
          'impressions': parse_int(_cell(row, column_map['impressions'])),
          'clicks': parse_int(_cell(row, column_map['clicks'])),
          'revenue': parse_number(_cell(row, column_map['revenue'])),
          'views': parse_int(_cell(row, column_map['views'])),
          'unattributed': unattributed,
          'datetime_updated': updated_at,
      }
    records.append(record)

  key_fields = (
      ('advertiser_id', 'currency', 'channel_url')
      if kind == 'channel'
      else ('advertiser_id', 'currency', 'placement_url')
  )
  return _aggregate(records, key_fields)


def _aggregate(records: Iterable[dict], key_fields: tuple[str, ...]) -> list[dict]:
  grouped: dict[tuple, dict] = {}
  for record in records:
    key = tuple(record[field] for field in key_fields)
    existing = grouped.get(key)
    if existing is None:
      grouped[key] = dict(record)
      continue
    for metric in ('impressions', 'clicks', 'revenue', 'views'):
      existing[metric] += record[metric]
    if 'channel_name' in existing and not existing['channel_name']:
      existing['channel_name'] = record.get('channel_name', '')
    existing['unattributed'] = bool(
        existing['unattributed'] or record['unattributed']
    )
    if not existing.get('channel_id') and record.get('channel_id'):
      existing['channel_id'] = record['channel_id']
    if not existing.get('video_id') and record.get('video_id'):
      existing['video_id'] = record['video_id']
  return list(grouped.values())
