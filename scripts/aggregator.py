import feedparser
import json
import hashlib
import os
import time
import requests
from datetime import datetime, timezone
from bs4 import BeautifulSoup

API_URL = "https://api.groq.com/openai/v1/chat/completions"
API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")

# Sinkron dengan AppLanguage.java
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

RSS_FEEDS = [
    {"url": "https://aboutislam.net/feed/", "source": "About Islam", "category": "Lifestyle"},
    {"url": "https://www.islamicity.org/feed/", "source": "IslamiCity", "category": "World"},
    {"url": "https://muslimmatters.org/feed/", "source": "MuslimMatters", "category": "Opinion"},
]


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


def fetch_base_articles():
    articles = []
    seen_ids = set()

    for feed_info in RSS_FEEDS:
        feed = feedparser.parse(feed_info["url"])
        for entry in feed.entries[:4]:  # 4 artikel per feed agar hemat kuota per jam
            title = clean_html(entry.get("title", ""))
            summary_raw = clean_html(entry.get("summary", ""))
            summary = (summary_raw[:220] + "...") if len(summary_raw) > 220 else summary_raw
            link = entry.get("link", "")
            if not title or not link:
                continue

            art_id = hashlib.md5(link.encode("utf-8")).hexdigest()[:10]
            if art_id in seen_ids:
                continue
            seen_ids.add(art_id)

            articles.append({
                "id": art_id,
                "title": title,
                "summary": summary,
                "category": feed_info["category"],
                "source": feed_info["source"],
                "published_at": entry.get("published", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")),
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
            }
            for a in articles
        ]
    }

    system_prompt = (
        "You are a professional news translator for an Islamic mobile app called Ummah. "
        f"Translate 'title', 'summary', and 'category' naturally into {target_lang_name} ({target_lang_code}). "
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
