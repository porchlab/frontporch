const test = require('node:test');
const assert = require('node:assert/strict');
const {ui} = require('./harness.cjs');

test('all workspace renderers work with populated and empty households', () => {
  const {run} = ui();
  for (const page of ['overview', 'childrenPage', 'connectionsPage', 'directoryPage', 'invitationsPage', 'contactsPage', 'settingsPage']) {
    assert.match(run(`${page}()`), /<h1>/);
  }
  run('state.children = []; state.connections = []; state.invitations = []; state.contacts = []; state.groups = [];');
  for (const page of ['overview', 'childrenPage', 'connectionsPage', 'directoryPage', 'invitationsPage', 'contactsPage', 'settingsPage']) {
    assert.match(run(`${page}()`), /<h1>/);
  }
});
test('phonebook links appear on child cards, child details and shortcut pages', () => {
  const {run} = ui();
  assert.match(run('childrenPage()'), /phonebook.html\?phone=casey-phone/);
  assert.match(run('detailId="casey"; childPage()'), /phonebook.html\?phone=casey-phone/);
  assert.match(run('detailId="casey-phone"; shortcutsPage()'), /phonebook.html\?phone=casey-phone/);
});
test('phonebooks escape all family values, keep the final row with the footer and handle unavailable sources', () => {
  const {run, context, nodes} = ui({phonebook:true});
  assert.equal(context.document.body.className, 'monochrome');
  assert.match(nodes.get('#main').innerHTML, /Fictional data/);
  assert.match(nodes.get('#main').innerHTML, /phonebook-ending/);
  const html = run(`(() => {
    const data=Demo.seed(), value='<img src=x onerror=alert(1)>';
    data.family=value; data.children[0].name=value; data.children[0].devices[0].name=value;
    data.contacts[0].name=value; data.children[0].shortcuts[0].label=value;
    return phonebookCard(data, 'casey-phone');
  })()`);
  assert(!html.includes('<img src=x')); assert(html.includes('&lt;img src=x'));
  assert(!html.includes('+1202555'));
  assert.match(run(`phonebookCard(Demo.seed(), 'river-phone-0')`), /Phone not found/);
  assert.match(run(`(() => { const data=Demo.seed(); data.children[0].devices[0].active=false; return phonebookCard(data, 'casey-phone'); })()`), /not enabled yet/);
  assert.match(run(`(() => { const data=Demo.seed(); data.contacts=[]; data.connections=[]; return phonebookCard(data, 'casey-phone'); })()`), /No calls available yet/);
});
test('family, child, contact and guardian values are escaped wherever rendered', () => {
  const {run} = ui();
  run(`state.family = '<img src=x onerror=alert(1)>'; state.children[0].name = state.family; state.contacts[0].name = state.family; state.guardians[0].name = state.family;`);
  for (const page of ['overview', 'childrenPage', 'connectionsPage', 'contactsPage', 'settingsPage']) {
    const html = run(`${page}()`);
    assert(!html.includes('<img src=x'));
    assert(html.includes('&lt;img src=x'));
  }
});
test('phone setup never renders an editable extension or activation checkbox', () => {
  const {run, nodes} = ui();
  run(`phoneDialog('casey')`);
  const html = nodes.get('#dialog').innerHTML;
  assert(html.includes('name="friendly_name"'));
  assert(!html.includes('name="extension"'));
  assert(!html.includes('name="is_active"'));
  assert(html.includes('Reserve phone'));
});

test('family settings and quiet hours use the selected family timezone', () => {
  const {run, listeners, nodes} = ui();
  const form = {dataset:{form:'family'}, closest() {return this;}, values:{
    name:'Maple', timezone:'Pacific/Auckland', directory_listed:'on',
  }};
  listeners.submit({target:form, preventDefault() {}});
  assert.equal(run('state.timezone'), 'Pacific/Auckland');
  assert.match(run('settingsPage()'), /value="Pacific\/Auckland" selected/);
  assert.match(run(`detailId = 'casey'; childPage()`), /Pacific\/Auckland, your family’s time zone/);
  run(`quietDialog('casey')`);
  assert.match(nodes.get('#dialog').innerHTML, /Pacific\/Auckland, your family’s time zone/);
});
test('signup creates an empty independent family and discards both passwords', () => {
  const {run, listeners, context} = ui();
  let saved;
  context.window.sessionStorage.setItem = (key, value) => { saved = value; };
  const form = {dataset:{form:'signup'}, closest() {return this;}, reset() {}, values:{
    family_name:'Juniper', timezone:'Europe/London', display_name:'Rowan', email:'rowan@example.com',
    password1:'do-not-store-this-password', password2:'do-not-store-this-password',
    phone:'', directory_listed:'on',
  }};
  listeners.submit({target:form, preventDefault() {}});
  assert.equal(run('state.family'), 'Juniper');
  assert.equal(run('state.timezone'), 'Europe/London');
  assert.equal(run('state.children.length'), 0);
  assert.equal(run('state.connections.length'), 0);
  assert.equal(run('state.guardians[0].directoryVisible'), true);
  assert(saved);
  assert(!saved.includes('do-not-store-this-password'));
  assert(!saved.includes('password'));
});

test('group invitation dialogs show scoped choices and shared group edits preserve metadata', () => {
  const {run, nodes} = ui();
  run(`globalThis.testGroup = Demo.saveGroup(state, '', {name:'Friends <club>', is_active:true}, ['casey']); groupInviteDialog(testGroup.id);`);
  assert.match(nodes.get('#dialog').innerHTML, /Invite a family to Friends &lt;club&gt;/);
  assert.match(nodes.get('#dialog').innerHTML, /River/);
  assert.doesNotMatch(nodes.get('#dialog').innerHTML, /Arden|Reese|Pine/);
  run(`globalThis.testInvite = Demo.sendGroupInvitation(state, testGroup.id, 'river'); inviteTab = 'outgoing';`);
  assert.match(run('invitationsPage()'), /Demo: preview receiving parent/);
  run('groupReceiverDialog(testInvite.id)');
  assert.match(nodes.get('#dialog').innerHTML, /Alex/);
  assert.doesNotMatch(nodes.get('#dialog').innerHTML, /Casey/);
  run(`Demo.acceptGroupInvitation(state, testInvite.id, ['river-0']); groupDialog(testGroup.id);`);
  assert.match(nodes.get('#dialog').innerHTML, /Casey/);
  assert.doesNotMatch(nodes.get('#dialog').innerHTML, /name="name"|name="is_active"|name="notes"|Alex/);
  assert.match(run('connectionsPage()'), /Casey, Alex/);
  run('Demo.saveGroup(state, testGroup.id, {}, []);');
  assert.doesNotMatch(run('connectionsPage()'), /Friends &lt;club&gt;/);
});


test('each child has one shared shortcut link even with multiple phones or none', () => {
  const {run} = ui();
  const result = run(`(() => {
    Demo.reservePhone(state, "casey", "Desk");
    detailId = "casey";
    return {card:childCard(state.children[0]), detail:childPage(), empty:childCard(state.children[1])};
  })()`);
  for (const html of [result.card, result.detail]) {
    assert.equal((html.match(/href="#family\/shortcuts\/casey"/g) || []).length, 1);
    assert(!html.includes('shortcuts/casey-phone'));
  }
  assert(result.empty.includes('href="#family/shortcuts/jordan"'));
});

test('call log filters fictional history and hides blocked caller details', () => {
  const {run, listeners} = ui();
  assert.match(run('callLogPage()'), /Grandma June/);
  assert.match(run('callLogPage()'), /2:05/);
  run(`state.callHistory.find(call => call.outcome === 'blocked').counterpart = 'hidden-caller-number';`);
  const form = {dataset:{form:'call-log'}, closest() {return this;}, values:{outcome:'blocked'}};
  listeners.submit({target:form, preventDefault() {}});
  const html = run('callLogPage()');
  assert.match(html, /Caller details hidden/);
  assert(!html.includes('hidden-caller-number'));
  assert(!html.includes('Grandma June'));
  run('state.guardians[0].active = false');
  assert.match(run('callLogPage()'), /No calls to show/);
});

test('call history preserves labels after phone removal and excludes unrelated or expired records', () => {
  const {run} = ui();
  run(`state.children[0].devices=[]; state.callHistory.push({...state.callHistory[0], id:'foreign', familyId:'river', counterpart:'Foreign secret'}); state.callHistory.push({...state.callHistory[0], id:'old', startedAt:'2000-01-01T00:00:00Z', counterpart:'Expired secret'});`);
  const html = run('callLogPage()');
  assert.match(html, /Bedroom phone/);
  assert(!html.includes('Foreign secret'));
  assert(!html.includes('Expired secret'));
  run(`callFilters={start:'2026-12-02', end:'2026-12-01'}`);
  assert.match(run('callLogPage()'), /Choose an end date/);
});
