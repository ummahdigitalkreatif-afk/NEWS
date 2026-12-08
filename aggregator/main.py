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
            "sourceLanguage": "en",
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
        and normalize_language_code(item.get("originalLanguage")) in ("id", "ms")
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
    english_output["translation"] = {
        "engine": "Groq with Argos Translate fallback",
        "sourceLanguage": "id/ms",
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
