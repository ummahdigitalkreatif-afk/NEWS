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
# KONFIGURASI UTAMA
# =========================================================

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SOURCES_FILE = os.path.join(BASE_DIR, "aggregator", "sources.json")
CATEGORIES_FILE = os.path.join(BASE_DIR, "aggregator", "categories.json")
OUTPUT_FILE_ID = os.path.join(BASE_DIR, "data", "news_id.json")
OUTPUT_FILE_EN = os.path.join(BASE_DIR, "data", "news_en.json")
LEGACY_OUTPUT_FILE = os.path.join(BASE_DIR, "data", "news.json")
TRANSLATION_CACHE_FILE = os.path.join(BASE_DIR, "data", "translation_cache.json")

MAX_ARTICLES = 500
MAX_AGE_DAYS = 7  # Hapus berita yang lebih lama dari 7 hari
TIMEOUT = 25
IMAGE_TIMEOUT = 12

DUPLICATE_TIME_WINDOW_HOURS = 72
TITLE_SIMILARITY_THRESHOLD = 0.82
DESCRIPTION_SIMILARITY_THRESHOLD = 0.48

SUPPORTED_LANGS = ["id", "en"]

LANG_NAMES = {
    "id": "Indonesian",
    "ms": "Malay",
    "en": "English",
}

CATEGORY_EN_MAP = {
    "Nasional Islam": "Indonesian Islam",
    "Internasional Islam": "International Islam",
    "Palestina": "Palestine",
    "Palestina & Gaza": "Palestine & Gaza",
    "Dunia Muslim": "Muslim World",
    "Dakwah dan Ulama": "Dawah & Scholars",
    "Al-Qur'an dan Hadis": "Quran & Hadith",
    "Al-Qur'an & Hadis": "Quran & Hadith",
    "Akhir Zaman": "End Times & Eschatology",
    "Pendidikan Islam": "Islamic Education",
    "Pesantren dan Madrasah": "Islamic Boarding Schools",
    "Ekonomi Syariah": "Islamic Economy",
    "Arab Saudi": "Saudi Arabia",
    "Haji dan Umrah": "Hajj & Umrah",
    "Masjid dan Peradaban": "Mosques & Civilization",
    "Sosial dan Kemanusiaan": "Social & Humanitarian",
    "Islamofobia dan Diskriminasi": "Islamophobia & Discrimination",
    "Keluarga dan Muslim": "Muslim Family",
    "Sains dan Teknologi Islam": "Islamic Science & Tech",
}

# =========================================================
# KONFIGURASI LAPISAN 1 (GROQ) & LAPISAN 2 (ARGOS TRANSLATE)
# =========================================================

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.environ.get("GROQ_MODEL", "").strip()

PREFERRED_GROQ_MODELS = [
    GROQ_MODEL,
    "qwen/qwen3.8-27b",
    "allam-2-7b",
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
]
EXCLUDED_MODEL_KEYWORDS = ("whisper", "guard", "tts", "orpheus", "safeguard")
GROQ_SLEEP_SECONDS = 2.0

ACTIVE_GROQ_MODEL = None
GROQ_LIMIT_HIT = False
GROQ_SUCCESS_COUNT = 0
ARGOS_SUCCESS_COUNT = 0

ARGOS_MODELS = {}
ARGOS_FAILED_PAIRS = set()
ARGOS_INDEX_UPDATED = False

TRANSLATION_CACHE = None
TRANSLATION_CACHE_DIRTY = False

RSS_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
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


# =========================================================
# KATA KUNCI ISLAMI, PENGECUALIAN, & POLA KATEGORI KHUSUS
# =========================================================

ISLAMIC_KEYWORDS = [
    r"\bislam\b", r"\bislamic\b", r"\bkeislaman\b",
    r"\bmuslim\b", r"\bmuslims\b", r"\bmuslimin\b", r"\bmuslimah\b",
    r"\bummah\b", r"\bumat islam\b",
    r"\bhajj\b", r"\bhaji\b", r"\bumrah\b", r"\bumroh\b", r"\btabung haji\b",
    r"\bramadan\b", r"\bramadhan\b", r"\bramadhani\b", r"\bpuasa\b",
    r"\beid\b", r"\bidul fitri\b", r"\bidul adha\b", r"\blebaran\b", r"\baidilfitri\b", r"\baidiladha\b",
    r"\biftar\b", r"\bbuka puasa\b", r"\bsahur\b", r"\bsuhoor\b",
    r"\bmosque\b", r"\bmosques\b", r"\bmasjid\b", r"\bsurau\b", r"\bmushola\b", r"\bmusholla\b",
    r"\bprayer\b", r"\bprayers\b", r"\bsalat\b", r"\bsholat\b", r"\bshalat\b", r"\bsolat\b", r"\bsembahyang\b",
    r"\bquran\b", r"\bqur'an\b", r"\bal-quran\b", r"\bkoran\b", r"\bsurah\b", r"\bayat\b", r"\btafsir\b",
    r"\bhadith\b", r"\bhadis\b", r"\bhadits\b", r"\bsunnah\b", r"\bbukhari\b", r"\briwayat\b",
    r"\bend times\b", r"\bakhir zaman\b", r"\bhari akhir\b", r"\bkiamat\b", r"\beschatology\b",
    r"\bhalal\b", r"\bharam\b", r"\bzakat\b", r"\binfaq\b", r"\bsedekah\b", r"\bwaqf\b", r"\bwakaf\b", r"\bsadaqah\b",
    r"\bsharia\b", r"\bshariah\b", r"\bsyariah\b", r"\bfiqh\b", r"\bfikih\b", r"\bfatwa\b",
    r"\bimam\b", r"\bmufti\b", r"\bshaykh\b", r"\bsheikh\b", r"\bulama\b", r"\bkyai\b", r"\bkiai\b", r"\bustadz\b", r"\bustaz\b",
    r"\bpesantren\b", r"\bpondok pesantren\b", r"\bmadrasa\b", r"\bmadrasah\b",
    r"\bhijab\b", r"\bjilbab\b", r"\bniqab\b",
    r"\bislamic banking\b", r"\bbank syariah\b", r"\bekonomi syariah\b", r"\bsukuk\b", r"\btakaful\b",
    r"\bmuhammadiyah\b", r"\bnahdlatul ulama\b", r"\bnu\b", r"\bmui\b", r"\bjakim\b",
    r"\bgaza\b", r"\bpalestine\b", r"\bpalestinian\b", r"\bpalestinians\b", r"\bpalestina\b", r"\bpalestin\b",
    r"\bwest bank\b", r"\btepi barat\b", r"\brafah\b", r"\bkhan yunis\b",
    r"\bjerusalem\b", r"\bal-quds\b", r"\bal-aqsa\b", r"\baqsa\b",
    r"\bmecca\b", r"\bmekah\b", r"\bmekkah\b", r"\bmakkah\b",
    r"\bmedina\b", r"\bmadinah\b", r"\bkaaba\b", r"\bkabah\b", r"\bka'bah\b",
    r"\boic\b", r"\boki\b", r"\borganisation of islamic cooperation\b",
    r"\bmiddle east\b", r"\btimur tengah\b", r"\bgulf\b", r"\bteluk\b", r"\barab league\b", r"\bliga arab\b",
]

EXCLUDED_KEYWORDS = [
    r"\bchurch\b", r"\bchurches\b", r"\bgereja\b",
    r"\bcathedral\b", r"\bkatedral\b", r"\bchapel\b", r"\bkapel\b",
    r"\bvatican\b", r"\bvatikan\b", r"\bpope\b", r"\bpaus\b", r"\bpaus katolik\b",
    r"\bbishop\b", r"\buskup\b", r"\bpendeta\b", r"\bpastor\b", r"\bpastur\b",
    r"\bchristian\b", r"\bchristians\b", r"\bchristianity\b", r"\bkristen\b", r"\bkristiani\b", r"\bnasrani\b",
    r"\bcatholic\b", r"\bkatolik\b", r"\bprotestant\b", r"\bprotestan\b",
    r"\binjil\b", r"\balkitab\b", r"\bbible\b", r"\byesus\b", r"\bisa almasih\b",
    r"\bbaptis\b", r"\bkebaktian\b", r"\bmisa\b", r"\bjemaat gereja\b", r"\bsinode gereja\b",
    r"\bjewish\b", r"\bjudaism\b", r"\bsynagogue\b", r"\bsinagoge\b", r"\brabbi\b",
    r"\bhindu\b", r"\bhinduism\b", r"\btemple\b", r"\btemples\b", r"\bkuil\b", r"\bpura\b", r"\btokong\b",
    r"\bbuddhist\b", r"\bbuddhism\b", r"\bbuddha\b", r"\bbudha\b",
    r"\bmonastery\b", r"\bwihara\b", r"\bvihara\b", r"\bmonk\b", r"\bbiksu\b", r"\bbhikkhu\b",
    r"\bkonghucu\b", r"\bklenteng\b",
    r"\bchristmas\b", r"\bnatal\b", r"\bperayaan natal\b", r"\bkrismas\b", r"\beaster\b", r"\bpaskah\b",
    r"\bnon-muslim\b", r"\bnon muslim\b", r"\bnon-islamic\b", r"\bnon islamic\b",
    r"\bsport\b", r"\bsports\b", r"\bolahraga\b", r"\bsukan\b",
    r"\bfootball\b", r"\bsoccer\b", r"\bsepakbola\b", r"\bsepak bola\b", r"\bbola sepak\b",
    r"\bbasketball\b", r"\bbasket\b", r"\bbadminton\b", r"\bbulu tangkis\b", r"\bbulutangkis\b",
    r"\btennis\b", r"\btenis\b", r"\bvolleyball\b", r"\bvoli\b", r"\bgolf\b", r"\bcricket\b",
    r"\bboxing\b", r"\btinju\b", r"\bufc\b", r"\bmma\b", r"\bwrestling\b", r"\bgulat\b",
    r"\bmotogp\b", r"\bformula 1\b", r"\bf1\b", r"\brally\b", r"\bbalap\b",
    r"\bolympic\b", r"\bolympics\b", r"\bolimpiade\b", r"\bworld cup\b", r"\bpiala dunia\b",
    r"\bleague\b", r"\bliga\b", r"\btournament\b", r"\bturnamen\b", r"\bkejohanan\b", r"\bchampionship\b",
    r"\bmatch\b", r"\bmatches\b", r"\bpertandingan\b", r"\bstadium\b", r"\bstadion\b",
    r"\bcoach\b", r"\bpelatih\b", r"\bgoal\b", r"\bgoals\b", r"\bscore\b", r"\bskor\b",
    r"\bhoroscope\b", r"\bzodiac\b", r"\bzodiak\b", r"\bramalan\b",
    r"\bcasino\b", r"\bgambling\b", r"\bjudi\b", r"\bperjudian\b",
    r"\balcohol\b", r"\bbeer\b", r"\bwine\b", r"\bmiras\b", r"\bminuman keras\b",
    r"\bconcert\b", r"\bkonser\b", r"\bnightclub\b", r"\bklub malam\b",
]

ISLAMIC_PATTERN = re.compile("|".join(ISLAMIC_KEYWORDS), re.IGNORECASE)
EXCLUDED_PATTERN = re.compile("|".join(EXCLUDED_KEYWORDS), re.IGNORECASE)

PALESTINE_PATTERN = re.compile(
    r"\b(gaza|palestine|palestinian|palestinians|palestina|palestin|west bank|tepi barat|jerusalem|al-quds|al-aqsa|aqsa|rafah|khan yunis)\b",
    re.IGNORECASE,
)
QURAN_HADITH_PATTERN = re.compile(
    r"\b(quran|qur'an|al-quran|koran|surah|ayat|tafsir|hadith|hadis|hadits|sunnah|bukhari|muslim|riwayat|sanad)\b",
    re.IGNORECASE,
)
END_TIMES_PATTERN = re.compile(
    r"\b(end times|akhir zaman|hari akhir|kiamat|doomsday|apocalypse|eschatology|dajjal|mahdi|signs of the hour|tanda kiamat)\b",
    re.IGNORECASE,
)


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


def normalize_lang_code(lang_code):
    code = str(lang_code or "id").strip().lower()
    if code in ("in", "id", "ind", "indonesian"):
        return "id"
    if code in ("ms", "msa", "may", "malay", "melayu"):
        return "ms"
    if code in ("en", "eng", "english"):
        return "en"
    return "en"


def is_malaysia_article(article):
    country = str(article.get("country") or article.get("sourceCountry") or "").strip().lower()
    src_lang = normalize_lang_code(article.get("originalLanguage") or article.get("language") or "id")
    return country == "malaysia" or src_lang == "ms"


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

    return datetime.now(timezone.utc).isoformat()


def get_article_datetime(article):
    """Mengubah publishedAt menjadi datetime UTC yang aman untuk dibandingkan."""
    value = article.get("publishedAt", "")
    if not value:
        return None
    try:
        date = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return date.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def article_sort_key(article):
    """Kunci pengurutan kronologis; tanggal invalid selalu berada di bawah."""
    date = get_article_datetime(article)
    return date.timestamp() if date else 0.0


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
# CACHE TERJEMAHAN
# =========================================================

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
        if len(TRANSLATION_CACHE) > 3000:
            latest_items = list(TRANSLATION_CACHE.items())[-3000:]
            TRANSLATION_CACHE.clear()
            TRANSLATION_CACHE.update(latest_items)
        save_json(TRANSLATION_CACHE_FILE, TRANSLATION_CACHE)
        TRANSLATION_CACHE_DIRTY = False
        logging.info("Cache terjemahan tersimpan: %d entri", len(TRANSLATION_CACHE))
    except Exception as error:
        logging.error("Gagal menyimpan cache terjemahan: %s", error)


def get_translation_cache_key(from_lang, to_lang, text):
    raw = f"{from_lang}|{to_lang}|{text.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# =========================================================
# LAPISAN 1: GROQ TRANSLATOR
# =========================================================

def is_chat_capable_model(model_id):
    lower = (model_id or "").lower()
    return bool(lower) and not any(kw in lower for kw in EXCLUDED_MODEL_KEYWORDS)


def resolve_active_groq_model():
    global ACTIVE_GROQ_MODEL
    if ACTIVE_GROQ_MODEL:
        return ACTIVE_GROQ_MODEL

    fallback_model = next(
        (m for m in PREFERRED_GROQ_MODELS if m and is_chat_capable_model(m)),
        "allam-2-7b"
    )
    if not GROQ_API_KEY:
        ACTIVE_GROQ_MODEL = fallback_model
        return ACTIVE_GROQ_MODEL

    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }

    try:
        resp = requests.get(GROQ_MODELS_URL, headers=headers, timeout=20)
        if resp.ok:
            models_data = resp.json().get("data", [])
            available_ids = [m.get("id") for m in models_data if m.get("id")]
            for candidate in PREFERRED_GROQ_MODELS:
                if candidate and candidate in available_ids and is_chat_capable_model(candidate):
                    ACTIVE_GROQ_MODEL = candidate
                    logging.info("Model Groq aktif: %s", ACTIVE_GROQ_MODEL)
                    return ACTIVE_GROQ_MODEL
            for mid in available_ids:
                if is_chat_capable_model(mid):
                    ACTIVE_GROQ_MODEL = mid
                    logging.info("Model Groq aktif (fallback): %s", ACTIVE_GROQ_MODEL)
                    return ACTIVE_GROQ_MODEL
    except Exception as error:
        logging.debug("Gagal mengambil daftar model Groq: %s", error)

    ACTIVE_GROQ_MODEL = fallback_model
    return ACTIVE_GROQ_MODEL


def parse_groq_json_object(raw_content):
    if not raw_content:
        return None
    cleaned = re.sub(r"<think>.*?</think>", "", raw_content, flags=re.DOTALL).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.MULTILINE).strip()

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start:end + 1])
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass

    return None


def translate_pair_with_groq(title, description, source_lang, target_lang):
    global GROQ_LIMIT_HIT, GROQ_SUCCESS_COUNT

    if GROQ_LIMIT_HIT or not GROQ_API_KEY:
        return None

    model_name = resolve_active_groq_model()
    src_name = LANG_NAMES.get(source_lang, source_lang)
    tgt_name = LANG_NAMES.get(target_lang, target_lang)

    system_prompt = (
        "You are a professional news translator for an Islamic mobile app called Kabar Ummah. "
        f"Translate from {src_name} ({source_lang}) into {tgt_name} ({target_lang}). "
        "Preserve Islamic terms accurately and respectfully. "
        "Return ONLY a valid JSON object with keys: title, description. Do not wrap in markdown."
    )
    user_payload = json.dumps(
        {
            "title": title,
            "description": description,
        },
        ensure_ascii=False,
    )

    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }
    body = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_payload},
        ],
        "temperature": 0.2,
    }

    try:
        resp = requests.post(GROQ_CHAT_URL, headers=headers, json=body, timeout=45)
        if resp.status_code == 429:
            GROQ_LIMIT_HIT = True
            logging.warning(
                "Lapisan 1 (Groq) terkena rate limit (429). "
                "Langsung beralih ke Lapisan 2 (Argos Translate) untuk sisa sesi."
            )
            return None

        if not resp.ok:
            logging.warning("Groq HTTP %s: %s", resp.status_code, resp.text[:200])
            return None

        content = resp.json().get("choices", [{}])[0].get("message", {}).get("content", "")
        parsed = parse_groq_json_object(content)
        if not parsed:
            return None

        tr_title = str(parsed.get("title") or "").strip()
        tr_desc = str(parsed.get("description") or "").strip()

        if not tr_title:
            return None

        GROQ_SUCCESS_COUNT += 1
        time.sleep(GROQ_SLEEP_SECONDS)
        return {
            "title": tr_title,
            "description": tr_desc or description,
            "engine": "Groq",
        }

    except Exception as error:
        logging.warning("Lapisan 1 (Groq) error (%s->%s): %s", source_lang, target_lang, error)
        return None


# =========================================================
# LAPISAN 2: ARGOS TRANSLATE (LOKAL / TANPA BATAS KUOTA API)
# =========================================================

def get_argos_model(from_code, to_code):
    global ARGOS_INDEX_UPDATED

    # Argos mendukung 'en' <-> 'id'; teks Melayu ('ms') dipetakan ke 'id' untuk ke 'en'.
    argos_from = "id" if from_code in ("id", "ms") else "en"
    argos_to = "id" if to_code == "id" else "en"

    if argos_from == argos_to:
        return None

    pair = (argos_from, argos_to)
    if pair in ARGOS_MODELS:
        return ARGOS_MODELS[pair]
    if pair in ARGOS_FAILED_PAIRS:
        return None

    try:
        import argostranslate.package
        import argostranslate.translate

        def find_pair():
            languages = argostranslate.translate.get_installed_languages()
            src = next((x for x in languages if x.code == argos_from), None)
            tgt = next((x for x in languages if x.code == argos_to), None)
            return src, tgt

        source_lang, target_lang = find_pair()
        translation = source_lang.get_translation(target_lang) if (source_lang and target_lang) else None

        if translation is None:
            logging.info("Model Argos %s->%s belum terpasang. Mengunduh...", argos_from, argos_to)
            if not ARGOS_INDEX_UPDATED:
                argostranslate.package.update_package_index()
                ARGOS_INDEX_UPDATED = True

            packages = argostranslate.package.get_available_packages()
            package = next(
                (p for p in packages if p.from_code == argos_from and p.to_code == argos_to),
                None
            )
            if package is None:
                raise RuntimeError(f"Model Argos {argos_from}->{argos_to} tidak ditemukan.")

            download_path = package.download()
            if not download_path:
                raise RuntimeError(f"Pengunduhan model Argos {argos_from}->{argos_to} gagal.")

            argostranslate.package.install_from_path(download_path)

            clear_cache = getattr(
                argostranslate.translate.get_installed_languages,
                "cache_clear",
                None
            )
            if callable(clear_cache):
                clear_cache()

            source_lang, target_lang = find_pair()
            translation = source_lang.get_translation(target_lang) if (source_lang and target_lang) else None

        if translation is None or not callable(getattr(translation, "translate", None)):
            raise RuntimeError(f"Objek penerjemah Argos {argos_from}->{argos_to} tidak valid.")

        ARGOS_MODELS[pair] = translation
        logging.info("Argos Translate siap: %s -> %s", argos_from, argos_to)
        return translation

    except Exception as error:
        ARGOS_FAILED_PAIRS.add(pair)
        logging.warning("Gagal menginisialisasi Argos Translate (%s->%s): %s", argos_from, argos_to, error)
        return None


def translate_pair_with_argos(title, description, source_lang, target_lang):
    global ARGOS_SUCCESS_COUNT

    model = get_argos_model(source_lang, target_lang)
    if model is None:
        return None

    try:
        tr_title = str(model.translate(title) or "").strip() if title else ""
        tr_desc = str(model.translate(description) or "").strip() if description else ""

        if not tr_title and not tr_desc:
            return None

        ARGOS_SUCCESS_COUNT += 1
        return {
            "title": tr_title or title,
            "description": tr_desc or description,
            "engine": "Argos Translate",
        }
    except Exception as error:
        logging.warning("Lapisan 2 (Argos Translate) gagal (%s->%s): %s", source_lang, target_lang, error)
        return None


# =========================================================
# ORKESTRASI 2 LAPISAN PENERJEMAHAN (CACHE -> GROQ -> ARGOS)
# =========================================================

def translate_text_pair(title, description, source_lang, target_lang):
    global TRANSLATION_CACHE_DIRTY

    original_title = str(title or "").strip()
    original_description = str(description or "").strip()
    src = normalize_lang_code(source_lang)
    tgt = normalize_lang_code(target_lang)

    if src == tgt:
        return {
            "title": original_title,
            "description": original_description,
            "translated": False,
            "translationStatus": "not_required",
            "engine": "none",
        }

    cache = load_translation_cache()
    title_key = get_translation_cache_key(src, tgt, original_title)
    desc_key = get_translation_cache_key(src, tgt, original_description) if original_description else ""

    cached_title = cache.get(title_key) if isinstance(cache.get(title_key), str) else ""
    cached_desc = cache.get(desc_key) if (desc_key and isinstance(cache.get(desc_key), str)) else ""

    if cached_title and (not original_description or cached_desc):
        return {
            "title": cached_title,
            "description": cached_desc or original_description,
            "translated": True,
            "translationStatus": "success",
            "engine": "cache",
        }

    # Lapisan 1: Groq
    result = translate_pair_with_groq(original_title, original_description, src, tgt)

    # Lapisan 2: Argos Translate (jika Groq limit / error / tanpa API key)
    if result is None:
        result = translate_pair_with_argos(original_title, original_description, src, tgt)

    if result is None:
        return {
            "title": original_title,
            "description": original_description,
            "translated": False,
            "translationStatus": "failed",
            "engine": "none",
        }

    tr_title = str(result.get("title") or "").strip() or original_title
    tr_desc = str(result.get("description") or "").strip() or original_description

    title_ok = bool(tr_title) and tr_title != original_title
    desc_ok = (not original_description) or (bool(tr_desc) and tr_desc != original_description)

    if title_ok:
        cache[title_key] = tr_title
        TRANSLATION_CACHE_DIRTY = True
    if desc_key and desc_ok and tr_desc != original_description:
        cache[desc_key] = tr_desc
        TRANSLATION_CACHE_DIRTY = True

    if title_ok and desc_ok:
        status = "success"
    elif title_ok or desc_ok:
        status = "partial"
    else:
        status = "failed"

    return {
        "title": tr_title,
        "description": tr_desc,
        "translated": status == "success",
        "translationStatus": status,
        "engine": result.get("engine", "unknown"),
    }


def translate_article(title, description, language, country=""):
    original_title = str(title or "").strip()
    original_description = str(description or "").strip()
    src_lang = normalize_lang_code(language)
    is_my = (str(country or "").strip().lower() == "malaysia") or (src_lang == "ms")

    # Untuk news_id.json:
    # - Jika sumber berbahasa 'id' atau berasal dari Malaysia ('ms'), langsung dipakai tanpa diterjemahkan ke 'id'.
    # - Jika sumber berbahasa 'en', diterjemahkan 'en' -> 'id' (Groq lalu Argos).
    if src_lang == "id" or is_my:
        id_version = {
            "title": original_title,
            "description": original_description,
            "translated": False,
            "translationStatus": "not_required",
            "language": "id",
        }
    else:
        tr_id = translate_text_pair(original_title, original_description, src_lang, "id")
        id_version = {
            "title": tr_id["title"],
            "description": tr_id["description"],
            "translated": tr_id["translated"],
            "translationStatus": tr_id["translationStatus"],
            "language": "id" if tr_id["translationStatus"] == "success" else src_lang,
        }

    # Untuk news_en.json:
    # - Jika sumber berbahasa 'en', langsung dipakai.
    # - Jika sumber berbahasa 'id' atau 'ms' (Malaysia), diterjemahkan ke 'en' (Groq lalu Argos).
    if src_lang == "en":
        en_version = {
            "title": original_title,
            "description": original_description,
            "translated": False,
            "translationStatus": "not_required",
            "language": "en",
        }
    else:
        tr_en = translate_text_pair(original_title, original_description, src_lang, "en")
        en_version = {
            "title": tr_en["title"],
            "description": tr_en["description"],
            "translated": tr_en["translated"],
            "translationStatus": tr_en["translationStatus"],
            "language": "en" if tr_en["translationStatus"] == "success" else src_lang,
        }

    return {
        "title": id_version["title"],
        "description": id_version["description"],
        "originalTitle": original_title,
        "originalDescription": original_description,
        "originalLanguage": src_lang,
        "language": id_version["language"],
        "translated": id_version["translated"],
        "translationStatus": id_version["translationStatus"],
        "titleEn": en_version["title"],
        "descriptionEn": en_version["description"],
        "translatedEn": en_version["translated"],
        "translationStatusEn": en_version["translationStatus"],
    }


def translate_category_to_en(category_name):
    if not category_name:
        return "Muslim World"
    cleaned = str(category_name).strip()
    if cleaned in CATEGORY_EN_MAP:
        return CATEGORY_EN_MAP[cleaned]

    tr = translate_text_pair(cleaned, "", "id", "en")
    return tr.get("title") or cleaned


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
# PENYARINGAN TOPIK ISLAMI & KATEGORISASI
# =========================================================

def is_allowed_islamic_content(title, description, original_title="", original_description="", islamic_only=False):
    combined = " ".join([
        str(title or ""),
        str(description or ""),
        str(original_title or ""),
        str(original_description or ""),
    ])
    if EXCLUDED_PATTERN.search(combined):
        return False
    if islamic_only:
        return True
    return bool(ISLAMIC_PATTERN.search(combined))


def categorize(title, description, categories, original_title="", original_description="", default_category=""):
    raw_combined = " ".join([
        str(title or ""),
        str(description or ""),
        str(original_title or ""),
        str(original_description or ""),
    ])

    # Deteksi kategori khusus prioritas tinggi (konsisten dalam bahasa Indonesia untuk news_id.json)
    if PALESTINE_PATTERN.search(raw_combined):
        return "Palestina & Gaza", ["Palestina & Gaza"]
    if QURAN_HADITH_PATTERN.search(raw_combined):
        return "Al-Qur'an & Hadis", ["Al-Qur'an & Hadis"]
    if END_TIMES_PATTERN.search(raw_combined):
        return "Akhir Zaman", ["Akhir Zaman"]

    text = normalize_text(
        f"{title or ''} {description or ''} {original_title or ''} {original_description or ''}"
    )
    scores = {}
    matched = {}

    if isinstance(categories, dict):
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

    if default_category:
        return default_category, [default_category]

    return None, []


# =========================================================
# FILTER KHUSUS SEPAK BOLA
# =========================================================

FOOTBALL_DIRECT_KEYWORDS = [
    "sepak bola", "football", "soccer", "fifa", "uefa",
    "fifa world cup", "world cup qualifiers", "kualifikasi piala dunia",
    "piala dunia sepak bola", "world cup football",
    "timnas", "timnas indonesia", "timnas malaysia", "timnas arab saudi",
    "tim nasional sepak bola", "national football team", "national soccer team",
    "afc asian cup", "piala asia sepak bola", "asian football",
    "afc champions league", "afc cup", "uefa champions league",
    "champions league", "europa league", "conference league",
    "copa america", "copa del rey", "euro 2028", "uefa nations league",
    "premier league", "english premier league", "la liga", "serie a",
    "bundesliga", "ligue 1", "saudi pro league", "liga arab saudi",
    "liga inggris", "liga spanyol", "liga italia", "liga jerman",
    "liga prancis", "liga indonesia", "liga 1 indonesia", "bri liga 1", "liga 2 indonesia",
    "pertandingan sepak bola", "laga sepak bola", "skor sepak bola",
    "hasil pertandingan sepak bola", "jadwal sepak bola", "klasemen sepak bola",
    "transfer pemain sepak bola", "bursa transfer sepak bola",
    "striker", "center forward", "centre forward", "goalkeeper",
    "penjaga gawang", "kiper", "bek tengah", "bek sayap", "gelandang",
    "winger", "penyerang", "penalti", "offside", "hat trick",
    "clean sheet", "kick off", "kickoff", "extra time", "adu penalti",
    "tendangan bebas", "tendangan sudut", "kartu merah", "kartu kuning"
]

FOOTBALL_TEAM_KEYWORDS = [
    "real madrid", "barcelona", "atletico madrid", "manchester united",
    "manchester city", "liverpool", "arsenal", "chelsea",
    "tottenham hotspur", "tottenham", "bayern munich", "borussia dortmund",
    "paris saint germain", "paris saint-germain", "psg", "juventus",
    "inter milan", "ac milan", "napoli", "ajax", "benfica", "porto",
    "sporting lisbon",
    "al nassr", "al hilal", "al ittihad", "al ahli",
    "al shabab", "al fateh", "al ettifaq",
    "persib bandung", "persija jakarta", "persebaya surabaya",
    "psm makassar", "arema fc", "borneo fc", "bali united",
    "persik kediri", "persis solo", "psis semarang",
    "madura united", "dewa united"
]

FOOTBALL_CONTEXT_KEYWORDS = [
    "pemain", "pelatih", "klub", "liga", "pertandingan", "laga",
    "kompetisi", "transfer", "mencetak gol", "cetak gol", "gol kemenangan",
    "menang", "kalah", "imbang", "imbang tanpa gol", "skor", "klasemen",
    "juara", "runner up", "top skor", "pencetak gol", "kapten", "debut",
    "kartu merah", "kartu kuning", "penalti", "babak pertama", "babak kedua",
    "semifinal", "final"
]


def contains_complete_keyword(text, keywords):
    normalized = normalize_text(text)
    if not normalized:
        return False

    for raw_keyword in keywords:
        keyword = normalize_text(raw_keyword)
        if not keyword:
            continue
        pattern = r"(?<!\w)" + re.escape(keyword) + r"(?!\w)"
        if re.search(pattern, normalized, flags=re.UNICODE):
            return True

    return False


def is_football_news(title, description, original_title="", original_description=""):
    combined_text = " ".join([
        str(title or ""),
        str(description or ""),
        str(original_title or ""),
        str(original_description or "")
    ])

    normalized = normalize_text(combined_text)
    if not normalized:
        return False

    if contains_complete_keyword(normalized, FOOTBALL_DIRECT_KEYWORDS):
        return True

    if contains_complete_keyword(normalized, FOOTBALL_TEAM_KEYWORDS):
        return True

    has_football_context = contains_complete_keyword(normalized, FOOTBALL_CONTEXT_KEYWORDS)
    has_football_anchor = contains_complete_keyword(
        normalized,
        [
            "football", "soccer", "sepak bola", "fifa", "uefa",
            "liga inggris", "liga spanyol", "liga italia", "liga arab saudi",
            "saudi pro league", "premier league", "la liga", "bundesliga",
            "serie a", "liga 1 indonesia", "bri liga 1",
            "afc champions league", "champions league",
            "tim nasional sepak bola"
        ]
    )

    return has_football_context and has_football_anchor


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
        source_language = normalize_lang_code(source.get("language", "id"))
        source_name = source.get("name", "Unknown")
        source_country = source.get("country", source.get("sourceCountry", ""))
        islamic_only = bool(source.get("islamic_only", False))
        default_category = str(source.get("category", "")).strip()
        feed_limit = int(source.get("limit", MAX_ARTICLES))

        for entry in entries:
            if len(articles) >= feed_limit:
                break

            original_title = clean_text(entry.get("title", ""))
            original_description = clean_text(
                entry.get("summary", "") or entry.get("description", "")
            )
            url = normalize_url(entry.get("link", ""))

            if not original_title or not url:
                result["filtered"] += 1
                continue

            # Saring konten non-Islami / olahraga / eksklusi sebelum memanggil API terjemahan
            if not is_allowed_islamic_content(
                original_title,
                original_description,
                islamic_only=islamic_only
            ):
                result["filtered"] += 1
                continue

            if is_football_news(
                title=original_title,
                description=original_description
            ):
                result["filtered"] += 1
                result["filteredFootball"] += 1
                continue

            # Terjemahkan dengan 2 lapisan (Groq -> Argos Translate)
            translation = translate_article(
                original_title,
                original_description,
                source_language,
                country=source_country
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

            # Cek ulang filter setelah diterjemahkan
            if is_football_news(
                title=title,
                description=description,
                original_title=translation.get("originalTitle", ""),
                original_description=translation.get("originalDescription", "")
            ):
                result["filtered"] += 1
                result["filteredFootball"] += 1
                continue

            if not is_allowed_islamic_content(
                title,
                description,
                translation.get("originalTitle", ""),
                translation.get("originalDescription", ""),
                islamic_only=islamic_only
            ):
                result["filtered"] += 1
                continue

            # Kategorisasi berita
            category, tags = categorize(
                title,
                description,
                categories,
                original_title=translation.get("originalTitle", ""),
                original_description=translation.get("originalDescription", ""),
                default_category=default_category
            )

            if not category:
                result["filtered"] += 1
                continue

            image_url = extract_image(entry, url)

            article = {
                "id": generate_id(url),
                "title": title,
                "description": description[:2000],
                "titleEn": translation["titleEn"],
                "descriptionEn": translation["descriptionEn"][:2000],
                "originalTitle": translation["originalTitle"],
                "originalDescription": translation["originalDescription"][:2000],
                "translated": translation["translated"],
                "translationStatus": translation["translationStatus"],
                "translatedEn": translation["translatedEn"],
                "translationStatusEn": translation["translationStatusEn"],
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

            articles.append(article)

        result["accepted"] = len(articles)

        logging.info(
            "%s (%s) | RSS: %d | Lolos: %d | Disaring: %d | "
            "Terjemahan ID sukses: %d | Sebagian: %d | Gagal: %d",
            result["name"],
            source_country or "-",
            result["raw"],
            result["accepted"],
            result["filtered"],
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
    return (
        article.get("translated") is True
        and str(article.get("language", "")).lower() == "id"
        and article.get("translationStatus") == "success"
    )


def merge_duplicate_metadata(preferred, other):
    result = dict(preferred)

    # PENTING: pilihan metadata terbaik (gambar/deskripsi) tidak boleh
    # membuat tanggal berita kembali menjadi tanggal artikel yang lebih lama.
    # Saat dua record merujuk berita/URL/peristiwa yang sama, simpan tanggal
    # publishedAt paling baru agar hasil akhir tetap berada di urutan terbaru.
    preferred_date = get_article_datetime(preferred)
    other_date = get_article_datetime(other)
    if preferred_date and other_date:
        result["publishedAt"] = max(preferred_date, other_date).isoformat()
    elif other_date:
        result["publishedAt"] = other_date.isoformat()
    elif preferred_date:
        result["publishedAt"] = preferred_date.isoformat()

    if translation_succeeded(other) and not translation_succeeded(preferred):
        for key in (
            "title", "description", "originalTitle", "originalDescription",
            "originalLanguage", "language", "translated", "translationStatus",
            "titleEn", "descriptionEn", "translatedEn", "translationStatusEn"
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

    for field in ("image", "originalUrl", "originalTitle", "originalDescription", "titleEn", "descriptionEn"):
        if not result.get(field) and other.get(field):
            result[field] = other[field]

    if translation_succeeded(result):
        result["translated"] = True
        result["translationStatus"] = "success"
        result["language"] = "id"
    else:
        original_language = normalize_lang_code(
            result.get("originalLanguage", result.get("language", "id"))
        )
        if original_language == "en":
            result["originalLanguage"] = "en"
            result["language"] = "en"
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
    for path in (OUTPUT_FILE_ID, LEGACY_OUTPUT_FILE):
        previous = load_json(path, default=None)
        if isinstance(previous, dict) and isinstance(previous.get("articles"), list):
            return previous["articles"]
    return []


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
        "Pembersihan berita: %d kedaluwarsa (>%d hari), %d tanggal tidak valid, %d dipertahankan.",
        expired_count, MAX_AGE_DAYS, invalid_date_count, len(candidates)
    )

    candidates.sort(key=article_sort_key, reverse=True)

    # Periksa ulang artikel lama yang belum diterjemahkan ke ID maupun EN
    checked = succeeded = partial = failed = skipped = 0

    for article in candidates:
        src_lang = normalize_lang_code(
            article.get("originalLanguage", article.get("language", "id"))
        )
        country = article.get("country", article.get("sourceCountry", ""))
        need_id = (src_lang == "en") and (not translation_succeeded(article))
        need_en = (src_lang in ("id", "ms")) and (not article.get("titleEn"))

        if not need_id and not need_en:
            skipped += 1
            continue

        original_title = str(
            article.get("originalTitle") or article.get("title") or ""
        ).strip()
        original_description = str(
            article.get("originalDescription") or article.get("description") or ""
        ).strip()

        if not original_title:
            failed += 1
            continue

        checked += 1
        translated = translate_article(
            original_title, original_description, src_lang, country=country
        )

        article["title"] = translated["title"]
        article["description"] = translated["description"][:2000]
        article["titleEn"] = translated["titleEn"]
        article["descriptionEn"] = translated["descriptionEn"][:2000]
        article["originalTitle"] = translated["originalTitle"]
        article["originalDescription"] = translated["originalDescription"][:2000]
        article["originalLanguage"] = src_lang
        article["language"] = translated["language"]
        article["translated"] = translated["translated"]
        article["translationStatus"] = translated["translationStatus"]
        article["translatedEn"] = translated["translatedEn"]
        article["translationStatusEn"] = translated["translationStatusEn"]

        if translated["translationStatus"] == "success" or translated["translationStatusEn"] == "success":
            succeeded += 1
        elif translated["translationStatus"] == "partial" or translated["translationStatusEn"] == "partial":
            partial += 1
        else:
            failed += 1

    logging.info(
        "Pemeriksaan berita lama: diperiksa=%d, sukses=%d, sebagian=%d, gagal=%d, dilewati=%d",
        checked, succeeded, partial, failed, skipped
    )

    save_translation_cache()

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
    final_articles = unique[:MAX_ARTICLES]

    logging.info("Duplikasi peristiwa digabung: %d | Total berita unik: %d", duplicate_count, len(final_articles))
    return final_articles


# =========================================================
# MEMBANGUN OUTPUT PER BAHASA (news_id.json & news_en.json)
# =========================================================

def build_language_articles(final_articles, target_lang):
    localized = []
    # Jangan bergantung pada urutan input dari tahap sebelumnya.
    ordered_articles = sorted(final_articles, key=article_sort_key, reverse=True)
    for item in ordered_articles:
        raw_category = item.get("category", "Dunia Muslim")
        raw_tags = item.get("tags", [])

        if target_lang == "en":
            title_val = item.get("titleEn") or item.get("originalTitle") or item.get("title", "")
            desc_val = item.get("descriptionEn") or item.get("originalDescription") or item.get("description", "")
            tr_flag = bool(item.get("translatedEn", False))
            tr_status = item.get("translationStatusEn", "not_required")
            category_val = translate_category_to_en(raw_category)
            tags_val = [
                translate_category_to_en(t) if t in CATEGORY_EN_MAP else t
                for t in raw_tags
            ]
        else:
            title_val = item.get("title") or item.get("originalTitle", "")
            desc_val = item.get("description") or item.get("originalDescription", "")
            tr_flag = bool(item.get("translated", False))
            tr_status = item.get("translationStatus", "not_required")
            category_val = raw_category
            tags_val = raw_tags

        localized.append({
            "id": item.get("id", ""),
            "title": title_val,
            "description": desc_val,
            "originalTitle": item.get("originalTitle", title_val),
            "originalDescription": item.get("originalDescription", desc_val),
            "translated": tr_flag,
            "translationStatus": tr_status,
            "originalLanguage": item.get("originalLanguage", target_lang),
            "language": target_lang,
            "image": item.get("image", ""),
            "category": category_val,
            "tags": tags_val,
            "source": item.get("source", ""),
            "sources": item.get("sources", []),
            "country": item.get("country", ""),
            "sourceCountry": item.get("sourceCountry", ""),
            "region": item.get("region", ""),
            "publishedAt": item.get("publishedAt", ""),
            "originalUrl": item.get("originalUrl", ""),
        })
    return localized


# =========================================================
# MAIN
# =========================================================

def main():
    logging.info("========== MEMULAI UPDATE KABAR UMMAH (GROQ + ARGOS) ==========")

    sources = load_json(SOURCES_FILE, default=[])
    categories = load_json(CATEGORIES_FILE, default={})

    if not isinstance(sources, list) or not sources:
        raise RuntimeError("Daftar sumber RSS kosong atau tidak valid.")

    if not isinstance(categories, dict):
        categories = {}

    load_translation_cache()
    previous_articles = load_previous_articles()

    logging.info("Berita lama ditemukan: %d", len(previous_articles))

    all_new_articles = []
    source_stats = []

    for index, source in enumerate(sources, start=1):
        if source.get("enabled") is False:
            continue
        logging.info(
            "Memproses sumber %d/%d: %s",
            index, len(sources), source.get("name", "Unknown")
        )
        articles, stats = fetch_source(source, categories)
        all_new_articles.extend(articles)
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
        raise RuntimeError("Semua sumber RSS gagal. File JSON lama dipertahankan.")

    final_articles = merge_articles(all_new_articles, previous_articles)
    final_articles = refresh_missing_images(final_articles)
    save_translation_cache()

    images_found = sum(1 for item in final_articles if item.get("image"))
    images_missing = len(final_articles) - images_found
    status = "success" if failed_sources == 0 else "partial"
    now_iso = datetime.now(timezone.utc).isoformat()

    for lang in SUPPORTED_LANGS:
        localized_articles = build_language_articles(final_articles, lang)
        translated_count = sum(1 for a in localized_articles if a.get("translationStatus") == "success")
        partial_count = sum(1 for a in localized_articles if a.get("translationStatus") == "partial")
        failed_tr_count = sum(1 for a in localized_articles if a.get("translationStatus") == "failed")

        output = {
            "status": status,
            "language": lang,
            "lastUpdated": now_iso,
            "total": len(localized_articles),
            "newArticles": len(all_new_articles),
            "sourcesChecked": len(source_stats),
            "sourcesSucceeded": successful,
            "sourcesFailed": failed_sources,
            "sourceStats": source_stats,
            "translation": {
                "layers": ["Groq", "Argos Translate"],
                "groqSuccessCalls": GROQ_SUCCESS_COUNT,
                "groqLimitHit": GROQ_LIMIT_HIT,
                "argosSuccessCalls": ARGOS_SUCCESS_COUNT,
                "targetLanguage": lang,
                "translatedArticles": translated_count,
                "partialArticles": partial_count,
                "failedArticles": failed_tr_count,
                "cacheEntries": len(load_translation_cache()),
            },
            "images": {
                "found": images_found,
                "missing": images_missing,
            },
            "articles": localized_articles,
        }

        out_path = OUTPUT_FILE_ID if lang == "id" else OUTPUT_FILE_EN
        save_json(out_path, output)
        logging.info("Tersimpan %s (%d artikel)", out_path, len(localized_articles))

    logging.info("========== UPDATE SELESAI ==========")
    logging.info("Status                 : %s", status)
    logging.info("Sumber RSS berhasil    : %d/%d", successful, len(source_stats))
    logging.info("Total berita unik      : %d", len(final_articles))
    if final_articles:
        newest = final_articles[0]
        logging.info(
            "Berita paling baru     : %s | %s",
            newest.get("publishedAt", "-"),
            clean_text(newest.get("title", ""))[:160]
        )
    logging.info("Groq panggilan sukses  : %d (Limit hit: %s)", GROQ_SUCCESS_COUNT, GROQ_LIMIT_HIT)
    logging.info("Argos panggilan sukses : %d", ARGOS_SUCCESS_COUNT)
    logging.info("Gambar ditemukan       : %d | Kosong: %d", images_found, images_missing)
    logging.info("====================================")


if __name__ == "__main__":
    main()
