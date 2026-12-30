const shortcuts = [
  {
    id: "asset",
    label: "에셋 생성",
    file: "asset-creator.html",
    icon: "M4 4h16v16H4z M4 16l5-5 4 4 2-2 5 5 M15 8h.01",
  },
  {
    id: "voice",
    label: "보이스 에셋",
    file: "voice-creator.html",
    icon: "M3 3l18 18 M9 11a3 3 0 0 0 2.3 2.92 M9 5a3 3 0 0 1 6 0v6 M5 10v1a7 7 0 0 0 10 6.3 M19 10v1a7 7 0 0 1-.5 2.6 M12 18v4 M8 22h8",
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
  {
    id: "design",
    label: "프리비즈 설계 확인",
    file: "previs-design-inspector.html",
    icon: "M6 3h9l4 4v14H6z M14 3v5h5 M9 12h7 M9 16h7",
  },
  {
    id: "upload",
    label: "프리비즈 업로드",
    file: "wan-upload.html",
    icon: "M12 16V4 M7 9l5-5 5 5 M4 15v5h16v-5",
  },
];

function toolUrl(id, file, current) {
  const pageUrl = new URL(window.location.href);
  if (id === current) return pageUrl.href;

  const local = ["127.0.0.1", "localhost", "[::1]"].includes(pageUrl.hostname);
  if (local && (id === "asset" || current === "asset")) {
    const tool = new URL("/" + file, pageUrl);
    if (id === "asset") {
      tool.port = "9010";
      if (pageUrl.port && pageUrl.port !== "9000") {
        tool.searchParams.set("videoPort", pageUrl.port);
      }
    } else {
      const videoPort = Number(pageUrl.searchParams.get("videoPort"));
      tool.port = Number.isInteger(videoPort) && videoPort > 0 && videoPort <= 65535 && videoPort !== 9010
        ? String(videoPort) : "9000";
    }
    return tool.href;
  }
  if (pageUrl.hostname === "php8.han.kr" && pageUrl.pathname.startsWith("/study/")) {
    if (id === "asset") return new URL("./asset-creator.html", pageUrl).href;
    if (id === "shortform") return new URL("./previs-console-dev.html", pageUrl).href;
    return new URL(file, "https://api-aipro.chatbaram.com/v1/previs/").href;
  }
  if (pageUrl.hostname === "api-aipro.chatbaram.com" && id === "asset") {
    return "https://php8.han.kr/study/asset-creator.html";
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
