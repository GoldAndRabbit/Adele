"""Basic media specification checks shared by final delivery."""
import json
import subprocess

def check_hires(path):
    """成品音轨必须是 FLAC 48kHz/24bit，否则 B 站不显示 Hi-Res无损。"""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                          "stream=codec_name,sample_rate,bits_per_raw_sample", "-of", "json", str(path)],
                         check=True, capture_output=True, text=True).stdout
    st = json.loads(out)["streams"][0]
    ok = st.get("codec_name") == "flac" and st.get("sample_rate") == "48000" and st.get("bits_per_raw_sample") == "24"
    if not ok:
        raise ValueError(f"音轨不是 FLAC 48kHz/24bit（{st}），B 站不会显示 Hi-Res无损")
    print("音轨检查: FLAC 48kHz/24bit ✓（Hi-Res无损）")


def check_no_letterbox(path, duration, *, samples=6, limit=24):
    """Reject a 4K landscape product whose picture area still carries black bars.

    Top rows and the rows just above the caption strip are sampled at several times in RGB24
    so dark colored backgrounds (e.g. deep burgundy walls) are not confused with pure-black bars.
    A bar is black in every sample; a single dark scene is not, so one dark frame passes."""
    import subprocess
    bands = {'top': 'crop=3840:12:0:0', 'bottom': 'crop=3840:12:0:1990'}
    for name, crop in bands.items():
        peaks = []
        for k in range(samples):
            t = duration * (k + .5) / samples
            raw = subprocess.run(['/opt/homebrew/bin/ffmpeg', '-v', 'error', '-ss', f'{t:.2f}', '-i', str(path), '-frames:v', '1',
                                  '-vf', f'{crop},format=rgb24', '-f', 'rawvideo', '-'], capture_output=True, check=True).stdout
            peaks.append(max(raw) if raw else 255)
        if max(peaks) <= limit:
            raise ValueError(f'4K 成品{ {"top": "顶部", "bottom": "底部"}[name] }存在黑边（{samples} 个抽样点均为纯黑），保留待修复文件，不交付')


def _still_ratio(path, start, seconds, *, fps=None):
    """窗口内相邻帧几乎相同（平均亮度差 < STILL_DIFF）的比例。fps=None 按文件自己的帧率逐帧比较。"""
    import numpy as np
    chain = ('fps=%s,' % fps if fps else '') + 'scale=128:72,format=gray'
    raw = subprocess.run(['/opt/homebrew/bin/ffmpeg', '-v', 'error', '-ss', f'{start:.2f}', '-i', str(path), '-t', str(seconds),
                          '-an', '-vf', chain, '-fps_mode', 'passthrough', '-f', 'rawvideo', '-'],
                         capture_output=True, check=True).stdout
    frames = np.frombuffer(raw, np.uint8).reshape(-1, 72, 128).astype(np.float32)
    if len(frames) < 8:
        return None
    return float((np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2)) < STILL_DIFF).mean())


STILL_DIFF = 0.12      # 相邻帧平均亮度差小于这个值算「没变」
FROZEN_PRODUCT = 0.9   # 窗口里成品这么多帧没变
MOVING_SOURCE = 0.25   # 而原片同一时间不超过这么多帧没变，才算成品把在动的画面卡住了


def check_no_freeze(product, source, start, duration, *, window=3.0, step=12.0):
    """Reject a product whose picture stops moving while the original keeps moving.

    The Apple interpolator once stopped updating after 93 s of a 180 s song and every following frame repeated
    the last good one; decoding, the scene map and the audio were all fine, so only the pictures differ.
    Short windows are compared at several points across the song. A window is frozen when almost every product
    frame equals the previous one while the original, at the same time, does not. Two frozen windows in a row
    fail, so a single still shot or fade (the original is still too) never does.
    """
    flagged, previous = [], False
    t = 1.0
    while t + window <= duration:
        out = _still_ratio(product, t, window, fps=60)
        if out is not None and out >= FROZEN_PRODUCT:
            src = _still_ratio(source, start + t, window)
            frozen = src is not None and src <= MOVING_SOURCE
        else:
            frozen = False
        if frozen and previous:
            flagged.append(t)
        previous = frozen
        t += step
    if flagged:
        raise ValueError(f'4K 成品画面卡住（约 {flagged[0] - step:.0f} 秒起连续多处画面不变而原片在动），保留待修复文件，不交付')

