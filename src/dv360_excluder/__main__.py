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
"""CLI for advertiser-level negative YouTube channel targeting.

Default mode is dry-run. --apply is required before any create or delete.
The service account key is loaded from Secret Manager and is never printed.
"""

import argparse
import csv
import json
import os
import re
import sys
from typing import Any, Optional, TextIO

from dv360_excluder.plan import DEFAULT_BATCH_SIZE
from dv360_excluder.plan import TARGETING_TYPE
from dv360_excluder.plan import AdvertiserNotAllowed
from dv360_excluder.plan import assert_advertiser_allowed
from dv360_excluder.plan import chunked
from dv360_excluder.plan import create_edit_body
from dv360_excluder.plan import created_ids_by_channel
from dv360_excluder.plan import delete_edit_body
from dv360_excluder.plan import ids_to_add
from dv360_excluder.plan import negative_channel_ids
from dv360_excluder.plan import parse_channel_csv
from dv360_excluder.plan import sample_body

LOG_FIELDS = (
    'advertiser_id',
    'channel_id',
    'assigned_targeting_option_id',
    'action',
    'batch_index',
)


def list_assigned_options(service: Any, advertiser_id: str) -> list[dict]:
  """Lists advertiser YouTube-channel assigned targeting options. v5."""
  options: list[dict] = []
  page_token = None
  while True:
    kwargs: dict[str, Any] = {
        'advertiserId': advertiser_id,
        'targetingType': TARGETING_TYPE,
        'pageSize': 1000,
    }
    if page_token:
      kwargs['pageToken'] = page_token
    response = (
        service.advertisers()
        .targetingTypes()
        .assignedTargetingOptions()
        .list(**kwargs)
        .execute()
    )
    options.extend(response.get('assignedTargetingOptions') or [])
    page_token = response.get('nextPageToken')
    if not page_token:
      return options


def edit_assigned(service: Any, advertiser_id: str, body: dict) -> dict:
  return (
      service.advertisers()
      .editAssignedTargetingOptions(advertiserId=advertiser_id, body=body)
      .execute()
  )


def credentials_from_key_file(path: str, scopes: tuple[str, ...]) -> Any:
  """Loads a local service account JSON file. The key is not logged."""
  from google.oauth2 import service_account  # pylint: disable=import-outside-toplevel

  with open(path, encoding='utf-8') as handle:
    info = json.load(handle)
  if not isinstance(info, dict) or any(
      not info.get(field) for field in ('client_email', 'private_key', 'token_uri')
  ):
    raise ValueError('Service account key file is missing required fields.')
  key_info = {
      'type': info.get('type') or 'service_account',
      'project_id': info.get('project_id'),
      'private_key_id': info.get('private_key_id'),
      'private_key': info.get('private_key'),
      'client_email': info.get('client_email'),
      'client_id': info.get('client_id'),
      'auth_uri': info.get('auth_uri'),
      'token_uri': info.get('token_uri'),
      'auth_provider_x509_cert_url': info.get('auth_provider_x509_cert_url'),
      'client_x509_cert_url': info.get('client_x509_cert_url'),
  }
  info.clear()
  credentials = service_account.Credentials.from_service_account_info(
      key_info, scopes=list(scopes)
  )
  key_info.clear()
  return credentials


def build_service(
    secret_id: str,
    project_id: str,
    key_file: str = '',
) -> Any:
  """Builds a Display & Video 360 v5 client. Does not log the key.

  v5 is not in the client library's static discovery documents, so discovery
  is fetched from Google. ``static_discovery=False`` is also safe for v4.
  """
  import googleapiclient.discovery  # pylint: disable=import-outside-toplevel
  from dv360_common.auth import DISPLAY_VIDEO_SCOPE  # pylint: disable=import-outside-toplevel
  from dv360_common.auth import load_service_account_credentials  # pylint: disable=import-outside-toplevel

  scopes = (DISPLAY_VIDEO_SCOPE,)
  if key_file:
    credentials = credentials_from_key_file(key_file, scopes)
  else:
    credentials = load_service_account_credentials(
        scopes=scopes,
        secret_id=secret_id,
        project_id=project_id,
    )
  return googleapiclient.discovery.build(
      'displayvideo',
      'v5',
      credentials=credentials,
      cache_discovery=False,
      static_discovery=False,
  )


def _write_log_rows(path: str, rows: list[dict[str, str]]) -> None:
  with open(path, 'w', encoding='utf-8', newline='') as handle:
    writer = csv.DictWriter(handle, fieldnames=LOG_FIELDS)
    writer.writeheader()
    writer.writerows(rows)


def _read_log_rows(path: str) -> list[dict[str, str]]:
  with open(path, encoding='utf-8', newline='') as handle:
    reader = csv.DictReader(handle)
    if not reader.fieldnames or 'assigned_targeting_option_id' not in reader.fieldnames:
      raise ValueError('Rollback CSV must have assigned_targeting_option_id.')
    return list(reader)


def snapshot_negative_channel_count(
    client: Any,
    project_id: str,
    dataset_id: str,
    advertiser_id: str,
) -> int:
  """Counts negative YouTube channels in the dv360_exclusions snapshot."""
  if not re.fullmatch(r'[A-Za-z0-9_-]+', project_id or ''):
    raise ValueError('GOOGLE_CLOUD_PROJECT is not a safe BigQuery identifier.')
  if not re.fullmatch(r'[A-Za-z0-9_-]+', dataset_id or ''):
    raise ValueError('BigQuery dataset id is not a safe identifier.')
  query = f"""
    SELECT COUNT(*) AS n
    FROM `{project_id}.{dataset_id}.dv360_exclusions`
    WHERE advertiser_id = @advertiser_id
      AND exclusion_type = 'YOUTUBE_CHANNEL'
      AND IFNULL(negative, TRUE)
  """
  from google.cloud import bigquery  # pylint: disable=import-outside-toplevel

  job = client.query(
      query,
      job_config=bigquery.QueryJobConfig(query_parameters=[
          bigquery.ScalarQueryParameter(
              'advertiser_id', 'STRING', advertiser_id
          ),
      ]),
  )
  row = next(iter(job.result()))
  return int(row.n)


def format_dry_run(
    advertiser_id: str,
    requested: list[str],
    invalid: list[str],
    existing_count: int,
    to_add: list[str],
    batch_size: int,
    bq_snapshot_count: Optional[int] = None,
) -> str:
  batches = chunked(to_add, batch_size)
  report = {
      'mode': 'dry-run',
      'api': 'displayvideo v5',
      'method': 'advertisers.editAssignedTargetingOptions',
      'advertiser_id': advertiser_id,
      'requested': len(requested),
      'invalid': invalid,
      'already_negative': len(requested) - len(to_add),
      'existing_negative_channels': existing_count,
      'to_add': len(to_add),
      'batch_size': batch_size,
      'batches': [len(batch) for batch in batches],
      'sample_request': sample_body(to_add),
  }
  if bq_snapshot_count is not None:
    report['bq_snapshot_negative_channels'] = bq_snapshot_count
    if bq_snapshot_count != existing_count:
      report['bq_check_warning'] = (
          f'dv360_exclusions snapshot has {bq_snapshot_count} negative'
          f' YouTube channels; the live list has {existing_count}.'
      )
  return json.dumps(report, indent=2, ensure_ascii=False)


def apply_channels(
    service: Any,
    advertiser_id: str,
    to_add: list[str],
    batch_size: int,
    log_path: str,
) -> list[dict[str, str]]:
  """Creates negatives in batches. Stops at the first error. Writes the log."""
  written: list[dict[str, str]] = []
  for index, batch in enumerate(chunked(to_add, batch_size), start=1):
    try:
      response = edit_assigned(
          service, advertiser_id, create_edit_body(batch)
      )
    except Exception as err:  # pylint: disable=broad-exception-caught
      _write_log_rows(log_path, written)
      raise RuntimeError(
          f'Create batch {index} failed after {len(written)} options were'
          f' logged to {log_path}: {err}'
      ) from err
    mapped = created_ids_by_channel(response)
    missing = [channel_id for channel_id in batch if channel_id not in mapped]
    for channel_id in batch:
      if channel_id not in mapped:
        continue
      written.append({
          'advertiser_id': advertiser_id,
          'channel_id': channel_id,
          'assigned_targeting_option_id': mapped[channel_id],
          'action': 'create',
          'batch_index': str(index),
      })
    _write_log_rows(log_path, written)
    if missing:
      raise RuntimeError(
          f'Create batch {index} did not return ids for {len(missing)}'
          f' channels. Logged {len(written)} options to {log_path}.'
          ' Stopping.'
      )
  return written


def rollback(
    service: Any,
    log_path: str,
    batch_size: int,
) -> int:
  """Deletes only the assigned option ids recorded in the create log."""
  rows = [
      row for row in _read_log_rows(log_path)
      if (row.get('action') or 'create') == 'create'
      and (row.get('assigned_targeting_option_id') or '').strip()
  ]
  if not rows:
    return 0
  advertisers = {str(row.get('advertiser_id') or '').strip() for row in rows}
  for advertiser_id in advertisers:
    assert_advertiser_allowed(advertiser_id)
  deleted = 0
  by_advertiser: dict[str, list[str]] = {}
  for row in rows:
    by_advertiser.setdefault(row['advertiser_id'], []).append(
        row['assigned_targeting_option_id']
    )
  for advertiser_id, option_ids in by_advertiser.items():
    unique_ids = list(dict.fromkeys(option_ids))
    for index, batch in enumerate(chunked(unique_ids, batch_size), start=1):
      try:
        edit_assigned(service, advertiser_id, delete_edit_body(batch))
      except Exception as err:  # pylint: disable=broad-exception-caught
        raise RuntimeError(
            f'Delete batch {index} failed after {deleted} options for'
            f' advertiser {advertiser_id}: {err}'
        ) from err
      deleted += len(batch)
  return deleted


def run(
    args: argparse.Namespace,
    service: Optional[Any] = None,
    stdout: Optional[TextIO] = None,
) -> int:
  out = stdout or sys.stdout
  advertiser_id = assert_advertiser_allowed(args.advertiser)
  if args.rollback and args.apply:
    raise SystemExit('--rollback and --apply cannot be used together.')
  if args.rollback:
    if service is None:
      service = build_service(
          args.secret_id, args.project, key_file=getattr(args, 'key_file', '')
      )
    deleted = rollback(service, args.rollback, args.batch_size)
    print(json.dumps({
        'mode': 'rollback',
        'deleted': deleted,
        'log': args.rollback,
    }, indent=2), file=out)
    return 0

  csv_text = args.csv_file.read()
  requested, invalid = parse_channel_csv(csv_text)
  if service is None:
    service = build_service(
        args.secret_id, args.project, key_file=getattr(args, 'key_file', '')
    )
  existing = negative_channel_ids(
      list_assigned_options(service, advertiser_id)
  )
  to_add = ids_to_add(requested, existing)
  if not args.apply:
    bq_snapshot = None
    if getattr(args, 'bq_check', False):
      bq_snapshot = snapshot_negative_channel_count(
          _bigquery_client(args.project),
          args.project,
          getattr(args, 'bq_dataset', '') or os.environ.get(
              'VID_EXCL_BIGQUERY_DATASET', ''
          ),
          advertiser_id,
      )
    print(
        format_dry_run(
            advertiser_id,
            requested,
            invalid,
            len(existing),
            to_add,
            args.batch_size,
            bq_snapshot_count=bq_snapshot,
        ),
        file=out,
    )
    return 0
  if not args.log_csv:
    raise SystemExit('--apply requires --log-csv.')
  if invalid:
    raise SystemExit(
        f'Refusing to apply: {len(invalid)} invalid channel ids.'
    )
  written = apply_channels(
      service, advertiser_id, to_add, args.batch_size, args.log_csv
  )
  print(json.dumps({
      'mode': 'apply',
      'added': len(written),
      'skipped_existing': len(requested) - len(to_add),
      'log': args.log_csv,
  }, indent=2), file=out)
  return 0


def _bigquery_client(project_id: str) -> Any:
  from google.cloud import bigquery  # pylint: disable=import-outside-toplevel

  return bigquery.Client(project=project_id)


def build_parser() -> argparse.ArgumentParser:
  parser = argparse.ArgumentParser(
      description=(
          'Add advertiser-level negative YouTube channels. '
          'Dry-run unless --apply is set.'
      )
  )
  parser.add_argument('--csv', dest='csv_file', type=argparse.FileType('r', encoding='utf-8'))
  parser.add_argument('--advertiser', default='6791933647')
  parser.add_argument('--batch-size', type=int, default=DEFAULT_BATCH_SIZE)
  parser.add_argument('--apply', action='store_true')
  parser.add_argument('--dry-run', action='store_true', help='Default. No create or delete.')
  parser.add_argument('--log-csv', default='')
  parser.add_argument('--rollback', default='')
  parser.add_argument(
      '--secret-id',
      default=os.environ.get('DV360_SA_KEY_SECRET', 'dv360-3gen-automations'),
  )
  parser.add_argument(
      '--project',
      default=os.environ.get('GOOGLE_CLOUD_PROJECT', ''),
  )
  parser.add_argument(
      '--key-file',
      default='',
      help='Local service account JSON. When set, Secret Manager is not used.',
  )
  parser.add_argument(
      '--bq-check',
      action='store_true',
      help=(
          'Dry-run only. Warn when dv360_exclusions negative channel count'
          ' differs from the live list.'
      ),
  )
  parser.add_argument(
      '--bq-dataset',
      default=os.environ.get('VID_EXCL_BIGQUERY_DATASET', ''),
  )
  return parser


def main(argv: Optional[list[str]] = None) -> int:
  parser = build_parser()
  args = parser.parse_args(argv)
  if not args.rollback and args.csv_file is None:
    parser.error('--csv is required unless --rollback is set.')
  try:
    return run(args)
  except AdvertiserNotAllowed as err:
    print(str(err), file=sys.stderr)
    return 2


if __name__ == '__main__':
  sys.exit(main())
