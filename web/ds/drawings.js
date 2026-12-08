/* Original drawings for the DS8884 Storage Management GUI (HERC-SE): menu
   icons, the frame, and the tiles of the create dialogs.  No IBM artwork. */
"use strict";

const DRAW = (() => {
  const svg = (vb, body) => `<svg viewBox="${vb}" xmlns="http://www.w3.org/2000/svg">${body}</svg>`;
  const grad = (id, a, b) => `<linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${a}"/><stop offset="1" stop-color="${b}"/></linearGradient>`;
  const cyl = (x, y, w, h, top, side, id) =>
    `<path d="M${x} ${y}v${h}a${w / 2} ${w / 6} 0 0 0 ${w} 0v-${h}" fill="url(#${id})" stroke="#2c4f7c" stroke-width="1"/>` +
    `<ellipse cx="${x + w / 2}" cy="${y}" rx="${w / 2}" ry="${w / 6}" fill="${top}" stroke="#2c4f7c" stroke-width="1"/>`;

  const icons = {
    monitoring: svg("0 0 32 32", `<defs>${grad("mg", "#9fc4ec", "#3c6ea8")}</defs>
      <rect x="3" y="5" width="26" height="17" rx="2" fill="#4b4f54"/><rect x="5" y="7" width="22" height="13" fill="url(#mg)"/>
      <polyline points="6,17 10,13 13,15 17,9 21,12 26,8" fill="none" stroke="#fff" stroke-width="1.6"/>
      <rect x="13" y="22" width="6" height="4" fill="#6b6f74"/><rect x="9" y="26" width="14" height="2" rx="1" fill="#4b4f54"/>`),
    pools: svg("0 0 32 32", `<defs>${grad("pg", "#cfe2f7", "#5d8fc8")}</defs>
      ${cyl(4, 9, 14, 7, "#e8f1fb", 0, "pg")}${cyl(14, 13, 14, 7, "#e8f1fb", 0, "pg")}${cyl(8, 19, 14, 6, "#e8f1fb", 0, "pg")}`),
    volumes: svg("0 0 32 32", `<defs>${grad("vg", "#d5e5f7", "#4f82bd")}</defs>${cyl(8, 6, 16, 18, "#eef5fc", 0, "vg")}
      <path d="M8 12a8 2.7 0 0 0 16 0M8 18a8 2.7 0 0 0 16 0" fill="none" stroke="#2c4f7c" stroke-width=".8"/>`),
    hosts: svg("0 0 32 32", `<defs>${grad("hg", "#7d8288", "#2e3135")}</defs>
      <rect x="9" y="3" width="14" height="26" rx="1.5" fill="url(#hg)"/>
      <rect x="11" y="6" width="10" height="2" fill="#9ad0ff"/><rect x="11" y="10" width="10" height="2" fill="#9ad0ff"/>
      <rect x="11" y="14" width="10" height="2" fill="#9ad0ff"/><circle cx="16" cy="24" r="1.6" fill="#7ce06a"/>`),
    access: svg("0 0 32 32", `<defs>${grad("ag", "#f2d6a2", "#c48a32")}</defs>
      <circle cx="12" cy="10" r="5" fill="#5d7fa8"/><path d="M3 27c0-6 4-9 9-9s9 3 9 9z" fill="#5d7fa8"/>
      <circle cx="23" cy="20" r="3.5" fill="none" stroke="url(#ag)" stroke-width="2.4"/>
      <path d="M24 23l4 5M26.5 26.3l1.6-1.2" stroke="#c48a32" stroke-width="2.2" fill="none"/>`),
    settings: svg("0 0 32 32", `<defs>${grad("sg", "#c9ced4", "#5f656c")}</defs>
      <path d="M16 3l2.2 3.5 4-1 .9 4 3.9 1.2-1.3 3.9 2.7 3.1-3.2 2.6.6 4.1-4.1.2-1.7 3.8L16 26.6l-3.8 1.8-1.7-3.8-4.1-.2.6-4.1L3.8 17.7l2.7-3.1-1.3-3.9L9.1 9.5l.9-4 4 1z" fill="url(#sg)" stroke="#3d4247"/>
      <circle cx="16" cy="16" r="4.5" fill="#f4f4f4" stroke="#3d4247"/>`),
    copy: svg("0 0 32 32", `<defs>${grad("cg", "#d5e5f7", "#4f82bd")}</defs>${cyl(2, 8, 11, 15, "#eef5fc", 0, "cg")}${cyl(19, 8, 11, 15, "#eef5fc", 0, "cg")}
      <path d="M13 15h5l-2-2.5M18 15l-2 2.5" fill="none" stroke="#2f8a12" stroke-width="2"/>`),
    dscli: svg("0 0 32 28", `<rect x="1" y="1" width="30" height="26" rx="3" fill="#1d1f21" stroke="#555"/>
      <rect x="1" y="1" width="30" height="5" rx="2" fill="#4b4e51"/>
      <path d="M6 12l5 4-5 4" fill="none" stroke="#7fd36b" stroke-width="2"/><rect x="13" y="19" width="9" height="2" fill="#7fd36b"/>`),
    home: svg("0 0 16 16", `<path d="M2 8l6-5.5L14 8M4 7v6.5h3v-4h2v4h3V7" fill="none" stroke="#fff" stroke-width="1.5"/>`),
  };

  // The DS8884 base frame (model 984): a 40U rack, front view.  Regions carry
  // data-part names; the System page shows each part's properties on hover.
  function frame(opts = {}) {
    const w = 150, h = 330;
    const parts = [];
    const enc = (y, label, part, color = "#2b2e31") =>
      parts.push(`<g data-part="${part}" class="fpart"><rect x="18" y="${y}" width="114" height="22" rx="1" fill="${color}" stroke="#111"/>` +
        Array.from({ length: 12 }, (_, i) => `<rect x="${22 + i * 9}" y="${y + 3}" width="6" height="16" fill="#4a4e53" stroke="#191b1d" stroke-width=".5"/>` +
          `<circle cx="${25 + i * 9}" cy="${y + 17}" r=".9" fill="${opts.busy ? "#7ce06a" : "#5bbf4a"}"/>`).join("") +
        `<title>${label}</title></g>`);
    enc(26, "Storage enclosure 1", "encl1");
    enc(50, "Storage enclosure 2", "encl2");
    enc(74, "Storage enclosure 3", "encl3");
    enc(98, "Storage enclosure 4", "encl4");
    parts.push(`<g data-part="hmc" class="fpart"><rect x="18" y="124" width="114" height="14" fill="#383b3f" stroke="#111"/>
      <rect x="24" y="127" width="44" height="8" fill="#1b1d1f"/><circle cx="122" cy="131" r="2" fill="#5bbf4a"/><title>Management console</title></g>`);
    for (const [i, y] of [[1, 142], [2, 166]]) {
      parts.push(`<g data-part="node${i - 1}" class="fpart"><rect x="18" y="${y}" width="114" height="20" fill="#303337" stroke="#111"/>
        ${Array.from({ length: 10 }, (_, k) => `<rect x="${24 + k * 10}" y="${y + 4}" width="7" height="12" fill="#1d2023"/>`).join("")}
        <circle cx="124" cy="${y + 10}" r="2" fill="#5bbf4a"/><title>Processor node ${i - 1}</title></g>`);
    }
    for (const [i, y] of [[1, 190], [2, 216]]) {
      parts.push(`<g data-part="io${i}" class="fpart"><rect x="18" y="${y}" width="114" height="22" fill="#2a2d30" stroke="#111"/>
        ${Array.from({ length: 4 }, (_, k) => `<rect x="${26 + k * 26}" y="${y + 3}" width="20" height="16" fill="#3e4247" stroke="#16181a"/>
          <circle cx="${36 + k * 26}" cy="${y + 15}" r="1.3" fill="#5bbf4a"/>`).join("")}<title>I/O enclosure ${i}</title></g>`);
    }
    parts.push(`<g data-part="power" class="fpart"><rect x="18" y="242" width="114" height="40" fill="#25282b" stroke="#111"/>
      <rect x="24" y="248" width="48" height="28" fill="#33373b"/><rect x="78" y="248" width="48" height="28" fill="#33373b"/>
      <circle cx="66" cy="252" r="1.5" fill="#5bbf4a"/><circle cx="120" cy="252" r="1.5" fill="#5bbf4a"/><title>DC-UPS</title></g>`);
    return svg(`0 0 ${w} ${h}`, `<defs>${grad("fr", "#3a3d41", "#15171a")}</defs>
      <rect x="8" y="6" width="134" height="312" rx="4" fill="url(#fr)" stroke="#000"/>
      <rect x="14" y="12" width="122" height="10" rx="2" fill="#24272a"/>
      ${parts.join("")}
      <rect x="18" y="288" width="114" height="24" fill="#1d1f22" stroke="#111"/>
      <text x="75" y="304" fill="#8a8f95" font-size="9" text-anchor="middle" font-family="Helvetica,Arial">DS8884</text>`);
  }

  const tiles = {
    fb: svg("0 0 60 60", `<defs>${grad("t1", "#d5e5f7", "#4f82bd")}</defs>${cyl(6, 18, 22, 18, "#eef5fc", 0, "t1")}${cyl(30, 22, 22, 18, "#eef5fc", 0, "t1")}`),
    ckd: svg("0 0 60 60", `<defs>${grad("t2", "#d5e5f7", "#4f82bd")}</defs>${cyl(6, 18, 22, 18, "#eef5fc", 0, "t2")}${cyl(30, 22, 22, 18, "#eef5fc", 0, "t2")}
      <rect x="14" y="40" width="32" height="13" rx="3" fill="#3d4247"/><text x="30" y="50" font-size="9" fill="#fff" text-anchor="middle" font-family="Helvetica,Arial" font-weight="bold">CKD</text>`),
    custom: svg("0 0 60 60", `<defs>${grad("t3", "#d5e5f7", "#4f82bd")}</defs>${cyl(6, 18, 22, 18, "#eef5fc", 0, "t3")}${cyl(30, 22, 22, 18, "#eef5fc", 0, "t3")}
      <circle cx="46" cy="44" r="9" fill="#f4f4f4" stroke="#3d4247" stroke-width="2"/><path d="M42 44h8M46 40v8" stroke="#3d4247" stroke-width="2"/>`),
    zhost: svg("0 0 60 60", `<defs>${grad("t4", "#7d8288", "#2e3135")}</defs><rect x="12" y="6" width="36" height="48" rx="2" fill="url(#t4)"/>
      <rect x="16" y="11" width="28" height="5" fill="#9ad0ff"/><rect x="16" y="19" width="28" height="5" fill="#9ad0ff"/><rect x="16" y="27" width="28" height="5" fill="#9ad0ff"/>
      <text x="30" y="47" font-size="10" fill="#fff" text-anchor="middle" font-family="Helvetica,Arial" font-weight="bold">FICON</text>`),
    ohost: svg("0 0 60 60", `<defs>${grad("t5", "#7d8288", "#2e3135")}</defs><rect x="18" y="6" width="24" height="48" rx="2" fill="url(#t5)"/>
      <rect x="21" y="11" width="18" height="4" fill="#9ad0ff"/><rect x="21" y="18" width="18" height="4" fill="#9ad0ff"/><circle cx="30" cy="46" r="2" fill="#7ce06a"/>`),
  };
  return { icons, frame, tiles };
})();
