/**
 * Interfaz — Cámara de evidencia.
 *
 * Ingesta del material (selector o arrastre) y vista previa a tamaño
 * completo. En el navegador los bytes ya están en un
 * objeto `File`, así que la reproducción es nativa mediante un Blob URL: no
 * hace falta ningún puente al sistema de archivos.
 */
import type { EvidenceFile, EvidenceInspection } from "@domain/evidence";
import { el } from "../dom";
import { state } from "../state";
import { lab } from "../lab";
import { showToast } from "../toast";
import { clearLog } from "../analysis-log";
import { clearAnalysisOutputs } from "../presenters/clear";
import { clearCustody, registerEvidenceDigest, wireCustody } from "./custody.controller";

// Blob URL de la vista previa actual; se revoca al sustituirlo para no
// acumular memoria.
let previewObjectUrl: string | null = null;

function clearPreviewUrl(): void {
  if (previewObjectUrl) {
    URL.revokeObjectURL(previewObjectUrl);
    previewObjectUrl = null;
  }
}

function renderPreview(file: EvidenceFile | null): void {
  el.preview.replaceChildren();
  clearPreviewUrl();
  if (!file) {
    el.previewFrame.hidden = true;
    return;
  }

  previewObjectUrl = URL.createObjectURL(file.blob);

  const video = document.createElement("video");
  video.src = previewObjectUrl;
  video.controls = true;
  video.preload = "metadata";
  video.playsInline = true;
  el.preview.appendChild(video);
  el.previewFrame.hidden = false;
}

export function setFile(file: EvidenceFile | null): void {
  state.file = file;
  el.dropzoneLabel.textContent = file
    ? file.name
    : "Deposita aquí el video cuestionado";
  el.analyze.disabled = !file || state.loading;
  el.reset.hidden = !file;
  renderPreview(file);
  // La huella se calcula en cuanto entra el material: es lo primero que el
  // perito necesita para el acta de recepción.
  void registerEvidenceDigest();
}

function handleInspection(inspection: EvidenceInspection): void {
  if (!inspection.ok) {
    showToast(inspection.error);
    return;
  }
  clearAnalysisOutputs();
  clearLog("Material cargado. Ejecuta el análisis cuando estés listo.");
  setFile(inspection.file);
}

/** Punto de entrada común: venga de donde venga el archivo, se valida igual. */
export function admitFile(file: File): void {
  handleInspection(lab().selectEvidence(file));
}

function resetAll(): void {
  clearAnalysisOutputs();
  clearLog();
  clearCustody();
  setFile(null);
  el.fileInput.value = "";
}

function openFilePicker(): void {
  el.fileInput.click();
}

function wireDragAndDrop(): void {
  // Sin esto, soltar un archivo haría que el navegador lo abriese y
  // abandonase el laboratorio.
  window.addEventListener("dragover", (event) => event.preventDefault());
  window.addEventListener("drop", (event) => event.preventDefault());

  el.dropzone.addEventListener("dragover", (event) => {
    event.preventDefault();
    el.dropzone.classList.add("dragging");
  });

  el.dropzone.addEventListener("dragleave", () => {
    el.dropzone.classList.remove("dragging");
  });

  el.dropzone.addEventListener("drop", (event) => {
    event.preventDefault();
    el.dropzone.classList.remove("dragging");
    const dropped = event.dataTransfer?.files?.[0];
    if (!dropped) return;
    admitFile(dropped);
  });
}

export function wireEvidence(): void {
  wireCustody();
  el.dropzone.addEventListener("click", openFilePicker);

  el.fileInput.addEventListener("change", () => {
    const picked = el.fileInput.files?.[0];
    if (picked) admitFile(picked);
    // Se limpia para que elegir dos veces el mismo archivo vuelva a disparar
    // el evento.
    el.fileInput.value = "";
  });

  el.reset.addEventListener("click", resetAll);

  wireDragAndDrop();
}
