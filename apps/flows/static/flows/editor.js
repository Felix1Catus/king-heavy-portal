/* The only hand-written script of the chat editor: it draws the canvas with Vue Flow and passes
   every change to Django, which answers with what to draw next (chat.md section 7). */
'use strict';
(() => {
  const { createApp, h, nextTick } = Vue;
  const { VueFlow, Handle, Position, useVueFlow } = VueFlowCore;
  const byId = (id) => document.getElementById(id);
  const base = document.body.dataset.base;
  const token = document.querySelector('[name=csrfmiddlewaretoken]').value;
  const panel = byId('panel');
  const frame = byId('test-frame');
  // Bug in @vue-flow/core 1.48.2's browser build: it reads an undeclared global.
  window.production ??= 'production';

  const KINDS = { menu: 'Buttons', question: 'Question', message: 'Message', condition: 'Fork', action: 'Alert', end: 'End' };
  const notToItself = (c) => c.source !== c.target;
  const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
  const DOES = {
    send_email: 'sends an email', send_sms: 'sends a text', notify_team: 'alerts the team',
    create_lead: 'saves a lead', handover: 'hands over to a person',
  };
  const does = (types) => types.map((type) => DOES[type]).join(', ');

  const Step = {
    props: ['id', 'data'],
    setup: (props) => () => {
      const d = props.data;
      const ticks = d.buttons.filter((b) => !b.connects);
      return [
        // Invisible target covering the whole box, so a line can be dropped anywhere on it.
        h(Handle, { id: 'in', type: 'target', position: Position.Top, class: 'cover', connectableStart: false }),
        h('div', { class: 'step-title' }, [h('span', d.title), h('span', { class: 'step-kind' }, KINDS[d.kind])]),
        h('div', { class: 'step-text' }, [h('span', d.text)]),
        d.badge ? h('div', { class: 'step-note' }, `Locked: ${d.badge}`) : null,
        d.actions.length ? h('div', { class: 'step-note' }, `Here it ${does(d.actions)}`) : null,
        ticks.length ? h('div', { class: 'step-note' }, `Tick boxes: ${ticks.map((b) => b.label).join(', ')}`) : null,
        // Keyed by button id: a Handle keeps the id it was created with.
        d.buttons.filter((b) => b.connects).map((b) => h('div', { key: b.id, class: ['step-button', { loose: !b.target }] }, [
          h('span', b.actions.length ? `${b.label} (${does(b.actions)})` : b.label),
          h(Handle, { id: b.id, type: 'source', position: Position.Right, isValidConnection: notToItself }),
        ])),
      ];
    },
  };

  let flow;
  let selected = '';
  let rev = null;
  let outside = 0; // goes up when the chart is changed by anything but this page's own edits
  let panelStamp = 0; // `outside` when the panel on screen was drawn
  let known = 0;
  let picks = 0; // counts the user's choices of step, to spot replies that are out of date
  let queue = Promise.resolve();
  let pending = 0; // edits still on their way
  let epoch = 0; // goes up when queued edits have to be dropped
  let held = false;
  let waiting = null; // [panel, stamp] held back
  let last = null; // the latest state from the server
  let testing = ''; // the step the test chat is on
  let testRev = null; // the rev the test chat was loaded at
  const unsaved = new Map(); // field id -> words the server did not take
  const opened = new Set(); // action lists the user has open

  function say(text, warn = false) {
    byId('status').textContent = text;
    byId('status').classList.toggle('warn', warn);
  }

  const dirtyField = () => {
    const field = panel.contains(document.activeElement) && document.activeElement;
    return Boolean(field && 'defaultValue' in field && field.value !== field.defaultValue);
  };

  // Replacing the panel while a finger or mouse is down on it would lose the click, and replacing
  // it under a field being typed in would lose the words.
  function showPanel(html, stamp) {
    if (held || dirtyField()) { waiting = [html, stamp]; return; }
    waiting = null;
    panelStamp = stamp;
    const focused = panel.contains(document.activeElement) && document.activeElement.id;
    // A choice made in an "add" list, not yet sent, survives the redraw.
    const chosen = [...panel.querySelectorAll('select[id^="new-"]')].map((el) => [el.id, el.value]);
    panel.innerHTML = html; // rendered and escaped by Django
    for (const [id, value] of chosen) if (byId(id)) byId(id).value = value;
    for (const details of panel.querySelectorAll('details.actions')) {
      if (opened.has(details.dataset.key)) details.open = true;
    }
    for (const [id, value] of unsaved) {
      const field = byId(id);
      if (!field) continue;
      field.value = value; // the default stays the server's, so the panel is held while typing
      field.classList.add('unsaved');
      const note = document.createElement('span');
      note.className = 'unsaved-note';
      note.textContent = 'Not saved yet. ';
      const save = document.createElement('button');
      save.textContent = 'Save my wording';
      note.append(save);
      field.after(note);
    }
    if (focused) byId(focused)?.focus({ preventScroll: true });
  }

  function mark() {
    for (const node of flow.getNodes.value) {
      const classes = String(node.class).split(' ').filter((c) => c !== 'testing');
      if (node.id === testing && !byId('test-view').hidden) classes.push('testing');
      node.class = classes.join(' ');
    }
  }

  // `own` is the rev this page's own change leads to.
  function apply(state, latest, own) {
    const moved = rev !== state.rev;
    if (rev !== null && moved && state.rev !== own) outside += 1;
    rev = state.rev;
    last = state;
    state.stamp = outside;
    flow.setNodes(state.nodes);
    flow.setEdges(state.edges);
    nextTick(() => { flow.updateNodeInternals(state.nodes.map((n) => n.id)); mark(); }); // buttons may have moved
    if (latest && !pending) { // otherwise a later reply draws the panel
      const another = selected !== state.selected;
      selected = state.selected;
      showPanel(state.panel, state.stamp);
      if (another) byId('edit-view').scrollTop = 0;
      // A new step can land off screen.
      if (state.selected && known && state.nodes.length > known) {
        nextTick(() => flow.fitView({ nodes: [state.selected], maxZoom: flow.viewport.value.zoom, duration: 0 }));
      }
    }
    known = state.nodes.length;
    byId('warnings').innerHTML = state.warnings;
    byId('undo').disabled = !state.canUndo;
    byId('redo').disabled = !state.canRedo;
    byId('discard').disabled = !state.dirty;
    const live = byId('live');
    live.textContent = state.dirty ? 'Changes not published yet' : `Live: version ${state.version}`;
    live.classList.toggle('draft', state.dirty);
    showOthers(state.others);
    byId('test-mode').hidden = !state.testMode;
    if (moved && testRev !== null) staleTest();
    say(state.notice || (pending ? 'Saving' : 'Saved'), Boolean(state.notice) && !state.ok);
  }

  function showOthers(names) {
    const chip = byId('others');
    chip.hidden = !names.length;
    chip.textContent = names.length ? `${names.join(', ')} ${names.length === 1 ? 'is' : 'are'} editing too` : '';
  }

  // One request at a time, so changes reach the server in the order they were made.
  function enqueue(job) {
    queue = queue.then(job).catch(() => say('Something went wrong. Reload the page and try again.', true));
    return queue;
  }

  async function call(path, body) {
    const options = body && {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token },
      body: JSON.stringify(body),
    };
    const response = await fetch(base + path, options);
    let data = null;
    try { data = await response.json(); } catch { /* not JSON */ }
    return { status: response.status, data };
  }

  const stateNow = () => `state?selected=${encodeURIComponent(selected)}`;

  function refresh(notice) {
    const pick = picks;
    enqueue(async () => {
      const { status, data } = await call(stateNow());
      if (status !== 200) { failed(status, data); return; }
      data.notice = notice || data.notice;
      apply(data, pick === picks);
    });
  }

  function failed(status, data) {
    if (status === 401) say('You are signed out. Reload the page to sign in again.', true);
    else say(data?.error || 'Not saved. Check your connection, then try again.', true);
  }

  // Every change to the draft. `typed` is [field id, words] to keep if the server says no.
  // `seen` is for a change that would write over the chart: the `outside` count when the person
  // looked at it. If someone else has changed the chart since, the server is told to refuse it.
  function send(path, body, typed, seen) {
    waiting = null;
    const mine = epoch;
    const pick = picks;
    const step = selected;
    pending += 1;
    say('Saving');
    const keep = () => { if (typed) unsaved.set(...typed); };
    return new Promise((done) => {
      enqueue(async () => {
        if (mine !== epoch) { keep(); pending -= 1; done(null); return; }
        let result;
        const based = seen === undefined || seen === outside ? rev : -1;
        try {
          result = await call(path, { ...body, rev: based, selected: step });
        } catch {
          result = { status: 0, data: null };
        }
        pending -= 1;
        const { status, data } = result;
        if (status === 409) { epoch += 1; keep(); }
        if (data?.nodes) {
          apply(data, pick === picks, status === 200 ? based + 1 : undefined);
        } else {
          keep();
          failed(status, data);
          if (last && !pending && pick === picks) showPanel(last.panel, last.stamp);
        }
        done(result);
      });
    });
  }
  const change = (op, data, typed, seen) => send('change', { ...data, op }, typed, seen);

  function showTab(test) {
    byId('edit-view').hidden = test;
    byId('test-view').hidden = !test;
    byId('tab-edit').setAttribute('aria-pressed', String(!test));
    byId('tab-test').setAttribute('aria-pressed', String(test));
    if (test) {
      // After the edits on their way, so the test runs what is on the screen.
      enqueue(() => { if (testRev !== rev) loadTest('Try your draft here. Nothing is saved or sent.'); mark(); });
    } else mark();
  }

  function loadTest(note) {
    testRev = rev;
    testing = '';
    byId('test-note').textContent = note;
    frame.src = `${base}test`;
  }

  function staleTest() {
    if (testRev === rev || byId('test-view').hidden) return;
    loadTest('Chart changed, so the test started again.');
  }

  function onScreen(node) {
    const { x, y, zoom } = flow.viewport.value;
    const box = byId('canvas').getBoundingClientRect();
    const left = node.position.x * zoom + x;
    const top = node.position.y * zoom + y;
    return left > 0 && top > 0 && left + 220 * zoom < box.width && top + 80 * zoom < box.height;
  }

  addEventListener('message', (event) => {
    if (event.origin !== location.origin || event.source !== frame.contentWindow) return;
    if (event.data?.type === 'khe:close') showTab(false);
    if (event.data?.type !== 'khe:test') return;
    testing = event.data.step;
    mark();
    const node = flow.findNode(testing);
    if (node && !onScreen(node)) flow.fitView({ nodes: [testing], maxZoom: flow.viewport.value.zoom, duration: 200 });
  });

  function select(id) {
    if (panel.contains(document.activeElement)) document.activeElement.blur(); // saves typed text first
    if (id !== selected) unsaved.clear();
    selected = id;
    picks += 1;
    showTab(false);
    byId('edit-view').scrollTop = 0;
    refresh();
  }

  const connect = (c) => change('connect', { step: c.source, button: c.sourceHandle, target: c.target });

  createApp({
    setup() {
      flow = useVueFlow();
      let fitted = false;
      flow.onNodeClick(({ node }) => select(node.id));
      flow.onPaneClick(() => { flow.endConnection(undefined, true); byId('add').open = false; select(''); });
      let grabbed = '';
      const places = (nodes) => JSON.stringify(nodes.map((n) => ({ id: n.id, ...n.position })));
      flow.onNodeDragStart(({ nodes }) => { grabbed = places(nodes); });
      flow.onNodeDragStop(({ nodes }) => { // also fires for a plain tap
        if (places(nodes) !== grabbed) change('move', { moves: JSON.parse(places(nodes)) });
      });
      flow.onConnect(connect);
      flow.onEdgeUpdate(({ connection }) => connect(connection));
      // First view: the start step at the top, at a size that stays readable on a phone.
      flow.onNodesInitialized(([start]) => {
        if (fitted || !start) return;
        fitted = true;
        const width = byId('canvas').clientWidth;
        const zoom = Math.min(1, Math.max(0.75, width / 800));
        flow.setViewport({ x: width / 2 - (start.position.x + 110) * zoom, y: 24 - start.position.y * zoom, zoom });
      });
      refresh();
      return () => {
        const { x, y, zoom } = flow.viewport.value;
        return h(VueFlow, {
          snapToGrid: true,
          snapGrid: [20, 20],
          nodeDragThreshold: 0, // measure a finger drag from where it started
          connectionMode: 'strict',
          connectionRadius: 30,
          deleteKeyCode: null, // deleting goes through the server, from the panel
          minZoom: 0.1,
          maxZoom: 2,
          // The visible grid follows panning and zooming.
          style: { backgroundSize: `${20 * zoom}px ${20 * zoom}px`, backgroundPosition: `${x}px ${y}px` },
        }, { 'node-step': (props) => h(Step, props) });
      };
    },
  }).mount('#canvas');

  document.addEventListener('submit', (event) => {
    const form = event.target;
    const op = form.dataset.op;
    if (!op) return; // a dialog closing itself
    event.preventDefault();
    const data = Object.fromEntries(new FormData(form, event.submitter));
    const field = form.querySelector('textarea, input:not([type=hidden])');
    let typed = null;
    if (field) {
      if (form.hasAttribute('data-auto')) {
        typed = [field.id, field.value];
        unsaved.delete(field.id);
        field.defaultValue = field.value; // sent: the reply may redraw it
      } else form.reset();
    }
    if (op === 'undo' || op === 'redo') unsaved.clear();
    if (op === 'add_step') {
      byId('add').open = false;
      showTab(false);
      const box = byId('canvas').getBoundingClientRect();
      Object.assign(data, flow.screenToFlowCoordinate({ x: box.left + box.width / 4, y: box.top + box.height / 4 }));
      picks += 1; // the reply chooses the new step
    }
    if (op === 'add_action') {
      opened.add(`${data.step}-${data.button}`);
      if (data.type === 'send_email' || data.type === 'send_sms') data.to_kind = 'all_users';
      if (data.type === 'send_email') {
        data.subject = 'Website chat: {name|a visitor}';
        data.body = 'Someone is using the website chat.\nName: {name|not given yet}\nPhone: {phone|not given yet}\nMachine: {machine|not chosen yet}\n{lead_link}';
      }
      if (data.type === 'send_sms') data.body = 'Website chat: {name|a visitor}, {phone|no number yet}, {machine|no machine yet}';
    }
    // A field or a list shows the value it replaces, so it is checked against what was shown.
    const seen = form.hasAttribute('data-auto') || op === 'delete_step' ? panelStamp : undefined;
    const loss = whatIsLost(op, data);
    if (!loss) { change(op, data, typed, seen); return; }
    confirmThat(...loss).then((yes) => {
      if (yes) change(op, data, typed, seen);
      else showPanel(last.panel, last.stamp); // the list goes back to what it was
    });
  });
  // [title, text, button] to ask about a change that throws part of the chart away.
  function whatIsLost(op, data) {
    const node = flow.findNode(data.step);
    if (!node) return null;
    if (op === 'delete_step') {
      return [`Delete ${node.data.title}?`, 'Lines that lead to it are left unconnected. Undo brings it back.', 'Delete step'];
    }
    const keeps = { end: 0, message: 1, question: 1, action: 1, condition: 2 }[data.kind];
    const count = node.data.buttons.length;
    if (op !== 'set_step' || keeps === undefined || count <= keeps) return null;
    return ['Change the kind of step?',
      `This removes ${plural(count - keeps, 'button')} and where they lead. Undo brings them back.`, 'Change it'];
  }

  panel.addEventListener('change', (event) => {
    const form = event.target.form;
    if (form?.hasAttribute('data-auto')) form.requestSubmit();
  });
  panel.addEventListener('toggle', (event) => {
    const key = event.target.dataset?.key;
    if (key) opened[event.target.open ? 'add' : 'delete'](key);
  }, true);

  function jump(event) {
    const id = event.target.closest('[data-select]')?.dataset.select;
    if (!id) return;
    select(id);
    flow.fitView({ nodes: [id], maxZoom: 1, duration: 200 });
  }
  byId('warnings').addEventListener('click', jump);
  panel.addEventListener('click', (event) => {
    if (event.target.closest('[data-close]')) select('');
    else jump(event);
  });

  // Publish, discard and versions.

  const ask = (dialog) => new Promise((done) => {
    dialog.returnValue = '';
    dialog.addEventListener('close', () => done(dialog.returnValue === 'yes'), { once: true });
    dialog.showModal();
  });

  function confirmThat(title, text, yes) {
    byId('confirm-title').textContent = title;
    byId('confirm-text').textContent = text;
    byId('confirm-yes').textContent = yes;
    return ask(byId('confirm-dialog'));
  }

  const settled = () => enqueue(() => {}); // the edits on their way have been answered

  byId('publish').addEventListener('click', async () => {
    await settled();
    if (!last) return;
    const seen = outside; // what is published is what was here when the question was asked
    const errors = last.issues.filter((i) => i.level === 'error').length;
    const blocked = errors > 0 || !last.dirty;
    byId('publish-text').textContent = errors
      ? `${plural(errors, 'problem')} must be fixed first. They are listed beside the chart under "Fix before publishing".`
      : !last.dirty
        ? `Nothing has changed since version ${last.version}, so there is nothing to publish.`
        : 'Visitors who start a chat from now on will see your changes. Chats already open keep the old version.';
    // The problems themselves, so nobody has to go looking for them.
    const shown = last.issues.filter((i) => (errors ? i.level === 'error' : last.dirty));
    const lines = shown.slice(0, 8).map((i) => [i.level, i.message]);
    if (shown.length > 8) lines.push(['', `And ${shown.length - 8} more, listed beside the chart.`]);
    byId('publish-issues').replaceChildren(...lines.map(([level, message]) => {
      const item = document.createElement('li');
      item.className = level;
      item.textContent = message;
      return item;
    }));
    byId('publish-test-mode').hidden = blocked || !last.testMode;
    byId('publish-note-row').hidden = blocked;
    byId('publish-yes').hidden = blocked;
    if (!await ask(byId('publish-dialog'))) {
      if (errors) { select(''); byId('warnings').scrollIntoView(); }
      return;
    }
    const note = byId('publish-note').value;
    const result = await send('publish', { note }, null, seen);
    if (result?.status === 409) say('Not published: someone changed the chart while you were deciding. Look it over, then publish again.', true);
    if (result?.data?.published) byId('publish-note').value = '';
  });

  byId('discard').addEventListener('click', async () => {
    await settled();
    const seen = outside;
    const yes = await confirmThat('Discard changes?', 'The chart goes back to what visitors see now. Undo brings your changes back.', 'Discard changes');
    if (!yes) return;
    unsaved.clear();
    const result = await send('discard', {}, null, seen);
    if (result?.status === 409) say('Nothing was discarded: someone changed the chart while you were deciding. Look it over first.', true);
  });

  function versionRow(version, listed) {
    const row = document.createElement('li');
    const text = document.createElement('p');
    const name = document.createElement('strong');
    name.textContent = `Version ${version.number}${version.current ? ' (live now)' : ''}`;
    const about = document.createElement('small');
    const when = new Date(version.publishedAt).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
    about.textContent = [when, version.by, version.note,
      version.openChats ? `${plural(version.openChats, 'open chat')}` : ''].filter(Boolean).join(' · ');
    text.append(name, about);
    row.append(text);
    if (!version.current || listed.dirty) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = 'Restore';
      button.setAttribute('aria-label', `Restore version ${version.number}`);
      button.addEventListener('click', async () => {
        byId('versions-dialog').close();
        if (listed.dirty && !await confirmThat(`Restore version ${version.number}?`,
          `Visitors will see version ${version.number} straight away. It also replaces your unpublished changes: Undo brings those back to the chart, but the website keeps version ${version.number} until you publish.`, `Restore version ${version.number}`)) return;
        unsaved.clear();
        rev = listed.rev; // refused if someone changed the chart since the list was read
        send(`versions/${version.number}/restore`, {});
      });
      row.append(button);
    }
    return row;
  }

  byId('versions').addEventListener('click', async () => {
    await settled();
    const { status, data } = await call('versions');
    if (status !== 200) { failed(status, data); return; }
    byId('version-list').replaceChildren(...data.versions.map((v) => versionRow(v, data)));
    byId('versions-dialog').showModal();
  });

  byId('tab-edit').addEventListener('click', () => showTab(false));
  byId('tab-test').addEventListener('click', () => showTab(true));
  byId('test-restart').addEventListener('click', () => loadTest('The test started again.'));
  byId('fit').addEventListener('click', () => flow.fitView({ maxZoom: 1, padding: 0.08 }));
  byId('zoom-in').addEventListener('click', () => flow.zoomIn());
  byId('zoom-out').addEventListener('click', () => flow.zoomOut());

  // Someone else may be editing: ask now and then.
  async function ping() {
    const { status, data } = await call('ping');
    if (status !== 200) return;
    showOthers(data.others);
    if (!pending && rev !== null && data.rev !== rev) refresh(`${data.by || 'Someone'} changed the chart.`);
  }
  const pingNow = () => { ping().catch(() => {}); };
  setInterval(pingNow, 15000);
  addEventListener('khe:ping', pingNow); // coming back to the tab, and the tests
  addEventListener('focus', pingNow);
  pingNow();

  addEventListener('beforeunload', (event) => {
    if (pending || dirtyField() || unsaved.size) event.preventDefault();
  });
  addEventListener('pointerdown', () => { held = true; }, true);
  for (const type of ['pointerup', 'pointercancel']) {
    addEventListener(type, () => {
      held = false;
      setTimeout(() => { if (waiting) showPanel(...waiting); }); // after the click fires
    }, true);
  }
})();
