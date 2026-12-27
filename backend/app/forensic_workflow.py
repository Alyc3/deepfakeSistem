"""Aplicación: persistencia de ingesta y análisis, sin exponer URLs públicas."""
import base64
import copy
import hashlib
import logging
import importlib.metadata
import threading
import time
import uuid
from datetime import datetime, timezone
from functools import lru_cache

from fastapi import HTTPException, UploadFile

from app.forensic_storage import PreservedBundle, get_storage
from app.report_pdf import build_forensic_pdf
from app.models_db import AnalysisReport, Evidence, ForensicCase, StoredArtifact, TimecodeInconsistency
from app.storage.config import BACKEND, StorageConfig
from app.storage.ports import Artifact, IntegrityError, StorageError

_inference_lock = threading.Lock()
ALLOWED_MIMES = {"image/jpeg", "image/png", "image/webp", "image/bmp", "image/gif", "video/mp4", "video/quicktime", "video/x-msvideo", "video/x-matroska", "video/webm"}


def owned_case(db, case_id, perito):
    case = db.query(ForensicCase).filter(ForensicCase.id == case_id, ForensicCase.perito_id == perito.id).first()
    if not case:
        raise HTTPException(404, "Expediente no encontrado")
    return case


async def read_upload(file: UploadFile) -> tuple[bytes, str]:
    try:
        mime = (file.content_type or "").lower()
        if mime not in ALLOWED_MIMES:
            raise HTTPException(415, "Formato de imagen o video no permitido")
        limit = StorageConfig.from_env().max_upload
        contents = bytearray()
        while chunk := await file.read(1024 * 1024):
            if len(contents) + len(chunk) > limit:
                raise HTTPException(413, "La evidencia supera el tamaño máximo permitido")
            contents.extend(chunk)
        if not contents:
            raise HTTPException(422, "El archivo está vacío")
        return bytes(contents), mime
    finally:
        await file.close()


def descriptors(row: StoredArtifact) -> tuple[Artifact, Artifact]:
    return (Artifact(row.kind, row.storage_uri, row.sha256, row.size_bytes, row.content_type),
            Artifact("manifest", row.manifest_uri, row.manifest_sha256, row.manifest_size_bytes, "application/json"))


logger = logging.getLogger("certiface.workflow")


def with_plates(storage, db, case, evidence, perito, report_id, result: dict) -> dict:
    """Copia del resultado con las láminas (mapas de calor) descifradas en línea, solo para el PDF.

    Al archivar, las láminas salen del resultado y quedan como artefactos sellados;
    el resultado archivado conserva únicamente sus referencias. Para volver a emitir
    el informe se verifican y descifran. Una lámina ilegible no impide el informe:
    el documento indica que no está disponible.
    """
    pdf_result = copy.deepcopy(result)
    explanation = pdf_result.get("explanation")
    if not isinstance(explanation, dict):
        return pdf_result
    rows = {row.storage_uri: row for row in db.query(StoredArtifact).filter(
        StoredArtifact.report_id == report_id, StoredArtifact.kind == "plate").all()}
    for item in [explanation, *(explanation.get("frames") or [])]:
        reference = item.get("artifact")
        row = rows.get(reference.get("uri")) if isinstance(reference, dict) else None
        if row is None or item.get("image"):
            continue
        try:
            plate, manifest = descriptors(row)
            storage.verify(plate, manifest, str(case.id), str(evidence.id), str(perito.id), str(report_id))
            item["image"] = "data:image/jpeg;base64," + base64.b64encode(storage.read(plate)).decode("ascii")
        except StorageError as error:
            logger.warning("Lámina %s no disponible para el informe: %s", row.id, error)
    return pdf_result


def add_bundle(db, bundle: PreservedBundle, case, evidence, perito, report=None) -> list[StoredArtifact]:
    rows = []
    for artifact in [*bundle.artifacts, bundle.manifest]:
        row = StoredArtifact(id=uuid.uuid4(), case_id=case.id, evidence_id=evidence.id,
            report_id=report.id if report else None, owner_id=perito.id, kind=artifact.kind,
            storage_uri=artifact.uri, sha256=artifact.sha256, size_bytes=artifact.size,
            content_type=artifact.content_type, manifest_uri=bundle.manifest.uri,
            manifest_sha256=bundle.manifest.sha256, manifest_size_bytes=bundle.manifest.size,
            signing_key_id=bundle.signing_key_id, retention=bundle.retention)
        db.add(row)
        rows.append(row)
    return rows


def preserve(db, case, perito, data: bytes, mime: str, name: str):
    evidence_id = uuid.uuid4()
    storage = get_storage()
    bundle = storage.ingest(data, name, mime, str(case.id), str(evidence_id), str(perito.id), perito.external_auth_id)
    original, working = bundle.artifacts
    evidence = Evidence(id=evidence_id, case_id=case.id, file_name=name[:255], file_size_bytes=len(data), mime_type=mime,
        sha256_original=original.sha256, sha256_working_copy=working.sha256,
        original_storage_uri=original.uri, working_storage_uri=working.uri)
    db.add(evidence)
    rows = add_bundle(db, bundle, case, evidence, perito)
    db.flush()
    return evidence, rows


def verified_working(db, case, evidence, perito):
    rows = db.query(StoredArtifact).filter(StoredArtifact.evidence_id == evidence.id, StoredArtifact.report_id.is_(None), StoredArtifact.kind.in_(["original", "working"])).all()
    by_kind = {row.kind: row for row in rows}
    if set(by_kind) != {"original", "working"}:
        raise IntegrityError("La evidencia no tiene un manifiesto forense verificable; requiere migración controlada")
    original, manifest = descriptors(by_kind["original"])
    working, work_manifest = descriptors(by_kind["working"])
    if (original.uri != evidence.original_storage_uri or working.uri != evidence.working_storage_uri or
        original.sha256 != evidence.sha256_original or working.sha256 != evidence.sha256_working_copy or
        original.sha256 != working.sha256 or manifest != work_manifest):
        raise IntegrityError("El expediente no coincide con las referencias de custodia")
    storage = get_storage()
    for artifact in [original, working]:
        storage.verify(artifact, manifest, str(case.id), str(evidence.id), str(perito.id))
    # También se recupera el original para verificar la correspondencia vigente,
    # pero únicamente los bytes recuperados de la copia entran al decodificador.
    storage.read(original)
    data = storage.read(working)
    return data, original, manifest


@lru_cache(maxsize=32)
def fingerprint(path: str, size: int, modified: int) -> str:
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def provenance() -> dict:
    sources = [*sorted((BACKEND / "app").glob("*.py")), *sorted((BACKEND / "app" / "storage").glob("*.py"))]
    weights = [path for path in (BACKEND / "models").rglob("*") if path.is_file() and path.suffix in (".pth", ".safetensors", ".onnx", ".json")]
    inventory = {}
    for path in [*sources, *weights]:
        stat = path.stat()
        inventory[str(path.relative_to(BACKEND)).replace("\\", "/")] = fingerprint(str(path), stat.st_size, stat.st_mtime_ns)
    return {"files_sha256": inventory, "packages": {name: importlib.metadata.version(name) for name in ["torch", "torchvision", "transformers", "timm", "cryptography"]}}


def run_inference(data: bytes, mime: str, progress_callback=None) -> dict:
    # YuNet y las capturas de activaciones son compartidos: no mezclar solicitudes.
    with _inference_lock:
        from app.model import VIDEO_FUSION, predict_image, predict_video
        from app.preprocessing import extract_clip, extract_frames
        if mime.startswith("video/"):
            if progress_callback:
                progress_callback("extracting", "Extrayendo fotogramas del video")
            frames = extract_frames(data)
            if not frames:
                raise HTTPException(422, "No se pudo decodificar el video preservado")
            if progress_callback:
                progress_callback("inference", "Ejecutando los modelos sobre los fotogramas", total=len(frames))
            clip = extract_clip(data) if VIDEO_FUSION and "temporal_trace" in VIDEO_FUSION.detectors else None
            return predict_video(frames, clip=clip, progress_callback=(
                lambda current, total, second, face, signal: progress_callback(
                    "inference", f"Fotograma {current}/{total} · "
                    + (f"{second:.1f} s · " if second is not None else "")
                    + ("sin rostro" if not face else "rostro examinado" if signal is None
                       else f"rostro detectado · face swap {signal:.1%}"),
                    current=current, total=total, event_id=f"frame-{current}"
                )
            ) if progress_callback else None, scene_callback=(
                lambda current, total: progress_callback(
                    "scene", f"Encuadre completo {current}/{total} · buscando rastros de generación",
                    current=current, total=total, event_id=f"scene-{current}"
                )
            ) if progress_callback else None)
        if progress_callback:
            progress_callback("inference", "Ejecutando los modelos sobre la imagen", current=0, total=1)
        result = predict_image(data)
        if progress_callback:
            progress_callback("inference", "Análisis de imagen completado", current=1, total=1, event_id="image-complete")
        return result


def analyze_and_archive(db, case, evidence, perito, progress_callback=None):
    if progress_callback:
        progress_callback("verification", "Verificando integridad y copia de trabajo")
    storage = get_storage()
    storage.retention.check()
    data, original, evidence_manifest = verified_working(db, case, evidence, perito)
    started = time.perf_counter()
    try:
        result = run_inference(data, evidence.mime_type, progress_callback)
    except (OSError, ValueError):
        raise HTTPException(422, "No se pudo interpretar la evidencia preservada") from None
    processing_time = round(time.perf_counter() - started, 2)
    prediction = result.get("prediction")
    if prediction == "Fake":
        verdict = "MANIPULADO"
    elif prediction != "Real" or result.get("caveat") or result.get("faces_detected", 0) == 0:
        verdict = "ANTECEDENTES"
    else:
        verdict = "SIN_MANIPULACION"
    report_id = uuid.uuid4()
    result.update(report_id=str(report_id), verdict_forensic=verdict, processing_time_seconds=processing_time)
    if progress_callback:
        progress_callback("heatmaps", "Preparando mapas de calor y dictamen")
    pdf_bytes = build_forensic_pdf(case=case, evidence=evidence, report_id=str(report_id), result=result,
                                   original_sha256=original.sha256, working_sha256=evidence.sha256_working_copy,
                                   perito=perito)
    if progress_callback:
        progress_callback("archive", "Sellando el resultado y guardando el informe")
    bundle = storage.archive_report(result, str(case.id), str(evidence.id), str(report_id), str(perito.id), perito.external_auth_id,
        evidence_manifest, original, provenance(), pdf_bytes=pdf_bytes)
    report = AnalysisReport(id=report_id, evidence_id=evidence.id, perito_id=perito.id)
    db.add(report)
    report.status = "COMPLETED"
    report.verdict = verdict
    report.confidence_score = result.get("confidence")
    report.caveat_notes = result.get("caveat")
    report.processing_time_seconds = processing_time
    report.hardware_info = "PyTorch"
    report.frames_analyzed = result.get("frames_analyzed", 1)
    report.faces_detected = result.get("faces_detected", 0)
    report.models_metadata = result.get("models", {})
    report.completed_at = datetime.now(timezone.utc)
    pdf_artifact = next((item for item in bundle.artifacts if item.kind == "pdf"), None)
    if pdf_artifact:
        report.pdf_report_uri = pdf_artifact.uri
        report.pdf_sha256 = pdf_artifact.sha256
    rows = add_bundle(db, bundle, case, evidence, perito, report)
    for suspect in result.get("suspicious_seconds", []):
        seconds = float(suspect["second"])
        hours, remainder = divmod(seconds, 3600)
        minutes, second = divmod(remainder, 60)
        timecode = f"{int(hours):02d}:{int(minutes):02d}:{second:06.3f}"
        db.add(TimecodeInconsistency(report_id=report.id, timecode_start=timecode, timecode_end=timecode,
            duration_seconds=0, frame_start=0, frame_end=0, peak_timecode=timecode, peak_frame=0,
            peak_anomaly_score=suspect["score"], anomaly_family="FACE_SWAP"))
    db.flush()
    return result, report, rows
