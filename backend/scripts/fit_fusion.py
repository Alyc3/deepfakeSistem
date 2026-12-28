"""Ajusta la fusión de detectores y mide su rendimiento SIN hacerse trampa.

Uso, desde backend/:

    python -m scripts.fit_fusion --senales resultados_eval/senales.jsonl
    python -m scripts.fit_fusion --senales … --detectores video_generated,face_forgery
    python -m scripts.fit_fusion --senales … --precision 0.95
    python -m scripts.fit_fusion --senales … --manifiesto manifiesto.csv --salida otra_carpeta

Solo necesita numpy: se puede repetir en cualquier equipo sin volver a pasar los
videos por los modelos. Escribe, junto a las señales (o en --salida):

    fusion.json       el ajuste; copiado a backend/models/ pasa a producción
    predicciones.csv  dictamen de cada video, emitido por un ajuste que no lo vio
    resumen.json      métricas de esas predicciones

Las métricas salen de una validación cruzada anidada: cada video lo juzga un
modelo cuyos pesos Y umbrales se eligieron sin él. fusion.json, en cambio, se
ajusta con todos: volver a medirlo sobre los mismos videos daría una cifra inflada.

El manifiesto (columnas `sha256` y `persona`; `grupo` es opcional) evita otra trampa:
si una persona sale en varios videos, todos caen en la misma partición y ningún
ajuste la juzga habiéndola visto. Con `grupo`, el resumen desglosa por origen.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.fusion import DETECTORS, READINGS, Z_LIMIT, spread, video_signals  # noqa: E402

L2 = 1.0            # regularización fija: con tan pocos videos, buscarla sobreajusta
FOLDS, REPEATS = 5, 10
MIN_SIDE = 5        # videos que debe haber a un lado del umbral para fiarse de él


# ---------------------------------------------------------------------- modelo
def class_weights(y):
    """Cada clase pesa lo mismo, tenga los videos que tenga."""
    n, fakes = len(y), y.sum()
    return np.where(y == 1, n / (2 * fakes), n / (2 * (n - fakes)))


def fit_logistic(Z, y, l2=L2, steps=2000, tolerance=1e-7):
    """Logística L2 con pesos ≥ 0 (gradiente proyectado acelerado). El sesgo no se penaliza."""
    n, d = Z.shape
    X = np.hstack([Z, np.ones((n, 1))])
    c = class_weights(y)
    penalty = np.r_[np.full(d, l2 / n), 0.0]
    rate = 1 / (0.25 * np.linalg.eigvalsh((X * (c / n)[:, None]).T @ X)[-1] + l2 / n)
    w = v = np.zeros(d + 1)
    t = 1.0
    for _ in range(steps):
        p = 1 / (1 + np.exp(-np.clip(X @ v, -35, 35)))
        new = v - rate * (X.T @ (c * (p - y)) / n + penalty * v)
        new[:d] = np.maximum(new[:d], 0)
        t_new = (1 + np.sqrt(1 + 4 * t * t)) / 2
        v = new + (t - 1) / t_new * (new - w)
        settled = np.abs(new - w).max() < tolerance
        w, t = new, t_new
        if settled:
            break
    return w[:d], float(w[d])


class Model:
    """Tipificación + logística. NaN = señal ausente: tras tipificar vale 0 y no aporta."""

    def __init__(self, X, y):
        self.mean = np.nanmean(X, axis=0)
        self.std = np.maximum(np.nanstd(X, axis=0), 1e-6)
        self.weights, self.intercept = fit_logistic(self._z(X), y)

    def _z(self, X):
        return np.nan_to_num(np.clip((X - self.mean) / self.std, -Z_LIMIT, Z_LIMIT))

    def predict(self, X):
        return 1 / (1 + np.exp(-(self._z(X) @ self.weights + self.intercept)))


# ------------------------------------------------------------------ validación
def folds(y, k, rng, groups=None):
    """Particiones estratificadas: devuelve el número de partición de cada video.

    Los videos de un mismo grupo (persona) van siempre juntos: los grupos se reparten
    de mayor a menor, cada uno a la partición con menos videos de sus clases.
    """
    members = {}
    for i in rng.permutation(len(y)):
        members.setdefault(i if groups is None else groups[i], []).append(i)
    assigned, counts, totals = np.empty(len(y), int), np.zeros((k, 2)), np.bincount(y, minlength=2)
    for index in sorted(members.values(), key=len, reverse=True):
        size = np.bincount(y[index], minlength=2)
        part = int(np.argmin(((2 * counts + size) * size / totals).sum(axis=1)))
        assigned[index] = part
        counts[part] += size
    return assigned


def out_of_fold(X, y, k, rng, groups=None):
    p, part = np.empty(len(y)), folds(y, k, rng, groups)
    for i in range(k):
        test = part == i
        p[test] = Model(X[~test], y[~test]).predict(X[test])
    return p


def thresholds(p, y, precision):
    """(real_below, fake_above): la franja más estrecha que cumple la precisión a cada lado.

    La precisión se calcula con las clases equilibradas. Si un lado no la alcanza con al
    menos MIN_SIDE videos, ese lado no dictamina (umbral en el extremo).
    """
    fakes, reals = p[y == 1], p[y == 0]
    fake_above, real_below = 1.0, 0.0
    for t in sorted({v for v in p if v >= 0.5}):
        hit, miss = (fakes >= t).mean(), (reals >= t).mean()
        if (p >= t).sum() >= MIN_SIDE and hit / (hit + miss) >= precision:
            fake_above = float(t)
            break
    for t in sorted({v for v in p if v <= 0.5}, reverse=True):
        hit, miss = (reals <= t).mean(), (fakes <= t).mean()
        if (p <= t).sum() >= MIN_SIDE and hit / (hit + miss) >= precision:
            real_below = float(t)
            break
    return real_below, fake_above


def nested_cv(X, y, precision, repeats=REPEATS, seed=0, groups=None):
    """Por video: probabilidad y umbrales medios de ajustes que nunca lo vieron."""
    rng = np.random.default_rng(seed)
    total = np.zeros((len(y), 3))
    for _ in range(repeats):
        part = folds(y, FOLDS, rng, groups)
        for i in range(FOLDS):
            test = part == i
            inner = None if groups is None else groups[~test]
            low, high = thresholds(out_of_fold(X[~test], y[~test], FOLDS, rng, inner), y[~test], precision)
            total[test] += np.column_stack([Model(X[~test], y[~test]).predict(X[test]),
                                            np.full(test.sum(), low), np.full(test.sum(), high)])
    return (total / repeats).T


def auc(scores, y):
    ok = ~np.isnan(scores)
    pos, neg = scores[ok & (y == 1)], scores[ok & (y == 0)]
    if not len(pos) or not len(neg):
        return None
    diff = pos[:, None] - neg[None]
    return float((diff > 0).mean() + 0.5 * (diff == 0).mean())


def metrics(p, low, high, y) -> dict:
    said = np.where(p >= high, 1, np.where(p <= low, 0, -1))
    sure = said >= 0
    forced = (p >= 0.5).astype(int)
    tp, fp, fn = ((forced == 1) & (y == 1)).sum(), ((forced == 1) & (y == 0)).sum(), ((forced == 0) & (y == 1)).sum()
    confidence = np.where(said == 1, p, 1 - p)
    return {
        "auc": auc(p, y),
        "cobertura": float(sure.mean()),
        "exactitud_concluyentes": float((said == y)[sure].mean()) if sure.any() else None,
        "exactitud_global_inconcluso_es_fallo": float((said == y).mean()),
        "confianza_media_concluyentes": float(confidence[sure].mean() * 100) if sure.any() else None,
        "real_condenado": int(((said == 1) & (y == 0)).sum()),
        "fake_certificado": int(((said == 0) & (y == 1)).sum()),
        "exactitud_sin_abstencion": float((forced == y).mean()),
        "exactitud_equilibrada_sin_abstencion": float(((forced == 1)[y == 1].mean() + (forced == 0)[y == 0].mean()) / 2),
        "f1_fake_sin_abstencion": float(2 * tp / (2 * tp + fp + fn)) if tp else 0.0,
    }


def intervals(p, low, high, y, draws=2000, seed=0, groups=None) -> dict:
    """Intervalos bootstrap al 95 %: remuestrea grupos (videos, si no los hay) dentro de cada clase."""
    rng = np.random.default_rng(seed)
    owner = np.arange(len(y)) if groups is None else groups
    clusters = [[np.flatnonzero((y == label) & (owner == g)) for g in np.unique(owner[y == label])] for label in (0, 1)]
    samples = []
    for _ in range(draws):
        i = np.concatenate([c[j] for c in clusters for j in rng.integers(len(c), size=len(c))])
        samples.append(metrics(p[i], low[i], high[i], y[i]))
    out = {}
    for key in ("auc", "cobertura", "exactitud_concluyentes", "exactitud_global_inconcluso_es_fallo",
                "exactitud_sin_abstencion", "f1_fake_sin_abstencion"):
        values = [s[key] for s in samples if s[key] is not None]
        if values:
            out[key] = [round(float(q), 4) for q in np.percentile(values, [2.5, 97.5])]
    return out


# ------------------------------------------------------------------------ E/S
def load_rows(path: Path):
    """Última medición correcta de cada archivo (un fallo posterior no borra la anterior)."""
    rows = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                row = json.loads(line)
                if row.get("ok"):
                    rows[row["file"]] = row
    return list(rows.values())


def as_production(readings: dict) -> dict:
    """Las lecturas que haría producción: una evaluación anterior pudo tomar más por video."""
    return {k: [v[i] for i in spread(len(v), READINGS.get(k, len(v)))] for k, v in readings.items()}


def matrix(rows, keys):
    signals = [video_signals(as_production(r["readings"])) for r in rows]
    return np.array([[np.nan if s.get(k) is None else s[k] for k in keys] for s in signals], float)


def load_manifest(path: Path, rows):
    """(persona, grupo) de cada video. Sin persona anotada, el video es su propia persona."""
    with path.open(encoding="utf-8-sig", newline="") as stream:
        known = {r["sha256"]: r for r in csv.DictReader(stream)}
    missing = [r["file"] for r in rows if r.get("sha256") not in known]
    if missing:
        raise SystemExit(f"{len(missing)} videos medidos no están en el manifiesto (p. ej. {missing[0]}).")
    entries = [known[r["sha256"]] for r in rows]
    return (np.array([e.get("persona") or e["sha256"] for e in entries]), np.array([e.get("grupo") or "" for e in entries]))


def rounded(values: dict) -> dict:
    return {k: round(v, 4) if isinstance(v, float) else v for k, v in values.items()}


def run(senales: Path, detectores=None, precision=0.9, manifiesto: Path | None = None, salida: Path | None = None) -> dict:
    rows = load_rows(senales)
    groups, origin = load_manifest(manifiesto, rows) if manifiesto else (None, None)
    y = np.array([int(r["label"] == "Fake") for r in rows])
    if min(y.sum(), len(y) - y.sum()) < 2 * FOLDS:
        raise SystemExit(f"Hacen falta al menos {2 * FOLDS} videos medidos de cada clase "
                         f"(hay {len(y) - y.sum()} Real y {y.sum()} Fake).")
    keys = [k for k in DETECTORS if all(k in r["readings"] for r in rows) and (not detectores or k in detectores)]
    if not keys:
        raise SystemExit("Ningún detector pedido está medido en todos los videos.")
    X = matrix(rows, keys)
    usable = [(~np.isnan(X[y == c])).sum(axis=0) >= FOLDS for c in (0, 1)]
    keep = usable[0] & usable[1]
    dropped = [k for k, ok in zip(keys, keep) if not ok]
    keys, X = [k for k, ok in zip(keys, keep) if ok], X[:, keep]
    if not keys:
        raise SystemExit("Los detectores medidos casi no dieron lecturas: no hay con qué ajustar.")

    p, low, high = nested_cv(X, y, precision, groups=groups)
    without = {}
    if len(keys) > 1:
        for i, key in enumerate(keys):
            rest = np.delete(X, i, axis=1)
            without[key] = auc(np.mean([out_of_fold(rest, y, FOLDS, np.random.default_rng(s), groups) for s in range(REPEATS)], axis=0), y)

    # Ajuste final, con todos los videos.
    final = Model(X, y)
    oof = np.mean([out_of_fold(X, y, FOLDS, np.random.default_rng(s), groups) for s in range(REPEATS)], axis=0)
    real_below, fake_above = thresholds(oof, y, precision)
    fitted = {}
    for i, key in enumerate(keys):
        single = Model(X[:, [i]], y)
        slope = single.weights[0] / single.std[0]
        fitted[key] = {"mean": float(final.mean[i]), "std": float(final.std[i]), "weight": float(final.weights[i]),
                       "slope": float(slope), "offset": float(single.intercept - slope * single.mean[0])}

    shas = [r.get("sha256") for r in rows if r.get("sha256")]
    summary = {
        "videos": len(rows), "real": int(len(y) - y.sum()), "fake": int(y.sum()),
        "archivos_repetidos": len(shas) - len(set(shas)),
        "metodo": f"validación cruzada anidada, {REPEATS}×{FOLDS} particiones estratificadas; cada video lo juzgan ajustes que no lo vieron"
                  + (" ni vieron a la misma persona" if manifiesto else ""),
        "precision_exigida": precision,
        "exactitud_de_decir_siempre_fake": float(y.mean()),
        "fusion": rounded(metrics(p, low, high, y)),
        "intervalo_95": intervals(p, low, high, y, groups=groups),
        "detectores": {k: {"auc_individual": auc(X[:, i], y), "auc_fusion_sin_el": without.get(k),
                           "peso": fitted[k]["weight"], "videos_sin_lectura": int(np.isnan(X[:, i]).sum())}
                       for i, k in enumerate(keys)},
        "detectores_descartados_sin_lecturas": dropped,
    }
    if manifiesto:
        summary["personas"] = len(set(groups))
        parts = {name: origin == name for name in sorted(set(origin) - {""})}
        summary["por_grupo"] = {name: rounded({"real": int((y[m] == 0).sum()), "fake": int(y[m].sum()), **metrics(p[m], low[m], high[m], y[m])})
                                for name, m in parts.items() if 0 < y[m].sum() < m.sum()}
    fusion = {"version": 1, "fitted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "videos": {"real": summary["real"], "fake": summary["fake"]}, "precision_target": precision,
              "intercept": final.intercept, "real_below": real_below, "fake_above": fake_above, "detectors": fitted}

    out = salida or senales.parent
    out.mkdir(parents=True, exist_ok=True)
    (out / "fusion.json").write_text(json.dumps(fusion, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / "resumen.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    with (out / "predicciones.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(["file", "truth", "prediction", "confidence", "p_fake", *keys])
        for r, pi, lo, hi, x in zip(rows, p, low, high, X):
            label = "fake" if pi >= hi else "real" if pi <= lo else "suspect"
            confidence = 1 - pi if label == "real" else pi
            writer.writerow([r["file"], r["label"].lower(), label, round(confidence * 100, 2), round(pi, 4),
                             *("" if np.isnan(v) else round(v, 4) for v in x)])
    return summary


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--senales", required=True, type=Path)
    parser.add_argument("--detectores", help=f"separados por comas; por defecto, todos los medidos ({', '.join(DETECTORS)})")
    parser.add_argument("--precision", type=float, default=0.9, help="precisión mínima para dictaminar (por defecto, 0.9)")
    parser.add_argument("--manifiesto", type=Path, help="CSV con sha256 y persona: no separa los videos de una misma persona")
    parser.add_argument("--salida", type=Path, help="carpeta de los resultados (por defecto, la de las señales)")
    args = parser.parse_args()
    if not 0.5 < args.precision < 1:
        parser.error("--precision debe estar entre 0.5 y 1")
    chosen = args.detectores.split(",") if args.detectores else None
    if chosen and set(chosen) - set(DETECTORS):
        parser.error(f"Detectores desconocidos: {sorted(set(chosen) - set(DETECTORS))}")
    print(json.dumps(run(args.senales, chosen, args.precision, args.manifiesto, args.salida), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
