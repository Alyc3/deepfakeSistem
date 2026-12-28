import logging
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from app.fusion import MOMENTS, spread

logger = logging.getLogger("certiface.preprocessing")

CLIP = 31   # fotogramas consecutivos que abarca un momento del detector temporal

# Detector de rostros YuNet (DNN). OpenCV 5 eliminó el clásico
# CascadeClassifier, así que la detección usa este modelo ONNX, que además es
# bastante más robusto con poses y tamaños variados. La ruta es relativa a
# este archivo para no depender del directorio de trabajo.
_YUNET_PATH = Path(__file__).resolve().parent.parent / "models" / "Detector_Facial_YuNet.onnx"
_detector = cv2.FaceDetectorYN.create(
    str(_YUNET_PATH), "", (320, 320), score_threshold=0.6
)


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
    """({índice: fotograma BGR} de las posiciones pedidas, cuántos se leyeron).

    grab() salta los fotogramas que no interesan; retrieve() solo convierte los pedidos.
    """
    wanted, found, count = set(targets), {}, 0
    last = max(wanted, default=-1)
    while count <= last and cap.grab():
        if count in wanted:
            ok, frame = cap.retrieve()
            if not ok:
                break
            found[count] = frame
        count += 1
    return found, count


def moment_indices(total: int, moments: int) -> list[list[int]]:
    """Los 8 fotogramas que lee el detector temporal en cada momento, de un video de `total`.

    Un momento son CLIP fotogramas consecutivos, de los que toma uno de cada cuatro. El primero
    empieza con el video y los demás se reparten sin solaparse: un video corto da menos momentos.
    """
    if total <= 0:
        return []
    moments = max(1, min(moments, total // CLIP))
    offsets = list(range(0, min(total, CLIP), 2))
    offsets = [offsets[i] for i in np.round(np.linspace(0, len(offsets) - 1, 16)).astype(int)][::2]
    return [[total * k // moments + offset for offset in offsets] for k in range(moments)]


def read_video(video_bytes: bytes, max_frames: int = 24, moments: int = MOMENTS):
    """(fotogramas, momentos) del video, en una sola pasada.

    fotogramas: hasta max_frames (imagen PIL en RGB, segundo o None si no hay fps), repartidos
    por TODO el video. momentos: (8 imágenes, segundo) para el detector temporal. Ambas listas
    van vacías si OpenCV no pudo abrir o decodificar el video.

    La duración declarada no es fiable: los .webm de mensajería no la traen y otros
    contenedores exageran. Si falta o no se alcanza, se cuentan los fotogramas de verdad y se
    vuelve a muestrear, para no dictaminar mirando solo el comienzo.
    """
    with _opened_video(video_bytes) as cap:
        if not cap.isOpened():
            logger.error(
                "OpenCV no pudo abrir el video (%d bytes). "
                "Posible códec o contenedor no soportado.",
                len(video_bytes),
            )
            return [], []

        declared = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = cap.get(cv2.CAP_PROP_FPS)
        logger.info(
            "Video abierto: %d bytes, %dx%d, %.1f fps, %d fotogramas declarados",
            len(video_bytes), int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
            int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)), fps, declared,
        )

        def sample(total):
            spaced, clips = spread(total, max_frames), moment_indices(total, moments)
            found, read = _read_at(cap, {*spaced, *(i for clip in clips for i in clip)})
            complete = len(found) == len({*spaced, *(i for clip in clips for i in clip)})
            return spaced, clips, found, read, complete

        spaced, clips, found, read, complete = sample(max(declared, 0))
        if declared <= 0 or not complete:
            if declared <= 0:
                while cap.grab():
                    read += 1
            if read and cap.set(cv2.CAP_PROP_POS_FRAMES, 0):
                spaced, clips, found, _, _ = sample(read)

        if not found:
            logger.error(
                "El video se abrió pero no se pudo decodificar ningún fotograma "
                "(leídos %d). Códec de video probablemente no soportado.", read,
            )
        images = {index: _to_pil(frame) for index, frame in found.items()}

        def second(index):
            return round(index / fps, 1) if fps > 0 else None
        return ([(images[i], second(i)) for i in spaced if i in images],
                [([images[i] for i in clip if i in images], second(clip[0])) for clip in clips if clip[0] in images])
