/* Scans: the Duplicate files card: "Find duplicates", the run's progress and what the last one found. */

import { getJSON, postJSON, ApiError } from '../shared/api.js';
import { bar, esc, fmtAgo, fmtBytes, fmtNum, pct } from '../shared/fmt.js';
import { showToast } from '../_vendored/surfaces/toast/toast.js';
import { singleFlight, startPoll } from '../_vendored/data/poll/poll.js';
import { state } from '../shared/state.js';

const $ = (id) => document.getElementById(id);
// How often the card re-reads while a run is going; the same cadence as the folder scans.
const POLL_MS = 2000;
// Reads to wait for a started run's row before giving up on it: its process takes a moment to appear.
const START_READS = 8;

let body = null;
let poll = null;
// The newest run's id when a start was asked, until a newer one shows or START_READS pass.
let starting = null;

const newest = () => (body && body.last ? body.last.id : 0);
const busy = () => !!body && (body.running || starting !== null);

/* A live run's bar and line. Its first step counts files, its second the bytes of the full reads. */
function progress(c) {
  if (c.files === undefined) return '<span>Counting files…</span>';
  const [done, total, text] = c.phase === 2
    ? [c.done_bytes, c.total_bytes, 'Reading matching files in full: ' + fmtBytes(c.done_bytes) + ' of ' + fmtBytes(c.total_bytes)]
    : [c.done_files, c.files, 'Comparing the start and end: ' + fmtNum(c.done_files) + ' of ' + fmtNum(c.files) + ' files'];
  return bar(pct(done, total || 1)) + '<span>' + esc(text) + '</span>';
}

function note() {
  // The server's derived state, never the run row's own text: a dead process leaves a row that still says running.
  const files = 'files of ' + body.min_mb + ' MB or more';
  if (body.state === 'unknown') return 'Cannot tell whether a run is going: ' + body.reason + '.';
  if (body.running) return 'Reading ' + files + ' that share a size. Only files on this PC are read.';
  if (body.attention) return 'Last run: ' + body.reason + '.';
  if (body.last) return body.last.message + '. See Duplicates on the Largest tab.';
  return 'Finds ' + files + ' that are byte for byte the same. Only files on this PC are read.';
}

function render() {
  $('findDupes').disabled = !body || busy() || body.state === 'unknown';
  $('findDupes').textContent = busy() ? 'Finding…' : 'Find duplicates';
  const live = !!body && body.running && !!body.last;
  $('dupesProgress').hidden = !live;
  $('dupesProgress').innerHTML = live ? progress(body.last.counts || {}) : '';
  $('dupesCardMeta').textContent = !body ? '' : body.finished_at ? 'Checked ' + fmtAgo(body.finished_at) : 'Not checked yet';
  $('dupesCardNote').textContent = body ? note() : 'The state of the duplicates run could not be read.';
}

const read = singleFlight(async () => {
  try {
    body = await getJSON('/api/duplicates/status');
  } catch (e) {
    body = null;
  }
  if (starting !== null) {
    starting.reads += 1;
    if (newest() !== starting.id || starting.reads >= START_READS) starting = null;
  }
  render();
});

// A run is going and its card is on screen; the vendored poll itself stops while the page is hidden.
const watching = () => state.tab === 'scans' && busy();

export async function loadDupeScans(once = read) {
  await once();
  if (poll) poll.stop();
  poll = startPoll(read, POLL_MS, { activeWhile: watching });
}

async function find() {
  try {
    const before = newest();
    await postJSON('/api/duplicates/run', {});
    starting = { id: before, reads: 0 };
    showToast('Looking for duplicates');
  } catch (e) {
    showToast(e instanceof ApiError && e.status === 409 ? 'A duplicates run is already going' : e.message, 'error');
  }
  await loadDupeScans(read.fresh);
}

export function initDupeScans() {
  $('findDupes').addEventListener('click', find);
}
