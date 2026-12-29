"""ffmpeg-Poster und Probe — ohne NAS, mit einem synthetischen Clip."""
import subprocess
from pathlib import Path

import pytest

from ingest.video import have_ffmpeg, poster_image, probe, sample_images, sample_jpegs, frame_image

pytestmark = pytest.mark.skipif(not have_ffmpeg(), reason="ffmpeg fehlt")


def _clip(path: Path, seconds: float = 1.2) -> Path:
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi",
            "-i", f"testsrc=duration={seconds}:size=320x240:rate=10",
            "-pix_fmt", "yuv420p",
            str(path),
        ],
        check=True,
    )
    return path


def test_probe_reads_duration(tmp_path):
    clip = _clip(tmp_path / "a.mp4")
    info = probe(str(clip))
    assert info.get("duration") == pytest.approx(1.2, abs=0.35)
    assert info.get("codec")


def test_poster_is_an_image(tmp_path):
    clip = _clip(tmp_path / "b.mp4")
    img = poster_image(str(clip))
    assert img.size[0] > 0 and img.size[1] > 0


def test_short_clip_yields_one_caption_jpeg(tmp_path):
    clip = _clip(tmp_path / "short.mp4", seconds=1.2)
    frames = sample_jpegs(str(clip))
    assert len(frames) == 1
    assert frames[0][:2] == b"\xff\xd8"


def test_longer_clip_yields_three_caption_jpegs(tmp_path):
    clip = _clip(tmp_path / "long.mp4", seconds=4.0)
    frames = sample_jpegs(str(clip))
    assert len(frames) == 3
    assert all(f[:2] == b"\xff\xd8" for f in frames)


def test_frame_image_is_a_pil_at_the_asked_offset(tmp_path):
    clip = _clip(tmp_path / "f.mp4", seconds=4.0)
    img = frame_image(str(clip), 1.2)
    assert img.size[0] > 0 and img.size[1] > 0


def test_sample_images_carry_their_offset(tmp_path):
    clip = _clip(tmp_path / "s.mp4", seconds=4.0)
    frames = sample_images(str(clip))
    assert len(frames) == 3
    offsets = [ss for ss, _img in frames]
    assert offsets == sorted(offsets)
    assert len(set(offsets)) == 3


# --- Datei weg oder Netz weg ist kein kaputtes Video ---------------------------


def _ffmpeg_scheitert(monkeypatch, stderr: str) -> list:
    """Jeder Aufruf von ffmpeg/ffprobe endet mit einem Fehler."""
    aufrufe = []

    def run(cmd, **kw):
        aufrufe.append(cmd[0])
        text = kw.get("text")
        return subprocess.CompletedProcess(cmd, 1, "" if text else b"",
                                           stderr if text else stderr.encode())

    monkeypatch.setattr("ingest.video.subprocess.run", run)
    return aufrufe


def test_fehlende_datei_ist_filenotfound(tmp_path):
    with pytest.raises(FileNotFoundError):
        poster_image(str(tmp_path / "weg.mp4"))


def test_kaputte_datei_bleibt_ein_ffmpeg_fehler(tmp_path):
    kaputt = tmp_path / "kaputt.mp4"
    kaputt.write_bytes(b"kein Video")
    with pytest.raises(RuntimeError, match="ffmpeg frame exit"):
        frame_image(str(kaputt))


def test_aussetzer_der_freigabe_wird_wiederholt(tmp_path, monkeypatch):
    """Vorher galt das Video als unlesbar und stand ohne Bildvektor im Index."""
    from ingest import pipeline
    from ingest.netfs import retry_io

    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"x")
    aufrufe = _ffmpeg_scheitert(monkeypatch, f"{clip}: Host is down")
    rec = pipeline.PhotoRecord(photo_id="x", file_path=str(clip))
    with pytest.raises(OSError, match="Host is down"):
        retry_io(lambda: pipeline._load_video(str(clip), rec), attempts=3, sleep=lambda s: None)
    assert len(aufrufe) == 3


def test_ein_offset_ohne_netz_kostet_nicht_still_den_frame(tmp_path, monkeypatch):
    from ingest.video_clip import sample_frames

    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"x")
    _ffmpeg_scheitert(monkeypatch, "Connection reset by peer")
    with pytest.raises(ConnectionResetError):
        sample_frames(str(clip), 9.0)


@pytest.mark.parametrize("grund, code", [(None, 404), ("nicht gemountet", 503)])
def test_vorschau_eines_fehlenden_videos(tmp_path, monkeypatch, grund, code):
    from api.archive import media_http_error
    from api.thumbs import make_thumb

    monkeypatch.setattr("api.archive.why_unavailable", lambda path=None: grund)
    pfad = str(tmp_path / "weg.mp4")
    with pytest.raises(OSError) as e:
        make_thumb(pfad, size=160)
    assert media_http_error(e.value, pfad).status_code == code
