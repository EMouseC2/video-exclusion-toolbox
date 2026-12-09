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

"""ID sanitization utilities for Google Ads and DV360 source identifiers."""

import os
import re
from typing import Any, Mapping, Optional

# BigQuery identifiers we interpolate into SQL. Values stay query parameters.
_BQ_IDENTIFIER = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,127}$')


def sanitize_gads_id(raw_id: Any) -> str:
  """Strips hyphens and whitespace from a Google Ads ID to return a clean numerical string.

  Args:
      raw_id: The ID string or integer from a spreadsheet or API response.

  Returns:
      A sanitized ID string without hyphens or leading/trailing whitespace,
      or an empty string if the ID is empty or placeholder ('n/a', 'None').
  """
  if not raw_id or str(raw_id).strip().lower() in ('none', 'n/a', 'na', 'null'):
    return ''
  return str(raw_id).replace('-', '').strip()


def resolve_source_id_column(explicit: Optional[str] = None) -> str:
  """Returns the BigQuery column used to filter a placement source table.

  Ads reports filter on ``customer_id``. DV360 reports filter on
  ``advertiser_id``. Set ``VET_SOURCE_ID_COLUMN`` to switch; the default keeps
  the Ads column. The name is validated before it is interpolated into SQL.

  Args:
      explicit: Column name to use instead of the environment variable.

  Returns:
      A safe BigQuery identifier.

  Raises:
      ValueError: If the column name is not a plain identifier.
  """
  if explicit is None:
    column = os.environ.get('VET_SOURCE_ID_COLUMN', 'customer_id')
  else:
    column = explicit
  column = (column or '').strip()
  if not _BQ_IDENTIFIER.match(column):
    raise ValueError(
        'VET_SOURCE_ID_COLUMN must be a BigQuery identifier such as'
        ' customer_id or advertiser_id.'
    )
  return column


def entity_id_from_message(
    payload: Mapping[str, Any],
    id_column: str,
) -> Optional[str]:
  """Picks the source-id filter value from a Pub/Sub payload.

  Ads messages send ``customer_id``. DV360 messages send ``advertiser_id``.
  When the configured column is ``customer_id``, that field wins so existing
  Ads behavior is unchanged. Otherwise the configured column is preferred,
  then ``advertiser_id``, then ``customer_id``.

  Args:
      payload: Decoded Pub/Sub JSON object.
      id_column: Column returned by ``resolve_source_id_column``.

  Returns:
      The filter value, or None when the message does not carry one.
  """
  def _text(key: str) -> Optional[str]:
    raw = payload.get(key)
    if raw is None:
      return None
    text = str(raw).strip()
    return text or None

  if id_column == 'customer_id':
    return _text('customer_id') or _text('advertiser_id')
  return _text(id_column) or _text('advertiser_id') or _text('customer_id')
