// Stroke icons on a 24 px grid (drawn for this application; styled by the .i class in app.css). Built with
// createElementNS, so no markup strings and nothing that the Content-Security-Policy would block.
const NS = "http://www.w3.org/2000/svg";

export const PATHS = {
  monitor: "M4 8V5a1 1 0 0 1 1-1h3M16 4h3a1 1 0 0 1 1 1v3M20 16v3a1 1 0 0 1-1 1h-3M8 20H5a1 1 0 0 1-1-1v-3M15.5 12a3.5 3.5 0 1 1-7 0a3.5 3.5 0 1 1 7 0Z",
  chart: "M4 20h16M7 16v-5M12 16V7M17 16v-8",
  list: "M9 6h11M9 12h11M9 18h11M4 6h1M4 12h1M4 18h1",
  pulse: "M3 12h4l2.5-6 5 12 2.5-6h4",
  assistant: "M5 5h14a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1h-8l-4 3.5V16H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1ZM8.5 9.5h7M8.5 12.5h4.5",
  database: "M4 6c0-1.66 3.58-3 8-3s8 1.34 8 3-3.58 3-8 3-8-1.34-8-3ZM4 6v12c0 1.66 3.58 3 8 3s8-1.34 8-3V6M4 12c0 1.66 3.58 3 8 3s8-1.34 8-3",
  folder: "M3.5 7a1 1 0 0 1 1-1h4.6l2 2h8.4a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1h-15a1 1 0 0 1-1-1Z",
  camera: "M4 8h3l1.5-2h7L17 8h3a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V9a1 1 0 0 1 1-1ZM15.5 13a3.5 3.5 0 1 1-7 0a3.5 3.5 0 1 1 7 0Z",
  webcam: "M18 9a6 6 0 1 1-12 0a6 6 0 1 1 12 0ZM13.5 9a1.5 1.5 0 1 1-3 0a1.5 1.5 0 1 1 3 0ZM8 14.5 6.5 20h11L16 14.5",
  upload: "M12 15V4M7.5 8.5 12 4l4.5 4.5M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4",
  download: "M12 4v11M7.5 10.5 12 15l4.5-4.5M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4",
  play: "M8 5.5v13l10-6.5Z",
  pause: "M8.5 5v14M15.5 5v14",
  stop: "M6.5 6.5h11v11h-11Z",
  cancel: "M8.3 3h7.4L21 8.3v7.4L15.7 21H8.3L3 15.7V8.3ZM9 9l6 6M15 9l-6 6",
  replay: "M20 12a8 8 0 1 1-2.34-5.66M20 4v4h-4",
  trash: "M4 7h16M9.5 7V4.5h5V7M6.5 7l1 13h9l1-13M10 11v5M14 11v5",
  check: "M5 12.5l4.5 4.5L19 7.5",
  alert: "M12 3.5 21.5 20h-19ZM12 10v4.5M12 17.2v.3",
  info: "M21 12a9 9 0 1 1-18 0a9 9 0 1 1 18 0ZM12 11v5.5M12 7.8v.4",
  x: "M6 6l12 12M18 6 6 18",
  chevron: "M9 6l6 6-6 6",
  back: "M15 6l-6 6 6 6",
  cpu: "M7 7h10v10H7ZM10 10h4v4h-4ZM9.5 4v3M14.5 4v3M9.5 17v3M14.5 17v3M4 9.5h3M4 14.5h3M17 9.5h3M17 14.5h3",
  cloud: "M7 18.5h10.5a4 4 0 0 0 .6-7.95A6 6 0 0 0 6.6 9.1 4.75 4.75 0 0 0 7 18.5Z",
  server: "M4 4.5h16v6H4ZM4 13.5h16v6H4ZM7.5 7.5h1M7.5 16.5h1",
  sliders: "M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4",
  send: "M4 12 20 4l-6 16-2.5-6.5ZM11.5 13.5 20 4",
  spark: "M12 3.5l1.9 5.1 5.1 1.9-5.1 1.9-1.9 5.1-1.9-5.1L5 10.5l5.1-1.9ZM18.5 16.5l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8Z",
  image: "M4 5h16v14H4ZM4 16l4.5-4.5 4 4 2.5-2.5L20 18M15 9.5h.5",
  clock: "M21 12a9 9 0 1 1-18 0a9 9 0 1 1 18 0ZM12 7.5V12l3 2",
  search: "M17 10.5a6.5 6.5 0 1 1-13 0a6.5 6.5 0 1 1 13 0ZM15.5 15.5 20 20",
  archive: "M4 4.5h16v4H4ZM5 8.5V20h14V8.5M10 12.5h4",
  eye: "M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12ZM14.5 12a2.5 2.5 0 1 1-5 0a2.5 2.5 0 1 1 5 0Z",
  flame: "M12 3c1 3.5 5 5.5 5 10a5 5 0 0 1-10 0c0-2.5 1.5-4 2.5-5 .5 2 1.5 3 2.5 3 0-2.5-.5-5.5 0-8Z",
  gate: "M4 20V9M20 20V9M3 9h18M12 9v6M9 13l3 3 3-3",
  shield: "M12 3.5 19.5 6v5.5c0 4.5-3.2 7.8-7.5 9-4.3-1.2-7.5-4.5-7.5-9V6ZM8.8 12l2.2 2.2 4.2-4.4",
  layers: "M12 3.5 21 8l-9 4.5L3 8ZM3 12.5l9 4.5 9-4.5M3 16.5l9 4.5 9-4.5",
  link: "M5 12.5a10 10 0 0 1 14 0M8.5 15.8a5 5 0 0 1 7 0M12 19h.01",
  gauge: "M4.5 17.5a8.5 8.5 0 1 1 15 0M12 13l4-4.5M13.5 13a1.5 1.5 0 1 1-3 0a1.5 1.5 0 1 1 3 0Z",
  file: "M6 3.5h8l4 4V20.5H6ZM14 3.5v4h4M9 12.5h6M9 16h6",
};

export function icon(name, cls) {
  const s = document.createElementNS(NS, "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("class", "i" + (cls ? " " + cls : ""));
  s.setAttribute("aria-hidden", "true");
  s.setAttribute("focusable", "false");
  const p = document.createElementNS(NS, "path");
  p.setAttribute("d", PATHS[name] || PATHS.info);
  s.appendChild(p);
  return s;
}
