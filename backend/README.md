# Evaluar y calibrar en un equipo con GPU

Órdenes para **CMD** en Windows, listas para copiar y pegar. Sirven para medir el sistema con
videos nuevos y, si conviene, volver a calibrarlo.

Para instalar la aplicación, ver el [README principal](../README.md). Para saber qué hace
cada detector y con qué resultados, [models/README.md](models/README.md).

## Antes de empezar

- Una tarjeta NVIDIA (probado con 6 GB), Python 3.11 o superior, Git y unos 25 GB libres.
- Una carpeta con los videos en dos subcarpetas, `Real` y `Fake`. Hacen falta 10 de cada una como
  mínimo; el ajuste vigente usa 200.
- Una cuenta de Hugging Face que haya aceptado las
  [condiciones de TwinD](https://huggingface.co/yermandy/TwinD).

## Paso 1. Obtener el código

**Si ya tienes la carpeta `deepfakeSistem`**, abre CMD dentro de ella:

```bat
git checkout main
git pull
cd backend
.venv\Scripts\activate
```

**Si no la tienes:**

```bat
git clone https://github.com/Alyc3/deepfakeSistem.git
cd deepfakeSistem\backend
python -m venv .venv
.venv\Scripts\activate
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu126
```

## Paso 2. Instalar

```bat
pip install -r requirements.txt
hf auth login
python scripts/fetch_models.py
```

`hf auth login` solo hace falta la primera vez. `fetch_models.py` descarga únicamente los
modelos que falten (unos 7 GB si no hay ninguno).

> **No cambies las versiones de `requirements.txt`.** Con otra versión de OpenCV, algunos videos se
> decodifican con otros colores y las lecturas dejan de ser comparables con las de la calibración.

Comprueba que se usará la tarjeta gráfica. Debe responder `True`:

```bat
python -c "import torch; print(torch.cuda.is_available())"
```

## Paso 3. Indicar dónde están los videos

Cambia la ruta por la tuya. Si cierras la ventana de CMD, hay que repetirlo:

```bat
set VIDEOS=D:\CertiFace_videos
```

## Paso 4. Medir

Primero una prueba corta, con 2 videos por clase:

```bat
python -m scripts.evaluate_videos --data "%VIDEOS%" --out resultados_eval_nuevos --limite 2
```

Si termina sin errores, la medición completa:

```bat
python -m scripts.evaluate_videos --data "%VIDEOS%" --out resultados_eval_nuevos
```

**Si se corta o algún video da error, repite la misma orden:** sigue donde se quedó.

## Paso 5. Ajustar sin repetir personas

Si una persona sale en varios videos, las cifras del paso anterior son optimistas. Para evitarlo hace
falta un `manifiesto.csv` con las columnas `sha256` y `persona`:

```bat
python -m scripts.fit_fusion --senales resultados_eval_nuevos/senales.jsonl --manifiesto "%VIDEOS%\manifiesto.csv"
```

En `resultados_eval_nuevos` quedan las métricas (`resumen.json`), el dictamen de cada video
(`predicciones.csv`) y el ajuste (`fusion.json`).

## Paso 6. Publicar el ajuste

Solo si mejora al vigente, cuyas cifras están en [models/README.md](models/README.md#fusión-calibrada):

```bat
copy resultados_eval_nuevos\fusion.json models\fusion.json
```

Al subir ese archivo a `main`, el sistema se despliega solo.

## Si algo falla

| Mensaje | Qué hacer |
|---|---|
| `torch.cuda.is_available()` responde `False` | `pip install --force-reinstall torch torchvision --index-url https://download.pytorch.org/whl/cu126` |
| Error 401 o 403 al descargar TwinD | Acepta sus condiciones en la web con tu cuenta y repite `hf auth login` |
| `fallaron detectores (¿memoria?)` | Cierra otros programas y repite la orden: reintenta solo los videos que fallaron |
