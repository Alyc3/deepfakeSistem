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

from app.fusion import DETECTORS, FACE_DETECTORS, logit, video_signals
from app.preprocessing import expand_box, largest_face, spread

logger = logging.getLogger("certiface.video")

CONTEXT_FACE_MAX_FRACTION = 0.5   # por encima, el rostro (con margen) domina el encuadre
SUSPECT_THRESHOLD = 0.6           # señal calibrada que marca un instante para el perito


def available_detectors() -> tuple[str, ...]:
    """Detectores cuyos pesos están en disco."""
    from app import face_forgery_model, temporal_trace_model, video_generated_model
    from app.detector_runtime import MODELS

    present = {
        "video_generated": video_generated_model.available(),
        **{key: face_forgery_model.available(key) for key in FACE_DETECTORS},
        "temporal_trace": temporal_trace_model.available(),
        "scene_generated": (MODELS / "Sonda_De_Escena_Generada" / "weights.pth").is_file(),
        "faceswap_dfdc": (MODELS / "Detector_De_Face_Swap.pth").is_file(),
    }
    return tuple(key for key in DETECTORS if present[key])


def measure(frames, clip, detectors, progress_callback=None, scene_callback=None, keep=None) -> dict:
    """Lecturas crudas de cada detector.

    frames: [(imagen, segundo)] repartidos por el video; clip: fotogramas
    consecutivos del inicio, solo para el detector temporal. keep: dict donde
    guardar las activaciones con que se dibujan los mapas de calor.

    Devuelve `readings` {clave: [valor, …]}, `indices` {clave: [fotograma, …]},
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

    def record(key, picks, read, callback=None):
        started, readings[key], indices[key] = time.perf_counter(), [], []
        for number, (i, item) in enumerate(picks, 1):
            try:
                value = read(i, item)
            except Exception:
                logger.exception("Falló %s en el fotograma %d; se omite.", key, i + 1)
                failed[key] = failed.get(key, 0) + 1
                continue
            if value is not None:
                readings[key].append(value)
                indices[key].append(i)
            if callback:
                callback(number, len(picks), i, value)
        seconds[key] = round(time.perf_counter() - started, 2)

    def on_frame(number, total, i, _value):
        if scene_callback:
            scene_callback(number, total)

    if "video_generated" in detectors:
        from app import video_generated_model as generated

        def read_generated(i, image):
            value, activations = generated.score(image)
            if keep is not None:
                keep["video_generated", i] = activations.cpu()
            return value
        record("video_generated", [(i, frames[i][0]) for i in spread(len(frames), generated.FRAMES)], read_generated, on_frame)

    facial = [key for key in FACE_DETECTORS if key in detectors]
    if facial:
        from app import face_forgery_model as forgery

        aligned = {}
        for face in (faces[k] for k in spread(len(faces), forgery.FRAMES)):
            result = forgery.align(frames[face["index"]][0], face["landmarks"])
            if result:
                aligned[face["index"]] = result

        def on_face(number, total, i, _value):
            if progress_callback:
                progress_callback(number, total, frames[i][1], True, None)
        for key in facial:
            def read_face(i, item, key=key):
                value, activations = forgery.score(item[0], key)
                if keep is not None:
                    keep[key, i] = activations.cpu(), item[1], item[0].width
                return value
            record(key, list(aligned.items()), read_face, on_face)

    if "temporal_trace" in detectors:
        from app import temporal_trace_model as temporal

        record("temporal_trace", [(0, clip)] if clip else [], lambda _i, images: temporal.score(images))

    if "scene_generated" in detectors:
        from app import scene_model
        from app.video_rule import SCENE_PROBES

        dominated = {f["index"] for f in faces if f["fraction"] > CONTEXT_FACE_MAX_FRACTION}
        faced = [f["index"] for f in faces if f["index"] not in dominated]
        pool = faced or list(range(len(frames)))

        def read_scene(i, image):
            value, tokens = scene_model.score(image)
            if keep is not None and tokens is not None:
                keep["scene_generated", i] = tokens.cpu()
            return value
        record("scene_generated", [(pool[k], frames[pool[k]][0]) for k in spread(len(pool), SCENE_PROBES)], read_scene, on_frame)

    if "faceswap_dfdc" in detectors:
        from app import faceswap_model

        record("faceswap_dfdc", [(f["index"], f) for f in faces],
               lambda i, f: faceswap_model.fake_probability(frames[i][0].crop(f["bbox"])))

    return {"readings": readings, "indices": indices, "faces": faces, "seconds": seconds, "failed": failed}


def predict(frames, clip, fusion, progress_callback=None, scene_callback=None) -> dict:
    """Dictamen de video con el mismo contrato que `app.model.predict_video`."""
    keep = {}
    measured = measure(frames, clip, fusion.detectors, progress_callback, scene_callback, keep)
    readings, indices = measured["readings"], measured["indices"]
    signals = video_signals(readings)
    label, confidence, caveat = fusion.verdict(signals)
    lost = [key for key in measured["failed"] if not readings[key]]
    if lost:
        caveat = " ".join(filter(None, (caveat, f"No se pudo ejecutar: {', '.join(lost)}. El dictamen se emitió sin esa señal.")))

    # Detector que ilustra fotograma a fotograma: el del rostro si leyó algo; si no, el del encuadre.
    lead = next((k for k in (*FACE_DETECTORS, "video_generated", "scene_generated") if readings.get(k)), None)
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
    from app import explain

    width, height = image.size
    if key in FACE_DETECTORS:
        activations, matrix, side = keep[key, i]
        cam = cv2.resize(explain._eigencam(activations), (side, side), interpolation=cv2.INTER_CUBIC)
        return np.maximum(cv2.warpAffine(cam, matrix, (width, height), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP), 0)
    if key == "video_generated":
        from app.video_generated_model import CROP, crop_box
        x0, y0, x1, y1 = crop_box(image.size)
        cam = cv2.resize(explain._eigencam(keep[key, i]), (CROP, CROP), interpolation=cv2.INTER_CUBIC)
        # Un encuadre menor que el recorte entró centrado sobre relleno negro.
        ox, oy = (CROP - (x1 - x0)) // 2, (CROP - (y1 - y0)) // 2
        canvas = np.zeros((height, width), dtype=np.float32)
        canvas[y0:y1, x0:x1] = np.maximum(cam[oy:oy + y1 - y0, ox:ox + x1 - x0], 0)
        return canvas
    return np.maximum(cv2.resize(explain._scene_cam(keep[key, i]), (width, height), interpolation=cv2.INTER_CUBIC), 0)


def _explanation(frames, faces, keep, lead, frame_signal, models):
    """Un mapa por fotograma leído por el detector guía, más el destacado (con los demás)."""
    from app import explain

    boxes = {f["index"]: f["bbox"] for f in faces}

    def draw(i, weights, **options):
        image, second = frames[i]
        cams = {k: _canvas(k, i, image, keep) for k in weights}
        return explain.build_explanation(image, boxes.get(i, (0, 0, *image.size)), weights, second=second,
                                         facial_cams={}, with_scene=False, frame_cams=cams, **options)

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
