/* The Search tab's side parts: query chips, saved and recent searches, filters or display options, and facets.
 *
 * Every chip, filter and facet writes its operator into the box, then the box
 * runs the search, so the two never disagree.
 */

import { LABEL, getOp, serialize, tokenize, withOp } from './query.js';
import { S, $, box, effectiveMode, recent, recentOpen, shortFolder } from './search-state.js';
import { esc, fmtNum, glyph, plural } from '../shared/fmt.js';
import { paintFilterTrigger } from '../filters/filter-trigger.js';
import { bindDateRow } from '../_vendored/controls/row-control/date-row.js';

// --------------------------------------------------------------- chips

export function renderChips() {
  const toks = effectiveMode() === 'emails' ? tokenize(box().value) : [];
  const ops = toks.filter((t) => t.key);
  $('queryChips').innerHTML = ops.map((t, i) =>
    '<button type="button" class="qchip' + (t.neg ? ' is-not' : '') + '" data-chip="' + i + '" aria-label="Remove ' +
    esc((t.neg ? 'not ' : '') + LABEL[t.key] + ' ' + t.val) + '" data-track="chip-remove">' +
    '<span class="q-key">' + esc(LABEL[t.key]) + '</span><span class="q-val" data-user-content>' + esc(t.val) + '</span>' + glyph('x') + '</button>').join('');
}

/** The box without its ``n``-th operator chip. */
export function withoutChip(n) {
  const toks = tokenize(box().value);
  const at = toks.map((t, i) => (t.key ? i : -1)).filter((i) => i >= 0)[n];
  if (at !== undefined) toks.splice(at, 1);
  return serialize(toks);
}

// ------------------------------------------------------- saved / recent

export function renderSaved() {
  const mode = effectiveMode();
  const mine = S.saved.filter((s) => s.mode === mode);
  $('savedRow').innerHTML = mine.map((s) =>
    '<span class="saved-item"><button type="button" class="saved-chip" data-saved="' + s.id + '" title="' + esc(s.query) +
    '" data-track="saved-search">' + glyph('bookmark') + '<span data-user-content>' + esc(s.name) + '</span></button>' +
    '<button type="button" class="icon-button saved-remove" data-unsave="' + s.id + '" aria-label="Forget ' + esc(s.name) +
    '" data-track="saved-remove">' + glyph('x') + '</button></span>').join('') +
    (mode && mode !== 'docs' ? '<button type="button" class="button-ghost" id="saveSearch" data-track="bookmark-query">Bookmark query</button>' : '');
}

export function renderRecent() {
  const mode = effectiveMode();
  const list = mode ? recent(mode) : [];
  const show = !box().value.trim() && list.length > 0;
  const open = recentOpen();
  $('recentList').hidden = !show;
  $('recentList').innerHTML = !show ? '' :
    '<div class="recent-bar"><button type="button" class="recent-head" aria-expanded="' + open + '" aria-controls="recentItems" data-track="recent-fold">' +
    '<span>Recent</span><span class="recent-count">' + list.length + '</span>' + glyph('chevron-right', 'summary-chevron') + '</button>' +
    '<button type="button" class="button-ghost recent-clear" data-track="recent-clear">Clear</button></div>' +
    '<ul class="recent-items" id="recentItems"' + (open ? '' : ' hidden') + '>' + list.map((r) =>
      '<li class="row-hover"><button type="button" class="recent-item row-main" data-recent="' + esc(r) + '" data-track="recent-search">' + glyph('clock') +
      '<span data-user-content>' + esc(r) + '</span></button>' +
      '<button type="button" class="icon-button recent-remove" data-unrecent="' + esc(r) + '" aria-label="Remove ' + esc(r) +
      '" data-track="recent-remove">' + glyph('x') + '</button></li>').join('') + '</ul>';
}

// ------------------------------------------------------------- filters

const field = (id, label, ph, track) => '<label class="settings-row row-control"><span class="settings-row-label">' + label +
  '</span><input class="row-control-input" id="' + id + '" type="text" placeholder="' + esc(ph) + '" autocomplete="off" spellcheck="false" data-track="' + track + '"></label>';

// A date row: typed as YYYY-MM-DD, or picked with the native input laid over the row.
const dateField = (id, label, track) => '<div class="settings-row row-control row-control-dated"><span class="settings-row-label">' + label +
  '</span><input class="row-control-input" id="' + id + '" type="text" placeholder="YYYY-MM-DD" aria-label="' + label + '" autocomplete="off" data-track="' + track + '">' +
  '<button type="button" class="icon-button" aria-label="Pick the ' + label.toLowerCase() + ' date" data-track="' + track + '-open">' + glyph('calendar-days') + '</button>' +
  '<input class="row-control-date" type="date" tabindex="-1" aria-hidden="true" data-track="' + track + '-pick"></div>';

const switchHtml = (id, label, track) => '<button type="button" class="toggle" role="switch" aria-checked="false" id="' + id +
  '" aria-label="' + esc(label) + '" data-track="' + track + '"><span class="knob"></span><span class="toggle-label">OFF</span></button>';

const switchRow = (id, label, track) => '<label class="settings-row"><span class="settings-row-label">' + label +
  '</span><span class="switch-slot">' + switchHtml(id, label, track) + '</span></label>';

function setSwitchState(id, on) {
  const b = $(id);
  if (!b) return;
  b.classList.toggle('on', on);
  b.setAttribute('aria-checked', String(on));
  b.querySelector('.toggle-label').textContent = on ? 'ON' : 'OFF';
}

function emailFiltersHtml() {
  const dates = [['any', 'Any', 'date-any'], ['30d', '30 days', 'date-30d'], ['year', 'This year', 'date-year'], ['range', 'Range', 'date-range']];
  return '<div class="ff"><span class="ff-label">Date</span><span class="segmented" role="group" aria-label="Date" id="fDateSeg">' +
    dates.map(([v, l, t]) => '<button type="button" class="segmented-item" aria-pressed="false" data-value="' + v + '" data-track="' + t + '">' + l + '</button>').join('') +
    '</span></div>' +
    '<div class="row-control-group" id="fRange" data-row-surface="edit" hidden>' +
    dateField('fAfter', 'After', 'date-after') + dateField('fBefore', 'Before', 'date-before') + '</div>' +
    '<div class="row-control-group" data-row-surface="edit">' +
    field('fFrom', 'From', 'name or address', 'filter-from') +
    field('fTo', 'To', 'name or address', 'filter-to') +
    field('fCc', 'Cc', 'name or address', 'filter-cc') +
    field('fSubject', 'Subject or topic', 'any words', 'filter-subject') +
    field('fFile', 'Attachment name', 'e.g. pdf', 'filter-file') +
    field('fIn', 'In folder', 'part of the folder path', 'filter-folder') +
    '<label class="settings-row row-control"><span class="settings-row-label">Size</span><select class="settings-row-select" id="fLarger" data-track="filter-size">' +
    '<option value="">Any size</option><option value="1M">Larger than 1 MB</option><option value="5M">Larger than 5 MB</option>' +
    '<option value="10M">Larger than 10 MB</option></select>' + glyph('chevron-down', 'settings-row-chevron') + '</label>' +
    switchRow('fHas', 'Has an attachment', 'filter-has') + switchRow('fFlag', 'Flagged only', 'filter-flagged') + '</div>';
}

function folderOptionsHtml() {
  return '<div class="ff-line"><span>Hide leading levels</span><span class="stepper">' +
    '<button type="button" class="icon-button" id="skipDown" aria-label="Show one more level" data-track="skip-down">' + glyph('minus') + '</button>' +
    '<span class="num" id="skipVal"></span>' +
    '<button type="button" class="icon-button" id="skipUp" aria-label="Hide one more level" data-track="skip-up">' + glyph('plus') + '</button></span></div>' +
    '<div class="ff-line"><span>One result per folder of people</span>' + switchHtml('pruneSwitch', 'One result per folder of people', 'prune') + '</div>' +
    '<p class="row-note">A folder whose subfolders are email addresses shows once, with a count.</p>' +
    '<div class="ff-line"><span>Show OneDrive folders once</span>' + switchHtml('onedriveSwitch', 'Show OneDrive folders once', 'onedrive-prevails') + '</div>' +
    '<p class="row-note">A folder in a synced OneDrive library shows as the OneDrive row, not also under its drive.</p>';
}

let builtFor = null;

const isoDay = (v) => (/^\d{4}-\d{2}-\d{2}$/.test(v) ? v : '');

/** The date segment the box's date operators amount to. */
function dateMode(toks) {
  const nt = getOp(toks, 'newer_than');
  const after = getOp(toks, 'after');
  const before = getOp(toks, 'before');
  if (nt === '30d' && !after && !before) return '30d';
  if (after === String(new Date().getFullYear()) && !before && !nt) return 'year';
  return after || before || nt ? 'range' : 'any';
}

/** The sheet's settings that differ from their default, one phrase each: the box's operators and a newest-first sort, or the folder display options. */
function activeFilters(mode) {
  if (mode === 'folders') {
    const fs = S.status.folder_search;
    return [].concat(
      fs.skip_levels ? ['hiding ' + plural(fs.skip_levels, 'level')] : [],
      fs.prune_people ? [] : ['every folder of people'],
      fs.onedrive_prevails ? [] : ['OneDrive folders under their drives'],
    );
  }
  if (mode !== 'emails') return [];
  return tokenize(box().value).filter((t) => t.key).map((t) => (t.neg ? 'not ' : '') + LABEL[t.key].toLowerCase() + ' ' + t.val)
    .concat(S.sort === 'newest' ? ['newest first'] : []);
}

export function renderFilters() {
  const mode = effectiveMode();
  // Documents has nothing to filter or sort, so its tab keeps the search field alone.
  $('searchFiltersOpen').hidden = mode === 'docs';
  if (builtFor !== mode) {
    builtFor = mode;
    $('filtersBody').innerHTML = mode === 'folders' ? folderOptionsHtml() : mode === 'emails' ? emailFiltersHtml() : '';
    // A picked day is then handled as a typed one.
    $('filtersBody').querySelectorAll('.row-control-dated').forEach((row) => bindDateRow(row, () => {
      row.querySelector('.row-control-input').dispatchEvent(new Event('input', { bubbles: true }));
    }));
  }
  paintFilterTrigger($('searchFiltersOpen'), activeFilters(mode));
  $('sortGroup').hidden = mode !== 'emails';
  $('sortSeg').querySelectorAll('.segmented-item').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.value === S.sort)));
  if (mode === 'folders') {
    const fs = S.status.folder_search;
    $('skipVal').textContent = String(fs.skip_levels);
    setSwitchState('pruneSwitch', fs.prune_people);
    setSwitchState('onedriveSwitch', fs.onedrive_prevails);
    return;
  }
  if (mode !== 'emails') return;
  const toks = tokenize(box().value);
  const set = (id, v) => { const el = $(id); if (el && document.activeElement !== el) el.value = v; };
  [['fFrom', 'from'], ['fTo', 'to'], ['fCc', 'cc'], ['fSubject', 'subject'], ['fFile', 'filename'], ['fIn', 'in'], ['fLarger', 'larger']]
    .forEach(([id, key]) => set(id, getOp(toks, key)));
  set('fAfter', isoDay(getOp(toks, 'after')));
  set('fBefore', isoDay(getOp(toks, 'before')));
  setSwitchState('fHas', getOp(toks, 'has') === 'attachment');
  setSwitchState('fFlag', getOp(toks, 'is') === 'flagged');
  const dm = dateMode(toks);
  $('fDateSeg').querySelectorAll('.segmented-item').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.value === dm)));
  $('fRange').hidden = dm !== 'range';
}

/** The box after the date segment ``value`` was picked. */
export function withDate(value) {
  const toks = tokenize(box().value).filter((t) => !['after', 'before', 'newer_than'].includes(t.key));
  if (value === '30d') toks.push({ neg: false, key: 'newer_than', val: '30d' });
  if (value === 'year') toks.push({ neg: false, key: 'after', val: String(new Date().getFullYear()) });
  if (value === 'range') toks.push({ neg: false, key: 'after', val: (new Date().getFullYear() - 1) + '-01-01' });
  return serialize(toks);
}

/** Filter inputs and the operator each one writes. */
export const FIELD_OPS = { fFrom: 'from', fTo: 'to', fCc: 'cc', fSubject: 'subject', fFile: 'filename', fIn: 'in', fLarger: 'larger', fAfter: 'after', fBefore: 'before' };

export const toggled = (key, on, val) => withOp(box().value, key, on ? '' : val);

// --------------------------------------------------------------- facets

function facetChip(op, val, label, count, pressed, track, own = false) {
  return '<button type="button" class="chip facet" data-op="' + op + '" data-val="' + esc(val) + '" aria-pressed="' + pressed +
    '" title="' + esc(label) + '" data-track="' + track + '"><span class="facet-label"' + (own ? ' data-user-content' : '') + '>' + esc(label) + '</span> <span class="chip-count">' + fmtNum(count) + '</span></button>';
}

export function renderFacets() {
  const f = S.facets;
  const group = $('facetsGroup');
  group.hidden = effectiveMode() !== 'emails';
  if (group.hidden) return;
  if (!f) { $('facetsBody').innerHTML = '<p class="row-note">Nothing to refine yet.</p>'; return; }
  const toks = tokenize(box().value);
  const section = (title, items) => (items.length ? '<div class="facet-group"><span class="facet-title">' + title + '</span><div class="chip-group facet-chips" role="group" aria-label="' + title + '">' + items.join('') + '</div></div>' : '');
  const from = getOp(toks, 'from');
  const inF = getOp(toks, 'in');
  const senders = f.senders.map((s) => facetChip('from', s.value, s.name || s.value, s.count, from === s.value, 'facet-sender', true));
  const folders = f.folders.map((x) => facetChip('in', x.value, shortFolder(x.value), x.count, inF === x.value, 'facet-folder', true));
  const years = f.years.map((y) => facetChip('year', y.value, y.value, y.count,
    getOp(toks, 'after') === y.value + '-01-01' && getOp(toks, 'before') === y.value + '-12-31', 'facet-year'));
  const more = [];
  if (f.attachments) more.push(facetChip('has', 'attachment', 'Attachments', f.attachments, getOp(toks, 'has') === 'attachment', 'facet-attachments'));
  if (f.flagged) more.push(facetChip('is', 'flagged', 'Flagged', f.flagged, getOp(toks, 'is') === 'flagged', 'facet-flagged'));
  $('facetsBody').innerHTML = (section('Sender', senders) + section('Folder', folders) + section('Year', years) + section('Has', more)) ||
    '<p class="row-note">Nothing to refine yet.</p>';
}

/** The box after a facet chip was tapped: on adds its operator, off takes it away. */
export function withFacet(op, val, on) {
  if (op !== 'year') return withOp(box().value, op, on ? '' : val);
  const toks = tokenize(box().value).filter((t) => !['after', 'before', 'newer_than'].includes(t.key));
  if (!on) toks.push({ neg: false, key: 'after', val: val + '-01-01' }, { neg: false, key: 'before', val: val + '-12-31' });
  return serialize(toks);
}

/** Forget which mode the filters were built for: the next render rebuilds them. */
export function resetFilters() {
  builtFor = null;
}
