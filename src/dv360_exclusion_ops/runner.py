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
"""I/O for the exclusion writer. Imported only when a run is not a dry-run plan."""

import datetime
import os
import uuid
from typing import Any

from dv360_exclusion_ops.plan import impression_share
from dv360_exclusion_ops.main import SLACK_SECRET_ID
from dv360_exclusion_ops.main import advertiser_order
from dv360_exclusion_ops.main import change_row
from dv360_exclusion_ops.main import deliver_summary
from dv360_exclusion_ops.main import load_slack_secret
from dv360_exclusion_ops.slack import reason_counts
from dv360_exclusion_ops.main import run_monthly
from dv360_exclusion_ops.main import run_shared
from dv360_exclusion_ops.main import summary_records
from dv360_exclusion_ops.main import summary_row
from dv360_exclusion_ops.sheets import candidate_values
from dv360_exclusion_ops.sheets import summary_values
from dv360_exclusion_ops.slack import daily_summary
from dv360_exclusion_ops.slack import monthly_summary
from dv360_excluder.__main__ import build_service
from dv360_excluder.__main__ import edit_assigned
from dv360_excluder.__main__ import list_assigned_options
from dv360_excluder.plan import DEFAULT_BATCH_SIZE
from dv360_excluder.plan import chunked
from dv360_excluder.plan import create_edit_body
from dv360_excluder.plan import created_ids_by_channel
from dv360_excluder.plan import delete_edit_body
from vet_common.logging import get_service_logger

logger = get_service_logger()


def _dataset() -> str:
  dataset = os.environ.get('VID_EXCL_BIGQUERY_DATASET', '').strip()
  if not dataset:
    raise RuntimeError('VID_EXCL_BIGQUERY_DATASET is not set.')
  return dataset


def _project() -> str:
  project = os.environ.get('GOOGLE_CLOUD_PROJECT', '').strip()
  if not project:
    raise RuntimeError('GOOGLE_CLOUD_PROJECT is not set.')
  return project


def display_names(service: Any, advertiser_ids: tuple[str, ...]) -> dict[str, str]:
  """DV360 advertiser displayName. The id is used when the API omits a name."""
  names = {}
  for advertiser_id in advertiser_ids:
    advertiser = service.advertisers().get(advertiserId=advertiser_id).execute()
    names[advertiser_id] = str(advertiser.get('displayName') or advertiser_id)
  return names


def live_negative_map(service: Any, advertiser_id: str) -> dict[str, str]:
  mapped = {}
  for option in list_assigned_options(service, advertiser_id):
    if option.get('targetingType') and option.get('targetingType') != 'TARGETING_TYPE_YOUTUBE_CHANNEL':
      continue
    details = option.get('youtubeChannelDetails') or {}
    if not details.get('negative'):
      continue
    channel_id = str(details.get('channelId') or '').strip()
    option_id = str(option.get('assignedTargetingOptionId') or '').strip()
    if channel_id:
      mapped[channel_id] = option_id
  return mapped


def open_channel_ids(youtube: Any, channel_ids: list[str]) -> set[str]:
  """Ids returned by channels.list part=id,status. Missing ids are closed."""
  found: set[str] = set()
  for batch in chunked(channel_ids, 50):
    response = youtube.channels().list(
        part='id,status',
        id=','.join(batch),
        maxResults=50,
    ).execute()
    for item in response.get('items') or []:
      if item.get('id'):
        found.add(str(item['id']))
  return found


def _query(client: Any, sql: str, advertiser_id: str) -> list[dict]:
  from google.cloud import bigquery  # pylint: disable=import-outside-toplevel

  job = client.query(
      sql,
      job_config=bigquery.QueryJobConfig(query_parameters=[
          bigquery.ScalarQueryParameter('advertiser_id', 'STRING', advertiser_id),
      ]),
  )
  return [dict(row) for row in job.result()]


def load_candidates(client: Any) -> list[dict]:
  """One exclusion list. Impressions are already summed across advertisers."""
  project, dataset = _project(), _dataset()
  sql = f"""
    SELECT channel_id, title, url, exclude_reason, impressions_7d
    FROM `{project}.{dataset}.ChannelsToExclude`
  """
  job = client.query(sql)
  return [dict(row) for row in job.result()]


def load_suppression(client: Any) -> tuple[set[str], dict[str, set[str]]]:
  """Common monthly holds, and manual deletes keyed by advertiser."""
  project, dataset = _project(), _dataset()
  sql = f"""
    SELECT advertiser_id, channel_id, reason
    FROM `{project}.{dataset}.dv360_channel_suppression`
    WHERE channel_id IS NOT NULL
  """
  common: set[str] = set()
  manual: dict[str, set[str]] = {}
  for row in client.query(sql).result():
    channel_id = str(row['channel_id'])
    advertiser_id = row.get('advertiser_id')
    reason = str(row.get('reason') or '')
    if not advertiser_id or reason == 'monthly_exempt':
      common.add(channel_id)
    elif reason == 'manual_delete':
      manual.setdefault(str(advertiser_id), set()).add(channel_id)
  return common, manual


def _total_impressions(client: Any, advertiser_id: str) -> float:
  project, dataset = _project(), _dataset()
  sql = f"""
    SELECT SUM(impressions) AS impressions
    FROM `{project}.{dataset}.DV360ReportChannelAggregated`
    WHERE advertiser_id = @advertiser_id
  """
  rows = _query(client, sql, advertiser_id)
  if not rows or rows[0].get('impressions') is None:
    return 0
  return float(rows[0]['impressions'])


def _our_deletes(client: Any, advertiser_id: str) -> set[str]:
  project, dataset = _project(), _dataset()
  sql = f"""
    SELECT channel_id
    FROM `{project}.{dataset}.dv360_exclusion_changes`
    WHERE advertiser_id = @advertiser_id
      AND action = 'delete'
  """
  return {str(row['channel_id']) for row in _query(client, sql, advertiser_id)}


def _latest_snapshot(client: Any, advertiser_id: str) -> set[str]:
  project, dataset = _project(), _dataset()
  sql = f"""
    SELECT channel_id
    FROM `{project}.{dataset}.dv360_negative_snapshot`
    WHERE advertiser_id = @advertiser_id
      AND snapshot_time = (
        SELECT MAX(snapshot_time)
        FROM `{project}.{dataset}.dv360_negative_snapshot`
        WHERE advertiser_id = @advertiser_id
      )
  """
  return {str(row['channel_id']) for row in _query(client, sql, advertiser_id)}


def load_id_set(client: Any, table: str, advertiser_id: str, column: str = 'channel_id') -> set[str]:
  project, dataset = _project(), _dataset()
  sql = f"""
    SELECT {column}
    FROM `{project}.{dataset}.{table}`
    WHERE advertiser_id = @advertiser_id
      AND {column} IS NOT NULL
  """
  return {str(row[column]) for row in _query(client, sql, advertiser_id)}


def insert_rows(client: Any, table: str, rows: list[dict]) -> None:
  if not rows:
    return
  project, dataset = _project(), _dataset()
  table_id = f'{project}.{dataset}.{table}'
  for batch in chunked(rows, 5000):
    errors = client.insert_rows_json(table_id, batch)
    if errors:
      raise RuntimeError(f'BigQuery insert into {table} failed.')


def write_sheet(sheets: Any, spreadsheet_id: str, titles: dict[str, list[list]]) -> None:
  if not spreadsheet_id:
    logger.error('VET_EXCLUSION_SHEET_ID is empty. Sheet was not updated.')
    return
  meta = sheets.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
  existing = {sheet['properties']['title'] for sheet in meta.get('sheets') or []}
  requests = []
  for title in titles:
    if title not in existing:
      requests.append({'addSheet': {'properties': {'title': title}}})
  if requests:
    sheets.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id, body={'requests': requests}
    ).execute()
  data = [{
      'range': f"'{title}'!A1",
      'values': values,
  } for title, values in titles.items()]
  sheets.spreadsheets().values().batchUpdate(
      spreadsheetId=spreadsheet_id,
      body={'valueInputOption': 'RAW', 'data': data},
  ).execute()


def execute(payload: dict) -> dict:
  """Runs one scheduler mode. Writes DV360 only when dry_run is false."""
  mode = str(payload.get('mode') or 'daily_add')
  dry_run = bool(payload.get('dry_run', True))
  run_id = str(uuid.uuid4())
  advertisers = advertiser_order()
  service = build_service(
      os.environ.get('DV360_SA_KEY_SECRET', 'dv360-sa-key'),
      _project(),
  )
  names = display_names(service, advertisers)
  if mode == 'daily_summary':
    return _summary(service, names)
  if mode == 'monthly_audit':
    return _monthly(service, names, dry_run, run_id)
  return _daily(service, names, dry_run, run_id)


def _daily(service, names, dry_run: bool, run_id: str) -> dict:
  from google.cloud import bigquery  # pylint: disable=import-outside-toplevel

  client = bigquery.Client(project=_project())
  candidates = load_candidates(client)
  common_suppressed, manual = load_suppression(client)
  open_ids = set()
  if candidates:
    from dv360_exclusion_ops.youtube import youtube_service  # pylint: disable=import-outside-toplevel
    open_ids = open_channel_ids(
        youtube_service(), [row['channel_id'] for row in candidates]
    )
  live_maps = {}
  previous_by = {}
  deletes_by = {}
  impressions = {}
  for advertiser_id in names:
    live_maps[advertiser_id] = live_negative_map(service, advertiser_id)
    previous_by[advertiser_id] = _latest_snapshot(client, advertiser_id)
    deletes_by[advertiser_id] = _our_deletes(client, advertiser_id)
    impressions[advertiser_id] = _total_impressions(client, advertiser_id)
  planned = run_shared(
      list(names),
      candidates=candidates,
      live_by_advertiser={adv: set(mapped) for adv, mapped in live_maps.items()},
      common_suppressed=common_suppressed,
      manual_by_advertiser=manual,
      open_ids=open_ids,
      previous_by_advertiser=previous_by,
      deletes_by_advertiser=deletes_by,
      impressions_by_advertiser=impressions,
      dry_run=dry_run,
      apply_fn=lambda adv, rows: _apply_add(service, client, adv, rows, run_id),
  )
  summaries = []
  if not dry_run:
    for result in planned['advertisers']:
      advertiser_id = result['advertiser_id']
      manual_rows = [{
          'advertiser_id': advertiser_id,
          'channel_id': channel_id,
          'reason': 'manual_delete',
          'run_id': run_id,
      } for channel_id in result['manual_removals']]
      insert_rows(client, 'dv360_channel_suppression', manual_rows)
      snapshot = dict(live_maps[advertiser_id])
      for row in result['applied']:
        snapshot[row['channel_id']] = row['assigned_targeting_option_id']
      taken_at = change_row(advertiser_id, '', '', 'add', '', run_id)['event_time']
      insert_rows(client, 'dv360_negative_snapshot', [{
          'advertiser_id': advertiser_id,
          'channel_id': channel_id,
          'assigned_targeting_option_id': option_id,
          'run_id': run_id,
          'snapshot_time': taken_at,
      } for channel_id, option_id in snapshot.items()])
      summaries.append(summary_row(result, names[advertiser_id]))
    _write_summary_sheet(summaries, planned['common_rows'])
  return {
      'status': 'Success',
      'mode': 'daily_add',
      'dry_run': dry_run,
      'run_id': run_id,
      'common_total': planned['common']['total'],
      'common_added': planned['common']['added'],
  }


def _summary(service, names) -> dict:
  from google.cloud import bigquery  # pylint: disable=import-outside-toplevel

  client = bigquery.Client(project=_project())
  project, dataset = _project(), _dataset()
  added_sql = f"""
    SELECT advertiser_id, COUNT(*) AS added
    FROM `{project}.{dataset}.dv360_exclusion_changes`
    WHERE action = 'add'
      AND DATE(event_time, 'Europe/Istanbul') = CURRENT_DATE('Europe/Istanbul')
    GROUP BY advertiser_id
  """
  share_sql = f"""
    WITH added AS (
      SELECT DISTINCT advertiser_id, channel_id
      FROM `{project}.{dataset}.dv360_exclusion_changes`
      WHERE action = 'add'
        AND DATE(event_time, 'Europe/Istanbul') = CURRENT_DATE('Europe/Istanbul')
    ),
    report AS (
      SELECT advertiser_id, channel_id, SUM(impressions) AS impressions
      FROM `{project}.{dataset}.DV360ReportChannelAggregated`
      GROUP BY advertiser_id, channel_id
    )
    SELECT
      report.advertiser_id,
      SUM(report.impressions) AS total_impressions,
      SUM(IF(added.channel_id IS NULL, 0, report.impressions)) AS added_impressions
    FROM report
    LEFT JOIN added
      ON added.advertiser_id = report.advertiser_id
      AND added.channel_id = report.channel_id
    GROUP BY report.advertiser_id
  """
  added_rows = list(client.query(added_sql).result())
  added = {str(row['advertiser_id']): int(row['added']) for row in added_rows}
  distinct_sql = f"""
    SELECT COUNT(DISTINCT channel_id) AS added
    FROM `{project}.{dataset}.dv360_exclusion_changes`
    WHERE action = 'add'
      AND DATE(event_time, 'Europe/Istanbul') = CURRENT_DATE('Europe/Istanbul')
  """
  distinct = list(client.query(distinct_sql).result())
  common_added = int(distinct[0]['added'] or 0) if distinct else 0
  list_sql = f"""
    SELECT COUNT(*) AS total
    FROM `{project}.{dataset}.ChannelsToExclude`
    WHERE channel_id NOT IN (
      SELECT channel_id
      FROM `{project}.{dataset}.dv360_channel_suppression`
      WHERE advertiser_id IS NULL OR reason = 'monthly_exempt'
    )
  """
  listed = list(client.query(list_sql).result())
  common_total = int(listed[0]['total'] or 0) if listed else 0
  share_rows = {
      str(row['advertiser_id']): row for row in client.query(share_sql).result()
  }
  summaries = []
  for advertiser_id, display_name in names.items():
    try:
      live = live_negative_map(service, advertiser_id)
      error = ''
      total = len(live)
    except Exception as err:  # pylint: disable=broad-exception-caught
      logger.error('Daily summary failed for %s: %s', advertiser_id, err)
      error = 'liste okunamadı'
      total = 0
    report = share_rows.get(advertiser_id)
    total_impressions = float(report['total_impressions'] or 0) if report else 0
    added_impressions = float(report['added_impressions'] or 0) if report else 0
    summaries.append({
        'advertiser_id': advertiser_id,
        'display_name': display_name,
        'added': added.get(advertiser_id, 0),
        'total': total,
        'impression_share': impression_share(added_impressions, total_impressions),
        'no_delivery': total_impressions == 0,
        'error': error,
    })
  common = {'added': common_added, 'total': common_total}
  text = daily_summary(summaries, common)
  _publish(client, 'daily', common, summaries, text, str(uuid.uuid4()))
  return {'status': 'Success', 'mode': 'daily_summary', 'stored': 'daily_summary'}


def _apply_add(service, client, advertiser_id, rows, run_id) -> list[dict]:
  applied = []
  for batch in chunked([row['channel_id'] for row in rows], DEFAULT_BATCH_SIZE):
    response = edit_assigned(service, advertiser_id, create_edit_body(batch))
    mapped = created_ids_by_channel(response)
    logs = []
    for channel_id in batch:
      option_id = mapped.get(channel_id, '')
      if not option_id:
        raise RuntimeError(
            f'Create response missing an id for a channel on {advertiser_id}.'
        )
      logs.append(change_row(
          advertiser_id, channel_id, option_id, 'add', 'exclude', run_id
      ))
      applied.append({'channel_id': channel_id, 'assigned_targeting_option_id': option_id})
    insert_rows(client, 'dv360_exclusion_changes', logs)
  return applied


def _classify_hold(info: dict) -> tuple[bool, str | None]:
  content_class = info.get('content_class')
  direct = content_class in {'mustehcen', 'kids', 'kumar'} or bool(
      info.get('made_for_kids') or info.get('south_asia_source')
  )
  if not info or direct:
    return True, None
  if info.get('content_allowlisted'):
    return False, content_class
  if info.get('manually_allowlisted'):
    return False, 'manual_allowlist'
  return True, None


def _monthly(service, names, dry_run: bool, run_id: str) -> dict:
  from google.cloud import bigquery  # pylint: disable=import-outside-toplevel

  cap = int(os.environ.get('DV360_MONTHLY_DELETE_CAP', '500') or '500')
  client = bigquery.Client(project=_project())
  live_maps = {
      advertiser_id: live_negative_map(service, advertiser_id)
      for advertiser_id in names
  }
  union_ids = sorted({channel_id for mapped in live_maps.values() for channel_id in mapped})
  classified = _load_base(client, union_ids)
  unique_rows = []
  for channel_id in union_ids:
    info = classified.get(channel_id, {})
    included, hold = _classify_hold(info)
    unique_rows.append({
        'channel_id': channel_id,
        'title': info.get('title') or channel_id,
        'included': included,
        'hold_reason': hold,
    })
  plan = run_monthly(unique_rows, cap=cap, dry_run=True)
  removed_ids = {row['channel_id'] for row in plan['removals']}
  deleted_by = {advertiser_id: [] for advertiser_id in names}
  if not plan['blocked'] and not dry_run and removed_ids:
    insert_rows(client, 'dv360_channel_suppression', [{
        'advertiser_id': None,
        'channel_id': channel_id,
        'reason': 'monthly_exempt',
        'run_id': run_id,
    } for channel_id in sorted(removed_ids)])
    for advertiser_id, mapped in live_maps.items():
      removals = []
      for channel_id in sorted(removed_ids):
        option_id = mapped.get(channel_id)
        if not option_id:
          continue
        info = classified.get(channel_id, {})
        _, hold = _classify_hold(info)
        removals.append({
            'channel_id': channel_id,
            'assigned_targeting_option_id': option_id,
            'title': info.get('title') or channel_id,
            'hold_reason': hold,
        })
      if removals:
        deleted_by[advertiser_id] = _apply_delete(
            service, client, advertiser_id, removals, run_id
        )
  rows_for_slack = []
  for advertiser_id, display_name in names.items():
    held = sum(1 for channel_id in removed_ids if channel_id in live_maps[advertiser_id])
    remaining = len(live_maps[advertiser_id]) - (0 if dry_run or plan['blocked'] else held)
    rows_for_slack.append({
        'advertiser_id': advertiser_id,
        'display_name': display_name,
        'removed': 0 if dry_run or plan['blocked'] else held,
        'total': remaining,
        'blocked': plan['blocked'],
        'error': '',
    })
  common = {
      'removed': 0 if dry_run or plan['blocked'] else plan['would_remove'],
      'blocked': plan['blocked'],
      'would_remove': plan['would_remove'],
      'cap': plan['cap'],
      'reasons': {} if plan['blocked'] else reason_counts(plan['removals']),
      'sample_names': [
          str(row.get('title') or row['channel_id']) for row in plan['removals'][:5]
      ],
      'total': len(union_ids),
  }
  text = monthly_summary(rows_for_slack, common)
  if not dry_run:
    _publish(client, 'monthly', common, rows_for_slack, text, run_id)
    _write_muaf(plan['removals'] if not plan['blocked'] else [])
  return {
      'status': 'Success',
      'mode': 'monthly_audit',
      'dry_run': dry_run,
      'run_id': run_id,
      'blocked': plan['blocked'],
  }


def _apply_delete(service, client, advertiser_id, removals, run_id) -> list[dict]:
  deleted = []
  option_ids = [row['assigned_targeting_option_id'] for row in removals]
  by_option = {row['assigned_targeting_option_id']: row for row in removals}
  for batch in chunked(option_ids, DEFAULT_BATCH_SIZE):
    edit_assigned(service, advertiser_id, delete_edit_body(batch))
    logs = []
    for option_id in batch:
      row = by_option[option_id]
      logs.append(change_row(
          advertiser_id, row['channel_id'], option_id, 'delete',
          str(row.get('hold_reason') or 'monthly_exempt'), run_id,
      ))
      deleted.append(row)
    insert_rows(client, 'dv360_exclusion_changes', logs)
  return deleted


def _load_base(client, channel_ids: list[str]) -> dict[str, dict]:
  if not channel_ids:
    return {}
  project, dataset = _project(), _dataset()
  from google.cloud import bigquery  # pylint: disable=import-outside-toplevel

  sql = f"""
    SELECT
      channel_id, title, content_class, content_allowlisted,
      manually_allowlisted, made_for_kids, south_asia_source
    FROM `{project}.{dataset}.ChannelCandidateBase`
    WHERE channel_id IN UNNEST(@channel_ids)
  """
  job = client.query(
      sql,
      job_config=bigquery.QueryJobConfig(query_parameters=[
          bigquery.ArrayQueryParameter('channel_ids', 'STRING', channel_ids),
      ]),
  )
  return {str(row['channel_id']): dict(row) for row in job.result()}


def _sheets_client():
  import google.auth  # pylint: disable=import-outside-toplevel
  from googleapiclient import discovery  # pylint: disable=import-outside-toplevel

  credentials, _ = google.auth.default(
      scopes=['https://www.googleapis.com/auth/spreadsheets']
  )
  return discovery.build('sheets', 'v4', credentials=credentials, cache_discovery=False)


def _write_muaf(rows: list[dict]) -> None:
  sheet_id = os.environ.get('VET_EXCLUSION_SHEET_ID', '').strip()
  if not sheet_id:
    return
  write_sheet(_sheets_client(), sheet_id, {'Muaf': candidate_values(rows)})


def _write_summary_sheet(summaries: list[dict], common_rows: list[dict]) -> None:
  sheet_id = os.environ.get('VET_EXCLUSION_SHEET_ID', '').strip()
  if not sheet_id:
    logger.error('VET_EXCLUSION_SHEET_ID is empty. Sheet was not updated.')
    return
  kids = [
      row for row in common_rows
      if (row.get('exclude_reason') or row.get('reason')) == 'cocuk'
  ]
  write_sheet(_sheets_client(), sheet_id, {
      'Aday': candidate_values(common_rows),
      'Çocuk': candidate_values(kids),
      'Özet': summary_values(summaries),
  })


def _slack_enabled() -> bool:
  return os.environ.get('DV360_SLACK_ENABLED', '').strip().lower() in {'1', 'true', 'yes'}


def _summary_date() -> str:
  zone = datetime.timezone(datetime.timedelta(hours=3))
  return datetime.datetime.now(zone).date().isoformat()


def _publish(client, mode: str, common: dict, rows: list[dict], message: str, run_id: str) -> str:
  secret = ''
  if _slack_enabled():
    try:
      from google.cloud import secretmanager  # pylint: disable=import-outside-toplevel
      secret_id = os.environ.get('DV360_SLACK_SECRET') or SLACK_SECRET_ID
      secret = load_slack_secret(
          secretmanager.SecretManagerServiceClient(), _project(), secret_id
      )
    except RuntimeError:
      secret = ''
  records = summary_records(_summary_date(), mode, common, rows, message, run_id)

  def insert(stored: list[dict]) -> None:
    insert_rows(client, 'daily_summary', stored)

  return deliver_summary(
      slack_enabled=_slack_enabled(),
      secret=secret,
      message=message,
      records=records,
      insert_fn=insert,
      poster=lambda body: _post(secret, body),
  )


def _post(secret: str, payload: dict) -> None:
  import requests  # pylint: disable=import-outside-toplevel

  if payload['kind'] == 'webhook':
    response = requests.post(secret, json={'text': payload['text']}, timeout=15)
  else:
    response = requests.post(
        'https://slack.com/api/chat.postMessage',
        headers={'Authorization': f'Bearer {secret}'},
        json={'channel': payload['channel'], 'text': payload['text']},
        timeout=15,
    )
  if response.status_code >= 300:
    raise RuntimeError(f'Slack post failed with HTTP {response.status_code}.')
