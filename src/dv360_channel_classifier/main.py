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
"""Classifies keyword-matched channels and samples their recent uploads.

Does not write DV360 exclusions. Gemini runs only for keyword matches that
are not already in channel_content_class. Shorts sampling runs for those
matches and for made-for-kids channels, at most once a week per channel.
"""

import datetime
import io
import json
import os
import time
from typing import Any, Optional

import flask
import functions_framework
from google.cloud import bigquery
from vet_common.bq import upsert_ndjson_to_bq
from vet_common.logging import PipelineTelemetryContext, get_service_logger
from vet_common.youtube import YouTubeQuotaExceeded
from vet_common.youtube import is_youtube_quota_exceeded
from vet_common.youtube import youtube_max_units

from dv360_channel_classifier.queries import keyword_channels_sql
from dv360_channel_classifier.queries import video_type_channels_sql
from dv360_channel_classifier.rules import ShortsCircuitBreaker
from dv360_channel_classifier.rules import build_classifier_prompt
from dv360_channel_classifier.rules import classify_videos
from dv360_channel_classifier.rules import no_redirect_opener
from dv360_channel_classifier.rules import parse_content_class
from dv360_channel_classifier.rules import parse_iso8601_duration
from dv360_channel_classifier.rules import probe_shorts_url
from dv360_channel_classifier.rules import rollup_samples

logger = get_service_logger()

GOOGLE_CLOUD_PROJECT = os.environ.get('GOOGLE_CLOUD_PROJECT', '')
BIGQUERY_DATASET = os.environ.get('VID_EXCL_BIGQUERY_DATASET', '')
GEMINI_MODEL = os.environ.get('VET_GEMINI_MODEL', 'gemini-3.5-flash')
GEMINI_LOCATION = os.environ.get('VET_GEMINI_LOCATION', 'europe-west2')
CONTENT_TABLE = 'channel_content_class'
VIDEO_TYPE_TABLE = 'channel_video_type'
# MERGE orders staging rows by this column. It must exist on that table.
TIMESTAMP_COLUMNS = {
    CONTENT_TABLE: 'classified_at',
    VIDEO_TYPE_TABLE: 'datetime_updated',
}

REQUEST_SCHEMA_KEYS = ('reclassify',)


def _int_env(name: str, default: int) -> int:
  raw = os.environ.get(name, '').strip()
  if not raw:
    return default
  try:
    return int(raw)
  except ValueError:
    return default


def _float_env(name: str, default: float) -> float:
  raw = os.environ.get(name, '').strip()
  if not raw:
    return default
  try:
    return float(raw)
  except ValueError:
    return default


def _query_rows(client: bigquery.Client, statement: str, params: list) -> list:
  job_config = bigquery.QueryJobConfig(query_parameters=params)
  return list(client.query(statement, job_config=job_config).result())


def _upsert(client: bigquery.Client, table_name: str, records: list[dict]) -> None:
  if not records:
    return
  buffer = io.BytesIO()
  for record in records:
    buffer.write(json.dumps(record, ensure_ascii=False).encode('utf-8'))
    buffer.write(b'\n')
  buffer.seek(0)
  upsert_ndjson_to_bq(
      client=client,
      ndjson_buffer=buffer,
      project_id=GOOGLE_CLOUD_PROJECT,
      dataset_id=BIGQUERY_DATASET,
      table_name=table_name,
      key_columns=['channel_id'],
      partition_date=None,
      timestamp_column=TIMESTAMP_COLUMNS[table_name],
      logger=logger,
  )
  buffer.close()


def _gemini_client():
  from google import genai  # pylint: disable=import-outside-toplevel

  return genai.Client(
      vertexai=True,
      project=GOOGLE_CLOUD_PROJECT,
      location=GEMINI_LOCATION,
  )


def classify_one(client: Any, model: str, row: Any) -> Optional[dict[str, str]]:
  """One Gemini call. None means do not cache, so the next run can retry."""
  prompt = build_classifier_prompt(
      getattr(row, 'title', '') or '',
      getattr(row, 'description', '') or '',
      getattr(row, 'topics', '') or '',
      country=getattr(row, 'country', '') or '',
      default_language=getattr(row, 'default_language', '') or '',
  )
  config: Any = {
      'temperature': 0,
      'response_mime_type': 'application/json',
  }
  try:
    from google.genai import types  # pylint: disable=import-outside-toplevel

    config = types.GenerateContentConfig(
        temperature=0,
        response_mime_type='application/json',
    )
  except ImportError:
    pass
  try:
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=config,
    )
  except Exception as err:  # pylint: disable=broad-exception-caught
    logger.warning(
        'Gemini classification failed for %s: %s',
        getattr(row, 'channel_id', ''),
        err,
    )
    return None
  return parse_content_class(getattr(response, 'text', '') or '')


def classify_keyword_channels(
    bq_client: bigquery.Client,
    gemini: Any,
    *,
    reclassify: bool = False,
    max_channels: Optional[int] = None,
    now_iso: Optional[str] = None,
) -> int:
  """Caches a content class for keyword matches that do not have one yet."""
  if max_channels is None:
    max_channels = _int_env('VET_CLASSIFIER_MAX_CHANNELS', 500)
  statement = keyword_channels_sql(
      GOOGLE_CLOUD_PROJECT,
      BIGQUERY_DATASET,
      reclassify=reclassify,
  )
  rows = _query_rows(
      bq_client,
      statement,
      [bigquery.ScalarQueryParameter('max_channels', 'INT64', max_channels)],
  )
  now_iso = now_iso or _now()
  pending: list[dict] = []
  written = 0

  def _flush() -> None:
    nonlocal written
    if not pending:
      return
    _upsert(bq_client, CONTENT_TABLE, list(pending))
    written += len(pending)
    pending.clear()

  for row in rows:
    parsed = classify_one(gemini, GEMINI_MODEL, row)
    if not parsed:
      continue
    pending.append({
        'channel_id': row.channel_id,
        'content_class': parsed['content_class'],
        'is_turkish': bool(parsed.get('is_turkish')),
        'south_asia': bool(parsed.get('south_asia')),
        'reason': parsed['reason'],
        'model': GEMINI_MODEL,
        'classified_at': now_iso,
    })
    if len(pending) >= 25:
      _flush()
  _flush()
  return written


def _youtube_service():
  import google.auth  # pylint: disable=import-outside-toplevel
  from googleapiclient import discovery  # pylint: disable=import-outside-toplevel
  from vet_common.youtube import (  # pylint: disable=import-outside-toplevel
      YOUTUBE_READONLY_SCOPE,
      youtube_api_key,
  )

  api_key = youtube_api_key()
  if api_key:
    return discovery.build(
        'youtube', 'v3', developerKey=api_key, cache_discovery=False
    )
  credentials, _ = google.auth.default(scopes=[YOUTUBE_READONLY_SCOPE])
  return discovery.build(
      'youtube', 'v3', credentials=credentials, cache_discovery=False
  )


def _fetch_upload_ids(youtube, playlist_id: str, sample_size: int) -> list[str]:
  response = youtube.playlistItems().list(
      part='contentDetails',
      playlistId=playlist_id,
      maxResults=sample_size,
  ).execute(num_retries=3)
  ids = []
  for item in response.get('items', []):
    video_id = (item.get('contentDetails') or {}).get('videoId')
    if video_id:
      ids.append(str(video_id))
  return ids


def _fetch_durations(youtube, video_ids: list[str]) -> list[dict]:
  if not video_ids:
    return []
  response = youtube.videos().list(
      part='contentDetails',
      id=','.join(video_ids[:50]),
  ).execute(num_retries=3)
  videos = []
  for item in response.get('items', []):
    duration = parse_iso8601_duration(
        (item.get('contentDetails') or {}).get('duration')
    )
    videos.append({'video_id': item.get('id'), 'duration': duration})
  return videos


def _lookup_playlists(youtube, channel_ids: list[str]) -> dict[str, str]:
  """One channels.list unit per 50 ids. Returns uploads playlist ids."""
  from googleapiclient import errors as googleapiclient_errors  # pylint: disable=import-outside-toplevel

  found: dict[str, str] = {}
  for start in range(0, len(channel_ids), 50):
    chunk = channel_ids[start : start + 50]
    try:
      response = youtube.channels().list(
          part='contentDetails',
          id=','.join(chunk),
          maxResults=50,
      ).execute(num_retries=3)
    except googleapiclient_errors.HttpError as err:
      if is_youtube_quota_exceeded(err):
        logger.warning('YouTube quota hit while reading uploads playlists.')
        break
      logger.warning('Uploads playlist lookup failed for a chunk: %s', err)
      continue
    for item in response.get('items', []):
      playlists = (item.get('contentDetails') or {}).get(
          'relatedPlaylists'
      ) or {}
      uploads = str(playlists.get('uploads') or '')
      if item.get('id') and uploads:
        found[str(item['id'])] = uploads
  return found


def _time_budget_seconds() -> float:
  """Stay under the Cloud Function timeout so the last batch can be written."""
  timeout = _int_env('VET_FUNCTION_TIMEOUT_SECONDS', 1800)
  ratio = _float_env('VET_TIME_BUDGET_RATIO', 0.8)
  if ratio <= 0 or ratio > 1:
    ratio = 0.8
  return max(timeout, 1) * ratio


def _http_fetch(video_id: str) -> tuple[int, str, str]:
  opener = no_redirect_opener(
      connect_timeout=_int_env('VET_SHORTS_CONNECT_TIMEOUT_SECONDS', 5),
      read_timeout=_int_env('VET_SHORTS_URL_TIMEOUT_SECONDS', 10),
  )
  return probe_shorts_url(video_id, opener)


def sample_channel_videos(
    youtube,
    channel_id: str,
    playlist_id: str,
    *,
    sample_size: int,
    max_seconds: int,
    workers: int,
    http_fetch=_http_fetch,
    breaker: Optional[ShortsCircuitBreaker] = None,
) -> dict:
  """Two Data API units, then unofficial /shorts checks for videos <= max_seconds."""
  from googleapiclient import errors as googleapiclient_errors  # pylint: disable=import-outside-toplevel

  try:
    video_ids = _fetch_upload_ids(youtube, playlist_id, sample_size)
    videos = _fetch_durations(youtube, video_ids)
  except googleapiclient_errors.HttpError as err:
    if is_youtube_quota_exceeded(err):
      raise YouTubeQuotaExceeded(0) from None
    raise
  samples = classify_videos(
      [video for video in videos if video.get('video_id')],
      fetch=http_fetch,
      max_seconds=max_seconds,
      workers=workers,
      retries=_int_env('VET_SHORTS_URL_RETRIES', 3),
      backoff=0.5,
      breaker=breaker,
  )
  summary = rollup_samples(
      samples,
      short_at=_float_env('VET_SHORTS_RATIO_SHORT', 0.7),
      video_at=_float_env('VET_SHORTS_RATIO_VIDEO', 0.3),
  )
  summary['channel_id'] = channel_id
  summary['uploads_playlist_id'] = playlist_id
  summary['samples'] = samples
  return summary


def sample_candidate_channels(
    bq_client: bigquery.Client,
    youtube,
    *,
    max_units: Optional[int] = None,
    http_fetch=_http_fetch,
    now_iso: Optional[str] = None,
    budget_seconds: Optional[float] = None,
    flush_every: Optional[int] = None,
    breaker: Optional[ShortsCircuitBreaker] = None,
) -> int:
  """Samples keyword matches that are not made for kids, highest impressions first.

  One channel or one video failure does not stop the run. A channel that
  cannot be read from the Data API is left unsampled so the next run retries
  it. Results are merged every ``flush_every`` channels, and again when the
  time budget runs out.
  """
  if max_units is None:
    max_units = youtube_max_units()
  refresh_days = _int_env('VET_SHORTS_REFRESH_DAYS', 7)
  sample_size = _int_env('VET_SHORTS_SAMPLE_SIZE', 50)
  max_seconds = _int_env('VET_SHORTS_MAX_SECONDS', 180)
  workers = _int_env('VET_SHORTS_URL_CONCURRENCY', 4)
  # playlistItems + videos.list is 2 units. Leave room for that pair.
  channel_cap = max(max_units // 2, 0) if max_units > 0 else 0
  if channel_cap == 0:
    return 0
  rows = _query_rows(
      bq_client,
      video_type_channels_sql(GOOGLE_CLOUD_PROJECT, BIGQUERY_DATASET),
      [
          bigquery.ScalarQueryParameter(
              'refresh_days', 'INT64', refresh_days
          ),
          bigquery.ScalarQueryParameter(
              'max_channels', 'INT64', channel_cap
          ),
      ],
  )
  missing = [
      row.channel_id
      for row in rows
      if not (getattr(row, 'uploads_playlist_id', '') or '').strip()
  ]
  playlists = {}
  units = 0
  if missing and youtube is not None:
    batch = missing[: max_units * 50]
    try:
      playlists = _lookup_playlists(youtube, batch)
    except Exception as err:  # pylint: disable=broad-exception-caught
      logger.warning('Uploads playlist lookup failed: %s', err)
      playlists = {}
    units += (len(batch) + 49) // 50
  now_iso = now_iso or _now()
  if budget_seconds is None:
    budget_seconds = _time_budget_seconds()
  if flush_every is None:
    flush_every = max(_int_env('VET_SHORTS_FLUSH_EVERY', 50), 1)
  if breaker is None:
    breaker = ShortsCircuitBreaker(
        _int_env('VET_SHORTS_HTTP_FAILURE_LIMIT', 20)
    )
  started = time.monotonic()
  pending: list[dict] = []
  written = 0
  breaker_logged = False

  def _flush() -> None:
    nonlocal written
    if not pending:
      return
    _upsert(bq_client, VIDEO_TYPE_TABLE, list(pending))
    written += len(pending)
    pending.clear()

  for row in rows:
    if time.monotonic() - started >= budget_seconds:
      logger.warning(
          'Shorts sampling reached its time budget after %d channels.',
          written + len(pending),
      )
      break
    playlist_id = (
        (getattr(row, 'uploads_playlist_id', '') or '').strip()
        or playlists.get(row.channel_id, '')
    )
    if not playlist_id:
      continue
    if max_units > 0 and units + 2 > max_units:
      break
    try:
      summary = sample_channel_videos(
          youtube,
          row.channel_id,
          playlist_id,
          sample_size=sample_size,
          max_seconds=max_seconds,
          workers=workers,
          http_fetch=http_fetch,
          breaker=breaker,
      )
    except YouTubeQuotaExceeded:
      logger.warning(
          'YouTube quota hit while sampling %s; kept %d channel samples.',
          row.channel_id,
          written,
      )
      break
    except Exception as err:  # pylint: disable=broad-exception-caught
      logger.warning(
          'Skipping channel %s; it stays unsampled for the next run: %s',
          row.channel_id,
          err,
      )
      continue
    if breaker.open and not breaker_logged:
      logger.warning(
          'Shorts URL checks are off for the rest of this run after %d'
          ' consecutive failures. Remaining videos use the duration heuristic.',
          breaker.limit,
      )
      breaker_logged = True
    units += 2
    summary['datetime_updated'] = now_iso
    pending.append(summary)
    if len(pending) >= flush_every:
      _flush()
  _flush()
  return written


def _now() -> str:
  return (
      datetime.datetime.now(datetime.timezone.utc)
      .replace(microsecond=0)
      .isoformat()
  )


def run(
    *,
    reclassify: bool = False,
    telemetry: Optional[PipelineTelemetryContext] = None,
    bq_client: Any = None,
    gemini: Any = None,
    youtube: Any = None,
    http_fetch=_http_fetch,
) -> dict[str, int]:
  """Classifies keyword matches, then samples video types under the unit cap."""
  telemetry = telemetry or PipelineTelemetryContext(
      logger=logger,
      service_name=os.environ.get('K_SERVICE', 'vet-dv360-channel-classifier'),
  )
  bq_client = bq_client or bigquery.Client(project=GOOGLE_CLOUD_PROJECT)
  if gemini is None:
    gemini = _gemini_client()
  classified = classify_keyword_channels(
      bq_client, gemini, reclassify=reclassify
  )
  telemetry.log_step(
      step='CLASSIFY_CONTENT',
      records_out=classified,
      metadata={'model': GEMINI_MODEL, 'reclassify': reclassify},
  )
  if youtube is None:
    youtube = _youtube_service()
  sampled = sample_candidate_channels(
      bq_client, youtube, http_fetch=http_fetch
  )
  telemetry.log_step(step='SAMPLE_VIDEO_TYPE', records_out=sampled)
  return {'classified': classified, 'sampled': sampled}


@functions_framework.http
def main(request: flask.Request) -> flask.Response:
  """Scheduler entry point. Body may set reclassify to ignore the class cache."""
  payload = request.get_json(silent=True) or {}
  if not isinstance(payload, dict):
    payload = {}
  reclassify = bool(payload.get('reclassify', False))
  telemetry = PipelineTelemetryContext(
      logger=logger,
      service_name=os.environ.get('K_SERVICE', 'vet-dv360-channel-classifier'),
  )
  try:
    summary = run(reclassify=reclassify, telemetry=telemetry)
  except Exception as err:  # pylint: disable=broad-exception-caught
    logger.exception('Channel classifier failed: %s', err)
    telemetry.log_step(step='ERROR', status='FAILED', error=err)
    body = {'status': 'Failed', 'message': f'Internal Server Error: {err}'}
    return flask.Response(
        json.dumps(body), status=500, mimetype='application/json'
    )
  body = {'status': 'Success', 'summary': summary}
  return flask.Response(
      json.dumps(body), status=200, mimetype='application/json'
  )
