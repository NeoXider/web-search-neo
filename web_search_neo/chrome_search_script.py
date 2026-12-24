"""In-page script that reads Google results from the rendered Chrome page."""

CHROME_SEARCH_SCRIPT = r"""
const limit = Math.max(1, Math.min(Number(arguments[0]) || 5, 20));
const clean = (value) => String(value == null ? "" : value).replace(/\s+/g, " ").trim();
const blockText = (node) => clean(node ? (node.innerText || node.textContent || "") : "");
const consentSelector = 'iframe[src*="recaptcha"], iframe[src*="captcha"], #captcha-form, form[action*="consent.google.com"], [id*="captcha"]';
const markers = [
  "unusual traffic",
  "not a robot",
  "verify you are human",
  "our systems have detected",
  "sorry for the inconvenience",
  "before you continue",
  "найдена необычная активность",
  "необычный трафик",
  "подтвердите, что вы не робот",
  "слишком много запросов"
];
const pageText = () => String(document.body ? (document.body.innerText || document.body.textContent || "") : "");
let headings = [];
for (let attempt = 0; attempt < 8; attempt += 1) {
  if (document.querySelector(consentSelector)) break;
  headings = Array.from(document.querySelectorAll("a h3"));
  if (headings.length) break;
  const probe = pageText().toLowerCase();
  if (markers.some((marker) => probe.includes(marker))) break;
  if (attempt < 7) await new Promise((resolve) => setTimeout(resolve, 200));
}
const body = pageText().toLowerCase();
const reason = markers.find((marker) => body.includes(marker)) || "";
if (document.querySelector(consentSelector) || (reason && !headings.length)) {
  return { challenge: true, reason: reason || "Google consent or captcha page", results: [] };
}
const unwrapUrl = (value) => {
  const href = String(value || "").trim();
  if (!href) return "";
  try {
    const url = new URL(href, location.href);
    if (url.hostname.endsWith("google.com") && url.pathname === "/url") {
      const target = url.searchParams.get("q") || url.searchParams.get("url");
      if (target) return target;
    }
    return url.href;
  } catch (_) {
    return "";
  }
};
const blockedHosts = /(?:^|\.)(?:google\.[a-z.]+|gstatic\.com|googleusercontent\.com)$/i;
const isResultUrl = (value) => {
  if (!/^https?:\/\//i.test(value)) return false;
  try {
    return !blockedHosts.test(new URL(value).hostname);
  } catch (_) {
    return false;
  }
};
const skipLines = new Set(["·", "•", "Перевести эту страницу", "Translate this page"]);
const seen = new Set();
const output = [];
for (const heading of headings) {
  if (output.length >= limit) break;
  const link = heading.closest("a");
  if (!link) continue;
  const href = link.getAttribute("href") || link.href || "";
  if (!href || href.startsWith("#") || href.startsWith("javascript:")) continue;
  const url = unwrapUrl(link.href || href);
  if (!isResultUrl(url)) continue;
  const key = url.replace(/#.*$/, "");
  if (seen.has(key)) continue;
  const title = blockText(heading);
  if (!title) continue;
  const box = heading.closest("[data-snc]") || heading.closest(".MjjYud, .N54PNb, .g");
  const titleBlock = heading.closest(".yuRUbf, [data-snf='x5WNvb']");
  let snippet = "";
  if (box) {
    for (const selector of [".VwiC3b", ".yXK7lf", ".MUxGbd", ".lEBKkf", ".IsZvec", "[data-sncf]"]) {
      const node = box.querySelector(selector);
      if (node && !node.contains(heading) && blockText(node)) {
        snippet = blockText(node);
        break;
      }
    }
    if (!snippet) {
      const noise = blockText(titleBlock) + " " + title;
      const lines = String(box.innerText || box.textContent || "").split(/\n+/).map(clean).filter(Boolean);
      snippet = clean(lines.filter((line) => {
        if (skipLines.has(line)) return false;
        if (/^https?:\/\//i.test(line)) return false;
        if (/^(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:\/.*)?$/i.test(line)) return false;
        if (noise.includes(line)) return false;
        return true;
      }).join(" "));
    }
  }
  seen.add(key);
  output.push({ title, url, snippet: snippet.slice(0, 1200) });
}
return { challenge: false, reason: "", results: output };
"""
