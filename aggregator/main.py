import os
import re
import json
import html
import time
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

OUTPUT_ID_FILE = os.path.join(BASE_DIR, "data", "news_id.json")
OUTPUT_EN_FILE = os.path.join(BASE_DIR, "data", "news_en.json")
TRANSLATION_CACHE_FILE = os.path.join(BASE_DIR, "data", "translation_cache.json")

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"
GROQ_MODEL = os.environ.get("GROQ_MODEL", "").strip()
GROQ_TIMEOUT = 30
GROQ_MIN_INTERVAL_SEC = 0.35

PREFERRED_GROQ_MODELS = [
    GROQ_MODEL,
    "llama-3.3-70b-versatile",
    "qwen/qwen3-32b",
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "allam-2-7b",
    "llama-3.1-8b-instant",
]

MAX_ARTICLES = 500
MAX_AGE_DAYS = 7  # Hapus berita yang lebih lama dari 7 hari
TIMEOUT = 25
IMAGE_TIMEOUT = 12

DUPLICATE_TIME_WINDOW_HOURS = 72
TITLE_SIMILARITY_THRESHOLD = 0.82
DESCRIPTION_SIMILARITY_THRESHOLD = 0.48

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

GROQ_API_KEY = None
GROQ_RATE_LIMITED = False
GROQ_DISABLED = False
GROQ_LAST_CALL_TS = 0.0
GROQ_ACTIVE_MODELS = None
UNAVAILABLE_GROQ_MODELS = set()
RATE_LIMITED_GROQ_MODELS = set()

ARGOS_MODELS = {}
ARGOS_FAILED_PAIRS = set()

TRANSLATION_CACHE = None
TRANSLATION_CACHE_DIRTY = False


# =========================================================
# JSON & SECRET GROQ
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

    # Penulisan atomik mencegah file JSON terpotong jika proses gagal.
    os.replace(temp_path, path)


def resolve_groq_api_key():
    global GROQ_API_KEY, GROQ_DISABLED

    if GROQ_API_KEY is not None:
        return GROQ_API_KEY

    env_key = (os.environ.get("GROQ_API_KEY") or "").strip()
    if env_key:
        GROQ_API_KEY = env_key
        return GROQ_API_KEY

    candidate_paths = [
        os.path.join(os.getcwd(), "GROQ_API_KEY"),
        os.path.join(BASE_DIR, "GROQ_API_KEY"),
        os.path.join(BASE_DIR, "aggregator", "GROQ_API_KEY"),
        os.path.join(BASE_DIR, "data", "GROQ_API_KEY"),
    ]

    for path in candidate_paths:
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as file:
                    content = file.read().strip()
                    if "=" in content and not content.startswith("gsk_"):
                        content = content.split("=", 1)[1].strip().strip("\"'")
                    if content:
                        GROQ_API_KEY = content
                        logging.info("GROQ_API_KEY dimuat dari file: %s", path)
                        return GROQ_API_KEY
            except Exception as error:
                logging.warning("Gagal membaca file GROQ_API_KEY (%s): %s", path, error)

    GROQ_API_KEY = ""
    GROQ_DISABLED = True
    logging.warning("GROQ_API_KEY tidak ditemukan. Langsung menggunakan Argos Translate.")
    return ""


def get_groq_candidate_models():
    global GROQ_ACTIVE_MODELS

    api_key = resolve_groq_api_key()
    if not api_key or GROQ_DISABLED:
        return []

    if GROQ_ACTIVE_MODELS is None:
        try:
            resp = requests.get(
                GROQ_MODELS_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=15
            )
            if resp.status_code == 200:
                data = resp.json().get("data") or []
                GROQ_ACTIVE_MODELS = {
                    str(item.get("id")).strip()
                    for item in data
                    if isinstance(item, dict) and item.get("id")
                }
                logging.info("Model Groq aktif terdeteksi: %d model", len(GROQ_ACTIVE_MODELS))
            else:
                GROQ_ACTIVE_MODELS = set()
        except Exception as error:
            logging.debug("Gagal mengambil daftar model Groq: %s", error)
            GROQ_ACTIVE_MODELS = set()

    seen = set()
    models = []
    for raw_name in PREFERRED_GROQ_MODELS:
        name = str(raw_name or "").strip()
        if not name or name in seen:
            continue
        if name in UNAVAILABLE_GROQ_MODELS or name in RATE_LIMITED_GROQ_MODELS:
            continue
        if GROQ_ACTIVE_MODELS and name not in GROQ_ACTIVE_MODELS:
            UNAVAILABLE_GROQ_MODELS.add(name)
            continue
        seen.add(name)
        models.append(name)

    return models


# =========================================================
# TEKS, BAHASA, DAN URL
# =========================================================

def clean_text(value):
    value = html.unescape(str(value or ""))
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def normalize_text(value):
    value = clean_text(value).lower()
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    return re.sub(r"\s+", " ", value).strip()


def normalize_lang_code(lang):
    code = str(lang or "id").lower().strip()
    if code in ("id", "ind", "indonesia", "indonesian"):
        return "id"
    if code in ("ms", "may", "malay", "malaysia", "bahasa malaysia", "bahasa melayu"):
        return "ms"
    if code in ("en", "eng", "english"):
        return "en"
    return code or "id"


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
# TANGGAL & PENGURUTAN
# =========================================================

def parse_iso_datetime(value):
    if not value:
        return None
    try:
        date = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return date.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def get_published_date(entry):
    now_utc = datetime.now(timezone.utc)
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")

    if parsed:
        try:
            dt = datetime.fromtimestamp(timegm(parsed), timezone.utc)
            if dt > now_utc:
                dt = now_utc
            return dt.isoformat()
        except Exception:
            pass

    for field in ("published", "updated", "pubDate", "date"):
        value = entry.get(field)
        if not value:
            continue
        try:
            date = parsedate_to_datetime(str(value))
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            dt = date.astimezone(timezone.utc)
            if dt > now_utc:
                dt = now_utc
            return dt.isoformat()
        except Exception:
            date = parse_iso_datetime(value)
            if date is not None:
                if date > now_utc:
                    date = now_utc
                return date.isoformat()

    return now_utc.isoformat()


def get_article_datetime(article):
    return parse_iso_datetime(article.get("publishedAt", ""))


def article_sort_key(article):
    """
    Urutkan berdasarkan waktu masuk/diperbarui (fetchedAt) terbaru lebih dulu,
    lalu publishedAt terbaru. Artikel lama tanpa fetchedAt tetap memakai publishedAt.
    """
    fetch_dt = parse_iso_datetime(article.get("fetchedAt", ""))
    pub_dt = get_article_datetime(article)

    fetch_ts = fetch_dt.timestamp() if fetch_dt else (pub_dt.timestamp() if pub_dt else 0.0)
    pub_ts = pub_dt.timestamp() if pub_dt else 0.0
    return (fetch_ts, pub_ts)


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
# PENERJEMAHAN 2 JALUR: GROQ -> ARGOS TRANSLATE
# =========================================================

CATEGORY_EN_MAP = {
    "Nasional Islam": "National Islam",
    "Internasional Islam": "International Islam",
    "Palestina": "Palestine",
    "Dunia Muslim": "Muslim World",
    "Dakwah dan Ulama": "Da'wah and Scholars",
    "Al-Qur'an dan Hadis": "Quran and Hadith",
    "Pendidikan Islam": "Islamic Education",
    "Pesantren dan Madrasah": "Islamic Boarding Schools",
    "Ekonomi Syariah": "Sharia Economy",
    "Arab Saudi": "Saudi Arabia",
    "Haji dan Umrah": "Hajj and Umrah",
    "Masjid dan Peradaban": "Mosques and Civilization",
    "Sosial dan Kemanusiaan": "Social and Humanitarian",
    "Islamofobia dan Diskriminasi": "Islamophobia and Discrimination",
    "Keluarga dan Muslim": "Muslim Family",
    "Sains dan Teknologi Islam": "Islamic Science and Technology",
    "Akhir zaman": "End Times"
}


def load_translation_cache():
    global TRANSLATION_CACHE

    if TRANSLATION_CACHE is None:
        data = load_json(TRANSLATION_CACHE_FILE, default={})
        TRANSLATION_CACHE = data if isinstance(data, dict) else {}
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


def get_translation_cache_key(text, src_lang, dst_lang):
    raw = f"{src_lang}|{dst_lang}|{text.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def lang_name(code):
    mapping = {
        "id": "Indonesian",
        "ms": "Malay",
        "en": "English"
    }
    return mapping.get(code, code)


def strip_llm_artifacts(text):
    cleaned = str(text or "").strip()
    cleaned = re.sub(r"<think>.*?</think>", "", cleaned, flags=re.DOTALL | re.IGNORECASE).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE).strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def groq_chat_completion(messages, json_mode=False):
    global GROQ_RATE_LIMITED, GROQ_DISABLED, GROQ_LAST_CALL_TS

    api_key = resolve_groq_api_key()
    if not api_key or GROQ_DISABLED or GROQ_RATE_LIMITED:
        return None, None

    candidate_models = get_groq_candidate_models()
    if not candidate_models:
        GROQ_RATE_LIMITED = True
        logging.warning("Semua model Groq tidak tersedia atau terkena limit. Beralih ke Argos Translate.")
        return None, None

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }

    for model_name in candidate_models:
        elapsed = time.monotonic() - GROQ_LAST_CALL_TS
        if elapsed < GROQ_MIN_INTERVAL_SEC:
            time.sleep(GROQ_MIN_INTERVAL_SEC - elapsed)

        payload = {
            "model": model_name,
            "temperature": 0.1,
            "messages": messages
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        try:
            GROQ_LAST_CALL_TS = time.monotonic()
            response = requests.post(
                GROQ_API_URL,
                headers=headers,
                json=payload,
                timeout=GROQ_TIMEOUT
            )

            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After", "")
                try:
                    wait_sec = float(retry_after)
                except ValueError:
                    wait_sec = 0.0

                if 0 < wait_sec <= 2.0:
                    time.sleep(wait_sec)
                    GROQ_LAST_CALL_TS = time.monotonic()
                    response = requests.post(
                        GROQ_API_URL,
                        headers=headers,
                        json=payload,
                        timeout=GROQ_TIMEOUT
                    )

                if response.status_code == 429:
                    RATE_LIMITED_GROQ_MODELS.add(model_name)
                    logging.warning(
                        "Model Groq '%s' terkena limit (429). Beralih ke model berikutnya...",
                        model_name
                    )
                    continue

            if response.status_code in (401, 403):
                GROQ_DISABLED = True
                logging.error(
                    "GROQ_API_KEY ditolak (%d). Langsung beralih ke Argos Translate.",
                    response.status_code
                )
                return None, None

            if response.status_code in (400, 404):
                if json_mode and response.status_code == 400:
                    payload.pop("response_format", None)
                    response = requests.post(
                        GROQ_API_URL,
                        headers=headers,
                        json=payload,
                        timeout=GROQ_TIMEOUT
                    )
                    if response.status_code == 200:
                        data = response.json()
                        choices = data.get("choices") or []
                        if choices:
                            content = strip_llm_artifacts((choices[0].get("message") or {}).get("content"))
                            if content:
                                return content, model_name

                UNAVAILABLE_GROQ_MODELS.add(model_name)
                logging.warning(
                    "Model Groq '%s' tidak tersedia (%d). Beralih ke model berikutnya...",
                    model_name,
                    response.status_code
                )
                continue

            response.raise_for_status()
            data = response.json()
            choices = data.get("choices") or []
            if not choices:
                continue

            content = strip_llm_artifacts((choices[0].get("message") or {}).get("content"))
            if content:
                return content, model_name

        except requests.exceptions.HTTPError as error:
            status_code = getattr(error.response, "status_code", None)
            if status_code == 429:
                RATE_LIMITED_GROQ_MODELS.add(model_name)
                logging.warning("Model Groq '%s' terkena limit (429).", model_name)
            elif status_code in (400, 404):
                UNAVAILABLE_GROQ_MODELS.add(model_name)
                logging.warning("Model Groq '%s' tidak tersedia (%s).", model_name, status_code)
            else:
                logging.warning("HTTP error dari Groq (%s) pada model '%s': %s", status_code, model_name, error)
        except Exception as error:
            logging.warning("Gagal menghubungi Groq (model '%s'): %s", model_name, error)

    if not get_groq_candidate_models():
        GROQ_RATE_LIMITED = True
        logging.warning("Seluruh model Groq sudah limit/tidak tersedia. Beralih ke Argos Translate.")

    return None, None


def translate_via_groq(text, src_lang, dst_lang):
    src_label = lang_name(src_lang)
    dst_label = lang_name(dst_lang)

    messages = [
        {
            "role": "system",
            "content": (
                f"You are a precise Islamic news translator. Translate from {src_label} to {dst_label}. "
                "Preserve Islamic terms, proper names, and journalistic tone accurately. "
                "Return ONLY the translated text with no commentary or quotes."
            )
        },
        {
            "role": "user",
            "content": text
        }
    ]

    translated, model_used = groq_chat_completion(messages, json_mode=False)
    if translated:
        return translated, f"groq:{model_used}"
    return None, None


def translate_article_pair_via_groq(title, description, src_lang, dst_lang):
    src_label = lang_name(src_lang)
    dst_label = lang_name(dst_lang)

    user_payload = json.dumps(
        {"title": title, "description": description},
        ensure_ascii=False
    )

    messages = [
        {
            "role": "system",
            "content": (
                f"You are a precise Islamic news translator. Translate the JSON fields 'title' and 'description' "
                f"from {src_label} to {dst_label}. Preserve Islamic terms, proper names, and meaning accurately. "
                "Return ONLY a valid JSON object with keys 'title' and 'description'."
            )
        },
        {
            "role": "user",
            "content": user_payload
        }
    ]

    raw_response, model_used = groq_chat_completion(messages, json_mode=True)
    if not raw_response:
        return None

    try:
        parsed = json.loads(raw_response)
        if isinstance(parsed, dict):
            t_title = strip_llm_artifacts(parsed.get("title", ""))
            t_desc = strip_llm_artifacts(parsed.get("description", ""))
            if t_title:
                return t_title, t_desc, f"groq:{model_used}"
    except (ValueError, TypeError):
        logging.debug("Gagal mem-parsing respons JSON Groq, fallback ke terjemahan terpisah.")

    return None


def get_argos_translator(from_code, to_code):
    pair_key = f"{from_code}->{to_code}"
    if pair_key in ARGOS_MODELS:
        return ARGOS_MODELS[pair_key]
    if pair_key in ARGOS_FAILED_PAIRS:
        return None

    try:
        import argostranslate.package
        import argostranslate.translate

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
            logging.info("Model Argos %s belum terpasang. Mengunduh model...", pair_key)
            argostranslate.package.update_package_index()
            packages = argostranslate.package.get_available_packages()

            package = next(
                (p for p in packages if p.from_code == from_code and p.to_code == to_code),
                None
            )
            if package is None:
                raise RuntimeError(f"Model Argos {pair_key} tidak tersedia.")

            download_path = package.download()
            if not download_path:
                raise RuntimeError(f"Pengunduhan model Argos {pair_key} gagal.")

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
                raise RuntimeError(f"Bahasa {pair_key} tidak terdeteksi setelah instalasi.")

            translation = source_lang.get_translation(target_lang)

        if translation is None or not callable(getattr(translation, "translate", None)):
            raise RuntimeError(f"Objek penerjemah {pair_key} tidak valid.")

        ARGOS_MODELS[pair_key] = translation
        logging.info("Argos Translate siap untuk %s.", pair_key)
        return translation

    except Exception as error:
        ARGOS_FAILED_PAIRS.add(pair_key)
        logging.warning("Argos Translate tidak tersedia untuk %s: %s", pair_key, error)
        return None


def translate_via_argos(text, src_lang, dst_lang):
    argos_src = "id" if src_lang == "ms" else src_lang
    argos_dst = "id" if dst_lang == "ms" else dst_lang

    if argos_src == argos_dst:
        return None

    translator = get_argos_translator(argos_src, argos_dst)
    if translator is None:
        return None

    try:
        translated = str(translator.translate(text) or "").strip()
        return translated if translated else None
    except Exception:
        logging.exception("Argos gagal menerjemahkan (%s->%s): %s", argos_src, argos_dst, text[:100])
        return None


def translate_text(text, src_lang, dst_lang):
    global TRANSLATION_CACHE_DIRTY

    original = str(text or "").strip()
    src = normalize_lang_code(src_lang)
    dst = normalize_lang_code(dst_lang)

    if not original:
        return original, "not_required"

    if src == dst:
        return original, "not_required"

    cache = load_translation_cache()
    key = get_translation_cache_key(original, src, dst)

    cached = cache.get(key)
    if isinstance(cached, str) and cached.strip():
        return cached.strip(), "cached"

    groq_result, groq_engine = translate_via_groq(original, src, dst)
    if groq_result and groq_result != original:
        cache[key] = groq_result
        TRANSLATION_CACHE_DIRTY = True
        return groq_result, groq_engine

    argos_result = translate_via_argos(original, src, dst)
    if argos_result and argos_result != original:
        cache[key] = argos_result
        TRANSLATION_CACHE_DIRTY = True
        return argos_result, "argos"

    return original, "failed"


def translate_article_fields(title, description, src_lang, dst_lang):
    global TRANSLATION_CACHE_DIRTY

    orig_title = str(title or "").strip()
    orig_desc = str(description or "").strip()
    src = normalize_lang_code(src_lang)
    dst = normalize_lang_code(dst_lang)

    if src == dst:
        return orig_title, orig_desc, "not_required", "not_required"

    cache = load_translation_cache()
    title_key = get_translation_cache_key(orig_title, src, dst) if orig_title else ""
    desc_key = get_translation_cache_key(orig_desc, src, dst) if orig_desc else ""

    cached_title = cache.get(title_key) if title_key else ""
    cached_desc = cache.get(desc_key) if desc_key else ""

    has_cached_title = isinstance(cached_title, str) and bool(cached_title.strip())
    has_cached_desc = (not orig_desc) or (isinstance(cached_desc, str) and bool(cached_desc.strip()))

    if has_cached_title and has_cached_desc:
        return (
            cached_title.strip(),
            cached_desc.strip() if orig_desc else "",
            "cached",
            "cached" if orig_desc else "not_required"
        )

    if not has_cached_title and orig_desc and not has_cached_desc:
        batch_res = translate_article_pair_via_groq(orig_title, orig_desc, src, dst)
        if batch_res is not None:
            t_title, t_desc, engine_label = batch_res
            title_ok = bool(t_title) and t_title != orig_title
            desc_ok = bool(t_desc) and t_desc != orig_desc

            if title_ok:
                cache[title_key] = t_title
                TRANSLATION_CACHE_DIRTY = True
            else:
                t_title, t_eng = translate_text(orig_title, src, dst)
                engine_label = t_eng

            if desc_ok:
                cache[desc_key] = t_desc
                TRANSLATION_CACHE_DIRTY = True
                desc_engine = engine_label
            else:
                t_desc, desc_engine = translate_text(orig_desc, src, dst)

            return t_title, t_desc, engine_label, desc_engine

    final_title, title_engine = translate_text(orig_title, src, dst)
    if orig_desc:
        final_desc, desc_engine = translate_text(orig_desc, src, dst)
    else:
        final_desc, desc_engine = "", "not_required"

    return final_title, final_desc, title_engine, desc_engine


def translate_category_to_en(category_id):
    cat = str(category_id or "").strip()
    if not cat:
        return ""
    if cat in CATEGORY_EN_MAP:
        return CATEGORY_EN_MAP[cat]

    translated, status = translate_text(cat, "id", "en")
    if status != "failed" and translated:
        CATEGORY_EN_MAP[cat] = translated
        return translated
    return cat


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


def sync_article_images(source_articles, target_articles):
    image_by_id = {}
    image_by_url = {}

    for article in source_articles:
        image = article.get("image")
        if not image:
            continue
        if article.get("id"):
            image_by_id[article["id"]] = image
        if article.get("originalUrl"):
            image_by_url[article["originalUrl"]] = image

    for article in target_articles:
        if article.get("image"):
            continue
        image = (
            image_by_id.get(article.get("id", ""))
            or image_by_url.get(article.get("originalUrl", ""))
        )
        if image:
            article["image"] = image


# =========================================================
# KONTEKS ISLAMI, FILTER SEPAK BOLA, & KATEGORISASI
# =========================================================

ISLAMIC_CONTEXT_KEYWORDS = [
    # Umum & identitas keislaman
    "islam",
    "islamic",
    "muslim",
    "muslims",
    "muslimah",
    "muslimin",
    "kaum muslim",
    "kaum muslimin",
    "umat islam",
    "umat muslim",
    "masyarakat muslim",
    "dunia islam",
    "muslim world",
    "islamic world",
    "ummah",
    "umat",
    "syahadat",
    "shahada",
    "rukun islam",
    "rukun iman",

    # Akidah, tauhid & nama/sifat allah
    "tauhid",
    "tawhid",
    "aqidah",
    "akidah",
    "iman",
    "takwa",
    "taqwa",
    "ihsan",
    "allah",
    "subhanahu wa ta ala",
    "subhanahu wa ta'ala",
    "asmaul husna",
    "asma al husna",
    "malaikat",
    "angels in islam",
    "jibril",
    "mikail",
    "israfil",
    "izrail",
    "kitabullah",
    "taurat",
    "zabur",
    "injil dalam islam",
    "qada dan qadar",
    "takdir",
    "syirik",
    "bidah",
    "bid'ah",
    "kufur",
    "munafik",
    "niat",
    "ikhlas",
    "tawakal",
    "istighfar",
    "taubat",
    "repentance in islam",

    # Al-quran, hadis & ilmu keislaman
    "al quran",
    "al-quran",
    "alquran",
    "quran",
    "koran",
    "holy quran",
    "quranic",
    "ayat",
    "surah",
    "sura",
    "juz",
    "mushaf",
    "tilawah",
    "tajwid",
    "tahfidz",
    "hafiz",
    "hafidz",
    "tafsir",
    "hadis",
    "hadith",
    "sunnah",
    "atsar",
    "sanad",
    "matan",
    "shahih bukhari",
    "sahih bukhari",
    "shahih muslim",
    "sahih muslim",
    "sunan abu dawud",
    "sunan at tirmidhi",
    "sunan an nasai",
    "sunan ibn majah",
    "riyad us saliheen",
    "ushul fiqh",
    "usul al fiqh",
    "maqashid syariah",
    "maqasid al shariah",
    "ijma",
    "qiyas",
    "ijtihad",
    "fatwa",
    "shara man qablana",
    "syar man qablana",

    # Fikih & ibadah
    "syariat",
    "syariah",
    "sharia",
    "fiqh",
    "fikih",
    "halal",
    "haram",
    "mubah",
    "makruh",
    "wajib",
    "sunat",
    "fardhu",
    "fardu",
    "thaharah",
    "taharah",
    "bersuci",
    "wudu",
    "wudhu",
    "ablution",
    "tayammum",
    "mandi wajib",
    "junub",
    "najis",
    "shalat",
    "sholat",
    "salat",
    "salah",
    "prayer in islam",
    "adzan",
    "azan",
    "iqamah",
    "iqamat",
    "shaf",
    "imam shalat",
    "makmum",
    "khutbah",
    "jumat",
    "jumaat",
    "friday prayer",
    "shalat jumat",
    "shalat id",
    "idul fitri",
    "eid al fitr",
    "idul adha",
    "eid al adha",
    "qurban",
    "korban",
    "udhiyah",
    "zakat",
    "zakat fitrah",
    "zakat mal",
    "infak",
    "infaq",
    "sedekah",
    "sadaqah",
    "wakaf",
    "waqf",
    "puasa",
    "shaum",
    "sawm",
    "fasting in ramadan",
    "ramadan",
    "ramadhan",
    "sahur",
    "suhur",
    "berbuka",
    "iftar",
    "tarawih",
    "lailatul qadar",
    "itikaf",
    "i'tikaf",
    "haji",
    "hajj",
    "umrah",
    "umroh",
    "miqat",
    "ihram",
    "thawaf",
    "tawaf",
    "sai",
    "sa'i",
    "wukuf",
    "arafah",
    "muzdlifah",
    "mina",
    "lempar jumrah",
    "ka'bah",
    "kaaba",
    "kabah",
    "masjidil haram",
    "masjid nabawi",
    "masjid al aqsa",
    "al aqsa",
    "nikah",
    "pernikahan islam",
    "islamic marriage",
    "mahar",
    "walimah",
    "talak",
    "iddah",
    "waris",
    "faraidh",
    "muamalah",
    "riba",
    "gharar",
    "maysir",
    "bank syariah",
    "ekonomi syariah",
    "keuangan syariah",
    "islamic finance",
    "islamic banking",
    "sukuk",
    "takaful",
    "jenazah",
    "sholat jenazah",
    "doa",
    "dzikir",
    "dhikr",
    "wirid",
    "kaffarah",
    "nadzar",
    "nazar",

    # Para nabi & rasul dalam islam
    "nabi",
    "rasul",
    "rasulullah",
    "prophet muhammad",
    "prophet jesus",
    "nabi muhammad",
    "nabi adam",
    "nabi idris",
    "nabi nuh",
    "nabi hud",
    "nabi shaleh",
    "nabi ibrahim",
    "nabi ismail",
    "nabi ishaq",
    "nabi yaqub",
    "nabi yusuf",
    "nabi ayyub",
    "nabi syuaib",
    "nabi musa",
    "nabi harun",
    "nabi dzulkifli",
    "nabi daud",
    "nabi sulaiman",
    "nabi ilyas",
    "nabi ilyasa",
    "nabi yunus",
    "nabi zakariya",
    "nabi yahya",
    "nabi isa",
    "isa almasih",
    "isa ibn maryam",
    "maryam",
    "ahlul bait",
    "keluarga nabi",
    "istri nabi",
    "ummul mukminin",
    "khadijah",
    "aisha",
    "fatimah az zahra",

    # Sahabat nabi & ulama besar
    "sahabat nabi",
    "companions of the prophet",
    "khulafaur rasyidin",
    "rashidun",
    "abu bakar",
    "abu bakr",
    "umar bin al khattab",
    "umar bin khattab",
    "umar ibn al khattab",
    "umar",
    "utsman bin affan",
    "uthman ibn affan",
    "ali bin abi thalib",
    "ali ibn abi talib",
    "umar bin abd al aziz",
    "umar ibn abd al aziz",
    "bilal bin rabah",
    "khalid bin walid",
    "salman al farisi",
    "abdullah bin masud",
    "abdullah bin abbas",
    "anas bin malik",
    "abu hurairah",
    "imam abu hanifah",
    "imam malik",
    "imam syafii",
    "imam shafi'i",
    "imam ahmad",
    "imam ahmad bin hanbal",
    "imam al ghazali",
    "al ghazali",
    "ibnu taimiyah",
    "ibn taymiyyah",
    "ibnu katsir",
    "ibn kathir",
    "imam nawawi",
    "al bukhari",
    "muslim bin al hajjaj",
    "wali songo",
    "ulama",
    "kyai",
    "kiai",
    "ustaz",
    "ustadz",
    "habib",
    "mufti",
    "qadi",
    "qadhi",
    "dai",
    "da'i",
    "muballigh",
    "dakwah",
    "dawah",

    # Sejarah, kekhalifahan & peradaban islam
    "sejarah islam",
    "islamic history",
    "peradaban islam",
    "islamic civilization",
    "golden age of islam",
    "zaman keemasan islam",
    "sirah nabawiyah",
    "seerah",
    "hijrah",
    "fathu mekkah",
    "perang badar",
    "perang uhud",
    "perang khandaq",
    "perjanjian hudaibiyah",
    "perjanjian umar",
    "pact of umar",
    "khilafah",
    "kalifah",
    "khalifah",
    "caliphate",
    "caliph",
    "kekhalifahan",
    "daulah islamiyah",
    "umayyad",
    "umayyah",
    "bani umayyah",
    "abbasid",
    "abbasiyah",
    "bani abbasiyah",
    "ottoman",
    "utsmaniyah",
    "kekaisaran ottoman",
    "kesultanan utsmaniyah",
    "andalusia",
    "al andalus",
    "cordoba",
    "granada",
    "baitul hikmah",
    "house of wisdom",
    "salahuddin al ayyubi",
    "saladin",
    "muhammad al fatih",
    "mehmeth ii",
    "konstantinopel",
    "constantinople",
    "istanbul",
    "baghdad",
    "damaskus",
    "kairo",
    "al azhar",
    "masjid",
    "mosque",
    "mushola",
    "surau",
    "menara masjid",
    "kubah masjid",
    "mimbar",
    "mihrab",

    # Pendidikan, organisasi & kemasyarakatan islam
    "pesantren",
    "pondok pesantren",
    "santri",
    "santriwati",
    "madrasah",
    "madrasa",
    "sekolah islam",
    "islamic school",
    "islamic boarding school",
    "universitas islam",
    "islamic university",
    "majelis taklim",
    "majelis ulama",
    "mui",
    "kementerian agama",
    "kemenag",
    "nahdlatul ulama",
    "muhammadiyah",
    "islamic relief",
    "bantuan kemanusiaan muslim",
    "pengungsi muslim",
    "muslim refugees",
    "muslim minority",
    "minoritas muslim",
    "islamophobia",
    "islamofobia",
    "anti muslim",
    "anti-muslim",

    # Eskatologi, akhir zaman & akhirat
    "akhir zaman",
    "akhirat",
    "yaumul akhir",
    "yaumul qiyamah",
    "qiyamah",
    "hari kiamat",
    "hari akhir",
    "hari pembalasan",
    "hari kebangkitan",
    "day of judgment",
    "day of judgement",
    "day of resurrection",
    "islamic eschatology",
    "end times in islam",
    "islamic end times",
    "signs of qiyamah",
    "signs of judgment day",
    "signs of the day of judgment",
    "tanda kiamat",
    "tanda-tanda kiamat",
    "tanda kiamat besar",
    "tanda kiamat kecil",
    "kiamat kubra",
    "kiamat sugra",
    "dajjal",
    "fitnah dajjal",
    "imam mahdi",
    "al mahdi",
    "turunnya nabi isa",
    "yajuj majuj",
    "ya'juj ma'juj",
    "ya'juj and ma'juj",
    "gog and magog",
    "dukhan",
    "dukhon",
    "malhamah kubra",
    "perang akhir zaman",
    "alam kubur",
    "barzakh",
    "sirath",
    "shirath",
    "hisab",
    "mizan",
    "syafaat",
    "surga",
    "jannah",
    "neraka",
    "jahannam",
    "bidadari"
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
    "sepak bola",
    "football",
    "soccer",
    "fifa",
    "uefa",
    "fifa world cup",
    "world cup qualifiers",
    "kualifikasi piala dunia",
    "piala dunia sepak bola",
    "world cup football",
    "timnas",
    "timnas indonesia",
    "timnas malaysia",
    "timnas arab saudi",
    "tim nasional sepak bola",
    "national football team",
    "national soccer team",
    "afc asian cup",
    "piala asia sepak bola",
    "asian football",
    "afc champions league",
    "afc cup",
    "uefa champions league",
    "champions league",
    "europa league",
    "conference league",
    "copa america",
    "copa del rey",
    "euro 2028",
    "uefa nations league",
    "premier league",
    "english premier league",
    "la liga",
    "serie a",
    "bundesliga",
    "ligue 1",
    "saudi pro league",
    "liga arab saudi",
    "liga inggris",
    "liga spanyol",
    "liga italia",
    "liga jerman",
    "liga prancis",
    "liga indonesia",
    "liga 1 indonesia",
    "bri liga 1",
    "liga 2 indonesia",
    "pertandingan sepak bola",
    "laga sepak bola",
    "skor sepak bola",
    "hasil pertandingan sepak bola",
    "jadwal sepak bola",
    "klasemen sepak bola",
    "transfer pemain sepak bola",
    "bursa transfer sepak bola",
    "striker",
    "center forward",
    "centre forward",
    "goalkeeper",
    "penjaga gawang",
    "kiper",
    "bek tengah",
    "bek sayap",
    "gelandang",
    "winger",
    "penalti",
    "offside",
    "hat trick",
    "clean sheet",
    "kick off",
    "kickoff",
    "extra time",
    "adu penalti",
    "tendangan bebas",
    "tendangan sudut",
    "kartu merah",
    "kartu kuning"
]

FOOTBALL_TEAM_KEYWORDS = [
    "real madrid", "barcelona", "atletico madrid",
    "manchester united", "manchester city", "liverpool",
    "arsenal", "chelsea", "tottenham hotspur", "tottenham",
    "bayern munich", "borussia dortmund",
    "paris saint germain", "paris saint-germain", "psg",
    "juventus", "inter milan", "ac milan", "napoli",
    "ajax", "benfica", "porto", "sporting lisbon",
    "al nassr", "al hilal", "al ittihad", "al ahli",
    "al shabab", "al fateh", "al ettifaq",
    "persib bandung", "persija jakarta", "persebaya surabaya",
    "psm makassar", "arema fc", "borneo fc", "bali united",
    "persik kediri", "persis solo", "psis semarang",
    "madura united", "dewa united"
]

STRONG_FOOTBALL_MARKERS = [
    "sepak bola", "football", "soccer", "fifa", "uefa",
    "piala dunia", "world cup", "liga inggris", "premier league",
    "la liga", "serie a", "bundesliga", "ligue 1",
    "saudi pro league", "liga arab saudi", "liga 1 indonesia",
    "bri liga 1", "champions league", "europa league", "timnas",
    "striker", "goalkeeper", "penjaga gawang", "kiper",
    "offside", "hat trick", "clean sheet", "kick off", "kickoff",
    "adu penalti", "tendangan bebas", "tendangan sudut",
    "kartu merah", "kartu kuning", "mencetak gol", "cetak gol",
    "gol kemenangan", "top skor"
] + FOOTBALL_TEAM_KEYWORDS

FOOTBALL_CONTEXT_KEYWORDS = [
    "pemain", "pelatih", "klub", "tim", "liga",
    "pertandingan", "laga", "kompetisi", "transfer", "penyerang",
    "mencetak gol", "cetak gol", "gol kemenangan",
    "menang", "kalah", "imbang", "imbang tanpa gol",
    "skor", "klasemen", "juara", "runner up", "top skor",
    "pencetak gol", "kapten", "debut", "kartu merah", "kartu kuning",
    "penalti", "babak pertama", "babak kedua", "semifinal", "final"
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
            "liga inggris", "liga spanyol", "liga italia",
            "liga arab saudi", "saudi pro league", "premier league",
            "la liga", "bundesliga", "serie a", "liga 1 indonesia",
            "bri liga 1", "afc champions league", "champions league",
            "timnas", "tim nasional sepak bola"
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


def infer_islamic_fallback_category(normalized_text, categories):
    available = set(categories.keys()) if isinstance(categories, dict) else set()

    if any(k in normalized_text for k in ("al quran", "alquran", "quran", "hadis", "hadith", "tafsir", "wudu", "wudhu", "shalat", "salat")):
        if "Al-Qur'an dan Hadis" in available:
            return "Al-Qur'an dan Hadis"

    if any(k in normalized_text for k in ("nabi muhammad", "nabi isa", "rasulullah", "sahabat nabi", "umar bin al khattab", "umar bin abd al aziz", "khilafah", "kalifah", "khalifah", "ottoman", "abbasid", "abbasiyah", "umayyad", "umayyah", "shara man qablana")):
        if "Masjid dan Peradaban" in available:
            return "Masjid dan Peradaban"
        if "Internasional Islam" in available:
            return "Internasional Islam"

    if has_islamic_context(normalized_text):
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
# PEMBENTUKAN VERSI ID & EN
# =========================================================

def build_localized_versions(
    original_title,
    original_description,
    src_lang,
    category_id,
    pretranslated_id_title="",
    pretranslated_id_desc="",
    pretranslated_id_title_engine="not_required",
    pretranslated_id_desc_engine="not_required"
):
    """
    Aturan:
    - src_lang == 'id':
      - news_id: tetap Indonesia (title, description, category_id)
      - news_en: diterjemahkan ke Inggris (title, description, category_en)
    - src_lang == 'ms':
      - news_id: dibiarkan saja (title, description, category_id)
      - news_en: diterjemahkan ke Inggris (title, description, category_en)
    - src_lang == 'en':
      - news_id: diterjemahkan ke Indonesia (title, description, category_id)
      - news_en: tetap Inggris (title, description, category_en)
    """
    src = normalize_lang_code(src_lang)
    category_en = translate_category_to_en(category_id)

    # Versi ID (untuk news_id.json)
    if src == "en":
        if pretranslated_id_title:
            id_title = pretranslated_id_title
            id_desc = pretranslated_id_desc
            id_title_engine = pretranslated_id_title_engine
            id_desc_engine = pretranslated_id_desc_engine
        else:
            id_title, id_desc, id_title_engine, id_desc_engine = translate_article_fields(
                original_title, original_description, "en", "id"
            )
        id_lang = "id" if (
            id_title_engine != "failed"
            and (not original_description or id_desc_engine != "failed")
        ) else "en"
        id_translated = id_lang == "id"
    else:
        # Untuk 'id' maupun 'ms': dibiarkan saja untuk news_id.json
        id_title = original_title
        id_desc = original_description
        id_title_engine = "unchanged"
        id_desc_engine = "unchanged"
        id_lang = src
        id_translated = False

    # Versi EN (untuk news_en.json)
    if src == "en":
        en_title = original_title
        en_desc = original_description
        en_title_engine = "unchanged"
        en_desc_engine = "unchanged"
        en_lang = "en"
        en_translated = False
    else:
        # Untuk 'id' maupun 'ms': terjemahkan ke bahasa Inggris
        en_title, en_desc, en_title_engine, en_desc_engine = translate_article_fields(
            original_title, original_description, src, "en"
        )
        en_lang = "en" if (
            en_title_engine != "failed"
            and (not original_description or en_desc_engine != "failed")
        ) else src
        en_translated = en_lang == "en"

    engines_used = {
        e for e in (id_title_engine, id_desc_engine, en_title_engine, en_desc_engine)
        if e not in ("unchanged", "not_required", "failed")
    }
    if not engines_used:
        summary_engine = "none"
    elif len(engines_used) == 1:
        summary_engine = next(iter(engines_used))
    else:
        summary_engine = "mixed(" + ",".join(sorted(engines_used)) + ")"

    if src == "en":
        primary_status = "success" if id_translated else "failed"
    else:
        primary_status = "success" if en_translated else "failed"

    id_payload = {
        "title": id_title,
        "description": id_desc[:2000],
        "category": category_id,
        "language": id_lang,
        "translated": id_translated
    }

    en_payload = {
        "title": en_title,
        "description": en_desc[:2000],
        "category": category_en,
        "language": en_lang,
        "translated": en_translated
    }

    meta = {
        "originalLanguage": src,
        "translationStatus": primary_status,
        "translationEngine": summary_engine
    }

    return id_payload, en_payload, meta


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

    articles_id = []
    articles_en = []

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
        source_language = normalize_lang_code(source.get("language", "id"))
        source_name = source.get("name", "Unknown")
        source_country = source.get("country", source.get("sourceCountry", ""))
        source_region = source.get("region", "")

        for entry in entries:
            original_title = clean_text(entry.get("title", ""))
            original_description = clean_text(
                entry.get("summary", "") or entry.get("description", "")
            )
            url = normalize_url(entry.get("link", ""))

            if not original_title or not url:
                result["filtered"] += 1
                continue

            # Terjemahkan dulu ke ID jika sumber bahasa Inggris agar filter & kategorisasi akurat
            pre_id_title = ""
            pre_id_desc = ""
            pre_id_title_engine = "not_required"
            pre_id_desc_engine = "not_required"

            if source_language == "en":
                pre_id_title, pre_id_desc, pre_id_title_engine, pre_id_desc_engine = translate_article_fields(
                    original_title, original_description, "en", "id"
                )

            filter_title = pre_id_title or original_title
            filter_desc = pre_id_desc or original_description

            if is_football_news(
                title=filter_title,
                description=filter_desc,
                original_title=original_title,
                original_description=original_description
            ):
                result["filtered"] += 1
                result["filteredFootball"] += 1
                logging.info("BERITA SEPAK BOLA DITOLAK: %s", filter_title[:150])
                continue

            if is_non_muslim_topic(
                title=filter_title,
                description=filter_desc,
                original_title=original_title,
                original_description=original_description
            ):
                result["filtered"] += 1
                logging.debug("TOPIK NON-MUSLIM DISARING: %s", filter_title[:150])
                continue

            category_id, tags = categorize(
                filter_title,
                filter_desc,
                categories,
                original_title=original_title,
                original_description=original_description
            )

            if not category_id:
                result["filtered"] += 1
                continue

            id_ver, en_ver, meta = build_localized_versions(
                original_title=original_title,
                original_description=original_description,
                src_lang=source_language,
                category_id=category_id,
                pretranslated_id_title=pre_id_title,
                pretranslated_id_desc=pre_id_desc,
                pretranslated_id_title_engine=pre_id_title_engine,
                pretranslated_id_desc_engine=pre_id_desc_engine
            )

            status = meta["translationStatus"]
            if status == "success":
                result["translated"] += 1
            elif status == "partial":
                result["translationPartial"] += 1
            elif status == "failed":
                result["translationFailed"] += 1

            image_url = extract_image(entry, url)
            published_at = get_published_date(entry)
            fetched_at = datetime.now(timezone.utc).isoformat()
            article_id = generate_id(url)

            base_article = {
                "id": article_id,
                "originalTitle": original_title,
                "originalDescription": original_description[:2000],
                "originalLanguage": meta["originalLanguage"],
                "translationStatus": meta["translationStatus"],
                "translationEngine": meta["translationEngine"],
                "image": image_url,
                "tags": tags,
                "source": source_name,
                "sources": [source_name],
                "country": source_country,
                "sourceCountry": source_country,
                "region": source_region,
                "publishedAt": published_at,
                "fetchedAt": fetched_at,
                "originalUrl": url
            }

            article_id_obj = {
                **base_article,
                "title": id_ver["title"],
                "description": id_ver["description"],
                "category": id_ver["category"],
                "language": id_ver["language"],
                "translated": id_ver["translated"]
            }

            article_en_obj = {
                **base_article,
                "title": en_ver["title"],
                "description": en_ver["description"],
                "category": en_ver["category"],
                "language": en_ver["language"],
                "translated": en_ver["translated"]
            }

            articles_id.append(article_id_obj)
            articles_en.append(article_en_obj)

        result["accepted"] = len(articles_id)

        logging.info(
            "%s | RSS: %d | Lolos: %d | Disaring: %d | "
            "Sepak bola ditolak: %d | "
            "Terjemahan sukses: %d | Sebagian: %d | Gagal: %d",
            result["name"],
            result["raw"],
            result["accepted"],
            result["filtered"],
            result["filteredFootball"],
            result["translated"],
            result["translationPartial"],
            result["translationFailed"]
        )

        return articles_id, articles_en, result

    except Exception as error:
        result["status"] = "error"
        result["error"] = str(error)
        logging.exception("Sumber RSS %s gagal: %s", result["name"], error)
        return [], [], result


# =========================================================
# DEDUPLIKASI & PENGGABUNGAN BERITA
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


def merge_duplicate_metadata(preferred, other):
    result = dict(preferred)

    if len(clean_text(other.get("description", ""))) > len(
        clean_text(result.get("description", ""))
    ):
        result["description"] = other.get("description", "")

    for field in ("image", "originalUrl", "originalTitle", "originalDescription", "category"):
        if not result.get(field) and other.get(field):
            result[field] = other[field]

    pub_pref = get_article_datetime(preferred)
    pub_other = get_article_datetime(other)
    if pub_other and (not pub_pref or pub_other > pub_pref):
        result["publishedAt"] = other["publishedAt"]

    fetch_pref = parse_iso_datetime(preferred.get("fetchedAt", ""))
    fetch_other = parse_iso_datetime(other.get("fetchedAt", ""))
    if fetch_other and (not fetch_pref or fetch_other > fetch_pref):
        result["fetchedAt"] = other["fetchedAt"]
    elif not result.get("fetchedAt"):
        result["fetchedAt"] = result.get("publishedAt", "")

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


def load_previous_articles(file_path):
    previous = load_json(file_path, default={})
    if not isinstance(previous, dict):
        return []

    articles = previous.get("articles", [])
    return articles if isinstance(articles, list) else []


def merge_localized_articles(new_articles, old_articles, target_lang):
    now_utc = datetime.now(timezone.utc)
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

        pub_dt = get_article_datetime(article)
        if pub_dt and pub_dt > now_utc:
            article["publishedAt"] = now_utc.isoformat()

        # Artikel lama tanpa fetchedAt memakai publishedAt lamanya agar berita baru tetap di atas
        if not article.get("fetchedAt"):
            article["fetchedAt"] = article.get("publishedAt", now_utc.isoformat())

        existing = url_map.get(url)
        if existing:
            if article_quality(article) > article_quality(existing):
                article = merge_duplicate_metadata(article, existing)
            else:
                article = merge_duplicate_metadata(existing, article)

        url_map[url] = article

    cutoff = now_utc - timedelta(days=MAX_AGE_DAYS)
    candidates = []

    for article in url_map.values():
        date = get_article_datetime(article)
        if date is None or date < cutoff:
            continue
        candidates.append(article)

    candidates.sort(key=article_sort_key, reverse=True)

    # Pastikan artikel lama yang belum sesuai aturan target_lang ikut diperbarui
    for article in candidates:
        orig_lang = normalize_lang_code(article.get("originalLanguage", "id"))
        orig_title = str(article.get("originalTitle") or article.get("title") or "").strip()
        orig_desc = str(article.get("originalDescription") or article.get("description") or "").strip()
        cat_id = str(article.get("category") or "").strip()

        if target_lang == "en":
            if orig_lang != "en" and not article.get("translated"):
                t_title, t_desc, t_eng, d_eng = translate_article_fields(
                    orig_title, orig_desc, orig_lang, "en"
                )
                if t_eng != "failed":
                    article["title"] = t_title
                    article["description"] = (t_desc or orig_desc)[:2000]
                    article["language"] = "en"
                    article["translated"] = True
                    article["translationEngine"] = t_eng
            if cat_id:
                article["category"] = translate_category_to_en(cat_id)

        elif target_lang == "id":
            if orig_lang == "en" and not article.get("translated"):
                t_title, t_desc, t_eng, d_eng = translate_article_fields(
                    orig_title, orig_desc, "en", "id"
                )
                if t_eng != "failed":
                    article["title"] = t_title
                    article["description"] = (t_desc or orig_desc)[:2000]
                    article["language"] = "id"
                    article["translated"] = True
                    article["translationEngine"] = t_eng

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
    for article in valid_articles:
        match_index = None
        for index, existing in enumerate(unique):
            if is_same_news(article, existing):
                match_index = index
                break

        if match_index is None:
            unique.append(article)
        else:
            existing = unique[match_index]
            if article_quality(article) > article_quality(existing):
                unique[match_index] = merge_duplicate_metadata(article, existing)
            else:
                unique[match_index] = merge_duplicate_metadata(existing, article)

    unique.sort(key=article_sort_key, reverse=True)
    return unique[:MAX_ARTICLES]


def build_output_payload(
    articles,
    new_count,
    previous_count,
    sources_total,
    successful_sources,
    failed_sources,
    source_stats,
    target_lang
):
    images_found = sum(1 for item in articles if item.get("image"))
    images_missing = len(articles) - images_found
    translated_count = sum(1 for item in articles if item.get("translated") is True)

    status = "success" if failed_sources == 0 else "partial"

    return {
        "status": status,
        "outputLanguage": target_lang,
        "lastUpdated": datetime.now(timezone.utc).isoformat(),
        "total": len(articles),
        "newArticles": new_count,
        "previousArticles": previous_count,
        "sourcesChecked": sources_total,
        "sourcesSucceeded": successful_sources,
        "sourcesFailed": failed_sources,
        "sourceStats": source_stats,
        "translation": {
            "primaryEngine": "Groq",
            "fallbackEngine": "Argos Translate",
            "preferredModels": [m for m in PREFERRED_GROQ_MODELS if m],
            "unavailableModels": sorted(UNAVAILABLE_GROQ_MODELS),
            "rateLimitedModels": sorted(RATE_LIMITED_GROQ_MODELS),
            "groqRateLimited": GROQ_RATE_LIMITED,
            "translatedArticles": translated_count,
            "cacheEntries": len(load_translation_cache())
        },
        "images": {
            "found": images_found,
            "missing": images_missing
        },
        "articles": articles
    }


# =========================================================
# MAIN
# =========================================================

def main():
    logging.info("========== MEMULAI UPDATE KABAR UMMAH ==========")
    resolve_groq_api_key()
    available_models = get_groq_candidate_models()
    logging.info("Kandidat model Groq siap pakai: %s", available_models or "Tidak ada (pakai Argos)")

    sources = load_json(SOURCES_FILE, default=[])
    categories = load_json(CATEGORIES_FILE, default={})

    if not isinstance(sources, list) or not sources:
        raise RuntimeError("Daftar sumber RSS kosong atau tidak valid.")

    if not isinstance(categories, dict) or not categories:
        raise RuntimeError("Daftar kategori kosong atau tidak valid.")

    load_translation_cache()
    previous_id = load_previous_articles(OUTPUT_ID_FILE)
    previous_en = load_previous_articles(OUTPUT_EN_FILE)

    logging.info("Berita lama dimuat -> news_id: %d | news_en: %d", len(previous_id), len(previous_en))

    all_new_id = []
    all_new_en = []
    source_stats = []

    for index, source in enumerate(sources, start=1):
        logging.info(
            "Memproses sumber %d/%d: %s",
            index, len(sources), source.get("name", "Unknown")
        )
        new_id, new_en, stats = fetch_source(source, categories)
        all_new_id.extend(new_id)
        all_new_en.extend(new_en)
        source_stats.append(stats)

    successful = sum(1 for item in source_stats if item["status"] == "success")
    failed_sources = len(source_stats) - successful

    logging.info("RSS selesai: %d berhasil, %d gagal.", successful, failed_sources)

    if successful == 0:
        for item in source_stats:
            logging.error(
                "%s | status=%s | error=%s",
                item.get("name"), item.get("status"), item.get("error")
            )
        save_translation_cache()
        raise RuntimeError("Semua sumber RSS gagal. news_id.json & news_en.json lama dipertahankan.")

    final_id = merge_localized_articles(all_new_id, previous_id, target_lang="id")
    final_en = merge_localized_articles(all_new_en, previous_en, target_lang="en")

    final_id = refresh_missing_images(final_id)
    sync_article_images(final_id, final_en)
    final_en = refresh_missing_images(final_en)

    save_translation_cache()

    payload_id = build_output_payload(
        articles=final_id,
        new_count=len(all_new_id),
        previous_count=len(previous_id),
        sources_total=len(sources),
        successful_sources=successful,
        failed_sources=failed_sources,
        source_stats=source_stats,
        target_lang="id"
    )

    payload_en = build_output_payload(
        articles=final_en,
        new_count=len(all_new_en),
        previous_count=len(previous_en),
        sources_total=len(sources),
        successful_sources=successful,
        failed_sources=failed_sources,
        source_stats=source_stats,
        target_lang="en"
    )

    save_json(OUTPUT_ID_FILE, payload_id)
    save_json(OUTPUT_EN_FILE, payload_en)

    logging.info("========== UPDATE SELESAI ==========")
    logging.info("Sumber RSS berhasil : %d/%d", successful, len(sources))
    logging.info("Total news_id.json  : %d artikel", len(final_id))
    logging.info("Total news_en.json  : %d artikel", len(final_en))
    logging.info("Groq rate limited   : %s", GROQ_RATE_LIMITED)
    logging.info("====================================")


if __name__ == "__main__":
    main()
