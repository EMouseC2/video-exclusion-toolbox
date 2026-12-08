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
"""Country and language signals for channel exclusion.

South Asia here is the SAARC set: India, Pakistan, Bangladesh, Nepal,
Sri Lanka, Bhutan, Maldives, Afghanistan. Arabic script is not treated as
South Asian, because Urdu and Pashto share it with Arabic and Persian.
Those two are recognized from language codes, or from Gemini.
"""

from typing import Optional

SAARC_COUNTRIES = frozenset({
    'IN', 'PK', 'BD', 'NP', 'LK', 'BT', 'MV', 'AF',
})

# BCP-47 primary language subtags.
SOUTH_ASIAN_LANGUAGES = frozenset({
    'hi', 'bn', 'ur', 'ta', 'te', 'ml', 'kn', 'mr', 'gu', 'pa', 'ne', 'si',
    'ps', 'or', 'as', 'sd', 'ks', 'dv', 'mai', 'bho', 'sa', 'ne',
})

# Scripts that are specific to the region. Inclusive ranges.
_SOUTH_ASIAN_SCRIPT_RANGES = (
    (0x0900, 0x097F),  # Devanagari
    (0x0980, 0x09FF),  # Bengali
    (0x0A00, 0x0A7F),  # Gurmukhi
    (0x0A80, 0x0AFF),  # Gujarati
    (0x0B00, 0x0B7F),  # Odia
    (0x0B80, 0x0BFF),  # Tamil
    (0x0C00, 0x0C7F),  # Telugu
    (0x0C80, 0x0CFF),  # Kannada
    (0x0D00, 0x0D7F),  # Malayalam
    (0x0D80, 0x0DFF),  # Sinhala
    (0x0780, 0x07BF),  # Thaana
)


def language_subtag(language: Optional[str]) -> str:
  text = (language or '').strip().lower().replace('_', '-')
  if not text:
    return ''
  return text.split('-', 1)[0]


def text_has_south_asian_script(text: Optional[str]) -> bool:
  for char in text or '':
    code = ord(char)
    for start, end in _SOUTH_ASIAN_SCRIPT_RANGES:
      if start <= code <= end:
        return True
  return False


def language_is_south_asian(
    language: Optional[str],
    text: Optional[str] = '',
) -> bool:
  if language_subtag(language) in SOUTH_ASIAN_LANGUAGES:
    return True
  return text_has_south_asian_script(text)


def country_is_saarc(country: Optional[str]) -> bool:
  return (country or '').strip().upper() in SAARC_COUNTRIES


def country_source_from_metadata(
    country: Optional[str],
    language: Optional[str],
    text: Optional[str] = '',
) -> Optional[str]:
  """snippet when YouTube sent a country, language when only the language says so."""
  if (country or '').strip():
    return 'snippet'
  if language_is_south_asian(language, text):
    return 'language'
  return None


def south_asia_source(
    country: Optional[str],
    language: Optional[str],
    text: Optional[str],
    gemini_south_asia: bool,
) -> Optional[str]:
  """Winning source for a South Asia exclusion, or None."""
  if country_is_saarc(country):
    return 'snippet'
  if language_is_south_asian(language, text):
    return 'language'
  if gemini_south_asia:
    return 'gemini'
  return None
