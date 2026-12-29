"""Análisis de video con la fusión calibrada (app.fusion).

`measure` pasa el video por los detectores pedidos y anota sus lecturas crudas;
`predict` las convierte en dictamen, señales comparables y mapas de calor. La
evaluación (scripts/evaluate_videos.py) usa el mismo `measure` que producción,
así que el ajuste se calcula sobre exactamente lo que después se dictamina.
"""

import logging
import time

import cv2
import numpy as np

from app import explain, face_forgery_model, lip_sync_model, scene_model, temporal_trace_model
from app.fusion import CAVEAT_LIPS, DETECTORS, FACE_DETECTORS, FACE_FRAMES, LIPS_APART, SCENE_FRAMES, logit, spread, video_signals
from app.preprocessing import expand_box, largest_face

logger = logging.getLogger("certiface.video")

CONTEXT_FACE_MAX_FRACTION = 0.5   # por encima, el rostro (con margen) domina el encuadre
SUSPECT_THRESHOLD = 0.6           # señal calibrada que marca un instante para el perito


def available_detectors() -> tuple[str, ...]:
    """Detectores cuyos pesos están en disco."""
    present = {
        **{key: face_forgery_model.available(key) for key in FACE_DETECTORS},
        "temporal_trace": temporal_trace_model.available(),
        "lip_sync": lip_sync_model.available(),
        "scene_generated": scene_model.available(),
    }
    return tuple(key for key in DETECTORS if present[key])


def preload(detectors) -> None:
    """Carga los detectores antes del primer análisis."""
    for key in detectors:
        if key in FACE_DETECTORS:
            face_forgery_model.load(key)
        else:
            {"temporal_trace": temporal_trace_model, "lip_sync": lip_sync_model, "scene_generated": scene_model}[key].load()


def measure(frames, moments, detectors, notify=None, keep=None, data=None) -> dict:
    """Lecturas crudas de cada detector.

    frames y moments son los de preprocessing.read_video: [(imagen, segundo)] y, solo
    para el detector temporal, [(imágenes, segundo)]. data: el archivo de video, que el
    detector de labios y voz necesita para oír el audio. notify(etapa, actual, total,
    segundo) informa del avance; las etapas son "face", "temporal", "lips" y "scene".
    keep: dict donde guardar las activaciones con que se dibujan los mapas de calor.

    Devuelve `readings` {clave: [valor, …]}, `indices` {clave: [fotograma o momento, …]},
    `faces` (un dict por fotograma con rostro), `seconds` (coste por detector) y
    `failed` {clave: fotogramas que dieron error}, para no confundirlo con "sin señal".
    """
    readings, indices, seconds, failed, faces = {}, {}, {}, {}, []
    for i, (image, _second) in enumerate(frames):
        found = largest_face(image)
        bbox = expand_box(found[0], image.size) if found else None
        if bbox:
            area = (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]) / (image.width * image.height)
            faces.append({"index": i, "bbox": bbox, "side": round(min(found[0][2:])), "fraction": round(area, 4),
                          "landmarks": found[1]})

    def record(key, picks, read, stage, before=0, overall=None, source=frames):
        started, readings[key], indices[key] = time.perf_counter(), [], []
        for number, (i, item) in enumerate(picks, before + 1):
            if notify:
                notify(stage, number, overall or len(picks), source[i][1])
            try:
                value = read(i, item)
            except Exception:
                logger.exception("Falló %s en el fotograma %d; se omite.", key, i + 1)
                failed[key] = failed.get(key, 0) + 1
                continue
            if value is None:   # no había nada que leer (un video sin voz)
                continue
            readings[key].append(value)
            indices[key].append(i)
        seconds[key] = round(time.perf_counter() - started, 2)

    facial = [key for key in FACE_DETECTORS if key in detectors]
    if facial:
        aligned = {}
        for face in (faces[k] for k in spread(len(faces), FACE_FRAMES)):
            result = face_forgery_model.align(frames[face["index"]][0], face["landmarks"])
            if result:
                aligned[face["index"]] = result

        for order, key in enumerate(facial):
            def read_face(i, item, key=key):
                value, activations = face_forgery_model.score(item[0], key)
                if keep is not None:
                    keep[key, i] = activations.cpu(), item[1], item[0].width
                return value
            record(key, list(aligned.items()), read_face, "face", order * len(aligned), len(facial) * len(aligned))

    if "temporal_trace" in detectors:
        moments = moments or []
        record("temporal_trace", [(k, images) for k, (images, _second) in enumerate(moments)],
               lambda _k, images: temporal_trace_model.score(images), "temporal", source=moments)

    if "lip_sync" in detectors:
        record("lip_sync", [(0, data)] if data else [], lambda _i, video: lip_sync_model.score(video), "lips", source=[(None, None)])

    if "scene_generated" in detectors:
        dominated = {f["index"] for f in faces if f["fraction"] > CONTEXT_FACE_MAX_FRACTION}
        faced = [f["index"] for f in faces if f["index"] not in dominated]
        pool = faced or list(range(len(frames)))

        def read_scene(i, image):
            value, activations = scene_model.score(image)
            if keep is not None:
                keep["scene_generated", i] = activations.cpu()
            return value
        record("scene_generated", [(pool[k], frames[pool[k]][0]) for k in spread(len(pool), SCENE_FRAMES)], read_scene, "scene")

    return {"readings": readings, "indices": indices, "faces": faces, "seconds": seconds, "failed": failed}


def predict(frames, moments, fusion, notify=None, data=None) -> dict:
    """Dictamen del video, con sus señales y mapas de calor."""
    keep = {}
    measured = measure(frames, moments, fusion.detectors, notify, keep, data)
    readings, indices = measured["readings"], measured["indices"]
    signals = video_signals(readings)
    label, confidence, caveat = fusion.verdict(signals)
    if (signals.get("lip_sync") or 0) >= LIPS_APART and label != "Real":
        caveat = " ".join(filter(None, (caveat, CAVEAT_LIPS)))
    lost = [key for key in measured["failed"] if not readings[key]]
    if lost:
        caveat = " ".join(filter(None, (caveat, f"No se pudo ejecutar: {', '.join(lost)}. El dictamen se emitió sin esa señal.")))

    # Detector que ilustra fotograma a fotograma: el del rostro si leyó algo; si no, el del encuadre.
    lead = next((k for k in (*FACE_DETECTORS, "scene_generated") if readings.get(k)), None)
    frame_signal = {}
    if lead:
        raw = map(logit, readings[lead]) if lead == "scene_generated" else readings[lead]
        frame_signal = {i: fusion.detector_probability(lead, v) for i, v in zip(indices[lead], raw)}

    models = {k: round(fusion.detector_probability(k, v), 4) for k, v in signals.items() if v is not None}
    logger.info("Video: %d fotogramas, %d con rostro | %s → %s (%.2f%%)", len(frames), len(measured["faces"]),
                " ".join(f"{k}={v:.3f}" for k, v in models.items()), label, confidence)
    result = {
        "prediction": label,
        "confidence": confidence,
        "frames_analyzed": len(frames),
        "faces_detected": len(measured["faces"]),
        "frame_scores": [round(v, 4) for v in frame_signal.values()],
        "frame_detector": lead,
        # Con el video dado por auténtico no se señalan instantes: contradiría al dictamen.
        "suspicious_seconds": [{"second": frames[i][1], "score": round(v, 4)} for i, v in frame_signal.items()
                               if v > SUSPECT_THRESHOLD and frames[i][1] is not None]
                              if lead in FACE_DETECTORS and label != "Real" else [],
        "models": models,
        "decisive_models": list(models),
        "raw_signals": {k: None if v is None else round(v, 4) for k, v in signals.items()},
        "fusion_fitted_at": fusion.data.get("fitted_at"),
    }
    if caveat:
        result["caveat"] = caveat
    if lead:
        try:
            explanation = _explanation(frames, measured["faces"], keep, lead, frame_signal, models)
            if explanation:
                result["explanation"] = explanation
        except Exception:
            logger.exception("No se pudo generar el mapa de calor; el dictamen se emite sin él.")
    return result


def _canvas(key, i, image, keep):
    """EigenCAM de un detector en un fotograma, sobre el encuadre completo [alto, ancho]."""
    if key in FACE_DETECTORS:
        activations, matrix, side = keep[key, i]
        cam = cv2.resize(explain.eigencam(activations), (side, side), interpolation=cv2.INTER_CUBIC)
        return np.maximum(cv2.warpAffine(cam, matrix, image.size, flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP), 0)
    return np.maximum(cv2.resize(explain.eigencam(keep[key, i]), image.size, interpolation=cv2.INTER_CUBIC), 0)


def _explanation(frames, faces, keep, lead, frame_signal, models):
    """Un mapa por fotograma leído por el detector guía, más el destacado (con los demás)."""
    boxes = {f["index"]: f["bbox"] for f in faces}

    def draw(i, weights, **options):
        image, second = frames[i]
        cams = {k: _canvas(k, i, image, keep) for k in weights}
        return explain.build_explanation(image, boxes.get(i, (0, 0, *image.size)), cams, weights, second=second, **options)

    strip = []
    for i, signal in frame_signal.items():
        entry = draw(i, {lead: signal}, max_side=explain.FRAME_MAX_SIDE, quality=explain.FRAME_JPEG_QUALITY)
        if entry:
            strip.append({**entry, "index": i, "signal": round(signal, 4)})

    # El destacado muestra al detector que más pesa en este video, en el fotograma donde lo hay.
    shown = max((k for k in models if any(key == k for key, _ in keep)), key=models.get)
    candidates = [i for key, i in keep if key == shown]
    best = max(candidates, key=lambda i: frame_signal.get(i, 0.0))
    weights = {k: frame_signal.get(best, models[k]) if k == lead else models[k] for k in models if (k, best) in keep}
    featured = draw(best, weights)
    if featured is None:
        return None
    return {**featured, "featured_index": best, "frames": strip}
