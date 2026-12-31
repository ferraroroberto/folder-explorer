/* Duplicates: the sheet of byte-identical files, and keeping one copy of a group.
 *
 * The groups are read when the sheet opens, from the indexes and the hashes a run on the Scans tab stored.
 * Tapping a copy keeps it: the confirm names what moves, and the server reads both again before any of it does.
 */

import { getJSON } from '../shared/api.js';
import { esc, fmtAgo, fmtBytes, glyph, plural } from '../shared/fmt.js';
import { showToast } from '../_vendored/surfaces/toast/toast.js';
import { moveFailure, sendMove, showResults } from '../reclaim/reclaim.js';

const $ = (id) => document.getElementById(id);
// Copies the confirm spells out; the rest are counted.
const NAMED = 6;

let data = null;
let pending = null;
let moving = false;
let onMoved = async () => {};

const refOf = (c) => ({ root: c.root, scan_id: c.scan_id, id: c.id });
const canMove = () => data !== null && data.move.mode !== 'off' && !moving;
/* What moves when ``kept`` stays: every other copy that may. */
const movedBy = (group, kept) => group.copies.filter((c) => c !== kept && c.movable);

function copyRow(group, g, copy, i) {
  const meta = copy.reason ? copy.reason + ' · ' + copy.where : copy.where;
  const keep = canMove() && movedBy(group, copy).length > 0;
  const tag = keep ? 'button type="button" data-keep="' + g + '" data-at="' + i + '" data-track="dupes-keep"' : 'div';
  return '<li class="row-item' + (keep ? ' row-hover' : '') + '"><' + tag + ' class="list-row row-main">' + glyph('file-text') +
    '<span class="lr-name"><span>' + esc(copy.name) + '</span></span>' +
    '<span class="lr-meta">' + esc(meta) + '</span>' +
    (keep ? '<span class="lr-size dupe-keep">Keep</span>' : '') + '</' + tag.split(' ')[0] + '></li>';
}

function section(group, g, open) {
  const rest = group.count - group.copies.length;
  return '<details class="reclaim-rule" data-group="' + g + '"' + (open ? ' open' : '') + '>' +
    '<summary data-track="dupes-group">' + glyph('chevron-right') + '<span class="reclaim-title">' + esc(group.copies[0].name) + '</span>' +
    '<span class="reclaim-count">' + plural(group.count, 'copy', 'copies') + ' · ' + fmtBytes(group.size) + ' each</span>' +
    '<span class="reclaim-size">' + fmtBytes(group.reclaim) + '</span></summary>' +
    '<ul class="rows dupe-copies">' + group.copies.map((c, i) => copyRow(group, g, c, i)).join('') + '</ul>' +
    (rest ? '<p class="rows-note">' + plural(rest, 'more copy', 'more copies') + ' not listed.</p>' : '') + '</details>';
}

function headline() {
  const run = data.run;
  if (!data.scanned_roots) return 'No scan has finished yet.';
  if (run.running) return 'A duplicates run is going: the list fills as it ends.';
  if (!run.finished_at) return 'Not checked yet: use Find duplicates on the Scans tab.';
  const checked = ' · checked ' + fmtAgo(run.finished_at);
  if (!data.total) return 'No identical files of ' + data.min_mb + ' MB or more' + checked;
  return plural(data.total, 'group') + ' of identical files · ' + fmtBytes(data.reclaim) + ' on disk could be freed' + checked;
}

function render() {
  const open = new Set([...$('dupesGroups').querySelectorAll('details[open]')].map((d) => d.dataset.group));
  $('dupesMeta').textContent = headline();
  $('dupesHow').textContent = data.move.reason;
  $('dupesGroups').innerHTML = data.groups.map((group, g) => section(group, g, open.has(String(g)))).join('');
  $('dupesFoot').textContent = (data.more ? 'The ' + data.groups.length + ' groups that free most are listed. ' : '') +
    (data.groups.length && canMove() ? 'Tap the copy to keep: the others go to the Recycle Bin. ' : '') +
    'Files of ' + data.min_mb + ' MB or more are compared, byte for byte.';
}

async function load() {
  try {
    data = await getJSON('/api/duplicates');
    render();
  } catch (e) {
    $('dupesMeta').textContent = 'The list could not be read.';
    showToast(e.message || 'Could not read the list', 'error');
  }
}

async function openSheet() {
  $('dupesResults').hidden = true;
  $('dupesGroups').innerHTML = '';
  $('dupesHow').textContent = '';
  $('dupesFoot').textContent = '';
  $('dupesMeta').textContent = 'Looking through the scan indexes…';
  data = null;
  $('dupesDialog').showModal();
  await load();
}

const line = (c) => '<li><span>' + esc(c.name) + '</span><span class="reclaim-where">' + esc(c.where) + '</span></li>';

function ask(group, kept) {
  const moved = movedBy(group, kept);
  const stays = group.count - 1 - moved.length;
  pending = { kept, moved };
  $('dupesConfirmKeep').innerHTML = line(kept);
  $('dupesConfirmText').textContent = 'This copy stays. ' + plural(moved.length, 'other copy', 'other copies') + ', ' +
    fmtBytes(moved.reduce((sum, c) => sum + c.disk, 0)) + ' on disk, will go to the Recycle Bin of the PC:';
  const named = moved.slice(0, NAMED).map(line);
  if (moved.length > NAMED) named.push('<li><span>and ' + (moved.length - NAMED) + ' more</span></li>');
  $('dupesConfirmList').innerHTML = named.join('');
  $('dupesConfirmStays').textContent = plural(stays, 'more copy stays', 'more copies stay') + ' too: the list says why.';
  $('dupesConfirmStays').hidden = !stays;
  $('dupesConfirm').showModal();
}

async function move() {
  const { kept, moved } = pending;
  const mode = data.move.mode;
  $('dupesConfirm').close();
  moving = true;
  render();
  $('dupesMeta').textContent = 'Reading the copies in full, then moving…';
  try {
    const answer = await sendMove('/api/duplicates', { keep: refOf(kept), move: moved.map(refOf) }, mode);
    // Copies share a name, so each line says which folder it is about.
    showResults({ ...answer, results: answer.results.map((r) => ({ ...r, name: r.name ? r.name + ' in ' + r.where : '' })) }, $('dupesResults'));
    $('dupesMeta').textContent = 'Updating the totals…';
    await onMoved();
  } catch (e) {
    showToast(moveFailure(e), 'error');
  } finally {
    moving = false;
    await load();
  }
}

/** Wire the opener, the sheet and its confirm; ``opts.onMoved()`` reloads the views behind it. */
export function initDuplicates(opts) {
  onMoved = opts.onMoved;
  $('dupesOpen').addEventListener('click', openSheet);
  $('dupesGroups').addEventListener('click', (e) => {
    const row = e.target.closest('[data-keep]');
    if (!row) return;
    const group = data.groups[Number(row.dataset.keep)];
    ask(group, group.copies[Number(row.dataset.at)]);
  });
  $('dupesConfirmMove').addEventListener('click', move);
}
