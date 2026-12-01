"""What needs the audio itself: waveform levels and cover art, both through the ffmpeg command
(Mixxx's own dependency, so it's there wherever Mixxx is). Without ffmpeg, both are skipped.
"""
import shutil
import subprocess
from array import array
from pathlib import Path

RATE = 12000  # Hz to filter at: enough for the 2.5 kHz high band, cheap
PER_SECOND = 150  # rekordbox's waveforms have 150 entries a second (half-frames)
# mono; three bands beside the full signal (lows, mids, highs); rectified, then averaged down to
# 150 a second, all inside ffmpeg so Python only reads the result
_BANDS = ("[0:a:0]aformat=channel_layouts=mono,aresample={rate},asplit=4[f][a][b][c];"
          "[a]lowpass=f=200[l];[b]highpass=f=200,lowpass=f=2500[m];[c]highpass=f=2500[h];"
          "[f][l][m][h]join=inputs=4:channel_layout=4.0:map=0.0-FL|1.0-FR|2.0-FC|3.0-BC,"
          "aeval=exprs=abs(val(0))|abs(val(1))|abs(val(2))|abs(val(3)):channel_layout=4.0,aresample={out}[o]")


def available() -> bool:
    return shutil.which("ffmpeg") is not None


def levels(path: str | Path, delay_ms: int = 0) -> list[tuple[float, float, float, float]] | None:
    """Mean level (0-1) of (full, low, mid, high) for each 1/150 s, or None if ffmpeg can't decode
    the file. delay_ms of silence is put first, to land on rekordbox's timeline."""
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-filter_complex",
           _BANDS.format(rate=RATE, out=PER_SECOND), "-map", "[o]", "-f", "f32le", "-"]
    try:
        raw = subprocess.run(cmd, capture_output=True, check=True, timeout=600).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    pcm = array("f")
    pcm.frombytes(raw[:len(raw) // 16 * 16])
    rows = [(0.0, 0.0, 0.0, 0.0)] * round(delay_ms * PER_SECOND / 1000)
    # the resampler's filter can ring a hair below zero
    return rows + [tuple(max(0.0, x) for x in pcm[i:i + 4]) for i in range(0, len(pcm), 4)] or None


def artwork(source: str | Path, small: Path, large: Path) -> bool:
    """rekordbox's two cover sizes (80x80 and 240x240 JPEG) from an image file, or from the cover
    embedded in an audio file. False if there is none."""
    small.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(source), "-filter_complex",
           "[0:v:0]split=2[a][b];[a]scale=80:80[s];[b]scale=240:240[m]",
           "-map", "[s]", "-frames:v", "1", str(small), "-map", "[m]", "-frames:v", "1", str(large)]
    try:
        subprocess.run(cmd, capture_output=True, check=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return False
    return small.is_file() and large.is_file()
