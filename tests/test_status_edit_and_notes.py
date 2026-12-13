"""Status-page Edit and notes Edit Notes (1.0.7 adjacent fixes).

Pins for the two fixes Sassan ordered before 1.0.7:
- status.html must load the serialNumbers module, because the
  legacy openEditModal in script.js calls the bare
  window.addSerialNumberInput, which only exists on pages that load
  the js/index.js module tree. Without it the Edit button throws
  ReferenceError and the modal never opens.
- The legacy openEditModal method detection must infer the
  exact-date method from zero duration plus an expiration date: the
  status page passes raw API objects that never went through the
  list processing that computes original_input_method, so without
  the inference an exact-date warranty opens with the duration
  method selected and all-zero duration, and the legacy save
  validation refuses it.
- notes.js must disable the Edit Notes button for non-owners, the
  same as the Edit Warranty button, because notes save through the
  same ownership-gated PUT.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def test_status_page_loads_serial_numbers_module():
    html = (REPO / "frontend" / "status.html").read_text()
    assert 'type="module"' in html
    assert "js/components/serialNumbers.js" in html


def test_legacy_edit_modal_infers_exact_date_method():
    edit_modal = (REPO / "frontend" / "js" / "components" / "editModal.js").read_text()
    assert "warranty.original_input_method === 'exact_date' || isExactMethodByDuration(warranty)" in edit_modal
    assert "warranty.warranty_duration_years || 0" in edit_modal


def test_notes_modal_disables_edit_notes_for_non_owners():
    notes = (REPO / "frontend" / "js" / "components" / "notes.js").read_text()
    assert "refs.editBtn.disabled = !canEdit" in notes
    assert "refs.editBtn.title = tNotes('warranties.view_only_not_your_warranty', 'View only - not your warranty')" in notes
    assert "refs.editWarrantyBtn.disabled = !canEdit" in notes
    assert "refs.editWarrantyBtn.title = tNotes('warranties.view_only_not_your_warranty', 'View only - not your warranty')" in notes


def test_status_page_disables_edit_button_for_non_owners():
    status_js = (REPO / "frontend" / "status.js").read_text()
    assert "function canEditWarranty(warrantyUserId)" in status_js
    assert "user_id: warranty.user_id" in status_js
    assert "tStatus('warranties.view_only_not_your_warranty', 'View only - not your warranty')" in status_js
    assert 'disabled title="${viewOnlyTitle}"' in status_js


def test_total_value_card_has_z_index_above_charts():
    css = (REPO / "frontend" / "style.css").read_text()
    selector = '.status-card[data-status="total_value"] {'
    assert selector in css
    idx = css.index(selector)
    block = css[idx:css.index("}", idx) + 1]
    assert "z-index:" in block


def test_warranty_list_stops_after_logout_before_second_fetch():
    controller = (
        REPO / "frontend" / "js" / "controllers" / "warrantyListController.js"
    ).read_text()
    first_fetch = controller.index("const primary = await listWarranties(")
    set_store = controller.index("setWarranties(processed,", first_fetch)
    between = controller[first_fetch:set_store]
    assert "includeArchived: lastLoadedIncludesArchived" in controller
    assert "if (!authService.isAuthenticated())" in between
    # Single combined fetch for All view means no follow-up archived fetch can fire after logout.
    assert "listWarranties({ scope, archived: true })" not in between


def test_notes_modal_renders_team_entry_thread():
    """Team note entries (next release): the notes modal must carry the
    thread container, sort control, and add box, fetch entries when it
    opens, and render each entry's author and time with textContent,
    never interpolated into HTML."""
    notes = (REPO / "frontend" / "js" / "components" / "notes.js").read_text()
    assert 'id="notesThreadHeader"' in notes
    assert 'id="notesSortSelect"' in notes
    assert 'id="notesThread"' in notes
    assert 'id="notesAddTextarea"' in notes
    assert 'id="addNoteEntryBtn"' in notes
    assert "fetch(`/api/warranties/${state.warrantyId}/notes`" in notes
    assert "new Date(entry.created_at).toLocaleString()" in notes
    assert "meta.textContent = entry.username + ' - ' + when" in notes
    assert "text.textContent = entry.text" in notes
    assert "del.className = 'note-entry-delete'" in notes
    assert "del.setAttribute('aria-label', deleteLabel)" in notes
    assert "icon.className = 'fas fa-trash'" in notes
    assert "btn-danger note-entry-delete" not in notes
    assert "refs.editBtn.disabled = !canEdit" in notes
    css = (REPO / "frontend" / "style.css").read_text()
    assert ".notes-thread-header {" in css
    assert ".notes-sort-select {" in css
    assert ".note-entry {" in css
    assert "display: flex;" in css
    assert ".note-entry-delete {" in css
    assert "width: 40px;" in css
    assert "height: 40px;" in css


def test_note_entry_endpoints_exist():
    routes = (REPO / "backend" / "warranties_routes.py").read_text()
    assert "'/warranties/<int:warranty_id>/notes', methods=['GET']" in routes
    assert "'/warranties/<int:warranty_id>/notes', methods=['POST']" in routes
    assert "'/warranties/<int:warranty_id>/notes/<int:entry_id>', methods=['DELETE']" in routes
    assert "ORDER BY e.created_at DESC, e.id DESC" in routes
    assert "ORDER BY e.created_at ASC, e.id ASC" in routes


def test_notes_link_always_rendered_and_modal_guards_race_and_double_submit():
    renderer = (
        REPO / "frontend" / "js" / "components" / "warrantyRenderer.js"
    ).read_text()
    idx = renderer.index("function buildNotesLink(warranty)")
    block = renderer[idx:renderer.index("\n}\n", idx) + 3]
    assert "if (!notes) return" not in block
    assert "note_entry_count" in block
    assert 'class="notes-link"' in block

    notes = (REPO / "frontend" / "js" / "components" / "notes.js").read_text()
    assert "refs.thread.innerHTML = ''" in notes
    assert "noteEntriesRequestToken" in notes
    assert "dom.addBtn.disabled = true" in notes


def test_team_notes_sorting_behavior_in_node():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")

    notes_url = (REPO / "frontend" / "js" / "components" / "notes.js").as_uri()
    script = f"""
    const storage = new Map();
    globalThis.localStorage = {{
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    }};
    globalThis.window = {{
      auth: {{ getToken: () => 'tok', getCurrentUser: () => ({{ id: 1, is_admin: false }}) }},
      getPreferenceKeyPrefix: () => 'user_1_',
    }};

    function makeEl(tag, id = '') {{
      const listeners = {{}};
      const attrs = {{}};
      const classes = new Set();
      const el = {{
        tagName: tag.toUpperCase(),
        id,
        className: '',
        textContent: '',
        value: '',
        disabled: false,
        title: '',
        placeholder: '',
        style: {{}},
        children: [],
        parentNode: null,
        classList: {{
          add: (c) => classes.add(c),
          remove: (c) => classes.delete(c),
          contains: (c) => classes.has(c),
        }},
        setAttribute: (k, v) => {{ attrs[k] = String(v); }},
        removeAttribute: (k) => {{ delete attrs[k]; }},
        getAttribute: (k) => attrs[k] ?? null,
        addEventListener: (ev, fn) => {{
          listeners[ev] = listeners[ev] || [];
          listeners[ev].push(fn);
        }},
        dispatchEvent: (ev) => {{
          for (const fn of listeners[ev.type] || []) fn(ev);
        }},
        appendChild: (child) => {{
          child.parentNode = el;
          el.children.push(child);
          return child;
        }},
        insertBefore: (child, ref) => {{
          child.parentNode = el;
          const i = el.children.indexOf(ref);
          if (i >= 0) el.children.splice(i, 0, child);
          else el.children.push(child);
          return child;
        }},
        focus: () => {{}},
        querySelector: (sel) => {{
          if (sel === '.modal-title') return byId.get('modalTitle') || null;
          if (sel === '#notesThreadHeader') return byId.get('notesThreadHeader') || null;
          if (sel === '#notesThread') return byId.get('notesThread') || null;
          if (sel === 'option[value="newest"]') return byId.get('optNewest') || null;
          if (sel === 'option[value="oldest"]') return byId.get('optOldest') || null;
          return null;
        }},
      }};
      Object.defineProperty(el, 'innerHTML', {{
        get: () => '',
        set: (val) => {{ if (val === '') el.children = []; }},
      }});
      return el;
    }}

    const byId = new Map();
    const ids = [
      'notesModal', 'modalTitle', 'notesModalContent', 'notesModalTextarea',
      'notesThreadHeader', 'notesThreadTitle', 'notesSortLabel', 'notesSortSelect',
      'optNewest', 'optOldest', 'notesThread', 'notesAddBox', 'notesAddTextarea',
      'addNoteEntryBtn', 'editNotesBtn', 'saveNotesBtn', 'cancelEditNotesBtn',
      'editWarrantyBtn', 'closeNotesModal',
    ];
    for (const id of ids) byId.set(id, makeEl('div', id));
    byId.get('notesSortSelect').value = 'newest';

    globalThis.document = {{
      getElementById: (id) => byId.get(id) || null,
      createElement: (tag) => makeEl(tag),
      body: makeEl('body'),
    }};

    const sample = [
      {{ id: 10, user_id: 1, username: 'alice', text: 'older note', created_at: '2026-01-10T10:00:00Z' }},
      {{ id: 11, user_id: 2, username: 'bob', text: 'newest note', created_at: '2026-01-20T10:00:00Z' }},
      {{ id: 12, user_id: 1, username: 'alice', text: 'middle note', created_at: '2026-01-15T10:00:00Z' }},
    ];

    let fetchPayload = sample;
    globalThis.fetch = async () => ({{ ok: true, json: async () => fetchPayload }});

    const {{ sortNoteEntries, showNotesModal }} = await import({json.dumps(notes_url)});

    function eq(actual, expected, label) {{
      if (JSON.stringify(actual) !== JSON.stringify(expected)) {{
        throw new Error(`${{label}}: expected ${{JSON.stringify(expected)}}, got ${{JSON.stringify(actual)}}`);
      }}
    }}

    // Pure comparator checks
    const origOrder = sample.map((e) => e.id);
    eq(sortNoteEntries(sample).map((e) => e.id), [11, 12, 10], 'default newest first by date');
    eq(sample.map((e) => e.id), origOrder, 'does not mutate input array');
    eq(sortNoteEntries(sample, 'oldest').map((e) => e.id), [10, 12, 11], 'oldest first by date');

    // Same timestamp tie-break by id + missing date sorted last
    const tied = [
      {{ id: 1, created_at: '2026-02-01T12:00:00Z' }},
      {{ id: 2, created_at: '2026-02-01T12:00:00Z' }},
      {{ id: 3, created_at: null }},
    ];
    eq(sortNoteEntries(tied, 'newest').map((e) => e.id), [2, 1, 3], 'tie-break newest + null last');
    eq(sortNoteEntries(tied, 'oldest').map((e) => e.id), [1, 2, 3], 'tie-break oldest + null last');

    // Modal DOM flow: default newest on top, toggle to oldest re-renders immediately & persists
    showNotesModal('owner note', {{ id: 42, user_id: 1, notes: 'owner note' }});
    await new Promise((r) => setTimeout(r, 0));

    const renderedTexts = () =>
      byId.get('notesThread').children.map((row) => row.children[0].children[1].textContent);

    eq(byId.get('notesAddBox').style.display, '', 'owner sees add-note box');
    eq(byId.get('notesThreadHeader').style.display, '', 'sort header visible when entries exist');
    eq(byId.get('notesSortSelect').value, 'newest', 'select defaults to newest');
    eq(renderedTexts(), ['newest note', 'middle note', 'older note'], 'modal defaults newest on top');

    byId.get('notesSortSelect').value = 'oldest';
    byId.get('notesSortSelect').dispatchEvent({{ type: 'change' }});
    eq(renderedTexts(), ['older note', 'middle note', 'newest note'], 'switching to oldest re-renders');
    eq(storage.get('user_1_teamNotesSortOrder'), 'oldest', 'sort preference persisted');

    // Non-owner cannot add team notes (GHSA-m6vc-fc4g-cr2h)
    showNotesModal('other note', {{ id: 44, user_id: 99, notes: 'other note' }});
    await new Promise((r) => setTimeout(r, 0));
    eq(byId.get('notesAddBox').style.display, 'none', 'non-owner add-note box hidden');
    eq(byId.get('editNotesBtn').disabled, true, 'non-owner edit notes disabled');

    // Admin viewing another user's warranty keeps add-note box visible
    globalThis.window.auth.getCurrentUser = () => ({{ id: 1, is_admin: true }});
    showNotesModal('other note', {{ id: 44, user_id: 99, notes: 'other note' }});
    await new Promise((r) => setTimeout(r, 0));
    eq(byId.get('notesAddBox').style.display, '', 'admin sees add-note box');
    globalThis.window.auth.getCurrentUser = () => ({{ id: 1, is_admin: false }});

    // Empty thread hides sort header
    fetchPayload = [];
    showNotesModal('', {{ id: 43, user_id: 1, notes: '' }});
    await new Promise((r) => setTimeout(r, 0));
    eq(byId.get('notesThreadHeader').style.display, 'none', 'sort header hidden when empty');
    """
    result = subprocess.run(
        [node, "--input-type=module", "-e", script],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"Node test failed:\nstdout={result.stdout}\nstderr={result.stderr}"


