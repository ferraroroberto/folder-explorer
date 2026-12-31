/* One folder list Settings edits: the saved paths as rows, Remove in each row's menu, and an add row.
 *
 * The scan roots, the skip list, the email folders and the email excludes all
 * use it, so each is added to and removed from the same way. The list holds
 * no state of its own: ``onSave(next)`` saves the whole new list and resolves
 * to an error sentence, or null once the server took it and the caller has
 * re-rendered the lists from its answer.
 */

import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { confirmSheet } from '../doc/doc-confirm.js';
import { esc, glyph } from '../shared/fmt.js';

// The row's title: a path's last folder, which a long path would otherwise cut off.
const folderName = (p) => p.split(/[\\/]/).filter(Boolean).pop() || p;

/** The vendored menu builds its own element, so the app stamps the surface id on what `attach` returns. */
function surfaceMenu(ctl) {
  const attach = ctl.attach;
  ctl.attach = function (key, anchor, items, opts) {
    const menu = attach(key, anchor, items, opts);
    menu.dataset.surface = 'settings.folder-menu';
    return menu;
  };
  return ctl;
}

/**
 * Build a list into ``host``.
 * ``name``: the data-track stem (``roots``, ``exclude``, ``email-roots``, ``email-exclude``);
 * ``label``: the add field's accessible name; ``empty``: the line when the list is empty.
 */
export function folderList(host, { name, label, empty, onSave }) {
  host.classList.add('folder-list');
  host.dataset.list = name;
  host.innerHTML =
    '<ul class="action-rows folder-rows"></ul>' +
    '<form class="folder-add row-control-group" data-row-surface="edit" novalidate>' +
    '<label class="settings-row row-control row-control-add">' + glyph('plus', 'settings-row-icon') +
    '<input class="row-control-input" type="text" spellcheck="false" autocomplete="off" enterkeyhint="done" placeholder="Add a folder path" aria-label="' +
    esc(label) + '" data-track="' + name + '-add-input"></label>' +
    '</form><p class="row-note folder-error" role="alert"></p>';
  const rows = host.querySelector('.folder-rows');
  const form = host.querySelector('.folder-add');
  const input = form.querySelector('input');
  const error = host.querySelector('.folder-error');
  const menu = surfaceMenu(createRowMenu());
  let paths = [];

  async function commit(next) {
    error.textContent = '';
    const problem = await onSave(next);
    if (problem) error.textContent = problem;
    return !problem;
  }

  function render(list) {
    paths = list.slice();
    rows.innerHTML = paths.length ? paths.map((p, i) =>
      '<li class="action-row"><span class="action-row-main"><span class="action-row-title" title="' + esc(p) + '">' +
      esc(folderName(p)) + '</span><span class="action-row-meta mono">' + esc(p) + '</span></span><button type="button" class="icon-button action-row-kebab" data-i="' + i + '" aria-label="Actions for ' +
      esc(p) + '" data-track="' + name + '-row-menu">' + glyph('ellipsis-vertical') + '</button></li>').join('')
      : '<li class="rows-note folder-empty">' + esc(empty) + '</li>';
    rows.querySelectorAll('[data-i]').forEach((btn) => {
      const path = paths[Number(btn.dataset.i)];
      menu.attach(path, btn, [{
        label: 'Remove', glyph: 'minus', danger: true,
        onTap: async () => {
          const choice = await confirmSheet({
            title: 'Remove this folder?', path, view: 'folder-remove',
            text: 'Only the list changes: the folder and everything in it stay on disk.',
            actions: [{ value: 'remove', label: 'Remove', kind: 'danger' }],
          });
          if (choice === 'remove') commit(paths.filter((x) => x !== path));
        },
      }]);
    });
    menu.endRender();
  }

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const path = input.value.trim();
    if (!path) { error.textContent = 'Type a folder path first.'; return; }
    if (await commit([...paths, path])) input.value = '';
  });

  return { render, clearError: () => { error.textContent = ''; } };
}
