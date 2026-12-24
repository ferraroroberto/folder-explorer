/* Largest: the top 10 files under the selected folder, each with its row menu (copy its path, open it or its
 * folder on this PC, bookmark it), and its top percentile.
 */

import { getJSON } from '../shared/api.js';
import { rootInfo, state, query, val } from '../shared/state.js';
import { bar, cloudMark, esc, fmtBytes, fmtNum, fmtPct, glyph, pct, plural } from '../shared/fmt.js';
import { bookmarkItem, markSign } from './shortlist.js';
import { NOT_HERE, askOpen, copyPathItem, diskPath } from '../explore/explore-actions.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';

const $ = (id) => document.getElementById(id);
// Wider than the vendored default: the menu's header is the file's full path.
const rowMenu = createRowMenu({ className: 'largest-menu', placement: { minWidth: 260 } });

export async function loadLargest() {
  const [top, p] = await Promise.all([
    getJSON('/api/top?' + query({ n: 10 })),
    getJSON('/api/percentile?' + query({ p: state.pct })),
  ]);
  renderTop(top);
  renderPercentile(p);
}

function renderTop(top) {
  const whole = val(top.folder);
  const below = top.path.slice(1).map((x) => x.name);
  const paths = top.files.map((f) => diskPath(rootInfo().path, [...below, ...f.path], f.name));
  $('topMeta').textContent = 'in ' + top.folder.name;
  $('topList').innerHTML = top.files.map((f, i) => {
    const p = pct(val(f), whole);
    const where = f.path.length ? f.path.join(' › ') : top.folder.name;
    return '<li class="row-item"><div class="list-row" title="' + esc(paths[i]) + '\nSize ' + fmtNum(f.size) + ' bytes · On disk ' + fmtNum(f.disk) + ' bytes"><span class="rank">' + (i + 1) + '</span>' +
      '<span class="lr-name"><span>' + esc(f.name) + '</span>' + cloudMark(f.online) + markSign(f) + '</span>' +
      '<span class="lr-where"><span class="lr-path">' + esc(where) + '</span><span class="lr-pct"> · ' + fmtPct(p) + '</span></span>' +
      '<span class="lr-size">' + fmtBytes(val(f)) + '</span>' + bar(p) + '</div>' +
      '<button type="button" class="icon-button row-kebab" data-kebab="' + i + '" aria-label="Actions for ' + esc(f.name) +
      '" data-track="largest-row-menu">' + glyph('ellipsis-vertical') + '</button></li>';
  }).join('') || '<li class="rows-note">' + (state.type !== null ? 'No files match the type filter.' : 'No files in this folder.') + '</li>';
  wireMenus(top, paths);
}

/** The actions of one row. The root and scan are the ones the row was drawn from, never a later selection. */
function fileActions(f, path, canOpen, root, scanId) {
  const open = (label, glyphName, verb, track) => ({
    label, glyph: glyphName, hidden: !canOpen, dataset: { track }, onTap: () => askOpen(root, scanId, 'file', f.id, verb),
  });
  return [
    copyPathItem(path, { dataset: { track: 'largest-copy-path' } }),
    open('Open file', 'external-link', 'open', 'largest-open-file'),
    open('Open folder', 'folder-open', 'reveal', 'largest-open-folder'),
    bookmarkItem(f.id),
  ];
}

// The header carries the whole path, which the row cuts off and a touch screen has no tooltip for.
function wireMenus(top, paths) {
  const root = state.root;
  $('topList').querySelectorAll('[data-kebab]').forEach((btn) => {
    const i = Number(btn.dataset.kebab);
    const f = top.files[i];
    const menu = rowMenu.attach(top.scan_id + ':' + f.id, btn, fileActions(f, paths[i], top.can_open, root, top.scan_id),
      { header: top.can_open ? paths[i] : paths[i] + '\n' + NOT_HERE });
    menu.dataset.surface = 'largest.row-menu';
  });
  rowMenu.endRender();
}

function renderPercentile(r) {
  if (!r.files) {
    $('pctBody').innerHTML = '<p class="rows-note">' + (state.type !== null ? 'No files match the type filter.' : 'No files in this folder.') + '</p>';
    return;
  }
  const where = r.where.map((w) => {
    const share = pct(w.bytes, r.bytes);
    return '<li><div class="list-row">' + glyph(w.name ? 'folder' : 'file-text') + '<span class="lr-name"><span>' + esc(w.name || 'In this folder') + '</span></span>' +
      '<span class="lr-meta">' + plural(w.files, 'file') + ' · ' + fmtPct(share) + ' of this group</span>' +
      '<span class="lr-size">' + fmtBytes(w.bytes) + '</span>' + bar(share) + '</div></li>';
  }).join('');
  $('pctBody').innerHTML = '<div class="pct-stat"><span class="pct-value">' + fmtPct(r.share) + '</span><span class="pct-text">of ' + fmtBytes(r.whole) +
    ' sits in the largest ' + r.p + '% of files: ' + fmtNum(r.count) + ' of ' + fmtNum(r.files) + ', each ' + fmtBytes(r.threshold) + ' or more.</span></div>' +
    '<span class="share-bar pct-bar" aria-hidden="true"><span style="width:' + Math.min(100, r.share).toFixed(2) + '%"></span></span>' +
    '<p class="sub-title">Where they are</p><ul class="rows">' + where + '</ul>';
}
