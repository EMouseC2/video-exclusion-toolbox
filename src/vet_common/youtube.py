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
"""YouTube Data API client construction for the metadata fetchers.

Public channel and video reads use the ``youtube.readonly`` scope on
application-default credentials. The YouTube Data API does not accept
service-account tokens, so a deployment whose runtime identity is a service
account should set ``YOUTUBE_API_KEY`` or ``YOUTUBE_API_KEY_SECRET`` and the
client is built with that key instead. The key is never logged.
"""

import os
from typing import Any, Optional  # Optional used by youtube_lookback_days.

# Scope for public YouTube Data API reads. Do not widen this to youtube or
# youtube.force-ssl; the fetchers only list public metadata.
YOUTUBE_READONLY_SCOPE = 'https://www.googleapis.com/auth/youtube.readonly'

# One videos.list or channels.list call costs 1 unit and carries up to 50 ids.
# 8,000 leaves headroom under the default 10,000 unit/day project quota.
DEFAULT_MAX_UNITS = 8000
DEFAULT_FLUSH_EVERY_CHUNKS = 200
DEFAULT_FLUSH_EVERY_ROWS = 10000


class YouTubeQuotaExceeded(Exception):
  """Daily or per-run YouTube quota is exhausted.

  ``written`` is how many rows were already saved to BigQuery. Callers should
  log this and return HTTP 200 so Eventarc does not refetch those ids.
  """

  def __init__(self, written: int):
    self.written = written
    super().__init__(
        f'YouTube quotaExceeded after saving {written} rows'
    )


def youtube_max_units() -> int:
  """Units allowed in one fetcher run. ``VET_YOUTUBE_MAX_UNITS``, default 8000."""
  raw = os.environ.get('VET_YOUTUBE_MAX_UNITS', str(DEFAULT_MAX_UNITS)).strip()
  try:
    return max(int(raw), 0)
  except ValueError:
    return DEFAULT_MAX_UNITS


def youtube_lookback_days(explicit: Optional[int] = None) -> int:
  """Lookback used to turn window impressions into a daily average."""
  if explicit is not None:
    try:
      return max(int(explicit), 1)
    except (TypeError, ValueError):
      return 7
  raw = (
      os.environ.get('VET_LOOKBACK_DAYS')
      or os.environ.get('DV360_LOOKBACK_DAYS')
      or '7'
  )
  try:
    return max(int(str(raw).strip()), 1)
  except ValueError:
    return 7


def youtube_min_daily_impressions(kind: str = 'channel') -> int:
  """Minimum average daily impressions required before a YouTube API call.

  Channels read ``VET_YOUTUBE_MIN_DAILY_IMPRESSIONS``. Videos prefer
  ``VET_YOUTUBE_VIDEO_MIN_DAILY_IMPRESSIONS`` and fall back to the channel
  setting. Unset means 0, so the Ads path does not apply a threshold.
  """
  if kind == 'video':
    specific = os.environ.get('VET_YOUTUBE_VIDEO_MIN_DAILY_IMPRESSIONS')
    if specific is not None and str(specific).strip() != '':
      try:
        return max(int(str(specific).strip()), 0)
      except ValueError:
        return 0
  raw = os.environ.get('VET_YOUTUBE_MIN_DAILY_IMPRESSIONS', '0')
  try:
    return max(int(str(raw).strip() or '0'), 0)
  except ValueError:
    return 0


def exclude_unattributed_rows() -> bool:
  """True when footer/unattributed report rows must be left out of the threshold."""
  return os.environ.get('VET_EXCLUDE_UNATTRIBUTED', '').strip().lower() in {
      '1',
      'true',
      'yes',
      'y',
  }


def youtube_flush_every_chunks() -> int:
  raw = os.environ.get(
      'VET_YOUTUBE_FLUSH_EVERY_CHUNKS', str(DEFAULT_FLUSH_EVERY_CHUNKS)
  ).strip()
  try:
    return max(int(raw), 1)
  except ValueError:
    return DEFAULT_FLUSH_EVERY_CHUNKS


def youtube_flush_every_rows() -> int:
  raw = os.environ.get(
      'VET_YOUTUBE_FLUSH_EVERY_ROWS', str(DEFAULT_FLUSH_EVERY_ROWS)
  ).strip()
  try:
    return max(int(raw), 1)
  except ValueError:
    return DEFAULT_FLUSH_EVERY_ROWS


def is_youtube_quota_exceeded(err: BaseException) -> bool:
  """True for a YouTube Data API 403 quotaExceeded or dailyLimitExceeded."""
  status = getattr(getattr(err, 'resp', None), 'status', None)
  try:
    status_code = int(status)
  except (TypeError, ValueError):
    status_code = 0
  if status_code != 403:
    return False
  content = getattr(err, 'content', b'') or b''
  if isinstance(content, bytes):
    text = content.decode('utf-8', errors='replace')
  else:
    text = str(content)
  text = f'{text} {err}'
  return 'quotaExceeded' in text or 'dailyLimitExceeded' in text


def youtube_api_key(
    raw_key: Optional[str] = None,
    secret_id: Optional[str] = None,
    project_id: Optional[str] = None,
    secret_client: Any = None,
) -> str:
  """Returns a YouTube Data API key, or an empty string when ADC should be used.

  ``YOUTUBE_API_KEY`` wins. Otherwise ``YOUTUBE_API_KEY_SECRET`` is read from
  Secret Manager. Neither value is written to logs.

  Args:
      raw_key: Explicit key. Defaults to ``YOUTUBE_API_KEY``.
      secret_id: Secret id or resource name. Defaults to
        ``YOUTUBE_API_KEY_SECRET``.
      project_id: Project for a short secret id. Defaults to
        ``GOOGLE_CLOUD_PROJECT``.
      secret_client: Optional Secret Manager client for tests.

  Returns:
      The API key, or '' when the fetchers should use ADC.
  """
  if raw_key is None:
    raw_key = os.environ.get('YOUTUBE_API_KEY', '')
  key = (raw_key or '').strip()
  if key:
    return key
  if secret_id is None:
    secret_id = os.environ.get('YOUTUBE_API_KEY_SECRET', '')
  secret_id = (secret_id or '').strip()
  if not secret_id:
    return ''
  if project_id is None:
    project_id = os.environ.get('GOOGLE_CLOUD_PROJECT', '')
  name = _secret_version_name(secret_id, project_id)
  client = secret_client
  if client is None:
    from google.cloud import secretmanager  # pylint: disable=import-outside-toplevel

    client = secretmanager.SecretManagerServiceClient()
  response = client.access_secret_version(name=name)
  loaded = response.payload.data.decode('utf-8').strip()
  return loaded


def _secret_version_name(secret_id: str, project_id: str) -> str:
  """Builds a Secret Manager version resource from a short id or full name."""
  if secret_id.startswith('projects/'):
    if '/versions/' in secret_id:
      return secret_id
    return secret_id.rstrip('/') + '/versions/latest'
  if not project_id:
    raise ValueError(
        'GOOGLE_CLOUD_PROJECT is required to resolve YOUTUBE_API_KEY_SECRET.'
    )
  return f'projects/{project_id}/secrets/{secret_id}/versions/latest'
