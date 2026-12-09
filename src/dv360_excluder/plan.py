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
"""Pure planning for advertiser-level negative YouTube channel targeting.

Display & Video 360 API v4 can list these options and cannot create them.
v5 beta create, delete, and advertisers.editAssignedTargetingOptions can.
This module does not call the API.
"""

import csv
import io
import re
from typing import Iterable, Optional

# Slack summary order. Display names are read from the DV360 API, not hardcoded.
DEFAULT_ADVERTISER_IDS = (
    '6791933647',
    '6791913770',
    '6792170618',
    '6791937547',
)
ALLOWED_ADVERTISERS = frozenset(DEFAULT_ADVERTISER_IDS)
TARGETING_TYPE = 'TARGETING_TYPE_YOUTUBE_CHANNEL'
# Client batch size. The v5 editAssignedTargetingOptions page does not state
# a maximum number of YouTube channels per request.
DEFAULT_BATCH_SIZE = 100
# YouTube uploader channel id. The API also accepts a channel code; this
# tool does not.
CHANNEL_ID_RE = re.compile(r'^UC[A-Za-z0-9_-]{22}$')


class AdvertiserNotAllowed(ValueError):
  """Raised when the advertiser is outside the write allowlist."""


def configured_advertiser_ids(raw: Optional[str] = None) -> tuple[str, ...]:
  """Ordered allowlist. Empty config keeps the FLO Group default."""
  text = DEFAULT_ADVERTISER_IDS if raw is None else raw
  if isinstance(text, str):
    ids = tuple(part.strip() for part in text.split(',') if part.strip())
  else:
    ids = tuple(str(part).strip() for part in text if str(part).strip())
  return ids or DEFAULT_ADVERTISER_IDS


def assert_advertiser_allowed(
    advertiser_id: str,
    allowlist: Optional[Iterable[str]] = None,
) -> str:
  cleaned = str(advertiser_id or '').strip()
  allowed = frozenset(allowlist) if allowlist is not None else ALLOWED_ADVERTISERS
  if cleaned not in allowed:
    raise AdvertiserNotAllowed(
        f'Advertiser {cleaned or "(empty)"} is not in the write allowlist.'
    )
  return cleaned


def parse_channel_csv(text: str) -> tuple[list[str], list[str]]:
  """Reads a CSV with a channel_id column.

  Returns:
      Unique valid ids in first-seen order, and invalid cell values.
  """
  reader = csv.DictReader(io.StringIO(text))
  if not reader.fieldnames or 'channel_id' not in reader.fieldnames:
    raise ValueError('CSV must have a channel_id column.')
  valid: list[str] = []
  invalid: list[str] = []
  seen: set[str] = set()
  for row in reader:
    raw = str(row.get('channel_id') or '').strip()
    if not raw:
      continue
    if not CHANNEL_ID_RE.fullmatch(raw):
      invalid.append(raw)
      continue
    if raw in seen:
      continue
    seen.add(raw)
    valid.append(raw)
  return valid, invalid


def negative_channel_ids(options: Iterable[dict]) -> set[str]:
  """Channel ids from assigned options that are negative YouTube channels."""
  found: set[str] = set()
  for option in options:
    targeting_type = option.get('targetingType')
    if targeting_type and targeting_type != TARGETING_TYPE:
      continue
    details = option.get('youtubeChannelDetails') or {}
    if not details.get('negative'):
      continue
    channel_id = str(details.get('channelId') or '').strip()
    if channel_id:
      found.add(channel_id)
  return found


def ids_to_add(requested: Iterable[str], existing: Iterable[str]) -> list[str]:
  have = set(existing)
  return [channel_id for channel_id in requested if channel_id not in have]


def chunked(items: list[str], batch_size: int) -> list[list[str]]:
  if batch_size < 1:
    raise ValueError('batch_size must be >= 1')
  return [
      items[start : start + batch_size]
      for start in range(0, len(items), batch_size)
  ]


def create_edit_body(channel_ids: list[str]) -> dict:
  """Body for advertisers.editAssignedTargetingOptions createRequests."""
  return {
      'createRequests': [{
          'targetingType': TARGETING_TYPE,
          'assignedTargetingOptions': [
              {
                  'youtubeChannelDetails': {
                      'channelId': channel_id,
                      'negative': True,
                  }
              }
              for channel_id in channel_ids
          ],
      }]
  }


def delete_edit_body(assigned_ids: list[str]) -> dict:
  """Body for advertisers.editAssignedTargetingOptions deleteRequests."""
  return {
      'deleteRequests': [{
          'targetingType': TARGETING_TYPE,
          'assignedTargetingOptionIds': list(assigned_ids),
      }]
  }


def created_ids_by_channel(response: dict) -> dict[str, str]:
  """Maps channel id to assignedTargetingOptionId from a create response."""
  created = response.get('createdAssignedTargetingOptions') or []
  mapped: dict[str, str] = {}
  for option in created:
    details = option.get('youtubeChannelDetails') or {}
    channel_id = str(details.get('channelId') or '').strip()
    option_id = str(option.get('assignedTargetingOptionId') or '').strip()
    if channel_id and option_id:
      mapped[channel_id] = option_id
  return mapped


def sample_body(channel_ids: list[str], sample_size: int = 2) -> Optional[dict]:
  if not channel_ids:
    return None
  return create_edit_body(channel_ids[:sample_size])
