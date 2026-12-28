"""Mapa de calor explicativo: dónde miró cada detector y con cuánta fuerza.

Cada detector aporta su mapa de atención (EigenCAM: primer componente principal de sus
últimos tokens de parche, sin gradientes ni dependencias externas), ya situado sobre el
fotograma completo (video_analysis). Los mapas se fusionan por MÁXIMO ponderado por la
señal de cada detector en ese fotograma:

    fusionado(x) = maxᵢ( wᵢ · camᵢ(x) )

de modo que cada punto muestra la evidencia del detector más fuerte en él, sin que un
promedio la diluya. El valor resultante es lo que colorea la escala de riesgo (verde →
amarillo → naranja → rojo): un material auténtico produce zonas verdes y uno manipulado,
núcleos rojos.

Se produce un mapa por cada fotograma que leyó el detector guía, con las activaciones
guardadas durante el análisis: no hay una segunda pasada de inferencia.

Un fallo en cualquier punto de este módulo degrada a "sin mapa": jamás debe
afectar al veredicto.
"""

import base64

import cv2
import numpy as np
import torch
from PIL import Image

MAX_SIDE = 720          # lado mayor del mapa destacado
JPEG_QUALITY = 82
# Los de la tira van algo más pequeños: viajan todos en la misma respuesta.
FRAME_MAX_SIDE = 640
FRAME_JPEG_QUALITY = 80

# Presentación: la evidencia va en escala de grises y el color queda
# reservado en exclusiva para la señal. El color codifica la INTENSIDAD
# ABSOLUTA con la escala clásica de riesgo (verde → amarillo → naranja →
# rojo): en material auténtico las zonas de atención salen verdes (riesgo
# bajo); en manipulado, con núcleos rojos. Se muestran TODAS las zonas de
# atención en degradado continuo, sin contornos duros.
#
# El mapa se pinta SIEMPRE que haya atención, por débil que sea la señal: un
# fotograma auténtico debe verse en verde suave, no en gris. (Un suelo alto
# dejaba el fotograma sin una sola mancha de color y parecía que el mapa no
# funcionaba.) DRAW_FLOOR queda como último filtro de ruido numérico.
GRAY_DIM = 0.8          # atenuación del fondo gris (resalta el color)
DRAW_FLOOR = 0.01       # pico absoluto mínimo para pintar algo
ZONE_LEVEL = 0.25       # fracción del pico que define una zona de atención
MIN_ZONE_AREA = 0.004   # área mínima de una zona (fracción del encuadre)
SMOOTH_FRACTION = 0.02  # suavizado del CAM, en fracción del lado mayor
ALPHA_MIN = 0.3         # opacidad de las zonas más débiles (verdes)
ALPHA_MAX = 0.72        # opacidad de los núcleos más intensos (rojos)
# Intensidad a partir de la cual la opacidad ya es máxima. Con la señal
# absoluta como referencia, un perito al 60 % ya pinta con toda su fuerza.
ALPHA_FULL_AT = 0.6

# BGR de --hot-orange (#eb4604), el color de manipulación de la interfaz.
_BBOX_COLOR = (4, 70, 235)


def _risk_lut() -> np.ndarray:
    """LUT 256×3 BGR verde→amarillo→naranja→rojo (escala de riesgo)."""
    stops = [
        (0.00, (0, 170, 0)),      # verde
        (0.40, (0, 220, 255)),    # amarillo
        (0.70, (0, 140, 255)),    # naranja
        (1.00, (0, 0, 230)),      # rojo
    ]
    lut = np.zeros((256, 1, 3), dtype=np.uint8)
    for i in range(256):
        t = i / 255.0
        for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
            if t0 <= t <= t1:
                f = (t - t0) / (t1 - t0) if t1 > t0 else 0.0
                lut[i, 0] = [round(a + (b - a) * f) for a, b in zip(c0, c1)]
                break
    return lut


_RISK_LUT = _risk_lut()


def eigencam(activations: torch.Tensor):
    """Primer componente principal de las activaciones → mapa [H, W] en 0-1.

    EigenCAM no usa gradientes: proyecta las activaciones [C, H, W] sobre su
    primera dirección principal (SVD), lo que resalta las regiones que más
    excitan a la capa. El signo del SVD es arbitrario: se voltea para que
    domine la magnitud positiva antes del ReLU.
    """
    a = activations.detach().float().cpu().numpy()
    channels = a.shape[0]
    height, width = a.shape[1], a.shape[2]

    flat = a.reshape(channels, -1).T.astype(np.float64)   # [H·W, C]
    flat -= flat.mean(axis=0, keepdims=True)
    # La proyección sobre la primera dirección principal es U[:, 0]·S[0]: el vector
    # propio dominante de la matriz de Gram [H·W, H·W] la da sin la SVD completa.
    # Mucho más barato cuando hay más canales que posiciones.
    eigenvalues, eigenvectors = np.linalg.eigh(flat @ flat.T)

    proj = eigenvectors[:, -1] * np.sqrt(max(eigenvalues[-1], 0.0))   # [H·W]
    if abs(proj.min()) > abs(proj.max()):
        proj = -proj
    proj = np.maximum(proj, 0)
    peak = proj.max()
    if peak < 1e-8:
        return np.zeros((height, width), dtype=np.float32)
    return (proj / peak).reshape(height, width).astype(np.float32)


def _attention_zones(fused: np.ndarray, width: int, height: int):
    """Aísla TODAS las zonas de atención del mapa fusionado.

    1) Suavizado gaussiano (~2 % del lado): funde el CAM en manchas
       orgánicas de mapa de calor, sin escalones.
    2) Componentes conexas sobre ZONE_LEVEL (relativo a la estructura del
       mapa): toda zona con área mínima sobrevive — solo se descarta el
       ruido puntual demasiado pequeño para ser una región.
    3) La máscara de zonas se difumina para que el color muera en degradado.

    Devuelve `(valor, presencia)`: el mapa de intensidad ABSOLUTA (0-1, lo
    que colorea la escala de riesgo) y la máscara suavizada de pertenencia
    (0-1, lo que decide cuánto se ve). Separarlos es lo que permite que una
    señal débil se pinte igual de nítida, solo que en verde. `(None, None)`
    si no hay ninguna zona.
    """
    k = max(int(max(width, height) * SMOOTH_FRACTION) | 1, 5)  # kernel impar
    smooth = cv2.GaussianBlur(fused, (k, k), 0)
    top = float(smooth.max())
    if top < 1e-8:
        return None, None
    structure = smooth / top

    mask = (structure >= ZONE_LEVEL).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    min_area = MIN_ZONE_AREA * width * height
    keep = [i for i in range(1, count) if stats[i, cv2.CC_STAT_AREA] >= min_area]
    if not keep:
        return None, None

    zone_mask = np.isin(labels, keep).astype(np.float32)
    soft = cv2.GaussianBlur(zone_mask, (k, k), 0)
    # La presencia combina la pertenencia a la zona con la estructura interna
    # del mapa: el color es pleno en el núcleo y se apaga hacia el borde.
    presence = np.clip(soft * structure, 0.0, 1.0).astype(np.float32)
    return smooth.astype(np.float32), presence


def build_explanation(frame: Image.Image, bbox, cams: dict, weights: dict, second=None,
                      max_side=MAX_SIDE, quality=JPEG_QUALITY):
    """Mapa de calor fusionado sobre el fotograma completo (campo `explanation`), o None.

    bbox: caja facial (x0, y0, x1, y1) en píxeles del fotograma. cams: mapa 0-1 de cada
    detector sobre el encuadre completo ({clave: [alto, ancho]}). weights: señal de esos
    mismos detectores.
    """
    if not cams:
        return None
    width, height = frame.size
    x0, y0, x1, y1 = (int(v) for v in bbox)

    # Fusión por MÁXIMO ponderado por píxel: cada punto muestra la evidencia
    # del detector más fuerte en ese punto (wᵢ · camᵢ), sin que el promedio
    # diluya la intensidad — un perito al 95 % pinta rojo aunque los demás
    # callen. El valor resultante es probabilidad absoluta (0-1): es lo que
    # colorea la escala de riesgo.
    fused = np.zeros((height, width), dtype=np.float32)
    for k in cams:
        fused = np.maximum(fused, np.clip(weights[k], 0.0, 1.0) * cams[k])

    # Limitar tamaño de salida.
    rgb = np.array(frame)
    if max(width, height) > max_side:
        s = max_side / max(width, height)
        out_w, out_h = int(width * s), int(height * s)
        rgb = cv2.resize(rgb, (out_w, out_h), interpolation=cv2.INTER_AREA)
        fused = cv2.resize(fused, (out_w, out_h), interpolation=cv2.INTER_LINEAR)
        x0, y0, x1, y1 = (int(v * s) for v in (x0, y0, x1, y1))
        width, height = out_w, out_h

    # --- Presentación forense: gris para la evidencia, color para la señal ---
    # 1) Fondo en escala de grises atenuada: cualquier color que se vea es
    #    señal de los detectores, nunca color propio de la imagen.
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    base = cv2.cvtColor((gray * GRAY_DIM).astype(np.uint8), cv2.COLOR_GRAY2BGR)
    out = base.copy()

    peak = float(fused.max())
    if peak >= DRAW_FLOOR:
        value, presence = _attention_zones(fused, width, height)
        if value is not None:
            # El color codifica la intensidad ABSOLUTA con la escala de
            # riesgo verde→amarillo→naranja→rojo: en un video auténtico las
            # zonas de atención salen verdes; en uno manipulado, rojas.
            index = (np.clip(value, 0.0, 1.0) * 255).astype(np.uint8)
            heat = cv2.applyColorMap(index, _RISK_LUT)
            # La zona se ve igual de nítida sea cual sea la señal —lo que
            # cambia es su color—, con el degradado en el borde y algo más
            # de cuerpo en los núcleos intensos.
            strength = ALPHA_MIN + (ALPHA_MAX - ALPHA_MIN) * np.clip(
                value / ALPHA_FULL_AT, 0.0, 1.0
            )
            alpha = (presence * strength)[..., None]
            out = (base * (1 - alpha) + heat * alpha).astype(np.uint8)

    # Recuadro facial, solo cuando hay una caja real (no el encuadre entero).
    if (x1 - x0) < width or (y1 - y0) < height:
        cv2.rectangle(out, (x0, y0), (x1, y1), _BBOX_COLOR, 2)

    ok, buffer = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        return None

    return {
        "image": "data:image/jpeg;base64," + base64.b64encode(buffer).decode("ascii"),
        "second": second,
        "weights": {k: round(float(weights[k]), 4) for k in cams},
        "width": width,
        "height": height,
    }
