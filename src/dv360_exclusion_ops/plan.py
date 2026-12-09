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
"""Decisions for the daily add and the monthly exemption audit.

No network calls. Advertiser display names are supplied by the caller.
"""

from typing import Iterable, Optional

EXEMPT_HOLDS = frozenset({
    'turkish_tv_series',
    'tv',
    'documentary',
    'morning_show',
    'manual_allowlist',
})
DEFAULT_MONTHLY_DELETE_CAP = 500


def closed_channel_ids(requested: Iterable[str], returned: Iterable[str]) -> list[str]:
  """Ids missing from channels.list part=id,status. Those channels stay off the list."""
  live = set(returned)
  return [channel_id for channel_id in requested if channel_id not in live]


def manual_removals(
    previous_live: Iterable[str],
    current_live: Iterable[str],
    removed_by_us: Iterable[str],
) -> list[str]:
  """Channels that left the live list without an automation delete.

  An empty previous snapshot means this is the first run, so nothing is
  treated as a manual delete.
  """
  previous = set(previous_live)
  if not previous:
    return []
  gone = previous - set(current_live)
  return sorted(gone - set(removed_by_us))


def blocked_ids(
    common_suppressed: Iterable[str],
    manual_suppressed: Iterable[str],
) -> set[str]:
  """Common monthly holds plus one advertiser's manual deletes."""
  return set(common_suppressed) | set(manual_suppressed)


def active_common_list(
    candidates: list[dict],
    open_ids: Iterable[str],
    common_suppressed: Iterable[str],
) -> list[dict]:
  """Shared exclusion list. Closed and commonly held channels stay off it."""
  open_set = set(open_ids)
  held = set(common_suppressed)
  return [
      row for row in candidates
      if row['channel_id'] in open_set and row['channel_id'] not in held
  ]


def channels_to_add(
    candidates: list[dict],
    live_negative: Iterable[str],
    suppressed: Iterable[str],
    open_ids: Iterable[str],
) -> dict[str, list]:
  """Splits candidates into adds and skips. Order of candidates is kept."""
  live = set(live_negative)
  blocked = set(suppressed)
  open_set = set(open_ids)
  add = []
  already = []
  never = []
  closed = []
  for row in candidates:
    channel_id = row['channel_id']
    if channel_id not in open_set:
      closed.append(row)
    elif channel_id in live:
      already.append(row)
    elif channel_id in blocked:
      never.append(row)
    else:
      add.append(row)
  return {
      'add': add,
      'already_listed': already,
      'suppressed': never,
      'closed': closed,
  }


def impression_share(
    added_impressions: float,
    total_impressions: float,
) -> Optional[float]:
  if not total_impressions:
    return None
  return float(added_impressions) / float(total_impressions)


def monthly_removals(live_rows: list[dict], cap: int = DEFAULT_MONTHLY_DELETE_CAP) -> dict:
  """Channels on the live list that the Turkish exemption now holds back.

  ``live_rows`` already carry ``included`` and ``hold_reason`` from
  ``decide_candidate``. Direct excludes stay. A Shorts hold is not a removal.
  Over ``cap``, nothing is removed.
  """
  if cap < 1:
    raise ValueError('cap must be >= 1')
  removals = [
      row for row in live_rows
      if not row.get('included') and row.get('hold_reason') in EXEMPT_HOLDS
  ]
  if len(removals) > cap:
    return {
        'removals': [],
        'blocked': True,
        'would_remove': len(removals),
        'cap': cap,
    }
  return {
      'removals': removals,
      'blocked': False,
      'would_remove': len(removals),
      'cap': cap,
  }
