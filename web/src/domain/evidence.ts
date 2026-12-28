/**
 * Dominio — Material cuestionado.
 *
 * Reglas de admisión de la evidencia: qué formatos acepta el laboratorio y
 * hasta qué tamaño. Solo se analizan videos.
 */

export const MAX_FILE_SIZE = 10 * 1024 * 1024; // 10 MB

/**
 * El backend solo admite estos `content_type` (backend/app/forensic_workflow.py).
 * Se derivan de la extensión porque el navegador deja `file.type` vacío en
 * varios contenedores de video (.mkv, .avi).
 */
export const MIME_TYPES: Record<string, string> = {
  ".mp4": "video/mp4",
  ".mov": "video/quicktime",
  ".avi": "video/x-msvideo",
  ".mkv": "video/x-matroska",
  ".webm": "video/webm",
};

/** Filtro del selector de archivos del navegador. */
export const ACCEPT_ATTRIBUTE = Object.keys(MIME_TYPES).join(",");

/** Motivo con que se rechaza cualquier archivo que no sea un video admitido. */
export const UNSUPPORTED_FORMAT = "Formato no soportado. Solo se analizan videos MP4, MOV, AVI, MKV o WebM.";

/** Material admitido, listo para la vista previa y para el análisis. */
export interface EvidenceFile {
  expectedSha256?: string;
  name: string;
  size: number;
  mime: string;
  /** Los bytes vivos que entregó el navegador. */
  blob: File;
}

export type EvidenceInspection =
  | { ok: true; file: EvidenceFile }
  | { ok: false; error: string };

function extensionOf(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot === -1 ? "" : name.slice(dot).toLowerCase();
}

export function mimeFor(name: string): string | null {
  return MIME_TYPES[extensionOf(name)] ?? null;
}

/**
 * Valida un archivo elegido por el perito: tipo soportado y tamaño.
 * Devuelve los metadatos que necesita la interfaz o el motivo del rechazo.
 */
export function inspectFile(file: File): EvidenceInspection {
  const mime = mimeFor(file.name) ?? file.type;
  if (!Object.values(MIME_TYPES).includes(mime)) {
    return { ok: false, error: UNSUPPORTED_FORMAT };
  }

  if (file.size === 0) {
    return { ok: false, error: "El archivo está vacío o no se pudo leer." };
  }

  if (file.size > MAX_FILE_SIZE) {
    return { ok: false, error: "El archivo es demasiado grande. Máximo 10MB." };
  }

  return {
    ok: true,
    file: {
      name: file.name,
      size: file.size,
      mime,
      blob: file,
    },
  };
}
