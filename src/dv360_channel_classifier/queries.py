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
      c.country,
      c.default_language,
      ARRAY_TO_STRING(c.topic_categories, '\\n') AS topics
    FROM (
      SELECT channel_id, title, description, country, default_language,
        topic_categories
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
  """Keyword matches that are not made for kids, highest 7d impressions first.

  Made-for-kids channels are skipped: the kids rule already keeps them, so
  the quota is spent on keyword candidates. ``LIMIT`` is the unit cap.
  """
  channel = quote_table(project_id, dataset_id, 'youtube_channel')
  detection = quote_table(project_id, dataset_id, 'detection')
  cache = quote_table(project_id, dataset_id, 'channel_video_type')
  report = quote_table(project_id, dataset_id, 'DV360ReportChannelAggregated')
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
    JOIN (
      SELECT DISTINCT entity_id
      FROM {detection}
      WHERE entity_type = 'channel' AND retracted_at IS NULL
    ) AS d
      ON d.entity_id = c.channel_id
    LEFT JOIN (
      SELECT channel_id, SUM(impressions) AS impressions_7d
      FROM {report}
      WHERE channel_id IS NOT NULL AND TRIM(channel_id) != ''
      GROUP BY channel_id
    ) AS i
      ON i.channel_id = c.channel_id
    WHERE IFNULL(c.made_for_kids, FALSE) = FALSE
      AND c.channel_id NOT IN (
        SELECT channel_id
        FROM {cache}
        WHERE datetime_updated >= TIMESTAMP_SUB(
          CURRENT_TIMESTAMP(), INTERVAL @refresh_days DAY
        )
      )
    ORDER BY IFNULL(i.impressions_7d, 0) DESC
    LIMIT @max_channels
  """
