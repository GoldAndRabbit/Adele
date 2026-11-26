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

    Top rows and the rows just above the caption strip are sampled at several times.
    A bar is black in every sample; a single dark scene is not, so one dark frame passes."""
    import subprocess
    bands = {'top': 'crop=3840:12:0:0', 'bottom': 'crop=3840:12:0:1990'}
    for name, crop in bands.items():
        peaks = []
        for k in range(samples):
            t = duration * (k + .5) / samples
            raw = subprocess.run(['/opt/homebrew/bin/ffmpeg', '-v', 'error', '-ss', f'{t:.2f}', '-i', str(path), '-frames:v', '1',
                                  '-vf', f'{crop},format=gray', '-f', 'rawvideo', '-'], capture_output=True, check=True).stdout
            peaks.append(max(raw) if raw else 255)
        if max(peaks) <= limit:
            raise ValueError(f'4K 成品{ {"top": "顶部", "bottom": "底部"}[name] }存在黑边（{samples} 个抽样点均为纯黑），保留待修复文件，不交付')
