from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import quote

import requests

HTTP_TIMEOUT_SECONDS = 10
USER_AGENT = "lastmon/1.0 (https://github.com/0sean/lastmon)"
LISTENBRAINZ_API_BASE = "https://api.listenbrainz.org"
MUSICBRAINZ_API_BASE = "https://musicbrainz.org/ws/2"
CAA_BASE = "https://coverartarchive.org"
LISTENBRAINZ_STATS_RANGES = ("this_month", "month", "all_time")
MAX_CAA_CANDIDATES = 6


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
        return f"{CAA_BASE}/release/{quote(str(caa_release_mbid), safe='')}/{caa_id}-{size}.jpg"
    return None


def _caa_front_url(entity, mbid, size):
    if mbid:
        return f"{CAA_BASE}/{entity}/{quote(str(mbid), safe='')}/front-{size}"
    return None


def _mb_quote(value):
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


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
        self._session.headers["User-Agent"] = USER_AGENT
        self._lb_headers = {"Authorization": f"Token {token}"} if token else {}
        self._lookup_auth_failed = False

    def _lb_get(self, path, params=None):
        return self._session.get(
            f"{LISTENBRAINZ_API_BASE}{path}",
            params=params,
            headers=self._lb_headers,
            timeout=HTTP_TIMEOUT_SECONDS,
        )

    def _resolve_caa_candidates(self, candidates, size):
        seen = set()
        checked = 0
        for entity, mbid in candidates:
            if not mbid:
                continue
            key = (entity, mbid)
            if key in seen:
                continue
            seen.add(key)
            if checked >= MAX_CAA_CANDIDATES:
                break
            checked += 1

            url = _caa_front_url(entity, mbid, size)
            try:
                resp = self._session.head(
                    url,
                    allow_redirects=False,
                    timeout=HTTP_TIMEOUT_SECONDS,
                )
            except requests.RequestException:
                continue
            if resp.status_code in (200, 302, 303, 307, 308):
                return url
        return None

    def _lookup_listenbrainz_artwork(self, artist, title, release_name, size):
        if self._lookup_auth_failed:
            return None

        param_variants = []
        base_params = {
            "artist_name": artist,
            "recording_name": title,
            "metadata": "true",
            "inc": "release",
        }
        if release_name:
            param_variants.append({**base_params, "release_name": release_name})
        param_variants.append(base_params)

        for params in param_variants:
            try:
                resp = self._lb_get("/1/metadata/lookup/", params=params)
            except requests.RequestException:
                return None

            if resp.status_code in (401, 403):
                self._lookup_auth_failed = True
                return None
            if resp.status_code != 200:
                continue

            data = resp.json() or {}
            if not data:
                continue

            release_meta = (data.get("metadata") or {}).get("release") or {}
            image_url = _caa_image_url(
                data.get("caa_release_mbid") or release_meta.get("caa_release_mbid"),
                data.get("caa_id") if data.get("caa_id") is not None else release_meta.get("caa_id"),
                size,
            )
            if image_url:
                return image_url

            candidates = [
                ("release", data.get("release_mbid")),
                ("release", release_meta.get("mbid")),
                ("release-group", data.get("release_group_mbid")),
                ("release-group", release_meta.get("release_group_mbid")),
            ]
            image_url = self._resolve_caa_candidates(candidates, size)
            if image_url:
                return image_url

        return None

    def _lookup_musicbrainz_artwork(self, artist, title, release_name, size):
        candidates = []

        if release_name:
            try:
                resp = self._session.get(
                    f"{MUSICBRAINZ_API_BASE}/release/",
                    params={
                        "query": f"release:{_mb_quote(release_name)} AND artist:{_mb_quote(artist)}",
                        "fmt": "json",
                        "limit": 5,
                    },
                    timeout=HTTP_TIMEOUT_SECONDS,
                )
                if resp.status_code == 200:
                    for release in (resp.json() or {}).get("releases") or []:
                        candidates.append(("release", release.get("id")))
                        rg = release.get("release-group") or {}
                        candidates.append(("release-group", rg.get("id")))
            except requests.RequestException:
                pass

            image_url = self._resolve_caa_candidates(candidates, size)
            if image_url:
                return image_url

        rec_candidates = []
        try:
            resp = self._session.get(
                f"{MUSICBRAINZ_API_BASE}/recording/",
                params={
                    "query": f"recording:{_mb_quote(title)} AND artist:{_mb_quote(artist)}",
                    "fmt": "json",
                    "limit": 5,
                },
                timeout=HTTP_TIMEOUT_SECONDS,
            )
            if resp.status_code == 200:
                for recording in (resp.json() or {}).get("recordings") or []:
                    for release in recording.get("releases") or []:
                        rec_candidates.append(("release", release.get("id")))
                        rg = release.get("release-group") or {}
                        rec_candidates.append(("release-group", rg.get("id")))
        except requests.RequestException:
            return None

        return self._resolve_caa_candidates(rec_candidates, size)

    def get_now_playing(self):
        resp = self._lb_get(f"/1/user/{self._encoded_username}/playing-now")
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
        additional_info = metadata.get("additional_info") or {}
        image_url = _caa_image_url(
            mapping.get("caa_release_mbid"),
            mapping.get("caa_id"),
            500,
        )
        return Track(
            artist=artist,
            title=title,
            image_url=image_url,
            _raw={
                "release_name": metadata.get("release_name"),
                "mbid_mapping": mapping,
                "additional_info": additional_info,
            },
        )

    def get_track_image_url(self, track):
        if track.image_url:
            return track.image_url

        raw = track._raw or {}
        mapping = raw.get("mbid_mapping") or {}
        additional_info = raw.get("additional_info") or {}
        release_name = raw.get("release_name")

        direct_candidates = [
            ("release", mapping.get("release_mbid")),
            ("release", additional_info.get("release_mbid")),
            ("release-group", mapping.get("release_group_mbid")),
            ("release-group", additional_info.get("release_group_mbid")),
        ]
        image_url = self._resolve_caa_candidates(direct_candidates, 500)
        if image_url:
            return image_url

        image_url = self._lookup_listenbrainz_artwork(
            track.artist, track.title, release_name, 500
        )
        if image_url:
            return image_url

        return self._lookup_musicbrainz_artwork(
            track.artist, track.title, release_name, 500
        )

    def get_top_albums(self, limit=9):
        path = f"/1/stats/user/{self._encoded_username}/releases"
        for stats_range in LISTENBRAINZ_STATS_RANGES:
            resp = self._lb_get(
                path,
                params={"range": stats_range, "count": limit},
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
                albums.append(
                    Album(
                        artist=artist,
                        title=title,
                        image_url=image_url,
                        _raw={
                            "release_mbid": release.get("release_mbid"),
                            "release_group_mbid": release.get("release_group_mbid"),
                        },
                    )
                )
            if albums:
                return albums
        return []

    def get_album_image_url(self, album):
        if album.image_url:
            return album.image_url

        raw = album._raw or {}
        candidates = [
            ("release", raw.get("release_mbid")),
            ("release-group", raw.get("release_group_mbid")),
        ]
        return self._resolve_caa_candidates(candidates, 250)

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
