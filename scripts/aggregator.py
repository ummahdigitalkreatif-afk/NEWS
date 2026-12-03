from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import time
from bs4 import BeautifulSoup
import feedparser
import requests

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.environ.get("GROQ_MODEL", "").strip()

CONFIG_PATH = os.environ.get("FEEDS_CONFIG_PATH", "config/feeds.json")
CACHE_PATH = os.environ.get("TRANSLATION_CACHE_PATH", "data/translation_cache.json")

MAX_TOTAL_ARTICLES = 500
MAX_ENTRIES_PER_FEED = 80
BATCH_SIZE = 10
SLEEP_BETWEEN_REQUESTS = 5
RSS_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

PREFERRED_GROQ_MODELS = [
    GROQ_MODEL,
    "qwen/qwen3.8-27b",
    "allam-2-7b",
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
]
EXCLUDED_MODEL_KEYWORDS = ("whisper", "guard", "tts", "orpheus", "safeguard")

SUPPORTED_LANGS = ["id", "en"]

LANG_NAMES = {
    "id": "Indonesian",
    "ms": "Malay",
    "en": "English",
}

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
    r"\bvatican\b", r"\bvatikan\b", r"\bpope\b", r"\bpaus\b", r"\bbishop\b", r"\buskup\b",
    r"\bchristian\b", r"\bchristians\b", r"\bchristianity\b", r"\bkristen\b", r"\bnasrani\b",
    r"\bcatholic\b", r"\bkatolik\b", r"\bprotestant\b", r"\bprotestan\b",
    r"\bjewish\b", r"\bjudaism\b", r"\bsynagogue\b", r"\bsinagoge\b", r"\brabbi\b",
    r"\bhindu\b", r"\bhinduism\b", r"\btemple\b", r"\btemples\b", r"\bkuil\b", r"\bpura\b", r"\btokong\b",
    r"\bbuddhist\b", r"\bbuddhism\b", r"\bmonastery\b", r"\bwihara\b", r"\bmonk\b", r"\bbiksu\b",
    r"\bchristmas\b", r"\bnatal\b", r"\bkrismas\b", r"\beaster\b", r"\bpaskah\b",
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
IMAGE_EXT_PATTERN = re.compile(r"\.(jpg|jpeg|png|webp|gif)(\?.*)?$", re.IGNORECASE)

ACTIVE_GROQ_MODEL = None
GROQ_LIMIT_HIT = False
ARGOS_INDEX_UPDATED = False
ARGOS_INSTALLED_PAIRS = set()


def clean_html(raw_html):
    return BeautifulSoup(raw_html or "", "html.parser").get_text(" ", strip=True)


def normalize_image_url(url):
    u = (url or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        return "https:" + u
    return u


def extract_image(entry):
    thumbnails = entry.get("media_thumbnail")
    if isinstance(thumbnails, list) and thumbnails:
        for item in thumbnails:
            raw_url = item.get("url") if isinstance(item, dict) else getattr(item, "url", "")
            url = normalize_image_url(raw_url)
            if url:
                return url

    media_contents = entry.get("media_content")
    if isinstance(media_contents, list) and media_contents:
        for item in media_contents:
            raw_url = item.get("url") if isinstance(item, dict) else getattr(item, "url", "")
            url = normalize_image_url(raw_url)
            if url:
                return url

    enclosures = entry.get("enclosures")
    if isinstance(enclosures, list) and enclosures:
        for item in enclosures:
            if isinstance(item, dict):
                enc_type = (item.get("type") or "").lower()
                raw_url = item.get("href") or item.get("url") or ""
            else:
                enc_type = (getattr(item, "type", "") or "").lower()
                raw_url = getattr(item, "href", "") or getattr(item, "url", "") or ""
            url = normalize_image_url(raw_url)
            if url and ("image" in enc_type or IMAGE_EXT_PATTERN.search(url)):
                return url

    links = entry.get("links")
    if isinstance(links, list) and links:
        for link in links:
            if isinstance(link, dict):
                l_type = (link.get("type") or "").lower()
                rel = (link.get("rel") or "").lower()
                raw_url = link.get("href") or ""
            else:
                l_type = (getattr(link, "type", "") or "").lower()
                rel = (getattr(link, "rel", "") or "").lower()
                raw_url = getattr(link, "href", "") or ""
            url = normalize_image_url(raw_url)
            if url and ("image" in l_type or rel == "enclosure" or IMAGE_EXT_PATTERN.search(url)):
                return url

    html_candidates = []
    if entry.get("summary"):
        html_candidates.append(entry.get("summary"))
    if entry.get("description"):
        html_candidates.append(entry.get("description"))
    contents = entry.get("content")
    if isinstance(contents, list):
        for c in contents:
            val = c.get("value") if isinstance(c, dict) else getattr(c, "value", "")
            if val:
                html_candidates.append(val)

    for raw_html in html_candidates:
        if not raw_html or "<img" not in raw_html.lower():
            continue
        soup = BeautifulSoup(raw_html, "html.parser")
        img_tag = soup.find("img")
        if img_tag:
            src = (
                img_tag.get("src")
                or img_tag.get("data-src")
                or img_tag.get("data-lazy-src")
                or ""
            )
            url = normalize_image_url(src)
            if url:
                return url

    return ""


def normalize_lang_code(lang_code):
    code = (lang_code or "en").strip().lower()
    if code == "in":
        return "id"
    if code in ("id", "ms", "en"):
        return code
    return "en"


def is_malaysia_article(article):
    country = (article.get("country") or "").strip().lower()
    src_lang = (article.get("source_lang") or "").strip().lower()
    return country == "malaysia" or src_lang == "ms"


def is_chat_capable_model(model_id):
    lower = (model_id or "").lower()
    return bool(lower) and not any(kw in lower for kw in EXCLUDED_MODEL_KEYWORDS)


def resolve_active_groq_model():
    global ACTIVE_GROQ_MODEL
    if ACTIVE_GROQ_MODEL:
        return ACTIVE_GROQ_MODEL

    fallback_model = next((m for m in PREFERRED_GROQ_MODELS if m and is_chat_capable_model(m)), "allam-2-7b")
    if not GROQ_API_KEY:
        ACTIVE_GROQ_MODEL = fallback_model
        return ACTIVE_GROQ_MODEL

    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }

    try:
        resp = requests.get(GROQ_MODELS_URL, headers=headers, timeout=30)
        if resp.ok:
            models_data = resp.json().get("data", [])
            available_ids = [m.get("id") for m in models_data if m.get("id")]
            for candidate in PREFERRED_GROQ_MODELS:
                if candidate and candidate in available_ids and is_chat_capable_model(candidate):
                    ACTIVE_GROQ_MODEL = candidate
                    return ACTIVE_GROQ_MODEL
            for mid in available_ids:
                if is_chat_capable_model(mid):
                    ACTIVE_GROQ_MODEL = mid
                    return ACTIVE_GROQ_MODEL
    except Exception:
        pass

    ACTIVE_GROQ_MODEL = fallback_model
    return ACTIVE_GROQ_MODEL


def load_cache(cache_path=CACHE_PATH):
    if not os.path.exists(cache_path):
        return {}
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_cache(cache_data, cache_path=CACHE_PATH):
    os.makedirs(os.path.dirname(cache_path) or ".", exist_ok=True)
    if len(cache_data) > 1500:
        keys = list(cache_data.keys())[-1500:]
        cache_data = {k: cache_data[k] for k in keys}
    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(cache_data, f, ensure_ascii=False, indent=2)


def load_config_data(config_path=CONFIG_PATH):
    with open(config_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    allowed_categories = set(data.get("categories", []))
    active_feeds = []

    for feed in data.get("feeds", []):
        if not feed.get("enabled", True):
            continue
        url = (feed.get("url") or "").strip()
        source = (feed.get("source") or feed.get("name") or "Islamic News").strip()
        source_lang = normalize_lang_code(feed.get("language") or "en")
        country = (feed.get("country") or feed.get("region") or "International").strip()
        category = (feed.get("category") or "World").strip()
        islamic_only = bool(feed.get("islamic_only", False))
        limit = int(feed.get("limit", 4))

        if not url:
            continue
        if allowed_categories and category not in allowed_categories:
            print(f"[WARN] Kategori '{category}' pada '{source}' belum terdaftar di 'categories'.")

        active_feeds.append({
            "url": url,
            "source": source,
            "source_lang": source_lang,
            "country": country,
            "category": category,
            "islamic_only": islamic_only,
            "limit": max(1, limit),
        })

    return allowed_categories, active_feeds


def is_allowed_islamic_news(title, summary, feed_info):
    combined_text = f"{title} {summary}"
    if EXCLUDED_PATTERN.search(combined_text):
        return False
    if feed_info.get("islamic_only", False):
        return True
    return bool(ISLAMIC_PATTERN.search(combined_text))


def resolve_category(title, summary, default_category, allowed_categories):
    combined_text = f"{title} {summary}"
    if "Palestine & Gaza" in allowed_categories and PALESTINE_PATTERN.search(combined_text):
        return "Palestine & Gaza"
    if "Quran & Hadith" in allowed_categories and QURAN_HADITH_PATTERN.search(combined_text):
        return "Quran & Hadith"
    if "End Times & Eschatology" in allowed_categories and END_TIMES_PATTERN.search(combined_text):
        return "End Times & Eschatology"
    return default_category


def fetch_base_articles():
    articles = []
    seen_ids = set()
    allowed_categories, active_feeds = load_config_data()

    headers = {
        "User-Agent": RSS_USER_AGENT,
        "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    }

    for feed_info in active_feeds:
        if len(articles) >= MAX_TOTAL_ARTICLES:
            break

        try:
            resp = requests.get(feed_info["url"], headers=headers, timeout=25)
            if resp.ok and resp.content:
                feed = feedparser.parse(resp.content)
            else:
                print(f"[WARN] Feed '{feed_info['source']}' gagal diakses (HTTP {resp.status_code}): {feed_info['url']}")
                feed = feedparser.parse(feed_info["url"], agent=RSS_USER_AGENT)
        except Exception as e:
            print(f"[WARN] Error mengambil feed '{feed_info['source']}': {e}")
            feed = feedparser.parse(feed_info["url"], agent=RSS_USER_AGENT)

        total_entries = len(feed.entries)
        matched_count = 0

        for entry in feed.entries[:MAX_ENTRIES_PER_FEED]:
            if len(articles) >= MAX_TOTAL_ARTICLES:
                break
            if matched_count >= feed_info["limit"]:
                break

            title = clean_html(entry.get("title", ""))
            summary_raw = clean_html(entry.get("summary", ""))
            summary = (summary_raw[:180] + "...") if len(summary_raw) > 180 else summary_raw
            link = entry.get("link", "")
            if not title or not link:
                continue

            if not is_allowed_islamic_news(title, summary_raw, feed_info):
                continue

            art_id = hashlib.md5(link.encode("utf-8")).hexdigest()[:10]
            if art_id in seen_ids:
                continue
            seen_ids.add(art_id)
            matched_count += 1

            resolved_category = resolve_category(
                title, summary_raw, feed_info["category"], allowed_categories
            )

            articles.append({
                "id": art_id,
                "title": title,
                "summary": summary,
                "category": resolved_category,
                "country": feed_info["country"],
                "source": feed_info["source"],
                "source_lang": feed_info["source_lang"],
                "published_at": entry.get(
                    "published", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
                ),
                "url": link,
                "image_url": extract_image(entry),
            })

        print(f"[INFO] {feed_info['source']} ({feed_info['country']}): {matched_count}/{total_entries} entri lolos")

    print(f"[INFO] Total artikel terkumpul (maks {MAX_TOTAL_ARTICLES}): {len(articles)}")
    return articles


def parse_translated_items(raw_content):
    if not raw_content:
        return []
    cleaned = re.sub(r"<think>.*?</think>", "", raw_content, flags=re.DOTALL).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.MULTILINE).strip()

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict) and isinstance(parsed.get("articles"), list):
            return parsed["articles"]
        if isinstance(parsed, list):
            return parsed
    except Exception:
        pass

    start_arr = cleaned.find("[")
    end_arr = cleaned.rfind("]")
    if start_arr != -1 and end_arr != -1 and end_arr > start_arr:
        try:
            arr = json.loads(cleaned[start_arr:end_arr + 1])
            if isinstance(arr, list):
                return arr
        except Exception:
            pass

    return []


def build_prompt_texts(chunk, source_lang_code, target_lang_code):
    source_lang_name = LANG_NAMES.get(source_lang_code, source_lang_code)
    target_lang_name = LANG_NAMES.get(target_lang_code, target_lang_code)
    system_prompt = (
        "You are a professional news translator for an Islamic mobile app called Ummah. "
        f"Translate from {source_lang_name} ({source_lang_code}) into {target_lang_name} ({target_lang_code}). "
        "Translate 'title', 'summary', 'category', and 'country' naturally while preserving Islamic terms accurately and respectfully. "
        "Do not modify 'id'. "
        "Return ONLY a JSON array of objects with keys: id, title, summary, category, country. Do not wrap in markdown."
    )
    payload_items = [
        {
            "id": a["id"],
            "title": a["title"],
            "summary": a["summary"],
            "category": a["category"],
            "country": a["country"],
        }
        for a in chunk
    ]
    return system_prompt, json.dumps(payload_items, ensure_ascii=False)


def layer1_groq_chunk(chunk, source_lang_code, target_lang_code):
    global GROQ_LIMIT_HIT
    if GROQ_LIMIT_HIT or not GROQ_API_KEY:
        return None

    model_name = resolve_active_groq_model()
    system_prompt, user_json = build_prompt_texts(chunk, source_lang_code, target_lang_code)

    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }
    body = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_json},
        ],
        "temperature": 0.2,
    }

    resp = requests.post(GROQ_CHAT_URL, headers=headers, json=body, timeout=60)
    if resp.status_code == 429:
        GROQ_LIMIT_HIT = True
        print("[WARN] Lapisan 1 (Groq) terkena limit (429), langsung beralih ke Lapisan 2 (Argos Translate).")
        return None
    if not resp.ok:
        raise RuntimeError(f"Groq HTTP {resp.status_code}: {resp.text[:250]}")

    content = resp.json().get("choices", [{}])[0].get("message", {}).get("content", "")
    items = parse_translated_items(content)
    return {item["id"]: item for item in items if isinstance(item, dict) and "id" in item}


def ensure_argos_pair(from_code, to_code):
    global ARGOS_INDEX_UPDATED, ARGOS_INSTALLED_PAIRS
    argos_from = "id" if from_code in ("id", "ms") else "en"
    argos_to = "id" if to_code == "id" else "en"
    if argos_from == argos_to:
        return None

    pair_key = f"{argos_from}->{argos_to}"
    if pair_key in ARGOS_INSTALLED_PAIRS:
        return (argos_from, argos_to)

    try:
        import argostranslate.package as argos_pkg  # type: ignore
        import argostranslate.translate as argos_tr  # type: ignore

        installed_languages = argos_tr.get_installed_languages()
        from_lang = next((l for l in installed_languages if l.code == argos_from), None)
        to_lang = next((l for l in installed_languages if l.code == argos_to), None)

        if from_lang is None or to_lang is None or from_lang.get_translation(to_lang) is None:
            if not ARGOS_INDEX_UPDATED:
                argos_pkg.update_package_index()
                ARGOS_INDEX_UPDATED = True
            available = argos_pkg.get_available_packages()
            pkg = next(
                (p for p in available if p.from_code == argos_from and p.to_code == argos_to),
                None,
            )
            if pkg is None:
                print(f"[WARN] Paket Argos Translate untuk {pair_key} tidak tersedia.")
                return None
            download_path = pkg.download()
            argos_pkg.install_from_path(download_path)

        ARGOS_INSTALLED_PAIRS.add(pair_key)
        return (argos_from, argos_to)
    except Exception as e:
        print(f"[WARN] Gagal menyiapkan Argos Translate ({pair_key}): {e}")
        return None


def layer2_argos_chunk(chunk, source_lang_code, target_lang_code):
    pair = ensure_argos_pair(source_lang_code, target_lang_code)
    if not pair:
        return {}

    argos_from, argos_to = pair
    try:
        import argostranslate.translate as argos_tr  # type: ignore

        result = {}
        for art in chunk:
            title_tr = argos_tr.translate(art["title"], argos_from, argos_to) if art["title"] else ""
            summary_tr = argos_tr.translate(art["summary"], argos_from, argos_to) if art["summary"] else ""
            result[art["id"]] = {
                "id": art["id"],
                "title": title_tr or art["title"],
                "summary": summary_tr or art["summary"],
                "category": art["category"],
                "country": art["country"],
            }
        return result
    except Exception as e:
        print(f"[WARN] Lapisan 2 (Argos Translate) gagal pada {argos_from}->{argos_to}: {e}")
        return {}


def translate_chunk_two_layers(chunk, source_lang_code, target_lang_code):
    if not chunk:
        return {}

    if not GROQ_LIMIT_HIT and GROQ_API_KEY:
        try:
            res = layer1_groq_chunk(chunk, source_lang_code, target_lang_code)
            if res:
                return res
        except Exception as e:
            print(f"[WARN] Lapisan 1 (Groq) error ({source_lang_code}->{target_lang_code}): {e}")

    return layer2_argos_chunk(chunk, source_lang_code, target_lang_code)


def build_articles_for_language(base_articles, target_lang, cache):
    translations_by_id = {}
    to_translate_groups = defaultdict(list)

    for art in base_articles:
        art_id = art["id"]
        src_lang = art["source_lang"]
        cache_key = f"{art_id}:{src_lang}->{target_lang}"

        if target_lang == "id":
            if src_lang == "id" or is_malaysia_article(art):
                translations_by_id[art_id] = {
                    "title": art["title"],
                    "summary": art["summary"],
                    "category": art["category"],
                    "country": art["country"],
                }
                continue
        else:
            if src_lang == "en":
                translations_by_id[art_id] = {
                    "title": art["title"],
                    "summary": art["summary"],
                    "category": art["category"],
                    "country": art["country"],
                }
                continue

        if cache_key in cache:
            translations_by_id[art_id] = cache[cache_key]
        else:
            to_translate_groups[src_lang].append(art)

    for src_lang, src_articles in to_translate_groups.items():
        for i in range(0, len(src_articles), BATCH_SIZE):
            chunk = src_articles[i:i + BATCH_SIZE]
            translated_map = translate_chunk_two_layers(chunk, src_lang, target_lang)
            for art in chunk:
                t = translated_map.get(art["id"], {})
                entry_val = {
                    "title": t.get("title") or art["title"],
                    "summary": t.get("summary") or art["summary"],
                    "category": t.get("category") or art["category"],
                    "country": t.get("country") or art["country"],
                }
                translations_by_id[art["id"]] = entry_val
                if t:
                    cache[f"{art['id']}:{src_lang}->{target_lang}"] = entry_val
            if not GROQ_LIMIT_HIT and GROQ_API_KEY:
                time.sleep(SLEEP_BETWEEN_REQUESTS)

    localized_articles = []
    for art in base_articles:
        t = translations_by_id.get(art["id"], {})
        localized_articles.append({
            "id": art["id"],
            "title": t.get("title") or art["title"],
            "summary": t.get("summary") or art["summary"],
            "category": t.get("category") or art["category"],
            "country": t.get("country") or art["country"],
            "source": art["source"],
            "published_at": art["published_at"],
            "url": art["url"],
            "image_url": art["image_url"],
        })

    return localized_articles


def generate_localized_files():
    os.makedirs("data", exist_ok=True)
    cache = load_cache()
    base_articles = fetch_base_articles()
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    for lang in SUPPORTED_LANGS:
        localized_articles = build_articles_for_language(base_articles, lang, cache)
        output = {
            "last_updated": now_iso,
            "language": lang,
            "total": len(localized_articles),
            "articles": localized_articles,
        }
        with open(f"data/news_{lang}.json", "w", encoding="utf-8") as f:
            json.dump(output, f, ensure_ascii=False, indent=2)
        print(f"[OK] Berhasil membuat data/news_{lang}.json ({len(localized_articles)} artikel)")

    save_cache(cache)


if __name__ == "__main__":
    generate_localized_files()
