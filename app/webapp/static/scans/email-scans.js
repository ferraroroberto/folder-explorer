/* Scans: the email index card: what the last run did, failed files, "Index emails now" and one folder. */

import { getJSON, postJSON, ApiError } from '../shared/api.js';
import { bar, esc, fmtAgo, fmtNum, pct, winPath } from '../shared/fmt.js';
import { showToast } from '../_vendored/surfaces/toast/toast.js';
import { singleFlight, startPoll } from '../_vendored/data/poll/poll.js';
import { isOn, onFeaturesChange, state } from '../shared/state.js';

const $ =(id) => document.getElementById(id);
// How often the card re-reads the run history while a run is going; the same cadence as the folder scans.
const POLL_MS = 2000;

let body = null;
let poll = null;

const MB = 1024 * 1024;

function stat(value, label, tone, act) {
  const tag = act ? 'button type="button" data-email-act="' + act + '" data-track="email-' + act + '"' : 'div';
  return '<' + tag + ' class="stat"><div class="stat-value' + (tone ? ' ' + tone : '') + '">' + value + '</div>' +
    '<div class="stat-label">' + esc(label) + '</div></' + tag.split(' ')[0] + '>';
}

// The last two folders of a path: an email folder as a select or a run names it.
const shortPath = (p) => p.split(/[\\/]/).filter(Boolean).slice(-2).join('\\');

// A live run's progress: a bar over the files that need a read, then what the run has done so far.
// The counts are the stage's own, stored on the running row (an empty row means it is still listing files).
function progress(c) {
  if (c.to_index === undefined) return '<span class="run-counts">Counting files…</span>';
  const unchanged = fmtNum(c.unchanged || 0) + ' unchanged';
  if (!c.to_index) return '<span class="run-counts">Nothing new to index · ' + unchanged + '</span>';
  const parts = [fmtNum(c.done || 0) + ' of ' + fmtNum(c.to_index) + ' indexed (' + Math.floor(pct(c.done || 0, c.to_index)) + '%)',
    fmtNum(c.downloaded || 0) + ' downloaded · ' + Math.round((c.downloaded_bytes || 0) / MB) + ' MB'];
  if (c.failed) parts.push(fmtNum(c.failed) + ' failed');
  if (c.waiting) parts.push(fmtNum(c.waiting) + ' waiting for budget');
  parts.push(unchanged);
  return bar(pct(c.done || 0, c.to_index)) + '<span class="run-counts">' + esc(parts.join(' · ')) + '</span>';
}

function runRow(r) {
  const live = r.live;
  const warn = r.attention;
  const scope = r.scope === 'all' ? 'Every email folder' : shortPath(r.scope);
  return '<li class="run-row"><span class="mark' + (live ? ' is-live' : warn ? ' is-warn' : '') + '" aria-hidden="true"></span><span>' +
    '<strong>' + esc(scope + ' · ' + fmtAgo(r.started_at)) + '</strong>' +
    esc((live ? 'Indexing now' : r.message || r.reason || r.state) + (r.trigger === 'cli' ? ' · nightly or command line' : '')) +
    (live ? progress(r.counts || {}) : '') + '</span></li>';
}

function render() {
  const card = $('emailCard');
  card.hidden = !body;
  if (!body) return;
  const last = body.runs.find((r) => r.status === 'ok');
  const c = last ? last.counts : {};
  $('emailMeta').textContent = body.ready ? fmtNum(body.indexed) + ' emails' : 'Not built yet';
  $('emailStats').innerHTML =
    stat(fmtNum(body.indexed), 'Indexed') +
    stat(fmtNum((c.new || 0) + (c.changed || 0) + (c.reread || 0)), 'New or changed, last run') +
    stat(fmtNum(c.downloaded || 0) + ' · ' + Math.round((c.downloaded_bytes || 0) / MB) + ' MB', 'Downloaded, last run') +
    (body.budget_mb !== null || c.waiting ? stat(fmtNum(c.waiting || 0), 'Waiting for budget', c.waiting ? 'tone-attention-text' : '') : '') +
    stat(fmtNum(body.failed), 'Failed reads', body.failed ? 'tone-danger-text' : '', body.failed ? 'failures' : '');
  $('emailScope').innerHTML = body.roots.map((r) => '<option value="' + esc(r) + '" title="' + esc(r) + '">' + esc(shortPath(r)) + '</option>').join('');
  const off = body.stage_problem;
  const unsure = body.state === 'unknown';
  $('indexEmails').disabled = !!off || body.running || unsure;
  $('indexOne').disabled = !!off || body.running || unsure || !body.roots.length;
  $('indexEmails').textContent = body.running ? 'Indexing…' : 'Index emails now';
  $('emailNote').textContent = !body.folders.length ? 'No email folders yet: add one in Settings, Email folders.'
    : !body.ready ? 'Not set up here: ' + body.problem + '.' : off ? 'Indexing is off here: ' + off + '.'
    : unsure ? 'Cannot tell whether an index run is going: ' + body.reason + '.'
    : 'Folders, exclusions and the download limit are in Settings.';
  $('emailRuns').innerHTML = body.runs.length ? body.runs.map(runRow).join('') : '<li class="rows-note">No runs yet.</li>';
}

const readStatus = singleFlight(async () => {
  // The Email block off: the card is gone and nothing asks the server about the index.
  if (!isOn('email')) {
    body = null;
  } else {
    try {
      body = await getJSON('/api/email/status');
    } catch (e) {
      body = null;
    }
  }
  render();
});

// A run is going and its card is on screen; the vendored poll itself stops while the page is hidden.
const watching = () => state.tab === 'scans' && isOn('email') && !!body && body.running;

export async function loadEmailScans(read = readStatus) {
  await read();
  if (poll) poll.stop();
  poll = startPoll(readStatus, POLL_MS, { activeWhile: watching });
}

async function start(root) {
  try {
    await postJSON('/api/email/index', root ? { root } : {});
    showToast(root ? 'Indexing that folder' : 'Indexing the email folders');
  } catch (e) {
    showToast(e instanceof ApiError && e.status === 409 ? 'The email index is already updating' : e.message, 'error');
  }
  setTimeout(() => loadEmailScans(readStatus.fresh), 500);
}

async function showFailures() {
  const d = $('failuresDialog');
  try {
    const f = await getJSON('/api/email/failures');
    $('failuresBody').innerHTML = f.failures.length ? '<ul class="rows">' + f.failures.map((x) =>
      '<li class="fail-row"><span class="mono">' + esc(winPath(x.path)) + '</span><span class="why">' + esc(x.reason) + '</span></li>').join('') + '</ul>' +
      (f.total > f.failures.length ? '<p class="rows-note">The newest ' + f.failures.length + ' of ' + fmtNum(f.total) + '.</p>' : '') +
      '<p class="rows-note">A file that failed is read again only once it changes.</p>'
      : '<p class="rows-note">No failed reads.</p>';
  } catch (e) {
    showToast(e.message, 'error');
    return;
  }
  d.showModal();
}

export function initEmailScans() {
  // The block going off clears the card and the poll; going on reads the index's state again, with no restart.
  onFeaturesChange(() => loadEmailScans(readStatus.fresh));
  $('indexEmails').addEventListener('click', () => start(null));
  $('indexOne').addEventListener('click', () => start($('emailScope').value));
  $('emailInfo').addEventListener('click', () => $('emailInfoDialog').showModal());
  $('emailStats').addEventListener('click', (e) => { if (e.target.closest('[data-email-act="failures"]')) showFailures(); });
}

