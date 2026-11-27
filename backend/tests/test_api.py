"""API tests for the MediaVault v1 vertical slice.

Every test creates its own data and never depends on execution order.
"""

from __future__ import annotations

import uuid


def _unique(prefix: str) -> str:
    return f"{prefix} {uuid.uuid4().hex[:10]}"


def _create_media(client, **overrides) -> dict:
    payload = {"category": "game", "title_ru": _unique("Тестовая запись")}
    payload.update(overrides)
    response = client.post("/api/v1/media", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


# --- health & categories ---------------------------------------------------


def test_health(client):
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_categories_seeded_six_in_order(client):
    response = client.get("/api/v1/categories")
    assert response.status_code == 200
    body = response.json()
    assert [item["code"] for item in body] == [
        "game", "anime", "series", "movie", "animation", "manga"
    ]
    for item in body:
        assert set(item) == {"id", "code", "name_ru", "sort_order"}
        assert isinstance(item["name_ru"], str) and item["name_ru"]


# --- create -----------------------------------------------------------------


def test_create_media_returns_201_with_fields(client):
    item = _create_media(
        client,
        title_ru=_unique("Игра"),
        title_original="Test Game",
        release_year=2025,
        image_url="https://example.com/cover.png",
        external_source="manual",
        external_id=uuid.uuid4().hex,
    )
    assert item["category"] == "game"
    assert item["title_original"] == "Test Game"
    assert item["release_year"] == 2025
    assert item["image_url"] == "https://example.com/cover.png"
    assert item["library"] == {
        "media_id": item["id"],
        "status": None,
        "user_rating": None,
        "is_favorite": False,
        "personal_note": None,
    }


def test_create_media_requires_non_empty_title(client):
    response = client.post("/api/v1/media", json={"category": "game", "title_ru": "  "})
    assert response.status_code == 422


def test_create_media_rejects_unknown_category(client):
    response = client.post(
        "/api/v1/media", json={"category": "boardgame", "title_ru": "Каркассон"}
    )
    assert response.status_code == 422


def test_create_media_rejects_non_http_image_url(client):
    response = client.post(
        "/api/v1/media",
        json={"category": "game", "title_ru": "Игра", "image_url": "file:///C:/x.png"},
    )
    assert response.status_code == 422


def test_anime_feature_film_is_animation_category(client):
    item = _create_media(
        client,
        category="animation",
        title_ru="Принцесса Мононоке",
        title_original="もののけ姫",
        source_format="anime_movie",
    )
    assert item["category"] == "animation"


def test_anime_movie_is_reclassified_to_animation(client):
    item = _create_media(
        client, category="anime", source_format="anime_movie", title_ru=_unique("Полнометражка")
    )
    assert item["category"] == "animation"


def test_create_media_rejects_duplicate_external_ids(client):
    external_id = uuid.uuid4().hex
    _create_media(client, external_source="manual", external_id=external_id)
    response = client.post(
        "/api/v1/media",
        json={
            "category": "game",
            "title_ru": _unique("Дубликат"),
            "external_source": "manual",
            "external_id": external_id,
        },
    )
    assert response.status_code == 409


def test_release_year_derived_from_release_date(client):
    item = _create_media(client, title_ru=_unique("Дата выхода"), release_date="1997-07-12")
    assert item["release_year"] == 1997


# --- detail -----------------------------------------------------------------


def test_media_detail_404(client):
    assert client.get("/api/v1/media/999999999").status_code == 404


def test_media_detail_returns_library_defaults_before_any_patch(client):
    item = _create_media(client)
    response = client.get(f"/api/v1/media/{item['id']}")
    assert response.status_code == 200
    assert response.json()["library"] == {
        "media_id": item["id"],
        "status": None,
        "user_rating": None,
        "is_favorite": False,
        "personal_note": None,
    }


# --- library PATCH ----------------------------------------------------------


def test_library_status_survives_readback(client):
    item = _create_media(client)

    updated = client.patch(
        f"/api/v1/media/{item['id']}/library",
        json={"status": "want_to_play", "is_favorite": True, "personal_note": "Проверить"},
    )
    assert updated.status_code == 200
    assert updated.json()["status"] == "want_to_play"

    detail = client.get(f"/api/v1/media/{item['id']}")
    assert detail.status_code == 200
    assert detail.json()["library"]["status"] == "want_to_play"
    assert detail.json()["library"]["is_favorite"] is True
    assert detail.json()["library"]["personal_note"] == "Проверить"


def test_library_patch_does_not_touch_metadata(client):
    item = _create_media(
        client, title_ru=_unique("Метаданные"), release_year=1999, description="Описание"
    )
    client.patch(f"/api/v1/media/{item['id']}/library", json={"status": "played"})

    detail = client.get(f"/api/v1/media/{item['id']}").json()
    assert detail["title_ru"] == item["title_ru"]
    assert detail["category"] == "game"
    assert detail["release_year"] == 1999
    assert detail["description"] == "Описание"


def test_library_patch_is_partial(client):
    item = _create_media(client)
    client.patch(
        f"/api/v1/media/{item['id']}/library",
        json={"status": "want_to_play", "personal_note": "Заметка"},
    )
    updated = client.patch(f"/api/v1/media/{item['id']}/library", json={"is_favorite": True}).json()
    assert updated["status"] == "want_to_play"
    assert updated["personal_note"] == "Заметка"
    assert updated["is_favorite"] is True


def test_library_patch_null_clears_status_and_note(client):
    item = _create_media(client)
    client.patch(
        f"/api/v1/media/{item['id']}/library",
        json={"status": "played", "personal_note": "снести"},
    )
    updated = client.patch(
        f"/api/v1/media/{item['id']}/library", json={"status": None, "personal_note": None}
    ).json()
    assert updated["status"] is None
    assert updated["personal_note"] is None


def test_library_patch_rejects_unknown_status(client):
    item = _create_media(client)
    response = client.patch(
        f"/api/v1/media/{item['id']}/library", json={"status": "masterpiece"}
    )
    assert response.status_code == 422


def test_library_patch_rejects_null_is_favorite(client):
    item = _create_media(client)
    response = client.patch(f"/api/v1/media/{item['id']}/library", json={"is_favorite": None})
    assert response.status_code == 422


def test_library_patch_unknown_media_404(client):
    response = client.patch("/api/v1/media/999999999/library", json={"status": "played"})
    assert response.status_code == 404


# --- list: search, filter, sorting, pagination ------------------------------


def test_search_is_server_side_and_case_insensitive(client):
    title = _unique("Принцесса")
    _create_media(client, title_ru=title, title_original="Princess")
    _create_media(client, title_ru=_unique("Совсем другое название"))

    response = client.get("/api/v1/media", params={"q": "принцесса"})
    assert response.status_code == 200
    titles = [item["title_ru"] for item in response.json()["items"]]
    assert title in titles
    assert all("принцесса" in t.casefold() for t in titles)


def test_search_matches_original_title(client):
    item = _create_media(client, title_ru=_unique("Русское название"), title_original="Yakusoku no Neba")
    response = client.get("/api/v1/media", params={"q": "yakusoku"})
    assert item["title_ru"] in [i["title_ru"] for i in response.json()["items"]]


def test_category_filter(client):
    marker = _unique("Фильтр").lower()
    game_item = _create_media(client, title_ru=f"Игра {marker}")
    movie_item = _create_media(client, category="movie", title_ru=f"Фильм {marker}")

    response = client.get("/api/v1/media", params={"category": "movie", "q": marker})
    titles = [i["title_ru"] for i in response.json()["items"]]
    assert movie_item["title_ru"] in titles
    assert game_item["title_ru"] not in titles


def test_deterministic_sorting_by_release_year(client):
    marker = _unique("Сортировка")
    for year in (1990, 2010, 2000):
        _create_media(client, title_ru=f"{marker} {year}", release_year=year)

    response = client.get(
        "/api/v1/media",
        params={"q": marker, "sort": "release_year", "order": "desc", "page_size": 100},
    )
    years = [item["release_year"] for item in response.json()["items"]]
    assert len(years) == 3
    assert years == sorted(years, reverse=True)

    asc = client.get(
        "/api/v1/media",
        params={"q": marker, "sort": "release_year", "order": "asc", "page_size": 100},
    )
    asc_years = [item["release_year"] for item in asc.json()["items"]]
    assert asc_years == sorted(asc_years)


def test_list_rejects_unknown_sort(client):
    response = client.get("/api/v1/media", params={"sort": "random"})
    assert response.status_code == 422


def test_pagination(client):
    marker = uuid.uuid4().hex
    for index in range(5):
        _create_media(client, title_ru=f"Страница {marker} {index}")

    page1 = client.get(
        "/api/v1/media", params={"q": marker, "page_size": 2, "page": 1}
    ).json()
    assert page1["total"] == 5
    assert page1["page"] == 1
    assert page1["page_size"] == 2
    assert page1["pages"] == 3
    assert len(page1["items"]) == 2

    page2 = client.get(
        "/api/v1/media", params={"q": marker, "page_size": 2, "page": 2}
    ).json()
    assert len(page2["items"]) == 2
    assert not {i["id"] for i in page1["items"]} & {i["id"] for i in page2["items"]}

    page3 = client.get(
        "/api/v1/media", params={"q": marker, "page_size": 2, "page": 3}
    ).json()
    assert len(page3["items"]) == 1


def test_pagination_rejects_invalid_page(client):
    response = client.get("/api/v1/media", params={"page": 0})
    assert response.status_code == 422
    response = client.get("/api/v1/media", params={"page_size": 0})
    assert response.status_code == 422


def test_repeated_default_sorting_is_stable(client):
    marker = _unique("Стабильность")
    for _ in range(3):
        _create_media(client, title_ru=marker)
    first = client.get("/api/v1/media", params={"q": marker}).json()["items"]
    second = client.get("/api/v1/media", params={"q": marker}).json()["items"]
    assert [i["id"] for i in first] == [i["id"] for i in second]


def test_filter_by_status_and_favorite(client):
    marker = _unique("СтатусФильтр")
    watched = _create_media(client, category="movie", title_ru=f"{marker} Просмотрено")
    fav_only = _create_media(client, category="movie", title_ru=f"{marker} Избранное")
    _create_media(client, category="movie", title_ru=f"{marker} Пусто")

    client.patch(f"/api/v1/media/{watched['id']}/library", json={"status": "watched"})
    client.patch(f"/api/v1/media/{fav_only['id']}/library", json={"is_favorite": True})

    by_status = client.get("/api/v1/media", params={"q": marker, "status": "watched"}).json()
    assert [i["id"] for i in by_status["items"]] == [watched["id"]]

    by_no_status = client.get("/api/v1/media", params={"q": marker, "status": "no_status"}).json()
    assert {i["id"] for i in by_no_status["items"]} == {fav_only["id"], by_no_status["items"][0]["id"], by_no_status["items"][1]["id"]}
    assert watched["id"] not in {i["id"] for i in by_no_status["items"]}

    by_fav = client.get("/api/v1/media", params={"q": marker, "is_favorite": "true"}).json()
    assert [i["id"] for i in by_fav["items"]] == [fav_only["id"]]


def test_sort_by_rating_puts_nulls_last(client):
    marker = _unique("Рейтинг")
    low = _create_media(client, title_ru=f"{marker} Low", rating=5.2)
    high = _create_media(client, title_ru=f"{marker} High", rating=9.4)
    unrated = _create_media(client, title_ru=f"{marker} None")

    desc_res = client.get(
        "/api/v1/media", params={"q": marker, "sort": "rating", "order": "desc"}
    ).json()["items"]
    assert [i["id"] for i in desc_res] == [high["id"], low["id"], unrated["id"]]


def test_media_extended_visual_fields_and_stats(client):
    item = _create_media(
        client,
        category="game",
        title_ru=_unique("Визуал"),
        rating=8.7,
        logo_url="https://example.com/logo.png",
        backdrop_url="https://example.com/backdrop.jpg",
        screenshots=["https://example.com/s1.jpg", "https://example.com/s2.jpg"],
    )
    assert item["rating"] == 8.7
    assert item["logo_url"] == "https://example.com/logo.png"
    assert item["backdrop_url"] == "https://example.com/backdrop.jpg"
    assert item["screenshots"] == [
        "https://example.com/s1.jpg",
        "https://example.com/s2.jpg",
    ]

    stats = client.get("/api/v1/stats")
    assert stats.status_code == 200
    body = stats.json()
    assert body["total"] >= 1
    assert set(body["by_category"]) == {"game", "anime", "series", "movie", "animation", "manga"}
    assert "recent_items" in body


def test_filter_by_year_and_release_state(client):
    from datetime import date, timedelta

    marker = _unique("ГодФильтр")
    today = date.today()
    past_year = today.year - 5
    future_date = (today + timedelta(days=30)).isoformat()

    old_item = _create_media(
        client,
        category="movie",
        title_ru=f"{marker} Старый",
        release_year=past_year,
        release_date=f"{past_year}-05-10",
        rating=7.5,
    )
    current_rated = _create_media(
        client,
        category="movie",
        title_ru=f"{marker} Вышел",
        release_year=today.year,
        release_date=today.isoformat(),
        rating=8.1,
    )
    future_item = _create_media(
        client,
        category="movie",
        title_ru=f"{marker} Будущий",
        release_year=today.year + 1,
        release_date=future_date,
    )
    no_date_item = _create_media(
        client,
        category="movie",
        title_ru=f"{marker} БезДаты",
    )

    by_year = client.get("/api/v1/media", params={"q": marker, "year": past_year}).json()
    assert [i["id"] for i in by_year["items"]] == [old_item["id"]]

    by_range = client.get(
        "/api/v1/media",
        params={"q": marker, "year_from": past_year, "year_to": today.year},
    ).json()
    assert {i["id"] for i in by_range["items"]} == {old_item["id"], current_rated["id"]}

    released = client.get(
        "/api/v1/media", params={"q": marker, "release_state": "released"}
    ).json()
    assert {i["id"] for i in released["items"]} == {old_item["id"], current_rated["id"]}

    unreleased = client.get(
        "/api/v1/media", params={"q": marker, "release_state": "unreleased"}
    ).json()
    assert {i["id"] for i in unreleased["items"]} == {future_item["id"], no_date_item["id"]}

    years_res = client.get("/api/v1/media/years", params={"category": "movie"})
    assert years_res.status_code == 200
    years_list = years_res.json()
    assert past_year in years_list
    assert years_list == sorted(years_list, reverse=True)


def test_spa_routes_and_api_404(client):
    root = client.get("/")
    assert root.status_code in (200, 503)
    missing_api = client.get("/api/v1/nonexistent")
    assert missing_api.status_code == 404


def test_manga_category_and_read_statuses(client):
    item = _create_media(
        client,
        category="manga",
        title_ru=_unique("Берсерк"),
        title_original="ベルセルク",
        release_year=1989,
        source_format="manga",
        publication_status="ongoing",
    )
    assert item["category"] == "manga"
    assert item["source_format"] == "manga"
    assert item["publication_status"] == "ongoing"

    completed_item = _create_media(
        client,
        category="manga",
        title_ru=_unique("Стальной алхимик"),
        release_year=2001,
        source_format="manga",
        publication_status="completed",
    )

    read_res = client.patch(
        f"/api/v1/media/{item['id']}/library",
        json={"status": "read", "is_favorite": True},
    )
    assert read_res.status_code == 200, read_res.text
    assert read_res.json()["status"] == "read"
    assert read_res.json()["user_rating"] == 5

    rated_res = client.patch(
        f"/api/v1/media/{item['id']}/library",
        json={"user_rating": 10},
    )
    assert rated_res.status_code == 200
    assert rated_res.json()["user_rating"] == 10

    want_res = client.patch(
        f"/api/v1/media/{item['id']}/library",
        json={"status": "want_to_read"},
    )
    assert want_res.status_code == 200
    assert want_res.json()["status"] == "want_to_read"
    assert want_res.json()["user_rating"] is None

    listed = client.get("/api/v1/media", params={"category": "manga", "status": "want_to_read"})
    assert listed.status_code == 200
    assert item["id"] in [it["id"] for it in listed.json()["items"]]

    completed_list = client.get(
        "/api/v1/media",
        params={"category": "manga", "publication_status": "completed", "page_size": 100},
    )
    assert completed_list.status_code == 200
    completed_ids = {it["id"] for it in completed_list.json()["items"]}
    assert completed_item["id"] in completed_ids
    assert item["id"] not in completed_ids

    manhwa_item = _create_media(
        client,
        category="manga",
        title_ru=_unique("Поднятие уровня"),
        release_year=2018,
        source_format="manhwa",
        publication_status="completed",
    )
    by_format = client.get(
        "/api/v1/media",
        params={"category": "manga", "source_format": "manhwa", "page_size": 100},
    )
    assert by_format.status_code == 200
    manhwa_ids = {it["id"] for it in by_format.json()["items"]}
    assert manhwa_item["id"] in manhwa_ids
    assert item["id"] not in manhwa_ids

    formats_res = client.get("/api/v1/media/formats", params={"category": "manga"})
    assert formats_res.status_code == 200
    formats_map = {entry["format"]: entry["count"] for entry in formats_res.json()}
    assert formats_map["manga"] >= 2
    assert formats_map["manhwa"] >= 1


def test_mangadex_cover_proxy_rejects_invalid_paths(client):
    assert client.get("/api/v1/media/mangadex-cover/not-a-uuid/cover.jpg").status_code == 422
    assert (
        client.get(
            "/api/v1/media/mangadex-cover/801513ba-a712-498c-8f57-cae55b38cc92/bad$name.jpg"
        ).status_code
        == 422
    )



def test_upload_image_and_create_custom_card_with_screenshots(client, tmp_path, monkeypatch):
    import base64
    from app.api import media as media_api

    monkeypatch.setattr(media_api, "UPLOADS_DIR", tmp_path / "uploads")

    # Minimal valid 1x1 PNG
    tiny_png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00"
        b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    b64_png = "data:image/png;base64," + base64.b64encode(tiny_png).decode("ascii")

    # 1. Reject non-image bytes
    bad_resp = client.post(
        "/api/v1/media/upload-image",
        json={"data_base64": base64.b64encode(b"not-an-image").decode("ascii")},
    )
    assert bad_resp.status_code == 422

    # 2. Upload cover + screenshot
    up_cover = client.post(
        "/api/v1/media/upload-image",
        json={"data_base64": b64_png, "filename": "cover.png"},
    )
    assert up_cover.status_code == 201, up_cover.text
    cover_url = up_cover.json()["url"]
    assert cover_url.startswith("/api/v1/media/uploads/")

    up_shot = client.post(
        "/api/v1/media/upload-image",
        json={"data_base64": b64_png, "filename": "shot1.png"},
    )
    assert up_shot.status_code == 201, up_shot.text
    shot_url = up_shot.json()["url"]

    # 3. Verify uploaded image is served back
    served = client.get(cover_url)
    assert served.status_code == 200
    assert served.headers["content-type"].startswith("image/png")
    assert served.content == tiny_png

    # 4. Create custom card with local cover, local screenshot, and future release date
    created = client.post(
        "/api/v1/media",
        json={
            "category": "game",
            "title_ru": "Ожидаемая инди-игра",
            "title_original": "Upcoming Indie",
            "release_date": "2027-11-15",
            "description": "Своя карточка для анонсированного релиза.",
            "image_url": cover_url,
            "screenshots": [shot_url, "https://example.com/extra-shot.jpg"],
        },
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["image_url"] == cover_url
    assert body["screenshots"] == [shot_url, "https://example.com/extra-shot.jpg"]
    assert body["release_year"] == 2027

    lib = client.patch(
        f"/api/v1/media/{body['id']}/library",
        json={
            "status": "want_to_play",
            "is_favorite": True,
            "personal_note": "Очень жду релиз!",
        },
    )
    assert lib.status_code == 200, lib.text
    assert lib.json()["status"] == "want_to_play"
    assert lib.json()["personal_note"] == "Очень жду релиз!"
