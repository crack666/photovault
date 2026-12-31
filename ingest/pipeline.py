"""Ingest Pipeline Orchestrierung."""
from __future__ import annotations

import logging
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ingest import HEIC
from ingest.gpu_tor import Pause as GpuPause
from ingest.gpu_tor import call_with_pause

from ingest.identity import content_hash, photo_uid_for, point_id_for, uid_of

logger = logging.getLogger(__name__)


@dataclass
class IngestConfig:
    source: str
    #: Weitere Wurzeln. `source` bleibt die erste -- so aendert sich fuer
    #: bestehende Aufrufer nichts.
    extra_sources: list[str] = field(default_factory=list)
    #: Verzeichnisse, die trotz passender Wurzel aussen vor bleiben.
    exclude: list[str] = field(default_factory=list)
    qdrant_url: str = "http://localhost:6333"
    collection: str = "photos"
    batch_size: int = 50
    face_threshold: float = 0.4
    # Mindest-Softmax-Wahrscheinlichkeit eines Szenen-Konzepts, kein roher Cosinus.
    clip_threshold: Optional[float] = None  # None: die Schwelle des Bildmodells
    #: None: `PHOTOVAULT_IMAGE_MODEL`, sonst der gelesene Raum (`image_space.ingest_key`).
    image_model: Optional[str] = None
    model_dir: str = "/models"
    resume: bool = True
    skip_caption: bool = False
    limit: Optional[int] = None
    include: Optional[str] = None
    progress_every: int = 10
    thumbs: bool = True
    #: Leser-Threads. >1 schaltet auf das Fliessband um (ingest/parallel.py).
    #: 6 war im Test der beste Wert -- darueber bremst die GIL-Konkurrenz
    #: den GPU-Thread mehr, als die zusaetzlichen Leser einbringen.
    workers: int = 6
    #: Wieviele Bilder CLIP in einem Durchlauf verarbeitet.
    gpu_batch: int = 16
    #: Gleichzeitige Caption-Anfragen *je Writer-Thread*.
    #: Der Standard 1 ist mit Absicht gewaehlt: `finish()` laeuft ohnehin in
    #: jedem der `write_workers` Threads (bei --workers 6 sind das 3), die
    #: Pipeline stellt Ollama also schon ohne Pool drei gleichzeitige Anfragen
    #: -- und mehr als etwa vier bringen nichts, weil Ollama sie serialisiert.
    #: Gemessen: 1 und 4 liefern 146,2 s bzw. 145,2 s fuer 48 Fotos.
    #: Siehe docs/performance.md.
    caption_workers: int = 1


class StageTimer:
    """Akkumuliert Wall-Clock pro Pipeline-Stufe."""

    ORDER = (
        "scan",
        "file_times",
        "decode",
        "exif",
        "folder",
        "face",
        "face_match",
        "clip",
        "thumb",
        "normalize",
        "caption",
        "text_embed",
        "write",
    )

    def __init__(self) -> None:
        self.totals: dict[str, float] = {}
        self.counts: dict[str, int] = {}

    @contextmanager
    def stage(self, name: str):
        t0 = time.perf_counter()
        try:
            yield
        finally:
            dt = time.perf_counter() - t0
            self.totals[name] = self.totals.get(name, 0.0) + dt
            self.counts[name] = self.counts.get(name, 0) + 1

    def report(self, n_photos: int) -> str:
        rows = [f"{'stage':<12} {'total_s':>9} {'ms/photo':>10} {'share':>7}"]
        grand = sum(self.totals.values()) or 1.0
        for name in self.ORDER:
            if name not in self.totals:
                continue
            total = self.totals[name]
            per = (total / n_photos * 1000) if n_photos else 0.0
            rows.append(f"{name:<12} {total:>9.2f} {per:>10.1f} {total / grand * 100:>6.1f}%")
        rows.append(f"{'SUM':<12} {grand:>9.2f} {(grand / n_photos * 1000) if n_photos else 0:>10.1f}")
        return "\n".join(rows)


@dataclass
class IngestProgress:
    total: int = 0
    processed: int = 0
    skipped: int = 0
    errors: int = 0
    phase: str = "idle"
    started_at: Optional[float] = None
    finished_at: Optional[float] = None

    @property
    def percent(self) -> float:
        return (self.processed / self.total) * 100 if self.total else 0.0

    def to_dict(self) -> dict:
        return {
            "total": self.total,
            "processed": self.processed,
            "skipped": self.skipped,
            "errors": self.errors,
            "phase": self.phase,
            "percent": round(self.percent, 1),
        }


#: Gerettet nur bei `date_source=accepted` (`_load_preserved`).
ACCEPTED_DATE_FIELDS = ("date", "taken_at", "date_source", "date_confidence")


@dataclass
class PhotoRecord:
    photo_id: str
    file_path: str
    date: Optional[str] = None
    date_source: Optional[str] = None
    date_confidence: float = 0.0
    date_hint: Optional[str] = None
    date_hint_source: Optional[str] = None
    taken_at: Optional[str] = None
    #: Papierkorb-Stempel. Steht in keiner Datei, nur im Index -- wird beim
    #: Re-Ingest aus dem bestehenden Punkt uebernommen, damit ein Lauf mit
    #: --no-resume Weggeworfenes nicht zurueckholt.
    trashed_at: Optional[str] = None
    #: Volle Aufnahmezeit aus EXIF, falls vorhanden.
    exif_datetime: Optional[str] = None
    gps: Optional[list[float]] = None
    exif: Optional[dict] = None
    folder_name: Optional[str] = None
    subfolder: Optional[str] = None
    folder_type: Optional[str] = None
    folder_people: list[str] = field(default_factory=list)
    sequence_in_folder: Optional[int] = None
    location: Optional[str] = None
    location_hint: Optional[str] = None
    location_key: Optional[str] = None
    location_lc: Optional[str] = None
    location_source: Optional[str] = None
    file_mtime: Optional[str] = None
    file_ctime: Optional[str] = None
    file_size: Optional[int] = None
    #: sha256 des Dateiinhalts. Schluessel fuer den Vorschaubild-Cache und
    #: Grundlage dafuer, eine von aussen verschobene Datei wiederzuerkennen.
    #: Wird *nach* dem Bildladen gebildet -- dann liegt die Datei im
    #: Seiten-Cache und kostet 0,9 statt 35,8 ms.
    content_sha256: Optional[str] = None
    face_count: int = 0
    face_embedding: Optional[list[float]] = None
    face_boxes: list[list[int]] = field(default_factory=list)
    faces: list[dict] = field(default_factory=list)
    scene_tags: list[str] = field(default_factory=list)
    clip_embedding: Optional[list[float]] = None
    #: Welches Bildmodell `clip_embedding` gerechnet hat (`scene_tagger.IMAGE_MODELS`).
    #: Der Schreiber legt den Vektor danach ab: `clip` in `photos`, sonst
    #: in die Beistell-Collection des Modells (#66).
    image_model: str = "clip"
    caption_de: Optional[str] = None
    caption_display: Optional[str] = None
    caption_source: Optional[str] = None
    caption_locked: bool = False
    #: Beides aus `ingest/caption_names.py`: der Satz nennt alte Namen, die
    #: Datei traegt noch den alten Satz.
    caption_stale: list[str] = field(default_factory=list)
    caption_file_due: bool = False
    text_embedding: Optional[list[float]] = None
    person_ids: list[str] = field(default_factory=list)
    person_names: list[str] = field(default_factory=list)
    person_suggestions: list[str] = field(default_factory=list)
    annotations: list[str] = field(default_factory=list)
    event_name: Optional[str] = None
    event_excluded: bool = False
    file_warning: Optional[str] = None
    ingested_at: Optional[str] = None
    #: photo (Voreinstellung, auch wenn das Feld im Index fehlt) oder video.
    kind: str = "photo"
    duration_s: Optional[float] = None
    #: Zeitpunkt des Frames, der das Video vertritt -- Vektor und Poster.
    #: Gewaehlt als Medoid der Caption-Frames, siehe `ingest/video_clip.py`.
    poster_ss: Optional[float] = None


class IngestPipeline:
    def __init__(self, config: IngestConfig):
        self.config = config
        self.progress = IngestProgress()
        self.timer = StageTimer()
        self.job = None
        self.parallel_clock = None
        #: Pfad -> eingefrorene Kennung, siehe `_resolve_uids`.
        self._uids: dict[str, str] = {}

    def run(self) -> IngestProgress:
        logger.info("Starting ingest pipeline")
        self.progress.started_at = time.time()
        t = self.timer
        from ingest import grounding
        from ingest.captioner import Captioner
        from ingest.exif_extractor import ExifExtractor
        from ingest.face_embedder import FaceEmbedder
        from ingest.face_matcher import FaceMatcher
        from ingest.folder_parser import FolderParser
        from ingest.normalizer import Normalizer
        from ingest.qdrant_writer import QdrantWriter
        from ingest.scanner import NASScanner
        from ingest.scene_tagger import SceneTagger
        from ingest.spaces import common_root
        from ingest.text_embedder import TextEmbedder

        sources = [self.config.source, *self.config.extra_sources]
        scanner = NASScanner(sources, exclude=self.config.exclude)
        self.progress.phase = "scan"
        with t.stage("scan"):
            files = scanner.scan()
        for backup in scanner.unfinished:
            # Ein frueherer Lauf starb mitten im EXIF-Schreiben. Vor dem
            # Einlesen heilen, sonst kaeme das halbe Bild in den Index.
            from ingest.exif_writer import recover

            try:
                recover(backup)
            except OSError as e:
                logger.warning("Kopie nicht zurueckspielbar: %s (%s)", backup, e)
        found = len(files)

        if self.config.include:
            needle = self.config.include.lower()
            files = [f for f in files if needle in f.lower()]
            logger.info("Include filter %r: %d of %d files", self.config.include, len(files), found)

        writer = QdrantWriter(
            self.config.qdrant_url, self.config.collection,
            space_root=common_root([str(s).rstrip("/") for s in sources]),
        )

        from ingest.jobs import JobTracker

        self.job = JobTracker(
            writer.client,
            kind="ingest-caption" if not self.config.skip_caption else "ingest",
            source=self.config.source,
            detail={"collection": self.config.collection},
        )

        if self.config.resume:
            before = len(files)
            files = self._drop_already_indexed(writer, files)
            self.progress.skipped += before - len(files)
            logger.info("Resume: %d already indexed, %d to process", before - len(files), len(files))
            # Und unter dem Rest die, die nur ausserhalb von PhotoVault
            # verschoben wurden. Ohne diesen Schritt entsteht daraus ein
            # zweites Foto, waehrend Name, Notizen und Gesichter am alten
            # Punkt haengen bleiben, dessen Datei es nicht mehr gibt.
            if files:
                files = self._recognize_moved(writer, files)

        if self.config.limit is not None:
            files = files[: self.config.limit]
            logger.info("Limit %d applied", self.config.limit)

        self.progress.total = len(files)
        logger.info("Processing %d photos (scanner found %d)", len(files), found)
        self.job.update(
            total=len(files), skipped=self.progress.skipped, phase="Modelle starten", force=True
        )
        if not files:
            self.progress.finished_at = time.time()
            self.progress.phase = "done"
            self.job.finish("done", phase="done")
            return self.progress

        # Qdrants upsert ersetzt das ganze Payload. Alles, was nicht aus der
        # Datei rekonstruierbar ist -- bestaetigte Personen, eigene Notizen und
        # teuer erzeugte Captions -- muss deshalb vorher gerettet werden.
        try:
            self._resolve_uids(writer, files)
            preserved = self._load_preserved(writer, files)
        except Exception as e:
            self.job.finish("error", phase=f"Index nicht lesbar: {e}"[:200])
            raise
        if preserved:
            logger.info("Preserving user data on %d existing photos", len(preserved))

        exif_ext = ExifExtractor()
        folder_parser = FolderParser(sources)
        face_emb = FaceEmbedder(self.config.model_dir)
        from ingest import image_space

        model_key = self.config.image_model or image_space.ingest_key(
            writer.client, self.config.collection)
        logger.info("Bildmodell: %s", model_key)
        scene = SceneTagger(self.config.model_dir, self.config.clip_threshold, model=model_key)
        from ingest.model_download import face_part, fetch_missing, scene_part

        fetch_missing([face_part(self.config.model_dir),
                       scene_part(self.config.model_dir, scene.spec)], self.job)
        self.job.update(phase="Modelle starten", force=True)
        from ingest.ollama_client import caption_model
        captioner = None if self.config.skip_caption or not caption_model() else Captioner()
        text_emb = TextEmbedder()
        # Lehnt das GPU-Tor Captions ab, wartet der Lauf, statt Fehler zu zaehlen.
        pause = GpuPause(self.job)
        if captioner is not None:
            self._warm_caption_model()
        normalizer = Normalizer()
        matcher = FaceMatcher(writer.client)

        loop_start = time.time()

        if self.config.workers > 1:
            self._run_parallel(
                files, preserved, loop_start,
                exif_ext=exif_ext, folder_parser=folder_parser, face_emb=face_emb,
                scene=scene, captioner=captioner, text_emb=text_emb,
                normalizer=normalizer, writer=writer, matcher=matcher,
            )
            self.progress.finished_at = time.time()
            self.progress.phase = "done"
            self.job.finish(
                "done" if not self.progress.errors else "done-with-errors",
                phase="done", processed=self.progress.processed, errors=self.progress.errors,
            )
            wall = self.progress.finished_at - loop_start
            logger.info(
                "Ingest complete: %d processed, %d errors, %.1f s wall, %.2f photos/s",
                self.progress.processed, self.progress.errors, wall,
                self.progress.processed / wall if wall else 0.0,
            )
            return self.progress

        seen = 0
        for i in range(0, len(files), self.config.batch_size):
            batch = files[i : i + self.config.batch_size]
            self.progress.phase = f"process ({i}/{len(files)})"
            pending: list[tuple[PhotoRecord, str]] = []
            for fp in batch:
                try:
                    photo_id = self._uid(fp)
                    record = PhotoRecord(photo_id=photo_id, file_path=fp)
                    prior = preserved.get(photo_id)
                    _apply_prior(record, prior)
                    with t.stage("file_times"):
                        _fill_file_times(record, Path(fp))

                    from ingest.media import kind_of

                    record.kind = kind_of(fp)
                    record.content_sha256 = content_hash(fp)

                    # Einmal oeffnen, alles daraus bedienen: EXIF, Gesichter,
                    # CLIP und Vorschaubild lasen bisher jeweils neu vom NAS.
                    raw_img = rgb = None
                    with t.stage("decode"):
                        if record.kind == "video":
                            raw_img, rgb, warn = _load_video(fp, record)
                        else:
                            raw_img, rgb, warn = _load_image(fp)
                    if warn:
                        record.file_warning = warn

                    with t.stage("exif"):
                        exif_data = exif_ext.extract(fp, image=raw_img)
                    record.date = exif_data.get("date")
                    record.date_source = exif_data.get("date_source")
                    record.date_confidence = exif_data.get("date_confidence", 0.0)
                    record.exif_datetime = exif_data.get("datetime")
                    record.gps = exif_data.get("gps")
                    record.exif = exif_data.get("raw")

                    with t.stage("folder"):
                        fd = folder_parser.parse(fp)
                    record.folder_name = fd.get("folder_name")
                    record.subfolder = fd.get("subfolder")
                    record.folder_type = fd.get("folder_type")
                    record.folder_people = fd.get("people") or []
                    record.sequence_in_folder = fd.get("sequence")
                    record.location_hint = fd.get("location_hint")
                    record.location_key = fd.get("location_key")
                    record.date_hint = fd.get("date_hint")
                    record.date_hint_source = fd.get("date_hint_source")

                    if record.kind != "video":
                        with t.stage("face"):
                            fr = _faces_of(face_emb, fp, image=rgb)
                        record.face_count = fr["count"]
                        record.face_embedding = fr["primary_embedding"]
                        record.face_boxes = fr["boxes"]
                        record.faces = fr.get("faces") or []
                        with t.stage("face_match"):
                            record.person_suggestions = [
                                s["id"] for s in matcher.suggest(record.face_embedding)
                            ]

                        with t.stage("clip"):
                            sr = scene.process(fp, image=rgb)
                        record.scene_tags = sr["tags"]
                        record.clip_embedding = sr["embedding"]
                        record.image_model = getattr(getattr(scene, "spec", None), "key", "clip")
                    elif getattr(record, "_frames", None):
                        # Video: die Caption-Frames einbetten, der Medoid
                        # vertritt das Video -- als Vektor und als Poster.
                        from ingest.video_clip import clip_video

                        with t.stage("clip"):
                            vc = clip_video(scene, record._frames)
                        record._frames = None
                        if vc["embedding"]:
                            record.clip_embedding = vc["embedding"]
                            record.image_model = getattr(getattr(scene, "spec", None), "key", "clip")
                            record.scene_tags = vc["tags"]
                            record.poster_ss = vc["poster_ss"]
                            rgb = vc["frame"]

                    if self.config.thumbs:
                        # Jetzt gleich, solange die Datei ohnehin gelesen wird --
                        # sonst zahlt die erste Suche 48 SMB-Reads auf einmal.
                        with t.stage("thumb"):
                            _make_thumb(fp, rgb, record.content_sha256)

                    with t.stage("normalize"):
                        normalizer.normalize(record)
                    _apply_accepted_date(record, prior)

                    ctx = record_context(record)
                    locked = bool(prior and prior.get("caption_locked"))
                    if locked:
                        # Von Hand geschrieben -- das Modell hat hier nichts zu suchen.
                        record.caption_de = prior.get("caption_de")
                        record.caption_source = prior.get("caption_source") or "manual"
                        record.caption_locked = True
                    elif captioner is not None and record.kind != "video":
                        from ingest.captioner import jpeg_b64

                        with t.stage("caption"):
                            structured = call_with_pause(
                                lambda: captioner.caption_structured(
                                    fp, ctx,
                                    image_b64=jpeg_b64(fp, image=rgb) if rgb is not None else None,
                                ),
                                pause,
                            )
                        if structured:
                            from ingest.captioner import merge_tags

                            record.caption_de = structured.get("caption_de")
                            record.caption_source = "llm"
                            record.caption_stale = []
                            record.scene_tags = merge_tags(
                                record.scene_tags, structured.get("scene_tags") or [])
                    elif prior:
                        record.caption_de = prior.get("caption_de")
                        record.caption_source = prior.get("caption_source")

                    gp = grounding.record_payload(record)
                    record.caption_display = grounding.caption_display(gp)
                    record.ingested_at = datetime.now(timezone.utc).isoformat()
                    # Einbetten erst am Batch-Ende: 20 Dokumente in einem
                    # Ollama-Request kosten 33 ms/Stueck statt 120 ms einzeln.
                    pending.append((record, grounding.grounded_document(gp)))
                except Exception as e:
                    logger.warning("Error processing %s: %s", fp, e)
                    self.progress.errors += 1
                    self.job.fail(fp, e)

                seen += 1
                if self.config.progress_every and seen % self.config.progress_every == 0:
                    elapsed = time.time() - loop_start
                    rate = seen / elapsed if elapsed else 0.0
                    eta = (len(files) - seen) / rate if rate else 0.0
                    logger.info(
                        "%d/%d (%.0f%%)  %.2f photos/s  %.1f s/photo  ETA %s  errors %d",
                        seen,
                        len(files),
                        seen / len(files) * 100,
                        rate,
                        1 / rate if rate else 0.0,
                        _fmt_dur(eta),
                        self.progress.errors,
                    )
                self.job.update(
                    processed=seen,
                    errors=self.progress.errors,
                    phase=f"{Path(fp).parent.name}",
                )

            self._flush_batch(pending, text_emb, writer, t)

        self.progress.finished_at = time.time()
        self.progress.phase = "done"
        self.job.finish(
            "done" if not self.progress.errors else "done-with-errors",
            phase="done",
            processed=self.progress.processed,
            errors=self.progress.errors,
        )
        wall = self.progress.finished_at - loop_start
        logger.info(
            "Ingest complete: %d processed, %d errors, %.1f s wall, %.2f photos/s",
            self.progress.processed,
            self.progress.errors,
            wall,
            self.progress.processed / wall if wall else 0.0,
        )
        return self.progress

    def _run_parallel(
        self, files, preserved, loop_start, *, exif_ext, folder_parser, face_emb,
        scene, captioner, text_emb, normalizer, writer, matcher,
    ) -> None:
        """Fließband statt Reihenfolge -- siehe ingest/parallel.py."""
        from ingest import grounding
        from ingest.captioner import grounded_text  # noqa: F401  (Kompatibilitaet)
        from ingest.parallel import StageClock, available_mb, fit_to_memory, run_parallel

        cfg, job = self.config, self.job
        assert job is not None
        clock = StageClock()
        self.parallel_clock = clock
        # Modelle vorab laden -- sonst tun es mehrere Threads gleichzeitig.
        face_emb._ensure_loaded()
        scene._ensure_loaded()

        # Erst danach messen: die Modelle selbst belegen rund 2 GB.
        free_mb = available_mb()
        io_workers, gpu_batch, image_queue = fit_to_memory(cfg.workers, cfg.gpu_batch, free_mb)
        write_workers = max(1, min(4, io_workers // 2))
        logger.info(
            "Parallel mode: %d readers, 1 GPU worker (batch %d), %d writers, "
            "%d Bilder in der Warteschlange, %s MB frei",
            io_workers, gpu_batch, write_workers, image_queue, free_mb,
        )

        def build_record(fp, _clock, _unused):
            from ingest.parallel import _Timed
            photo_id = self._uid(fp)
            record = PhotoRecord(photo_id=photo_id, file_path=fp)
            prior = preserved.get(photo_id)
            _apply_prior(record, prior)
            _fill_file_times(record, Path(fp))

            from ingest.media import kind_of

            record.kind = kind_of(fp)
            with _Timed(clock, "  io:decode"):
                from ingest.netfs import retry_io

                # Ein SMB-Aussetzer soll den Datensatz nicht kosten.
                if record.kind == "video":
                    raw_img, rgb, warn = retry_io(
                        lambda: _load_video(fp, record), what=fp)
                else:
                    raw_img, rgb, warn = retry_io(lambda: _load_image(fp), what=fp)
            if warn:
                record.file_warning = warn
            # Jetzt, nicht vorher: die Datei liegt nach dem Dekodieren im
            # Seiten-Cache, und der Hash kostet dann fast nichts.
            record.content_sha256 = content_hash(fp)
            if rgb is None:
                # Kein lesbares Bild -- aber Datum, Album und Pfad sind trotzdem
                # etwas wert. Das Foto faellt sonst still aus dem Index.
                logger.warning("Undecodable, indexing metadata only: %s", fp)
            with _Timed(clock, "  io:exif"):
                exif_data = exif_ext.extract(fp, image=raw_img)
            record.date = exif_data.get("date")
            record.date_source = exif_data.get("date_source")
            record.date_confidence = exif_data.get("date_confidence", 0.0)
            record.exif_datetime = exif_data.get("datetime")
            record.gps = exif_data.get("gps")
            record.exif = exif_data.get("raw")

            with _Timed(clock, "  io:folder"):
                fd = folder_parser.parse(fp)
            record.folder_name = fd.get("folder_name")
            record.subfolder = fd.get("subfolder")
            record.folder_type = fd.get("folder_type")
            record.folder_people = fd.get("people") or []
            record.sequence_in_folder = fd.get("sequence")
            record.location_hint = fd.get("location_hint")
            record.location_key = fd.get("location_key")
            record.date_hint = fd.get("date_hint")
            record.date_hint_source = fd.get("date_hint_source")

            record._bgr = None
            record._clip = None
            record._caption_b64 = None
            if rgb is not None:
                if record.kind != "video" and captioner is not None:
                    # Sonst liest der Caption-Schritt die Datei ein zweites Mal
                    # ueber SMB und dekodiert sie erneut.
                    from ingest.captioner import jpeg_b64

                    with _Timed(clock, "  io:caption_jpeg"):
                        record._caption_b64 = jpeg_b64(fp, image=rgb)
                # Bei Videos nicht jetzt: das Poster steht erst fest, wenn
                # die GPU den Medoid gewaehlt hat. Sonst laege das Bild bei
                # zehn Prozent im Cache, und der Medoid kaeme nie zum Zug.
                if cfg.thumbs and record.kind != "video":
                    with _Timed(clock, "  io:thumb"):
                        _make_thumb(fp, rgb, record.content_sha256)

                if record.kind != "video":
                    # Beides ist reine CPU-Arbeit und gehoert deshalb hierher, nicht
                    # in den GPU-Thread: die BGR-Kopie kostet bei 12 MP rund 36 MB,
                    # das CLIP-Preprocessing skaliert auf 224x224.
                    from ingest.face_embedder import to_bgr

                    with _Timed(clock, "  io:bgr"):
                        record._bgr = to_bgr(rgb)
                    with _Timed(clock, "  io:clip_pre"):
                        record._clip = scene.preprocess(rgb)
                elif getattr(record, "_frames", None):
                    # Video: jeden Caption-Frame vorverarbeiten. Die GPU
                    # bettet sie im Stapel ein und waehlt den Medoid.
                    with _Timed(clock, "  io:clip_pre"):
                        record._clip = [scene.preprocess(img) for _, img in record._frames]
            # Das grosse PIL-Bild wird ab hier nicht mehr gebraucht.
            record._prior = prior
            return record

        def gpu_step(batch):
            """Gesichter einzeln, CLIP als Stapel -- so ist die GPU am besten ausgelastet."""
            from ingest.parallel import _Timed

            for record in batch:
                if record._bgr is None:
                    continue
                with _Timed(clock, "  gpu:face"):
                    try:
                        fr = _faces_of(face_emb, record.file_path, bgr=record._bgr)
                    except _FacesFailed as e:
                        record._gpu_error = str(e)
                        self.job.fail(record.file_path, e)
                        continue
                record.face_count = fr["count"]
                record.face_embedding = fr["primary_embedding"]
                record.face_boxes = fr["boxes"]
                record.faces = fr.get("faces") or []
                with _Timed(clock, "  gpu:match"):
                    record.person_suggestions = [
                        s["id"] for s in matcher.suggest(record.face_embedding)
                    ]
            # Fotos tragen einen Tensor, Videos eine Liste (je Frame einer).
            # Alle in einen Stapel; hinterher gehoert jedes Ergebnis wieder
            # seinem Record -- und ein Video bekommt den Medoid seiner Frames.
            from ingest.video_clip import choose

            tensors, owner = [], []
            for r in batch:
                if r._clip is None:
                    continue
                if isinstance(r._clip, list):
                    for t_ in r._clip:
                        tensors.append(t_)
                        owner.append(r)
                else:
                    tensors.append(r._clip)
                    owner.append(r)
            with _Timed(clock, "  gpu:clip"):
                results = scene.encode_tensors(tensors)
            je_record: dict[int, list[dict]] = {}
            for r, sr in zip(owner, results):
                je_record.setdefault(id(r), []).append(sr)
            for record in batch:
                got = je_record.get(id(record))
                if got and isinstance(record._clip, list):
                    vc = choose(got, record._frames or [])
                    if vc["embedding"]:
                        record.clip_embedding = vc["embedding"]
                        record.image_model = getattr(getattr(scene, "spec", None), "key", "clip")
                        record.scene_tags = vc["tags"]
                        record.poster_ss = vc["poster_ss"]
                        # Jetzt steht das Poster fest.
                        if cfg.thumbs and vc["frame"] is not None:
                            _make_thumb(record.file_path, vc["frame"], record.content_sha256)
                elif got:
                    record.scene_tags = got[0]["tags"]
                    record.clip_embedding = got[0]["embedding"]
                    record.image_model = getattr(getattr(scene, "spec", None), "key", "clip")
                normalizer.normalize(record)
                _apply_accepted_date(record, getattr(record, "_prior", None))
                # Speicher sofort freigeben -- sonst haelt die Warteschlange
                # dutzende dekodierte Bilder gleichzeitig.
                record._bgr = None
                record._clip = None
                record._frames = None

        def caption_one(record):
            """Eine Caption holen und ins Record schreiben. Laeuft im Pool."""
            from ingest.captioner import merge_tags

            structured = captioner.caption_structured(
                record.file_path,
                record_context(record),
                image_b64=getattr(record, "_caption_b64", None),
            )
            record._caption_b64 = None
            if structured:
                record.caption_de = structured.get("caption_de")
                record.caption_source = "llm"
                record.caption_stale = []
                record.scene_tags = merge_tags(record.scene_tags,
                                               structured.get("scene_tags") or [])

        def finish(batch):
            from ingest.captioner import run_captions
            from ingest.parallel import _Timed

            todo = []
            for record in batch:
                prior = record._prior
                if prior and prior.get("caption_locked"):
                    # Von Hand geschrieben -- das Modell hat hier nichts zu suchen.
                    record.caption_de = prior.get("caption_de")
                    record.caption_source = prior.get("caption_source") or "manual"
                    record.caption_locked = True
                    record._caption_b64 = None
                elif captioner is not None and record.kind != "video":
                    todo.append(record)
                elif prior:
                    record.caption_de = prior.get("caption_de")
                    record.caption_source = prior.get("caption_source")

            if todo:
                with _Timed(clock, "  w:caption"):
                    run_captions(todo, caption_one, cfg.caption_workers,
                                 on_busy=GpuPause(self.job))

            docs = []
            for record in batch:
                gp = grounding.record_payload(record)
                record.caption_display = grounding.caption_display(gp)
                record.ingested_at = datetime.now(timezone.utc).isoformat()
                docs.append(grounding.grounded_document(gp))

            from ingest.parallel import _Timed

            indexed = [(i, d) for i, d in enumerate(docs) if d]
            if indexed:
                with _Timed(clock, "  w:embed"):
                    vectors = text_emb.embed_batch([d for _, d in indexed])
                for (i, _), vec in zip(indexed, vectors):
                    batch[i].text_embedding = vec
            for record in batch:
                with _Timed(clock, "  w:qdrant"):
                    writer.upsert(record)

        def on_progress(n, path):
            self.progress.processed = n
            if cfg.progress_every and n % cfg.progress_every == 0:
                elapsed = time.time() - loop_start
                rate = n / elapsed if elapsed else 0.0
                logger.info(
                    "%d/%d (%.0f%%)  %.2f photos/s  ETA %s  errors %d",
                    n, len(files), n / len(files) * 100, rate,
                    _fmt_dur((len(files) - n) / rate if rate else 0), self.progress.errors,
                )
            self.job.update(processed=n, errors=self.progress.errors,
                            phase=Path(path).parent.name if path else "")

        stats = run_parallel(
            files,
            io_workers=io_workers,
            write_workers=write_workers,
            gpu_batch=gpu_batch,
            image_queue=image_queue,
            build_record=build_record,
            gpu_step=gpu_step,
            finish=finish,
            on_progress=on_progress,
            clock=clock,
            on_error=job.fail,
        )
        self.progress.processed = stats.processed
        self.progress.errors = stats.errors

    #: Felder, die nicht aus der Datei rekonstruierbar sind und einen
    #: Re-Ingest ueberleben muessen.
    PRESERVE_FIELDS = (
        "caption_de",
        "caption_source",
        "caption_locked",
        "caption_stale",
        "caption_file_due",
        "annotations",
        "person_ids",
        "person_names",
        "event_name",
        "event_excluded",
        # Der Papierkorb-Stempel existiert nur im Index -- in der Datei steht
        # nichts davon. Ein Lauf mit --no-resume holte weggeworfene Fotos
        # dadurch stillschweigend zurueck.
        #
        # `space` steht hier bewusst NICHT: es wird aus dem Pfad gerechnet.
        # Weicht das Feld vom Pfad ab, ist das Feld falsch (ingest/spaces.py),
        # und ein verschobenes Foto bekaeme seinen alten Bereich zurueck.
        "trashed_at",
        # Ein von Hand gesetztes Datum (`date_source=accepted`). Ins EXIF passt
        # es nur bei JPEG; bei PNG, HEIC und Video lebt es allein im Index.
        *ACCEPTED_DATE_FIELDS,
    )

    def _flush_batch(self, pending, text_emb, writer, t) -> None:
        """Text-Vektoren des Batches in einem Rutsch holen, dann schreiben."""
        if not pending:
            return
        indexed = [(i, doc) for i, (_, doc) in enumerate(pending) if doc]
        if indexed:
            with t.stage("text_embed"):
                vectors = text_emb.embed_batch([doc for _, doc in indexed])
            for (i, _), vec in zip(indexed, vectors):
                pending[i][0].text_embedding = vec
        for record, _ in pending:
            try:
                with t.stage("write"):
                    writer.upsert(record)
                self.progress.processed += 1
            except Exception as e:
                logger.warning("Error writing %s: %s", record.file_path, e)
                self.progress.errors += 1
        pending.clear()

    def _load_preserved(self, writer, files: list[str]) -> dict[str, dict]:
        """photo_id -> {caption_de, annotations, person_ids, person_names}.

        Scheitert das Nachsehen, scheitert der Lauf. Bis 23.12.2026 ging er mit
        dem weiter, was er bis dahin hatte -- und der Upsert loeschte Namen,
        Notizen und Beschreibungen aller Fotos, die noch fehlten.
        """
        by_point = {point_id_for(self._uid(f)): self._uid(f) for f in files}
        out: dict[str, dict] = {}
        ids = list(by_point)
        for i in range(0, len(ids), 256):
            found = writer.client.retrieve(
                collection_name=self.config.collection,
                ids=ids[i : i + 256],
                with_payload=list(self.PRESERVE_FIELDS),
                with_vectors=False,
            )
            for point in found:
                payload = dict(point.payload or {})
                if payload.get("date_source") != "accepted":
                    # Abgeleitete Daten rechnet der Lauf neu.
                    for k in ACCEPTED_DATE_FIELDS:
                        payload.pop(k, None)
                kept = {k: payload.get(k) for k in self.PRESERVE_FIELDS if payload.get(k)}
                if kept:
                    out[by_point[str(point.id)]] = kept
        return out

    def _warm_caption_model(self) -> None:
        """Caption-Modell und Embedder einmal kontrolliert laden.

        Ueber LiteLLM: erst der Embedder, dann das grosse Modell. Dahinter laeuft
        auf crackdesk seit 23.12.2026 llama-server, und dessen Router verdraengt
        den Chat, wenn der Embedder danach kommt; umgekehrt passen beide
        (gemessen 22.12.2026, ai-stack `docs/LLAMA_SERVER_UMSTIEG.md`,
        "Modellwechsel und Entladen"). Bis dahin war die Reihenfolge wie unten.

        Mit Ollama direkt (`_warm_ollama`) gilt das Gegenteil: Ollama laedt
        neu, sobald das angeforderte `num_ctx` vom geladenen abweicht -- typisch 112 s, weil das Profil auf 128k steht. Passiert das
        erst mitten im Lauf unter mehreren gleichzeitigen Anfragen, warten alle
        Writer darauf, und der Scheduler wirft dabei das Embedding-Modell aus
        dem VRAM (bei 128k bleiben nur 2,6 GB frei). Beides einmal vorab und in
        definierter Reihenfolge: erst das grosse Modell, dann den Embedder
        zurueckholen.

        Nebeneffekt, der den Lauf ueberhaupt erst passen laesst: bei 8192 statt
        131072 werden 4,6 GB frei -- Platz fuer insightface und CLIP, die im
        selben Prozess auf derselben Karte liegen.
        """
        from ingest.gpu_tor import GpuBusy
        from ingest.ollama_client import (
            caption_model, embed_model, gpu_tor_metadata, litellm_headers,
            litellm_url, llm_mode, post_json,
        )

        CAPTION_MODEL, EMBED_MODEL = caption_model(), embed_model()
        if not CAPTION_MODEL:
            logger.info("Kein Caption-Modell gewaehlt -- nichts vorzuwaermen.")
            return
        if llm_mode() == "ollama":
            self._warm_ollama(CAPTION_MODEL, EMBED_MODEL)
            return

        pool = litellm_url()
        if EMBED_MODEL:
            try:
                post_json(
                    f"{pool}/v1/embeddings",
                    {"model": EMBED_MODEL, "input": "ok"},
                    timeout=300,
                    headers=litellm_headers(),
                )
            except Exception as e:
                logger.warning("Could not warm %s: %s", EMBED_MODEL, e)

        started = time.time()
        payload: dict[str, Any] = {
            "model": CAPTION_MODEL,
            "messages": [{"role": "user", "content": "ok"}],
            "max_tokens": 1,
            "stream": False,
        }
        # Wie bei den Captions selbst: ohne die Kennung sperrt die eigene
        # Reservierung am GPU-Tor das Aufwaermen.
        metadata = gpu_tor_metadata()
        if metadata:
            payload["metadata"] = metadata
        try:
            post_json(
                f"{pool}/v1/chat/completions",
                payload,
                timeout=900,
                headers=litellm_headers(),
            )
        except GpuBusy as busy:
            # Kein Aufwaermen bei belegter Karte; die erste Caption pausiert dann.
            logger.info("Kein Aufwaermen von %s, %s", CAPTION_MODEL, busy.reason)
            return
        except Exception as e:
            logger.warning("Could not warm %s: %s", CAPTION_MODEL, e)
            return
        logger.info("Warmed %s in %.0fs", CAPTION_MODEL, time.time() - started)

    def _warm_ollama(self, CAPTION_MODEL: str, EMBED_MODEL: str) -> None:
        """Dasselbe Aufwaermen mit Ollama direkt (``PHOTOVAULT_LLM=ollama``
        oder die Wahl "Ollama" im Setup-Wizard).

        Hier laesst sich die Kontextgroesse pro Anfrage setzen und das Modell
        anheften (`keep_alive: -1`); erst das grosse Modell, dann den Embedder
        zurueckholen (Grund: `_warm_caption_model`).
        """
        from ingest.captioner import caption_options
        from ingest.ollama_client import CAPTION_NUM_CTX, ollama_post

        started = time.time()
        options = dict(caption_options())
        options["num_predict"] = 1
        try:
            ollama_post("generate", {"model": CAPTION_MODEL, "prompt": "ok", "stream": False,
                                     "options": options, "keep_alive": -1}, timeout=900)
        except Exception as e:
            logger.warning("Could not warm %s: %s", CAPTION_MODEL, e)
            return
        logger.info(
            "Warmed %s via Ollama (%s) in %.0fs", CAPTION_MODEL,
            f"num_ctx={CAPTION_NUM_CTX}" if CAPTION_NUM_CTX else "Kontext laut Profil",
            time.time() - started,
        )
        if not EMBED_MODEL:
            return
        try:
            ollama_post("embed", {"model": EMBED_MODEL, "input": "ok", "keep_alive": -1}, timeout=300)
        except Exception as e:
            logger.warning("Could not re-pin %s: %s", EMBED_MODEL, e)

    def _drop_already_indexed(self, writer, files: list[str]) -> list[str]:
        """Fotos aussortieren, die schon als Punkt in der Collection liegen.

        Gefragt wird nach dem *Pfad*, nicht nur nach der daraus gerechneten
        Kennung: die ist seit `photo_uid` eingefroren und passt nach dem ersten
        Verschieben nicht mehr. Bis 23.12.2026 kam ein verschobenes Foto hier
        als neu durch und stand doppelt im Index, und eine neue Datei am frei
        gewordenen Pfad galt als bekannt und wurde nie eingelesen.
        """
        known: set[str] = set()
        try:
            for i in range(0, len(files), 256):
                chunk = files[i : i + 256]
                ids = {point_id_for(photo_uid_for(f)): f for f in chunk}
                for p in writer.client.retrieve(
                    collection_name=self.config.collection, ids=list(ids),
                    with_payload=["file_path", "file_warning"], with_vectors=False,
                ):
                    f, payload = ids[str(p.id)], p.payload or {}
                    if (payload.get("file_path") or f) == f and not _unread_heic(f, payload):
                        known.add(f)
                rest = [f for f in chunk if f not in known]
                at = _points_at(writer.client, self.config.collection, rest)
                known.update(f for f, payload in at.items() if not _unread_heic(f, payload))
        except Exception as e:
            logger.warning("Resume lookup failed, processing all: %s", e)
            return files
        return [f for f in files if f not in known]

    def _uid(self, path: str) -> str:
        """Die Kennung dieser Datei: die gespeicherte, sonst die aus dem Pfad."""
        return self._uids.get(path) or photo_uid_for(path)

    def _resolve_uids(self, writer, files: list[str]) -> None:
        """Vor dem Schreiben klaeren, welche Kennung jede Datei traegt.

        Nur die Ausnahmen landen in `_uids`; der Normalfall bleibt gerechnet.

        *Das Foto wurde verschoben:* sein Punkt nennt diesen Pfad, traegt aber
        die Kennung von frueher -- die gilt.

        *Ein anderes Foto lag frueher hier:* die gerechnete Kennung gehoert
        ihm. Ohne Ausweichen ersetzte der Upsert seinen Punkt samt Namen und
        Notizen, waehrend die Datei unversehrt am neuen Ort liegt.
        """
        coll = self.config.collection
        for i in range(0, len(files), 256):
            chunk = files[i : i + 256]
            at = _points_at(writer.client, coll, chunk)
            ids = {point_id_for(photo_uid_for(f)): f for f in chunk}
            for path, payload in at.items():
                self._uids[path] = uid_of(payload) or photo_uid_for(path)
            for p in writer.client.retrieve(
                collection_name=coll, ids=list(ids),
                with_payload=["file_path", "content_sha256", "file_sha256"],
                with_vectors=False,
            ):
                path, payload = ids[str(p.id)], p.payload or {}
                other = payload.get("file_path")
                if path in at or not other or other == path:
                    continue
                if not os.path.exists(other):
                    # Zurueckgewandert? Dann sagt es der Inhalt.
                    h = content_hash(path)
                    if h and h in (payload.get("file_sha256"), payload.get("content_sha256")):
                        continue
                self._uids[path] = self._free_uid(writer.client, coll, path)

    @staticmethod
    def _free_uid(client, collection: str, path: str) -> str:
        n = 2
        while True:
            uid = photo_uid_for(f"{path}\n{n}")
            if not client.retrieve(collection_name=collection, ids=[point_id_for(uid)],
                                   with_payload=False, with_vectors=False):
                return uid
            n += 1

    def _recognize_moved(self, writer, files: list[str]) -> list[str]:
        """Verschobene Dateien am Inhalt erkennen, statt sie neu aufzunehmen.

        Schlaegt der Schritt fehl, wird normal weiterindiziert: ein Foto
        doppelt im Index ist ein Aergernis, ein abgebrochener Lauf kostet
        Stunden.
        """
        from ingest.relocate import recognize_moved

        try:
            bleibt, erkannt = recognize_moved(
                writer.client, files, photos=self.config.collection,
                space_root=getattr(writer, "space_root", None),
            )
        except Exception as e:
            logger.warning("Wiedererkennung uebersprungen: %s", e)
            return files
        if erkannt:
            self.progress.skipped += len(erkannt)
            logger.info("%d Datei(en) als verschoben wiedererkannt, nicht neu aufgenommen",
                        len(erkannt))
        return bleibt


def _points_at(client, collection: str, paths: list[str]) -> dict[str, dict]:
    """{Pfad: Payload} der Punkte, die einen dieser Pfade nennen.

    Stehen zwei Punkte am selben Pfad (Doppel aus Laeufen vor dem 23.12.2026),
    gewinnt der mit der Arbeit des Menschen.
    """
    from qdrant_client.models import FieldCondition, Filter, MatchAny

    out: dict[str, dict] = {}
    if not paths:
        return out
    offset = None
    while True:
        batch, offset = client.scroll(
            collection_name=collection, limit=512, offset=offset,
            scroll_filter=Filter(must=[
                FieldCondition(key="file_path", match=MatchAny(any=list(paths)))]),
            with_payload=["file_path", "file_warning", "photo_uid", "photo_id", "person_names",
                          "annotations", "caption_locked", "event_name"],
            with_vectors=False,
        )
        for p in batch:
            payload = p.payload or {}
            path = payload.get("file_path")
            if path not in out or (_has_user_data(payload) and not _has_user_data(out[path])):
                out[path] = payload
        if offset is None:
            return out


def _unread_heic(path: str, payload: dict) -> bool:
    """Aufgenommen, als PhotoVault HEIC noch nicht lesen konnte (bis 31.12.2026)?

    Dann steht das Foto ohne Vorschaubild und Gesichter im Index und braucht
    einen zweiten Durchgang. Eine wirklich kaputte Datei wird so bei jedem Lauf
    noch einmal probiert, das kostet einen Lesezugriff.
    """
    return (HEIC and payload.get("file_warning") == "unreadable"
            and Path(path).suffix.lower() in (".heic", ".heif"))


def _has_user_data(payload: dict) -> bool:
    return any(payload.get(k) for k in
               ("person_names", "annotations", "caption_locked", "event_name"))


def _dry_run(sources: list[str], exclude: list[str]) -> None:
    """Zeigen, was aufgenommen wuerde -- je Verzeichnis und gesamt.

    Ein Archiv enthaelt selten nur Alben. Wer 40 000 Dateien indiziert, will
    vorher sehen, welche das sind, statt es hinterher am Suchergebnis zu
    merken.
    """
    from collections import Counter

    from ingest.scanner import NASScanner

    files = NASScanner(sources, exclude=exclude).scan()
    per_dir: Counter = Counter()
    roots = [str(s).rstrip("/") for s in sources]
    for f in files:
        root = max((r for r in roots if f.startswith(r + "/")), key=len, default=None)
        if root is None:
            per_dir["(ausserhalb)"] += 1
            continue
        rest = f[len(root) + 1:].split("/")
        per_dir[f"{Path(root).name}/{rest[0]}" if len(rest) > 1 else Path(root).name] += 1
    print()
    for name, n in per_dir.most_common(40):
        print(f"  {name[:56]:56s} {n:7d}")
    if len(per_dir) > 40:
        print(f"  ... und {len(per_dir) - 40} weitere Verzeichnisse")
    print(f"  {'GESAMT':56s} {len(files):7d}")
    print()
    print("Nichts geschrieben (--dry-run).")


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="PhotoVault Ingest")
    parser.add_argument(
        "--source", action="append", default=None,
        help="Verzeichnis, das aufgenommen wird. Mehrfach angebbar.",
    )
    parser.add_argument(
        "--exclude", action="append", default=[],
        help="Verzeichnis, das ausgelassen wird. Mehrfach angebbar.",
    )
    parser.add_argument(
        "--sources-file",
        help="Textdatei mit einem Verzeichnis je Zeile ('#' kommentiert aus, "
             "fuehrendes '-' schliesst aus). Alternative zu --source.",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Nur zeigen, was aufgenommen wuerde -- nichts schreiben.",
    )
    parser.add_argument("--qdrant-url", default=os.environ.get("QDRANT_URL", "http://localhost:6333"))
    parser.add_argument("--batch-size", type=int, default=50)
    parser.add_argument(
        "--model-dir",
        default=os.environ.get("MODEL_DIR", str(Path.home() / ".cache" / "photovault-models")),
    )
    parser.add_argument("--collection", default=os.environ.get("PHOTOVAULT_COLLECTION", "photos"))
    parser.add_argument(
        "--skip-caption",
        action="store_true",
        help="Kein Qwen-Vision; Metadaten+Face+CLIP werden trotzdem indexiert und text-embeddet",
    )
    parser.add_argument("--limit", type=int, default=None, help="Nur die ersten N Fotos")
    parser.add_argument("--include", default=None, help="Nur Pfade, die diesen Text enthalten")
    parser.add_argument(
        "--no-resume",
        action="store_true",
        help="Auch bereits indizierte Fotos erneut verarbeiten",
    )
    parser.add_argument("--progress-every", type=int, default=10)
    parser.add_argument(
        "--no-thumbs",
        action="store_true",
        help="Keine Vorschaubilder erzeugen (die erste Suche wird dann langsam)",
    )
    parser.add_argument(
        "--workers", type=int, default=6,
        help="Leser-Threads; 1 = altes sequenzielles Verhalten, 0 = CPU-Anzahl",
    )
    parser.add_argument("--gpu-batch", type=int, default=16, help="Bilder je CLIP-Durchlauf")
    parser.add_argument(
        "--caption-workers", type=int, default=1,
        help="Caption-Anfragen je Writer-Thread (die Writer parallelisieren bereits)",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    from ingest.ollama_client import apply_llm_env

    apply_llm_env()
    if not args.verbose:
        for noisy in ("httpx", "httpcore", "urllib3", "PIL"):
            logging.getLogger(noisy).setLevel(logging.WARNING)
    sources = list(args.source or [])
    exclude = list(args.exclude)
    if args.sources_file:
        from ingest.scanner import load_sources

        inc, exc = load_sources(args.sources_file)
        sources = inc + sources
        exclude = exc + exclude
    if not sources:
        parser.error("Weder --source noch --sources-file angegeben.")

    if args.dry_run:
        _dry_run(sources, exclude)
        return

    config = IngestConfig(
        source=sources[0],
        extra_sources=sources[1:],
        exclude=exclude,
        qdrant_url=args.qdrant_url,
        batch_size=args.batch_size,
        model_dir=args.model_dir,
        skip_caption=args.skip_caption,
        collection=args.collection,
        limit=args.limit,
        include=args.include,
        resume=not args.no_resume,
        progress_every=args.progress_every,
        thumbs=not args.no_thumbs,
        workers=(os.cpu_count() or 4) if args.workers == 0 else args.workers,
        gpu_batch=args.gpu_batch,
        caption_workers=args.caption_workers,
    )
    pipeline = IngestPipeline(config)
    progress = pipeline.run()
    print(f"\nDone: {progress.to_dict()}")
    if progress.processed:
        wall = (progress.finished_at or 0) - (progress.started_at or 0)
        print(f"\nWall: {wall:.1f}s   {progress.processed / wall:.2f} photos/s\n")
        if pipeline.parallel_clock is not None:
            totals = pipeline.parallel_clock.totals()
            print(f"{'stage':<16}{'total_s':>9}{'ms/photo':>10}   (laufen gleichzeitig)")
            for name, secs in sorted(totals.items(), key=lambda kv: -kv[1]):
                print(f"{name:<16}{secs:>9.1f}{secs / progress.processed * 1000:>10.1f}")
        else:
            print(pipeline.timer.report(progress.processed))


def _load_image(file_path: str):
    """(Original, RGB-Fassung, Warnung). Das Original traegt die EXIF-Daten, die beim
    Konvertieren verloren gehen; die RGB-Fassung brauchen die Modelle."""
    from ingest.netfs import is_transient

    try:
        from PIL import Image, ImageFile, ImageOps

        ImageFile.LOAD_TRUNCATED_IMAGES = True
        raw = Image.open(file_path)
        warn = None
        try:
            raw.load()
        except OSError as e:
            if is_transient(e):
                raise
            logger.warning("truncated image during ingest: %s (%s)", file_path, e)
            warn = "truncated"
            if getattr(raw, "im", None) is None:
                return None, None, "unreadable"
        # Aufrecht, bevor ein Modell das Bild sieht. `api/thumbs.py` dreht vor
        # dem Zuschneiden, hier geschah es nicht -- also sass ein
        # Gesichtskasten in Roh-Koordinaten, waehrend der Zuschnitt ihn auf
        # dem gedrehten Bild anlegte. Bei einem 180-Grad-Foto landete er
        # spiegelverkehrt im Hintergrund: die Oberflaeche zeigte einen Zaun,
        # wo ein Kind stand (photovault#37). Und der Detektor findet ein auf
        # dem Kopf stehendes Gesicht schlechter -- auf jenem Foto eins statt
        # zwei. `raw` bleibt unangetastet, denn daraus kommen die EXIF-Daten.
        rgb = ImageOps.exif_transpose(raw) or raw
        rgb = rgb if rgb.mode == "RGB" else rgb.convert("RGB")
        return raw, rgb, warn
    except Exception as e:
        if is_transient(e):
            # Ein Aussetzer der Freigabe, kein kaputtes Bild. Hier geschluckt,
            # lief `retry_io` beim Aufrufer nie an, das Foto stand ohne
            # Gesichter und Bildvektor im Index, und `--resume` hielt es fuer
            # erledigt.
            raise
        logger.debug("Could not decode %s: %s", file_path, e)
        return None, None, "unreadable"


def _load_video(file_path: str, record: PhotoRecord):
    """Die Caption-Frames als RGB -- das Original bleibt Video.

    Der erste Frame liegt bei zehn Prozent, also genau dort, wo bisher das
    Poster geholt wurde: fuer kurze Clips kostet das nichts extra, fuer
    laengere zwei ffmpeg-Aufrufe mehr. Alle Frames bleiben am Record
    (`_frames`), damit der CLIP-Schritt den Medoid waehlen kann -- der wird
    dann Vektor *und* Poster. Bis dahin vertritt der erste Frame das Video.
    """
    from ingest.netfs import is_transient
    from ingest.video import VideoToolMissing, probe
    from ingest.video_clip import sample_frames

    try:
        info = probe(file_path)
    except VideoToolMissing as e:
        logger.warning("Video without ffmpeg: %s (%s)", file_path, e)
        return None, None, None
    record.duration_s = info.get("duration")
    try:
        frames = sample_frames(file_path, info.get("duration"))
    except Exception as e:
        if is_transient(e):
            raise  # wie bei `_load_image`: Aussetzer der Freigabe, kein kaputtes Video
        logger.warning("Video frames failed for %s: %s", file_path, e)
        return None, None, "unreadable"
    if not frames:
        return None, None, "unreadable"
    record._frames = frames
    rgb = frames[0][1]
    return rgb, rgb, None


class _FacesFailed(RuntimeError):
    """Die Erkennung ist gescheitert -- etwas anderes als "kein Gesicht"."""


def _faces_of(face_emb, file_path: str, **image) -> dict:
    fr = face_emb.process(file_path, **image)
    if fr.get("error"):
        raise _FacesFailed(fr["error"])
    return fr


def _make_thumb(file_path: str, image=None, content_hash: str | None = None) -> None:
    """Vorschaubild in den Cache legen. Ein Fehler hier darf den Ingest nie stoppen."""
    try:
        from api.thumbs import get_thumb

        get_thumb(file_path, size=320, image=image, content_hash=content_hash)
    except Exception as e:
        logger.debug("Thumb generation failed for %s: %s", file_path, e)


def _fmt_dur(seconds: float) -> str:
    seconds = int(max(0, seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m{s:02d}s"


def _fill_file_times(record: PhotoRecord, path: Path) -> None:
    try:
        st = path.stat()
    except OSError:
        return
    record.file_size = st.st_size
    record.file_mtime = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat()
    record.file_ctime = datetime.fromtimestamp(st.st_ctime, tz=timezone.utc).isoformat()


def _apply_prior(record: PhotoRecord, prior: dict | None) -> None:
    if not prior:
        return
    record.person_ids = list(prior.get("person_ids") or [])
    record.person_names = list(prior.get("person_names") or [])
    record.annotations = list(prior.get("annotations") or [])
    record.caption_stale = list(prior.get("caption_stale") or [])
    record.caption_file_due = bool(prior.get("caption_file_due"))
    if prior.get("event_name"):
        record.event_name = prior["event_name"]
    record.event_excluded = bool(prior.get("event_excluded"))
    # Nur weiterreichen, nie setzen: was im Papierkorb liegt, bleibt dort,
    # auch wenn die Datei erneut eingelesen wird.
    record.trashed_at = prior.get("trashed_at")


def _apply_accepted_date(record: PhotoRecord, prior: dict | None) -> None:
    """Das von Hand gesetzte Datum schlaegt alles, was der Lauf ermittelt hat."""
    if not prior or prior.get("date_source") != "accepted":
        return
    record.date = prior.get("date")
    record.taken_at = prior.get("taken_at")
    record.date_source = "accepted"
    record.date_confidence = prior.get("date_confidence") or 1.0


def record_context(record: PhotoRecord) -> dict:
    return {
        "folder_name": record.folder_name,
        "event_name": record.event_name,
        "date": record.date,
        "date_source": record.date_source,
        "file_ctime": record.file_ctime,
        "file_mtime": record.file_mtime,
        "filename": Path(record.file_path).name if record.file_path else None,
        "sequence": record.sequence_in_folder,
        "location": record.location,
        "face_count": record.face_count,
        "people_assigned": record.person_suggestions or record.person_ids,
        "people_album": record.folder_people,
        "clip_tags": record.scene_tags,
    }


if __name__ == "__main__":
    main()
