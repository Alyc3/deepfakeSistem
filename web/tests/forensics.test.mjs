import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
const moduleUrl = (source) => `data:text/javascript;base64,${Buffer.from(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText).toString('base64')}`;
const source = readFileSync(new URL('../src/infrastructure/http/http-forensics-api.ts', import.meta.url), 'utf8');
const { createHttpForensicsApi } = await import(moduleUrl(source));
globalThis.window = new EventTarget();
const file = { name: 'fixture.mp4', mime: 'video/mp4', size: 4, blob: new File(['test'], 'fixture.mp4', { type: 'video/mp4' }) };

const { inspectFile, ACCEPT_ATTRIBUTE } = await import(moduleUrl(readFileSync(new URL('../src/domain/evidence.ts', import.meta.url), 'utf8')));

test('only videos are admitted, whatever type the browser declares', () => {
  for (const name of ['a.jpg', 'a.PNG', 'a.gif', 'a.webp', 'a.pdf', 'a']) {
    const inspection = inspectFile(new File(['x'], name, { type: name === 'a' ? 'image/jpeg' : '' }));
    assert.equal(inspection.ok, false, name);
    assert.match(inspection.error, /Solo se analizan videos/);
  }
  assert.doesNotMatch(ACCEPT_ATTRIBUTE, /jpg|png|gif/);
  // Los navegadores dejan vacío el tipo de .mkv y .avi: se deduce de la extensión.
  assert.equal(inspectFile(new File(['x'], 'clip.MKV')).file.mime, 'video/x-matroska');
  assert.equal(inspectFile(new File(['x'], 'sin-extension', { type: 'video/mp4' })).file.mime, 'video/mp4');
  assert.equal(inspectFile(new File([], 'vacio.mp4')).ok, false);
});

test('declared reception hash reaches the server instead of being silently replaced', async () => {
  const expected = 'a'.repeat(64);
  globalThis.fetch = async (_url, options) => {
    assert.equal(options.body.get('expected_sha256'), expected);
    assert.equal(options.credentials, 'same-origin');
    assert.equal(options.headers?.Authorization, undefined);
    return Response.json({ prediction: 'Real', archive: { retention_verified: true } });
  };
  const result = await createHttpForensicsApi(() => true).analyze({ ...file, expectedSha256: expected });
  assert.equal(result.ok, true);
});
test('a failed preservation is never presented as a completed analysis', async () => {
  globalThis.fetch = async () => Response.json({ detail: 'Archivo no confirmado' }, { status: 503 });
  const result = await createHttpForensicsApi(() => true).analyze(file);
  assert.equal(result.ok, false);
  assert.equal(result.error, 'Archivo no confirmado');
});
test('human conclusions are sent through the authenticated BFF as a new revision', async () => {
  const archive = { case_id: 'case-test', report_id: 'report-test', objects: [] };
  globalThis.fetch = async (url, options) => {
    assert.equal(url, '/api/forensics/cases/case-test/reports/report-test/finalize');
    assert.equal(options.method, 'POST');
    assert.equal(options.credentials, 'same-origin');
    assert.deepEqual(JSON.parse(options.body), { expert_conclusions: 'Reviewed' });
    return Response.json(archive);
  };
  const result = await createHttpForensicsApi(() => true).finalizeReport(archive, 'Reviewed');
  assert.equal(result.ok, true);
});
test('an unauthenticated browser does not submit evidence', async () => {
  globalThis.fetch = async () => { throw new Error('Unexpected network request'); };
  assert.equal((await createHttpForensicsApi(() => false).analyze(file)).ok, false);
});
