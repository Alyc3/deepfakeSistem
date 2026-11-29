/** Alertas globales centradas. Compatible con las llamadas existentes a showToast. */
export type AlertType = "success" | "error" | "warning" | "info";
export interface AlertOptions { type?: AlertType; title?: string; duration?: number; }
let timer: ReturnType<typeof setTimeout> | null = null;

export function hideAlert(): void {
  if (timer) clearTimeout(timer);
  timer = null;
  const alert = document.getElementById("toast");
  if (alert) alert.hidden = true;
}

export function showAlert(message: string, options: AlertOptions = {}): void {
  const alert = document.getElementById("toast");
  if (!alert) return;
  hideAlert();
  const type = options.type ?? "info";
  const titles = { success: "Operación completada", error: "No se pudo completar", warning: "Revisa la información", info: "Información" };
  alert.dataset.type = type;
  const content = alert.querySelector<HTMLElement>("[data-alert-content]")!;
  content.setAttribute("role", type === "error" ? "alert" : "status");
  alert.querySelector<HTMLElement>("[data-alert-title]")!.textContent = options.title ?? titles[type];
  alert.querySelector<HTMLElement>("[data-alert-message]")!.textContent = message;
  alert.querySelector<HTMLElement>("[data-alert-icon]")!.textContent = { success: "✓", error: "!", warning: "!", info: "i" }[type];
  alert.hidden = false;
  const duration = options.duration ?? (type === "error" ? 8000 : 5000);
  if (duration > 0) timer = setTimeout(hideAlert, duration);
}

export function showToast(message: string): void { showAlert(message); }

/** Confirmación reutilizable: cancelar o Escape nunca autoriza la acción. */
export function confirmAlert(message: string, options: { title?: string; confirmLabel?: string } = {}): Promise<boolean> {
  const dialog = document.getElementById("global-confirm") as HTMLDialogElement | null;
  if (!dialog || dialog.open) return Promise.resolve(false);
  hideAlert();
  dialog.querySelector<HTMLElement>("#global-confirm-title")!.textContent = options.title ?? "Confirmar acción";
  dialog.querySelector<HTMLElement>("#global-confirm-message")!.textContent = message;
  dialog.querySelector<HTMLElement>("[data-confirm-accept]")!.textContent = options.confirmLabel ?? "Confirmar";
  dialog.returnValue = "cancel";
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "confirm"), { once: true });
    dialog.showModal();
  });
}
