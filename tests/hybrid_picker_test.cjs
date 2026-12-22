// Minimal DOM/event harness for the actual picker script; no network or dependencies.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const fixture = JSON.parse(fs.readFileSync(0, 'utf8'));

class Element {
  constructor(attrs = {}) {
    Object.assign(this, attrs);
    this.value = attrs.value || '';
    this.disabled = 'disabled' in attrs;
    this.checked = 'checked' in attrs;
    this.children = [];
    this.listeners = {};
  }
  addEventListener(type, callback) { (this.listeners[type] ||= []).push(callback); }
  emit(type, attrs = {}) {
    const event = { ...attrs, defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; } };
    for (const callback of this.listeners[type] || []) callback(event);
    return event;
  }
  setAttribute(key, value) { this[key] = value; }
  removeAttribute(key) { delete this[key]; }
  replaceChildren() { this.children = []; }
  append(child) { this.children.push(child); }
  focus() {}
  scrollIntoView() {}
  requestSubmit() {
    if (!this.emit('submit').defaultPrevented) {
      submissions.push(Object.fromEntries(this.elements.filter(e => e.name && !e.disabled)
        .map(e => [e.name, e.value])));
    }
  }
}

const nodes = Object.fromEntries(fixture.nodes.map(attrs => [attrs.id, new Element(attrs)]));
const forms = fixture.forms.map(data => {
  const form = nodes[data.id] || new Element();
  form.elements = data.controls.map(attrs => {
    const control = nodes[attrs.id] || new Element(attrs);
    control.form = form;
    return control;
  });
  for (const control of form.elements) {
    if (control.name) form.elements[control.name] = control;
  }
  return form;
});
const picker = nodes['prospect-picker'];
picker.dataset = {lookupUrl: '/reviews2/prospects'};
const paid = nodes['paid-research'];
const campaign = forms[0].elements.campaign;
const input = nodes['prospect-search'];
const checkbox = paid.elements.authorize_paid;
const originalTarget = paid.elements.organization_id.value;
const originalRun = paid.elements.expected_run.value;
const submissions = [], lookups = [];
let pending;
vm.runInNewContext(fs.readFileSync('src/nonprofit_leadgen/static/hybrid-picker.js', 'utf8'), {
  document: {getElementById: id => nodes[id], querySelector: () => campaign,
    createElement: () => new Element()},
  window: {location: {origin: 'http://localhost'}}, URL, AbortController,
  setTimeout: callback => { pending = callback; return 1; },
  clearTimeout: () => { pending = undefined; },
  fetch: async url => {
    lookups.push({campaign: url.searchParams.get('campaign'), q: url.searchParams.get('q')});
    return {ok: true, json: async () => ({prospects: fixture.prospects})};
  },
});

(async () => {
  checkbox.checked = true;
  assert.equal(paid.emit('submit').defaultPrevented, false);
  if (fixture.mode.startsWith('campaign')) {
    campaign.value = 'nonprofit_paid';
    if (fixture.mode === 'campaign') campaign.emit('change');
    else campaign.form.requestSubmit();
    assert.equal(nodes['prospect-id'].value, fixture.mode === 'campaign' ? '' : originalTarget);
    assert.deepEqual(submissions, [{campaign: 'nonprofit_paid'}]);
  } else {
    input.value = 'Synthetic';
    input.emit('input');
    assert.equal(nodes['prospect-id'].value, '');
    assert.equal(nodes['inspect-prospect'].disabled, true);
    assert.equal(paid.emit('submit').defaultPrevented, true);
    await pending();
    assert.deepEqual(lookups, [{campaign: 'business_paid', q: 'Synthetic'}]);
    assert.equal(submissions.length, 0, 'Lookup must not submit research or inspection');
    const options = nodes['prospect-results'].children;
    assert.equal(options.length, 2);
    assert.notEqual(options[0].textContent, options[1].textContent, 'Duplicate names need IDs');
    if (fixture.mode === 'mouse') {
      assert.equal(options[1].emit('mousedown').defaultPrevented, true);
      options[1].emit('click');
    }
    else if (fixture.mode === 'keyboard') {
      input.emit('keydown', {key: 'ArrowDown'});
      input.emit('keydown', {key: 'ArrowDown'});
      assert.equal(input.emit('keydown', {key: 'Enter'}).defaultPrevented, true);
    }
    if (fixture.mode !== 'edit') {
      assert.equal(nodes['prospect-id'].value, fixture.prospects[1].organization_id);
      assert.deepEqual(submissions, [{campaign: 'business_paid', organization_id: fixture.prospects[1].organization_id}]);
    }
  }
  assert.equal(checkbox.checked, false);
  assert.ok(paid.elements.every(control => control.disabled));
  // Even an implicit/keyboard submit dispatched at the old form is blocked.
  checkbox.checked = true;
  assert.equal(paid.emit('submit').defaultPrevented, true);
  assert.equal(paid.elements.organization_id.value, originalTarget);
  assert.equal(paid.elements.expected_run.value, originalRun);
  process.stdout.write(JSON.stringify(submissions));
})().catch(error => { console.error(error); process.exitCode = 1; });
