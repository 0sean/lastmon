from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import quote

import requests

HTTP_TIMEOUT_SECONDS = 10
LISTENBRAINZ_API_BASE = "https://api.listenbrainz.org"
CAA_BASE = "https://coverartarchive.org/release"
LISTENBRAINZ_STATS_RANGES = ("this_month", "month", "all_time")


@dataclass
class Track:
    artist: str
    title: str
    image_url: Optional[str] = None
    _raw: Any = None


@dataclass
class Album:
    artist: str
    title: str
    image_url: Optional[str] = None
    _raw: Any = None


def _caa_image_url(caa_release_mbid, caa_id, size):
    if caa_release_mbid and caa_id is not None:
        return f"{CAA_BASE}/{quote(str(caa_release_mbid), safe='')}/{caa_id}-{size}.jpg"
    return None


class LastFMProvider:
    def __init__(self, username, api_key):
        if not username:
            raise ValueError("LASTFM_USERNAME is required when using the lastfm provider")
        if not api_key:
            raise ValueError("LASTFM_API_KEY is required when using the lastfm provider")

        import pylast

        self._pylast = pylast
        self._username = username
        self._network = pylast.LastFMNetwork(api_key=api_key)

    def get_now_playing(self):
        track = self._network.get_user(self._username).get_now_playing()
        if track is None:
            return None
        return Track(
            artist=track.get_artist().get_name(),
            title=track.get_title(),
            _raw=track,
        )

    def get_track_image_url(self, track):
        if track._raw is None:
            return track.image_url
        album = track._raw.get_album()
        if album is not None:
            return album.get_cover_image(self._pylast.SIZE_EXTRA_LARGE)
        return None

    def get_top_albums(self, limit=9):
        albums = self._network.get_user(self._username).get_top_albums(
            self._pylast.PERIOD_1MONTH, limit
        )
        return [
            Album(
                artist=album.item.get_artist().get_name(),
                title=album.item.get_title(),
                _raw=album.item,
            )
            for album in albums
        ]

    def get_album_image_url(self, album):
        if album._raw is None:
            return album.image_url
        return album._raw.get_cover_image(self._pylast.SIZE_EXTRA_LARGE)

    def close(self):
        pass


class ListenBrainzProvider:
    def __init__(self, username, token=None, session=None):
        if not username:
            raise ValueError(
                "LISTENBRAINZ_USERNAME is required when using the listenbrainz provider"
            )

        self._username = username
        self._encoded_username = quote(username, safe="")
        self._owns_session = session is None
        self._session = session if session is not None else requests.Session()
        self._session.headers["User-Agent"] = "lastmon"
        if token:
            self._session.headers["Authorization"] = f"Token {token}"

    def get_now_playing(self):
        url = f"{LISTENBRAINZ_API_BASE}/1/user/{self._encoded_username}/playing-now"
        resp = self._session.get(url, timeout=HTTP_TIMEOUT_SECONDS)
        if resp.status_code == 204:
            return None
        resp.raise_for_status()

        payload = resp.json().get("payload") or {}
        listens = payload.get("listens") or []
        if not listens:
            return None

        metadata = listens[0].get("track_metadata") or {}
        artist = metadata.get("artist_name")
        title = metadata.get("track_name")
        if not artist or not title:
            return None

        mapping = metadata.get("mbid_mapping") or {}
        image_url = _caa_image_url(
            mapping.get("caa_release_mbid"),
            mapping.get("caa_id"),
            500,
        )
        return Track(artist=artist, title=title, image_url=image_url)

    def get_track_image_url(self, track):
        return track.image_url

    def get_top_albums(self, limit=9):
        url = f"{LISTENBRAINZ_API_BASE}/1/stats/user/{self._encoded_username}/releases"
        for stats_range in LISTENBRAINZ_STATS_RANGES:
            resp = self._session.get(
                url,
                params={"range": stats_range, "count": limit},
                timeout=HTTP_TIMEOUT_SECONDS,
            )
            if resp.status_code == 204:
                continue
            resp.raise_for_status()

            payload = resp.json().get("payload") or {}
            releases = payload.get("releases") or []
            if not releases:
                continue

            albums = []
            for release in releases[:limit]:
                artist = release.get("artist_name")
                title = release.get("release_name")
                if not artist or not title:
                    continue
                image_url = _caa_image_url(
                    release.get("caa_release_mbid"),
                    release.get("caa_id"),
                    250,
                )
                albums.append(Album(artist=artist, title=title, image_url=image_url))
            if albums:
                return albums
        return []

    def get_album_image_url(self, album):
        return album.image_url

    def close(self):
        if self._owns_session:
            self._session.close()


def create_provider(
    provider_name,
    *,
    lastfm_username=None,
    lastfm_api_key=None,
    listenbrainz_username=None,
    listenbrainz_token=None,
):
    normalized = (provider_name or "lastfm").strip().lower()
    if normalized in ("lastfm", "last.fm"):
        return LastFMProvider(username=lastfm_username, api_key=lastfm_api_key)
    if normalized == "listenbrainz":
        return ListenBrainzProvider(
            username=listenbrainz_username,
            token=listenbrainz_token,
        )
    raise ValueError(
        f"Unsupported PROVIDER '{provider_name}'. Expected 'lastfm' or 'listenbrainz'."
    )
