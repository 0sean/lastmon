import base64
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import threading
import time

from PIL import Image
import requests
import sentry_sdk

from gif_thread import gif_thread

POLL_INTERVAL_SECONDS = 5
COLLAGE_TTL_SECONDS = 600
HTTP_TIMEOUT_SECONDS = 10
TOKEN_REFRESH_MARGIN_SECONDS = 60
IMAGE_URL_CACHE_MAX = 256


class SpotifyClient:
    def __init__(self, session, client_id, client_secret):
        self._session = session
        self._client_id = client_id
        self._client_secret = client_secret
        self._token = None
        self._expires_at = 0.0
        self._lock = threading.Lock()

    def _get_token(self):
        with self._lock:
            now = time.monotonic()
            if self._token and now < self._expires_at:
                return self._token

            auth = base64.b64encode(
                f"{self._client_id}:{self._client_secret}".encode()
            ).decode()
            resp = self._session.post(
                "https://accounts.spotify.com/api/token",
                data={"grant_type": "client_credentials"},
                headers={"Authorization": f"Basic {auth}"},
                timeout=HTTP_TIMEOUT_SECONDS,
            )
            resp.raise_for_status()
            payload = resp.json()
            self._token = payload["access_token"]
            expires_in = payload.get("expires_in", 3600)
            self._expires_at = now + max(expires_in - TOKEN_REFRESH_MARGIN_SECONDS, 0)
            return self._token

    def search(self, search_type, query):
        token = self._get_token()
        resp = self._session.get(
            "https://api.spotify.com/v1/search",
            params={"q": query, "type": search_type, "limit": 1},
            headers={"Authorization": f"Bearer {token}"},
            timeout=HTTP_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        return resp.json()[f"{search_type}s"]["items"]


def _cache_set(cache, key, value):
    if len(cache) >= IMAGE_URL_CACHE_MAX:
        cache.pop(next(iter(cache)))
    cache[key] = value


def get_track_image(provider, track, spotify, url_cache):
    cache_key = ("track", track.artist, track.title)
    if cache_key in url_cache:
        return url_cache[cache_key]

    image_url = provider.get_track_image_url(track)

    if image_url is None and spotify is not None:
        items = spotify.search("track", f"artist:{track.artist} track:{track.title}")
        if items and items[0]["album"]["images"]:
            image_url = items[0]["album"]["images"][0]["url"]

    if image_url is not None:
        _cache_set(url_cache, cache_key, image_url)
    return image_url


def _fetch_tile(session, index, image_url):
    resp = session.get(image_url, timeout=HTTP_TIMEOUT_SECONDS)
    resp.raise_for_status()
    with Image.open(BytesIO(resp.content)) as art:
        tile = art.convert("RGB").resize((80, 80), Image.Resampling.BILINEAR)
    return index, tile


def generate_collage(provider, spotify, session, url_cache):
    albums = provider.get_top_albums(9)
    tasks = []
    for i, album in enumerate(albums):
        artist_name = album.artist
        album_title = album.title
        cache_key = ("album", artist_name, album_title)

        if cache_key in url_cache:
            image_url = url_cache[cache_key]
        else:
            image_url = provider.get_album_image_url(album)
            if image_url is None and spotify is not None:
                items = spotify.search(
                    "album", f"artist:{artist_name} album:{album_title}"
                )
                if items and items[0]["images"]:
                    images = items[0]["images"]
                    image_url = images[1]["url"] if len(images) > 1 else images[0]["url"]
            if image_url is not None:
                _cache_set(url_cache, cache_key, image_url)

        if image_url is not None:
            tasks.append((i, image_url))

    collage = Image.new("RGB", (240, 240))
    if tasks:
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = [
                executor.submit(_fetch_tile, session, i, url)
                for i, url in tasks
            ]
            for future in futures:
                try:
                    i, tile = future.result()
                    collage.paste(tile, ((i % 3) * 80, (i // 3) * 80))
                except Exception as e:
                    print(f"Failed to fetch collage tile: {e}")

    img = Image.new("RGB", size=(320, 240), color=(0, 0, 0))
    img.paste(collage, (40, 0))
    return img


def display_thread(
    disp,
    provider,
    spotify_client_id,
    spotify_client_secret,
    sentry_enabled,
    display_lock,
    stop_event,
):
    session = requests.Session()
    session.headers["User-Agent"] = "lastmon/1.0 (https://github.com/0sean/lastmon)"
    spotify = (
        SpotifyClient(session, spotify_client_id, spotify_client_secret)
        if spotify_client_id and spotify_client_secret
        else None
    )
    url_cache = {}

    current_state = None
    cached_collage = None
    cached_collage_time = 0.0

    active_gif_thread = None
    active_gif_stop = None
    active_gif_url = None

    def stop_active_gif():
        nonlocal active_gif_thread, active_gif_stop, active_gif_url
        if active_gif_stop is not None:
            active_gif_stop.set()
        if active_gif_thread is not None and active_gif_thread.is_alive():
            active_gif_thread.join(timeout=2)
        active_gif_thread = None
        active_gif_stop = None
        active_gif_url = None

    def display_image(image_url):
        nonlocal active_gif_thread, active_gif_stop, active_gif_url
        if image_url is None:
            return

        if image_url.lower().endswith(".gif"):
            if active_gif_url == image_url and active_gif_thread is not None and active_gif_thread.is_alive():
                return
            stop_active_gif()
            resp = session.get(image_url, timeout=HTTP_TIMEOUT_SECONDS)
            resp.raise_for_status()
            art = Image.open(BytesIO(resp.content))
            gif_stop = threading.Event()
            gt = threading.Thread(
                target=gif_thread,
                args=(art, disp, display_lock, gif_stop),
                daemon=True,
            )
            active_gif_stop = gif_stop
            active_gif_thread = gt
            active_gif_url = image_url
            gt.start()
        else:
            stop_active_gif()
            resp = session.get(image_url, timeout=HTTP_TIMEOUT_SECONDS)
            resp.raise_for_status()
            with Image.open(BytesIO(resp.content)) as art:
                resized = art.convert("RGB").resize((240, 240), Image.Resampling.BILINEAR)
            img = Image.new("RGB", size=(320, 240), color=(0, 0, 0))
            img.paste(resized, (40, 0))
            with display_lock:
                if not stop_event.is_set():
                    disp.display(img)

    try:
        while not stop_event.is_set():
            try:
                track = provider.get_now_playing()
                if track is not None:
                    artist = track.artist
                    title = track.title
                    track_state = ("track", artist, title)

                    if track_state != current_state:
                        if sentry_enabled:
                            sentry_sdk.set_context("track", {
                                "track_artist": artist,
                                "track_title": title,
                            })
                        print(artist, "-", title)
                        image_url = get_track_image(provider, track, spotify, url_cache)
                        if image_url is None:
                            print(f"No artwork found for {artist} - {title}")
                        else:
                            display_image(image_url)
                        current_state = track_state
                else:
                    now = time.monotonic()
                    collage_stale = (
                        cached_collage is None
                        or (now - cached_collage_time) >= COLLAGE_TTL_SECONDS
                    )
                    if collage_stale or current_state != ("collage",):
                        if sentry_enabled and current_state != ("collage",):
                            sentry_sdk.set_context("track", {
                                "artist": "-",
                                "title": "-",
                            })
                        if current_state != ("collage",):
                            print("No track playing")
                        if collage_stale:
                            cached_collage = generate_collage(
                                provider, spotify, session, url_cache
                            )
                            cached_collage_time = now
                        stop_active_gif()
                        with display_lock:
                            if not stop_event.is_set():
                                disp.display(cached_collage)
                        current_state = ("collage",)
            except Exception as e:
                print(f"Error in display thread, trying again: {e}")

            stop_event.wait(POLL_INTERVAL_SECONDS)
    finally:
        stop_active_gif()
        provider.close()
        session.close()
