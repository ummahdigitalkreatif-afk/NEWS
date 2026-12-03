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

API_URL = "https://api.groq.com/openai/v1/chat/completions"
MODELS_URL = "https://api.groq.com/openai/v1/models"
API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.environ.get("GROQ_MODEL", "").strip()
CONFIG_PATH = os.environ.get("FEEDS_CONFIG_PATH", "config/feeds.json")

BATCH_SIZE = 6
SLEEP_BETWEEN_REQUESTS = 10
RSS_USER_AGENT = "Mozilla/5.0 (compatible; UmmahNewsAggregator/1.0; +https://github.com)"

PREFERRED_MODELS = [
    GROQ_MODEL,
    "qwen/qwen3.8-27b",
    "allam-2-7b",
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
]

EXCLUDED_MODEL_KEYWORDS = ("whisper", "guard", "tts", "orpheus", "safeguard")

# Hanya 2 bahasa: Indonesia ("id") dan Inggris ("en")
SUPPORTED_LANGS = ["id", "en"]

LANG_NAMES = {
    "id": "Indonesian",
    "ms": "Malay",
    "en": "English",
}

# Kata kunci luas (EN, ID, MS) untuk menjaring topik Islami, Gaza/Palestina, dan dunia Islam
ISLAMIC_KEYWORDS = [
    # Keislaman, ibadah & istilah syariat (EN, ID, MS)
    r"\bislam\b", r"\bislamic\b", r"\bkeislaman\b",
    r"\bmuslim\b", r"\bmuslims\b", r"\bmuslimin\b", r"\bmuslimah\b",
    r"\bummah\b", r"\bumat islam\b",
    r"\bhajj\b", r"\bhaji\b", r"\bumrah\b", r"\bumroh\b", r"\btabung haji\b",
    r"\bramadan\b", r"\bramadhan\b", r"\bramadhani\b", r"\bpuasa\b",
    r"\beid\b", r"\bidul fitri\b", r"\bidul adha\b", r"\blebaran\b", r"\baidilfitri\b", r"\baidiladha\b",
    r"\biftar\b", r"\bbuka puasa\b", r"\bsahur\b", r"\bsuhoor\b",
    r"\bmosque\b", r"\bmosques\b", r"\bmasjid\b", r"\bsurau\b", r"\bmushola\b", r"\bmusholla\b",
    r"\bprayer\b", r"\bprayers\b", r"\bsalat\b", r"\bsholat\b", r"\bshalat\b", r"\bsolat\b", r"\bsembahyang\b",
    r"\bquran\b", r"\bqur'an\b", r"\bal-quran\b", r"\bkoran\b", r"\bhadith\b", r"\bhadis\b", r"\bsunnah\b",
    r"\bhalal\b", r"\bharam\b", r"\bzakat\b", r"\binfaq\b", r"\bsedekah\b", r"\bwaqf\b", r"\bwakaf\b", r"\bsadaqah\b",
    r"\bsharia\b", r"\bshariah\b", r"\bsyariah\b", r"\bfiqh\b", r"\bfikih\b", r"\bfatwa\b",
    r"\bimam\b", r"\bmufti\b", r"\bshaykh\b", r"\bsheikh\b", r"\bulama\b", r"\bkyai\b", r"\bkiai\b", r"\bustadz\b", r"\bustaz\b",
    r"\bpesantren\b", r"\bpondok pesantren\b", r"\bmadrasa\b", r"\bmadrasah\b",
    r"\bhijab\b", r"\bjilbab\b", r"\bniqab\b",
    r"\bislamic banking\b", r"\bbank syariah\b", r"\bekonomi syariah\b", r"\bsukuk\b", r"\btakaful\b",
    r"\bmuhammadiyah\b", r"\bnahdlatul ulama\b", r"\bnu\b", r"\bmui\b", r"\bjakim\b",

    # Gaza, Palestina, Al-Quds & tempat suci
    r"\bgaza\b", r"\bpalestine\b", r"\bpalestinian\b", r"\bpalestinians\b", r"\bpalestina\b", r"\bpalestin\b",
    r"\bwest bank\b", r"\btepi barat\b", r"\brafah\b", r"\bkhan yunis\b",
    r"\bjerusalem\b", r"\bal-quds\b", r"\bal-aqsa\b", r"\baqsa\b",
    r"\bmecca\b", r"\bmekah\b", r"\bmekkah\b", r"\bmakkah\b",
    r"\bmedina\b", r"\bmadinah\b", r"\bkaaba\b", r"\bkabah\b", r"\bka'bah\b",

    # Organisasi & kawasan dunia Islam
    r"\boic\b", r"\boki\b", r"\borganisation of islamic cooperation\b",
    r"\bmiddle east\b", r"\btimur tengah\b", r"\bgulf\b", r"\bteluk\b", r"\barab league\b", r"\bliga arab\b",
]

# Pengecualian tegas: non-Muslim, gereja/agama lain, semua olahraga, & potensi penyimpangan
EXCLUDED_KEYWORDS = [
    # Non-Muslim, tempat ibadah & tokoh agama lain (EN, ID, MS)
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

    # Semua jenis olahraga & kompetisi olahraga (EN, ID, MS)
    r"\bsport\b", r"\bsports\b", r"\bolahraga\b", r"\bsukan\b",
    r"\bfootball\b", r"\bsoccer\b", r"\bsepakbola\b", r"\bsepak bola\b", r"\bbola sepak\b",
    r"\bbasketball\b", r"\bbasket\b", r"\bbadminton\b", r"\bbulu tangkis\b", r"\bbulutangkis\b",
    r"\btennis\b", r"\btenis\b", r"\bvolleyball\b", r"\bvoli\b", r"\bgolf\b", r"\bcricket\b",
    r"\bboxing\b", r"\btinju\b", r"\bufc\b", r"\bmma\b", r"\bwrestling\b", r"\bgulat\b",
    r"\bmotogp\b", r"\bformula 1\b", r"\bf1\b", r"\brally\b", r"\bbalap\b",
    r"\bolympic\b", r"\bolympics\b", r"\bolimpiade\b", r"\bworld cup\b", r"\bpiala dunia\b",
    r"\bleague\b", r"\bliga\b", r"\btournament\b", r"\bturnamen\b", r"\bkejohanan\b", r"\bchampionship\b",
    r"\bmatch\b", r"\bmatches\b", r"\bpertandingan\b", r"\bperlawanan\b", r"\bstadium\b", r"\bstadion\b",
    r"\bcoach\b", r"\bpelatih\b", r"\bgoal\b", r"\bgoals\b", r"\bscore\b", r"\bskor\b",

    # Hal berpotensi menyimpang / hiburan & larangan umum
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
IMAGE_EXT_PATTERN = re.compile(r"\.(jpg|jpeg|png|webp|gif)(\?.*)?$", re.IGNORECASE)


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
    # 1. Cek media_thumbnail
    thumbnails = entry.get("media_thumbnail")
    if isinstance(thumbnails, list) and thumbnails:
        for item in thumbnails:
            raw_url = item.get("url") if isinstance(item, dict) else getattr(item, "url", "")
            url = normalize_image_url(raw_url)
            if url:
                return url

    # 2. Cek media_content
    media_contents = entry.get("media_content")
    if isinstance(media_contents, list) and media_contents:
        for item in media_contents:
            raw_url = item.get("url") if isinstance(item, dict) else getattr(item, "url", "")
            url = normalize_image_url(raw_url)
            if url:
                return url

    # 3. Cek enclosures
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

    # 4. Cek links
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

    # 5. Ekstrak tag <img src="..."> dari summary / description / content HTML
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
    fallback_model = next((m for m in PREFERRED_MODELS if m and is_chat_capable_model(m)), "allam-2-7b")
    if not API_KEY:
        return fallback_model

    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    }

    try:
        resp = requests.get(MODELS_URL, headers=headers, timeout=30)
        if resp.ok:
            models_data = resp.json().get("data", [])
            available_ids = [m.get("id") for m in models_data if m.get("id")]
            print(f"[INFO] Model aktif di Groq: {', '.join(available_ids)}")

            for candidate in PREFERRED_MODELS:
                if candidate and candidate in available_ids and is_chat_capable_model(candidate):
                    print(f"[INFO] Menggunakan model: {candidate}")
                    return candidate

            for mid in available_ids:
                if is_chat_capable_model(mid):
                    print(f"[INFO] Otomatis memilih model aktif: {mid}")
                    return mid
        else:
            print(f"[WARN] Gagal cek /models ({resp.status_code}): {resp.text[:200]}")
    except Exception as e:
        print(f"[WARN] Gagal mengambil daftar model Groq: {e}")

    return fallback_model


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
    return default_category


def fetch_base_articles():
    articles = []
    seen_ids = set()
    allowed_categories, active_feeds = load_config_data()

    for feed_info in active_feeds:
        feed = feedparser.parse(feed_info["url"], agent=RSS_USER_AGENT)
        matched_count = 0

        for entry in feed.entries[:25]:
            if matched_count >= feed_info["limit"]:
                break

            title = clean_html(entry.get("title", ""))
            summary_raw = clean_html(entry.get("summary", ""))
            summary = (summary_raw[:200] + "...") if len(summary_raw) > 200 else summary_raw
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

    start_obj = cleaned.find("{")
    end_obj = cleaned.rfind("}")
    if start_obj != -1 and end_obj != -1 and end_obj > start_obj:
        try:
            obj = json.loads(cleaned[start_obj:end_obj + 1])
            if isinstance(obj, dict) and isinstance(obj.get("articles"), list):
                return obj["articles"]
        except Exception:
            pass

    return []


def translate_chunk_with_groq(chunk, source_lang_code, target_lang_code):
    if not API_KEY:
        raise RuntimeError("GROQ_API_KEY kosong atau tidak terbaca")
    if not chunk:
        return {}

    source_lang_name = LANG_NAMES.get(source_lang_code, source_lang_code)
    target_lang_name = LANG_NAMES.get(target_lang_code, target_lang_code)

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

    system_prompt = (
        "You are a professional news translator for an Islamic mobile app called Ummah. "
        f"Translate from {source_lang_name} ({source_lang_code}) into {target_lang_name} ({target_lang_code}). "
        "Translate 'title', 'summary', 'category', and 'country' naturally while preserving Islamic terms accurately and respectfully. "
        "Do not modify 'id'. "
        "Return ONLY a JSON array of objects with keys: id, title, summary, category, country. Do not wrap in markdown."
    )

    body = {
        "model": GROQ_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(payload_items, ensure_ascii=False)},
        ],
        "temperature": 0.2,
    }

    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    }

    for attempt in range(2):
        response = requests.post(API_URL, headers=headers, json=body, timeout=60)
        if response.status_code == 429 and attempt == 0:
            wait_sec = 20
            print(f"[INFO] Rate limit (429) pada {source_lang_code}->{target_lang_code}, tunggu {wait_sec}s lalu coba ulang...")
            time.sleep(wait_sec)
            continue
        if not response.ok:
            raise RuntimeError(f"HTTP {response.status_code} ({GROQ_MODEL}): {response.text[:300]}")
        data = response.json()
        content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
        translated_list = parse_translated_items(content)
        return {item["id"]: item for item in translated_list if isinstance(item, dict) and "id" in item}

    return {}


def translate_articles_batched(src_articles, source_lang_code, target_lang_code):
    translated_map = {}
    for i in range(0, len(src_articles), BATCH_SIZE):
        chunk = src_articles[i:i + BATCH_SIZE]
        try:
            part_map = translate_chunk_with_groq(chunk, source_lang_code, target_lang_code)
            translated_map.update(part_map)
        except Exception as e:
            print(f"[WARN] Gagal menerjemahkan chunk ({source_lang_code} -> {target_lang_code}): {e}")
        time.sleep(SLEEP_BETWEEN_REQUESTS)
    return translated_map


def build_articles_for_language(base_articles, target_lang):
    to_translate_groups = defaultdict(list)
    translations_by_id = {}

    for art in base_articles:
        src_lang = art["source_lang"]
        if target_lang == "id":
            # Untuk news_id.json:
            # - Artikel sudah berbahasa "id" langsung dipakai
            # - Artikel Malaysia ("Malaysia" atau "ms") tidak diterjemahkan ke ID, langsung dicampurkan
            if src_lang == "id" or is_malaysia_article(art):
                translations_by_id[art["id"]] = {
                    "title": art["title"],
                    "summary": art["summary"],
                    "category": art["category"],
                    "country": art["country"],
                }
            else:
                to_translate_groups[src_lang].append(art)
        else:
            # Untuk news_en.json:
            # - Artikel sudah berbahasa "en" langsung dipakai
            # - Artikel "id" maupun Malaysia ("ms") diterjemahkan ke bahasa Inggris ("en")
            if src_lang == "en":
                translations_by_id[art["id"]] = {
                    "title": art["title"],
                    "summary": art["summary"],
                    "category": art["category"],
                    "country": art["country"],
                }
            else:
                to_translate_groups[src_lang].append(art)

    for src_lang, src_articles in to_translate_groups.items():
        translated_map = translate_articles_batched(src_articles, src_lang, target_lang)
        for art in src_articles:
            t = translated_map.get(art["id"], {})
            translations_by_id[art["id"]] = {
                "title": t.get("title") or art["title"],
                "summary": t.get("summary") or art["summary"],
                "category": t.get("category") or art["category"],
                "country": t.get("country") or art["country"],
            }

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
    global GROQ_MODEL
    os.makedirs("data", exist_ok=True)
    GROQ_MODEL = resolve_active_groq_model()
    base_articles = fetch_base_articles()
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    for lang in SUPPORTED_LANGS:
        localized_articles = build_articles_for_language(base_articles, lang)

        output = {
            "last_updated": now_iso,
            "language": lang,
            "total": len(localized_articles),
            "articles": localized_articles,
        }

        with open(f"data/news_{lang}.json", "w", encoding="utf-8") as f:
            json.dump(output, f, ensure_ascii=False, indent=2)
        print(f"[OK] Berhasil membuat data/news_{lang}.json ({len(localized_articles)} artikel)")


if __name__ == "__main__":
    generate_localized_files()
