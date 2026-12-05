// The map of the home (HOUSE-141), a step of the setup as in the prototype: floors, rooms drawn and resized, the
// devices of the home dragged where they are. It is saved in the home file with the rest; the room and the floor of
// each device follow from it. Only shown on the dashboard, never planned.
'use strict';

const mapEdit = { floor: 0, selected: null, drag: null };
const mapName = (id) => id.replaceAll('_', ' ').replace(/^./, (c) => c.toUpperCase());
const mapId = (prefix) => `${prefix}${Date.now().toString(36)}${Math.floor(Math.random() * 1e4)}`;

function mapFloor() { return HM.state.map.floors[mapEdit.floor]; }

function syncMap() {
  // the devices of the boxes, as the devices step makes them, even when that step was skipped
  syncDevices();
  // a device removed in the previous step leaves the map; a map not drawn yet starts from the rooms typed so far
  if (!HM.state.map || !HM.state.map.floors || !HM.state.map.floors.length) HM.state.map = HMap.fromDevices(HM.state.devices);
  const ids = new Set(HM.state.devices.map((d) => d.id));
  HM.state.map.floors.forEach((f) => { f.items = (f.items || []).filter((i) => !i.device || ids.has(i.device)); f.rooms = f.rooms || []; });
  mapEdit.floor = Math.min(mapEdit.floor, HM.state.map.floors.length - 1);
}

function lookOf(item) {
  if (item.device) {
    const device = HM.state.devices.find((d) => d.id === item.device) || { id: item.device, kind: 'other' };
    return { name: mapName(device.id), glyph: HMap.glyphOf(device), state: '' };
  }
  return { name: item.name || HMap.THINGS[item.thing], glyph: HMap.GLYPHS[item.thing] || HMap.GLYPHS.other, state: 'not planned', unmanaged: true };
}

function placed() { return new Set(HM.state.map.floors.flatMap((f) => f.items.map((i) => i.device).filter(Boolean))); }

function drawMap() {
  const floor = mapFloor();
  $('map-floors').innerHTML = HM.state.map.floors.map((f, i) => `<button type="button" role="tab" class="floor-tab ${i === mapEdit.floor ? 'on' : ''}" data-floor="${i}" aria-selected="${i === mapEdit.floor}">
    ${HMap.esc(f.name)}<span>${f.items.length || ''}</span></button>`).join('') + '<button type="button" class="floor-tab add" id="map-add-floor">+ Floor or area</button>';
  const box = $('map-plan');
  box.innerHTML = HMap.svg(floor, { look: lookOf, selected: mapEdit.selected, editing: true, label: 'Map of the home: drag rooms and devices' });
  HMap.settle(box, floor);
  const taken = placed();
  const missing = HM.state.devices.filter((d) => !taken.has(d.id));
  $('map-catalog').innerHTML = missing.map((d) => `<button type="button" class="add-device managed" data-device="${HMap.esc(d.id)}" title="Place ${HMap.esc(mapName(d.id))}">
      <svg viewBox="-16 -16 32 32" aria-hidden="true"><g class="glyph">${HMap.glyphOf(d)}</g></svg><span>${HMap.esc(mapName(d.id))}</span></button>`).join('')
    + Object.entries(HMap.THINGS).map(([thing, name]) => `<button type="button" class="add-device" data-thing="${thing}" title="Add: ${name}">
      <svg viewBox="-16 -16 32 32" aria-hidden="true"><g class="glyph">${HMap.GLYPHS[thing]}</g></svg><span>${name}</span><em>not planned</em></button>`).join('');
  $('map-missing').textContent = missing.length
    ? `${missing.length} device${missing.length > 1 ? 's' : ''} of the home not on the map yet: tap to place, then drag into the room.`
    : 'Every device of the home is on the map.';
  drawDetail();
}

function drawDetail() {
  const box = $('map-detail');
  const floor = mapFloor();
  const room = floor.rooms.find((r) => r.id === mapEdit.selected);
  const item = floor.items.find((i) => i.id === mapEdit.selected);
  const field = (label, value, onInput) => HM.el('label', {}, label, HM.el('input', { value: value || '', maxlength: 40, oninput: (e) => { onInput(e.target.value); drawMapOnly(); } }));
  const remove = (text, action, disabled) => HM.el('button', { type: 'button', class: 'ghost danger', disabled: disabled ? 'disabled' : null, onclick: () => { action(); mapEdit.selected = null; drawMap(); } }, text);
  if (room) {
    const inside = floor.items.filter((i) => HMap.roomAt(floor, i.x, i.y) === room).map((i) => lookOf(i).name);
    box.replaceChildren(HM.el('div', { class: 'detail-head' }, HM.el('span', { class: 'detail-icon room-icon', 'aria-hidden': 'true' }), HM.el('div', {}, HM.el('h3', {}, room.name), HM.el('span', { class: 'tag' }, 'Room'))),
      field('Name', room.name, (v) => { room.name = v.trim() ? v : room.name; box.querySelector('h3').textContent = room.name; }),  // never empty (HOUSE-149)
      HM.el('p', { class: 'hint' }, `${inside.length ? `Inside: ${inside.join(', ')}.` : 'No device inside.'} Drag it to move it, use the bottom right corner to resize it.`),
      remove('Remove the room', () => { floor.rooms = floor.rooms.filter((r) => r !== room); }));
  } else if (item) {
    const where = HMap.roomAt(floor, item.x, item.y);
    const seen = lookOf(item);
    box.replaceChildren(HM.el('div', { class: 'detail-head' }, HM.el('h3', {}, seen.name), HM.el('span', { class: `tag ${item.device ? 'managed' : ''}` }, item.device ? 'Planned by HouseMind' : 'On the map only')),
      HM.el('p', { class: 'detail-live' }, where ? `In: ${where.name}, ${floor.name}` : `${floor.name}, outside every room`),
      item.device ? HM.el('p', { class: 'hint' }, 'Its room and floor in the home file follow from where it is on the map.')
        : field('Name', item.name, (v) => { item.name = v || null; box.querySelector('h3').textContent = v || HMap.THINGS[item.thing]; }),
      remove('Take off the map', () => { floor.items = floor.items.filter((i) => i !== item); }));
  } else {
    box.replaceChildren(HM.el('div', { class: 'detail-head' }, HM.el('span', { class: 'detail-icon room-icon', 'aria-hidden': 'true' }), HM.el('div', {}, HM.el('h3', {}, floor.name), HM.el('span', { class: 'tag' }, 'Floor or area'))),
      field('Name', floor.name, (v) => { floor.name = v.trim() ? v : floor.name; box.querySelector('h3').textContent = floor.name; drawTabsOnly(); }),
      HM.el('p', { class: 'hint' }, `${floor.rooms.length} rooms, ${floor.items.length} devices. Tap a room or a device to change it; drag them to move them. `
        + 'The thick line is the outline of the floor: tap it and resize it from its bottom right corner; rooms stay inside it.'),
      remove('Remove this floor', () => { HM.state.map.floors.splice(mapEdit.floor, 1); mapEdit.floor = Math.max(0, mapEdit.floor - 1); }, HM.state.map.floors.length < 2));
  }
}

function drawMapOnly() {
  const box = $('map-plan');
  box.innerHTML = HMap.svg(mapFloor(), { look: lookOf, selected: mapEdit.selected, editing: true, label: 'Map of the home: drag rooms and devices' });
  HMap.settle(box, mapFloor());
}

function drawTabsOnly() {
  document.querySelectorAll('#map-floors [data-floor]').forEach((tab, i) => { tab.firstChild.textContent = HM.state.map.floors[i].name; });
}

function mapSelect(id) {
  if (mapEdit.selected === id) return;
  mapEdit.selected = id;
  drawMapOnly();
  drawDetail();
}

function mapPointIn(event) {
  const svg = $('map-plan').querySelector('svg');
  const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(svg.getScreenCTM().inverse());
  return { x: point.x, y: point.y };
}

function showMap() {
  syncMap();
  drawMap();
}

function setUpMap() {
  const area = $('map-plan');
  area.addEventListener('pointerdown', (event) => {
    const target = event.target.closest('[data-kind]');
    if (!target) return;
    const { kind, id } = target.dataset;
    if (kind === 'plan') { mapSelect(null); return; }
    const floor = mapFloor();
    if (kind === 'outline' || kind === 'outline-resize') {  // the outline of the floor (HOUSE-146)
      floor.outline = floor.outline || HMap.bounds(floor);
      if (kind === 'outline-resize') {
        mapEdit.drag = { kind, id, start: mapPointIn(event), w: floor.outline.w, h: floor.outline.h, moved: false };
        event.preventDefault();
      } else mapSelect('outline');
      return;
    }
    const owner = kind === 'item' ? floor.items.find((i) => i.id === id) : floor.rooms.find((r) => r.id === id);
    // a room moves only once selected, so a finger can still scroll the page across it
    if (kind === 'item' || kind === 'resize' || mapEdit.selected === id) {
      mapEdit.drag = { kind, id, start: mapPointIn(event), x: owner.x, y: owner.y, w: owner.w, h: owner.h, moved: false };
      event.preventDefault();
    }
    if (kind !== 'resize') mapSelect(id);
  });
  addEventListener('pointermove', (event) => {
    const drag = mapEdit.drag;
    if (!drag) return;
    const at = mapPointIn(event), dx = at.x - drag.start.x, dy = at.y - drag.start.y;
    if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
    const floor = mapFloor(), { snap, clamp, WIDTH, HEIGHT } = HMap;
    const o = HMap.bounds(floor);
    if (drag.kind === 'outline-resize') {
      // never smaller than its rooms, never beyond the plan
      const right = Math.max(o.x + 80, ...floor.rooms.map((r) => r.x + r.w)), bottom = Math.max(o.y + 80, ...floor.rooms.map((r) => r.y + r.h));
      floor.outline.w = clamp(snap(drag.w + dx), right - o.x, WIDTH - o.x);
      floor.outline.h = clamp(snap(drag.h + dy), bottom - o.y, HEIGHT - o.y);
      drawMapOnly();
      return;
    }
    if (drag.kind === 'item') {
      const item = floor.items.find((i) => i.id === drag.id);
      item.x = clamp(snap(drag.x + dx), o.x + 30, o.x + o.w - 30);
      item.y = clamp(snap(drag.y + dy), o.y + 30, o.y + o.h - 60);
      area.querySelector(`[data-item="${CSS.escape(item.id)}"]`).setAttribute('transform', `translate(${item.x} ${item.y})`);
      return;
    }
    const room = floor.rooms.find((r) => r.id === drag.id);
    // a room stays inside the outline of its floor (HOUSE-146)
    if (drag.kind === 'room') {
      room.x = clamp(snap(drag.x + dx), o.x, o.x + o.w - room.w);
      room.y = clamp(snap(drag.y + dy), o.y, o.y + o.h - room.h);
    } else {
      room.w = clamp(snap(drag.w + dx), 80, o.x + o.w - room.x);
      room.h = clamp(snap(drag.h + dy), 80, o.y + o.h - room.y);
    }
    drawMapOnly();
  });
  addEventListener('pointerup', () => {
    if (mapEdit.drag && mapEdit.drag.moved) { drawMapOnly(); drawDetail(); }
    mapEdit.drag = null;
  });
  area.addEventListener('keydown', (event) => {
    const target = event.target.closest('[data-kind]');
    if (!target || ['plan', 'outline', 'outline-resize'].includes(target.dataset.kind)) return;
    const { kind, id } = target.dataset;
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); mapSelect(id); return; }
    const move = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key];
    if (!move) return;
    event.preventDefault();
    const floor = mapFloor(), { SNAP, clamp } = HMap, o = HMap.bounds(floor);
    const owner = kind === 'item' ? floor.items.find((i) => i.id === id) : floor.rooms.find((r) => r.id === id);
    const item = kind === 'item';
    owner.x = clamp(owner.x + move[0] * SNAP, o.x + (item ? 30 : 0), o.x + o.w - (item ? 30 : owner.w));
    owner.y = clamp(owner.y + move[1] * SNAP, o.y + (item ? 30 : 0), o.y + o.h - (item ? 60 : owner.h));
    drawMapOnly();
    drawDetail();
    area.querySelector(`[data-id="${CSS.escape(id)}"]`)?.focus();
  });
  $('map-catalog').addEventListener('click', (event) => {
    const button = event.target.closest('[data-device], [data-thing]');
    if (!button) return;
    const floor = mapFloor(), count = floor.items.length;
    const o = HMap.bounds(floor);  // a new device starts inside the floor
    const item = { id: mapId('i'), x: HMap.snap(o.x + 60 + ((count * 70) % Math.max(1, o.w - 120))), y: HMap.snap(o.y + 60 + ((count * 50) % Math.max(1, o.h - 140))) };
    if (button.dataset.device) item.device = button.dataset.device; else item.thing = button.dataset.thing;
    floor.items.push(item);
    mapEdit.selected = item.id;
    drawMap();
  });
  $('map-add-room').addEventListener('click', () => {
    const o = HMap.bounds(mapFloor());  // a new room starts inside the floor, as big as it allows
    const room = { id: mapId('r'), name: 'New room', x: o.x + HMap.PAD, y: o.y + HMap.PAD, w: Math.min(200, o.w - 2 * HMap.PAD), h: Math.min(160, o.h - 2 * HMap.PAD) };
    mapFloor().rooms.push(room);
    mapEdit.selected = room.id;
    drawMap();
  });
  $('map-reset').addEventListener('click', () => {
    if (!confirm('Draw the map again from the rooms and floors of the devices? The rooms drawn here are lost.')) return;
    HM.state.map = HMap.fromDevices(HM.state.devices.map((d) => ({ ...d, ...placeOf(d.id) })));
    mapEdit.floor = 0;
    mapEdit.selected = null;
    drawMap();
  });
  $('map-floors').addEventListener('click', (event) => {
    if (event.target.closest('#map-add-floor')) {
      const floors = HM.state.map.floors;
      floors.push({ id: mapId('f'), name: `Floor ${floors.length + 1}`, outline: { x: HMap.PAD, y: HMap.PAD, w: HMap.WIDTH - 2 * HMap.PAD, h: HMap.HEIGHT - 2 * HMap.PAD },
        rooms: [{ id: mapId('r'), name: 'New room', x: 40, y: 40, w: 400, h: 300 }], items: [] });
      mapEdit.floor = floors.length - 1;
      mapEdit.selected = null;
      drawMap();
      return;
    }
    const tab = event.target.closest('[data-floor]');
    if (!tab) return;
    mapEdit.floor = Number(tab.dataset.floor);
    mapEdit.selected = null;
    drawMap();
  });
}

function placeOf(deviceId) {
  // where a device is on the map now, as the room and floor the home file will keep
  for (const floor of HM.state.map.floors) {
    const item = floor.items.find((i) => i.device === deviceId);
    if (item) return { floor: floor.name, room: HMap.roomAt(floor, item.x, item.y)?.name };
  }
  return {};
}

setUpMap();
HM.addStep({ id: 'map', title: 'Map', show: showMap }, 'rules');
