"""Явные профили локального OCR. Никаких загрузок моделей в процессе обработки."""
from dataclasses import dataclass
from hashlib import file_digest
import os
from pathlib import Path
import re
import subprocess


@dataclass(frozen=True)
class OCRProfile:
    label: str
    languages: tuple[str, ...]
    note: str
    release: str = ''
    expected_hash_env: str = ''
    pinned_sha256: str = ''


PROFILES = {
    'rus': OCRProfile('Русский современный', ('rus',), 'Печатные тексты современной орфографии.'),
    'orus': OCRProfile('Русский дореформенный', ('orus',), 'Экспериментальный Iskra OCR; требуется проверенная модель на worker.',
                       'Iskra 02f34dc42af9f78d022848e83e103b182c9af134', 'ARCHIVE_OCR_ORUS_SHA256',
                       'cac59e7e4b8e29de87a1ab8c831c8abff5bfc4492f137adc3bd31ec9e8bf2a13'),
    'cu': OCRProfile('Церковнославянский (печатный)', ('cu',), 'Экспериментальный профиль современных богослужебных изданий. Пока модель не принята: доступен ручной ввод.',
                     'Church Slavonic OCR v1.0', 'ARCHIVE_OCR_CU_SHA256'),
    'old-slavonic': OCRProfile('Старославянский / ранняя печать', (), 'Отдельной проверенной модели пока нет. Доступна ручная транскрипция.'),
    'lat': OCRProfile('Латынь', ('lat',), 'Печатный латинский текст.'),
    'ell': OCRProfile('Греческий современный', ('ell',), 'Современная греческая орфография.'),
    'grc': OCRProfile('Древнегреческий', ('grc',), 'Древнегреческий текст, в том числе с диакритикой.'),
    'eng': OCRProfile('Английский', ('eng',), 'Печатный английский текст.'),
    'rus+eng': OCRProfile('Русский и английский', ('rus', 'eng'), 'Смешанный современный текст.'),
}

PROFILE_ERRORS = {
    'model_missing': 'Языковая модель не установлена на OCR-worker.',
    'model_unverified': 'Контрольная сумма экспериментальной модели не подтверждена.',
    'profile_unsupported': 'Для этого профиля пока нет поддерживаемой модели.',
    'engine_failed': 'Ошибка OCR-движка.',
    'lease_expired': 'Исчерпан лимит аренды очереди.',
    'scan_changed': 'Версия или целостность скана изменилась.',
}


class ProfileUnavailable(ValueError):
    """Машиночитаемая причина, безопасная для закрытой админки."""


def default_profile():
    # Старый параметр сохраняется как предпочтение для новых/старых pending
    # заданий, но никогда не переопределяет профиль уже поставленного задания.
    return validate_profile(os.getenv('ARCHIVE_OCR_LANGUAGE', 'rus'))


def validate_profile(profile):
    if not isinstance(profile, str) or profile not in PROFILES:
        raise ValueError('Неизвестный профиль OCR.')
    return profile


def _run(args, *, stderr=subprocess.DEVNULL, **kwargs):
    return subprocess.run(['tesseract', *args], stdout=subprocess.PIPE,
                          stderr=stderr, check=True,
                          env={**os.environ, 'OMP_THREAD_LIMIT': '1', 'LC_ALL': 'C'}, **kwargs)


def _data_dir():
    # Выясняем встроенный путь Tesseract (включая его TESSDATA_PREFIX).
    output = _run(['--list-langs'], timeout=5).stdout.decode('utf-8')
    match = re.match(r'^List of available languages in "([^"\r\n]+)"', output)
    if not match:
        raise ProfileUnavailable('model_missing')
    return Path(match.group(1)).resolve()


def _hashes(directory, languages):
    result = {}
    for language in languages:
        path = directory / (language + '.traineddata')
        try:
            if not path.is_file() or not 0 < path.stat().st_size <= 100 * 1024 * 1024:
                raise ProfileUnavailable('model_missing')
            with path.open('rb') as data:
                result[language] = file_digest(data, 'sha256').hexdigest()
        except OSError:
            raise ProfileUnavailable('model_missing') from None
    return result


def setup_profile(profile):
    """Проверка на worker, не предположение на основе окружения web."""
    definition = PROFILES[validate_profile(profile)]
    if not definition.languages:
        raise ProfileUnavailable('profile_unsupported')
    if definition.expected_hash_env:
        expected = os.getenv(definition.expected_hash_env, '')
        if (not definition.pinned_sha256 or not re.fullmatch(r'[0-9a-f]{64}', expected)
                or expected != definition.pinned_sha256):
            raise ProfileUnavailable('model_unverified')
    directory = _data_dir()
    hashes = _hashes(directory, definition.languages)
    if definition.expected_hash_env and hashes[definition.languages[0]] != expected:
        raise ProfileUnavailable('model_unverified')
    version = _run(['--version'], timeout=5).stdout.decode('utf-8').splitlines()[0][:120]
    return directory, {
        'profile': profile,
        'engine_version': version,
        'model_sha256': hashes,
        'model_release': definition.release or 'Tesseract local tessdata',
    }


def run_profile(png, profile):
    directory, provenance = setup_profile(profile)
    languages = PROFILES[profile].languages
    try:
        result = _run(['stdin', 'stdout', '-l', '+'.join(languages), '--tessdata-dir', str(directory)],
                      input=png, timeout=60, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError:
        raise ProfileUnavailable('engine_failed') from None
    # Tesseract может вернуть код 0 и текст при частичной загрузке (rus+eng),
    # даже если существующий traineddata повреждён. Не приписываем текст
    # всем выбранным языкам: диагностика остаётся только в памяти worker.
    if re.search(rb"(?im)^\s*(?:Failed loading language|Error opening data file|"
                 rb"Error reading data file|Tesseract couldn't load any languages)\b", result.stderr):
        raise ProfileUnavailable('engine_failed')
    # Не приписываем результат другой модели при административной замене файлов.
    if _hashes(directory, languages) != provenance['model_sha256']:
        raise ProfileUnavailable('model_unverified')
    return result.stdout.decode('utf-8', errors='strict'), 'tesseract/' + '+'.join(languages), provenance
