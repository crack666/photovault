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


@pytest.mark.parametrize("mit_pool", [False, True])
def test_ton_laenger_als_bild_kostet_nicht_das_video(tmp_path, mit_pool):
    """Die letzte Stelle liegt hinter dem letzten Bild: Gesichter und Beschreibung fielen aus."""
    from concurrent.futures import ThreadPoolExecutor

    from ingest.face_pass import load_video_frames

    clip = tmp_path / "ton.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc=duration=4:size=160x120:rate=10",
                    "-f", "lavfi", "-i", "sine=duration=6", str(clip)], check=True)
    assert probe(str(clip))["duration"] > 5
    with ThreadPoolExecutor(2) as pool:
        frames = load_video_frames(str(clip), ffmpeg_pool=pool if mit_pool else None)
    assert [ss for ss, _ in frames] == pytest.approx([0.6, 3.0], abs=0.05)
    assert len(sample_jpegs(str(clip))) == 2


def _haengt(monkeypatch, wie_oft: int) -> list:
    """ffmpeg/ffprobe laufen so oft in die Zeitgrenze, danach echt."""
    echt, aufrufe = subprocess.run, []

    def run(cmd, **kw):
        aufrufe.append(cmd[0])
        if len(aufrufe) <= wie_oft:
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        return echt(cmd, **kw)

    monkeypatch.setattr("ingest.video.subprocess.run", run)
    return aufrufe


def test_wartender_mount_kostet_das_video_nicht(tmp_path, monkeypatch):
    """`cifs` wartet auf die NAS, statt zu scheitern: ein Abbruch heisst nicht kaputt."""
    clip = str(_clip(tmp_path / "a.mp4"))
    _haengt(monkeypatch, 1)
    assert probe(clip)["duration"]
    _haengt(monkeypatch, 1)
    assert frame_image(clip).size[0] > 0


def test_zu_langsames_video_wird_nur_einmal_wiederholt(tmp_path, monkeypatch):
    clip = str(_clip(tmp_path / "a.mp4"))
    aufrufe = _haengt(monkeypatch, 99)
    with pytest.raises(RuntimeError, match="ffmpeg frame failed"):
        frame_image(clip)
    assert len(aufrufe) == 2


def test_abbruch_und_freigabe_weg_ist_ein_aussetzer(tmp_path, monkeypatch):
    """Muss als Aussetzer beim Aufrufer ankommen, sonst laeuft `retry_io` nie an."""
    import errno

    clip = str(_clip(tmp_path / "a.mp4"))
    _haengt(monkeypatch, 99)
    monkeypatch.setattr("ingest.video._io_error",
                        lambda *a: OSError(errno.EHOSTDOWN, "Host is down"))
    for aufruf in (probe, frame_image):
        with pytest.raises(OSError, match="Host is down"):
            aufruf(clip)


@pytest.mark.parametrize("grund, code", [(None, 404), ("nicht gemountet", 503)])
def test_vorschau_eines_fehlenden_videos(tmp_path, monkeypatch, grund, code):
    from api.archive import media_http_error
    from api.thumbs import make_thumb

    monkeypatch.setattr("api.archive.why_unavailable", lambda path=None: grund)
    pfad = str(tmp_path / "weg.mp4")
    with pytest.raises(OSError) as e:
        make_thumb(pfad, size=160)
    assert media_http_error(e.value, pfad).status_code == code
