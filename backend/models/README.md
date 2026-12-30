# Modelos Y Procedimiento De Determinación

Este documento describe, paso a paso, cómo CertiFace determina si un video es **real** o
**falso**, y cataloga cada modelo de este directorio con su **Nombre Estándar** — formato de
escritura con mayúscula inicial en cada palabra —, la forma canónica de referirse a ellos en
documentación, informes periciales y comunicación del equipo. Solo se analizan videos.

---

## Catálogo De Modelos

| Nombre Estándar | Clave API | Etiqueta | Modelo | Qué Mira | Archivo | Licencia |
|---|---|---|---|---|---|---|
| **Detector Facial YuNet** | — | — | YuNet (ONNX) | Localiza el rostro más grande y sus cinco puntos | `Detector_Facial_YuNet.onnx` (227 KB) | MIT |
| **Detector De Rostro Manipulado** | `face_forgery` | ROSTRO | [GenD](https://github.com/yermandy/GenD) (WACV 2026), PE-Core-L | Intercambio o reanimación: 12 rostros alineados | `Detector_De_Rostro_Manipulado.safetensors` (1,3 GB) | MIT |
| **Detector De Rostro Sintético** | `face_synthesis` | ROSTRO SINTÉTICO | [TwinD](https://github.com/yermandy/TwinD) (2026), PE-Core-L | Rostros generados por completo: los mismos 12 | `Detector_De_Rostro_Sintetico.safetensors` (1,3 GB) | CC BY-NC 4.0, acceso con cuenta |
| **Detector De Contenido Generado** | `content_generated` | CONTENIDO GENERADO | Rama de contenido de [CaDet](https://github.com/showlab/vae-rhythm) (2026), DINOv3 ViT-L | Rasgos de los generadores en 8 fotogramas de un segundo, en el centro del video | `Detector_De_Contenido_Generado.safetensors` (1,2 GB) | MIT + [licencia de DINOv3](https://ai.meta.com/resources/models-and-libraries/dinov3-license/) |
| **Detector De Labios Y Voz** | `lip_sync` | LABIOS Y VOZ | [SyncNet](https://www.robots.ox.ac.uk/~vgg/software/lipsync/) (Oxford VGG) | Si la boca acompaña a la voz: el tramo de 8 segundos con más voz | `Detector_De_Labios_Y_Voz.safetensors` (55 MB) | MIT |
| **Sonda De Escena Generada** | `scene_generated` | ESCENA | SigLIP2-SO400M + DINOv2-L | Generación en el encuadre completo: 3 encuadres | `Sonda_De_Escena_Generada/` (2,9 GB) | MIT |

Las claves aparecen en `models` (la señal de cada detector) y en `explanation.weights` (la
ponderación del mapa de calor).

> ⚠️ **Los pesos de los cinco detectores no se versionan en git** (GitHub limita los archivos
> a 100 MB). En un clon nuevo, reconstrúyelos desde `backend/` con
> `python scripts/fetch_models.py`: descarga siempre la misma revisión de cada fuente. TwinD
> exige aceptar antes [sus condiciones](https://huggingface.co/yermandy/TwinD) y ejecutar
> `hf auth login`.

Todos se guardan en `safetensors` (solo tensores, sin código) y se usan mapeados desde el
disco: no se copian en memoria. No hay descargas mientras se analiza.

## Análisis Multimodal: Labios Y Voz

Cuatro detectores miran solo la imagen. El **Detector De Labios Y Voz** compara la imagen con el
audio: lleva la boca y la voz a un mismo espacio y busca en qué desfase encajan. Si son la misma
escena, uno encaja mucho mejor que los demás; esa ventaja es la **confianza**.

- **Lo que pesa es el desajuste.** Desde una confianza de 3 (el corte habitual en la literatura para
  dar un video por sincronizado) la lectura es 0. Que los labios encajen no prueba que el video
  sea auténtico, porque los avatares modernos van mejor sincronizados que muchas personas reales, y
  por eso apenas influye: mueve una probabilidad del 50 % al 43 %. Un desajuste total la lleva al 83 %.
- **Sin voz no opina.** Hace falta voz en el 60 % del tramo. Un video mudo se dictamina con el
  resto, como uno sin rostro.
- **Un doblaje, una voz en off o un audio desplazado también desajustan los labios.** Cuando la
  señal es clara, `caveat` se lo recuerda al perito.

**Qué aporta.** Ayuda en los videos de redes sociales, donde la AUC del conjunto sube de 0,90 a
0,93. No distingue a los avatares animados con voz (AUC propia de 0,45, como el azar). En los 400
videos juntos la mejora es pequeña y queda dentro del margen de error: AUC de 0,885 a 0,893 y 16 → 13
auténticos condenados. Se mantiene porque es la única señal que relaciona imagen y audio.

**Alternativas revisadas (diciembre de 2026).** [HAVIC](https://arxiv.org/abs/2603.23960) (CVPR 2026)
se descartó: sus autores confirman que los pesos publicados no son los del artículo.
[PE-AV](https://arxiv.org/abs/2512.19687) (Meta, 2026) queda sin medir.

## Contenido Generado: Por Qué Solo Una Rama De CaDet

CaDet combina dos modelos: uno mira el **contenido** de cada fotograma y otro el **ritmo** con que
los generadores los decodifican. Hasta el 30/12/2026 se usaban los dos, al comienzo del video. En los
400 videos, el ritmo resultó poco fiable: la recompresión de las redes sociales lo altera en
auténticos y manipulados por igual, y con el generador ditto se invierte (AUC 0,08).

| Con los cinco detectores | AUC | Se pronuncia en | Acierta |
|---|---|---|---|
| Las dos ramas, 4 momentos | 0,878 | 58,8 % | 89,8 % |
| Solo contenido, 4 momentos | 0,897 | 68,0 % | 90,4 % |
| **Solo contenido, 1 momento** | **0,893** | **68,5 %** | **90,5 %** |

Un momento basta, y prescindir de la otra rama reduce a la mitad el coste de este detector. Esta
versión se eligió comparando unas cinco variantes con estos mismos videos: conviene confirmarla con
videos nuevos.

## Fusión Calibrada

El dictamen lo da `models/fusion.json`: los pesos y umbrales aprendidos de 400 videos
etiquetados (200 auténticos y 200 manipulados, 2026-12-30).

| Sobre los mismos 400 videos | Regla original | 4 detectores (28/12) | **5 detectores (30/12)** |
|---|---|---|---|
| Aciertos cuando se pronuncia | 70,7 % | 89,5 % | **90,5 %** (IC 95 %: 86,9–93,7) |
| Videos en que se pronuncia | 64,7 % | 52,3 % | **68,5 %** (63,3–73,2) |
| Auténticos condenados | 63 de 200 | 12 de 200 | 13 de 200 |
| Manipulados certificados como auténticos | 13 de 200 | 10 de 200 | 13 de 200 |
| AUC | — | 0,868 | **0,893** (0,858–0,925) |

El resto queda en **INDICIOS**: solo se pronuncia donde alcanza un 90 % de precisión. Frente a la
versión de cuatro detectores, se pronuncia en más videos (+16 puntos; IC 95 %: 12–21) con la misma
precisión (+1 punto; de −2 a +4). La regla original se recalculó sin su salvaguarda GAN, que no se
midió: con ella certificaría como mucho lo mismo.

**Límites conocidos.** Los falsos recientes proceden de cinco generadores y 13 personas.
Con un generador que no vio al ajustarse rinde de forma desigual: AUC de 0,59 (ditto) a
0,98 (SoulX FlashHead Lite). De los 22 videos de ditto, 7 se dan por auténticos. Conviene recalibrar
cuando haya generadores nuevos.

**Cómo se calibra** (en un equipo con los videos; usa la GPU si hay; [guía paso a paso](../README.md)):

```bash
python scripts/fetch_models.py                   # una vez
python -m scripts.evaluate_videos --data RUTA    # RUTA contiene Real/ y Fake/
```

Produce en `resultados_eval/` las lecturas crudas (`senales.jsonl`), las métricas
(`resumen.json`), el dictamen de cada video (`predicciones.csv`) y el ajuste
(`fusion.json`). Para probar otra combinación o precisión basta `scripts.fit_fusion`, sin
modelos. El ajuste vigente se obtuvo así:

```bash
python -m scripts.fit_fusion --senales resultados_eval/senales.jsonl --manifiesto manifiesto.csv
```

El manifiesto (`sha256`, `persona`) impide que una persona esté a la vez en el ajuste y en
la prueba. Copia el `fusion.json` resultante a `models/`.

**Qué significan las métricas.** Salen de una validación cruzada anidada: a cada video
lo juzga un ajuste que no lo vio (ni a su protagonista), ni para los pesos ni para los umbrales. Son las que
deben citarse. Evaluar después `fusion.json` sobre esos mismos videos da cifras
infladas; para una prueba independiente hacen falta videos nuevos.

**Uso en publicaciones.** SyncNet pide citar a Chung y Zisserman, *Out of time: automated lip sync
in the wild* (2016). DINOv3 obliga a reconocer su uso; TwinD exige citar a sus autores
y, como sus derivados, no admite uso comercial.

---

## Enlaces De Origen

| Nombre Estándar | Origen | Transformación aplicada |
|---|---|---|
| **Detector Facial YuNet** | [opencv/opencv_zoo — face_detection_yunet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) (`face_detection_yunet_2023mar.onnx`) | Ninguna |
| **Detector De Rostro Manipulado** | [yermandy/GenD_PE_L](https://huggingface.co/yermandy/GenD_PE_L) | Ninguna |
| **Detector De Rostro Sintético** | [yermandy/TwinD](https://huggingface.co/yermandy/TwinD) | Ninguna |
| **Detector De Contenido Generado** | [Jack97/CaDet](https://huggingface.co/Jack97/CaDet) (`semantic_path`) sobre [DINOv3 ViT-L](https://huggingface.co/timm/vit_large_patch16_dinov3.lvd1689m) | Adaptador fusionado en el backbone |
| **Detector De Labios Y Voz** | [syncnet_v2.model](https://www.robots.ox.ac.uk/~vgg/software/lipsync/data/syncnet_v2.model), de [syncnet_python](https://github.com/joonson/syncnet_python) | Convertido a `safetensors`; se verifica su SHA-256 |
| **Sonda De Escena Generada** | [Bombek1/ai-image-detector-siglip-dinov2](https://huggingface.co/Bombek1/ai-image-detector-siglip-dinov2) | LoRA fusionados en los backbones, en fp32 |

---

## Procedimiento De Determinación

```mermaid
flowchart TD
    A[Video recibido] --> B[24 fotogramas repartidos<br/>con marca de tiempo]
    A --> C[8 fotogramas de un segundo<br/>en el centro]
    A --> S[Audio y tramo<br/>con más voz]
    B --> Y[Detector Facial YuNet<br/>localiza y endereza el rostro]
    Y --> D1[Rostro Manipulado<br/>media de 12 rostros]
    Y --> D2[Rostro Sintético<br/>media de 12 rostros]
    B --> D4[Escena Generada<br/>mediana de 3 encuadres]
    C --> D3[Contenido Generado<br/>media de 8 fotogramas]
    S --> D5[Labios y Voz<br/>desajuste en 8 segundos]
    D1 --> F{Fusión calibrada<br/>probabilidad conjunta}
    D2 --> F
    D3 --> F
    D4 --> F
    D5 --> F
    F -- "≥ fake_above" --> G[MANIPULADO]
    F -- "≤ real_below" --> I[REAL]
    F -- "entre ambos" --> J[INDICIOS<br/>con nota para el perito]
```

### Paso 1 — Ingesta Y Extracción

El archivo se valida (MP4, MOV, AVI, MKV o WebM; ≤ 10 MB). Cualquier otro formato se rechaza
con HTTP 415, y una fotografía declarada como video, con 422. Se extraen hasta **24
fotogramas** repartidos por toda la línea de tiempo, con su marca de tiempo, y un segundo del
centro para el Detector De Contenido Generado. Si OpenCV no puede decodificar el video,
el análisis se detiene con HTTP 422: nunca se dictamina sobre material ilegible.

> **Cadena de custodia.** La aplicación web calcula la huella SHA-256 del material y la
> contrasta con la que el perito anotó al recibirlo (ver el README raíz). Una discrepancia
> queda escrita en el dictamen, pero el procedimiento que sigue es el mismo.

### Paso 2 — Localización Del Rostro

El **Detector Facial YuNet** localiza el rostro más grande de cada fotograma. Con sus cinco
puntos se endereza y encuadra igual que en el entrenamiento de los detectores faciales. Si
ningún fotograma tiene rostro, esos detectores no opinan y el dictamen lo advierte.

### Paso 3 — Lectura De Los Detectores

Cada detector entrega sus lecturas y se resumen en una señal por video: la **media** en los
faciales y el de contenido, y la **mediana** en la escena, que prefiere los encuadres que el rostro no
domina. El de labios y voz da una sola lectura.
Si uno falla, el análisis continúa sin él y el dictamen lo dice.

### Paso 4 — Dictamen

Las señales se tipifican y se suman con los pesos de `fusion.json`. Ningún peso es negativo,
una señal ausente no suma ni resta y ninguna lectura cuenta más allá de tres desviaciones.

| Sello | Valor API | Cuándo |
|---|---|---|
| **MANIPULADO** (naranja) | `Fake` | La probabilidad conjunta alcanza `fake_above` (0,625) |
| **REAL** (moss) | `Real` | No supera `real_below` (0,192) |
| **INDICIOS** (ámbar) | `Suspect` | Entre ambos: el sistema no alcanza la precisión exigida y decide el perito. `caveat` explica la reserva |

El dictamen incluye la señal de cada detector (la más alta, marcada con ▸), la puntuación por
fotograma (`frame_scores`) y, salvo en los videos dados por auténticos, los **momentos
sospechosos** (`suspicious_seconds`, lecturas de rostro por encima de 0,6).

### Paso 5 — Mapa De Calor Explicativo (EigenCAM)

Hay **un mapa por cada fotograma que leyó el detector guía** (12, el facial), coloreado con la
señal de su instante, y un **destacado** con el detector que más pesa en ese video. Se
implementa en `backend/app/explain.py`.

**Método.** EigenCAM: primer componente principal de los últimos tokens de parche de cada
detector, sin gradientes. Se dibuja con las activaciones guardadas durante el análisis, sin
una segunda pasada. El Detector De Contenido Generado y el de Labios Y Voz no tienen mapa: leen un
tramo del video, no los fotogramas que se ilustran.

**Fusión.** Cada mapa se sitúa sobre el fotograma completo y se combinan por **máximo
ponderado por píxel**, con wᵢ = señal de cada detector:

    fusionado(x) = maxᵢ( wᵢ · camᵢ(x) )

**Presentación forense.** La evidencia se convierte a escala de grises
atenuada, de modo que **todo color en el mapa es señal**, nunca color propio
de la imagen. El color codifica la intensidad absoluta con la **escala de
riesgo verde → amarillo → naranja → rojo**: un material auténtico muestra
zonas de atención verdes y suaves; uno manipulado, núcleos rojos. Se
muestran **todas** las zonas de atención (el mapa se suaviza en manchas
orgánicas y solo se descarta el ruido puntual sin área mínima), en degradado
continuo, sin contornos duros; el CAM de escena recibe además un difuminado
agresivo que lava su moteado característico. Recuadro naranja en el rostro
analizado.

La zona se dibuja **siempre que haya atención, por débil que sea la señal**:
lo que cambia con la intensidad es el color (y algo la opacidad), no la
existencia del mapa. Esto es deliberado — un suelo de intensidad alto dejaba
los fotogramas auténticos en gris, sin una sola mancha, y el perito no podía
distinguir «riesgo bajo» de «el mapa no funciona». Que un material auténtico
salga en verde **es** el resultado correcto.

El resultado viaja en el campo `explanation` de la respuesta: el destacado
(JPEG base64, lado ≤ 720 px) más `frames[]`, un mapa por fotograma analizado
(lado ≤ 640 px) con su segundo, su señal y sus ponderaciones. La interfaz
muestra el destacado en grande y la tira completa debajo, recorrible. Un
fallo del mapa —de uno o de todos— nunca afecta al veredicto.

---

## Modelos Retirados

Se retiraron el 2026-12-28, junto con el análisis de fotografías, salvo el Detector Temporal
(2026-12-30). Los informes ya emitidos conservan sus nombres.

| Nombre Estándar | Clave API | Modelo | Motivo |
|---|---|---|---|
| **Detector De Síntesis GAN** | `synthesis_gan` | EfficientNet-B0, entrenamiento propio sobre [140k Real and Fake Faces](https://www.kaggle.com/datasets/xhlulu/140k-real-and-fake-faces) (StyleGAN) | No separaba en video de redes sociales |
| **Detector De Face Swap** | `faceswap_dfdc` | EfficientNet-B7, [ganador del DFDC](https://github.com/selimsef/dfdc_deepfake_challenge) (2020) | Rinde como el azar en los 400 videos (AUC 0,51) |
| **Detector De Difusión Facial** | `diffusion_modern` | [SigLIP2 base](https://huggingface.co/prithivMLmods/deepfake-detector-model-v1) | Puntuaba más alto lo auténtico: los filtros y la recompresión imitan su firma |
| **Detector Temporal** | `temporal_trace` | [CaDet](https://github.com/showlab/vae-rhythm) completo (2026) | La recompresión altera el ritmo que busca. Queda su rama de contenido, como Detector De Contenido Generado |
| **Detector De Video Generado** | `video_generated` | [WaveRep](https://github.com/grip-unina/WaveRep-SyntheticVideoDetection) (NeurIPS 2025) | No mejora el conjunto |

Los pesos del Detector De Síntesis GAN, de entrenamiento propio, siguen en el historial de
git (commit `47f51e0`).

---

## Límites Declarados

Cada detector conoce su familia y su época: un generador que ninguno vio puede quedar en la
zona intermedia o escapar. Los tres sellos evitan que la incertidumbre se presente como
certeza: cuando el sistema no alcanza la precisión exigida, lo dice (**INDICIOS**) y entrega
las métricas para que decida el perito.
