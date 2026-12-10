import os
from PIL import Image
import pychromecast
import RPi.GPIO as GPIO

PIN_SHUTDOWN = 16  # X - Shutdown
PIN_PLAY_PAUSE = 24  # Y - Play/pause
PIN_NEXT = 5  # A - Next
PIN_PREV = 6  # B - Previous

BOUNCE_TIME_MS = 500
POLL_INTERVAL_SECONDS = 0.05


def button_thread(disp, chromecast_enabled, chromecast_name, display_lock, stop_event):
    for pin in (PIN_SHUTDOWN, PIN_PLAY_PAUSE, PIN_NEXT, PIN_PREV):
        GPIO.setup(pin, GPIO.IN, pull_up_down=GPIO.PUD_UP)

    mc = None
    if chromecast_enabled:
        chromecasts, browser = pychromecast.get_listed_chromecasts(
            friendly_names=[chromecast_name]
        )
        try:
            if chromecasts:
                cast = chromecasts[0]
                cast.wait()
                mc = cast.media_controller
            else:
                print(f"Chromecast '{chromecast_name}' not found")
        finally:
            if browser is not None:
                browser.stop_discovery()

    def handle_shutdown(_channel=None):
        print("Shutdown button pressed")
        stop_event.set()
        img = Image.new("RGB", size=(320, 240), color=(0, 0, 0))
        with display_lock:
            disp.display(img)
        os.system("sudo shutdown now")

    def handle_play_pause(_channel=None):
        if mc is None:
            return
        print("Play/pause button pressed")
        try:
            if mc.status.player_is_playing:
                mc.pause()
            else:
                mc.play()
        except Exception as e:
            print(f"Error toggling play/pause: {e}")

    def handle_next(_channel=None):
        if mc is None:
            return
        print("Next button pressed")
        try:
            mc.queue_next()
        except Exception as e:
            print(f"Error skipping to next track: {e}")

    def handle_prev(_channel=None):
        if mc is None:
            return
        print("Previous button pressed")
        try:
            mc.queue_prev()
        except Exception as e:
            print(f"Error going to previous track: {e}")

    handlers = [(PIN_SHUTDOWN, handle_shutdown)]
    if mc is not None:
        handlers.extend([
            (PIN_PLAY_PAUSE, handle_play_pause),
            (PIN_NEXT, handle_next),
            (PIN_PREV, handle_prev),
        ])

    registered_pins = []
    use_interrupts = True
    try:
        for pin, handler in handlers:
            GPIO.add_event_detect(
                pin, GPIO.FALLING, callback=handler, bouncetime=BOUNCE_TIME_MS
            )
            registered_pins.append(pin)
    except RuntimeError as e:
        print(f"GPIO edge detection unavailable ({e}), falling back to low-CPU polling")
        for pin in registered_pins:
            GPIO.remove_event_detect(pin)
        registered_pins.clear()
        use_interrupts = False

    try:
        if use_interrupts:
            stop_event.wait()
        else:
            while not stop_event.is_set():
                pressed = False
                for pin, handler in handlers:
                    if not GPIO.input(pin):
                        handler()
                        pressed = True
                        break
                stop_event.wait(BOUNCE_TIME_MS / 1000.0 if pressed else POLL_INTERVAL_SECONDS)
    finally:
        for pin in registered_pins:
            GPIO.remove_event_detect(pin)
