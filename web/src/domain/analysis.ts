/**
 * Dominio — Análisis.
 *
 * Forma exacta de la respuesta pericial que produce el backend
 * (`POST /predict`). El contrato vive aquí, en el núcleo, y tanto el
 * adaptador HTTP como la interfaz lo consumen: si el backend cambia, se
 * cambia en un solo sitio.
 */
import type { Prediction } from "./verdict";

/** Señal (0–1) de cada detector; falta la del que no tuvo qué leer (backend/app/fusion.py). */
export interface ModelSignals {
  face_forgery?: number;
  face_synthesis?: number;
  content_generated?: number;
  lip_sync?: number;
  scene_generated?: number;
  [key: string]: number | undefined;
}

/** Segundo del video que superó el umbral de sospecha. */
export interface SuspiciousSecond {
  second: number;
  score: number;
}

/** Mapa de calor de un fotograma concreto del video. */
export interface ExplanationFrame {
  /** Data URI JPEG del fotograma con la superposición de riesgo. */
  image: string;
  /** Segundo del fotograma; `null` si el video no declara sus fotogramas por segundo. */
  second: number | null;
  /** Ponderación de cada detector en la fusión de ESE fotograma. */
  weights: Record<string, number>;
  width: number;
  height: number;
  /** Posición del fotograma en la secuencia analizada. */
  index: number;
  /** Señal máxima del fotograma (la que decide su color dominante). */
  signal: number;
}

/** Mapa de calor explicativo (EigenCAM fusionado) que calcula el backend. */
export interface Explanation {
  /** Data URI JPEG del fotograma destacado (el de mayor señal). */
  image: string;
  /** Segundo del fotograma destacado; `null` si el video no declara sus fotogramas por segundo. */
  second: number | null;
  /** Ponderación de cada detector en la fusión. */
  weights: Record<string, number>;
  width: number;
  height: number;
  /** Índice del fotograma destacado dentro de la secuencia. */
  featured_index?: number;
  /** Un mapa por cada fotograma que leyó el detector guía. */
  frames?: ExplanationFrame[];
}

export interface AnalysisResult {
  archive?: ArchiveReceipt;
  prediction: Prediction;
  confidence: number;
  faces_detected: number;
  models?: ModelSignals;
  caveat?: string;
  explanation?: Explanation;
  frames_analyzed?: number;
  frame_scores?: number[];
  /** Detector del que salen `frame_scores`. */
  frame_detector?: string | null;
  suspicious_seconds?: SuspiciousSecond[];
}

export interface ArchiveReceipt {
  case_id: string;
  evidence_id: string;
  report_id: string | null;
  retention_verified: boolean;
  objects: { id: string; kind: string; sha256: string; size_bytes: number }[];
}

/** Sin rostro detectable el dictamen pierde base metodológica. */
export const lacksFace = (result: AnalysisResult): boolean =>
  result.faces_detected === 0;

/** Los detectores, en el orden en que se ejecutan. */
export const MODEL_SEQUENCE: ReadonlyArray<keyof ModelSignals & string> = [
  "face_forgery",
  "face_synthesis",
  "content_generated",
  "lip_sync",
  "scene_generated",
];

/** Rango de la señal por fotograma; `null` si ningún detector leyó fotogramas sueltos. */
export function frameSignalRange(
  result: AnalysisResult,
): { min: number; max: number } | null {
  const scores = result.frame_scores;
  if (!scores?.length) return null;
  return { min: Math.min(...scores), max: Math.max(...scores) };
}
