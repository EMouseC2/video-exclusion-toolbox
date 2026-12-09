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
"""Keyword loading without a config Sheet."""

from unittest import mock

from keyword_matcher import main


def test_keywords_from_env_newlines_and_json():
  assert main.keywords_from_env('toy unboxing\n\nclickbait') == [
      'toy unboxing',
      'clickbait',
  ]
  assert main.keywords_from_env('["kids song", "asmr eating"]') == [
      'kids song',
      'asmr eating',
  ]
  assert main.keywords_from_env('') is None
  assert main.keywords_from_env('   ') is None


def test_load_keywords_env_skips_bigquery(monkeypatch):
  monkeypatch.setenv('VET_EXCLUSION_KEYWORDS', 'prank video\nget rich quick')
  client = mock.Mock()
  assert main._load_keywords(client) == ['prank video', 'get rich quick']
  client.query.assert_not_called()


def test_load_keywords_falls_back_to_table(monkeypatch):
  monkeypatch.delenv('VET_EXCLUSION_KEYWORDS', raising=False)
  client = mock.Mock()
  client.query.return_value.result.return_value = [
      {'keyword': 'from-table'},
      {'keyword': None},
  ]
  assert main._load_keywords(client) == ['from-table']
  client.query.assert_called_once()
