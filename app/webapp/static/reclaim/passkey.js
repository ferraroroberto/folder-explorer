/* Passkeys: Settings' Passkeys sheet, and the WebAuthn calls a move from another device answers.
 *
 * The PC opens a short window; the other device, signed in, enrols inside it. The server sends and reads
 * WebAuthn's JSON form, with base64url strings where the browser API wants bytes.
 */

import { deleteJSON, getJSON, postJSON } from '../shared/api.js';
import { esc, glyph, plural } from '../shared/fmt.js';
import { showToast } from '../_vendored/surfaces/toast/toast.js';
import { confirmSheet } from '../doc/doc-confirm.js';

const $ = (id) => document.getElementById(id);

function toBytes(text) {
  const bin = atob(String(text).replace(/-/g, '+').replace(/_/g, '/'));
  return Uint8Array.from(bin, (c) => c.charCodeAt(0)).buffer;
}

function toText(buffer) {
  return btoa(String.fromCharCode(...new Uint8Array(buffer))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

const withBytes = (list) => (list || []).map((c) => ({ ...c, id: toBytes(c.id) }));

function supported() {
  if (!window.PublicKeyCredential) throw new Error('This browser has no passkey support');
}

function answer(credential, fields) {
  const response = {};
  fields.forEach((f) => { response[f] = credential.response[f] ? toText(credential.response[f]) : null; });
  return { id: credential.id, rawId: toText(credential.rawId), type: credential.type, response };
}

/** Answer the server's assertion options with this device's passkey. */
export async function assertWith(options) {
  supported();
  const publicKey = { ...options, challenge: toBytes(options.challenge), allowCredentials: withBytes(options.allowCredentials) };
  const credential = await navigator.credentials.get({ publicKey });
  return answer(credential, ['authenticatorData', 'clientDataJSON', 'signature', 'userHandle']);
}

async function createWith(options) {
  supported();
  const publicKey = {
    ...options,
    challenge: toBytes(options.challenge),
    user: { ...options.user, id: toBytes(options.user.id) },
    excludeCredentials: withBytes(options.excludeCredentials),
  };
  const credential = await navigator.credentials.create({ publicKey });
  return answer(credential, ['attestationObject', 'clientDataJSON']);
}

function deviceName() {
  const agent = navigator.userAgent;
  const known = ['iPhone', 'iPad', 'Android', 'Macintosh', 'Windows'].find((name) => agent.includes(name));
  return known === 'Macintosh' ? 'Mac' : known || 'Device';
}

function deviceRow(d, pc) {
  const used = d.last_used ? 'Last used ' + d.last_used.slice(0, 10) : 'Added ' + String(d.added_at).slice(0, 10);
  const remove = pc ? '<button type="button" class="icon-button" data-passkey-remove="' + esc(d.id) + '" aria-label="Remove the passkey of ' + esc(d.label) +
    '" title="Remove" data-track="passkey-remove">' + glyph('trash-2') + '</button>' : '';
  return '<div class="settings-row">' + glyph('shield-check', 'settings-row-icon') + '<span class="settings-row-text"><span class="settings-row-label">' +
    esc(d.label) + '</span><span class="settings-row-hint">' + esc(used) + '</span></span>' + remove + '</div>';
}

function render(status) {
  const n = status.devices.length;
  $('valPasskeys').textContent = n ? plural(n, 'device') : 'None';
  $('passkeyDevices').innerHTML = status.devices.map((d) => deviceRow(d, status.pc)).join('');
  $('passkeyDevices').hidden = !n;
  $('passkeyWindow').hidden = !status.pc;
  $('passkeyAdd').hidden = status.pc || !status.window_left || !!status.problem;
  const open = status.window_left ? 'A new device can be added for ' + Math.ceil(status.window_left / 60) + ' more min. ' : '';
  $('passkeyNote').textContent = status.pc
    ? (status.window_left ? open + 'On that device, open Settings, then Passkeys.' : 'To add a phone: allow it here, then open Settings, then Passkeys on the phone.')
    : status.problem ? status.problem[0].toUpperCase() + status.problem.slice(1) + '.'
      : status.window_left ? open : 'To add this device, first allow it from Settings, then Passkeys on the PC.';
}

/** Read the devices and the window; called each time Settings or the sheet opens. */
export async function loadPasskeys() {
  try {
    render(await getJSON('/api/passkey'));
  } catch (e) {
    $('valPasskeys').textContent = 'Unknown';
  }
}

async function enrol() {
  const options = await postJSON('/api/passkey/enroll/begin', { label: deviceName() });
  await postJSON('/api/passkey/enroll/finish', await createWith(options));
  showToast('Passkey added: this device can move to the Recycle Bin');
  await loadPasskeys();
}

async function remove(id) {
  const ok = await confirmSheet({
    title: 'Remove this passkey?', text: 'That device can no longer move anything until it is added again.',
    view: 'passkey-remove', actions: [{ value: 'remove', label: 'Remove', kind: 'danger' }],
  });
  if (ok === 'remove') render(await deleteJSON('/api/passkey/devices/' + encodeURIComponent(id)));
}

const fail = (e) => showToast(e.name === 'NotAllowedError' ? 'The passkey was cancelled' : e.message || 'Could not change the passkeys', 'error');

export function initPasskeys() {
  $('passkeyWindow').addEventListener('click', () => postJSON('/api/passkey/window', {}).then(render).catch(fail));
  $('passkeyAdd').addEventListener('click', () => enrol().catch(fail));
  $('passkeyDevices').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-passkey-remove]');
    if (btn) remove(btn.dataset.passkeyRemove).catch(fail);
  });
}
