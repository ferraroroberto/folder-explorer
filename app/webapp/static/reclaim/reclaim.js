/* Reclaimable: the sheet of caches and temp data each rule matched, and moving them to the Recycle Bin.
 *
 * The list is read when the sheet opens (a large drive takes seconds), never at page load. A move names the
 * listed rows by rule and id, asks first with the total, and from another device answers a passkey check
 * bound to exactly those rows.
 */

import { getJSON, postJSON } from '../api.js';
import { esc, fmtBytes, glyph, plural } from '../fmt.js';
import { showToast } from '../_vendored/toast/toast.js';
import { assertWith } from './passkey.js';

const $ = (id) => document.getElementById(id);
// Names the confirm sheet spells out; the rest are counted.
const NAMED = 6;

let data = null;
let pending = [];
let moving = false;
let onMoved = async () => {};

const itemOf = (m) => ({ rule: m.rule, root: m.root, scan_id: m.scan_id, kind: m.kind, id: m.id });
const total = (matches) => matches.reduce((sum, m) => sum + m.disk, 0);
const canMove = () => data !== null && data.move.mode !== 'off' && !moving;

function row(match, i) {
  const meta = match.reason ? match.reason + ' · ' + match.where : match.where;
  const move = match.movable && canMove()
    ? '<button type="button" class="icon-button row-mark" data-move="' + match.rule + '" data-at="' + i + '" aria-label="Move ' + esc(match.name) +
      ' to the Recycle Bin" title="Move to Recycle Bin" data-track="reclaim-move">' + glyph('trash-2') + '</button>'
    : '';
  return '<li class="row-item' + (match.reason ? ' is-held' : '') + '"><div class="list-row">' + glyph(match.kind === 'folder' ? 'folder' : 'file-text') +
    '<span class="lr-name"><span>' + esc(match.name) + '</span></span>' +
    '<span class="lr-meta" title="' + esc(meta) + '">' + esc(meta) + '</span>' +
    '<span class="lr-size">' + fmtBytes(match.disk) + '</span></div>' + move + '</li>';
}

function section(rule, open) {
  const movable = rule.matches.filter((m) => m.movable);
  const some = rule.more ? 'these ' + movable.length : movable.length < rule.count ? movable.length + ' of ' + rule.count : 'all ' + movable.length;
  const all = rule.action === 'all' && movable.length > 1 && canMove()
    ? '<button type="button" class="button-tint reclaim-all" data-move-all="' + rule.key + '" data-track="reclaim-move-all">Move ' + some +
      ' · ' + fmtBytes(total(movable)) + '…</button>'
    : '';
  const more = rule.more ? '<p class="rows-note">The ' + rule.matches.length + ' heaviest are listed; ' + plural(rule.more, 'smaller match', 'smaller matches') +
    ' follow once these are gone.</p>' : '';
  return '<details class="reclaim-rule" data-rule="' + rule.key + '"' + (open ? ' open' : '') + '>' +
    '<summary data-track="reclaim-rule">' + glyph('chevron-right') + '<span class="reclaim-title">' + esc(rule.title) + '</span>' +
    '<span class="reclaim-count">' + plural(rule.count, 'match', 'matches') + '</span><span class="reclaim-size">' + fmtBytes(rule.disk) + '</span></summary>' +
    '<p class="row-note">' + esc(rule.why) + '</p>' + all + '<ul class="rows reclaim-rows">' + rule.matches.map(row).join('') + '</ul>' + more + '</details>';
}

function render() {
  const open = new Set([...$('reclaimRules').querySelectorAll('details[open]')].map((d) => d.dataset.rule));
  $('reclaimMeta').textContent = !data.scanned_roots ? 'No scan has finished yet.'
    : !data.rules.length ? 'Nothing to reclaim in the latest scans.'
      : data.movable_count ? fmtBytes(data.movable_disk) + ' on disk can be moved · ' + plural(data.movable_count, 'item')
        : 'Nothing here can be moved.';
  $('reclaimHow').textContent = data.move.reason;
  $('reclaimRules').innerHTML = data.rules.map((r) => section(r, open.has(r.key))).join('');
}

async function load() {
  try {
    data = await getJSON('/api/reclaim');
    render();
  } catch (e) {
    $('reclaimMeta').textContent = 'The list could not be read.';
    showToast(e.message || 'Could not read the list', 'error');
  }
}

async function openSheet() {
  $('reclaimResults').hidden = true;
  $('reclaimRules').innerHTML = '';
  $('reclaimHow').textContent = '';
  $('reclaimMeta').textContent = 'Looking through the scan indexes…';
  data = null;
  $('reclaimDialog').showModal();
  await load();
}

function ask(matches) {
  pending = matches;
  $('reclaimConfirmText').textContent = plural(matches.length, 'item') + ', ' + fmtBytes(total(matches)) + ' on disk, will go to the Recycle Bin of the PC.';
  const named = matches.slice(0, NAMED).map((m) => '<li><span>' + esc(m.name) + '</span><span class="reclaim-where">' + esc(m.where) + '</span></li>');
  if (matches.length > NAMED) named.push('<li><span>and ' + (matches.length - NAMED) + ' more</span></li>');
  $('reclaimConfirmList').innerHTML = named.join('');
  $('reclaimConfirm').showModal();
}

/** Ask for the move at ``base`` (``/api/reclaim`` or ``/api/duplicates``), answering a passkey first from another device. */
export async function sendMove(base, body, mode) {
  if (mode === 'passkey') body.passkey = await assertWith(await postJSON(base + '/challenge', body));
  return postJSON(base + '/move', body);
}

export const moveFailure = (e) => (e.name === 'NotAllowedError' ? 'The passkey check was cancelled' : e.message || 'Could not move');

/** What did not move, and why, kept in ``list`` above the sheet's rows until the sheet is opened again. */
export function showResults(answer, list) {
  const held = answer.results.filter((r) => r.status !== 'moved');
  const moved = answer.results.length - held.length;
  if (moved) showToast('Moved ' + plural(moved, 'item') + ' to the Recycle Bin');
  else showToast('Nothing was moved', 'error');
  const lines = held.map((r) => '<li>' + glyph('triangle-alert') + '<span><strong>' + esc(r.name || 'An item') + '</strong> ' +
    (r.status === 'not_confirmed' ? 'not confirmed: ' : 'not moved: ') + esc(r.reason) + '</span></li>');
  answer.stale_roots.forEach((name) => lines.push('<li>' + glyph('triangle-alert') + '<span>The totals of ' + esc(name) + ' are right after its next scan.</span></li>'));
  list.innerHTML = lines.join('');
  list.hidden = !lines.length;
}

async function move() {
  const items = pending.map(itemOf);
  const mode = data.move.mode;
  $('reclaimConfirm').close();
  moving = true;
  render();
  $('reclaimMeta').textContent = 'Moving ' + plural(items.length, 'item') + '…';
  try {
    showResults(await sendMove('/api/reclaim', { items }, mode), $('reclaimResults'));
    $('reclaimMeta').textContent = 'Updating the totals…';
    await onMoved();
  } catch (e) {
    showToast(moveFailure(e), 'error');
  } finally {
    moving = false;
    await load();
  }
}

/** Wire the opener, the sheet and its confirm; ``opts.onMoved()`` reloads the views behind it. */
export function initReclaim(opts) {
  onMoved = opts.onMoved;
  $('reclaimOpen').addEventListener('click', openSheet);
  $('reclaimRules').addEventListener('click', (e) => {
    const one = e.target.closest('[data-move]');
    const all = e.target.closest('[data-move-all]');
    if (!one && !all) return;
    const key = one ? one.dataset.move : all.dataset.moveAll;
    const rule = data.rules.find((r) => r.key === key);
    ask(one ? [rule.matches[Number(one.dataset.at)]] : rule.matches.filter((m) => m.movable));
  });
  $('reclaimConfirmMove').addEventListener('click', move);
}
