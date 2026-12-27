import logging
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

logger = logging.getLogger("certiface.preprocessing")

# Detector de rostros YuNet (DNN). OpenCV 5 eliminó el clásico
# CascadeClassifier, así que la detección usa este modelo ONNX, que además es
# bastante más robusto con poses y tamaños variados. La ruta es relativa a
# este archivo para no depender del directorio de trabajo.
_YUNET_PATH = Path(__file__).resolve().parent.parent / "models" / "Detector_Facial_YuNet.onnx"
_detector = cv2.FaceDetectorYN.create(
    str(_YUNET_PATH), "", (320, 320), score_threshold=0.6
)


def spread(count: int, wanted: int) -> list[int]:
    """Hasta `wanted` posiciones distintas repartidas por todo `range(count)`, extremos incluidos."""
    if count <= 0 or wanted <= 0:
        return []
    if count <= wanted:
        return list(range(count))
    if wanted == 1:
        return [count // 2]
    return [round(i * (count - 1) / (wanted - 1)) for i in range(wanted)]


def largest_face(pil_image: Image.Image):
    """Rostro más grande: (caja (x, y, ancho, alto), 5 puntos [5, 2]) o None.

    Los puntos van en el orden de YuNet: ojos, nariz y comisuras, cada par de
    izquierda a derecha de la imagen (en un rostro de frente).
    """
    bgr = cv2.cvtColor(np.array(pil_image), cv2.COLOR_RGB2BGR)
    height, width = bgr.shape[:2]
    _detector.setInputSize((width, height))
    _, faces = _detector.detect(bgr)
    if faces is None or len(faces) == 0:
        return None
    face = faces[int(np.argmax(faces[:, 2] * faces[:, 3]))]
    return tuple(float(v) for v in face[:4]), face[4:14].reshape(5, 2).astype(np.float32)


def expand_box(box, size, margin: float = 0.35):
    """Caja (x0, y0, x1, y1) con margen, recortada al encuadre; None si queda vacía."""
    (x, y, w, h), (width, height) = box, size
    mx, my = w * margin, h * margin
    x0, y0 = max(int(x - mx), 0), max(int(y - my), 0)
    x1 = min(int(x + w + mx), width)
    y1 = min(int(y + h + my), height)
    return None if x1 <= x0 or y1 <= y0 else (x0, y0, x1, y1)


def crop_largest_face(pil_image: Image.Image, margin: float = 0.35):
    """Recorta el rostro más grande de la imagen, con margen alrededor.

    El modelo fue entrenado con rostros alineados que ocupan todo el encuadre;
    pasarle un fotograma completo (rostro pequeño + fondo) rompe esa
    distribución y sesga el veredicto. Devuelve
    (imagen, rostro_encontrado, bbox) con bbox = (x0, y0, x1, y1) en píxeles
    del encuadre original — la caja permite reubicar los mapas de calor
    explicativos sobre el fotograma completo. Si no se detecta ningún rostro
    se devuelve la imagen completa como último recurso, con la bbox del
    encuadre entero.
    """
    face = largest_face(pil_image)
    bbox = expand_box(face[0], pil_image.size, margin) if face else None
    if bbox is None:
        return pil_image, False, (0, 0, *pil_image.size)
    return pil_image.crop(bbox), True, bbox


@contextmanager
def _opened_video(video_bytes: bytes):
    """VideoCapture sobre un temporal con nombre único, que se elimina siempre."""
    fd, tmp_path = tempfile.mkstemp(suffix=".mp4", prefix="certiface_")
    cap = None
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(video_bytes)
        cap = cv2.VideoCapture(tmp_path)
        yield cap
    finally:
        if cap is not None:
            cap.release()
        try:
            os.unlink(tmp_path)
        except OSError:
            logger.warning("No se pudo retirar un temporal privado de trabajo; requiere revisión del operador")


def _to_pil(frame) -> Image.Image:
    return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))


def _read_at(cap, targets):
    """[(índice, fotograma BGR)] de las posiciones pedidas y cuántos se leyeron.

    grab() salta los fotogramas que no interesan; retrieve() solo convierte los pedidos.
    """
    wanted, found, count = set(targets), [], 0
    last = max(wanted, default=-1)
    while count <= last and cap.grab():
        if count in wanted:
            ok, frame = cap.retrieve()
            if not ok:
                break
            found.append((count, frame))
        count += 1
    return found, count


def extract_frames(video_bytes: bytes, max_frames: int = 24):
    """Extrae hasta max_frames fotogramas repartidos por TODO el video.

    Devuelve una lista de tuplas (imagen PIL en RGB, segundo del video o None
    si no hay fps); vacía si OpenCV no pudo abrir o decodificar el video.

    La duración declarada no es fiable: los .webm de mensajería no la traen y
    otros contenedores exageran. Si falta o no se alcanza, se cuentan los
    fotogramas de verdad y se vuelve a muestrear, para no dictaminar mirando
    solo el comienzo.
    """
    with _opened_video(video_bytes) as cap:
        if not cap.isOpened():
            logger.error(
                "OpenCV no pudo abrir el video (%d bytes). "
                "Posible códec o contenedor no soportado.",
                len(video_bytes),
            )
            return []

        declared = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = cap.get(cv2.CAP_PROP_FPS)
        logger.info(
            "Video abierto: %d bytes, %dx%d, %.1f fps, %d fotogramas declarados",
            len(video_bytes), int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
            int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)), fps, declared,
        )

        found, read = _read_at(cap, spread(declared, max_frames)) if declared > 0 else ([], 0)
        if declared <= 0 or len(found) < min(declared, max_frames):
            if declared <= 0:
                while cap.grab():
                    read += 1
            if read and cap.set(cv2.CAP_PROP_POS_FRAMES, 0):
                found, _ = _read_at(cap, spread(read, max_frames))

        if not found:
            logger.error(
                "El video se abrió pero no se pudo decodificar ningún fotograma "
                "(leídos %d). Códec de video probablemente no soportado.", read,
            )
        else:
            logger.info("Extraídos %d fotogramas, del %d al %d", len(found), found[0][0], found[-1][0])
        return [(_to_pil(frame), round(index / fps, 1) if fps > 0 else None) for index, frame in found]


def extract_clip(video_bytes: bytes, count: int = 31) -> list[Image.Image]:
    """Primeros `count` fotogramas CONSECUTIVOS (los pide el detector temporal)."""
    with _opened_video(video_bytes) as cap:
        return [_to_pil(frame) for _, frame in _read_at(cap, range(count))[0]] if cap.isOpened() else []
