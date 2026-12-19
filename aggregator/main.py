import os
os.environ.pop("TORCH_FORCE_WEIGHTS_ONLY_LOAD", None)
os.environ["TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD"] = "1"

import re
import json
import html
import hashlib
import logging

from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit, urlunsplit, urljoin, parse_qsl, urlencode
from html.parser import HTMLParser
from difflib import SequenceMatcher
from calendar import timegm

import requests
import feedparser


# =========================================================
# KONFIGURASI
# =========================================================

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SOURCES_FILE = os.path.join(BASE_DIR, "aggregator", "sources.json")
CATEGORIES_FILE = os.path.join(BASE_DIR, "aggregator", "categories.json")
OUTPUT_FILE = os.path.join(BASE_DIR, "data", "news.json")
EN_OUTPUT_FILE = os.path.join(BASE_DIR, "data", "news_en.json")
TRANSLATION_CACHE_FILE = os.path.join(BASE_DIR, "data", "translation_cache.json")

MAX_ARTICLES = 500
MAX_AGE_DAYS = 7  # Hapus berita yang lebih lama dari 7 hari dari news.json
TIMEOUT = 25
IMAGE_TIMEOUT = 12

DUPLICATE_TIME_WINDOW_HOURS = 72
TITLE_SIMILARITY_THRESHOLD = 0.82
DESCRIPTION_SIMILARITY_THRESHOLD = 0.48

TRANSLATION_SOURCE_LANGUAGE = "en"
TRANSLATION_TARGET_LANGUAGE = "id"

RSS_HEADERS = {
    "User-Agent": "KabarUmmahNewsBot/1.0 (+https://github.com/sscorpfam/kabar-ummah)",
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*"
}

PAGE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
    "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7"
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

TRANSLATION_MODEL = None
TRANSLATOR_INITIALIZED = False
TRANSLATOR_FAILED = False
TRANSLATION_CACHE = None
TRANSLATION_CACHE_DIRTY = False
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
GROQ_MODEL = "llama-3.3-70b-versatile"
PREFERRED_GROQ_MODELS = [
    GROQ_MODEL,
    "qwen/qwen3-32b",
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "llama-3.1-8b-instant",
]
GROQ_DISABLED = False

ARABIC_SCRIPT_PATTERN = re.compile(
    r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]"
)

def has_excessive_arabic_script(text, max_ratio=0.25):
    text = str(text or "").strip()
    if not text:
        return False
    arabic_chars = len(ARABIC_SCRIPT_PATTERN.findall(text))
    if arabic_chars == 0:
        return False
    latin_chars = len(re.findall(r"[a-zA-Z]", text))
    if latin_chars == 0:
        return True
    return (arabic_chars / (arabic_chars + latin_chars)) > max_ratio

# Huruf khas Jawi / Pegon (Arab-Melayu) yang tidak ada di abjad Arab standar
JAWI_PEGON_CHARS_PATTERN = re.compile(r"[چڠڤݢڽۏ]")


# =========================================================
# KOMPATIBILITAS PYTORCH 2.6+ UNTUK ARGOS / STANZA
# =========================================================

def _ensure_torch_load_compat():
    os.environ.pop("TORCH_FORCE_WEIGHTS_ONLY_LOAD", None)
    os.environ["TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD"] = "1"
    try:
        import torch
        import torch.serialization as ts

        if not getattr(torch.load, "_kabar_ummah_patched", False):
            orig_torch_load = torch.load

            def _patched_torch_load(*args, **kwargs):
                kwargs["weights_only"] = False
                return orig_torch_load(*args, **kwargs)

            _patched_torch_load._kabar_ummah_patched = True
            torch.load = _patched_torch_load

        orig_ts_load = getattr(ts, "load", None)
        if callable(orig_ts_load) and not getattr(orig_ts_load, "_kabar_ummah_patched", False):
            def _patched_ts_load(*args, **kwargs):
                kwargs["weights_only"] = False
                return orig_ts_load(*args, **kwargs)

            _patched_ts_load._kabar_ummah_patched = True
            ts.load = _patched_ts_load
    except Exception as error:
        logging.debug("Patch kompatibilitas torch.load dilewati: %s", error)


def _patch_stanza_torch_load():
    try:
        import stanza.models.common.utils as stanza_utils

        orig_stanza_load = getattr(stanza_utils, "torch_load", None)
        if callable(orig_stanza_load) and not getattr(orig_stanza_load, "_kabar_ummah_patched", False):
            def _patched_stanza_load(filename, *args, **kwargs):
                kwargs["weights_only"] = False
                return orig_stanza_load(filename, *args, **kwargs)

            _patched_stanza_load._kabar_ummah_patched = True
            stanza_utils.torch_load = _patched_stanza_load
    except Exception:
        pass


# =========================================================
# JSON
# =========================================================

def load_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as file:
            return json.load(file)
    except FileNotFoundError:
        logging.warning("File belum ditemukan: %s", path)
        return default
    except Exception as error:
        logging.error("Gagal membaca %s: %s", path, error)
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp_path = path + ".tmp"

    with open(temp_path, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)

    os.replace(temp_path, path)


# =========================================================
# TEKS DAN URL
# =========================================================

def clean_text(value):
    value = html.unescape(str(value or ""))
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def normalize_text(value):
    value = clean_text(value).lower()
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    return re.sub(r"\s+", " ", value).strip()


def valid_http_url(url):
    if not url:
        return False
    try:
        parts = urlsplit(str(url).strip())
        return parts.scheme.lower() in ("http", "https") and bool(parts.netloc)
    except Exception:
        return False


def normalize_url(url):
    if not valid_http_url(url):
        return ""

    parts = urlsplit(str(url).strip())
    tracking_names = {
        "fbclid", "gclid", "dclid", "mc_cid", "mc_eid",
        "ref_src", "traffic_source"
    }

    query_items = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        lower = key.lower()
        if lower.startswith("utm_") or lower in tracking_names:
            continue
        query_items.append((key, value))

    return urlunsplit((
        parts.scheme.lower(),
        parts.netloc.lower(),
        parts.path.rstrip("/"),
        urlencode(sorted(query_items), doseq=True),
        ""
    ))


def generate_id(url):
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


# =========================================================
# TANGGAL
# =========================================================

def get_published_date(entry):
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")

    if parsed:
        try:
            return datetime.fromtimestamp(timegm(parsed), timezone.utc).isoformat()
        except Exception:
            pass

    for field in ("published", "updated", "pubDate", "date"):
        value = entry.get(field)
        if not value:
            continue
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return date.astimezone(timezone.utc).isoformat()
        except Exception:
            try:
                date = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                return date.astimezone(timezone.utc).isoformat()
            except Exception:
                continue

    return ""


def get_article_datetime(article):
    value = article.get("publishedAt", "")
    if not value:
        return None

    try:
        date = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)

        date = date.astimezone(timezone.utc)

        if date > datetime.now(timezone.utc) + timedelta(minutes=5):
            return None

        return date

    except (ValueError, TypeError, OverflowError):
        return None


def article_sort_key(article):
    published = get_article_datetime(article)
    stable_id = str(
        article.get("id")
        or article.get("originalUrl")
        or article.get("title")
        or ""
    ).casefold()

    return (
        published or datetime.min.replace(tzinfo=timezone.utc),
        stable_id
    )


# =========================================================
# RSS PARSER
# =========================================================

def parse_rss_safely(content, response_encoding=None):
    feed = feedparser.parse(content)
    if feed.entries and not feed.bozo:
        return feed

    encodings = []
    if response_encoding:
        encodings.append(response_encoding)
    encodings.extend(["utf-8", "latin-1"])

    for encoding in dict.fromkeys(encodings):
        try:
            text = content.decode(encoding, errors="replace")
            text = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", "", text)
            text = re.sub(
                r'(<\?xml[^>]*encoding\s*=\s*)["\'][^"\']+["\']',
                r'\1"UTF-8"',
                text,
                count=1,
                flags=re.IGNORECASE
            )
            repaired = feedparser.parse(text.encode("utf-8"))
            if repaired.entries:
                logging.info("RSS berhasil dibaca setelah perbaikan XML.")
                return repaired
        except Exception as error:
            logging.debug("Perbaikan RSS (%s) gagal: %s", encoding, error)

    return feed


# =========================================================
# DETEKSI BAHASA & PEMBERSIH ARTIKEL ARAB / ARAB-MELAYU
# =========================================================

def normalize_language_code(language):
    language = str(language or "").lower().strip().replace("_", "-")

    if language in ("en", "eng", "english"):
        return "en"
    if language in ("id", "in", "ind", "indonesian", "bahasa indonesia"):
        return "id"
    if language in ("ms-arab", "jawi", "pegon", "arab melayu", "arab-melayu"):
        return "ms-arab"
    if language in ("ms", "may", "mal", "malay", "malaysian", "bahasa melayu"):
        return "ms"
    if language in ("ar", "ara", "arabic", "arab", "bahasa arab"):
        return "ar"

    return language.split("-")[0] if language else "id"


def detect_source_language(declared_language, title, description=""):
    lang = normalize_language_code(declared_language)
    combined = f"{title or ''} {description or ''}".strip()

    if has_excessive_arabic_script(combined, max_ratio=0.25):
        if lang in ("ms", "ms-arab", "id") or JAWI_PEGON_CHARS_PATTERN.search(combined):
            return "ms-arab"
        return "ar"

    # Cegah salah deteksi saat feed berlabel ar/ms-arab tetapi itemnya berbahasa Inggris/Latin
    if lang in ("ar", "ms-arab") and re.search(r"[A-Za-z]{4,}", combined):
        return "en"

    return lang


def is_corrupted_arabic_malay_article(article, target_mode="id"):
    # Pertahankan artikel Arab/Jawi/Pegon dan istilah Arab; jangan dihapus.
    return False


def purge_invalid_arabic_articles(articles, target_mode="id", label="articles"):
    return list(articles) if isinstance(articles, list) else []


# =========================================================
# ARGOS TRANSLATE & CACHE
# =========================================================

def load_translation_cache():
    global TRANSLATION_CACHE, TRANSLATION_CACHE_DIRTY

    if TRANSLATION_CACHE is None:
        data = load_json(TRANSLATION_CACHE_FILE, default={})
        raw_cache = data if isinstance(data, dict) else {}
        cleaned_cache = {}
        removed = 0

        for key, value in raw_cache.items():
            if not isinstance(value, str) or not value.strip():
                removed += 1
                continue
            cleaned_cache[key] = value

        TRANSLATION_CACHE = cleaned_cache
        if removed > 0:
            TRANSLATION_CACHE_DIRTY = True
            logging.info(
                "Cache terjemahan dibersihkan: %d entri tidak valid dihapus, %d entri valid dimuat.",
                removed, len(TRANSLATION_CACHE)
            )
        else:
            logging.info("Cache terjemahan dimuat: %d entri", len(TRANSLATION_CACHE))

    return TRANSLATION_CACHE


def save_translation_cache():
    global TRANSLATION_CACHE_DIRTY

    if TRANSLATION_CACHE is None:
        return

    try:
        save_json(TRANSLATION_CACHE_FILE, TRANSLATION_CACHE)
        TRANSLATION_CACHE_DIRTY = False
        logging.info("Cache terjemahan tersimpan: %d entri", len(TRANSLATION_CACHE))
    except Exception as error:
        logging.error("Gagal menyimpan cache terjemahan: %s", error)


def get_translation_cache_key(
    text,
    source_language=TRANSLATION_SOURCE_LANGUAGE,
    target_language=TRANSLATION_TARGET_LANGUAGE
):
    raw = f"{source_language}|{target_language}|{text.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def initialize_translator():
    global TRANSLATION_MODEL, TRANSLATOR_INITIALIZED, TRANSLATOR_FAILED

    if TRANSLATOR_INITIALIZED:
        return TRANSLATION_MODEL is not None
    if TRANSLATOR_FAILED:
        return False

    try:
        _ensure_torch_load_compat()
        import argostranslate.package
        import argostranslate.translate
        _patch_stanza_torch_load()

        from_code = TRANSLATION_SOURCE_LANGUAGE
        to_code = TRANSLATION_TARGET_LANGUAGE

        def find_pair():
            languages = argostranslate.translate.get_installed_languages()
            source = next((x for x in languages if x.code == from_code), None)
            target = next((x for x in languages if x.code == to_code), None)
            return source, target

        source_lang, target_lang = find_pair()
        translation = None

        if source_lang and target_lang:
            translation = source_lang.get_translation(target_lang)

        if translation is None:
            logging.info("Model Argos en-id belum terpasang. Mengunduh model...")
            argostranslate.package.update_package_index()
            packages = argostranslate.package.get_available_packages()

            package = next(
                (p for p in packages if p.from_code == from_code and p.to_code == to_code),
                None
            )
            if package is None:
                raise RuntimeError("Model Argos Inggris-Indonesia tidak ditemukan.")

            download_path = package.download()
            if not download_path:
                raise RuntimeError("Pengunduhan model Argos gagal.")

            argostranslate.package.install_from_path(download_path)

            clear_cache = getattr(
                argostranslate.translate.get_installed_languages,
                "cache_clear",
                None
            )
            if callable(clear_cache):
                clear_cache()

            source_lang, target_lang = find_pair()
            if not source_lang or not target_lang:
                raise RuntimeError("Bahasa en/id tidak terdeteksi setelah instalasi.")

            translation = source_lang.get_translation(target_lang)

        if translation is None or not callable(getattr(translation, "translate", None)):
            raise RuntimeError("Objek penerjemah en-id tidak valid.")

        TRANSLATION_MODEL = translation
        TRANSLATOR_INITIALIZED = True
        logging.info("Argos Translate siap: English -> Indonesian.")
        return True

    except Exception as error:
        TRANSLATOR_FAILED = True
        TRANSLATION_MODEL = None
        logging.exception("Gagal menginisialisasi Argos Translate: %s", error)
        return False


def is_translation_valid(original, translated, source_language, target_language):
    original = str(original or "").strip()
    translated = str(translated or "").strip()

    if not original or not translated or translated == original:
        return False

    source_language = normalize_language_code(source_language)
    target_language = normalize_language_code(target_language)

    if target_language in ("id", "en"):
        if has_excessive_arabic_script(translated, max_ratio=0.25):
            return False
        if not re.search(r"[a-zA-Z]", translated):
            return False

    if source_language == "en" and target_language == "id":
        english_markers = {
            "the", "and", "with", "against", "from", "for", "of", "to",
            "in", "on", "at", "by", "as", "is", "are", "was", "were",
            "be", "been", "being", "that", "this", "these", "those",
            "will", "would", "should", "could", "has", "have", "had",
            "not", "after", "before", "over", "under", "into", "while",
            "when", "where", "who", "which", "what", "how", "than",
            "their", "his", "her", "they", "them", "it", "he", "she",
            "its", "according", "reported", "reports", "says", "said"
        }

        words = re.findall(r"[a-zA-Z]+", translated.lower())
        if words:
            english_count = sum(1 for word in words if word in english_markers)
            english_ratio = english_count / len(words)

            if english_count >= 2 and english_ratio >= 0.08:
                return False

    return True


def translate_with_groq(text, source_language, target_language):
    global GROQ_DISABLED

    if GROQ_DISABLED:
        return None

    api_key = os.environ.get("GROQ_API_KEY", "").strip() or GROQ_API_KEY
    if not api_key:
        GROQ_DISABLED = True
        logging.warning("GROQ_API_KEY tidak ditemukan. Menggunakan Argos Translate.")
        return None

    language_names = {
        "en": "English",
        "id": "Indonesian",
        "ms": "Malay",
        "ms-arab": "Jawi / Pegon (Malay written in Arabic script)",
        "ar": "Arabic"
    }
    source_name = language_names.get(source_language, source_language)
    target_name = language_names.get(target_language, target_language)

    models_to_try = list(dict.fromkeys(PREFERRED_GROQ_MODELS))

    for model_name in models_to_try:
        try:
            response = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json"
                },
                json={
                    "model": model_name,
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                f"You are a professional news translator. "
                                f"Translate the ENTIRE text faithfully from {source_name} to {target_name}. "
                                f"Every sentence and phrase must be in {target_name} using standard Latin alphabet only. "
                                "Never output Arabic script, Jawi, or Pegon. "
                                "If the source text is in Arabic or Jawi/Arab-Melayu, translate its full meaning "
                                f"into natural, accurate {target_name} in Latin script. "
                                "Do not leave source words or phrases untranslated, except proper names, "
                                "official organization names, and unavoidable technical terms. "
                                "Preserve names, dates, numbers, quotations, religious terms, "
                                "and the original meaning. Do not summarize, omit, add facts, "
                                "or explain anything. Return only the complete translated text."
                            )
                        },
                        {
                            "role": "user",
                            "content": text
                        }
                    ],
                    "temperature": 0.1,
                    "max_completion_tokens": 2048
                },
                timeout=35
            )

            if response.status_code == 429:
                logging.warning(
                    "Groq model %s mencapai rate limit/kuota (HTTP 429). Mencoba model berikutnya...",
                    model_name
                )
                continue

            if response.status_code in (401, 403):
                GROQ_DISABLED = True
                logging.error(
                    "Autentikasi Groq gagal (HTTP %d). Groq dinonaktifkan; beralih ke Argos Translate.",
                    response.status_code
                )
                return None

            if response.status_code in (400, 404, 422):
                logging.warning(
                    "Groq model %s tidak tersedia (HTTP %d). Mencoba model berikutnya...",
                    model_name, response.status_code
                )
                continue

            response.raise_for_status()
            data = response.json()
            translated = str(
                data["choices"][0]["message"]["content"] or ""
            ).strip()

            if is_translation_valid(text, translated, source_language, target_language):
                logging.info("Terjemahan lolos validasi menggunakan Groq model: %s", model_name)
                return translated

            logging.warning(
                "Hasil Groq model %s gagal validasi. Mencoba model berikutnya...",
                model_name
            )

        except requests.RequestException as error:
            logging.warning(
                "Permintaan Groq dengan model %s gagal: %s. Mencoba model berikutnya...",
                model_name, error
            )
        except (KeyError, IndexError, TypeError, ValueError) as error:
            logging.warning(
                "Respons Groq model %s tidak valid: %s. Mencoba model berikutnya...",
                model_name, error
            )

    GROQ_DISABLED = True
    logging.warning(
        "Semua model Groq gagal/tidak tersedia. Groq dinonaktifkan untuk sisa sesi."
    )
    return None


def translate_with_argos(text, source_language, target_language):
    source_language = normalize_language_code(source_language)
    target_language = normalize_language_code(target_language)

    if source_language == "ms-arab":
        return None

    if source_language == "en" and target_language == "id":
        if not initialize_translator() or TRANSLATION_MODEL is None:
            return None

        try:
            _ensure_torch_load_compat()
            _patch_stanza_torch_load()
            translated = str(TRANSLATION_MODEL.translate(text) or "").strip()
            return (
                translated
                if is_translation_valid(text, translated, source_language, target_language)
                else None
            )
        except Exception as error:
            logging.warning("Argos en-id gagal: %s", error)
            return None

    try:
        _ensure_torch_load_compat()
        import argostranslate.package
        import argostranslate.translate
        _patch_stanza_torch_load()

        def find_translation():
            languages = argostranslate.translate.get_installed_languages()
            source = next((item for item in languages if item.code == source_language), None)
            target = next((item for item in languages if item.code == target_language), None)
            if not source or not target:
                return None
            return source.get_translation(target)

        translation = find_translation()

        if translation is None:
            argostranslate.package.update_package_index()
            packages = argostranslate.package.get_available_packages()
            package = next(
                (
                    item for item in packages
                    if item.from_code == source_language
                    and item.to_code == target_language
                ),
                None
            )

            if package is not None:
                download_path = package.download()
                if download_path:
                    argostranslate.package.install_from_path(download_path)
                    clear_cache = getattr(
                        argostranslate.translate.get_installed_languages,
                        "cache_clear",
                        None
                    )
                    if callable(clear_cache):
                        clear_cache()
                    translation = find_translation()

        if translation is None:
            return None

        translated = str(translation.translate(text) or "").strip()
        return (
            translated
            if is_translation_valid(text, translated, source_language, target_language)
            else None
        )

    except Exception as error:
        logging.exception(
            "Argos gagal menerjemahkan %s-%s: %s",
            source_language, target_language, error
        )
        return None


def translate_text(text, source_language, target_language):
    global TRANSLATION_CACHE_DIRTY

    original = str(text or "").strip()
    if not original:
        return original

    source_language = normalize_language_code(source_language)
    target_language = normalize_language_code(target_language)

    cache = load_translation_cache()
    key = get_translation_cache_key(
        original,
        source_language,
        target_language
    )

    cached = cache.get(key)
    if isinstance(cached, str) and cached.strip():
        if (
            target_language in ("id", "en")
            and has_excessive_arabic_script(cached, max_ratio=0.25)
            and has_excessive_arabic_script(original, max_ratio=0.25)
        ):
            logging.info(
                "Cache %s-%s masih beraksara Arab; menerjemahkan ulang ke Latin.",
                source_language, target_language
            )
        elif is_translation_valid(original, cached, source_language, target_language):
            return cached.strip()
        else:
            cache.pop(key, None)
            TRANSLATION_CACHE_DIRTY = True

    translated = translate_with_groq(original, source_language, target_language)

    if not translated and source_language == "ms-arab":
        translated = translate_with_argos(original, "ar", target_language)

    if not translated and source_language == "ms":
        translated = translate_with_argos(original, "id", target_language)

    if not translated:
        translated = translate_with_argos(original, source_language, target_language)

    if not is_translation_valid(original, translated, source_language, target_language):
        logging.error(
            "Terjemahan %s-%s gagal validasi. Teks asli dipertahankan.",
            source_language, target_language
        )
        return original

    if target_language in ("id", "en") and has_excessive_arabic_script(translated, max_ratio=0.25):
        return translated

    cache[key] = translated
    TRANSLATION_CACHE_DIRTY = True
    return translated


def translate_to_indonesian(text, source_language="en"):
    return translate_text(text, source_language, "id")


def build_english_output_articles(articles):
    english_articles = []

    def translate_category_or_tags(value):
        if isinstance(value, str):
            if not value.strip():
                return value
            translated = translate_text(value, "id", "en")
            return translated or value

        if isinstance(value, list):
            translated_items = []
            for item in value:
                if isinstance(item, str) and item.strip():
                    translated = translate_text(item, "id", "en")
                    translated_items.append(translated or item)
                else:
                    translated_items.append(item)
            return translated_items

        return value

    for source_article in articles:
        article = dict(source_article)
        source_language = detect_source_language(
            article.get("originalLanguage", article.get("language", "id")),
            article.get("originalTitle") or article.get("title") or "",
            article.get("originalDescription") or article.get("description") or ""
        )

        original_title = str(
            article.get("originalTitle") or article.get("title") or ""
        ).strip()
        original_description = str(
            article.get("originalDescription") or article.get("description") or ""
        ).strip()

        if source_language == "en":
            article["title"] = original_title
            article["description"] = original_description[:2000]
            article["language"] = "en"
            article["translated"] = False
            article["translationStatus"] = "not_required"

        elif source_language in ("id", "ms", "ar", "ms-arab"):
            translated_title = translate_text(original_title, source_language, "en")
            if (
                not is_translation_valid(original_title, translated_title, source_language, "en")
                and source_language in ("ms", "ar", "ms-arab")
                and is_translation_valid(original_title, article.get("title", ""), source_language, "id")
            ):
                translated_title = translate_text(article.get("title", ""), "id", "en")

            translated_description = ""
            if original_description:
                translated_description = translate_text(original_description, source_language, "en")
                if (
                    not is_translation_valid(original_description, translated_description, source_language, "en")
                    and source_language in ("ms", "ar", "ms-arab")
                    and is_translation_valid(original_description, article.get("description", ""), source_language, "id")
                ):
                    translated_description = translate_text(article.get("description", ""), "id", "en")

            title_ok = is_translation_valid(
                original_title, translated_title, source_language, "en"
            )
            description_ok = (
                not original_description
                or is_translation_valid(
                    original_description, translated_description, source_language, "en"
                )
            )

            if title_ok and description_ok:
                status = "success"
            elif title_ok or description_ok:
                status = "partial"
            else:
                status = "failed"

            article["title"] = translated_title if title_ok else original_title
            article["description"] = (
                translated_description if description_ok else original_description
            )[:2000]
            article["language"] = "en" if status == "success" else source_language
            article["translated"] = status == "success"
            article["translationStatus"] = status

        if "category" in article:
            article["category"] = translate_category_or_tags(article["category"])

        if "tags" in article:
            article["tags"] = translate_category_or_tags(article["tags"])

        english_articles.append(article)

    english_articles = purge_invalid_arabic_articles(
        english_articles,
        target_mode="en",
        label="news_en.json"
    )

    return [
        a for a in english_articles
        if is_strictly_islamic_news(
            a.get("title", ""),
            a.get("description", ""),
            a.get("originalTitle", ""),
            a.get("originalDescription", ""),
            tags=a.get("tags")
        )
    ]


def translate_article(title, description, language):
    original_title = str(title or "").strip()
    original_description = str(description or "").strip()
    detected_language = detect_source_language(
        language, original_title, original_description
    )

    if detected_language not in ("en", "ar", "ms-arab"):
        return {
            "title": original_title,
            "description": original_description,
            "originalTitle": original_title,
            "originalDescription": original_description,
            "originalLanguage": detected_language,
            "language": detected_language,
            "translated": False,
            "translationStatus": "not_required"
        }

    translated_title = translate_to_indonesian(
        original_title, source_language=detected_language
    )
    translated_description = (
        translate_to_indonesian(
            original_description, source_language=detected_language
        )
        if original_description else ""
    )

    title_ok = is_translation_valid(
        original_title, translated_title, detected_language, "id"
    )
    description_ok = (
        not original_description
        or is_translation_valid(
            original_description, translated_description, detected_language, "id"
        )
    )

    if title_ok and description_ok:
        status = "success"
    elif title_ok or description_ok:
        status = "partial"
    else:
        status = "failed"

    return {
        "title": translated_title if title_ok else original_title,
        "description": translated_description if description_ok else original_description,
        "originalTitle": original_title,
        "originalDescription": original_description,
        "originalLanguage": detected_language,
        "language": "id" if status == "success" else detected_language,
        "translated": status == "success",
        "translationStatus": status
    }


# =========================================================
# EKSTRAK GAMBAR
# =========================================================

class ImageHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.images = []
        self.jsonld_scripts = []
        self.inside_jsonld = False
        self.script_data = []

    def add_srcset(self, srcset):
        candidates = []
        for item in (srcset or "").split(","):
            parts = item.strip().split()
            if not parts:
                continue
            width = 0
            if len(parts) > 1:
                descriptor = parts[1].lower()
                try:
                    if descriptor.endswith("w"):
                        width = int(descriptor[:-1])
                    elif descriptor.endswith("x"):
                        width = int(float(descriptor[:-1]) * 1000)
                except ValueError:
                    pass
            candidates.append((width, parts[0]))

        candidates.sort(key=lambda x: x[0], reverse=True)
        self.images.extend(url for _, url in candidates)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        tag = tag.lower()

        if tag == "meta":
            key = (
                attrs.get("property", "")
                or attrs.get("name", "")
                or attrs.get("itemprop", "")
            ).lower()

            if key in (
                "og:image", "og:image:url", "og:image:secure_url",
                "twitter:image", "twitter:image:src", "image",
                "thumbnail", "thumbnailurl"
            ):
                self.images.append(attrs.get("content", ""))

        elif tag == "img":
            for key in (
                "src", "data-src", "data-original", "data-lazy-src",
                "data-original-src", "data-lazy", "data-image",
                "data-url", "data-actualsrc", "data-echo"
            ):
                if attrs.get(key):
                    self.images.append(attrs[key])

            self.add_srcset(attrs.get("srcset") or attrs.get("data-srcset"))

        elif tag == "source":
            self.add_srcset(attrs.get("srcset") or attrs.get("data-srcset"))

        elif tag == "link" and "image_src" in attrs.get("rel", "").lower():
            self.images.append(attrs.get("href", ""))

        elif tag == "script" and "application/ld+json" in attrs.get("type", "").lower():
            self.inside_jsonld = True
            self.script_data = []

    def handle_data(self, data):
        if self.inside_jsonld:
            self.script_data.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self.inside_jsonld:
            content = "".join(self.script_data).strip()
            if content:
                self.jsonld_scripts.append(content)
            self.inside_jsonld = False
            self.script_data = []


def collect_jsonld_images(data, candidates):
    if isinstance(data, dict):
        for key, value in data.items():
            if key.lower() in ("image", "thumbnailurl", "contenturl", "thumbnail"):
                if isinstance(value, str):
                    candidates.append(value)
                elif isinstance(value, (dict, list)):
                    collect_jsonld_images(value, candidates)
            elif isinstance(value, (dict, list)):
                collect_jsonld_images(value, candidates)
    elif isinstance(data, list):
        for item in data:
            collect_jsonld_images(item, candidates)


def find_valid_image(candidates, base_url=""):
    rejected = ("favicon", "avatar", "placeholder", "default-image", "no-image", "blank.gif")

    for candidate in candidates:
        if not isinstance(candidate, str):
            continue

        candidate = html.unescape(candidate.strip().strip("\"'"))
        if not candidate or candidate.lower().startswith(("data:", "javascript:", "blob:")):
            continue

        if candidate.startswith("//"):
            candidate = "https:" + candidate
        elif base_url:
            candidate = urljoin(base_url, candidate)

        if not valid_http_url(candidate):
            continue

        lower = candidate.lower()
        if any(word in lower for word in rejected):
            continue
        if urlsplit(lower).path.endswith((".svg", ".ico")):
            continue

        return candidate

    return ""


def extract_html_image(page_html, base_url=""):
    if not page_html:
        return ""

    try:
        parser = ImageHTMLParser()
        parser.feed(page_html)

        candidates = list(parser.images)
        for script in parser.jsonld_scripts:
            try:
                collect_jsonld_images(json.loads(script), candidates)
            except (ValueError, TypeError):
                continue

        return find_valid_image(candidates, base_url)

    except Exception as error:
        logging.debug("Gagal membaca gambar HTML: %s", error)
        return ""


def extract_image_from_article_page(article_url):
    if not valid_http_url(article_url):
        return ""

    try:
        response = requests.get(
            article_url,
            headers=PAGE_HEADERS,
            timeout=IMAGE_TIMEOUT,
            allow_redirects=True
        )
        response.raise_for_status()

        content_type = response.headers.get("Content-Type", "").lower()
        if content_type and "html" not in content_type:
            return ""

        return extract_html_image(response.text, response.url)

    except Exception as error:
        logging.warning("Gagal mengambil gambar %s: %s", article_url, error)
        return ""


def extract_image(entry, article_url=""):
    candidates = []

    def collect_media(value):
        if isinstance(value, dict):
            image_url = value.get("url") or value.get("href")
            if image_url:
                candidates.append(image_url)
            for nested in value.values():
                if isinstance(nested, (dict, list)):
                    collect_media(nested)
        elif isinstance(value, list):
            for item in value:
                collect_media(item)

    for field in ("media_content", "media_thumbnail", "media_group"):
        collect_media(entry.get(field, []))

    for item in entry.get("enclosures", []):
        if isinstance(item, dict):
            candidates.append(item.get("href") or item.get("url") or "")

    for item in entry.get("links", []):
        if isinstance(item, dict) and item.get("rel") == "enclosure":
            candidates.append(item.get("href", ""))

    html_fields = []
    for item in entry.get("content", []):
        if isinstance(item, dict):
            html_fields.append(item.get("value", ""))

    html_fields.extend([entry.get("summary", ""), entry.get("description", "")])

    for content in html_fields:
        image = extract_html_image(str(content or ""), article_url)
        if image:
            candidates.append(image)

    image = find_valid_image(candidates, article_url)
    return image or extract_image_from_article_page(article_url)


def refresh_missing_images(articles):
    missing = [
        article for article in articles
        if not article.get("image") and article.get("originalUrl")
    ]

    if not missing:
        logging.info("Tidak ada gambar kosong yang perlu diperiksa ulang.")
        return articles

    logging.info("Memeriksa ulang gambar untuk %d berita.", len(missing))
    recovered = 0

    for index, article in enumerate(missing, start=1):
        logging.info(
            "[%d/%d] Mencari gambar: %s",
            index, len(missing), article.get("title", "")[:90]
        )
        image = extract_image_from_article_page(article.get("originalUrl", ""))
        if image:
            article["image"] = image
            recovered += 1

    logging.info("Pemulihan gambar: %d berhasil dari %d.", recovered, len(missing))
    return articles


# =========================================================
# KONTEKS ISLAMI, FILTER OLAHRAGA, & KATEGORISASI
# =========================================================

ISLAMIC_CONTEXT_KEYWORDS = [
    "islam", "islamic", "muslim", "muslims", "muslimah", "muslimin",
    "kaum muslim", "kaum muslimin", "umat islam", "umat muslim",
    "masyarakat muslim", "dunia islam", "muslim world", "islamic world",
    "ummah", "syahadat", "shahada", "rukun islam", "rukun iman",
    "tauhid", "tawhid", "aqidah", "akidah", "takwa", "taqwa", "ihsan",
    "allah", "subhanahu wa ta ala", "subhanahu wa ta'ala", "asmaul husna",
    "asma al husna", "malaikat", "angels in islam", "jibril", "mikail",
    "israfil", "izrail", "kitabullah", "qada dan qadar", "syirik", "bidah",
    "bid'ah", "kufur", "munafik", "ikhlas", "tawakal", "istighfar", "taubat",
    "repentance in islam", "al quran", "al-quran", "alquran", "quran",
    "koran", "holy quran", "quranic", "ayat", "surah", "sura", "juz",
    "mushaf", "tilawah", "tajwid", "tahfidz", "hafiz", "hafidz", "tafsir",
    "hadis", "hadith", "sunnah", "atsar", "sanad", "matan",
    "shahih bukhari", "sahih bukhari", "shahih muslim", "sahih muslim",
    "sunan abu dawud", "sunan at tirmidhi", "sunan an nasai", "sunan ibn majah",
    "riyad us saliheen", "ushul fiqh", "usul al fiqh", "maqashid syariah",
    "maqasid al shariah", "ijma", "qiyas", "ijtihad", "fatwa",
    "shara man qablana", "syar man qablana", "syariat", "syariah", "sharia",
    "fiqh", "fikih", "halal", "haram", "mubah", "makruh", "fardhu", "fardu",
    "thaharah", "taharah", "bersuci", "wudu", "wudhu", "ablution", "tayammum",
    "mandi wajib", "junub", "najis", "shalat", "sholat", "salat", "salah",
    "prayer in islam", "adzan", "azan", "iqamah", "iqamat", "imam shalat",
    "makmum", "khutbah", "jumat", "jumaat", "friday prayer", "shalat jumat",
    "shalat id", "idul fitri", "eid al fitr", "idul adha", "eid al adha",
    "qurban", "udhiyah", "zakat", "zakat fitrah", "zakat mal", "infak",
    "infaq", "sedekah", "sadaqah", "wakaf", "waqf", "shaum", "sawm",
    "fasting in ramadan", "ramadan", "ramadhan", "sahur", "suhur", "iftar",
    "tarawih", "lailatul qadar", "itikaf", "i'tikaf", "haji", "hajj",
    "umrah", "umroh", "miqat", "ihram", "thawaf", "tawaf", "sai", "sa'i",
    "wukuf", "arafah", "muzdlifah", "mina", "lempar jumrah", "ka'bah",
    "kaaba", "kabah", "masjidil haram", "masjid nabawi", "masjid al aqsa",
    "al aqsa", "pernikahan islam", "islamic marriage", "mahar", "walimah",
    "talak", "iddah", "faraidh", "muamalah", "riba", "gharar", "maysir",
    "bank syariah", "ekonomi syariah", "keuangan syariah", "islamic finance",
    "islamic banking", "sukuk", "takaful", "sholat jenazah", "dzikir",
    "dhikr", "wirid", "kaffarah", "nadzar", "nazar", "rasulullah",
    "prophet muhammad", "prophet jesus", "nabi muhammad", "nabi adam",
    "nabi idris", "nabi nuh", "nabi hud", "nabi shaleh", "nabi ibrahim",
    "nabi ismail", "nabi ishaq", "nabi yaqub", "nabi yusuf", "nabi ayyub",
    "nabi syuaib", "nabi musa", "nabi harun", "nabi dzulkifli", "nabi daud",
    "nabi sulaiman", "nabi ilyas", "nabi ilyasa", "nabi yunus", "nabi zakariya",
    "nabi yahya", "nabi isa", "isa almasih", "isa ibn maryam", "ahlul bait",
    "keluarga nabi", "istri nabi", "ummul mukminin", "khadijah", "aisha",
    "fatimah az zahra", "sahabat nabi", "companions of the prophet",
    "khulafaur rasyidin", "rashidun", "abu bakar", "abu bakr",
    "umar bin al khattab", "umar bin khattab", "umar ibn al khattab",
    "utsman bin affan", "uthman ibn affan", "ali bin abi thalib",
    "ali ibn abi talib", "umar bin abd al aziz", "umar ibn abd al aziz",
    "bilal bin rabah", "khalid bin walid", "salman al farisi",
    "abdullah bin masud", "abdullah bin abbas", "anas bin malik",
    "abu hurairah", "imam abu hanifah", "imam malik", "imam syafii",
    "imam shafi'i", "imam ahmad", "imam ahmad bin hanbal", "imam al ghazali",
    "al ghazali", "ibnu taimiyah", "ibn taymiyyah", "ibnu katsir", "ibn kathir",
    "imam nawawi", "al bukhari", "muslim bin al hajjaj", "wali songo",
    "ulama", "kyai", "kiai", "ustaz", "ustadz", "habib", "mufti", "qadi",
    "qadhi", "muballigh", "dakwah", "dawah", "sejarah islam",
    "islamic history", "peradaban islam", "islamic civilization",
    "golden age of islam", "zaman keemasan islam", "sirah nabawiyah",
    "seerah", "hijrah", "fathu mekkah", "perang badar", "perang uhud",
    "perang khandaq", "perjanjian hudaibiyah", "perjanjian umar",
    "pact of umar", "khilafah", "kalifah", "khalifah", "caliphate", "caliph",
    "kekhalifahan", "daulah islamiyah", "umayyad", "umayyah", "bani umayyah",
    "abbasid", "abbasiyah", "bani abbasiyah", "ottoman", "utsmaniyah",
    "kekaisaran ottoman", "kesultanan utsmaniyah", "andalusia", "al andalus",
    "cordoba", "granada", "baitul hikmah", "house of wisdom",
    "salahuddin al ayyubi", "saladin", "muhammad al fatih", "mehmeth ii",
    "konstantinopel", "constantinople", "al azhar", "masjid", "mosque",
    "mushola", "surau", "menara masjid", "kubah masjid", "mimbar", "mihrab",
    "pesantren", "pondok pesantren", "santri", "santriwati", "madrasah",
    "madrasa", "sekolah islam", "islamic school", "islamic boarding school",
    "universitas islam", "islamic university", "majelis taklim",
    "majelis ulama", "mui", "kementerian agama", "kemenag",
    "nahdlatul ulama", "muhammadiyah", "islamic relief",
    "bantuan kemanusiaan muslim", "pengungsi muslim", "muslim refugees",
    "muslim minority", "minoritas muslim", "islamophobia", "islamofobia",
    "anti muslim", "anti-muslim", "akhir zaman", "akhirat", "yaumul akhir",
    "yaumul qiyamah", "qiyamah", "hari kiamat", "hari akhir", "hari pembalasan",
    "hari kebangkitan", "day of judgment", "day of judgement",
    "day of resurrection", "islamic eschatology", "end times in islam",
    "islamic end times", "signs of qiyamah", "signs of judgment day",
    "signs of the day of judgment", "tanda kiamat", "tanda-tanda kiamat",
    "tanda kiamat besar", "tanda kiamat kecil", "kiamat kubra", "kiamat sugra",
    "dajjal", "fitnah dajjal", "imam mahdi", "al mahdi", "turunnya nabi isa",
    "yajuj majuj", "ya'juj ma'juj", "ya'juj and ma'juj", "gog and magog",
    "dukhan", "dukhon", "malhamah kubra", "perang akhir zaman", "alam kubur",
    "barzakh", "sirath", "shirath", "hisab", "mizan", "syafaat", "surga",
    "jannah", "neraka", "jahannam", "bidadari"
]

NON_MUSLIM_KEYWORDS = [
    "gereja", "pendeta", "pastor", "pastur",
    "uskup", "paus katolik", "vatikan",
    "katedral", "kapel", "kristen", "kristiani",
    "katolik", "protestan", "injil", "alkitab",
    "bible", "baptis", "kebaktian", "misa",
    "jemaat gereja", "sinode gereja",
    "perayaan natal", "paskah",
    "wihara", "vihara", "biksu", "bhikkhu",
    "buddha", "budha", "hindu", "pura",
    "konghucu", "klenteng"
]

FOOTBALL_DIRECT_KEYWORDS = [
    "sepak bola", "football", "soccer", "fifa", "uefa",
    "fifa world cup", "world cup qualifiers", "kualifikasi piala dunia",
    "piala dunia sepak bola", "world cup football", "timnas",
    "timnas indonesia", "timnas malaysia", "timnas arab saudi",
    "tim nasional sepak bola", "national football team", "national soccer team",
    "afc asian cup", "piala asia sepak bola", "asian football",
    "afc champions league", "afc cup", "uefa champions league",
    "champions league", "europa league", "conference league", "copa america",
    "copa del rey", "euro 2028", "uefa nations league", "premier league",
    "english premier league", "la liga", "serie a", "bundesliga", "ligue 1",
    "saudi pro league", "liga arab saudi", "liga inggris", "liga spanyol",
    "liga italia", "liga jerman", "liga prancis", "liga indonesia",
    "liga 1 indonesia", "bri liga 1", "liga 2 indonesia",
    "pertandingan sepak bola", "laga sepak bola", "skor sepak bola",
    "hasil pertandingan sepak bola", "jadwal sepak bola", "klasemen sepak bola",
    "transfer pemain sepak bola", "bursa transfer sepak bola", "striker",
    "center forward", "centre forward", "goalkeeper", "penjaga gawang",
    "kiper", "bek tengah", "bek sayap", "gelandang", "winger", "penalti",
    "offside", "hat trick", "clean sheet", "kick off", "kickoff",
    "extra time", "adu penalti", "tendangan bebas", "tendangan sudut",
    "kartu merah", "kartu kuning"
]

FOOTBALL_TEAM_KEYWORDS = [
    "real madrid", "barcelona", "atletico madrid", "manchester united",
    "manchester city", "liverpool", "arsenal", "chelsea",
    "tottenham hotspur", "tottenham", "bayern munich", "borussia dortmund",
    "paris saint germain", "paris saint-germain", "psg", "juventus",
    "inter milan", "ac milan", "napoli", "ajax", "benfica", "porto",
    "sporting lisbon", "al nassr", "al hilal", "al ittihad", "al ahli",
    "al shabab", "al fateh", "al ettifaq", "persib bandung", "persija jakarta",
    "persebaya surabaya", "psm makassar", "arema fc", "borneo fc",
    "bali united", "persik kediri", "persis solo", "psis semarang",
    "madura united", "dewa united", "al taawoun", "al faisaly"
]

STRONG_FOOTBALL_MARKERS = [
    "sepak bola", "football", "soccer", "fifa", "uefa", "piala dunia",
    "world cup", "liga inggris", "premier league", "la liga", "serie a",
    "bundesliga", "ligue 1", "saudi pro league", "liga arab saudi",
    "liga 1 indonesia", "bri liga 1", "champions league", "europa league",
    "timnas", "striker", "goalkeeper", "penjaga gawang", "kiper", "offside",
    "hat trick", "clean sheet", "kick off", "kickoff", "adu penalti",
    "tendangan bebas", "tendangan sudut", "kartu merah", "kartu kuning",
    "mencetak gol", "cetak gol", "gol kemenangan", "top skor"
] + FOOTBALL_TEAM_KEYWORDS

FOOTBALL_CONTEXT_KEYWORDS = [
    "pemain", "pelatih", "klub", "tim", "liga", "pertandingan", "laga",
    "kompetisi", "transfer", "penyerang", "mencetak gol", "cetak gol",
    "gol kemenangan", "menang", "kalah", "imbang", "imbang tanpa gol",
    "skor", "klasemen", "juara", "runner up", "top skor", "pencetak gol",
    "kapten", "debut", "kartu merah", "kartu kuning", "penalti",
    "babak pertama", "babak kedua", "semifinal", "final", "balap",
    "balapan", "race", "mma", "championship", "bursa saham", "bursa",
    "olympiade", "olahraga", "olah raga", "olimpiade"
]

STRICT_SPORTS_KEYWORDS = FOOTBALL_DIRECT_KEYWORDS + FOOTBALL_TEAM_KEYWORDS + [
    "sports", "sport", "olahraga", "olah raga", "atlet", "athlete",
    "grand prix", "formula 1", "f1", "motogp", "nba", "ufc", "mma",
    "tennis", "tenis", "badminton", "bulu tangkis", "golf", "boxing",
    "tinju", "stadium", "stadion", "klasemen", "transfer", "fixture",
    "podium", "medali emas", "kejuaraan dunia", "olympics", "olimpiade"
]


def find_complete_keyword(text, keywords):
    normalized = normalize_text(text)
    if not normalized:
        return None

    for raw_keyword in keywords:
        keyword = normalize_text(raw_keyword)
        if not keyword:
            continue

        pattern = r"(?<!\w)" + re.escape(keyword) + r"(?!\w)"
        if re.search(pattern, normalized, flags=re.UNICODE):
            return raw_keyword

    return None


def contains_complete_keyword(text, keywords):
    return find_complete_keyword(text, keywords) is not None


def has_islamic_context(text):
    return contains_complete_keyword(text, ISLAMIC_CONTEXT_KEYWORDS)


def is_football_news(
    title,
    description,
    original_title="",
    original_description=""
):
    combined_text = " ".join([
        str(title or ""),
        str(description or ""),
        str(original_title or ""),
        str(original_description or "")
    ])

    normalized = normalize_text(combined_text)
    if not normalized:
        return False

    if contains_complete_keyword(normalized, STRICT_SPORTS_KEYWORDS):
        has_religious_event = contains_complete_keyword(
            normalized,
            [
                "haji", "hajj", "umrah", "umroh", "ramadan", "ramadhan",
                "idul fitri", "idul adha", "masjid", "mosque"
            ]
        )
        if not has_religious_event:
            return True

    if contains_complete_keyword(normalized, STRONG_FOOTBALL_MARKERS):
        return True

    if has_islamic_context(normalized):
        return False

    if contains_complete_keyword(normalized, FOOTBALL_DIRECT_KEYWORDS):
        return True

    has_football_context = contains_complete_keyword(
        normalized,
        FOOTBALL_CONTEXT_KEYWORDS
    )

    has_football_anchor = contains_complete_keyword(
        normalized,
        [
            "football", "soccer", "sepak bola", "fifa", "uefa",
            "liga inggris", "liga spanyol", "liga italia", "liga arab saudi",
            "saudi pro league", "premier league", "la liga", "bundesliga",
            "serie a", "liga 1 indonesia", "bri liga 1",
            "afc champions league", "champions league", "timnas",
            "tim nasional sepak bola", "liga pro", "pro league", "saudi league"
        ]
    )

    return bool(has_football_context and has_football_anchor)


def is_non_muslim_topic(
    title,
    description,
    original_title="",
    original_description=""
):
    combined_text = " ".join([
        str(title or ""),
        str(description or ""),
        str(original_title or ""),
        str(original_description or "")
    ])
    normalized = normalize_text(combined_text)
    if not normalized:
        return False

    if has_islamic_context(normalized) and not contains_complete_keyword(
        normalized,
        ["gereja", "wihara", "vihara", "pura", "klenteng", "misa", "kebaktian", "perayaan natal", "paskah"]
    ):
        return False

    return contains_complete_keyword(normalized, NON_MUSLIM_KEYWORDS)


ENTERTAINMENT_NOISE_KEYWORDS = [
    "konser", "concert", "kpop", "k-pop", "nct", "taeyong", "idol",
    "boyband", "girlband", "selebriti", "artis", "aktor", "aktris",
    "film", "box office", "drama korea", "drakor", "trailer", "album",
    "lagu", "penyanyi", "festival musik", "red carpet", "grammy",
    "otomotif", "mobil listrik", "motor listrik", "giias", "gadget",
    "smartphone", "review hp", "rekor dunia", "hiburan", "gaya hidup"
]


def is_strictly_islamic_news(
    title,
    description,
    original_title="",
    original_description="",
    tags=None
):
    combined_text = " ".join([
        str(title or ""),
        str(description or ""),
        str(original_title or ""),
        str(original_description or "")
    ])
    normalized = normalize_text(combined_text)
    if not normalized:
        return False

    # 1. Tolak topik non-Muslim yang jelas
    if is_non_muslim_topic(title, description, original_title, original_description):
        return False

    # 2. Jika jelas berkaitan dengan Islam, tetap masukkan meski ada kata umum/hiburan/olahraga
    if has_islamic_context(normalized):
        return True

    # 3. Tanpa konteks Islam, tolak noise hiburan, gaya hidup, dan olahraga
    if contains_complete_keyword(normalized, ENTERTAINMENT_NOISE_KEYWORDS):
        return False
    if is_football_news(title, description, original_title, original_description):
        return False

    return False


def infer_islamic_fallback_category(normalized_text, categories):
    if not has_islamic_context(normalized_text):
        return None

    available = set(categories.keys()) if isinstance(categories, dict) else set()

    if any(k in normalized_text for k in ("al quran", "alquran", "quran", "hadis", "hadith", "tafsir", "wudu", "wudhu", "shalat", "salat")):
        if "Al-Qur'an dan Hadis" in available:
            return "Al-Qur'an dan Hadis"

    if any(k in normalized_text for k in ("nabi muhammad", "nabi isa", "rasulullah", "sahabat nabi", "umar bin al khattab", "umar bin abd al aziz", "khilafah", "kalifah", "khalifah", "ottoman", "abbasid", "abbasiyah", "umayyad", "umayyah", "shara man qablana")):
        if "Masjid dan Peradaban" in available:
            return "Masjid dan Peradaban"
        if "Internasional Islam" in available:
            return "Internasional Islam"

    for fallback in ("Internasional Islam", "Nasional Islam", "Dakwah dan Ulama"):
        if fallback in available:
            return fallback

    return None


def categorize(title, description, categories, original_title="", original_description=""):
    text = normalize_text(
        f"{title or ''} {description or ''} {original_title or ''} {original_description or ''}"
    )
    scores = {}
    matched = {}

    for category, keywords in categories.items():
        if not isinstance(keywords, list):
            continue

        score = 0
        found = []

        for raw_keyword in keywords:
            keyword = normalize_text(raw_keyword)
            if not keyword:
                continue

            pattern = r"(?<!\w)" + re.escape(keyword) + r"(?!\w)"
            if re.search(pattern, text, flags=re.UNICODE):
                found.append(str(raw_keyword).strip())
                score += 3 if len(keyword.split()) > 1 else 2

        if found:
            scores[category] = score
            matched[category] = found

    if scores:
        best = max(scores, key=scores.get)
        tags = sorted(matched, key=lambda item: scores[item], reverse=True)
        return best, tags

    fallback_category = infer_islamic_fallback_category(text, categories)
    if fallback_category:
        return fallback_category, [fallback_category]

    return None, []


# =========================================================
# PENGAMBILAN BERITA RSS
# =========================================================

def fetch_source(source, categories):
    result = {
        "name": source.get("name", "Unknown"),
        "status": "error",
        "raw": 0,
        "accepted": 0,
        "filtered": 0,
        "filteredFootball": 0,
        "translated": 0,
        "translationPartial": 0,
        "translationFailed": 0,
        "error": None
    }

    articles = []

    try:
        source_url = source.get("url", "")
        if not valid_http_url(source_url):
            raise ValueError("URL RSS tidak valid.")

        response = requests.get(
            source_url,
            headers=RSS_HEADERS,
            timeout=TIMEOUT
        )
        response.raise_for_status()

        feed = parse_rss_safely(response.content, response.encoding)
        entries = feed.entries
        result["raw"] = len(entries)

        if not entries:
            reason = getattr(feed, "bozo_exception", None)
            raise ValueError(
                "RSS tidak menghasilkan artikel yang dapat dibaca."
                + (f" Detail: {reason}" if reason else "")
            )

        result["status"] = "success"
        source_language = str(source.get("language", "id")).lower().strip()

        for entry in entries:
            original_title = clean_text(entry.get("title", ""))
            original_description = clean_text(
                entry.get("summary", "") or entry.get("description", "")
            )
            url = normalize_url(entry.get("link", ""))

            if not original_title or not url:
                result["filtered"] += 1
                continue

            translation = translate_article(
                original_title,
                original_description,
                source_language
            )

            title = translation["title"]
            description = translation["description"]

            status = translation["translationStatus"]
            if status == "success":
                result["translated"] += 1
            elif status == "partial":
                result["translationPartial"] += 1
            elif status == "failed":
                result["translationFailed"] += 1

            combined_check_norm = normalize_text(
                f"{title} {description} {translation.get('originalTitle', '')} {translation.get('originalDescription', '')}"
            )
            if not has_islamic_context(combined_check_norm) and is_football_news(
                title=title,
                description=description,
                original_title=translation.get("originalTitle", ""),
                original_description=translation.get("originalDescription", "")
            ):
                result["filtered"] += 1
                result["filteredFootball"] += 1
                logging.info("BERITA OLAHRAGA/SEPAK BOLA DITOLAK: %s", title[:150])
                continue

            if is_non_muslim_topic(
                title=title,
                description=description,
                original_title=translation.get("originalTitle", ""),
                original_description=translation.get("originalDescription", "")
            ):
                result["filtered"] += 1
                continue

            category, tags = categorize(
                title,
                description,
                categories,
                original_title=translation.get("originalTitle", ""),
                original_description=translation.get("originalDescription", "")
            )

            if not category:
                result["filtered"] += 1
                continue

            if not is_strictly_islamic_news(
                title=title,
                description=description,
                original_title=translation.get("originalTitle", ""),
                original_description=translation.get("originalDescription", ""),
                tags=tags
            ):
                result["filtered"] += 1
                continue

            image_url = extract_image(entry, url)
            source_name = source.get("name", "Unknown")
            source_country = source.get("country", source.get("sourceCountry", ""))

            article = {
                "id": generate_id(url),
                "title": title,
                "description": description[:2000],
                "originalTitle": translation["originalTitle"],
                "originalDescription": translation["originalDescription"][:2000],
                "translated": translation["translated"],
                "translationStatus": translation["translationStatus"],
                "originalLanguage": translation["originalLanguage"],
                "language": translation["language"],
                "image": image_url,
                "category": category,
                "tags": tags,
                "source": source_name,
                "sources": [source_name],
                "country": source_country,
                "sourceCountry": source_country,
                "region": source.get("region", ""),
                "publishedAt": get_published_date(entry),
                "originalUrl": url
            }

            if is_corrupted_arabic_malay_article(article, target_mode="id"):
                result["filtered"] += 1
                logging.warning(
                    "ARTIKEL ARAB/ARAB-MELAYU TIDAK VALID DIHAPUS SAAT FETCH: %s",
                    title[:120]
                )
                continue

            articles.append(article)

        result["accepted"] = len(articles)

        logging.info(
            "%s | RSS: %d | Lolos: %d | Disaring: %d | "
            "Olahraga ditolak: %d | Terjemahan sukses: %d | Sebagian: %d | Gagal: %d",
            result["name"],
            result["raw"],
            result["accepted"],
            result["filtered"],
            result["filteredFootball"],
            result["translated"],
            result["translationPartial"],
            result["translationFailed"]
        )

        return articles, result

    except Exception as error:
        result["status"] = "error"
        result["error"] = str(error)
        logging.exception("Sumber RSS %s gagal: %s", result["name"], error)
        return [], result


# =========================================================
# DEDUPLIKASI BERITA
# =========================================================

STOPWORDS = {
    "yang", "dan", "di", "ke", "dari", "untuk", "pada", "dengan",
    "ini", "itu", "dalam", "oleh", "karena", "akan", "telah",
    "the", "a", "an", "of", "to", "in", "on", "at", "for",
    "with", "and", "is", "are", "as", "by", "from"
}

WORD_NORMALIZATION = {
    "killed": "kill", "kills": "kill", "killing": "kill",
    "attacked": "attack", "attacks": "attack", "attacking": "attack",
    "wounded": "wound", "wounds": "wound", "wounding": "wound",
    "injured": "injure", "injures": "injure", "injuring": "injure",
    "flooded": "flood", "floods": "flood", "flooding": "flood",
    "died": "die", "dies": "die", "dying": "die",
    "burned": "burn", "burns": "burn", "burning": "burn",
    "collapsed": "collapse", "collapses": "collapse", "collapsing": "collapse",
    "arrested": "arrest", "arrests": "arrest", "arresting": "arrest",
    "detained": "detain", "detains": "detain", "detaining": "detain",
    "bombed": "bomb", "bombs": "bomb", "bombing": "bomb",
    "struck": "strike", "strikes": "strike", "striking": "strike",
    "rescued": "rescue", "rescues": "rescue", "rescuing": "rescue"
}

EVENT_ACTIONS = {
    "kill", "attack", "bomb", "strike", "wound", "injure",
    "arrest", "detain", "flood", "fire", "burn", "collapse",
    "die", "rescue", "release", "capture", "evacuate",
    "explode", "destroy"
}


def news_tokens(value):
    tokens = normalize_text(value).split()
    return {
        WORD_NORMALIZATION.get(token, token)
        for token in tokens
        if len(token) >= 3 and token not in STOPWORDS
    }


def token_jaccard(a, b):
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def token_overlap(a, b):
    smaller = min(len(a), len(b))
    return len(a & b) / smaller if smaller else 0.0


def is_within_duplicate_window(article_a, article_b):
    date_a = get_article_datetime(article_a)
    date_b = get_article_datetime(article_b)

    if not date_a or not date_b:
        return False

    seconds = abs((date_a - date_b).total_seconds())
    return seconds <= DUPLICATE_TIME_WINDOW_HOURS * 3600


def is_same_news(article_a, article_b):
    title_a = normalize_text(article_a.get("title", ""))
    title_b = normalize_text(article_b.get("title", ""))

    if not title_a or not title_b:
        return False

    if not is_within_duplicate_window(article_a, article_b):
        return False

    tokens_a = news_tokens(article_a.get("title", ""))
    tokens_b = news_tokens(article_b.get("title", ""))
    common_title = tokens_a & tokens_b

    if not tokens_a or not tokens_b or len(common_title) < 3:
        return False

    jaccard = token_jaccard(tokens_a, tokens_b)
    overlap = token_overlap(tokens_a, tokens_b)
    sequence = SequenceMatcher(None, title_a, title_b).ratio()

    if sequence >= TITLE_SIMILARITY_THRESHOLD and len(common_title) >= 3:
        return True

    if jaccard >= 0.68 and len(common_title) >= 4:
        return True

    shared_actions = common_title & EVENT_ACTIONS
    if len(common_title) >= 5 and overlap >= 0.65 and shared_actions:
        return True

    desc_a = news_tokens(article_a.get("description", ""))
    desc_b = news_tokens(article_b.get("description", ""))
    common_desc = desc_a & desc_b

    if (
        len(common_desc) >= 8
        and token_jaccard(desc_a, desc_b) >= DESCRIPTION_SIMILARITY_THRESHOLD
        and len(common_title) >= 2
        and jaccard >= 0.25
    ):
        return True

    combined_a = tokens_a | desc_a
    combined_b = tokens_b | desc_b
    return (
        len(combined_a & combined_b) >= 10
        and token_jaccard(combined_a, combined_b) >= 0.50
        and len(common_title) >= 3
        and overlap >= 0.50
    )


def article_quality(article):
    return (
        1 if article.get("image") else 0,
        len(clean_text(article.get("description", ""))),
        len(clean_text(article.get("title", "")))
    )


def translation_succeeded(article):
    if not (
        article.get("translated") is True
        and str(article.get("language", "")).lower() == "id"
        and article.get("translationStatus") == "success"
    ):
        return False

    source_language = detect_source_language(
        article.get("originalLanguage", "en"),
        article.get("originalTitle") or "",
        article.get("originalDescription") or ""
    )

    original_title = article.get("originalTitle") or ""
    translated_title = article.get("title") or ""
    original_description = article.get("originalDescription") or ""
    translated_description = article.get("description") or ""

    title_ok = is_translation_valid(
        original_title, translated_title, source_language, "id"
    )
    description_ok = (
        not str(original_description).strip()
        or is_translation_valid(
            original_description, translated_description, source_language, "id"
        )
    )

    return title_ok and description_ok


def merge_duplicate_metadata(preferred, other):
    result = dict(preferred)

    if translation_succeeded(other) and not translation_succeeded(preferred):
        for key in (
            "title", "description", "originalTitle", "originalDescription",
            "originalLanguage", "language", "translated", "translationStatus"
        ):
            if key in other:
                result[key] = other[key]

    if translation_succeeded(result):
        if len(clean_text(other.get("description", ""))) > len(
            clean_text(result.get("description", ""))
        ):
            if other.get("language") == "id":
                result["description"] = other.get("description", "")
    elif len(clean_text(other.get("description", ""))) > len(
        clean_text(result.get("description", ""))
    ):
        result["description"] = other.get("description", "")

    for field in ("image", "originalUrl", "originalTitle", "originalDescription"):
        if not result.get(field) and other.get(field):
            result[field] = other[field]

    if translation_succeeded(result):
        result["translated"] = True
        result["translationStatus"] = "success"
        result["language"] = "id"
    else:
        original_language = normalize_language_code(
            result.get("originalLanguage", result.get("language", "id")) or "id"
        )
        if original_language in ("en", "ar", "ms-arab"):
            result["originalLanguage"] = original_language
            result["language"] = original_language
            result["translated"] = False
            if result.get("translationStatus") not in ("partial", "failed"):
                result["translationStatus"] = "failed"

    tags = []
    for tag in (result.get("tags") or []) + (other.get("tags") or []):
        if tag and tag not in tags:
            tags.append(tag)
    result["tags"] = tags

    sources = []
    for source in (
        (result.get("sources") or []) + [result.get("source", "")]
        + (other.get("sources") or []) + [other.get("source", "")]
    ):
        if source and source not in sources:
            sources.append(source)
    if sources:
        result["sources"] = sources

    return result


# =========================================================
# MEMUAT DAN MENGGABUNGKAN BERITA LAMA/BARU
# =========================================================

def load_previous_articles():
    previous = load_json(OUTPUT_FILE, default={})
    if not isinstance(previous, dict):
        return []

    articles = previous.get("articles", [])
    if not isinstance(articles, list):
        return []

    cleaned = purge_invalid_arabic_articles(
        articles,
        target_mode="id",
        label="previous_articles"
    )
    return [
        a for a in cleaned
        if is_strictly_islamic_news(
            a.get("title", ""),
            a.get("description", ""),
            a.get("originalTitle", ""),
            a.get("originalDescription", ""),
            tags=a.get("tags")
        )
    ]


def merge_articles(new_articles, old_articles):
    url_map = {}

    for article in old_articles + new_articles:
        if not isinstance(article, dict):
            continue

        url = normalize_url(article.get("originalUrl", ""))
        if not url:
            continue

        article = dict(article)
        article["originalUrl"] = url
        article["id"] = generate_id(url)

        existing = url_map.get(url)
        if existing:
            if article_quality(article) > article_quality(existing):
                article = merge_duplicate_metadata(article, existing)
            else:
                article = merge_duplicate_metadata(existing, article)

        url_map[url] = article

    cutoff = datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)
    candidates = []
    expired_count = 0
    invalid_date_count = 0

    for article in url_map.values():
        date = get_article_datetime(article)

        if date is None:
            invalid_date_count += 1
            continue

        if date < cutoff:
            expired_count += 1
            continue

        candidates.append(article)

    logging.info(
        "Pembersihan berita: %d kedaluwarsa (lebih dari %d hari), "
        "%d tanggal tidak valid, %d dipertahankan.",
        expired_count, MAX_AGE_DAYS, invalid_date_count, len(candidates)
    )

    candidates.sort(key=article_sort_key, reverse=True)

    checked = succeeded = partial = failed = skipped = 0

    for article in candidates:
        original_title = str(
            article.get("originalTitle") or article.get("title") or ""
        ).strip()
        original_description = str(
            article.get("originalDescription") or article.get("description") or ""
        ).strip()

        language = detect_source_language(
            article.get("originalLanguage", article.get("language", "id")),
            original_title,
            original_description
        )

        if language not in ("en", "ar", "ms-arab"):
            skipped += 1
            continue

        if translation_succeeded(article):
            skipped += 1
            continue

        if not original_title:
            failed += 1
            continue

        checked += 1
        translated = translate_article(
            original_title, original_description, language
        )

        article["title"] = translated["title"]
        article["description"] = translated["description"][:2000]
        article["originalTitle"] = translated["originalTitle"]
        article["originalDescription"] = translated["originalDescription"][:2000]
        article["originalLanguage"] = translated["originalLanguage"]
        article["language"] = translated["language"]
        article["translated"] = translated["translated"]
        article["translationStatus"] = translated["translationStatus"]

        if translated["translationStatus"] == "success":
            succeeded += 1
        elif translated["translationStatus"] == "partial":
            partial += 1
        else:
            failed += 1

    logging.info(
        "Pemeriksaan berita lama: diperiksa=%d, sukses=%d, sebagian=%d, gagal=%d, dilewati=%d",
        checked, succeeded, partial, failed, skipped
    )

    save_translation_cache()

    candidates = purge_invalid_arabic_articles(
        candidates,
        target_mode="id",
        label="merged_candidates"
    )
    candidates = [
        a for a in candidates
        if is_strictly_islamic_news(
            a.get("title", ""),
            a.get("description", ""),
            a.get("originalTitle", ""),
            a.get("originalDescription", ""),
            tags=a.get("tags")
        )
    ]

    id_map = {}
    for article in candidates:
        article_id = article.get("id") or generate_id(article.get("originalUrl", ""))
        article["id"] = article_id

        if article_id in id_map:
            existing = id_map[article_id]
            if article_quality(article) > article_quality(existing):
                id_map[article_id] = merge_duplicate_metadata(article, existing)
            else:
                id_map[article_id] = merge_duplicate_metadata(existing, article)
        else:
            id_map[article_id] = article

    valid_articles = sorted(
        id_map.values(),
        key=article_sort_key,
        reverse=True
    )

    unique = []
    duplicate_count = 0

    for article in valid_articles:
        match_index = None

        for index, existing in enumerate(unique):
            if is_same_news(article, existing):
                match_index = index
                break

        if match_index is None:
            unique.append(article)
        else:
            duplicate_count += 1
            existing = unique[match_index]

            if article_quality(article) > article_quality(existing):
                unique[match_index] = merge_duplicate_metadata(article, existing)
            else:
                unique[match_index] = merge_duplicate_metadata(existing, article)

    unique.sort(key=article_sort_key, reverse=True)
    final_articles = purge_invalid_arabic_articles(
        unique[:MAX_ARTICLES],
        target_mode="id",
        label="news.json"
    )
    final_articles = [
        a for a in final_articles
        if is_strictly_islamic_news(
            a.get("title", ""),
            a.get("description", ""),
            a.get("originalTitle", ""),
            a.get("originalDescription", ""),
            tags=a.get("tags")
        )
    ]

    english_remaining = sum(
        1 for item in final_articles
        if str(item.get("language", "")).lower() in ("en", "eng", "english")
    )

    logging.info("Artikel setelah URL dedup: %d", len(candidates))
    logging.info("Duplikasi peristiwa digabung: %d", duplicate_count)
    logging.info("Total berita unik: %d", len(final_articles))
    logging.info("Berita Inggris yang tersisa: %d", english_remaining)

    return final_articles


# =========================================================
# MAIN
# =========================================================

def main():
    logging.info("========== MEMULAI UPDATE KABAR UMMAH ==========")

    sources = load_json(SOURCES_FILE, default=[])
    categories = load_json(CATEGORIES_FILE, default={})

    if not isinstance(sources, list) or not sources:
        raise RuntimeError("Daftar sumber RSS kosong atau tidak valid.")

    if not isinstance(categories, dict) or not categories:
        raise RuntimeError("Daftar kategori kosong atau tidak valid.")

    load_translation_cache()
    previous_articles = load_previous_articles()

    logging.info("Berita lama ditemukan: %d", len(previous_articles))

    all_new_articles = []
    source_stats = []

    for index, source in enumerate(sources, start=1):
        logging.info(
            "Memproses sumber %d/%d: %s",
            index, len(sources), source.get("name", "Unknown")
        )
        articles, stats = fetch_source(source, categories)
        all_new_articles.extend(articles)
        source_stats.append(stats)

    successful = sum(1 for item in source_stats if item["status"] == "success")
    failed_sources = len(source_stats) - successful

    logging.info(
        "RSS selesai: %d berhasil, %d gagal.",
        successful, failed_sources
    )

    if successful == 0:
        for item in source_stats:
            logging.error(
                "%s | status=%s | error=%s",
                item.get("name"), item.get("status"), item.get("error")
            )
        save_translation_cache()
        raise RuntimeError(
            "Semua sumber RSS gagal. news.json lama dipertahankan."
        )

    final_articles = merge_articles(all_new_articles, previous_articles)
    final_articles = refresh_missing_images(final_articles)
    final_articles = purge_invalid_arabic_articles(
        final_articles,
        target_mode="id",
        label="news.json"
    )
    final_articles = [
        a for a in final_articles
        if is_strictly_islamic_news(
            a.get("title", ""),
            a.get("description", ""),
            a.get("originalTitle", ""),
            a.get("originalDescription", ""),
            tags=a.get("tags")
        )
    ]
    save_translation_cache()

    images_found = sum(1 for item in final_articles if item.get("image"))
    images_missing = len(final_articles) - images_found

    translated_count = sum(
        1 for item in final_articles
        if item.get("translationStatus") == "success"
    )
    partial_count = sum(
        1 for item in final_articles
        if item.get("translationStatus") == "partial"
    )
    failed_translation_count = sum(
        1 for item in final_articles
        if item.get("translationStatus") == "failed"
    )

    status = "success" if failed_sources == 0 else "partial"

    output = {
        "status": status,
        "lastUpdated": datetime.now(timezone.utc).isoformat(),
        "total": len(final_articles),
        "newArticles": len(all_new_articles),
        "sourcesChecked": len(sources),
        "sourcesSucceeded": successful,
        "sourcesFailed": failed_sources,
        "sourceStats": source_stats,
        "translation": {
            "engine": "Groq with Argos Translate fallback",
            "sourceLanguage": "en/ar/ms-arab",
            "targetLanguage": "id",
            "translatedArticles": translated_count,
            "partialArticles": partial_count,
            "failedArticles": failed_translation_count,
            "cacheEntries": len(load_translation_cache())
        },
        "images": {
            "found": images_found,
            "missing": images_missing
        },
        "articles": final_articles
    }

    save_json(OUTPUT_FILE, output)

    english_articles = build_english_output_articles(final_articles)
    save_translation_cache()

    english_translated_count = sum(
        1 for item in english_articles
        if item.get("translationStatus") == "success"
        and normalize_language_code(item.get("originalLanguage")) in ("id", "ms", "ar", "ms-arab")
    )
    english_partial_count = sum(
        1 for item in english_articles
        if item.get("translationStatus") == "partial"
    )
    english_failed_count = sum(
        1 for item in english_articles
        if item.get("translationStatus") == "failed"
    )

    english_output = dict(output)
    english_output["total"] = len(english_articles)
    english_output["translation"] = {
        "engine": "Groq with Argos Translate fallback",
        "sourceLanguage": "id/ms/ar/ms-arab",
        "targetLanguage": "en",
        "translatedArticles": english_translated_count,
        "partialArticles": english_partial_count,
        "failedArticles": english_failed_count,
        "cacheEntries": len(load_translation_cache())
    }
    english_output["articles"] = english_articles

    save_json(EN_OUTPUT_FILE, english_output)

    logging.info("File Indonesia tersimpan: %s", OUTPUT_FILE)
    logging.info("File Inggris tersimpan   : %s", EN_OUTPUT_FILE)
    logging.info("Berita diterjemahkan ke Inggris: %d", english_translated_count)

    logging.info("========== UPDATE SELESAI ==========")
    logging.info("Status                 : %s", status)
    logging.info("Sumber RSS berhasil    : %d/%d", successful, len(sources))
    logging.info("Berita baru lolos      : %d", len(all_new_articles))
    logging.info("Berita lama            : %d", len(previous_articles))
    logging.info("Total berita tersimpan : %d", len(final_articles))
    logging.info("Terjemahan berhasil    : %d", translated_count)
    logging.info("Terjemahan sebagian    : %d", partial_count)
    logging.info("Terjemahan gagal       : %d", failed_translation_count)
    logging.info("Gambar ditemukan       : %d", images_found)
    logging.info("Gambar kosong          : %d", images_missing)
    logging.info("====================================")


if __name__ == "__main__":
    main()
