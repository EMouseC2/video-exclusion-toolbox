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
"""BigQuery text for the channel classifier. Values stay query parameters."""

import re

_IDENTIFIER = re.compile(r'^[A-Za-z0-9_-]+$')


def quote_table(project_id: str, dataset_id: str, table_name: str) -> str:
  for part in (project_id, dataset_id, table_name):
    if not part or not _IDENTIFIER.fullmatch(part):
      raise ValueError(f'Unsafe BigQuery identifier: {part!r}')
  return f'`{project_id}.{dataset_id}.{table_name}`'


def keyword_channels_sql(
    project_id: str,
    dataset_id: str,
    *,
    reclassify: bool = False,
) -> str:
  """Keyword-matched channels. Cached rows are skipped unless reclassify."""
  channel = quote_table(project_id, dataset_id, 'youtube_channel')
  detection = quote_table(project_id, dataset_id, 'detection')
  cache = quote_table(project_id, dataset_id, 'channel_content_class')
  missing = ''
  if not reclassify:
    missing = f"""
    LEFT JOIN {cache} AS k
      ON k.channel_id = c.channel_id
    WHERE k.channel_id IS NULL"""
  return f"""
    SELECT
      c.channel_id,
      c.title,
      c.description,
      ARRAY_TO_STRING(c.topic_categories, '\\n') AS topics
    FROM (
      SELECT channel_id, title, description, topic_categories
      FROM {channel}
      WHERE channel_id IS NOT NULL AND TRIM(channel_id) != ''
      QUALIFY ROW_NUMBER() OVER (
        PARTITION BY channel_id ORDER BY datetime_updated DESC
      ) = 1
    ) AS c
    JOIN (
      SELECT DISTINCT entity_id
      FROM {detection}
      WHERE entity_type = 'channel' AND retracted_at IS NULL
    ) AS d
      ON d.entity_id = c.channel_id{missing}
    LIMIT @max_channels
  """


def video_type_channels_sql(project_id: str, dataset_id: str) -> str:
  """Keyword matches and made-for-kids channels whose sample is stale."""
  channel = quote_table(project_id, dataset_id, 'youtube_channel')
  detection = quote_table(project_id, dataset_id, 'detection')
  cache = quote_table(project_id, dataset_id, 'channel_video_type')
  return f"""
    SELECT c.channel_id, c.uploads_playlist_id
    FROM (
      SELECT channel_id, uploads_playlist_id, made_for_kids
      FROM {channel}
      WHERE channel_id IS NOT NULL AND TRIM(channel_id) != ''
      QUALIFY ROW_NUMBER() OVER (
        PARTITION BY channel_id ORDER BY datetime_updated DESC
      ) = 1
    ) AS c
    WHERE (
      c.channel_id IN (
        SELECT entity_id
        FROM {detection}
        WHERE entity_type = 'channel' AND retracted_at IS NULL
      )
      OR c.made_for_kids IS TRUE
    )
    AND c.channel_id NOT IN (
      SELECT channel_id
      FROM {cache}
      WHERE datetime_updated >= TIMESTAMP_SUB(
        CURRENT_TIMESTAMP(), INTERVAL @refresh_days DAY
      )
    )
    LIMIT @max_channels
  """
