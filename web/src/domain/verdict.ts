/**
 * Dominio — Dictamen.
 *
 * Vocabulario pericial del sistema: los tres estados que puede tomar un
 * dictamen y cómo se nombra cada detector ante el perito. Aquí no hay red,
 * ni DOM, ni almacenamiento: solo las reglas del negocio forense.
 */

/** Etiquetas que emite el backend (backend/app/fusion.py). */
export type Prediction = "Fake" | "Real" | "Suspect";

export interface VerdictPresentation {
  /** Clave de estilo (`data-verdict`) del dictamen. */
  key: "fake" | "real" | "suspect";
  /** Sello que se estampa sobre el dictamen. */
  stamp: string;
  /** Cómo se llama al porcentaje que acompaña al sello. */
  confidenceLabel: string;
}

export const VERDICTS: Record<Prediction, VerdictPresentation> = {
  Fake: { key: "fake", stamp: "MANIPULADO", confidenceLabel: "Confianza" },
  Real: { key: "real", stamp: "REAL", confidenceLabel: "Confianza" },
  // La probabilidad queda entre los dos umbrales: el sistema no dictamina;
  // señala y deja la decisión al perito.
  Suspect: { key: "suspect", stamp: "INDICIOS", confidenceLabel: "Señal de generación" },
};

/** Nunca falla ante una etiqueta desconocida: se degrada a "Real". */
export function verdictOf(prediction: string | undefined): VerdictPresentation {
  return VERDICTS[prediction as Prediction] ?? VERDICTS.Real;
}

/** Nombres de los detectores tal como los muestra la interfaz. */
export const MODEL_NAMES: Record<string, string> = {
  face_forgery: "ROSTRO",
  face_synthesis: "ROSTRO SINTÉTICO",
  content_generated: "CONTENIDO GENERADO",
  lip_sync: "LABIOS Y VOZ",
  scene_generated: "ESCENA",
};

export const pctOf = (value: number): string => `${(value * 100).toFixed(1)}%`;

/**
 * Línea "▸ DOMINANTE x% · resto…" a partir de un diccionario {clave: señal}.
 * Compartida por el desglose del dictamen y la leyenda del mapa de calor: la
 * señal más alta va siempre primera y marcada con ▸.
 */
export function signalLegend(signals: Record<string, number>): string {
  return Object.entries(signals)
    .filter(([key]) => MODEL_NAMES[key])
    .sort((a, b) => b[1] - a[1])
    .map(([key, value], index) => `${index === 0 ? "▸ " : ""}${MODEL_NAMES[key]} ${pctOf(value)}`)
    .join(" · ");
}
