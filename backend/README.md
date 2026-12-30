# Prueba completa en el equipo con GPU

Órdenes para **CMD** en Windows, listas para copiar y pegar. La prueba mide lo que falta para
recalibrar el sistema: el detector de **labios y voz** (imagen y audio), **4 momentos** por
video y el rendimiento de TwinD con su programa oficial.

Para instalar la aplicación, ver el [README principal](../README.md). Para saber qué hace
cada detector, [models/README.md](models/README.md).

## Antes de empezar

- Una tarjeta NVIDIA (probado para 6 GB), Python 3.11 o superior, Git y unos 25 GB libres.
- La carpeta de videos copiada en el equipo, con `Real`, `Fake` y `manifiesto.csv` dentro.
- Una cuenta de Hugging Face que haya aceptado las
  [condiciones de TwinD](https://huggingface.co/yermandy/TwinD).

## Paso 1. Obtener el código

**Si ya tienes la carpeta `deepfakeSistem`**, abre CMD dentro de ella:

```bat
git fetch
git checkout mejora-deteccion
git pull
cd backend
.venv\Scripts\activate
```

**Si no la tienes:**

```bat
git clone -b mejora-deteccion https://github.com/Alyc3/deepfakeSistem.git
cd deepfakeSistem\backend
python -m venv .venv
.venv\Scripts\activate
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu126
```

## Paso 2. Instalar

```bat
pip install -r requirements.txt imageio tqdm
hf auth login
python scripts/fetch_models.py
git clone https://github.com/yermandy/TwinD.git twind_oficial
git -C twind_oficial checkout c9aac5c3af37aac27a07cb69389cba20d68698ba
```

`hf auth login` solo hace falta la primera vez. `fetch_models.py` descarga únicamente los
modelos que falten: unos 8 GB si no hay ninguno, 55 MB si solo falta el de labios y voz. Si
`twind_oficial` ya existe, el `git clone` avisa y no pasa nada.

Comprueba que se usará la tarjeta gráfica. Debe responder `True`:

```bat
python -c "import torch; print(torch.cuda.is_available())"
```

## Paso 3. Indicar dónde están los videos

Cambia la ruta por la tuya. Si cierras la ventana de CMD, hay que repetirlo:

```bat
set VIDEOS=D:\CertiFace_videos
```

## Paso 4. Prueba corta

```bat
python -m scripts.experimento_deteccion --data "%VIDEOS%" --limite 1
```

Pasa 8 videos por cada parte. Revisa tres cosas:

- Cada modelo dice si usa la tarjeta gráfica (`cuda`) o el procesador (`cpu`). Si aparece un
  `AVISO`, cierra los programas que usen la gráfica y repite la orden.
- TwinD debe decir `correcto` al compararse con las puntuaciones que publican sus autores.
- Los segundos por video sirven para estimar cuánto durará la prueba completa.

## Paso 5. Prueba completa

```bat
python -m scripts.experimento_deteccion --data "%VIDEOS%"
```

Tarda varias horas: conviene dejarla de noche. **Si se corta o algún video da error, repite la
misma orden:** sigue donde se quedó. Hace cinco partes, primero las imprescindibles:

| Parte | Qué mide |
|---|---|
| `labios` | Si la boca acompaña a la voz (SyncNet) |
| `temporal` | 4 momentos por video con el detector temporal |
| `peav` | Candidato moderno de imagen y audio: PE-AV (Meta, 2026) |
| `oficial` | TwinD con el programa de sus autores, cambiando una pieza cada vez |
| `originales` | TwinD con los archivos sin recodificar: descarga unos 4 GB y los va borrando |

Para repetir solo alguna:

```bat
python -m scripts.experimento_deteccion --data "%VIDEOS%" --partes labios,temporal
```

## Paso 6. Guardar los resultados

Esta orden crea `resultados.zip` en `backend`, con todo lo que hay que devolver:

```bat
tar -a -c -f resultados.zip resultados_eval_experimento
```

> **No fusiones `mejora-deteccion` con `main` todavía.** Primero hay que recalibrar
> `models/fusion.json` con estos resultados.

## Si algo falla

| Mensaje | Qué hacer |
|---|---|
| `torch.cuda.is_available()` responde `False` | `pip install --force-reinstall torch torchvision --index-url https://download.pytorch.org/whl/cu126` |
| Error 401 o 403 al descargar TwinD | Acepta sus condiciones en la web con tu cuenta y repite `hf auth login` |
| `CUDA out of memory` | Cierra otros programas y repite la orden: reintenta solo los videos que fallaron |
| `PE-AV no se pudo cargar y se omite` | Corregido el 30/12/2026. Ejecuta `git pull` y repite solo esa parte: `python -m scripts.experimento_deteccion --data "%VIDEOS%" --partes peav` |
| `El programa oficial no reproduce las puntuaciones` | Las tres primeras partes ya están guardadas. Envía el mensaje |

## Cómo leer la tabla final

Al terminar aparece una tabla de **AUC** por generador: 0,5 es acertar al azar y 1 es separar
siempre los reales de los falsos. En `labios y voz` es normal un valor bajo frente a los
avatares, porque van mejor sincronizados que muchas personas reales. Esa señal sirve para los
demás falsos y se combina con el resto.
