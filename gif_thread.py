from PIL import Image, ImageSequence

MIN_FRAME_DURATION = 0.05
DEFAULT_FRAME_DURATION = 0.1


def _prepare_frames(gif_image):
    frames = []
    for frame in ImageSequence.Iterator(gif_image):
        duration_ms = frame.info.get("duration", int(DEFAULT_FRAME_DURATION * 1000))
        duration = max(duration_ms / 1000.0, MIN_FRAME_DURATION)

        resized = frame.convert("RGB").resize((240, 240), Image.Resampling.BILINEAR)
        canvas = Image.new("RGB", size=(320, 240), color=(0, 0, 0))
        canvas.paste(resized, (40, 0))
        frames.append((canvas, duration))
    return frames


def gif_thread(gif_image, disp, display_lock, stop_event):
    try:
        frames = _prepare_frames(gif_image)
    finally:
        gif_image.close()

    if not frames:
        return

    index = 0
    num_frames = len(frames)
    while not stop_event.is_set():
        canvas, duration = frames[index]
        with display_lock:
            if stop_event.is_set():
                break
            disp.display(canvas)
        index = (index + 1) % num_frames
        stop_event.wait(duration)
