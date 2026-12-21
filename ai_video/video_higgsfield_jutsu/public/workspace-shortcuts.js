const shortcuts = [
  {
    id: "asset",
    label: "에셋 생성",
    file: "asset-creator.html",
    icon: "M4 4h16v16H4z M4 16l5-5 4 4 2-2 5 5 M15 8h.01",
  },
  {
    id: "movie",
    label: "영화 스튜디오",
    file: "movie-creator.html",
    icon: "M3 8h18v12H3z M3 8l-1-4 18-3 1 4-18 3 M7 3l2 4 M13 2l2 4 M10 11l5 3-5 3z",
  },
  {
    id: "shortform",
    label: "숏폼 콘솔",
    file: "previs-console01.html",
    icon: "M3 5h18v14H3z M7 9l3 3-3 3 M13 15h4",
  },
];

function toolUrl(id, file, current) {
  const pageUrl = new URL(window.location.href);
  const local = ["127.0.0.1", "localhost", "[::1]"].includes(pageUrl.hostname);
  if (local && (id === "asset" || current === "asset")) {
    const tool = new URL("/" + file, pageUrl);
    tool.port = id === "asset" ? "9010" : "9000";
    return tool.href;
  }
  return new URL("./" + file, pageUrl).href;
}

const svgNamespace = "http://www.w3.org/2000/svg";
for (const nav of document.querySelectorAll(".workspace-shortcuts[data-current]")) {
  for (const { id, label, file, icon } of shortcuts) {
    const link = document.createElement("a");
    link.href = toolUrl(id, file, nav.dataset.current);
    link.title = label;
    link.setAttribute("aria-label", label);
    if (id === nav.dataset.current) link.setAttribute("aria-current", "page");

    const svg = document.createElementNS(svgNamespace, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(svgNamespace, "path");
    path.setAttribute("d", icon);
    svg.append(path);
    link.append(svg);
    nav.append(link);
  }
}
