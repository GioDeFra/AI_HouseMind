// The map of the home (HOUSE-141): drawn in the setup, shown on the dashboard. One floor at a time, rooms as
// rectangles on a plan of 1100 x 680, the devices as marks with a pill for their name and state.
'use strict';

const HMap = (() => {
  const WIDTH = 1100, HEIGHT = 680, SNAP = 10;
  const GLYPHS = {
    washer: '<rect x="-11" y="-12" width="22" height="24" rx="3"/><circle cy="2" r="6"/><path d="M-7-8h4"/>',
    dryer: '<rect x="-11" y="-12" width="22" height="24" rx="3"/><circle cy="2" r="6"/><path d="M-3 2c2-2 4 2 6 0M7-8h-3"/>',
    dishwasher: '<rect x="-11" y="-12" width="22" height="24" rx="3"/><path d="M-11-6h22M-6 2h12M-6 7h12"/>',
    water_heater: '<rect x="-8" y="-13" width="16" height="26" rx="7"/><path d="M0-4c4 5 4 9 0 10-4-1-4-5 0-10z"/>',
    heat_pump: '<rect x="-13" y="-10" width="26" height="20" rx="3"/><circle r="6"/><path d="M0-6v12M-6 0h12"/>',
    dehumidifier: '<rect x="-9" y="-13" width="18" height="26" rx="3"/><path d="M0-7c4 5 4 8 0 9-4-1-4-4 0-9zM-5 9h10"/>',
    battery: '<rect x="-9" y="-12" width="18" height="25" rx="3"/><path d="M-3-15h6M2-7l-5 7h5l-3 7"/>',
    ev_charger: '<path d="M-13 5v-5l4-7h14l5 7v5zM-8 5v3M8 5v3"/><path d="M1-4l-3 4h3l-2 3"/>',
    fridge: '<rect x="-9" y="-14" width="18" height="28" rx="3"/><path d="M-9-3h18M-5-9v3M-5 1v5"/>',
    oven: '<rect x="-12" y="-12" width="24" height="24" rx="3"/><rect x="-7" y="-3" width="14" height="10" rx="1"/><path d="M-7-8h2M-1-8h2M5-8h2"/>',
    tv: '<rect x="-14" y="-9" width="28" height="17" rx="2"/><path d="M-5 12h10"/>',
    other: '<circle r="11"/><path d="M-5 0h10M0-5v10"/>',
  };
  // things of the home HouseMind does not plan: on the map only, to find one's way
  const THINGS = { fridge: 'Fridge', oven: 'Oven', tv: 'TV', other: 'Other' };

  function esc(text) {
    const box = document.createElement('div');
    box.textContent = text ?? '';
    return box.innerHTML.replaceAll('"', '&quot;');
  }

  function glyphOf(device) {
    if (device.kind !== 'shiftable_cycle') return GLYPHS[device.kind] || GLYPHS.other;
    return device.id.includes('dish') ? GLYPHS.dishwasher : device.id.includes('dry') ? GLYPHS.dryer : GLYPHS.washer;
  }

  // the room drawn last is the one on top
  const roomAt = (floor, x, y) => floor.rooms.findLast((r) => x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h);
  const snap = (v) => Math.round(v / SNAP) * SNAP;
  // the outline of a floor (HOUSE-146): its rooms stay inside; a map drawn before it has none, the whole plan is it
  const bounds = (floor) => floor.outline || { x: 0, y: 0, w: WIDTH, h: HEIGHT };
  const PAD = 20;  // between the outline and the rooms of a new floor
  const clamp = (v, low, high) => Math.max(low, Math.min(high, v));

  // The SVG of one floor. look(item) gives {name, glyph, state, running, unmanaged}; load(room) the kW running in it.
  function svg(floor, { look, load = () => 0, selected = null, editing = false, label = 'Map of the home' }) {
    const rooms = floor.rooms.map((r) => {
      const on = selected === r.id, kw = load(r);
      return `<g class="room ${on ? 'selected' : ''}" ${editing ? `data-kind="room" data-id="${esc(r.id)}" tabindex="0" role="button" aria-label="Room ${esc(r.name)}"` : ''}>
        <rect class="floor" x="${r.x}" y="${r.y}" width="${r.w}" height="${r.h}"/>
        <rect class="tiles" x="${r.x}" y="${r.y}" width="${r.w}" height="${r.h}" fill="url(#planTiles)"/>
        <rect class="walls" x="${r.x}" y="${r.y}" width="${r.w}" height="${r.h}"/>
        <text class="room-name" x="${r.x + 18}" y="${r.y + 34}">${esc(r.name.toUpperCase())}</text>
        <text class="room-load" x="${r.x + 18}" y="${r.y + 58}">${kw > 0.05 ? `⚡ ${kw.toFixed(1)} kW` : ''}</text>
        ${on ? `<g class="handle" data-kind="resize" data-id="${esc(r.id)}"><rect x="${r.x + r.w - 30}" y="${r.y + r.h - 30}" width="38" height="38" fill="transparent"/><path d="M${r.x + r.w - 20} ${r.y + r.h - 6} L${r.x + r.w - 6} ${r.y + r.h - 20} M${r.x + r.w - 12} ${r.y + r.h - 6} L${r.x + r.w - 6} ${r.y + r.h - 12}"/></g>` : ''}
      </g>`;
    }).join('');
    const items = floor.items.map((item) => {
      const seen = look(item);
      return `<g class="device-mark ${seen.running ? 'running' : ''} ${seen.unmanaged ? 'unmanaged' : ''} ${selected === item.id ? 'selected' : ''}" data-item="${esc(item.id)}"
        ${editing ? `data-kind="item" data-id="${esc(item.id)}" tabindex="0" role="button"` : 'role="img"'} aria-label="${esc(seen.name)}${seen.state ? `: ${esc(seen.state)}` : ''}" transform="translate(${item.x} ${item.y})">
        <circle class="hit" r="44"/><circle class="pulse" r="34"/><rect class="disc" x="-30" y="-30" width="60" height="60" rx="18"/>
        <g class="glyph">${seen.glyph}</g><circle class="dot" cx="24" cy="-24" r="7"/>
        <g class="label"><rect class="label-bg" rx="11"/><text class="device-name">${esc(seen.name)}</text><text class="device-state">${esc(seen.state || '')}</text></g></g>`;
    }).join('');
    return `<svg viewBox="0 0 ${WIDTH} ${HEIGHT}" aria-label="${esc(label)}">
      <defs><pattern id="planGrid" width="20" height="20" patternUnits="userSpaceOnUse"><circle cx="10" cy="10" r="1.2" class="plan-grid"/></pattern>
        <pattern id="planTiles" width="40" height="40" patternUnits="userSpaceOnUse"><path d="M40 0H0V40" fill="none" class="plan-tile"/></pattern></defs>
      <rect width="${WIDTH}" height="${HEIGHT}" fill="url(#planGrid)" ${editing ? 'data-kind="plan"' : ''}/>${outline(floor, selected, editing)}${rooms}${items}</svg>`;
  }

  function outline(floor, selected, editing) {
    const o = bounds(floor), on = editing && selected === 'outline';
    const handle = on ? `<g class="handle" data-kind="outline-resize" data-id="outline"><rect x="${o.x + o.w - 30}" y="${o.y + o.h - 30}" width="38" height="38" fill="transparent"/><path d="M${o.x + o.w - 20} ${o.y + o.h - 6} L${o.x + o.w - 6} ${o.y + o.h - 20} M${o.x + o.w - 12} ${o.y + o.h - 6} L${o.x + o.w - 6} ${o.y + o.h - 12}"/></g>` : '';
    return `<g class="outline ${on ? 'selected' : ''}" ${editing ? 'data-kind="outline" data-id="outline"' : ''}>
      <rect class="outline-area" x="${o.x}" y="${o.y}" width="${o.w}" height="${o.h}"/>${handle}</g>`;
  }

  // Once the SVG is in the page: long room names get a smaller font, each pill goes where it covers least.
  function settle(box, floor) {
    floor.rooms.forEach((room, i) => {
      const name = box.querySelectorAll('.room-name')[i];
      if (!name) return;
      name.style.fontSize = '';
      const space = room.w - 30, used = name.getComputedTextLength();
      if (used > space) name.style.fontSize = `${Math.max(10, (16 * space) / used)}px`;
    });
    const obstacles = floor.items.map((d) => ({ x0: d.x - 32, x1: d.x + 32, y0: d.y - 32, y1: d.y + 32, owner: d.id }));
    floor.rooms.forEach((r) => obstacles.push({ x0: r.x + 10, x1: r.x + r.w - 10, y0: r.y + 12, y1: r.y + 62 }));
    const overlap = (b, o) => Math.max(0, Math.min(b.x1, o.x1) - Math.max(b.x0, o.x0)) * Math.max(0, Math.min(b.y1, o.y1) - Math.max(b.y0, o.y0));
    const labels = [];
    floor.items.forEach((d, i) => {
      const mark = box.querySelectorAll('.device-mark')[i];
      if (!mark) return;
      const name = mark.querySelector('.device-name'), state = mark.querySelector('.device-state');
      const room = roomAt(floor, d.x, d.y) || bounds(floor);
      const space = { x0: room.x + 6, x1: room.x + room.w - 6, y0: room.y + 6, y1: room.y + room.h - 6 };
      // a label never wider than its room: a smaller font first, then a shorter name
      name.style.fontSize = ''; state.style.fontSize = '';
      const fit = space.x1 - space.x0 - 22;
      let used = Math.max(name.getComputedTextLength(), state.getComputedTextLength());
      if (used > fit) {
        const scale = Math.max(0.75, fit / used);
        name.style.fontSize = `${14 * scale}px`; state.style.fontSize = `${12 * scale}px`;
        for (const text of [name, state]) {
          const full = text.textContent;
          for (let n = full.length; text.getComputedTextLength() > fit && n > 3; n -= 1) text.textContent = `${full.slice(0, n - 1)}…`;
        }
        used = Math.max(name.getComputedTextLength(), state.getComputedTextLength());
      }
      const width = used + 22, height = state.textContent ? 42 : 28;
      const candidates = [[0, 38], [38 + width / 2, -height / 2], [-38 - width / 2, -height / 2], [0, -38 - height],
        [-width / 3, 38], [width / 3, 38], [-width / 2 + 30, 38], [width / 2 - 30, 38], [0, -38 - height - 20], [0, 58]];
      const boxOf = ([dx, top]) => ({ x0: d.x + dx - width / 2, x1: d.x + dx + width / 2, y0: d.y + top, y1: d.y + top + height });
      const cost = (c) => {
        const b = boxOf(c);
        // out of the room is worst, on another label next, on a device or a room's name last
        const out = Math.max(0, space.x0 - b.x0) + Math.max(0, b.x1 - space.x1) + Math.max(0, space.y0 - b.y0) + Math.max(0, b.y1 - space.y1);
        return out * 1e4 + labels.reduce((sum, o) => sum + overlap(b, o) * 10, 0)
          + obstacles.reduce((sum, o) => sum + (o.owner === d.id ? 0 : overlap(b, o) * (o.owner ? 4 : 1)), 0);
      };
      const best = candidates.reduce((pick, c) => (cost(c) < cost(pick) ? c : pick), candidates[0]);
      // what still sticks out is moved back in, along x and y
      let [dx, top] = best;
      const b = boxOf(best);
      dx += Math.max(0, space.x0 - b.x0) - Math.max(0, b.x1 - space.x1);
      top += Math.max(0, space.y0 - b.y0) - Math.max(0, b.y1 - space.y1);
      labels.push(boxOf([dx, top]));
      const bg = mark.querySelector('.label-bg');
      bg.setAttribute('x', dx - width / 2); bg.setAttribute('y', top); bg.setAttribute('width', width); bg.setAttribute('height', height);
      name.setAttribute('x', dx); name.setAttribute('y', top + 18);
      state.setAttribute('x', dx); state.setAttribute('y', top + 34);
    });
  }

  // A first map from the rooms and floors already typed for the devices (HOUSE-126): rooms in a grid, devices inside.
  function fromDevices(devices) {
    // a home without devices yet still starts with one floor and one room to draw on
    const floorNames = devices.length ? [...new Set(devices.map((d) => d.floor || 'Ground floor'))] : ['Ground floor'];
    return {
      floors: floorNames.map((floorName, f) => {
        const here = devices.filter((d) => (d.floor || 'Ground floor') === floorName);
        const roomNames = here.length ? [...new Set(here.map((d) => d.room || 'Home'))] : ['Home'];
        const columns = Math.min(roomNames.length, 3), rows = Math.ceil(roomNames.length / columns);
        const w = snap((WIDTH - 80) / columns), h = snap(Math.min(300, (HEIGHT - 80) / rows));
        const rooms = roomNames.map((name, i) => ({ id: `r${f + 1}_${i + 1}`, name, x: 40 + (i % columns) * w, y: 40 + Math.floor(i / columns) * h, w, h }));
        const items = here.map((d, i) => {
          const room = rooms[roomNames.indexOf(d.room || 'Home')];
          const k = here.filter((o, j) => j < i && (o.room || 'Home') === (d.room || 'Home')).length;
          return { id: `i_${d.id}`.slice(0, 40), device: d.id, x: clamp(snap(room.x + 70 + (k % 3) * 120), 30, WIDTH - 30), y: clamp(snap(room.y + 110 + Math.floor(k / 3) * 110), 30, HEIGHT - 60) };
        });
        // the outline holds the rooms with a margin (HOUSE-146)
        const outline = { x: PAD, y: PAD, w: WIDTH - 2 * PAD, h: Math.min(HEIGHT - 2 * PAD, rows * h + 2 * PAD) };
        return { id: `f${f + 1}`, name: floorName, outline, rooms, items };
      }),
    };
  }

  return { WIDTH, HEIGHT, SNAP, PAD, GLYPHS, THINGS, esc, glyphOf, roomAt, bounds, snap, clamp, svg, settle, fromDevices };
})();
