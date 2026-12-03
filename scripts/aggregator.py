import feedparser
import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from bs4 import BeautifulSoup
import requests

API_URL = "https://api.groq.com/openai/v1/chat/completions"
API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")
CONFIG_PATH = os.environ.get("FEEDS_CONFIG_PATH", "config/feeds.json")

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

# Kata kunci luas untuk menjaring topik Islami, Gaza/Palestina, dan dunia Islam
ISLAMIC_KEYWORDS = [
    # Keislaman, ibadah & istilah syariat
    r"\bislam\b", r"\bislamic\b", r"\bmuslim\b", r"\bmuslims\b", r"\bummah\b",
    r"\bhajj\b", r"\bumrah\b", r"\bramadan\b", r"\bramadhan\b",
    r"\beid\b", r"\biftar\b", r"\bsahur\b", r"\bsuhoor\b",
    r"\bmosque\b", r"\bmosques\b", r"\bmasjid\b", r"\bprayer\b", r"\bprayers\b",
    r"\bquran\b", r"\bqur'an\b", r"\bkoran\b", r"\bhadith\b", r"\bsunnah\b",
    r"\bhalal\b", r"\bharam\b", r"\bzakat\b", r"\bwaqf\b", r"\bsadaqah\b",
    r"\bsharia\b", r"\bshariah\b", r"\bfiqh\b", r"\bfatwa\b",
    r"\bimam\b", r"\bmufti\b", r"\bshaykh\b", r"\bsheikh\b", r"\bulama\b",
    r"\bpesantren\b", r"\bmadrasa\b", r"\bmadrasah\b", r"\bhijab\b", r"\bniqab\b",
    r"\bislamic banking\b", r"\bsukuk\b", r"\btakaful\b",

    # Gaza, Palestina, Al-Quds & tempat suci
    r"\bgaza\b", r"\bpalestine\b", r"\bpalestinian\b", r"\bpalestinians\b",
    r"\bpalestina\b", r"\bwest bank\b", r"\brafah\b", r"\bkhan yunis\b",
    r"\bjerusalem\b", r"\bal-quds\b", r"\bal-aqsa\b", r"\baqsa\b",
    r"\bmecca\b", r"\bmakkah\b", r"\bmedina\b", r"\bmadinah\b", r"\bkaaba\b",

    # Organisasi & kawasan dunia Islam
    r"\boic\b", r"\borganisation of islamic cooperation\b",
    r"\bmiddle east\b", r"\bgulf\b", r"\barab league\b",
]

# Pengecualian tegas: non-Muslim, gereja/agama lain, semua olahraga, & potensi penyimpangan
EXCLUDED_KEYWORDS = [
    # Non-Muslim, tempat ibadah & tokoh agama lain
    r"\bchurch\b", r"\bchurches\b", r"\bgereja\b",
    r"\bcathedral\b", r"\bkatedral\b", r"\bchapel\b", r"\bkapel\b",
    r"\bvatican\b", r"\bpope\b", r"\bpaus\b", r"\bbishop\b", r"\buskup\b",
    r"\bchristian\b", r"\bchristians\b", r"\bchristianity\b", r"\bkristen\b", r"\bnasrani\b",
    r"\bcatholic\b", r"\bkatolik\b", r"\bprotestant\b", r"\bprotestan\b",
    r"\bjewish\b", r"\bjudaism\b", r"\bsynagogue\b", r"\bsinagoge\b", r"\brabbi\b",
    r"\bhindu\b", r"\bhinduism\b", r"\btemple\b", r"\btemples\b", r"\bkuil\b", r"\bpura\b",
    r"\bbuddhist\b", r"\bbuddhism\b", r"\bmonastery\b", r"\bwihara\b", r"\bmonk\b", r"\bbiksu\b",
    r"\bchristmas\b", r"\bnatal\b", r"\beaster\b", r"\bpaskah\b",
    r"\bnon-muslim\b", r"\bnon muslim\b", r"\bnon-islamic\b", r"\bnon islamic\b",

    # Semua jenis olahraga & kompetisi olahraga
    r"\bsport\b", r"\bsports\b", r"\bolahraga\b",
    r"\bfootball\b", r"\bsoccer\b", r"\bsepakbola\b", r"\bsepak bola\b",
    r"\bbasketball\b", r"\bbasket\b", r"\bbadminton\b", r"\bbulu tangkis\b", r"\bbulutangkis\b",
    r"\btennis\b", r"\btenis\b", r"\bvolleyball\b", r"\bvoli\b", r"\bgolf\b", r"\bcricket\b",
    r"\bboxing\b", r"\btinju\b", r"\bufc\b", r"\bmma\b", r"\bwrestling\b", r"\bgulat\b",
    r"\bmotogp\b", r"\bformula 1\b", r"\bf1\b", r"\brally\b", r"\bbalap\b",
    r"\bolympic\b", r"\bolympics\b", r"\bolimpiade\b", r"\bworld cup\b", r"\bpiala dunia\b",
    r"\bleague\b", r"\bliga\b", r"\btournament\b", r"\bturnamen\b", r"\bchampionship\b",
    r"\bmatch\b", r"\bmatches\b", r"\bpertandingan\b", r"\bstadium\b", r"\bstadion\b",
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
    r"\b(gaza|palestine|palestinian|palestinians|palestina|west bank|jerusalem|al-quds|al-aqsa|aqsa|rafah|khan yunis)\b",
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


def load_config_data(config_path=CONFIG_PATH):
    with open(config_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    allowed_categories = set(data.get("categories", []))
    active_feeds = []

    for feed in data.get("feeds", []):
        if not feed.get("enabled", True):
            continue
        url = (feed.get("url") or "").strip()
        source = (feed.get("source") or "Islamic News").strip()
        category = (feed.get("category") or "World").strip()
        region = (feed.get("region") or "Global").strip()
        islamic_only = bool(feed.get("islamic_only", False))
        limit = int(feed.get("limit", 4))

        if not url:
            continue
        if allowed_categories and category not in allowed_categories:
            print(f"[WARN] Kategori '{category}' pada '{source}' belum terdaftar di 'categories'.")

        active_feeds.append({
            "url": url,
            "source": source,
            "category": category,
            "region": region,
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
                "region": feed_info["region"],
                "source": feed_info["source"],
                "published_at": entry.get(
                    "published", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
                ),
                "url": link,
                "image_url": extract_image(entry),
            })

    return articles


def translate_batch_with_groq(articles, target_lang_code):
    if not API_KEY or not articles:
        return {}

    target_lang_name = LANG_NAMES.get(target_lang_code, target_lang_code)
    payload_wrapper = {
        "articles": [
            {
                "id": a["id"],
                "title": a["title"],
                "summary": a["summary"],
                "category": a["category"],
                "region": a["region"],
            }
            for a in articles
        ]
    }

    system_prompt = (
        "You are a professional news translator for an Islamic mobile app called Ummah. "
        f"Translate 'title', 'summary', 'category', and 'region' naturally into {target_lang_name} ({target_lang_code}). "
        "Preserve Islamic terminology accurately and respectfully. Do not modify 'id'. "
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
    response.raise_for_status()
    data = response.json()

    content = data["choices"][0]["message"]["content"]
    parsed = json.loads(content)
    translated_list = parsed.get("articles", [])
    return {item["id"]: item for item in translated_list if "id" in item}


def generate_localized_files():
    os.makedirs("data", exist_ok=True)
    base_articles = fetch_base_articles()
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    for lang in SUPPORTED_LANGS:
        if lang == "en":
            localized_articles = base_articles
        else:
            try:
                translated_map = translate_batch_with_groq(base_articles, lang)
                time.sleep(3)
            except Exception as e:
                print(f"[WARN] Gagal menerjemahkan ke '{lang}' via Groq: {e}")
                translated_map = {}

            localized_articles = []
            for art in base_articles:
                item = art.copy()
                t = translated_map.get(art["id"])
                if t:
                    item["title"] = t.get("title") or art["title"]
                    item["summary"] = t.get("summary") or art["summary"]
                    item["category"] = t.get("category") or art["category"]
                    item["region"] = t.get("region") or art["region"]
                localized_articles.append(item)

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
