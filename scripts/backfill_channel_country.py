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
"""Print the one-time country backfill. Does not call YouTube or GCP.

channels.list costs 1 unit per 50 channel ids. About 107,000 stored
channels is 2,140 units. The DV360 channel fetcher reads snippet.country,
snippet.defaultLanguage, and brandingSettings in that same call.

Publish this only after the fetcher that understands refresh_country is
deployed. Do not put an API key in the message.

    gcloud pubsub topics publish vet-dv360-youtube-channel \\
      --project=YOUR_PROJECT \\
      --message='{"refresh_country": true, "date_partition": "all"}'

Rows that already have country_source are skipped. Publish again if the
per-run unit cap stops the job early.
"""

import argparse
import math


def quota_units(channel_count: int, ids_per_call: int = 50) -> int:
  if channel_count < 0:
    raise ValueError('channel_count must be >= 0')
  if ids_per_call < 1:
    raise ValueError('ids_per_call must be >= 1')
  if channel_count == 0:
    return 0
  return math.ceil(channel_count / ids_per_call)


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('--channel-count', type=int, default=107000)
  args = parser.parse_args()
  units = quota_units(args.channel_count)
  print(f'channels={args.channel_count} units={units} ids_per_call=50')
  print(
      'gcloud pubsub topics publish vet-dv360-youtube-channel '
      '--project=YOUR_PROJECT '
      '--message=\'{"refresh_country": true, "date_partition": "all"}\''
  )


if __name__ == '__main__':
  main()
