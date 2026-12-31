/* Types: bytes, file count and share per extension under the selected folder; a row sets the filter. */

import { getJSON } from '../shared/api.js';
import { rootInfo, state, query, val } from '../shared/state.js';
import { bar, esc, extLabel, fmtBytes, fmtNum, fmtPct, glyph, plural } from '../shared/fmt.js';

const $ = (id) => document.getElementById(id);

export async function loadTypes() {
  // The breakdown always covers every type; the filter only marks a row.
  const body = await getJSON('/api/types?' + query({}, true));
  $('typesMeta').textContent = fmtNum(body.count) + ' types in ' + body.folder.name;
  $('typesBar').innerHTML = body.types.slice(0, 8).map((t) => '<span style="width:' + t.share.toFixed(2) + '%"></span>').join('');
  $('typesList').innerHTML = body.types.map((t) => {
    const chip = t.ext ? '<span class="code-chip">' + esc(extLabel(t.ext)) + '</span>' : '<span class="lr-plain">' + esc(extLabel('')) + '</span>';
    return '<li data-label="' + esc(extLabel(t.ext).toLowerCase()) + '"><button type="button" class="list-row row-hover' + (state.type === t.ext ? ' is-selected' : '') + '" data-act="type" data-ext="' + esc(t.ext) + '" aria-pressed="' + (state.type === t.ext) + '" data-track="types-row">' +
      '<span class="rank">' + glyph('file-text') + '</span><span class="lr-name">' + chip + '</span>' +
      '<span class="lr-meta">' + plural(t.files, 'file') + ' · ' + fmtPct(t.share) + '</span>' +
      '<span class="lr-size">' + fmtBytes(val(t)) + '</span>' + bar(t.share) + '</button></li>';
  }).join('') + (body.count > body.types.length ? '<li class="rows-note">And ' + fmtNum(body.count - body.types.length) + ' smaller types.</li>' : '');
  applyFind();
  $('typesFilterLine').hidden = state.type === null;
  $('typesFilterText').innerHTML = state.type !== null ? 'Showing only <span class="code-chip">' + esc(extLabel(state.type)) + '</span> in every tab' : '';
}

/** Hides the type rows whose extension does not contain the find box's text. */
function applyFind() {
  const text = $('typesFind').value.trim().toLowerCase().replace(/^\./, '');
  $('typesList').querySelectorAll(':scope > li[data-label]').forEach((li) => {
    li.hidden = !!text && !li.dataset.label.replace(/^\./, '').includes(text);
  });
}

$('typesFind').addEventListener('input', applyFind);

// The type filter's options are read when the Filters sheet opens, never at boot: the first read after a scan or a restart takes seconds.
let options = { key: '', exts: [] };
const optionsKey = () => [state.root, state.scanId, state.basis].join('|');

/** The index changed under the same scan (a move to the Recycle Bin): read the options again. */
export function forgetTypeOptions() {
  options = { key: '', exts: [] };
}

/** The type filter's select: every type, the options already read for this root, and the chosen one. */
export function paintTypeSelect() {
  const known = options.key === optionsKey() ? options.exts : [];
  const exts = state.type !== null && !known.includes(state.type) ? [state.type, ...known] : known;
  $('typeSelect').innerHTML = '<option value="*">All types</option>' + exts.map((x) => '<option value="' + esc(x) + '"' +
    (x === state.type ? ' selected' : '') + '>' + esc(extLabel(x)) + '</option>').join('');
}

/** Fill the select with the root's heaviest types. */
export async function loadTypeOptions() {
  const r = rootInfo();
  const key = optionsKey();
  if (!r || !r.current || options.key === key) return;
  const body = await getJSON('/api/types?' + query({ folder: 0 }, true));
  // A root or basis chosen while this was on its way has its own read.
  if (key !== optionsKey()) return;
  options = { key, exts: body.types.map((t) => t.ext) };
  paintTypeSelect();
}
