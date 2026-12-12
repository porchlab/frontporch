"use strict";

// Fictional, tab-local state. Django remains the authority for real permissions.
const Demo = (() => {
  const VERSION = 10;
  const STORAGE_KEY = "frontporch-design-v1";
  const TIME_ZONE = "America/New_York";
  const id = () => globalThis.crypto.randomUUID();
  const same = (a, b) => String(a).trim().toLowerCase() === String(b).trim().toLowerCase();
  const assert = (condition, message) => { if (!condition) throw new Error(message); };
  const clone = value => JSON.parse(JSON.stringify(value));
  const device = (key, name, extension, active = true) => ({id:key, name, extension, active});
  const child = (key, name, color = "yellow", devices = []) => ({id:key, name, color, notes:"", devices, shortcuts:[], quietHours:[]});
  const guardian = (key, name, email, primary = false) => ({id:key, name, email, primary, active:true, phone:"", extension:"", callDestination:"frontporch", devices:[], directoryVisible:false, emergencyNoticeDismissed:false});

  function network() {
    return [
      ["river", "River", "Taylor", "Alex", "Jamie", true, "RIVER-4B8N"],
      ["cedar", "Cedar", "Sam", "Robin", "Wren", true, "CEDAR-8D2P"],
      ["ash", "Ash", "Avery", "Finley", "Quinn", true, "ASH-6G1V"],
      ["willow", "Willow", "Rowan", "Sky", "Remy", true, "WILLOW-3R7J"],
      ["birch", "Birch", "Sophie", "Blair", "Sage", true, "BIRCH-5C9H"],
      ["elm", "Elm", "Nora", "Ellis", "Noel", true, "ELM-2F6B"],
      ["pine", "Pine", "Hazel", "Arden", "Reese", false, "PINE-7K2M"],
    ].map(([key, name, parent, first, second, listed, code], index) => ({
      id:key, name, listed, code,
      guardians:[{name:parent, email:`${parent.toLowerCase()}@${key}.example.com`, visible:true},
        {name:`Private ${name} guardian`, email:`private@${key}.example.com`, visible:false}],
      children:[first, second].map((name, n) => child(`${key}-${n}`, name, "lavender", [
        device(`${key}-phone-${n}`, `${name}’s phone`, String(7000 + index * 10 + n)),
      ])),
    }));
  }

  function seed() {
    const primary = guardian("primary", "Morgan", "morgan@example.com", true);
    primary.extension = "5200";
    const casey = child("casey", "Casey", "yellow", [device("casey-phone", "Bedroom phone", "4754")]);
    casey.shortcuts.push({id:"casey-alex", digits:"2", target:"child:river-0", label:"Alex", active:true, targetName:"Alex"});
    casey.quietHours.push({id:"homework", label:"Homework", day_group:"weekdays", start_time:"16:00", end_time:"17:00", is_active:true, notes:""});
    return {
      family:"Maple", timezone:TIME_ZONE, setupDismissed:false, directoryListed:false, inviteCode:"MAPLE-9Q4T",
      guardians:[primary], currentGuardianId:primary.id, guardianInvites:[],
      children:[casey, child("jordan", "Jordan", "blue")], network:network(),
      connections:[{id:"casey-alex-pair", childId:"casey", familyId:"river", peerId:"river-0"}],
      invitations:[
        {id:"cedar-invite", familyId:"cedar", peerIds:["cedar-0", "cedar-1"], childIds:[], direction:"incoming", status:"pending", message:"Robin and Wren would love to call after school.", date:"Today"},
        {id:"ash-invite", familyId:"ash", childIds:["casey"], peerIds:[], direction:"outgoing", status:"pending", message:"Let’s stay in touch!", date:"Yesterday"},
      ],
      contacts:[{id:"grandma", name:"Grandma June", phone:"+12025550142", notes:"Grandparent", extension:"6100"},
        {id:"drew", name:"Drew’s mobile", phone:"+12025550163", notes:"", extension:"6101"}],
      contactExtensions:{"+12025550142":"6100", "+12025550163":"6101"}, groups:[],
      callHistory:[
        {id:"sample-outgoing", familyId:"self", startedAt:new Date(Date.now()-3600000).toISOString(), counterpart:"Alex", outcome:"answered", duration:125, phones:[{key:"casey-phone", name:"Bedroom phone", person:"Casey", direction:"outgoing"}]},
        {id:"sample-missed", familyId:"self", startedAt:new Date(Date.now()-7200000).toISOString(), counterpart:"Grandma June", outcome:"unanswered", duration:0, phones:[{key:"casey-phone", name:"Bedroom phone", person:"Casey", direction:"incoming"}]},
        {id:"sample-blocked", familyId:"self", startedAt:new Date(Date.now()-86400000).toISOString(), counterpart:"Caller details hidden", outcome:"blocked", duration:0, phones:[{key:"casey-phone", name:"Bedroom phone", person:"Casey", direction:"incoming"}]},
      ],
      activity:[{text:"You approved Casey’s connection with Alex.", time:"Yesterday"}],
    };
  }

  function actor(data) { return data.guardians.find(g => g.id === data.currentGuardianId && g.active); }
  function validateTimezone(zone) {
    assert(/^[A-Za-z0-9_+-]+(?:\/[A-Za-z0-9_+-]+)*$/.test(zone) && !["localtime", "posixrules"].includes(zone), "Choose a valid named time zone.");
    try { new Intl.DateTimeFormat("en", {timeZone:zone}); }
    catch { throw new Error("Choose a valid named time zone."); }
    return zone;
  }
  function timezoneChoices(current = TIME_ZONE) {
    return [...new Set(["UTC", current, ...Intl.supportedValuesOf("timeZone")])].sort().map(zone => [zone, zone.replaceAll("_", " ")]);
  }
  function saveFamilyTimezone(data, zone) {
    assert(actor(data), "A guardian must manage family settings.");
    data.timezone = validateTimezone(zone);
  }
  function primaryOnly(data) { assert(actor(data)?.primary, "The primary guardian manages family membership."); }
  function findChild(data, childId) { return data.children.find(c => c.id === childId); }
  function findDevice(data, deviceId) {
    for (const child of data.children) {
      const phone = child.devices.find(p => p.id === deviceId);
      if (phone) return {child, phone};
    }
    return null;
  }
  function shortcutOwner(data, sourceId) { return findChild(data, sourceId) || findDevice(data, sourceId)?.child; }
  function family(data, familyId) { return data.network.find(f => f.id === familyId); }
  function selectedChildren(data, ids) {
    const selected = [...new Set(ids)].filter(key => findChild(data, key));
    assert(selected.length, "Choose at least one child.");
    return selected;
  }
  function nextExtension(data) {
    const used = new Set([
      ...data.children.flatMap(c => c.devices.map(p => p.extension)),
      ...data.network.flatMap(f => f.children.flatMap(c => c.devices.map(p => p.extension))),
      ...Object.values(data.contactExtensions), ...data.groups.map(g => g.extension),
      ...data.guardians.map(g => g.extension),
    ]);
    for (let n = 5200; n <= 9999; n++) if (!used.has(String(n))) return String(n);
    throw new Error("No free extensions are available in this demo.");
  }
  function reservePhone(data, childId, name) {
    const owner = findChild(data, childId);
    assert(owner && name.trim(), "Choose a child and enter a phone name.");
    const phone = device(id(), name.trim(), nextExtension(data), false);
    owner.devices.push(phone);
    return phone;
  }
  function saveChild(data, childId, values) {
    assert(!data.children.some(c => c.id !== childId && same(c.name, values.name)), "A child with this name already belongs to your family.");
    let item = findChild(data, childId);
    if (!item) { item = child(id(), values.name); data.children.push(item); }
    Object.assign(item, {name:values.name, color:values.color || "yellow", notes:values.notes});
    return item;
  }
  function saveQuiet(data, childId, periodId, values) {
    const owner = findChild(data, childId);
    assert(owner, "Choose a child first.");
    assert(/^\d{2}:\d{2}$/.test(values.start_time) && /^\d{2}:\d{2}$/.test(values.end_time)
      && values.end_time !== values.start_time, "End time must be different from start time.");
    let period = owner.quietHours.find(p => p.id === periodId);
    if (!period) { period = {id:id()}; owner.quietHours.push(period); }
    Object.assign(period, values);
    return period;
  }
  function listedFamilies(data, query = "") {
    const result = data.network.filter(f => f.listed).map(f => ({id:f.id, name:f.name, guardians:f.guardians.filter(g => g.visible).map(g => g.name)}));
    if (data.directoryListed) result.push({id:"own", name:data.family, guardians:data.guardians.filter(g => g.active && g.directoryVisible).map(g => g.name)});
    return result.filter(f => `${f.name} ${f.guardians.join(" ")}`.toLowerCase().includes(query.trim().toLowerCase())).sort((a, b) => a.name.localeCompare(b.name));
  }
  function sendInvitation(data, familyId, childIds, message, code = "") {
    const target = family(data, familyId);
    assert(target && (target.listed || target.code === code), "Choose a listed family or enter a valid invite code first.");
    assert(!data.invitations.some(i => i.familyId === familyId && i.status === "pending"), "There is already a pending invitation between your families. Review it in Invitations.");
    const invitation = {id:id(), familyId, childIds:selectedChildren(data, childIds), peerIds:[], message, direction:"outgoing", status:"pending", date:"Just now"};
    data.invitations.unshift(invitation);
    return invitation;
  }
  function acceptInvitation(data, invitationId, chosen) {
    const invitation = data.invitations.find(i => i.id === invitationId);
    assert(invitation?.status === "pending", "This invitation has already been answered.");
    const target = family(data, invitation.familyId);
    assert(target, "This family is no longer available.");
    const local = invitation.direction === "incoming" ? selectedChildren(data, chosen) : selectedChildren(data, invitation.childIds);
    const remote = [...new Set(invitation.direction === "incoming" ? invitation.peerIds : chosen)].filter(key => target.children.some(c => c.id === key));
    assert(remote.length, "Choose at least one child from the receiving family.");
    for (const childId of local) for (const peerId of remote) {
      if (!data.connections.some(c => c.childId === childId && c.familyId === target.id && c.peerId === peerId))
        data.connections.push({id:id(), childId, familyId:target.id, peerId});
    }
    invitation.childIds = local;
    invitation.peerIds = remote;
    invitation.status = "accepted";
    return invitation;
  }
  function destinations(data, sourceId) {
    const owner = shortcutOwner(data, sourceId);
    if (!owner) return [];
    const sourcePhone = findDevice(data, sourceId)?.phone;
    const result = [];
    const addChild = (child, group, familyName) => {
      const phones = child.devices.filter(p => p.active && p.id !== sourcePhone?.id);
      if (!phones.length || (!sourcePhone && child.id === owner.id && phones.length < 2)) return;
      result.push({key:`child:${child.id}`, name:child.name, group, detail:familyName,
        extensions:[...new Set(phones.map(p => p.extension))], description:`${familyName} family`});
    };
    for (const child of data.children) addChild(child, "Your family’s phones", data.family);
    for (const pair of data.connections.filter(c => c.childId === owner.id)) {
      const peerFamily = family(data, pair.familyId);
      const peer = peerFamily?.children.find(c => c.id === pair.peerId);
      if (peer) addChild(peer, "Approved child connections", peerFamily.name);
    }
    for (const contact of data.contacts) result.push({key:`contact:${contact.phone}`, name:contact.name, detail:`Extension ${contact.extension}`, group:"Family contacts",
      extension:contact.extension, description:"Family contact"});
    for (const parent of data.guardians) {
      const ringsPhone = ["phone", "both"].includes(parent.callDestination) && parent.phone;
      const ringsFrontporch = ["frontporch", "both"].includes(parent.callDestination) && (parent.devices || []).some(p => p.active);
      if (parent.extension && (ringsPhone || ringsFrontporch)) result.push({key:`parent:${parent.id}`, name:parent.name,
        detail:`Extension ${parent.extension}`, group:"Your family’s phones", extension:parent.extension, description:`${data.family} family`});
    }
    for (const group of data.groups.filter(g => g.is_active && g.enabled && g.extension && g.members.length >= 2 && g.members.includes(owner.id)))
      result.push({key:`group:${group.id}`, name:group.name, detail:`Extension ${group.extension}`, group:"Group calls",
        extension:group.extension, description:"Group call"});
    return result;
  }
  function phonebook(data, deviceId) {
    const source = findDevice(data, deviceId);
    if (!source?.phone.active) return [];
    const entries = new Map(), targets = new Map();
    for (const target of destinations(data, deviceId)) {
      const matches = [];
      for (const extension of target.extensions || [target.extension]) {
        const entry = entries.get(extension) || {name:target.name,
          description:target.description, extension, shortcuts:[]};
        entries.set(extension, entry);
        matches.push(entry);
      }
      targets.set(target.key, matches);
    }
    for (const shortcut of [...source.child.shortcuts].sort((a, b) => a.digits.localeCompare(b.digits))) {
      const matches = targets.get(shortcut.target);
      if (!shortcut.active || !matches || !/^[1-9]$/.test(shortcut.digits)) continue;
      for (const entry of matches) entry.shortcuts.push({digits:shortcut.digits, label:shortcut.label || ""});
    }
    return [...entries.values()].sort((a, b) => a.name.toLowerCase().localeCompare(b.name.toLowerCase(), "en")
      || a.description.localeCompare(b.description, "en") || a.extension.localeCompare(b.extension, "en"));
  }
  function saveShortcut(data, deviceId, shortcutId, values) {
    const source = shortcutOwner(data, deviceId);
    assert(source, "Choose a child first.");
    const existing = source.shortcuts.find(s => s.id === shortcutId);
    assert(!shortcutId || existing, "This shortcut has been removed.");
    assert(/^[1-9]$/.test(values.digits), "Choose a single digit from 1 to 9.");
    assert(!source.shortcuts.some(s => s.id !== shortcutId && s.digits === values.digits), "This key is already assigned for this child.");
    const target = destinations(data, source.id).find(t => t.key === values.target);
    assert(target, "Choose an already approved destination. You can pause or remove unavailable shortcuts.");
    const shortcut = {...values, id:existing?.id || id(), targetName:target.name};
    source.shortcuts = [...source.shortcuts.filter(s => s.id !== shortcutId), shortcut];
    return shortcut;
  }
  function normalizePhone(value) {
    if (!String(value).trim()) return "";
    let number = String(value).replace(/[\s().-]/g, "");
    if (/^\d{10}$/.test(number)) number = "+1" + number;
    else if (/^1\d{10}$/.test(number)) number = "+" + number;
    assert(/^\+[1-9]\d{7,14}$/.test(number), "Enter a phone number with country code, such as +1 202 555 0142.");
    return number;
  }
  function saveContact(data, contactId, values) {
    const phone = normalizePhone(values.phone_number);
    assert(phone, "Enter a phone number.");
    assert(!data.contacts.some(c => c.id !== contactId && c.phone === phone), "This number is already saved in your family contacts.");
    if (!data.contactExtensions[phone]) data.contactExtensions[phone] = nextExtension(data);
    let contact = data.contacts.find(c => c.id === contactId);
    assert(!contactId || contact, "This contact has been removed.");
    if (!contact) { contact = {id:id()}; data.contacts.push(contact); }
    Object.assign(contact, {name:values.label, phone, extension:data.contactExtensions[phone], notes:values.notes});
    return contact;
  }
  function inviteStatus(invitation, now = Date.now()) {
    return invitation.status === "pending" && invitation.expiresAt <= now ? "expired" : invitation.status;
  }
  function inviteGuardian(data, name, email) {
    primaryOnly(data);
    email = email.trim().toLowerCase();
    assert(!data.network.some(f => f.guardians.some(g => same(g.email, email))), "This email already belongs to a family account.");
    assert(!data.guardians.some(g => g.active && same(g.email, email)), "This email already belongs to a guardian in your family.");
    assert(!data.guardians.some(g => g.active && same(g.name, name)), "A guardian with this name already belongs to your family.");
    assert(!data.guardianInvites.some(i => same(i.email, email) && i.status === "pending"), "There is already an invitation for this email. Resend or cancel it in Family settings.");
    const invitation = {id:id(), name, email, status:"pending", expiresAt:Date.now() + 7 * 86400000};
    data.guardianInvites.unshift(invitation);
    return invitation;
  }
  function resendGuardian(data, invitationId) {
    primaryOnly(data);
    const previous = data.guardianInvites.find(i => i.id === invitationId);
    assert(previous?.status === "pending", "This invitation is no longer available.");
    previous.status = "replaced";
    try { return inviteGuardian(data, previous.name, previous.email); }
    catch (error) { previous.status = "pending"; throw error; }
  }
  function joinGuardian(data, invitationId, email) {
    const invitation = data.guardianInvites.find(i => i.id === invitationId);
    assert(invitation && inviteStatus(invitation) === "pending", "This invitation is no longer available.");
    assert(same(invitation.email, email), "Sign in with the account whose email matches this invitation.");
    assert(!data.network.some(f => f.guardians.some(g => same(g.email, email))), "This account already belongs to another family. It cannot be moved by this invitation.");
    let member = data.guardians.find(g => same(g.email, email));
    assert(!member?.active, "This account already has guardian access.");
    assert(!data.guardians.some(g => g.id !== member?.id && same(g.name, invitation.name)), "A guardian with this name already belongs to your family.");
    if (!member) { member = guardian(id(), invitation.name, invitation.email); data.guardians.push(member); }
    if (!member.extension) member.extension = nextExtension(data);
    member.active = true;
    invitation.status = "accepted";
    return member;
  }
  function removeGuardian(data, memberId) {
    primaryOnly(data);
    const member = data.guardians.find(g => g.id === memberId);
    assert(member && !member.primary, "The primary guardian cannot be removed.");
    member.active = false;
  }
  function saveProfile(data, values) {
    const parent = actor(data);
    assert(parent, "Choose an active guardian.");
    assert(!data.guardians.some(g => g.id !== parent.id && same(g.name, values.display_name)), "A guardian with this name already belongs to your family.");
    const phone = normalizePhone(values.phone), callDestination = values.call_destination || parent.callDestination;
    assert(["frontporch", "phone", "both", "disabled"].includes(callDestination), "Choose where calls to you ring.");
    assert(!["phone", "both"].includes(callDestination) || phone, "Enter a phone number or choose FrontPorch phones.");
    Object.assign(parent, {name:values.display_name, phone, callDestination, directoryVisible:values.directory_visible});
  }
  function saveGroup(data, groupId, values, members) {
    assert(actor(data), "Guardian access required.");
    members = [...new Set(members)];
    assert(members.every(key => findChild(data, key)), "Choose only your own children.");
    let group = data.groups.find(g => g.id === groupId);
    assert(!groupId || group?.members.some(key => findChild(data, key)), "Your family does not belong to this group.");
    if (!group) {
      assert(members.length, "Choose at least one child.");
      group = {id:id(), enabled:false, extension:"", members:[]}; data.groups.push(group);
    }
    const peers = group.members.filter(key => !findChild(data, key));
    if (!peers.length) Object.assign(group, {name:values.name, is_active:values.is_active, notes:values.notes || ""});
    group.members = [...peers, ...members];
    if (!members.length || !group.is_active) {
      for (const invite of data.groupInvitations || [])
        if (invite.groupId === group.id && invite.status === "pending") invite.status = "cancelled";
    }
    return group;
  }
  function sendGroupInvitation(data, groupId, familyId, code = "") {
    const group = data.groups.find(g => g.id === groupId);
    assert(actor(data) && group?.is_active && group.members.some(key => findChild(data, key)), "Choose an active group your family belongs to.");
    assert(Boolean(familyId) !== Boolean(code), "Choose a listed family or enter a family code.");
    const target = code ? data.network.find(f => f.code === code.trim()) : family(data, familyId);
    assert(target && (target.listed || code), "This family is not available. Ask for their current family code.");
    assert(!group.members.some(key => target.children.some(c => c.id === key)), "This family already belongs to the group.");
    data.groupInvitations ||= [];
    assert(!data.groupInvitations.some(i => i.groupId === groupId && i.familyId === target.id && i.status === "pending"), "This family already has a pending group invitation.");
    const invitation = {id:id(), groupId, familyId:target.id, sentBy:actor(data).id, status:"pending", peerIds:[]};
    data.groupInvitations.push(invitation);
    return invitation;
  }
  function acceptGroupInvitation(data, invitationId, chosen) {
    const invitation = (data.groupInvitations || []).find(i => i.id === invitationId);
    const group = data.groups.find(g => g.id === invitation?.groupId);
    assert(invitation?.status === "pending" && group?.is_active && group.members.some(key => findChild(data, key)) && data.guardians.some(g => g.id === invitation.sentBy && g.active), "This group invitation is no longer available.");
    const target = family(data, invitation.familyId), selected = [...new Set(chosen)];
    assert(selected.length && selected.every(key => target.children.some(c => c.id === key)), "Choose at least one child from the receiving family.");
    group.members = [...new Set([...group.members, ...selected])];
    invitation.status = "accepted"; invitation.peerIds = selected;
  }
  function groupInvitationAction(data, invitationId, action) {
    const invitation = (data.groupInvitations || []).find(i => i.id === invitationId);
    assert(actor(data) && invitation?.status === "pending" && ["cancelled", "declined"].includes(action), "This group invitation is no longer available.");
    invitation.status = action;
  }

  // Upgrade versions 1–6 without losing household edits or shortcut identity.
  function migrateLegacy(old) {
    const data = seed();
    data.family = old.family || "Maple";
    data.setupDismissed = !!old.setupDismissed;
    data.directoryListed = !!old.directoryListed;
    data.inviteCode = old.inviteCode || data.inviteCode;
    Object.assign(data.guardians[0], {name:old.parent || "Morgan", email:old.email || "morgan@example.com", directoryVisible:!!old.directoryListed, emergencyNoticeDismissed:!!old.emergencyNoticeDismissed});
    data.guardians.push(...(old.guardians || []).map(g => ({...guardian(g.id, g.name, g.email), directoryVisible:false})));
    data.guardianInvites = clone(old.guardianInvites || []);
    data.children = (old.children || []).map(c => {
      const converted = child(c.id, c.name, c.color, c.extension ? [device(`${c.id}-phone`, c.phone || `${c.name}’s phone`, c.extension, c.phoneStatus === "ready")] : []);
      if (c.quiet) converted.quietHours.push({id:`${c.id}-quiet`, label:"Quiet hours", day_group:({Weekdays:"weekdays", Weekends:"weekends", "Every day":"every_day"})[c.days] || "weekdays", start_time:c.start, end_time:c.end, is_active:true, notes:""});
      return converted;
    });
    data.connections = [];
    data.invitations = [];
    const ensureFamily = (name, guardianName = "Family guardian") => {
      let match = data.network.find(f => same(f.name, name));
      if (!match) {
        match = {id:id(), name, listed:false, code:`DEMO-${id().slice(0,8)}`, guardians:[{name:guardianName, visible:false}], children:[]};
        data.network.push(match);
      }
      return match;
    };
    const ensurePeer = (peerFamily, name) => {
      let match = peerFamily.children.find(c => c.name === name);
      if (!match) { match = child(id(), name, "lavender", [device(id(), `${name}’s phone`, nextExtension(data))]); peerFamily.children.push(match); }
      return match;
    };
    for (const f of old.families || []) {
      const peerFamily = ensureFamily(f.name, f.guardian);
      const peers = f.peers || f.incoming || [];
      for (const peer of peers) ensurePeer(peerFamily, peer);
      const connections = f.connections || (f.outgoing || []).flatMap(c => peers.map(peer => ({childId:c.childId, peer, status:c.status})));
      for (const c of connections.filter(c => c.status === "approved" && findChild(data, c.childId)))
        data.connections.push({id:id(), childId:c.childId, familyId:peerFamily.id, peerId:ensurePeer(peerFamily, c.peer).id});
      for (const peer of peers.filter(peer => !connections.some(c => c.peer === peer && c.status === "approved"))) {
        if (!(old.invites || []).some(i => same(i.family, f.name) && i.child === peer && i.status === "pending"))
          data.invitations.push({id:id(), familyId:peerFamily.id, peerIds:[ensurePeer(peerFamily, peer).id], childIds:[], status:"pending", direction:"incoming", message:"Review this connection to enable calls both ways.", date:"Today"});
      }
    }
    for (const i of old.invites || []) {
      const target = ensureFamily(i.family, i.guardian);
      data.invitations.push({id:i.id, familyId:target.id, direction:i.direction, status:i.status, message:i.message || "", date:i.date || "Earlier", childIds:i.acceptedChildIds || i.childIds || [], peerIds:(i.child ? [i.child] : i.peers || []).map(name => ensurePeer(target, name).id)});
    }
    data.contactExtensions = {...old.contactExtensions};
    data.contacts = (old.contacts || []).map(c => {
      if (!data.contactExtensions[c.phone]) data.contactExtensions[c.phone] = c.extension || nextExtension(data);
      return {id:c.id, name:c.name, phone:c.phone, notes:c.notes || c.relation || "", extension:data.contactExtensions[c.phone]};
    });
    for (const c of old.children || []) {
      const phone = findChild(data, c.id)?.devices[0];
      if (!phone) continue;
      phone.shortcuts = (c.shortcuts || []).map(s => {
        let target = `unavailable:${s.id}`;
        try {
          const [kind, key, peerName] = JSON.parse(s.target);
          if (kind === "contact") target = `contact:${old.contacts.find(c => c.id === key)?.phone || key}`;
          if (kind === "home") target = `device:${key}-phone`;
          if (kind === "family") {
            const oldFamily = old.families.find(f => f.id === key);
            const peer = data.network.find(f => same(f.name, oldFamily?.name || ""))?.children.find(c => c.name === peerName);
            if (peer) target = `device:${peer.devices[0].id}`;
          }
        } catch { /* Keep stale assignments visible and unavailable. */ }
        return {...s, target};
      });
    }
    data.activity = clone(old.activity || []);
    // Allocate after all legacy device/contact numbers have been retained.
    for (const parent of data.guardians) parent.extension = "";
    return migrateChildShortcuts(migrateParentCalls(data));
  }
  function migrateParentCalls(data) {
    data.timezone ||= TIME_ZONE;
    for (const parent of data.guardians) {
      if (!parent.extension) parent.extension = nextExtension(data);
      const approvedMobile = parent.phone && data.children.some(c => c.devices.some(p => p.active && (p.shortcuts || c.shortcuts || []).some(s => s.active && s.target === `parent:${parent.id}`)));
      parent.callDestination ||= approvedMobile ? "phone" : "frontporch";
      parent.devices ||= [];
    }
    return data;
  }
  function migrateChildShortcuts(data) {
    const children = [...data.children, ...data.network.flatMap(f => f.children)];
    const owners = new Map(children.flatMap(c => c.devices.map(p => [p.id, c.id])));
    for (const child of children) {
      child.shortcuts ||= [];
      for (const phone of child.devices) {
        child.shortcuts.push(...(phone.shortcuts || []));
        delete phone.shortcuts;
      }
      for (const shortcut of child.shortcuts) {
        if (shortcut.target.startsWith("device:")) {
          const target = owners.get(shortcut.target.slice(7));
          if (target) shortcut.target = `child:${target}`;
        }
      }
      const conflicts = child.shortcuts.filter(s => child.shortcuts.filter(other => other.digits === s.digits).length > 1);
      for (const shortcut of conflicts) shortcut.active = false;
      if (conflicts.length) data.activity.unshift({text:`${child.name} has conflicting shortcut keys from multiple phones. They are paused; review Dial shortcuts to reassign or remove them.`, time:"Just now"});
    }
    return data;
  }
  function load(storage) {
    try {
      const saved = JSON.parse(storage.getItem(STORAGE_KEY));
      if (saved?.version === VERSION && Array.isArray(saved.data?.network)
          && Array.isArray(saved.data?.children) && saved.data?.guardians?.some(g => g.primary)) return saved.data;
      if (saved?.version === 9 && Array.isArray(saved.data?.children) && Array.isArray(saved.data?.network)) return migrateChildShortcuts(saved.data);
      if ([7,8].includes(saved?.version) && Array.isArray(saved.data?.network) && saved.data?.guardians?.some(g => g.primary)) return migrateChildShortcuts(migrateParentCalls(saved.data));
      if ([1,2,3,4,5,6].includes(saved?.version) && Array.isArray(saved.data?.children)) return migrateLegacy(saved.data);
    } catch { /* Storage may be unavailable; a fresh in-memory demo still works. */ }
    return seed();
  }
  function callLogDay(data, value) {
    const parts = new Intl.DateTimeFormat('en-CA', {timeZone:data.timezone, year:'numeric', month:'2-digit', day:'2-digit'}).formatToParts(new Date(value));
    return ['year','month','day'].map(type => parts.find(part => part.type === type).value).join('-');
  }
  function callLogFilters(data, filters = {}, now = Date.now()) {
    const period = filters.period || (filters.start || filters.end ? 'custom' : '14d');
    const today = callLogDay(data, now);
    const shift = (day, offset) => {
      const date = new Date(day + 'T12:00:00Z');
      date.setUTCDate(date.getUTCDate() + offset);
      return date.toISOString().slice(0, 10);
    };
    let start = '', end = today;
    if (['7d','14d','30d'].includes(period)) start = shift(today, 1 - parseInt(period, 10));
    else if (period === 'today') start = today;
    else if (period === 'yesterday') start = end = shift(today, -1);
    else if (period === 'month') start = today.slice(0, 8) + '01';
    else if (period === 'last_month') { end = shift(today.slice(0, 8) + '01', -1); start = end.slice(0, 8) + '01'; }
    else if (period === 'all') end = '';
    else if (period === 'custom') { start = filters.start || ''; end = filters.end || ''; }
    else throw new Error('Choose a valid time period.');
    return {...filters, period, start, end};
  }
  function callHistory(data, filters = {}, now = Date.now()) {
    if (!actor(data)) return [];
    filters = callLogFilters(data, filters, now);
    const day = value => callLogDay(data, value);
    if ([filters.start, filters.end].some(value => value && (!/^\d{4}-\d{2}-\d{2}$/.test(value) || Number.isNaN(Date.parse(value + 'T12:00:00Z')) || new Date(value + 'T12:00:00Z').toISOString().slice(0,10) !== value))) throw new Error('Enter a valid date.');
    if (filters.start && filters.end && filters.start > filters.end) throw new Error('Choose an end date on or after the start date.');
    if (filters.end === '9999-12-31') throw new Error('Choose an end date before December 31, 9999.');
    return (data.callHistory || []).filter(call => call.familyId === 'self' && new Date(call.startedAt).getTime() >= now - 90 * 86400000)
      .filter(call => call.phones.some(phone => (!filters.device || phone.key === filters.device) && (!filters.direction || phone.direction === filters.direction)))
      .filter(call => (!filters.outcome || call.outcome === filters.outcome) && (!filters.start || day(call.startedAt) >= filters.start) && (!filters.end || day(call.startedAt) <= filters.end))
      .sort((a,b) => b.startedAt.localeCompare(a.startedAt) || b.id.localeCompare(a.id));
  }

  function save(storage, data) { storage.setItem(STORAGE_KEY, JSON.stringify({version:VERSION, data})); }
  return {callHistory, callLogFilters, VERSION, STORAGE_KEY, TIME_ZONE, validateTimezone, timezoneChoices, saveFamilyTimezone, id, same, assert, seed, actor, primaryOnly, findChild, findDevice, shortcutOwner, family, nextExtension,
    reservePhone, saveChild, saveQuiet, listedFamilies, sendInvitation, acceptInvitation, destinations, phonebook, saveShortcut,
    normalizePhone, saveContact, inviteStatus, inviteGuardian, resendGuardian, joinGuardian, removeGuardian, saveProfile,
    saveGroup, sendGroupInvitation, acceptGroupInvitation, groupInvitationAction, migrateLegacy, load, save};
})();
