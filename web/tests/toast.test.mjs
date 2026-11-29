import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
const code = ts.transpileModule(readFileSync(new URL('../src/ui/client/toast.ts', import.meta.url), 'utf8'), { compilerOptions: { module: ts.ModuleKind.ESNext } }).outputText;
const { showAlert, hideAlert, showToast, confirmAlert } = await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`);
test('global alerts replace content safely, support variants and close', () => {
  const nodes = new Map();
  const alert = { hidden: true, dataset: {}, querySelector(selector) {
    if (!nodes.has(selector)) nodes.set(selector, { textContent: '', setAttribute(key, value) { this[key] = value; } });
    return nodes.get(selector);
  } };
  globalThis.document = { getElementById: () => alert };
  try {
    showAlert('Expediente creado', { type: 'success', duration: 0 });
    assert.equal(alert.hidden, false);
    assert.equal(alert.dataset.type, 'success');
    assert.equal(nodes.get('[data-alert-content]').role, 'status');
    showAlert('<b>Error</b>', { type: 'error', duration: 0 });
    assert.equal(nodes.get('[data-alert-message]').textContent, '<b>Error</b>');
    assert.equal(nodes.get('[data-alert-content]').role, 'alert');
    hideAlert(); assert.equal(alert.hidden, true);
    showToast('Aviso existente'); assert.equal(alert.dataset.type, 'info');
  } finally { hideAlert(); delete globalThis.document; }
});

test('confirmation requires explicit acceptance and resets previous answers', async () => {
  let onClose;
  const dialog = { open: false, returnValue: '', querySelector: () => ({}),
    addEventListener: (_type, callback) => { onClose = callback; },
    showModal() { this.open = true; },
    close(value) { if (value !== undefined) this.returnValue = value; this.open = false; onClose(); },
  };
  globalThis.document = { getElementById: (id) => id === 'global-confirm' ? dialog : null };
  try {
    const accepted = confirmAlert('Crear caso');
    assert.equal(dialog.open, true);
    assert.equal(await confirmAlert('Duplicado'), false);
    dialog.close('confirm'); assert.equal(await accepted, true);
    const cancelled = confirmAlert('Otro caso');
    dialog.close(); assert.equal(await cancelled, false);
    const explicitCancel = confirmAlert('Otro caso');
    dialog.close('cancel'); assert.equal(await explicitCancel, false);
  } finally { delete globalThis.document; }
});
