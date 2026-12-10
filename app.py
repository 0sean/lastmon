import os
import threading

from dotenv import load_dotenv
import sentry_sdk
import ST7789

from button_thread import button_thread
from display_thread import display_thread
from providers import create_provider

load_dotenv()

provider_name = os.getenv("PROVIDER", "lastfm")
lastfm_username = os.getenv("LASTFM_USERNAME")
lastfm_api_key = os.getenv("LASTFM_API_KEY")
listenbrainz_username = os.getenv("LISTENBRAINZ_USERNAME")
listenbrainz_token = os.getenv("LISTENBRAINZ_TOKEN")
spotify_client_id = os.getenv("SPOTIFY_CLIENT_ID")
spotify_client_secret = os.getenv("SPOTIFY_CLIENT_SECRET")
chromecast_name = os.getenv("CHROMECAST_NAME")
chromecast_enabled = chromecast_name is not None
sentry_dsn = os.getenv("SENTRY_DSN")
sentry_enabled = sentry_dsn is not None

if sentry_enabled:
    sentry_sdk.init(
        dsn=sentry_dsn,
        traces_sample_rate=0.0,
        profiles_sample_rate=0.0,
    )

disp = ST7789.ST7789(
    width=320,
    height=240,
    rotation=0,
    port=0,
    cs=1,
    dc=9,
    backlight=13,
    spi_speed_hz=60 * 1000 * 1000,
)

disp.begin()

if __name__ == "__main__":
    provider = create_provider(
        provider_name,
        lastfm_username=lastfm_username,
        lastfm_api_key=lastfm_api_key,
        listenbrainz_username=listenbrainz_username,
        listenbrainz_token=listenbrainz_token,
    )

    print("Starting threads")
    display_lock = threading.Lock()
    stop_event = threading.Event()

    dt = threading.Thread(
        target=display_thread,
        args=(
            disp,
            provider,
            spotify_client_id,
            spotify_client_secret,
            sentry_enabled,
            display_lock,
            stop_event,
        ),
    )
    bt = threading.Thread(
        target=button_thread,
        args=(disp, chromecast_enabled, chromecast_name, display_lock, stop_event),
    )
    dt.start()
    bt.start()

    try:
        while dt.is_alive() and bt.is_alive():
            stop_event.wait(0.5)
    except KeyboardInterrupt:
        stop_event.set()
    finally:
        dt.join(timeout=5)
        bt.join(timeout=5)
