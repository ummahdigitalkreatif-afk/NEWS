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
GROQ_MODEL = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile").strip()
CONFIG_PATH = os.environ.get("FEEDS_CONFIG_PATH", "config/feeds.json")

PREFERRED_MODELS = [
    GROQ_MODEL,
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
]

# Sesuai dengan AppLanguage.java
SUPPORTED_LANGS = ["id", "ms", "en", "ja", "ko", "zh", "fr", "de", "it"]

LANG_NAMES = {
    "id": "Indonesian",
    "ms": "Malay",
    "en": "English",
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Simplified Chinese",
    "fr": "French",
    "de": "German",
    "it": "Italian",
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


def clean_html(raw_html):
    return BeautifulSoup(raw_html or "", "html.parser").get_text(" ", strip=True)


def extract_image(entry):
    if "media_content" in entry and len(entry.media_content) > 0:
        return entry.media_content[0].get("url", "")
    if "links" in entry:
        for link in entry.links:
            if link.get("type", "").startswith("image/"):
                return link.get("href", "")
    return ""


def normalize_lang_code(lang_code):
    code = (lang_code or "en").strip().lower()
    if code == "in":
        return "id"
    return code


def resolve_active_groq_model():
    fallback_model = next((m for m in PREFERRED_MODELS if m), "llama-3.3-70b-versatile")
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
                if candidate and candidate in available_ids:
                    print(f"[INFO] Menggunakan model: {candidate}")
                    return candidate

            for mid in available_ids:
                lower = mid.lower()
                if "whisper" not in lower and "guard" not in lower and "tts" not in lower:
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

    # 1. Tolak jika mengandung konten non-Muslim, gereja/agama lain, olahraga, atau eksklusi lain
    if EXCLUDED_PATTERN.search(combined_text):
        return False

    # 2. Jika feed khusus Islami, lolos setelah lulus filter eksklusi
    if feed_info.get("islamic_only", False):
        return True

    # 3. Untuk feed umum/lintas negara, wajib terindikasi topik Islami, Gaza/Palestina, atau dunia Islam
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
        feed = feedparser.parse(feed_info["url"])
        matched_count = 0

        for entry in feed.entries[:25]:
            if matched_count >= feed_info["limit"]:
                break

            title = clean_html(entry.get("title", ""))
            summary_raw = clean_html(entry.get("summary", ""))
            summary = (summary_raw[:220] + "...") if len(summary_raw) > 220 else summary_raw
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


def translate_batch_with_groq(articles, source_lang_code, target_lang_code):
    if not API_KEY:
        raise RuntimeError("GROQ_API_KEY kosong atau tidak terbaca")
    if not articles:
        return {}

    source_lang_name = LANG_NAMES.get(source_lang_code, source_lang_code)
    target_lang_name = LANG_NAMES.get(target_lang_code, target_lang_code)

    payload_wrapper = {
        "articles": [
            {
                "id": a["id"],
                "title": a["title"],
                "summary": a["summary"],
                "category": a["category"],
                "country": a["country"],
            }
            for a in articles
        ]
    }

    system_prompt = (
        "You are a professional news translator for an Islamic mobile app called Ummah. "
        f"Translate from {source_lang_name} ({source_lang_code}) into {target_lang_name} ({target_lang_code}). "
        "Translate 'title', 'summary', 'category', and 'country' naturally while preserving Islamic terms accurately and respectfully. "
        "Do not modify 'id'. "
        "Output MUST be a valid JSON object with a single root key 'articles' containing the translated list."
    )

    body = {
        "model": GROQ_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(payload_wrapper, ensure_ascii=False)},
        ],
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }

    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json",
    }

    response = requests.post(API_URL, headers=headers, json=body, timeout=60)
    if not response.ok:
        raise RuntimeError(f"HTTP {response.status_code} ({GROQ_MODEL}): {response.text[:300]}")
    data = response.json()

    content = data["choices"][0]["message"]["content"]
    parsed = json.loads(content)
    translated_list = parsed.get("articles", [])
    return {item["id"]: item for item in translated_list if "id" in item}


def build_articles_for_language(base_articles, target_lang):
    grouped_by_source_lang = defaultdict(list)
    for art in base_articles:
        grouped_by_source_lang[art["source_lang"]].append(art)

    translations_by_id = {}

    for src_lang, src_articles in grouped_by_source_lang.items():
        if src_lang == target_lang:
            for art in src_articles:
                translations_by_id[art["id"]] = {
                    "title": art["title"],
                    "summary": art["summary"],
                    "category": art["category"],
                    "country": art["country"],
                }
        else:
            try:
                translated_map = translate_batch_with_groq(src_articles, src_lang, target_lang)
                time.sleep(2)
            except Exception as e:
                print(f"[WARN] Gagal menerjemahkan ({src_lang} -> {target_lang}): {e}")
                translated_map = {}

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
