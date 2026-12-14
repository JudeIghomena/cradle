// Ported verbatim from design/mockups/ui.js (approved 2026-12-12); the moods after unsure from
// design/mockups/conversational.js (approved 2026-12-12). Static, trusted markup only:
// these strings never contain user content, so rendering them as HTML is safe.
// Lucide path data, ISC licence.

export type PandaMood = "idle" | "working" | "unsure" | "hello" | "searching" | "thinking" | "writing" | "pleased" | "caring";

const OWN: readonly PandaMood[] = ["idle", "working", "unsure"];

export const ICONS: Record<string, string> = {
  "plus": '<path d="M5 12h14"/><path d="M12 5v14"/>',
  "x": '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  "check": '<path d="M20 6 9 17l-5-5"/>',
  "chevron-left": '<path d="m15 18-6-6 6-6"/>',
  "chevron-right": '<path d="m9 18 6-6-6-6"/>',
  "file-text": '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>',
  "paperclip": '<path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/>',
  "arrow-up": '<path d="m5 12 7-7 7 7"/><path d="M12 19V5"/>',
  "search": '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
  "search-x": '<path d="m13.5 8.5-5 5"/><path d="m8.5 8.5 5 5"/><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
  "copy": '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
  "shield-check": '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="m9 12 2 2 4-4"/>',
  "shield-ban": '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="m4.243 5.21 14.39 12.472"/>',
  "layout-dashboard": '<rect width="7" height="9" x="3" y="3" rx="1"/><rect width="7" height="5" x="14" y="3" rx="1"/><rect width="7" height="9" x="14" y="12" rx="1"/><rect width="7" height="5" x="3" y="16" rx="1"/>',
  "users": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
  "user-plus": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M19 8v6"/><path d="M22 11h-6"/>',
  "library": '<path d="m16 6 4 14"/><path d="M12 6v14"/><path d="M8 8v12"/><path d="M4 4v16"/>',
  "message-square": '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
  "message-circle": '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/>',
  "gauge": '<path d="m12 14 4-4"/><path d="M3.34 19a10 10 0 1 1 17.32 0"/>',
  "history": '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/>',
  "log-out": '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="m16 17 5-5-5-5"/><path d="M21 12H9"/>',
  "phone": '<path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92z"/>',
  "globe": '<circle cx="12" cy="12" r="10"/><path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"/><path d="M2 12h20"/>',
  "upload": '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m17 8-5-5-5 5"/><path d="M12 3v12"/>',
  "heart": '<path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"/>',
  "ban": '<circle cx="12" cy="12" r="10"/><path d="m4.9 4.9 14.2 14.2"/>',
  "lock": '<rect width="18" height="11" x="3" y="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',
  "clock": '<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>',
  "panel-right": '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M15 3v18"/>',
  "panel-left": '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M9 3v18"/>',
  "sparkles": '<path d="M9.94 14.06 8 20l-1.94-5.94L0 12l6.06-1.94L8 4l1.94 6.06L16 12z" transform="translate(4 -1) scale(.8)"/><path d="M20 3v4"/><path d="M22 5h-4"/>',
  "more-horizontal": '<circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/><circle cx="5" cy="12" r="1"/>',
  "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/>',
  "moon": '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
  "menu": '<path d="M4 12h16"/><path d="M4 6h16"/><path d="M4 18h16"/>',
  "book-open": '<path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/>',
  "external-link": '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
  "trending-up": '<path d="m22 7-8.5 8.5-5-5L2 17"/><path d="M16 7h6v6"/>',
  "trending-down": '<path d="m22 17-8.5-8.5-5 5L2 7"/><path d="M16 17h6v-6"/>',
  "triangle-alert": '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  "wifi-off": '<path d="M12 20h.01"/><path d="M8.5 16.429a5 5 0 0 1 7 0"/><path d="M5 12.859a10 10 0 0 1 5.17-2.69"/><path d="M19 12.859a10 10 0 0 0-2.007-1.523"/><path d="M2 8.82a15 15 0 0 1 4.177-2.643"/><path d="M22 8.82a15 15 0 0 0-11.288-3.764"/><path d="m2 2 20 20"/>',
  "refresh-cw": '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>',
  "inbox": '<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>',
  "trash-2": '<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/><path d="M10 11v6"/><path d="M14 11v6"/>',
  "file-x": '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="m14.5 12.5-5 5"/><path d="m9.5 12.5 5 5"/>',
  "palette": '<circle cx="13.5" cy="6.5" r=".5" fill="currentColor"/><circle cx="17.5" cy="10.5" r=".5" fill="currentColor"/><circle cx="8.5" cy="7.5" r=".5" fill="currentColor"/><circle cx="6.5" cy="12.5" r=".5" fill="currentColor"/><path d="M12 2C6.5 2 2 6.5 2 12s4.5 10 10 10c.926 0 1.648-.746 1.648-1.688 0-.437-.18-.835-.437-1.125-.29-.289-.438-.652-.438-1.125a1.64 1.64 0 0 1 1.668-1.668h1.996c3.051 0 5.555-2.503 5.555-5.554C21.965 6.012 17.461 2 12 2z"/>',
  "mouse-pointer-click": '<path d="M14 4.1 12 6"/><path d="m5.1 8-2.9-.8"/><path d="m6 12-1.9 2"/><path d="M7.2 2.2 8 5.1"/><path d="M9.037 9.69a.498.498 0 0 1 .653-.653l11 4.5a.5.5 0 0 1-.074.949l-4.349 1.041a1 1 0 0 0-.74.739l-1.04 4.35a.5.5 0 0 1-.95.074z"/>',
  "chevrons-up-down": '<path d="m7 15 5 5 5-5"/><path d="m7 9 5-5 5 5"/>',
  "layers": '<path d="M12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83z"/><path d="M2 12a1 1 0 0 0 .58.91l8.6 3.91a2 2 0 0 0 1.65 0l8.58-3.9A1 1 0 0 0 22 12"/><path d="M2 17a1 1 0 0 0 .58.91l8.6 3.91a2 2 0 0 0 1.65 0l8.58-3.9A1 1 0 0 0 22 17"/>',
};

const INK = "#1B1D17";

// One original panda head. Moods change only the eyes and mouth, so the
// character stays recognisable at 20px (logo) and at 120px (empty states).
export function pandaSvg(mood: PandaMood, size: number): string {
  if (!OWN.includes(mood)) return moodSvg(mood, size);
  const pupilY = mood === "working" ? 33.6 : mood === "unsure" ? 31 : 32.4;
  const mouth = mood === "unsure"
    ? '<path d="M29 47h6" fill="none" stroke="' + INK + '" stroke-width="1.8" stroke-linecap="round"/>'
    : '<path d="M28.6 46.2q3.4 2.8 6.8 0" fill="none" stroke="' + INK + '" stroke-width="1.8" stroke-linecap="round"/>';
  return '<svg class="panda panda-' + mood + '" width="' + size + '" height="' + size + '" viewBox="0 0 64 64" aria-hidden="true">'
    + '<g class="body">'
    + '<circle cx="14.5" cy="16.5" r="8.5" fill="' + INK + '"/><circle cx="49.5" cy="16.5" r="8.5" fill="' + INK + '"/>'
    + '<path class="leaf" d="M50 10.5c3.2-5.4 8.8-6.6 11.6-5.4-.4 4.4-5.2 8.4-11.6 5.4z" fill="var(--olive-500)"/>'
    + '<path d="M50 10.5c3-2.4 6-4 9-5" fill="none" stroke="var(--olive-700)" stroke-width="1" stroke-linecap="round"/>'
    + '<ellipse cx="32" cy="36" rx="24" ry="21.5" fill="#fff" stroke="' + INK + '" stroke-width="2"/>'
    + '<ellipse cx="22.5" cy="33.5" rx="6.4" ry="8.4" transform="rotate(-28 22.5 33.5)" fill="' + INK + '"/>'
    + '<ellipse cx="41.5" cy="33.5" rx="6.4" ry="8.4" transform="rotate(28 41.5 33.5)" fill="' + INK + '"/>'
    + '<g class="eyes"><circle cx="23.4" cy="32.6" r="3.1" fill="#fff"/><circle cx="40.6" cy="32.6" r="3.1" fill="#fff"/>'
    + '<g class="pupils"><circle cx="23.8" cy="' + pupilY + '" r="1.7" fill="' + INK + '"/><circle cx="41" cy="' + pupilY + '" r="1.7" fill="' + INK + '"/></g></g>'
    + '<ellipse cx="32" cy="42" rx="3.4" ry="2.3" fill="' + INK + '"/>'
    + mouth
    + '<ellipse cx="16.5" cy="43.5" rx="3.2" ry="2" fill="var(--olive-100)"/><ellipse cx="47.5" cy="43.5" rx="3.2" ry="2" fill="var(--olive-100)"/>'
    + '</g></svg>';
}

// conversational.js mood(): the same head with the moods it adds.
function line(d: string, w?: number): string {
  return '<path d="' + d + '" fill="none" stroke="' + INK + '" stroke-width="' + (w || 1.8) + '" stroke-linecap="round"/>';
}
function whites(r: number): string {
  return '<circle cx="23.4" cy="32.6" r="' + r + '" fill="#fff"/><circle cx="40.6" cy="32.6" r="' + r + '" fill="#fff"/>';
}
function pupils(dx: number, dy: number, r: number): string {
  return '<g class="pupils"><circle cx="' + (23.8 + dx) + '" cy="' + (32.4 + dy) + '" r="' + r + '" fill="' + INK + '"/>'
    + '<circle cx="' + (41 + dx) + '" cy="' + (32.4 + dy) + '" r="' + r + '" fill="' + INK + '"/></g>';
}

function moodSvg(name: PandaMood, size: number): string {
  let eyes = '<g class="eyes">' + whites(3.1) + pupils(0, 0, 1.7) + "</g>";
  let mouth = line("M28.6 46.2q3.4 2.8 6.8 0");
  let cheeks = "var(--olive-100)";
  let face = "";
  let outside = "";
  if (name === "hello") {
    eyes = '<g class="eyes">' + whites(3.3) + pupils(0, 0, 1.9)
      + '<circle cx="24.6" cy="31.5" r=".6" fill="#fff"/><circle cx="41.8" cy="31.5" r=".6" fill="#fff"/></g>';
    mouth = '<path d="M28.4 45.4h7.2q-.4 4.2-3.6 4.2t-3.6-4.2z" fill="' + INK + '"/>';
    outside = '<g class="paw"><ellipse cx="57.6" cy="40.5" rx="5.4" ry="6.4" transform="rotate(14 57.6 40.5)" fill="' + INK + '"/>'
      + '<circle cx="55.9" cy="37.4" r="1.15" fill="var(--olive-100)"/><circle cx="58.9" cy="37.9" r="1.15" fill="var(--olive-100)"/><ellipse cx="57.2" cy="41.8" rx="2.1" ry="1.7" fill="var(--olive-100)"/></g>';
  } else if (name === "searching") {
    mouth = line("M29.6 46.6q2.4 1.2 4.8 0");
  } else if (name === "thinking") {
    eyes = '<g class="eyes">' + whites(3.1) + pupils(0.9, -1.9, 1.7) + "</g>";
    mouth = line("M29.6 47q1.2-1 2.4 0t2.4 0");
    outside = '<g class="dots"><circle class="dot" cx="26" cy="5.5" r="1.7" fill="var(--olive-500)"/>'
      + '<circle class="dot" cx="32" cy="4" r="1.7" fill="var(--olive-500)"/><circle class="dot" cx="38" cy="5.5" r="1.7" fill="var(--olive-500)"/></g>';
  } else if (name === "writing") {
    eyes = '<g class="eyes">' + whites(3.1) + pupils(0, 1.7, 1.7)
      + '<path d="M20.3 32.6a3.1 3.1 0 0 1 6.2 0zM37.5 32.6a3.1 3.1 0 0 1 6.2 0z" fill="' + INK + '"/></g>';
    mouth = line("M29.8 46.6q2.2 1 4.4 0");
  } else if (name === "pleased") {
    eyes = '<path d="M20.4 34q3-3.4 6 0M37.6 34q3-3.4 6 0" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round"/>';
    mouth = line("M28 45.8q4 3.8 8 0");
    cheeks = "var(--olive-300)";
  } else if (name === "caring") {
    eyes = '<g class="eyes">' + whites(3.1) + pupils(0, 0.7, 1.7) + "</g>";
    face = line("M18.8 24q3.4-2.6 7.4-1.8", 1.6) + line("M37.8 22.2q4-.8 7.4 1.8", 1.6);
    mouth = line("M29.4 46.4q2.6 1.6 5.2 0");
  }
  return '<svg class="panda panda-' + name + '" width="' + size + '" height="' + size + '" viewBox="0 0 64 64" aria-hidden="true">'
    + '<g class="body">'
    + '<circle cx="14.5" cy="16.5" r="8.5" fill="' + INK + '"/><circle cx="49.5" cy="16.5" r="8.5" fill="' + INK + '"/>'
    + '<path class="leaf" d="M50 10.5c3.2-5.4 8.8-6.6 11.6-5.4-.4 4.4-5.2 8.4-11.6 5.4z" fill="var(--olive-500)"/>'
    + '<path d="M50 10.5c3-2.4 6-4 9-5" fill="none" stroke="var(--olive-700)" stroke-width="1" stroke-linecap="round"/>'
    + '<ellipse cx="32" cy="36" rx="24" ry="21.5" fill="#fff" stroke="' + INK + '" stroke-width="2"/>'
    + '<ellipse cx="22.5" cy="33.5" rx="6.4" ry="8.4" transform="rotate(-28 22.5 33.5)" fill="' + INK + '"/>'
    + '<ellipse cx="41.5" cy="33.5" rx="6.4" ry="8.4" transform="rotate(28 41.5 33.5)" fill="' + INK + '"/>'
    + eyes + face
    + '<ellipse cx="32" cy="42" rx="3.4" ry="2.3" fill="' + INK + '"/>'
    + mouth
    + '<ellipse cx="16.5" cy="43.5" rx="3.2" ry="2" fill="' + cheeks + '"/><ellipse cx="47.5" cy="43.5" rx="3.2" ry="2" fill="' + cheeks + '"/>'
    + "</g>" + outside + "</svg>";
}
