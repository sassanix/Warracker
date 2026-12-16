"""
Backend Localization Metadata

Frontend UI translations live in locales/<lang>/translation.json (served via
i18next). This module is the single source of truth for the list of supported
language codes used by API validation, /api/locales, migrations, and tests.
"""

# Supported languages
SUPPORTED_LANGUAGES = ['en', 'fr', 'es', 'de', 'it', 'cs', 'nl', 'hi', 'fa', 'ar', 'ru', 'uk', 'zh_CN', 'zh_HK', 'ja', 'pt', 'ko', 'tr', 'pl', 'he', 'da']
DEFAULT_LANGUAGE = 'en'


def get_supported_languages():
    """Get list of supported languages"""
    return SUPPORTED_LANGUAGES


def is_supported_language(language):
    """Check if language is supported"""
    return language in SUPPORTED_LANGUAGES
