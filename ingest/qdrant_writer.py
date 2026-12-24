"""Qdrant Writer: Upsert von PhotoRecords."""
from __future__ import annotations

import logging
import uuid

from ingest.ollama_client import text_vector_size
from ingest.spaces import space_of

logger = logging.getLogger(__name__)


class QdrantWriter:
    #: Feld -> Indextyp fuer die Fotos-Collection. Alles hier wird gefiltert.
    #: `space` und der Papierkorb-Stempel fehlten und wurden per Hand
    #: nachgetragen (tools/backfill_spaces.py) -- sie gehoeren hierher.
    PHOTO_INDEXES = (
        # Die eingefrorene Kennung. Indiziert, weil das Wiedererkennen einer
        # verschobenen Datei danach sucht -- ohne Index ein Full Scan ueber
        # 14.593 Punkte je Datei.
        ("photo_uid", "KEYWORD"),
        # Der Inhalts-Hash. Indiziert, weil das Wiedererkennen einer
        # verschobenen Datei danach sucht -- und weil "welche Fotos sind
        # bitidentisch" damit eine Abfrage statt eines Durchlaufs ist.
        ("content_sha256", "KEYWORD"),
        # "Wer liegt an diesem Pfad" ist seit Stufe 4 eine echte Frage:
        # die Kennung ist eingefroren und passt nach dem ersten
        # Verschieben nicht mehr zum Pfad. Ohne Index ein Full Scan.
        ("file_path", "KEYWORD"),
        ("person_ids", "KEYWORD"),
        ("scene_tags", "KEYWORD"),
        ("annotations", "KEYWORD"),
        ("folder_name", "KEYWORD"),
        ("channel", "KEYWORD"),
        ("location_key", "KEYWORD"),
        ("location_lc", "KEYWORD"),
        ("date", "KEYWORD"),
        ("taken_at", "DATETIME"),
        ("event_name", "KEYWORD"),
        ("space", "KEYWORD"),
        ("kind", "KEYWORD"),
        ("trashed_at", "DATETIME"),
    )

    def __init__(
        self,
        url: str = "http://localhost:6333",
        collection: str = "photos",
        faces_collection: str = "faces",
        space_root: str | None = None,
    ):
        from qdrant_client import QdrantClient

        self.client = QdrantClient(url=url)
        self.collection = collection
        self.faces_collection = faces_collection
        # Gemeinsame Wurzel der Quellen -- daraus leitet sich je Foto der
        # Bereich ab. Ohne sie bleibt das Feld leer, und der Bereichs-Waehler
        # der Suche hat nichts zu zeigen.
        self.space_root = space_root
        self._ensure_collection()
        self._ensure_faces_collection()

    @classmethod
    def on(cls, client, collection: str = "photos",
           faces_collection: str = "faces") -> "QdrantWriter":
        """Ein Schreiber auf einem schon offenen Client, ohne Collections anzulegen.

        Fuer Werkzeuge, die bestehende Punkte nachbearbeiten
        (`tools/faces_reorient.py`): dasselbe Payload-Format wie der Ingest,
        aber kein zweiter Client und kein `create_collection`.
        """
        self = cls.__new__(cls)
        self.client = client
        self.collection = collection
        self.faces_collection = faces_collection
        self.space_root = None
        return self

    @staticmethod
    def face_point_id(photo_id: str, index: int, box, frame_ss=None) -> str:
        """Punkt-ID eines Gesichts. Ohne Zeitpunkt wie bei Fotos -- sonst
        wuerde ein Re-Ingest neue IDs erzeugen und die vergebenen Namen nicht
        mehr finden."""
        if frame_ss is None:
            key = f"{photo_id}:{index}:{box}"
        else:
            key = f"{photo_id}:{frame_ss}:{index}:{box}"
        return str(uuid.uuid5(uuid.NAMESPACE_DNS, key))

    def _ensure_collection(self):
        from qdrant_client.models import Distance, PayloadSchemaType, VectorParams

        try:
            info = self.client.get_collection(self.collection)
            logger.info("Collection '%s' exists", self.collection)
            vectors = getattr(info.config.params, "vectors", None) or {}
            text_cfg = vectors.get("text") if isinstance(vectors, dict) else None
            size = getattr(text_cfg, "size", None)
            if size and size != text_vector_size():
                raise RuntimeError(
                    f"Collection '{self.collection}' text vector size is {size}, "
                    f"expected {text_vector_size()}. Recreate the collection."
                )
            # Bestehende Collection: Indizes trotzdem nachziehen.
            #
            # Vorher kehrte die Funktion hier zurueck, und die Index-Schleife
            # unten lief nur beim *Anlegen*. Ein spaeter hinzugekommener
            # Index erreichte damit keine bestehende Installation -- genau
            # dafuer musste tools/backfill_spaces.py drei Stueck von Hand
            # nachtragen. create_payload_index ist idempotent.
            self._ensure_photo_indexes()
            return
        except RuntimeError:
            raise
        except Exception:
            logger.info("Creating collection '%s'...", self.collection)

        self.client.create_collection(
            collection_name=self.collection,
            vectors_config={
                "face": VectorParams(size=512, distance=Distance.COSINE),
                "clip": VectorParams(size=768, distance=Distance.COSINE),
                "text": VectorParams(size=text_vector_size(), distance=Distance.COSINE),
            },
        )
        self._ensure_photo_indexes()

    def _ensure_photo_indexes(self):
        """Alle Payload-Indizes der Fotos-Collection sicherstellen."""
        from qdrant_client.models import PayloadSchemaType

        for field, schema in self.PHOTO_INDEXES:
            try:
                self.client.create_payload_index(
                    self.collection, field_name=field,
                    field_schema=getattr(PayloadSchemaType, schema),
                )
            except Exception as e:
                logger.debug("Payload index %s: %s", field, e)

    def _ensure_faces_collection(self):
        from qdrant_client.models import Distance, PayloadSchemaType, VectorParams

        try:
            self.client.get_collection(self.faces_collection)
            logger.info("Collection '%s' exists", self.faces_collection)
            return
        except Exception:
            logger.info("Creating collection '%s'...", self.faces_collection)
        self.client.create_collection(
            collection_name=self.faces_collection,
            vectors_config=VectorParams(size=512, distance=Distance.COSINE),
        )
        for field, schema in (
            ("person_id", PayloadSchemaType.KEYWORD),
            ("photo_id", PayloadSchemaType.KEYWORD),
            ("file_path", PayloadSchemaType.KEYWORD),
        ):
            try:
                self.client.create_payload_index(
                    self.faces_collection, field_name=field, field_schema=schema
                )
            except Exception as e:
                logger.debug("Faces index %s: %s", field, e)

    def upsert(self, record) -> None:
        from qdrant_client.models import PointStruct

        from ingest.provenance import channel

        point_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, record.photo_id))
        vectors = {}
        if record.face_embedding:
            vectors["face"] = record.face_embedding
        side = None
        if record.clip_embedding:
            # Der Bildvektor geht dorthin, wo sein Modell ihn fuehrt (#66):
            # CLIP als `clip` in diesen Punkt, SigLIP 2 in die
            # Beistell-Collection (ingest/image_space.py).
            key = getattr(record, "image_model", None) or "clip"
            if key == "clip":
                vectors["clip"] = record.clip_embedding
            else:
                from ingest.scene_tagger import image_model

                side = image_model(key)
                # `upsert` ersetzt alle Vektoren des Punkts. Ein vorhandener
                # CLIP-Vektor bleibt der Rueckweg (#66) und kommt deshalb mit.
                old = self._clip_vector(point_id)
                if old:
                    vectors["clip"] = old
        if record.text_embedding:
            vectors["text"] = record.text_embedding
        payload = {
            # Beide, solange die Umstellung laeuft. `photo_uid` ist die
            # eingefrorene Kennung -- sie wird beim ersten Sehen gebildet und
            # danach nie neu berechnet; `photo_id` bleibt wertgleich, bis die
            # letzten Leser umgestellt sind. Siehe ingest/identity.py.
            "photo_uid": record.photo_id,
            "photo_id": record.photo_id,
            "content_sha256": getattr(record, "content_sha256", None),
            "file_path": record.file_path,
            "kind": getattr(record, "kind", None) or "photo",
            "duration_s": getattr(record, "duration_s", None),
            "poster_ss": getattr(record, "poster_ss", None),
            "person_ids": record.person_ids,
            "face_count": record.face_count,
            "face_boxes": record.face_boxes,
            "date": record.date,
            "date_source": record.date_source,
            "date_confidence": record.date_confidence,
            "taken_at": getattr(record, "taken_at", None),
            "gps": record.gps,
            "exif": record.exif,
            "folder_name": record.folder_name,
            # Der Bereich: erste Ordnerebene unter der gemeinsamen Wurzel.
            # Die Karte rechnet ihn beim Bauen aus dem Pfad, die Suche kann
            # das nicht (Qdrant filtert Schluesselwoerter, keine Praefixe) --
            # also dieselbe Rechnung einmal in den Payload. Fehlte er, war
            # der Bereichs-Waehler nach einem frischen Ingest leer.
            "space": space_of(record.file_path or "", self.space_root)
            if self.space_root is not None else None,
            # Herkunftskanal -- trennt eigene Aufnahmen von Empfangenem,
            # Screenshots und Dokumenten. Aus dem Pfad abgeleitet, hier
            # gespeichert, damit sich danach filtern laesst.
            "channel": channel(record.file_path or ""),
            "subfolder": getattr(record, "subfolder", None),
            "folder_type": record.folder_type,
            "folder_people": record.folder_people,
            "sequence_in_folder": record.sequence_in_folder,
            "file_mtime": getattr(record, "file_mtime", None),
            "file_ctime": getattr(record, "file_ctime", None),
            "file_size": getattr(record, "file_size", None),
            "person_suggestions": getattr(record, "person_suggestions", None) or [],
            "location": getattr(record, "location", None),
            "location_key": getattr(record, "location_key", None),
            "location_lc": getattr(record, "location_lc", None),
            "location_source": getattr(record, "location_source", None),
            "scene_tags": record.scene_tags,
            "caption_de": record.caption_de,
            "caption_display": getattr(record, "caption_display", None),
            "caption_source": getattr(record, "caption_source", None),
            "caption_locked": bool(getattr(record, "caption_locked", False)),
            "caption_stale": getattr(record, "caption_stale", None) or [],
            "caption_file_due": bool(getattr(record, "caption_file_due", False)),
            "person_names": getattr(record, "person_names", None) or [],
            "annotations": getattr(record, "annotations", None) or [],
            "event_name": getattr(record, "event_name", None),
            "event_excluded": bool(getattr(record, "event_excluded", False)),
            "file_warning": getattr(record, "file_warning", None),
            "ingested_at": record.ingested_at,
        }
        # Nur setzen, wenn es einen gibt: `upsert` ersetzt das ganze Payload,
        # und ein durchgereichtes None wuerde den Stempel loeschen -- also
        # genau das Zurueckholen, das verhindert werden soll.
        trashed = getattr(record, "trashed_at", None)
        if trashed:
            payload["trashed_at"] = trashed
        # Der Foto-Punkt zuletzt: an ihm erkennt `--resume`, dass ein Foto fertig
        # ist. Stand er vor den Gesichtern im Index und der Lauf brach
        # dazwischen ab, fehlten sie fuer immer, ohne dass es jemand merkte.
        self.upsert_faces(record)
        if side is not None:
            from ingest import image_space

            if side.key not in getattr(self, "_side_ready", set()):
                image_space.ensure_collection(self.client, side)
                self._side_ready = getattr(self, "_side_ready", set()) | {side.key}
            image_space.write(self.client, side, [(point_id, record.clip_embedding, {
                "kind": payload["kind"], "scene_tags": list(record.scene_tags or []),
            })])
        self.client.upsert(
            collection_name=self.collection,
            points=[PointStruct(id=point_id, vector=vectors, payload=payload)],
            wait=True,
        )

    def _clip_vector(self, point_id: str) -> list[float] | None:
        try:
            found = self.client.retrieve(collection_name=self.collection, ids=[point_id],
                                         with_payload=False, with_vectors=["clip"])
        except Exception as e:
            logger.warning("CLIP-Vektor von %s nicht lesbar: %s", point_id, e)
            return None
        return ((found[0].vector or {}).get("clip") if found else None) or None

    #: Vom Menschen vergeben -- muss einen Re-Ingest ueberleben.
    FACE_PRESERVE = ("person_id", "person_name")

    def upsert_faces(self, record) -> None:
        from qdrant_client.models import PointStruct

        faces = getattr(record, "faces", None) or []
        if not faces:
            return
        prepared = []
        for i, face in enumerate(faces):
            vec = face.get("embedding")
            if not vec:
                continue
            fid = self.face_point_id(record.photo_id, i, face.get("box"),
                                     face.get("frame_ss"))
            prepared.append((fid, vec, face))
        if not prepared:
            return

        # Der Upsert ersetzt das ganze Payload -- ohne diesen Schritt loescht
        # jeder erneute Lauf saemtliche Personen-Zuordnungen. Scheitert das
        # Nachsehen, scheitert das Schreiben: bis 23.12.2026 gab es dafuer nur
        # eine Warnung ("they may be lost"), und die Namen waren weg.
        existing: dict[str, dict] = {}
        found = self.client.retrieve(
            collection_name=self.faces_collection,
            ids=[fid for fid, _, _ in prepared],
            with_payload=list(self.FACE_PRESERVE),
            with_vectors=False,
        )
        for point in found:
            kept = {
                k: (point.payload or {}).get(k)
                for k in self.FACE_PRESERVE
                if (point.payload or {}).get(k)
            }
            if kept:
                existing[str(point.id)] = kept

        points = []
        for fid, vec, face in prepared:
            payload = {
                "face_id": fid,
                "photo_id": record.photo_id,
                "file_path": record.file_path,
                # Damit der Zuschnitt seinen Cache-Schluessel selbst kennt.
                # Ohne das brauchte die Route je Gesicht einen zweiten
                # Qdrant-Zugriff -- und beim Benennen werden sie in Serie
                # angefordert.
                "content_sha256": getattr(record, "content_sha256", None),
                "box": face.get("box") or [],
                "score": face.get("score"),
                "landmarks": face.get("landmarks"),
                "frontality": face.get("frontality"),
                "frame_ss": face.get("frame_ss"),
                **existing.get(fid, {}),
            }
            points.append(PointStruct(id=fid, vector=vec, payload=payload))
        self.client.upsert(collection_name=self.faces_collection, points=points, wait=True)

    def count(self) -> int:
        return self.client.count(self.collection, exact=True).count
