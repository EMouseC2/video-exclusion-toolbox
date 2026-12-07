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

"""Read DV360 advertiser config and publish one Pub/Sub message per advertiser.

Advertisers come from the config Sheet named range ``dv360_advertisers`` when a
sheet id is provided, otherwise from ``DV360_ADVERTISER_IDS``. This service
does not call the Bid Manager or Display & Video 360 APIs.
"""

import os
from typing import Any, Optional

import flask
import functions_framework
import google.auth
from googleapiclient import discovery
import jsonschema
from vet_common.ids import sanitize_gads_id
from vet_common.logging import PipelineTelemetryContext
from vet_common.logging import get_service_logger
from vet_common.pubsub import publish_batch

logger = get_service_logger()

SCOPES = ['https://www.googleapis.com/auth/spreadsheets.readonly']
SHEET_RANGE = os.environ.get('DV360_ADVERTISERS_RANGE', 'dv360_advertisers')

REQUEST_SCHEMA = {
    'type': 'object',
    'properties': {
        'sheet_id': {'type': 'string'},
    },
}


def _env_int(name: str, default: int) -> int:
  raw = os.environ.get(name, '').strip()
  if not raw:
    return default
  return int(raw)


def _env_query_ids() -> tuple[str, str]:
  return (
      os.environ.get('DV360_CHANNEL_QUERY_ID', '').strip(),
      os.environ.get('DV360_VIDEO_QUERY_ID', '').strip(),
  )


def parse_advertiser_rows(
    rows: list[list[str]],
    default_lookback_days: int,
    default_channel_query_id: str,
    default_video_query_id: str,
    sheet_id: str,
) -> list[dict[str, Any]]:
  """Turns ``dv360_advertisers`` rows into dispatcher messages.

  Columns, without a header (a header row is skipped):
  advertiser_id, status, lookback_days, channel_query_id, video_query_id.
  Status must be ``Enabled``. A row with only an advertiser id is enabled.
  Blank lookback or query ids fall back to the defaults.

  Args:
      rows: Values returned by the Sheets API.
      default_lookback_days: Used when the lookback cell is empty.
      default_channel_query_id: Used when the channel query cell is empty.
      default_video_query_id: Used when the video query cell is empty.
      sheet_id: Config sheet id copied onto each message. May be empty.

  Returns:
      One dict per enabled advertiser.
  """
  configs = []
  start = 0
  if rows and rows[0] and str(rows[0][0]).strip().lower() in {
      'advertiser_id',
      'advertiser id',
  }:
    start = 1
  for row in rows[start:]:
    if not row or not str(row[0]).strip():
      continue
    advertiser_id = sanitize_gads_id(row[0])
    if not advertiser_id:
      continue
    if len(row) == 1:
      status = 'Enabled'
    else:
      status = str(row[1]).strip()
    if status != 'Enabled':
      logger.info('Ignoring disabled DV360 advertiser row: %s', advertiser_id)
      continue
    lookback = default_lookback_days
    if len(row) >= 3 and str(row[2]).strip():
      lookback = int(str(row[2]).strip())
    channel_query_id = default_channel_query_id
    video_query_id = default_video_query_id
    if len(row) >= 4 and str(row[3]).strip():
      channel_query_id = sanitize_gads_id(row[3])
    if len(row) >= 5 and str(row[4]).strip():
      video_query_id = sanitize_gads_id(row[4])
    configs.append({
        'sheet_id': sheet_id,
        'advertiser_id': advertiser_id,
        'lookback_days': lookback,
        'channel_query_id': channel_query_id,
        'video_query_id': video_query_id,
    })
  return configs


def advertisers_from_env(sheet_id: str = '') -> list[dict[str, Any]]:
  """Builds messages from ``DV360_ADVERTISER_IDS`` and related env vars."""
  raw_ids = os.environ.get('DV360_ADVERTISER_IDS', '')
  lookback = _env_int('DV360_LOOKBACK_DAYS', 30)
  channel_query_id, video_query_id = _env_query_ids()
  configs = []
  for part in raw_ids.split(','):
    advertiser_id = sanitize_gads_id(part)
    if not advertiser_id:
      continue
    configs.append({
        'sheet_id': sheet_id,
        'advertiser_id': advertiser_id,
        'lookback_days': lookback,
        'channel_query_id': channel_query_id,
        'video_query_id': video_query_id,
    })
  return configs


def _read_sheet_rows(sheet_id: str) -> list[list[str]]:
  logger.info('Reading DV360 advertisers from sheet range %s', SHEET_RANGE)
  credentials, _ = google.auth.default(scopes=SCOPES)
  sheets_service = discovery.build(
      serviceName='sheets',
      version='v4',
      credentials=credentials,
      cache_discovery=False,
  )
  response = (
      sheets_service.spreadsheets()
      .values()
      .get(spreadsheetId=sheet_id, range=SHEET_RANGE)
      .execute()
  )
  return response.get('values', [])


def load_advertiser_configs(
    sheet_id: Optional[str] = None,
) -> list[dict[str, Any]]:
  """Loads advertiser configs from the Sheet when an id is set, else from env."""
  resolved_sheet = (sheet_id or os.environ.get('DV360_CONFIG_SHEET_ID') or '').strip()
  lookback = _env_int('DV360_LOOKBACK_DAYS', 30)
  channel_query_id, video_query_id = _env_query_ids()
  if resolved_sheet:
    rows = _read_sheet_rows(resolved_sheet)
    return parse_advertiser_rows(
        rows=rows,
        default_lookback_days=lookback,
        default_channel_query_id=channel_query_id,
        default_video_query_id=video_query_id,
        sheet_id=resolved_sheet,
    )
  return advertisers_from_env()


def run(
    sheet_id: Optional[str] = None,
    telemetry: Optional[PipelineTelemetryContext] = None,
) -> int:
  """Publishes one message per enabled advertiser.

  Args:
      sheet_id: Optional config sheet. Env advertisers are used when omitted.
      telemetry: Optional pipeline telemetry context.

  Returns:
      The number of messages published.
  """
  telemetry = telemetry or PipelineTelemetryContext(
      logger=logger,
      service_name=os.environ.get('K_SERVICE', 'vet-dv360-advertiser-dispatcher'),
  )
  configs = load_advertiser_configs(sheet_id=sheet_id)
  telemetry.log_step(
      step='FETCH_CONFIG',
      records_out=len(configs),
      metadata={'sheet_id': sheet_id or ''},
  )
  if not configs:
    logger.info('No enabled DV360 advertisers to dispatch.')
    telemetry.log_step(
        step='SKIPPED',
        records_out=0,
        metadata={'reason': 'No enabled advertisers in the sheet or env'},
    )
    return 0

  project_id = os.environ['GOOGLE_CLOUD_PROJECT']
  topic_id = os.environ['VET_DV360_ADVERTISER_TOPIC']
  publish_batch(
      project_id=project_id,
      topic_id=topic_id,
      messages=configs,
      logger=logger,
  )
  telemetry.log_step(
      step='DISPATCH_PUBSUB',
      records_in=len(configs),
      records_out=len(configs),
      metadata={'topic': topic_id},
  )
  telemetry.log_step(
      step='COMPLETE',
      records_out=len(configs),
      metadata={'status': 'Success'},
  )
  return len(configs)


@functions_framework.http
def main(request: flask.Request) -> flask.Response:
  """HTTP entry point used by Cloud Scheduler."""
  telemetry = PipelineTelemetryContext(
      logger=logger,
      service_name=os.environ.get('K_SERVICE', 'vet-dv360-advertiser-dispatcher'),
  )
  request_json = request.get_json(silent=True) or {}
  if request_json:
    try:
      jsonschema.validate(instance=request_json, schema=REQUEST_SCHEMA)
    except jsonschema.exceptions.ValidationError as err:
      telemetry.log_step(step='INITIALIZE', status='FAILED', error=err)
      body = {'status': 'Failed', 'message': err.message}
      return flask.Response(
          flask.json.dumps(body), status=400, mimetype='application/json'
      )

  sheet_id = request_json.get('sheet_id') or None
  telemetry.log_step(
      step='INITIALIZE',
      status='SUCCESS',
      metadata={'sheet_id': sheet_id or ''},
  )
  try:
    count = run(sheet_id=sheet_id, telemetry=telemetry)
  except Exception as err:  # pylint: disable=broad-except
    logger.error('DV360 advertiser dispatch failed: %s', err)
    telemetry.log_step(step='ERROR', status='FAILED', error=err)
    body = {'status': 'Failed', 'message': str(err)}
    return flask.Response(
        flask.json.dumps(body), status=500, mimetype='application/json'
    )

  body = {
      'status': 'Success',
      'message': f'Dispatched {count} DV360 advertiser(s).',
      'advertisers': count,
  }
  return flask.Response(
      flask.json.dumps(body), status=200, mimetype='application/json'
  )
