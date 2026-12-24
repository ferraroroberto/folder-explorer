/* Reclaimable: the sheet of caches and temp data each rule matched, and moving them to the Recycle Bin.
 *
 * The list is read when the sheet opens (a large drive takes seconds), never at page load. A move names the
 * listed rows by rule and id, asks first with the total, and from another device answers a passkey check
 * bound to exactly those rows. Clean all is those same moves, one request per group that moves together.
 */

import { ApiError, getJSON, postJSON } from '../shared/api.js';
import { esc, fmtBytes, glyph, plural } from '../shared/fmt.js';
import { showToast } from '../_vendored/surfaces/toast/toast.js';
import { assertWith } from './passkey.js';

const $ = (id) => document.getElementById(id);
// Names the confirm sheet spells out; the rest are counted.
const NAMED = 6;

let data = null;
let pending = [];
let pendingGroups = null;
let moving = false;
let onMoved = async () => {};

const itemOf = (m) => ({ rule: m.rule, root: m.root, scan_id: m.scan_id, kind: m.kind, id: m.id });
const total = (matches) => matches.reduce((sum, m) => sum + m.disk, 0);
const canMove = () => data !== null && data.move.mode !== 'off' && !moving;
const lines = (items) => items.join('');

/** The groups Clean all moves: every rule whose matches move together, with the matches that can move. */
const cleanGroups = () => data.rules.filter((r) => r.action === 'all')
  .map((r) => ({ title: r.title, more: r.more, matches: r.matches.filter((m) => m.movable) })).filter((g) => g.matches.length);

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
  const groups = canMove() ? cleanGroups() : [];
  $('reclaimCleanAll').hidden = !groups.length;
  $('reclaimCleanAll').textContent = 'Clean all · ' + fmtBytes(total(groups.flatMap((g) => g.matches))) + '…';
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
  $('reclaimCleanAll').hidden = true;
  $('reclaimRules').innerHTML = '';
  $('reclaimHow').textContent = '';
  $('reclaimMeta').textContent = 'Looking through the scan indexes…';
  data = null;
  $('reclaimDialog').showModal();
  await load();
}

function ask(matches) {
  pending = matches;
  pendingGroups = null;
  $('reclaimConfirmNote').hidden = true;
  $('reclaimConfirmText').textContent = plural(matches.length, 'item') + ', ' + fmtBytes(total(matches)) + ' on disk, will go to the Recycle Bin of the PC.';
  const named = matches.slice(0, NAMED).map((m) => '<li><span>' + esc(m.name) + '</span><span class="reclaim-where">' + esc(m.where) + '</span></li>');
  if (matches.length > NAMED) named.push('<li><span>and ' + (matches.length - NAMED) + ' more</span></li>');
  $('reclaimConfirmList').innerHTML = named.join('');
  $('reclaimConfirm').showModal();
}

/** What Clean all leaves out, and what it moves only in part, said before it asks. */
function cleanNote(groups, mode) {
  const alone = data.rules.filter((r) => r.action === 'one').map((r) => [r.title, r.matches.filter((m) => m.movable).length]).filter((x) => x[1]);
  const parts = ['The Recycle Bin itself is not emptied.'];
  if (alone.length) parts.push('Left out, because each moves on its own: ' + alone.map(([t, n]) => t + ' (' + n + ')').join(', ') + '.');
  const cut = groups.filter((g) => g.more);
  if (cut.length) parts.push('Only the listed matches move; ' + cut.map((g) => plural(g.more, 'smaller match', 'smaller matches') + ' in ' + g.title).join(', ') + ' follow in a later run.');
  if (mode === 'passkey') parts.push('Each group asks for your passkey, after a tap on Continue.');
  return parts.join(' ');
}

function askAll(groups, mode) {
  const all = groups.flatMap((g) => g.matches);
  pending = [];
  pendingGroups = groups;
  $('reclaimConfirmText').textContent = plural(all.length, 'item') + ', ' + fmtBytes(total(all)) + ' on disk, in ' + plural(groups.length, 'group') +
    ', will go to the Recycle Bin of the PC.';
  $('reclaimConfirmList').innerHTML = lines(groups.map((g) => '<li><span>' + esc(g.title) + '</span><span class="reclaim-where">' +
    plural(g.matches.length, 'item') + ' · ' + fmtBytes(total(g.matches)) + '</span></li>'));
  $('reclaimConfirmNote').textContent = cleanNote(groups, mode);
  $('reclaimConfirmNote').hidden = false;
  $('reclaimConfirm').showModal();
}

/** Ask for the move at ``base`` (``/api/reclaim`` or ``/api/duplicates``), answering a passkey first from another device. */
export async function sendMove(base, body, mode) {
  if (mode === 'passkey') body.passkey = await assertWith(await postJSON(base + '/challenge', body));
  return postJSON(base + '/move', body);
}

export const moveFailure = (e) => (e.name === 'NotAllowedError' ? 'The passkey check was cancelled' : e.message || 'Could not move');

const warn = (text, cls) => '<li' + (cls ? ' class="' + cls + '"' : '') + '>' + glyph('triangle-alert') + '<span>' + text + '</span></li>';

/** One line for each item an answer did not move, with its reason. */
const heldLines = (answer, cls) => answer.results.filter((r) => r.status !== 'moved').map((r) => warn('<strong>' + esc(r.name || 'An item') + '</strong> ' +
  (r.status === 'not_confirmed' ? 'not confirmed: ' : 'not moved: ') + esc(r.reason), cls));

const staleLines = (names) => [...new Set(names)].map((name) => warn('The totals of ' + esc(name) + ' are right after its next scan.'));

/** What did not move, and why, kept in ``list`` above the sheet's rows until the sheet is opened again. */
export function showResults(answer, list) {
  const moved = answer.results.filter((r) => r.status === 'moved').length;
  if (moved) showToast('Moved ' + plural(moved, 'item') + ' to the Recycle Bin');
  else showToast('Nothing was moved', 'error');
  const out = [...heldLines(answer), ...staleLines(answer.stale_roots)];
  list.innerHTML = lines(out);
  list.hidden = !out.length;
}

/** A tap on Continue before the next group, so each passkey answer follows one; false when the sheet is closed instead. */
function waitForTap(label) {
  const button = $('reclaimContinue');
  const dialog = $('reclaimDialog');
  if (!dialog.open) return Promise.resolve(false);
  button.textContent = label;
  button.hidden = false;
  return new Promise((resolve) => {
    const done = (go) => {
      button.hidden = true;
      button.removeEventListener('click', yes);
      dialog.removeEventListener('close', no);
      resolve(go);
    };
    const yes = () => done(true);
    const no = () => done(false);
    button.addEventListener('click', yes);
    dialog.addEventListener('close', no);
  });
}

/** One group's request: its report lines, how many moved, and why the run must stop, or an empty string. */
async function moveGroup(group, mode, stale) {
  const title = group.title;
  try {
    const answer = await sendMove('/api/reclaim', { items: group.matches.map(itemOf) }, mode);
    const moved = answer.results.filter((r) => r.status === 'moved').length;
    stale.push(...answer.stale_roots);
    const ok = moved === answer.results.length;
    const head = '<li' + (ok ? ' class="is-ok"' : '') + '>' + glyph(ok ? 'check' : 'triangle-alert') + '<span><strong>' + esc(title) + '</strong> ' +
      plural(moved, 'item') + ' moved' + (ok ? '' : ', ' + (answer.results.length - moved) + ' not moved') + '</span></li>';
    const unconfirmed = answer.results.some((r) => r.status === 'not_confirmed');
    return { out: [head, ...heldLines(answer, 'is-sub')], moved, stop: unconfirmed ? 'a move was not confirmed, so nothing after it was attempted' : '' };
  } catch (e) {
    if (e.name === 'NotAllowedError') return { out: [warn('<strong>' + esc(title) + '</strong> not moved: the passkey check was cancelled')], moved: 0, stop: 'the passkey check was cancelled' };
    // An answer below 500 refused the request before anything moved; no answer, or a server error, says nothing about it.
    if (e instanceof ApiError && e.status < 500) return { out: [warn('<strong>' + esc(title) + '</strong> not moved: ' + esc(e.message))], moved: 0, stop: '' };
    return { out: [warn('<strong>' + esc(title) + '</strong> not confirmed: ' + esc(e.message || 'no answer'))], moved: 0,
      stop: 'a move was not confirmed, so nothing after it was attempted' };
  }
}

/** Clean all: each group in turn, one request each; a group that fails does not stop the next, an unconfirmed move does. */
async function cleanAll(groups, mode) {
  const out = [];
  const stale = [];
  let moved = 0;
  let stop = '';
  moving = true;
  render();
  try {
    for (const [i, group] of groups.entries()) {
      const label = plural(group.matches.length, 'item');
      if (!stop && mode === 'passkey' && i > 0) {
        $('reclaimMeta').textContent = 'Group ' + (i + 1) + ' of ' + groups.length + ' is next: tap Continue, then answer your passkey.';
        if (!(await waitForTap('Continue: ' + group.title + ' · ' + label))) stop = 'the sheet was closed before the next tap';
      }
      if (stop) {
        out.push(warn('<strong>' + esc(group.title) + '</strong> not attempted'));
        continue;
      }
      $('reclaimMeta').textContent = 'Cleaning group ' + (i + 1) + ' of ' + groups.length + ': ' + group.title + ' · ' + label + '…';
      const done = await moveGroup(group, mode, stale);
      out.push(...done.out);
      moved += done.moved;
      stop = done.stop;
    }
    if (stop) out.unshift(warn('Stopped: ' + esc(stop) + '.'));
    out.push(...staleLines(stale));
    $('reclaimResults').innerHTML = lines(out);
    $('reclaimResults').hidden = false;
    if (moved) showToast('Moved ' + plural(moved, 'item') + ' to the Recycle Bin');
    else showToast('Nothing was moved', 'error');
    $('reclaimMeta').textContent = 'Updating the totals…';
    await onMoved();
  } catch (e) {
    showToast(moveFailure(e), 'error');
  } finally {
    moving = false;
    await load();
  }
}

async function move() {
  if (pendingGroups) {
    const groups = pendingGroups;
    const mode = data.move.mode;
    $('reclaimConfirm').close();
    await cleanAll(groups, mode);
    return;
  }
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
  $('reclaimCleanAll').addEventListener('click', () => askAll(cleanGroups(), data.move.mode));
  $('reclaimConfirmMove').addEventListener('click', move);
}
