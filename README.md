# CertiFace — Peritaje de Medios Digitales

> **Estado actual:** la web (Astro SSR) se publica en Render y el backend en una
> VM de Oracle Cloud, en <https://157-151-202-23.sslip.io>, con despliegue
> continuo desde GitHub Actions. La documentación de la API está en
> [`/docs`](https://157-151-202-23.sslip.io/docs) (ReDoc). Guías:
> [integración y acceso](docs/autenticacion.md),
> [despliegue del backend](docs/DESPLIEGUE_ORACLE.md) y
> [despliegue de la web](docs/DESPLIEGUE_RENDER.md).

> **Almacén forense:** originales, copias, reportes JSON, láminas y el informe
> PDF se preservan cifrados y sellados en R2. La inferencia siempre consume la
> copia de trabajo verificada; el original no entra al decodificador. Consulta
> [la implementación y operación del almacén](docs/ALMACEN_FORENSE_S3.md).

Sistema pericial para casos de **suplantación de identidad** (face swap y
deepfake), compuesto por una **API de inferencia en FastAPI** y una
**aplicación web responsive construida en Astro con arquitectura hexagonal**.
El perito incorpora un video con un rostro y el sistema emite un
dictamen preliminar — **REAL**, **MANIPULADO** o **INDICIOS** — con su confianza
porcentual.

La aplicación tiene landing, acceso gestionado por el servicio externo de
identidad y laboratorio de análisis. Se usa
igual desde un monitor de escritorio que desde una tableta o un teléfono: la
misma interfaz se reorganiza en una sola columna sin perder ninguna sección.
La identidad visual usa una paleta de negros cálidos, naranja (`#EB4604`,
manipulación/alerta) y verde moss (`#99A57D`, autenticidad), con tipografías
Chakra Petch e IBM Plex servidas por la propia aplicación.

**Autoría:** Alyce Maldonado

---

## Tabla de contenidos

1. [Arquitectura general](#arquitectura-general)
2. [Requisitos previos](#requisitos-previos)
3. [Puesta en marcha del backend](#puesta-en-marcha-del-backend)
4. [Puesta en marcha de la aplicación web](#puesta-en-marcha-de-la-aplicación-web)
5. [Construcción y despliegue](#construcción-y-despliegue)
6. [El modelo en detalle](#el-modelo-en-detalle)
7. [El backend en detalle](#el-backend-en-detalle)
8. [La aplicación web en detalle](#la-aplicación-web-en-detalle)
9. [Contrato de la API](#contrato-de-la-api)
10. [Limitaciones conocidas](#limitaciones-conocidas)
11. [Resolución de problemas](#resolución-de-problemas)

---

## Arquitectura general

Son una aplicación Astro SSR y una API FastAPI que se comunican por HTTP. El
servidor web funciona como BFF: mantiene la sesión HttpOnly y reenvía las
peticiones autenticadas al servicio de identidad y al backend forense. La
inferencia pesada se ejecuta en un worker Celery mediante Redis y la interfaz
consulta el `job_id` hasta obtener el resultado.

```
┌──────────────────────────────┐         ┌──────────────────────────────┐
│  Aplicación web (Astro)      │         │       Backend FastAPI        │
│  navegador del perito        │         │        (Python/PyTorch)      │
│                              │         │                              │
│  ┌────────────────────────┐  │         │  ┌────────────────────────┐  │
│  │ ui/       vistas y     │  │         │  │ main.py    rutas HTTP  │  │
│  │           controladores│  │         │  └───────────┬────────────┘  │
│  ├────────────────────────┤  │         │              │               │
│  │ application/ casos de  │  │  HTTP   │   ┌──────────┴──────────┐    │
│  │           uso + puertos│──┼────────►│   │ preprocessing.py    │    │
│  ├────────────────────────┤  │  POST   │   │ (fotogramas, YuNet) │    │
│  │ domain/   reglas del   │  │         │   └──────────┬──────────┘    │
│  │           peritaje     │  │  JSON   │   ┌──────────┴──────────┐    │
│  ├────────────────────────┤◄─┼─────────│   │ video_analysis.py   │    │
│  │ infrastructure/        │  │         │   │ 4 detectores+fusión │    │
│  │   fetch · localStorage │  │         │   └─────────────────────┘    │
│  └────────────────────────┘  │         │                              │
└──────────────────────────────┘         └──────────────────────────────┘
        ▲ dependencias siempre hacia dentro: ui → application → domain
```

**Estructura del repositorio:**

```
deepfakeSistem/
├── .github/workflows/backend.yml  # CI/CD: pruebas y despliegue en Oracle Cloud
├── backend/
│   ├── app/
│   │   ├── main.py            # Aplicación, ReDoc (/docs) y rutas de salud
│   │   ├── api_docs.py        # Textos de la documentación de la API
│   │   ├── video_analysis.py  # Orquestación: lecturas, dictamen y mapas
│   │   ├── fusion.py          # De las señales al dictamen (models/fusion.json)
│   │   ├── face_forgery_model.py   # Rostro manipulado (GenD) y sintético (TwinD)
│   │   ├── temporal_trace_model.py # Rastro temporal (CaDet)
│   │   ├── lip_sync_model.py  # Labios y voz: imagen y audio (SyncNet)
│   │   ├── scene_model.py     # Escena generada (SigLIP2 + DINOv2)
│   │   ├── detector_runtime.py # Carga de pesos mapeados desde el disco
│   │   ├── explain.py         # Mapa de calor explicativo (EigenCAM fusionado)
│   │   ├── preprocessing.py   # Fotogramas (OpenCV) y detección facial (YuNet)
│   │   ├── forensic_storage.py # Original, copia, reportes y manifiestos cifrados
│   │   ├── report_pdf.py      # Informe PDF de análisis y observaciones
│   │   ├── celery_app.py      # Broker/backend Celery sobre Redis
│   │   ├── tasks.py           # Worker de inferencia asíncrona
│   │   └── schemas.py         # Esquemas de entrada y de salida de la API
│   ├── deploy/oracle/         # setup.sh (VM nueva), deploy.sh (CI/CD), Compose y Caddy
│   ├── tests/                 # Pruebas (las ejecuta GitHub Actions)
│   ├── scripts/
│   │   ├── fetch_models.py    # Reconstruye los pesos no versionados
│   │   ├── evaluate_videos.py # Mide los detectores sobre videos etiquetados
│   │   ├── experimento_deteccion.py # Prueba completa de las mejoras (backend/README.md)
│   │   └── fit_fusion.py      # Ajusta la fusión y calcula sus métricas
│   ├── models/                # Ver models/README.md (catálogo y procedimiento)
│   │   ├── fusion.json                   # Pesos y umbrales calibrados
│   │   ├── Detector_Facial_YuNet.onnx    # Detección facial (227 KB)
│   │   ├── Detector_De_Rostro_Manipulado.safetensors  # 1,3 GB
│   │   ├── Detector_De_Rostro_Sintetico.safetensors   # 1,3 GB
│   │   ├── Detector_Temporal/            # 2,4 GB
│   │   ├── Detector_De_Labios_Y_Voz.safetensors       # 55 MB
│   │   └── Sonda_De_Escena_Generada/     # 2,9 GB
│   └── requirements.txt
└── web/                       # Aplicación web (Astro + TypeScript)
    ├── src/
    │   ├── domain/            # NÚCLEO — reglas del peritaje, sin navegador
    │   │   ├── verdict.ts     # Dictámenes, nombres de peritos, leyenda ▸
    │   │   ├── analysis.ts    # Contrato de la respuesta del backend
    │   │   ├── evidence.ts    # Admisión del material (MIME, 10 MB)
    │   │   ├── integrity.ts   # Cadena de custodia: huellas y su contraste
    │   │   ├── risk.ts        # Bandas de la escala de riesgo del mapa
    │   │   ├── checklist.ts   # Peritaje manual y aritmética del desempate
    │   │   ├── analyst.ts     # Sesión visible del perito
    │   │   ├── identity.ts    # Usuarios, roles, sesiones y auditoría
    │   │   ├── access.ts      # Secciones y permisos por rol
    │   │   └── case-record.ts # Registro de casos
    │   ├── application/       # CASOS DE USO Y PUERTOS
    │   │   ├── ports/         # Contratos: API, identidad, casos, huella
    │   │   └── use-cases/     # Analizar, verificar integridad, acceder, casos
    │   ├── infrastructure/    # ADAPTADORES — lo reemplazable
    │   │   ├── http/          # API pericial e identidad sobre fetch (hacia el BFF)
    │   │   ├── server/        # BFF: sesión, tokens, auth-service y motor forense
    │   │   ├── storage/       # localStorage / sessionStorage
    │   │   ├── crypto/        # Web Crypto: SHA-256 para custodia
    │   │   └── container.ts   # Raíz de composición (aquí se enchufa todo)
    │   ├── ui/                # ADAPTADOR DE ENTRADA — la interfaz
    │   │   ├── layouts/       # Envoltura del documento
    │   │   ├── components/    # Landing, acceso, espacio de trabajo (.astro)
    │   │   ├── styles/        # Tokens de la identidad CertiFace
    │   │   └── client/        # Controladores y presentadores (TypeScript)
    │   ├── pages/             # Rutas SSR y API del BFF (/api/identity, /api/forensics)
    │   └── middleware.ts      # Sesión, permisos, origen y cabeceras de seguridad
    ├── public/assets/
    │   ├── fonts/             # Chakra Petch + IBM Plex (OFL)
    │   ├── art/               # Retícula pericial e icono
    │   └── muestras/          # Muestras de ejemplo
    ├── astro.config.mjs
    ├── render-build.sh        # Build en Render (ver docs/DESPLIEGUE_RENDER.md)
    └── tsconfig.json          # Alias @domain, @application, @infrastructure, @ui
```

---

## Requisitos previos

| Componente | Requisito | Comprobación |
|---|---|---|
| Backend | Python 3.10 o superior | `python3 --version` |
| Aplicación web | Node.js 22.12 o superior (lo exige Astro 7) | `node --version` |
| Aplicación web | npm 9.6.5 o superior | `npm --version` |
| Uso | Un navegador moderno (Chrome, Firefox, Edge, Safari) | — |

No hace falta GPU: si no se detecta CUDA, PyTorch usa la CPU automáticamente
(y cada detector elige dispositivo según la VRAM libre). Tampoco hace
falta entrenar nada: los pesos se reconstruyen con `scripts/fetch_models.py`
(paso 4).

---

## Puesta en marcha del backend

> **Importante:** `uvicorn` debe lanzarse **desde el directorio `backend/`**.
> `app.main:app` se importa desde esa carpeta.

### 1. Crear el entorno virtual

```bash
cd backend
python3 -m venv .venv
```

### 2. Activarlo

| Shell / sistema | Comando |
|---|---|
| bash / zsh | `source .venv/bin/activate` |
| fish | `source .venv/bin/activate.fish` |
| Windows (PowerShell) | `.venv\Scripts\Activate.ps1` |
| Windows (CMD) | `.venv\Scripts\activate.bat` |

### 3. Instalar dependencias

```bash
pip install -r requirements.txt
```

Son los paquetes directos de la API, modelos, almacenamiento y ejecución
asíncrona: `fastapi`, `uvicorn[standard]`, `torch`,
`torchvision`, `pillow`, `opencv-python-headless`,
`python-multipart` (obligatorio para recibir `multipart/form-data`), `timm`,
`transformers`, `safetensors`, `av` (lee el audio de los videos), `celery[redis]` y
`reportlab` (los últimos permiten el worker Redis/Celery y el informe PDF). La descarga es
grande, principalmente por PyTorch y sus bibliotecas CUDA.

### 4. Descargar los pesos grandes

Los cinco detectores (~8 GB en total) **no se versionan en git** por el límite
de 100 MB por archivo de GitHub. Un script los descarga de sus fuentes oficiales y les aplica las
mismas conversiones documentadas:

```bash
python scripts/fetch_models.py
```

Es idempotente: lo ya descargado no se repite. El de rostro sintético (TwinD)
pide una cuenta de Hugging Face que haya aceptado
[sus condiciones](https://huggingface.co/yermandy/TwinD): ejecuta antes
`hf auth login`. El Detector Facial YuNet sí va en el repositorio.

### 5. (Opcional) Arrancar Redis y el worker de inferencia

**No es obligatorio.** Con `INFERENCE_MODE=auto` (el valor por defecto), si no
hay un worker conectado la propia API ejecuta los análisis en un hilo de fondo,
de uno en uno y con el mismo seguimiento de progreso. Así el equipo carga los
modelos una sola vez (un worker los carga otra vez: ~5 GB más de RAM). Con
`INFERENCE_MODE=local` ni siquiera se consulta Redis. El worker conviene cuando
la API y la inferencia deben vivir en máquinas distintas, o para que un
reinicio de la API no interrumpa un análisis en curso.

Para usar un worker, configura `CELERY_BROKER_URL` y `CELERY_RESULT_BACKEND` en `backend/.env`.
Puedes iniciar el Redis local incluido en el proyecto con:

```bash
docker compose -f docker-compose.inference.yml up -d redis
```

Después, desde `backend/`, arranca un worker:

```bash
celery -A app.celery_app.celery_app worker --loglevel=INFO --pool=solo
```

### 6. Arrancar el servidor

```bash
uvicorn app.main:app --reload
```

Queda escuchando en `http://127.0.0.1:8000`. Para exponerlo a otros equipos de
la red, añade `--host 0.0.0.0`.

### 7. Comprobar que responde

```bash
curl http://127.0.0.1:8000/health/live   # → {"status":"ok", ...}
```

La documentación de la API (ReDoc) está en `http://127.0.0.1:8000/docs`: cada
endpoint con su descripción, parámetros, respuestas y errores. El esquema
OpenAPI está en `/openapi.json`.

**Prueba directa desde la terminal** (todas las rutas de análisis exigen un
token del auth-service con permiso `laboratory`):

```bash
curl -i -H "Authorization: Bearer <token>" \
  -F "file=@video.mp4;type=video/mp4" http://127.0.0.1:8000/predict
```

---

## Puesta en marcha de la aplicación web

En **otra terminal**, con el backend ya en marcha:

```bash
cd web
cp .env.example .env   # y completa AUTH_INTERNAL_API_KEY
npm install            # requiere Node >= 22.23.4
npm run dev
```

Queda servida en `http://localhost:4321`. Para abrirla también desde otros
equipos de la red: `npm run dev -- --host`.

La web habla con el auth-service y con el motor forense desde su propio
servidor, con las variables de `web/.env` (ver `docs/autenticacion.md`). El
motor es `CERTIFACE_API_URL`: el backend de Oracle Cloud
(`https://157-151-202-23.sslip.io`), o `http://127.0.0.1:8000` si quieres usar
el backend de tu equipo.

> La huella SHA-256 de la cadena de custodia usa Web Crypto, que los
> navegadores solo ofrecen en **contextos seguros** (`localhost` o `https://`).

### Uso

1. En la landing, pulsa **Iniciar peritaje** e inicia sesión mediante el
   servicio central de identidad.
2. El laboratorio es un panel doble: a la **izquierda**, la cámara de
   evidencia con el material completo en su formato original (sin recortes),
   los controles y el registro de casos; a la **derecha**, el registro del
   análisis paso a paso y el dictamen. En pantallas estrechas las dos columnas
   se apilan en ese mismo orden. Arrastra un video o haz clic para abrir el
   selector del navegador.
3. Al incorporar el material se calcula su **huella SHA-256** y aparece el
   panel de **cadena de custodia**. Pega en él la huella que anotaste al
   recibir la evidencia: antes de cada análisis se recalcula sobre el archivo
   que se va a enviar y se contrasta. Si coinciden, el material es bit a bit
   el que se recibió; si no, el sistema detiene el envío. Sin huella de
   referencia el análisis puede continuar, con la integridad marcada como no verificada.
4. Pulsa **Ejecutar análisis**. La evidencia preservada se procesa en una copia
   de trabajo mediante Celery/Redis; la interfaz consulta el estado sin bloquearse.
   Al terminar,
   despliega cada etapa con sus datos reales — fotogramas, rostros, la señal
   de cada detector, los momentos sospechosos — y cierra con el dictamen.
5. El dictamen aparece como sello — **MANIPULADO** en naranja, **REAL** en
   moss o **INDICIOS** en ámbar — con su confianza y el desglose por modelo.
6. El resultado genera un **informe PDF** cifrado y sellado junto al reporte
   JSON y sus láminas. Bajo el dictamen aparece el **mapa de calor explicativo** (EigenCAM
   fusionado de los detectores): las zonas coloreadas son las regiones que
   sustentaron el veredicto, con la leyenda de ponderación por detector. El
   color va por intensidad en escala de riesgo — verde bajo, amarillo medio,
   naranja/rojo alto —, así que un material auténtico muestra zonas verdes.
   Hay **un mapa por cada fotograma leído** (12): debajo del grande se
   despliega la tira, cada uno con su segundo y su señal coloreada por riesgo,
   y el destacado (▸) es el de mayor señal. Clic en una miniatura para
   recorrerlos; clic en la imagen grande para ampliarla.
7. Si el dictamen queda en **INDICIOS**, se abre el **peritaje manual**: un
   checklist de seis observaciones (bordes del rostro, naturalidad de gestos,
   coherencia de iluminación, filtros, momentos sospechosos, origen del
   material) que respondes mirando la evidencia a la izquierda. Al emitir, el
   dictamen final combina tus respuestas con la señal de los modelos —la
   señal fuerte pesa doble— y queda asentado en el registro de casos como
   entrada de peritaje. Un empate técnico mantiene los INDICIOS.

El punto de color de la barra superior indica el estado del backend: moss en
línea, naranja fuera de línea, ámbar comprobando. Clic sobre el texto para
volver a comprobar.

---

## Construcción y despliegue

Desde `web/`:

| Comando | Resultado |
|---|---|
| `npm run dev` | Servidor de desarrollo con recarga en caliente (`:4321`) |
| `npm run build` | Aplicación SSR en `web/dist/` para ejecutar con Node |
| `npm start` | Ejecuta lo construido con las variables del entorno (Render) |
| `npm run serve` | Ejecuta lo construido leyendo `web/.env` |
| `npm run check` | Comprobación de tipos de todo el proyecto |
| `npm test` | Pruebas del BFF, la sesión y los adaptadores |

`npm run build` produce una aplicación SSR con el adaptador Node. No se debe
publicar `dist/client` como sitio estático independiente: la sesión HttpOnly y
el BFF viven en el servidor. El despliegue en Render (`render.yaml`,
`web/render-build.sh` y `web/.env.production`) está descrito en
[`docs/DESPLIEGUE_RENDER.md`](docs/DESPLIEGUE_RENDER.md).

El servidor web aplica CSP estricta (`connect-src 'self'`), `nosniff`,
`Referrer-Policy: no-referrer`, `X-Frame-Options: DENY` y HSTS en producción.

### Backend: Oracle Cloud + GitHub Actions

El backend corre en una VM `VM.Standard.A1.Flex` de Oracle Cloud (Always Free)
con Docker: un contenedor con la API, el worker Celery y Redis, y Caddy delante
para servir HTTPS. Cada push a `main` que toque `backend/` ejecuta el workflow
[`.github/workflows/backend.yml`](.github/workflows/backend.yml):

1. **Pruebas:** instala las dependencias y ejecuta `backend/tests`.
2. **Despliegue** (si pasan): copia `backend/` a la VM por SSH, reconstruye la
   imagen con `deploy/oracle/deploy.sh` y comprueba
   `https://157-151-202-23.sslip.io/health/live`.

La preparación de la VM, los secretos del repositorio y la operación diaria
están en [`docs/DESPLIEGUE_ORACLE.md`](docs/DESPLIEGUE_ORACLE.md).

---

## El modelo en detalle

> 📋 **Referencia canónica:** [backend/models/README.md](backend/models/README.md)
> documenta el procedimiento completo de determinación paso a paso (con
> diagrama de flujo) y el catálogo de modelos con su Nombre Estándar.

Solo se analizan **videos**, y el análisis es **multimodal**: cuatro detectores miran la imagen
y un quinto compara la imagen con el audio. El dictamen los combina con pesos y umbrales
aprendidos de videos etiquetados (`backend/models/fusion.json`):

| Detector | Clave API | Qué mira | Lecturas por video |
|---|---|---|---|
| **Rostro manipulado** (GenD) | `face_forgery` | Intercambio o reanimación del rostro | 12 rostros alineados |
| **Rostro sintético** (TwinD) | `face_synthesis` | Rostros generados por completo | Los mismos 12 rostros |
| **Rastro temporal** (CaDet) | `temporal_trace` | La cadencia que dejan los generadores entre fotogramas | 4 momentos de 1 segundo |
| **Labios y voz** (SyncNet) | `lip_sync` | Si el movimiento de la boca acompaña a la voz | El tramo de 8 segundos con más voz |
| **Escena generada** (SigLIP2 + DINOv2) | `scene_generated` | Rastros de generación en el encuadre completo | 3 encuadres |

> **Labios y voz está pendiente de calibrar.** Solo se ejecutan los detectores que tienen peso en
> `fusion.json`, y este lo recibirá con la [prueba completa](backend/README.md). Las cifras de
> abajo son las del ajuste vigente, con los otros cuatro.

La probabilidad conjunta decide: por encima de `fake_above` es **MANIPULADO**, por debajo
de `real_below` es **REAL** y, entre ambos umbrales, **INDICIOS**: el sistema solo se
pronuncia donde alcanza el 90 % de precisión sobre los videos de calibración. En ellos,
acierta el 89,5 % de las veces en que se pronuncia (IC 95 %: 84,7–93,5) y lo hace en el
52,3 % de los videos.

Los modelos anteriores (síntesis GAN, face swap de DFDC, difusión facial) y el análisis de
fotografías se retiraron el 2026-12-28; el motivo y las mediciones están en
[backend/models/README.md](backend/models/README.md#modelos-retirados).

**Calibrar de nuevo** (en un equipo con los videos, desde `backend/`):

```bash
python -m scripts.evaluate_videos --data RUTA    # RUTA contiene Real/ y Fake/
```

La prueba completa de las mejoras en curso, paso a paso y con las órdenes para copiar, está en
[backend/README.md](backend/README.md).

---

## El backend en detalle

### Módulos de la API

| Módulo | Responsabilidad |
|---|---|
| `main.py` | Crea la aplicación, la documentación ReDoc, los middlewares (registro, CORS, límite de subida) y las rutas de salud |
| `api_docs.py` | Descripción general de la API, grupos de endpoints y errores documentados |
| `schemas.py` | Esquemas de entrada (validación) y de salida (documentación) |
| `identity.py`, `identity_routes.py` | Validación del token en el auth-service, permisos por rol y pasarela de usuarios y roles |
| `forensic_routes.py` | Expedientes, ingesta, análisis, trabajos, informes, descargas y custodia |
| `forensic_workflow.py` | Preservación de la evidencia, inferencia y archivo del resultado y el PDF |
| `tasks.py`, `local_jobs.py` | Ejecución del análisis en el worker Celery o en la propia API |
| `storage/` | Cifrado, firma de manifiestos y almacén de objetos (R2 o local) |

Solo se admiten videos: la API rechaza con `415` cualquier otro **`content_type`**
(`forensic_workflow.read_upload`) y con `422` una fotografía enviada como si fuera
video. Por eso la web envía el MIME correcto: el navegador deja vacío el tipo de varios contenedores de video, así
que el MIME se deduce de la extensión (`web/src/domain/evidence.ts`).

El navegador llama al BFF Astro en el mismo origen. El backend mantiene CORS
configurable mediante `ALLOWED_ORIGINS`; no se deben usar orígenes abiertos en
producción.

### `video_analysis.py` y `fusion.py` — lecturas y dictamen

`measure` pasa el video por los detectores y anota sus lecturas crudas; `predict` las
convierte en dictamen, señales comparables y mapas de calor. La evaluación usa el mismo
`measure` que producción. `fusion.py` no depende de los modelos: tipifica cada señal, la
combina con los pesos de `models/fusion.json` y aplica los dos umbrales. Una señal ausente
(video sin rostro) no suma ni resta, y un detector que falla no detiene el análisis: el
dictamen lo advierte.

La respuesta expone `models` (señal de cada detector, de 0 a 1), `raw_signals`,
`frame_scores` y `suspicious_seconds`: la trazabilidad de dónde salió el dictamen.

### `detector_runtime.py` — carga de los modelos

Los detectores con peso en `fusion.json` se cargan al arrancar con sus pesos **mapeados desde el disco**
(`safetensors`): no se copian en memoria y el sistema puede soltarlos y releerlos. Así
caben en una VM de 12 GB.

### `explain.py` — mapa de calor explicativo

**EigenCAM** (primer componente principal de las activaciones, sin gradientes) de cada
detector, fusionado por máximo ponderado y superpuesto sobre el fotograma completo. Hay un
mapa por cada fotograma que leyó el detector guía, más el destacado. Se dibujan con las
activaciones guardadas durante el análisis: no hay una segunda pasada de inferencia, y un
fallo aquí nunca afecta al dictamen.

### `preprocessing.py` — detección facial y extracción de fotogramas

**Detección facial.** **YuNet** (`cv2.FaceDetectorYN`, de
[opencv_zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet))
localiza el rostro más grande y sus cinco puntos, con los que `face_forgery_model.align` lo
endereza como en el entrenamiento de los detectores.

**Extracción.** `read_video` toma en una sola pasada hasta 24 fotogramas repartidos por
**todo** el video, aunque el contenedor declare mal su duración, y 4 momentos de un segundo
para el detector temporal. El audio lo lee aparte `lip_sync_model`, con PyAV. Si OpenCV no puede decodificar el video, el endpoint responde
**422** con la causa.

---

## La aplicación web en detalle

### Arquitectura hexagonal (puertos y adaptadores)

La aplicación está organizada en cuatro capas con una única regla: **las
dependencias apuntan siempre hacia dentro**. El dominio no sabe que existe un
navegador; los casos de uso no saben que existe HTTP; solo los adaptadores
conocen `fetch`, `localStorage` o el DOM.

| Capa | Carpeta | Qué contiene | Qué **no** puede importar |
|---|---|---|---|
| Dominio | `src/domain/` | Reglas del peritaje: dictámenes, admisión del material, checklist, identidad y permisos | Nada. Es TypeScript puro |
| Aplicación | `src/application/` | Casos de uso y **puertos** (contratos) | Adaptadores concretos ni el DOM |
| Infraestructura | `src/infrastructure/` | **Adaptadores**: cliente HTTP, repositorios de navegador, criptografía, raíz de composición | La interfaz |
| Interfaz | `src/ui/` | Vistas `.astro`, controladores y presentadores | Adaptadores (solo casos de uso) |

Los alias de `tsconfig.json` (`@domain`, `@application`, `@infrastructure`,
`@ui`) hacen visible cada cruce de frontera de un vistazo.

**Recorrido de un análisis, capa a capa:**

```
ui/client/controllers/analysis.controller.ts   el perito pulsa "Ejecutar análisis"
        ↓ llama al caso de uso (no sabe cómo se envía)
application/use-cases/analyze-evidence.ts      recibe el puerto ForensicsApiPort
        ↓ el contenedor le inyectó el adaptador
infrastructure/http/http-forensics-api.ts      multipart/form-data → POST /predict
        ↓ devuelve un AnalysisResult del dominio
domain/analysis.ts + domain/verdict.ts         forma y vocabulario del dictamen
        ↓
ui/client/presenters/*.ts                      dictamen, mapa de calor, checklist
```

La ventaja práctica: la aritmética del peritaje manual, las reglas de
admisión del material y el vocabulario del dictamen se pueden probar sin
levantar un navegador, y sustituir `fetch` por otro transporte —o
`localStorage` por IndexedDB— es cambiar un archivo de `infrastructure/` y
una línea de `container.ts`.

### La raíz de composición

`src/infrastructure/container.ts` es el **único** sitio donde un adaptador se
enchufa a un puerto:

```ts
const identity = createHttpIdentity();
// El navegador solo habla con el servidor web (/api/forensics); este decide a qué motor llamar.
const api = createHttpForensicsApi(() => identity.current() !== null);

return { analyzeEvidence: analyzeEvidence(api), /* … */ };
```

La interfaz recibe un objeto de casos de uso ya montados y nunca importa un
adaptador.

### Por qué el navegador no habla con el backend

El material se envía como `multipart/form-data` al BFF de Astro, que lo reenvía
al backend con el token del usuario. El backend preserva el original y la copia
de trabajo antes de encolar la inferencia. Eso tiene tres consecuencias de diseño:

1. **El token nunca llega al navegador** y no hace falta CORS: la petición al
   backend es de servidor a servidor. El motor de destino es
   `CERTIFACE_API_URL`.
2. El **MIME se determina por extensión** con la tabla del dominio, no por lo
   que declare el navegador (que deja vacío el tipo de varios contenedores de
   video). El backend rechaza lo que no llegue declarado como video.
3. El adaptador HTTP es el **único** archivo del frontend que menciona rutas,
   verbos o códigos de estado.

La ingesta lleva un límite de 60 segundos. La inferencia se ejecuta en Celery y
la interfaz consulta el `job_id` durante hasta 15 minutos; la comprobación de
salud usa 5 segundos.

### Admisión del material

`inspectFile` (`src/domain/evidence.ts`) rechaza antes de enviar nada:

- lo que no sea un video soportado (`.mp4`, `.mov`, `.avi`, `.mkv`, `.webm`);
- archivos de más de **10 MB**;
- archivos vacíos o ilegibles.

La misma función valida venga el archivo del selector, del arrastre o del
expediente.

### Cadena de custodia: la huella del material

Una evidencia sirve si se puede demostrar que es la misma que se recibió. Al
incorporar el material se calcula su **huella SHA-256** en el propio navegador
(`crypto.subtle.digest` sobre los bytes del archivo) y se muestra para que el
perito la anote en el acta. En el campo *huella registrada en la recepción* se
pega la del acta y, **antes de cada análisis, la huella se vuelve a calcular
sobre el archivo que se va a enviar** y se contrastan.

El resultado nunca detiene el análisis. Un perito puede querer examinar
material alterado precisamente porque está alterado; lo que el sistema debe
hacer es advertirlo y dejar constancia:

| Resultado | Qué hace el sistema |
|---|---|
| Coinciden | «COINCIDE» en moss y línea de verificación en el registro |
| No coinciden | «NO COINCIDE» en naranja, aviso emergente, línea de advertencia en el registro y **advertencia dentro del propio dictamen** — el análisis continúa |
| Sin huella de referencia | Se registra la huella calculada y se marca la integridad como no verificada |
| Huella ilegible o MD5 | Se dice por qué no se pudo comparar (MD5 no lo implementa Web Crypto) |

El algoritmo se deduce de la longitud de la huella declarada —40 dígitos es
SHA-1, 64 SHA-256, 96 SHA-384, 128 SHA-512—, así que sirve el acta que traiga
el caso sin configurar nada. La comparación normaliza mayúsculas, espacios y
prefijos del estilo `sha256:`, porque así es como aparecen en las actas
reales.

Igual que el acceso del perito, esto necesita **contexto seguro** (`localhost`
o HTTPS): si no lo hay, se dice con claridad en lugar de fingir una
comprobación que no se hizo.

### La vista previa

En el navegador los bytes ya están en el objeto `File` que entrega el usuario,
así que la vista previa es directa: `URL.createObjectURL(file)` produce un
Blob URL con el que el reproductor tiene duración, búsqueda y reproducción
nativas. Cada Blob URL se revoca al seleccionar otro archivo para no acumular
memoria. Esto sustituye a todo el puente de lectura de disco con autorización
por archivo que necesitaba la versión de escritorio: aquí la aplicación nunca
ve el sistema de archivos, solo el archivo que el perito le entrega.

El material se muestra **completo, en su relación de aspecto original** — sin
recortes: el perito debe ver el encuadre íntegro.

### Arrastrar y soltar

Se cancela el comportamiento por defecto de `dragover` y `drop` en toda la
ventana; sin ello, soltar un archivo haría que el navegador lo abriese y
abandonara el laboratorio. El archivo soltado llega por
`event.dataTransfer.files` y pasa por la misma admisión que los demás.

### Persistencia en el navegador

Los repositorios de `src/infrastructure/storage/` guardan:

| Clave | Almacén | Contenido |
|---|---|---|
| `certiface:history` | `localStorage` | Últimos cinco casos (nombre, dictamen, confianza) |
| `certiface:session` | Cookie HttpOnly del servidor Astro | Sesión autenticada |

El historial y las preferencias del laboratorio se guardan en el navegador por
usuario; la evidencia y los reportes se guardan en el almacén forense cifrado.
La sesión se administra en el servidor y expira según su TTL.
Si el almacenamiento está bloqueado (modo privado), el laboratorio sigue
funcionando sin recordar nada entre visitas en lugar de fallar.

### El acceso del perito

La aplicación web actual valida la sesión mediante el servicio externo de
identidad y la conserva en una cookie HttpOnly del servidor Astro. El backend
revalida el perfil y el permiso de laboratorio antes de cada operación.

La verificación en dos pasos, el cambio de contraseña, las sesiones abiertas y
la administración de usuarios y roles se resuelven contra el auth-service desde
el servidor web.

### La interfaz y el diseño responsive

Astro genera la aplicación SSR y entrega HTML, CSS y controladores TypeScript.
Landing, acceso y laboratorio conviven en las rutas de la aplicación y un
enrutador mínimo alterna las vistas del laboratorio.

La identidad visual es un sistema de tokens CSS: paleta fija en modo oscuro,
con el color siempre semántico (naranja = manipulación, moss = autenticidad).
Las tipografías se sirven desde la propia aplicación como `@font-face`, así
que no depende de ninguna red externa. Los márgenes laterales son fluidos
(`clamp`), y los cortes son estos:

| Ancho | Qué cambia |
|---|---|
| ≥ 1500 px | El banco de trabajo se ensancha a 1560 px |
| ≤ 1020 px | El laboratorio pasa de dos columnas a una |
| ≤ 900 px | El hero se apila; la ficha del protocolo pierde la columna de nota |
| ≤ 720 px | La barra de estado salta a su propia línea, el dictamen apila sello y datos, los paneles pierden relleno y los botones ocupan el ancho |
| ≤ 420 px | Se oculta la etiqueta `LAB·PERICIAL`, se compacta el registro y las opciones del checklist se reparten el ancho |

Los campos de texto usan 16 px para que Safari en iOS no acerque la página al
enfocarlos, y las animaciones de barrido respetan `prefers-reduced-motion`.

---

## Contrato de la API

La referencia completa está en **ReDoc**, generada a partir del código:

- Producción: <https://157-151-202-23.sslip.io/docs>
- Local: `http://127.0.0.1:8000/docs`

Cada endpoint incluye su descripción, parámetros, cuerpo, respuestas y errores.
La prueba `backend/tests/test_api_docs.py` falla si un endpoint nuevo no está
documentado.

| Grupo | Endpoints principales |
|---|---|
| Estado del servicio | `GET /health/live`, `GET /health/ready` |
| Autenticación | `POST /api/v1/auth/login`, `GET /api/v1/auth/me`, `GET /api/v1/auth/profile` |
| Usuarios y roles | `GET/POST /api/v1/users`, `PATCH /api/v1/users/{id}`, `GET/POST /api/v1/roles`, `PUT/DELETE /api/v1/roles/{id}` |
| Expedientes | `GET/POST /api/v1/cases`, `GET .../{case_id}/summary`, `GET .../{case_id}/evidences` |
| Evidencias y análisis | `POST .../{case_id}/ingest`, `POST .../{case_id}/analyze-async`, `POST .../{case_id}/analyze`, `POST /predict` |
| Trabajos de análisis | `GET /api/v1/jobs/{job_id}` |
| Archivo forense | `GET .../{case_id}/artifacts`, `GET .../artifacts/{id}/download`, `POST .../reports/{id}/finalize`, `GET .../{case_id}/custody-log`, `GET /api/v1/storage/status` |

Los análisis son asíncronos: `analyze-async` (o `/predict`) responde con un
`job_id` y `GET /api/v1/jobs/{job_id}` devuelve el progreso hasta que el estado
es `completed` (con el resultado) o `failed`.

## Limitaciones conocidas

- **Generalización.** Con un generador que no vio al calibrarse, el sistema rinde
  de forma desigual: AUC de 0,66 a 0,96 según cuál. Los generadores futuros
  pueden escapar, y conviene recalibrar cuando aparezcan. Es la carrera
  armamentística documentada del campo, no una peculiaridad de este proyecto;
  la aplicación muestra este aviso junto a cada resultado.
- **Espera un rostro.** Si YuNet no encuentra ninguno, el dictamen se apoya solo
  en el encuadre y el detector temporal, lo advierte y marca `faces_detected: 0`.
- **Muestreo limitado.** Se extraen hasta 24 fotogramas repartidos y se leen 12
  rostros y 3 encuadres; el detector temporal ve 4 momentos de un segundo. Una
  manipulación breve puede quedar fuera.
- **Sensibilidad a la compresión.** Recompresiones fuertes del video alteran
  los artefactos que el modelo usa como señal y pueden sesgar el veredicto en
  cualquier dirección.
- **Arranques en frío.** Si el backend se despliega en un plan gratuito que
  suspende el servicio por inactividad, la primera petición puede tardar entre
  30 y 60 segundos.

---

## Resolución de problemas

| Síntoma | Causa y solución |
|---|---|
| `Faltan los pesos de: …` al arrancar | Ejecuta `python scripts/fetch_models.py` desde `backend/`. |
| `Form data requires "python-multipart"` | Falta esa dependencia: `pip install -r requirements.txt`. |
| La barra de estado dice «Backend fuera de línea» | El backend no está arrancado, o la URL configurada no coincide. Verifica con `curl http://127.0.0.1:8000/`, revisa `CERTIFACE_API_URL` en `web/.env` y reinicia la web. |
| El acceso —o la verificación de integridad— dice que el navegador no ofrece criptografía segura | Estás sirviendo el laboratorio por `http://` contra una IP. Web Crypto solo existe en contextos seguros: usa `localhost` o publica por HTTPS. |
| La huella no coincide y el material parece el mismo | Comprueba que el acta registre la huella del **archivo original** y no la de una copia recomprimida (WhatsApp, exportaciones de edición y algunas descargas re-codifican el video y cambian todos sus bits). El aviso es correcto: ese archivo no es el que se recibió. |
| El panel de custodia no aparece | Solo se muestra con material cargado. Si aparece pero la huella dice «no disponible», es el contexto inseguro de la fila anterior. |
| «Failed to fetch» al analizar, con el backend en marcha | El navegador bloqueó la petición por CORS o por contenido mixto (página HTTPS llamando a un backend HTTP). Revisa `allow_origins` en `backend/app/main.py` y sirve ambos por el mismo esquema. |
| «Solo se admiten videos» (HTTP 415) | El archivo no es MP4, MOV, AVI, MKV ni WebM. Las fotografías no se analizan. |
| Muchos videos quedan en INDICIOS | El sistema solo se pronuncia donde alcanza la precisión exigida al calibrar (`--precision` de `scripts/fit_fusion.py`). Bajarla da más dictámenes y más errores. |
| El video no se puede decodificar (HTTP 422) | El códec no lo soporta OpenCV. Recodifica a MP4/H.264, por ejemplo: `ffmpeg -i entrada -c:v libx264 -crf 23 salida.mp4`. |
| El análisis de un video tarda | En CPU son varios minutos: 24 lecturas de rostro, 4 momentos y 3 encuadres. La interfaz espera hasta 15 minutos. |
| La vista previa aparece en blanco | El formato del contenedor de video no lo soporta el navegador (por ejemplo, ciertos `.mkv`). El análisis sigue funcionando: la vista previa y la inferencia son independientes. |
