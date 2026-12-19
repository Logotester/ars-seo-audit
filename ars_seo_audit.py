"""ARS SEO Audit: a small, honest SEO check for any website.

The tool fetches a homepage plus a small, stated sample of pages and
reports the technical SEO problems a careful developer would find by
hand: titles, meta descriptions, canonicals, robots rules, sitemaps,
structured data, headings, images, internal links, redirects and
response time.

Standard library only. A check that could not run is reported as
skipped -- never as a pass, and never as a finding.

Crawling is deliberately bounded: the homepage plus a stated sample of
pages taken from the sitemap (internal links if there is no sitemap),
and a bounded link sample, with a short pause between requests. Every
count is reported exactly, so you always know how much was checked and
how much was not. This is a sampled audit, not a full crawl, and it
will not hammer a server.

Along with the findings you get a weighted score and letter grade, the
top three fixes in priority order with ready-to-paste snippets where a
snippet makes sense, an optional single-file HTML report, and an SVG
score badge for your own README.

For a full crawl with fix guidance across a whole site, see
https://arscodes.store
"""

from __future__ import annotations

import argparse
import gzip
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from html import escape as html_escape
from html.parser import HTMLParser

__version__ = "0.1.0"
USER_AGENT = "ars-seo-audit/%s (+https://arscodes.store)" % __version__

PASS = "pass"
WARN = "warn"
FAIL = "fail"
SKIPPED = "skipped"

# Anchor text that tells a reader (or a search engine) nothing.
VAGUE_ANCHORS = {
    "click here", "here", "read more", "more", "link", "this",
    "this page", "learn more", "go", "check it out",
}

MAX_PAGES = 50
MAX_LINK_SAMPLE = 50
REQUEST_PAUSE = 0.2  # seconds between requests to the same site

# How much each check matters to the score and to priority ordering.
# Things that keep a site out of search altogether weigh most; polish
# weighs least. Anything not listed weighs 1.
WEIGHTS = {
    "homepage-status": 3, "robots-meta": 3, "robots-blocking": 3,
    "https-redirect": 3, "noindex-in-sitemap": 3,
    "title": 2, "meta-description": 2, "sitemap": 2, "sitemap-sample": 2,
    "broken-links": 2, "h1": 2, "canonical": 2, "viewport": 2,
    "duplicate-titles": 2, "pages-missing-titles": 2,
}


@dataclass
class Check:
    """One check and its outcome."""

    id: str
    category: str
    status: str  # pass / warn / fail / skipped
    message: str
    fix: str = ""
    details: dict = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)


@dataclass
class Page:
    url: str
    final_url: str
    status: int
    elapsed: float
    html: str
    parsed: "ParsedPage | None" = None


@dataclass
class ParsedPage:
    title: str = ""
    metas: dict = field(default_factory=dict)       # name -> content
    properties: dict = field(default_factory=dict)  # og:* -> content
    canonical: str = ""
    headings: list = field(default_factory=list)    # [(level, text), ...]
    images: list = field(default_factory=list)      # [dict(src, alt, loading)]
    links: list = field(default_factory=list)       # [dict(href, text)]
    jsonld: list = field(default_factory=list)      # raw JSON-LD strings


# --------------------------------------------------------------------------
# HTML parsing (stdlib html.parser; tolerant of real-world markup)
# --------------------------------------------------------------------------

class _Parser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.page = ParsedPage()
        self._capture = None   # ("title",) | ("heading", level) | ("a", href) | ("jsonld",)
        self._buf = []
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v if v is not None else "") for k, v in attrs}
        tag = tag.lower()
        if tag == "title":
            self._capture, self._buf = ("title",), []
        elif tag == "meta":
            content = a.get("content", "").strip()
            if a.get("name"):
                self.page.metas.setdefault(a["name"].lower(), content)
            if a.get("property"):
                self.page.properties.setdefault(a["property"].lower(), content)
        elif tag == "link":
            if "canonical" in a.get("rel", "").lower().split() and not self.page.canonical:
                self.page.canonical = a.get("href", "").strip()
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._capture, self._buf = ("heading", int(tag[1])), []
        elif tag == "img":
            self.page.images.append({
                "src": a.get("src", "").strip(),
                # None means the attribute is absent; "" means deliberately empty.
                "alt": a["alt"] if "alt" in a else None,
                "loading": a.get("loading", "").strip().lower(),
            })
        elif tag == "a" and a.get("href"):
            self._capture, self._buf = ("a", a["href"].strip()), []
        elif tag == "script" and a.get("type", "").strip().lower() == "application/ld+json":
            self._capture, self._buf = ("jsonld",), []

    def handle_data(self, data):
        if self._capture is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self._capture is None:
            return
        kind = self._capture[0]
        text = "".join(self._buf)
        if kind == "title" and tag == "title":
            if not self.page.title:
                self.page.title = " ".join(text.split())
            self._capture = None
        elif kind == "heading" and tag == "h%d" % self._capture[1]:
            self.page.headings.append((self._capture[1], " ".join(text.split())))
            self._capture = None
        elif kind == "a" and tag == "a":
            self.page.links.append({"href": self._capture[1],
                                    "text": " ".join(text.split())})
            self._capture = None
        elif kind == "jsonld" and tag == "script":
            if text.strip():
                self.page.jsonld.append(text.strip())
            self._capture = None


def parse_html(html):
    """Parse an HTML string into a ParsedPage. Never raises on bad markup."""
    parser = _Parser()
    try:
        parser.feed(html or "")
        parser.close()
    except Exception:
        # html.parser is tolerant, but a pathological page should yield
        # whatever we managed to read rather than crash the audit.
        pass
    return parser.page


# --------------------------------------------------------------------------
# Fetching (bounded, with timeouts)
# --------------------------------------------------------------------------

def normalize_url(raw):
    raw = raw.strip()
    if "://" not in raw:
        raw = "https://" + raw
    parts = urllib.parse.urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("not a valid http(s) URL: %r" % raw)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc,
                                    parts.path or "/", parts.query, ""))


def _request(url, timeout, method="GET"):
    req = urllib.request.Request(url, method=method, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml,text/plain,*/*",
        "Accept-Encoding": "gzip",
    })
    return req


def _read_body(stream, max_bytes):
    """Read in pieces up to a cap. A cut-short body raises, so the caller
    retries rather than auditing half a page and calling it a finding."""
    data = b""
    while len(data) < max_bytes:
        piece = stream.read(min(65536, max_bytes - len(data)))
        if not piece:
            break
        data += piece
    return data


def _decompress(body, encoding):
    if (encoding or "").lower() == "gzip" and body:
        try:
            return gzip.decompress(body)
        except (OSError, EOFError):
            return body  # mislabelled or cut short; the caller still gets bytes
    return body


def fetch(url, timeout=10.0, max_bytes=2_000_000):
    """GET a URL, following redirects. Returns (status, final_url, body, elapsed).

    HTTP error statuses are returned, not raised, so a 404 sitemap is a
    finding rather than a crash. Network failures raise OSError/URLError.
    """
    # Some CDNs cut chunked HTTP/1.1 responses short, or close the
    # connection outright, often enough to matter. Retrying a failed
    # read a few times with a short pause is what separates "this page
    # is dead" from "this page was unlucky" -- and only failures retry.
    last = None
    for attempt in range(8):
        if attempt:
            time.sleep(min(0.3 * attempt, 2.0))
        start = time.monotonic()
        try:
            with urllib.request.urlopen(_request(url, timeout), timeout=timeout) as resp:
                body = _decompress(_read_body(resp, max_bytes), resp.headers.get('Content-Encoding'))
                charset = resp.headers.get_content_charset() or "utf-8"
                return (resp.status, resp.geturl(), body.decode(charset, "replace"),
                        time.monotonic() - start)
        except urllib.error.HTTPError as exc:
            try:
                body = _decompress(_read_body(exc, max_bytes), exc.headers.get('Content-Encoding') if exc.headers else '') if exc.fp else b""
            except http.client.HTTPException:
                body = b""
            return (exc.code, exc.geturl() or url, body.decode("utf-8", "replace"),
                    time.monotonic() - start)
        except (http.client.HTTPException, ConnectionError) as exc:
            last = exc
    raise OSError("response kept arriving incomplete after 8 attempts (%s)"
                  % type(last).__name__)


def fetch_status(url, timeout=10.0):
    """Status code for a URL, preferring HEAD and falling back to GET."""
    for method in ("HEAD", "GET"):
        for attempt in range(5):
            if attempt:
                time.sleep(min(0.3 * attempt, 2.0))
            try:
                with urllib.request.urlopen(_request(url, timeout, method), timeout=timeout) as resp:
                    return resp.status
            except urllib.error.HTTPError as exc:
                if method == "HEAD" and exc.code in (403, 405, 501):
                    break  # some servers refuse HEAD; that is not a broken link
                return exc.code
            except (http.client.HTTPException, ConnectionError):
                continue  # dropped connection, not an answer
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_no_redirect(url, timeout=10.0):
    """GET without following redirects. Returns (status, location)."""
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(_request(url, timeout), timeout=timeout) as resp:
            resp.read(1024)
            return resp.status, resp.headers.get("Location", "")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Location", "") if exc.headers else ""


def origin(url):
    p = urllib.parse.urlsplit(url)
    return "%s://%s" % (p.scheme, p.netloc)


def same_site(a, b):
    ha = urllib.parse.urlsplit(a).netloc.lower().removeprefix("www.")
    hb = urllib.parse.urlsplit(b).netloc.lower().removeprefix("www.")
    return ha == hb and bool(ha)


def internal_urls(parsed, base_url):
    """Unique internal page URLs linked from a page, in first-seen order."""
    seen, out = set(), []
    for link in parsed.links:
        href = link["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
            continue
        absolute = urllib.parse.urljoin(base_url, href)
        absolute = urllib.parse.urldefrag(absolute)[0]
        p = urllib.parse.urlsplit(absolute)
        if p.scheme not in ("http", "https") or not same_site(absolute, base_url):
            continue
        if absolute not in seen:
            seen.add(absolute)
            out.append(absolute)
    return out


# --------------------------------------------------------------------------
# robots.txt and sitemaps
# --------------------------------------------------------------------------

def parse_robots(text):
    """Return {'blocks_everything': bool, 'sitemaps': [...], 'disallows': int}.

    Only the wildcard group decides 'blocks everything': a rule aimed at
    one named bot does not take a site out of search.
    """
    sitemaps, disallows = [], 0
    agents = []
    blocks_everything = False
    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            # Consecutive user-agent lines share one group; a rule in
            # between starts a new one. Tracked simply: collect agents
            # until a rule arrives, then keep them until the next agent
            # line that follows a rule.
            if getattr(parse_robots, "_seen_rule", False):
                agents = []
                parse_robots._seen_rule = False
            agents.append(value.lower())
        elif key == "sitemap" and value:
            sitemaps.append(value)
        elif key in ("disallow", "allow"):
            parse_robots._seen_rule = True
            if key == "disallow" and value:
                disallows += 1
                if value == "/" and "*" in agents:
                    blocks_everything = True
        else:
            parse_robots._seen_rule = True
    parse_robots._seen_rule = False
    return {"blocks_everything": blocks_everything,
            "sitemaps": sitemaps, "disallows": disallows}


def parse_sitemap(text):
    """Parse sitemap XML. Returns (kind, [urls]) where kind is 'urlset' or 'index'.

    Raises ValueError when the document is not usable XML.
    """
    try:
        root = ET.fromstring((text or "").strip())
    except ET.ParseError as exc:
        raise ValueError("XML does not parse: %s" % exc) from exc
    tag = root.tag.rsplit("}", 1)[-1].lower()
    urls = []
    # Direct <url><loc> and <sitemap><loc> only. An image sitemap nests
    # <image:loc> inside each URL, and counting those as pages would
    # audit a logo for a missing H1.
    for entry in root:
        if entry.tag.rsplit("}", 1)[-1].lower() not in ("url", "sitemap"):
            continue
        for child in entry:
            if child.tag.rsplit("}", 1)[-1].lower() == "loc" and child.text and child.text.strip():
                urls.append(child.text.strip())
                break
    if tag == "sitemapindex":
        return "index", urls
    if tag == "urlset":
        return "urlset", urls
    raise ValueError("root element is <%s>, not <urlset> or <sitemapindex>" % tag)


# --------------------------------------------------------------------------
# Page checks (pure: parsed page in, checks out -- this is what tests cover)
# --------------------------------------------------------------------------

def check_title(parsed):
    title = parsed.title.strip()
    if not title:
        return Check("title", "Page", FAIL, "No <title> on the homepage.",
                     "Add a unique <title> of roughly 15-65 characters that says what the page offers.")
    n = len(title)
    if 15 <= n <= 65:
        return Check("title", "Page", PASS, "Title is %d characters: %r" % (n, title))
    if n < 15:
        return Check("title", "Page", WARN, "Title is only %d characters: %r" % (n, title),
                     "Lengthen the title to roughly 15-65 characters so it carries the page's main topic.")
    return Check("title", "Page", WARN, "Title is %d characters, so search results will likely cut it off." % n,
                 "Shorten the title to roughly 65 characters or less, keeping the important words first.")


def check_meta_description(parsed):
    desc = parsed.metas.get("description", "").strip()
    if not desc:
        return Check("meta-description", "Page", FAIL, "No meta description on the homepage.",
                     "Add <meta name=\"description\"> with a 70-160 character summary written for a human deciding whether to click.")
    n = len(desc)
    if 70 <= n <= 160:
        return Check("meta-description", "Page", PASS, "Meta description is %d characters." % n)
    if n < 70:
        return Check("meta-description", "Page", WARN, "Meta description is only %d characters." % n,
                     "Expand it toward 70-160 characters; a thin description wastes the space search results give you.")
    return Check("meta-description", "Page", WARN, "Meta description is %d characters, past the usual display limit." % n,
                 "Trim it to about 160 characters so the ending is not cut off in search results.")


def _urls_equivalent(a, b):
    def norm(u):
        p = urllib.parse.urlsplit(u)
        return (p.netloc.lower().removeprefix("www."), p.path.rstrip("/") or "/", p.query)
    return norm(a) == norm(b)


def check_canonical(parsed, page_url):
    if not parsed.canonical:
        return Check("canonical", "Page", WARN, "No canonical link on the homepage.",
                     "Add <link rel=\"canonical\" href=\"%s\"> so tracking parameters and alternate URLs consolidate onto one page." % page_url)
    absolute = urllib.parse.urljoin(page_url, parsed.canonical)
    if _urls_equivalent(absolute, page_url):
        return Check("canonical", "Page", PASS, "Canonical is self-referencing: %s" % absolute)
    return Check("canonical", "Page", WARN,
                 "Canonical points elsewhere: %s (this page is %s)" % (absolute, page_url),
                 "Keep this only if that other URL really is the page you want indexed; otherwise make the canonical self-referencing.")


def check_robots_meta(parsed):
    content = parsed.metas.get("robots", "").lower()
    if "noindex" in content:
        return Check("robots-meta", "Page", FAIL,
                     "Homepage carries robots meta %r -- noindex keeps it out of search entirely." % content,
                     "Remove noindex from the homepage unless the site genuinely should not appear in search.")
    if "nofollow" in content:
        return Check("robots-meta", "Page", WARN, "Homepage carries robots meta %r." % content,
                     "Drop nofollow unless you mean it; it stops the homepage passing value to the pages it links to.")
    if content:
        return Check("robots-meta", "Page", PASS, "Robots meta allows indexing: %r" % content)
    return Check("robots-meta", "Page", PASS, "No robots meta, so the homepage is indexable by default.")


def check_viewport(parsed):
    if parsed.metas.get("viewport"):
        return Check("viewport", "Page", PASS, "Viewport meta is present.")
    return Check("viewport", "Page", FAIL, "No viewport meta, so phones will render the page at desktop width.",
                 "Add <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">.")


def check_open_graph(parsed):
    wanted = ["og:title", "og:description", "og:image", "og:url"]
    present = [k for k in wanted if parsed.properties.get(k)]
    missing = [k for k in wanted if k not in present]
    if not missing:
        return Check("open-graph", "Page", PASS, "Open Graph title, description, image and URL are all present.")
    if "og:title" not in present and "og:image" not in present:
        return Check("open-graph", "Page", FAIL, "No usable Open Graph tags (missing %s)." % ", ".join(missing),
                     "Add og:title, og:description, og:image (1200x630) and og:url so shared links show a proper preview.")
    return Check("open-graph", "Page", WARN, "Open Graph is partly set up; missing %s." % ", ".join(missing),
                 "Add the missing tags; og:image in particular decides whether a shared link looks trustworthy.")


def check_headings(parsed):
    checks = []
    h1s = [t for level, t in parsed.headings if level == 1 and t]
    if len(h1s) == 1:
        checks.append(Check("h1", "Headings", PASS, "Exactly one H1: %r" % h1s[0][:80]))
    elif not h1s:
        checks.append(Check("h1", "Headings", FAIL, "No H1 on the homepage.",
                            "Give the page one H1 that states its main topic in the words a visitor would search for."))
    else:
        checks.append(Check("h1", "Headings", WARN, "%d H1 headings compete on one page." % len(h1s),
                            "Keep the strongest H1 and demote the rest to H2 so the page has one clear topic."))

    if len(parsed.headings) < 2:
        checks.append(Check("heading-order", "Headings", SKIPPED,
                            "Only %d heading(s), so there is no heading flow to judge." % len(parsed.headings)))
    else:
        skips = []
        previous = parsed.headings[0][0]
        for level, text in parsed.headings[1:]:
            if level > previous + 1:
                skips.append("H%d jumps to H%d at %r" % (previous, level, text[:40]))
            previous = level
        if skips:
            checks.append(Check("heading-order", "Headings", WARN,
                                "Heading levels skip: %s." % "; ".join(skips[:3]),
                                "Nest headings one level at a time (H2 under H1, H3 under H2) so the outline reads in order."))
        else:
            checks.append(Check("heading-order", "Headings", PASS,
                                "%d headings nest without skipping a level." % len(parsed.headings)))

    empty = [level for level, text in parsed.headings if not text]
    if empty:
        checks.append(Check("empty-headings", "Headings", WARN,
                            "%d empty heading(s) (%s)." % (len(empty), ", ".join("H%d" % e for e in empty[:5])),
                            "Remove empty headings or give them real text; they break the outline screen readers rely on."))
    elif parsed.headings:
        checks.append(Check("empty-headings", "Headings", PASS, "No empty headings."))
    else:
        checks.append(Check("empty-headings", "Headings", SKIPPED, "No headings at all, so nothing to check here."))
    return checks


def check_images(parsed):
    images = parsed.images
    if not images:
        return [Check("image-alt", "Images", SKIPPED, "No <img> elements on the homepage."),
                Check("image-lazy", "Images", SKIPPED, "No <img> elements on the homepage.")]
    missing = [i for i in images if i["alt"] is None]
    empty = [i for i in images if i["alt"] == ""]
    described = len(images) - len(missing) - len(empty)
    if missing:
        status = FAIL if len(missing) > len(images) / 2 else WARN
        alt_check = Check("image-alt", "Images", status,
                          "%d of %d images have no alt attribute (%d described, %d marked decorative)."
                          % (len(missing), len(images), described, len(empty)),
                          "Describe informative images in alt text; use alt=\"\" only for purely decorative ones.")
    else:
        alt_check = Check("image-alt", "Images", PASS,
                          "All %d images carry alt (%d described, %d decorative)."
                          % (len(images), described, len(empty)))

    lazy = [i for i in images if i["loading"] == "lazy"]
    if len(images) <= 3:
        lazy_check = Check("image-lazy", "Images", SKIPPED,
                           "Only %d image(s); lazy loading would not change much here." % len(images))
    elif lazy:
        lazy_check = Check("image-lazy", "Images", PASS,
                           "%d of %d images use loading=\"lazy\"." % (len(lazy), len(images)))
    else:
        lazy_check = Check("image-lazy", "Images", WARN,
                           "None of the %d images use loading=\"lazy\"." % len(images),
                           "Add loading=\"lazy\" to images below the first screen, and leave the hero image eager.")
    return [alt_check, lazy_check]


def _schema_types(node, out):
    if isinstance(node, dict):
        t = node.get("@type")
        if isinstance(t, str):
            out.append(t)
        elif isinstance(t, list):
            out.extend(x for x in t if isinstance(x, str))
        for value in node.values():
            _schema_types(value, out)
    elif isinstance(node, list):
        for item in node:
            _schema_types(item, out)


def check_schema(parsed):
    if not parsed.jsonld:
        return Check("schema", "Structured data", WARN, "No JSON-LD structured data on the homepage.",
                     "Add JSON-LD for what the site is (Organization or WebSite at minimum) so search engines do not have to guess.")
    types, invalid = [], 0
    for block in parsed.jsonld:
        try:
            _schema_types(json.loads(block), types)
        except (ValueError, TypeError):
            invalid += 1
    unique = sorted(set(types))
    if invalid:
        return Check("schema", "Structured data", FAIL,
                     "%d of %d JSON-LD blocks do not parse as JSON%s."
                     % (invalid, len(parsed.jsonld),
                        ("; valid types found: " + ", ".join(unique)) if unique else ""),
                     "Fix the JSON syntax -- a block that does not parse is ignored completely, however good its content is.")
    if not unique:
        return Check("schema", "Structured data", WARN,
                     "%d JSON-LD block(s) parse, but none declares an @type." % len(parsed.jsonld),
                     "Give each block an @type (Organization, WebSite, Product...) or it describes nothing.")
    return Check("schema", "Structured data", PASS,
                 "%d JSON-LD block(s) parse cleanly; types: %s." % (len(parsed.jsonld), ", ".join(unique)))


def check_anchor_text(parsed):
    if not parsed.links:
        return Check("anchor-text", "Links", SKIPPED, "No links on the homepage to judge.")
    vague = [l for l in parsed.links if l["text"].strip().lower().rstrip(".!") in VAGUE_ANCHORS]
    if vague:
        examples = sorted({l["text"].strip().lower() for l in vague})[:4]
        return Check("anchor-text", "Links", WARN,
                     "%d link(s) use vague anchor text (%s)." % (len(vague), ", ".join(repr(e) for e in examples)),
                     "Name the destination in the anchor text, e.g. 'see the SEO audit pricing' instead of 'click here'.")
    return Check("anchor-text", "Links", PASS, "No vague anchor text among %d links." % len(parsed.links))


def check_duplicates(pages):
    """Duplicate titles/descriptions across the sampled pages."""
    usable = [p for p in pages if p.parsed is not None]
    if len(usable) < 2:
        reason = "Only one page was sampled, so duplicates cannot be judged."
        return [Check("duplicate-titles", "Sampled pages", SKIPPED, reason),
                Check("duplicate-descriptions", "Sampled pages", SKIPPED, reason)]
    checks = []
    for check_id, label, getter, fix in (
        ("duplicate-titles", "title", lambda p: p.parsed.title.strip(),
         "Write a distinct title per page; duplicates make search engines pick one page and ignore the rest."),
        ("duplicate-descriptions", "meta description",
         lambda p: p.parsed.metas.get("description", "").strip(),
         "Write a distinct meta description per page so each result can argue for its own click."),
    ):
        by_value = {}
        for page in usable:
            value = getter(page)
            if value:
                by_value.setdefault(value.lower(), []).append(page.final_url)
        dupes = {v: u for v, u in by_value.items() if len(u) > 1}
        if dupes:
            first = next(iter(dupes.values()))
            checks.append(Check(check_id, "Sampled pages", WARN,
                                "%d duplicated %s(s) across %d sampled pages, e.g. %s"
                                % (len(dupes), label, len(usable), " and ".join(first[:2])), fix))
        else:
            checks.append(Check(check_id, "Sampled pages", PASS,
                                "No duplicate %ss across the %d sampled pages." % (label, len(usable))))
    return checks


def check_sampled_pages(pages, sitemap_urls=()):
    """Site-level problems across the sampled pages.

    `sitemap_urls` is what the sitemap lists, so a noindex page can be
    caught sitting in it. With fewer than two pages these checks are
    skipped rather than dressed up as site-level evidence.
    """
    usable = [p for p in pages if p.parsed is not None]
    if len(usable) < 2:
        reason = "Only one page could be sampled, so site-level checks could not run."
        return [Check(cid, "Sampled pages", SKIPPED, reason) for cid in
                ("pages-missing-titles", "pages-missing-canonicals",
                 "pages-missing-h1s", "noindex-in-sitemap")]
    n = len(usable)
    checks = []

    def survey(check_id, affected, good, bad, fix, status=WARN):
        if affected:
            shown = "; ".join(affected[:3])
            more = " and %d more" % (len(affected) - 3) if len(affected) > 3 else ""
            checks.append(Check(check_id, "Sampled pages", status,
                                bad % (len(affected), n) + " " + shown + more + ".",
                                fix, {"pages": affected}))
        else:
            checks.append(Check(check_id, "Sampled pages", PASS, good % n))

    survey("pages-missing-titles",
           [p.final_url for p in usable
            if not p.parsed.title.strip() or not p.parsed.metas.get("description", "").strip()],
           "All %d sampled pages have a title and a meta description.",
           "%d of %d sampled pages are missing a title or a meta description:",
           "Give every page its own title and description; templates that only fill these in for the homepage are the usual cause.")
    survey("pages-missing-canonicals",
           [p.final_url for p in usable if not p.parsed.canonical],
           "All %d sampled pages declare a canonical.",
           "%d of %d sampled pages have no canonical:",
           "Add a self-referencing canonical to each page template, using that page's own absolute URL.")
    survey("pages-missing-h1s",
           [p.final_url for p in usable
            if not [t for level, t in p.parsed.headings if level == 1 and t]],
           "All %d sampled pages have an H1.",
           "%d of %d sampled pages have no H1:",
           "Give each page one H1 stating its topic; a logo or a styled div does not count as one.")

    listed = {u.rstrip("/") for u in sitemap_urls}
    if not listed:
        checks.append(Check("noindex-in-sitemap", "Sampled pages", SKIPPED,
                            "No sitemap URLs to compare against, so this could not run."))
    else:
        offenders = [p.final_url for p in usable
                     if "noindex" in p.parsed.metas.get("robots", "").lower()
                     and (p.final_url.rstrip("/") in listed or p.url.rstrip("/") in listed)]
        if offenders:
            checks.append(Check("noindex-in-sitemap", "Sampled pages", FAIL,
                                "%d sampled page(s) sit in the sitemap while telling search engines noindex: %s."
                                % (len(offenders), "; ".join(offenders[:3])),
                                "Decide which instruction you mean: drop the noindex, or take the page out of the sitemap. Sending both wastes crawl budget and usually means a template mistake.",
                                {"pages": offenders}))
        else:
            checks.append(Check("noindex-in-sitemap", "Sampled pages", PASS,
                                "None of the %d sampled pages is noindex while listed in the sitemap." % n))
    return checks


# --------------------------------------------------------------------------
# Score, grade and priority fixes
# --------------------------------------------------------------------------

def score_checks(checks):
    """Weighted score out of 100. Skipped checks are excluded entirely.

    A pass earns the check's full weight, a warning half of it, a
    failure nothing. Returns (score or None, grade).
    """
    earned = possible = 0.0
    for check in checks:
        if check.status == SKIPPED:
            continue
        weight = WEIGHTS.get(check.id, 1)
        possible += weight
        if check.status == PASS:
            earned += weight
        elif check.status == WARN:
            earned += weight / 2.0
    if not possible:
        return None, "?"
    score = int(round(100 * earned / possible))
    return score, grade_for(score)


def grade_for(score):
    for floor, letter in ((90, "A"), (80, "B"), (70, "C"), (60, "D")):
        if score >= floor:
            return letter
    return "F"


def site_name(parsed, url):
    """The site's real name, from its own markup, falling back to the domain."""
    if parsed is not None:
        if parsed.properties.get("og:site_name"):
            return parsed.properties["og:site_name"].strip()
        for block in parsed.jsonld:
            try:
                data = json.loads(block)
            except (ValueError, TypeError):
                continue
            nodes = data.get("@graph", [data]) if isinstance(data, dict) else data
            for node in nodes if isinstance(nodes, list) else []:
                if isinstance(node, dict) and node.get("@type") in ("Organization", "WebSite") and node.get("name"):
                    return str(node["name"]).strip()
        if parsed.title:
            for sep in (" | ", " - ", " — ", " – "):
                if sep in parsed.title:
                    tail = parsed.title.rsplit(sep, 1)[-1].strip()
                    if 1 < len(tail) <= 40:
                        return tail
    return urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")


def _snippet_for(check, ctx):
    """Ready-to-paste code for a finding, or '' when code is not the answer.

    Real values from the site wherever we have them; anything we cannot
    know is marked REPLACE-WITH-... rather than invented.
    """
    url, name = ctx["final_url"], ctx["site_name"]
    base = origin(url)
    if check.id == "canonical":
        return '<link rel="canonical" href="%s">' % url
    if check.id == "pages-missing-canonicals":
        first = (check.details.get("pages") or [url])[0]
        return ('<!-- one per page, with that page\'s own URL; this one is for %s -->\n'
                '<link rel="canonical" href="%s">' % (first, first))
    if check.id == "meta-description":
        if ctx["description"]:
            return ('<!-- your current description, %d characters; edit it toward 70-160 -->\n'
                    '<meta name="description" content="%s">'
                    % (len(ctx["description"]), html_escape(ctx["description"], quote=True)))
        subject = ctx["h1"] or ctx["title"] or name
        return ('<meta name="description" content="%s: '
                'REPLACE-WITH-WHAT-VISITORS-GET-HERE, in 70-160 characters.">'
                % html_escape(subject.rstrip("."), quote=True))
    if check.id == "title":
        if ctx["title"]:
            return ('<!-- your current title, %d characters; edit it toward 15-65 -->\n'
                    '<title>%s</title>' % (len(ctx["title"]), html_escape(ctx["title"])))
        subject = ctx["h1"] or "REPLACE-WITH-WHAT-THIS-PAGE-OFFERS"
        return "<title>%s | %s</title>" % (html_escape(subject), html_escape(name))
    if check.id == "viewport":
        return '<meta name="viewport" content="width=device-width, initial-scale=1">'
    if check.id in ("robots-meta", "noindex-in-sitemap"):
        return '<meta name="robots" content="index, follow">'
    if check.id in ("robots-txt", "robots-sitemap", "robots-blocking"):
        return "User-agent: *\nAllow: /\n\nSitemap: %s" % ctx["sitemap_url"]
    if check.id == "sitemap":
        return ('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                '  <url><loc>%s</loc></url>\n'
                '  <!-- add one <url> per page you want indexed -->\n'
                '</urlset>' % url)
    if check.id == "schema":
        data = {"@context": "https://schema.org", "@graph": [
            {"@type": "Organization", "@id": base + "/#organization",
             "name": name, "url": base + "/"},
            {"@type": "WebSite", "@id": base + "/#website", "name": name,
             "url": base + "/",
             "publisher": {"@id": base + "/#organization"}}]}
        return ('<script type="application/ld+json">\n%s\n</script>'
                % json.dumps(data, indent=2))
    if check.id == "open-graph":
        image = ctx["og_image"] or (base + "/REPLACE-WITH-1200x630-IMAGE.png")
        description = ctx["description"] or "REPLACE-WITH-A-ONE-LINE-SUMMARY"
        title = ctx["title"] or name
        return "\n".join([
            '<meta property="og:title" content="%s">' % html_escape(title, quote=True),
            '<meta property="og:description" content="%s">' % html_escape(description, quote=True),
            '<meta property="og:image" content="%s">' % image,
            '<meta property="og:url" content="%s">' % url,
            '<meta property="og:site_name" content="%s">' % html_escape(name, quote=True),
            '<meta name="twitter:card" content="summary_large_image">'])
    if check.id in ("h1", "pages-missing-h1s"):
        subject = ctx["title"] or "REPLACE-WITH-THE-PAGE-TOPIC"
        return "<h1>%s</h1>" % html_escape(subject)
    if check.id == "image-lazy":
        return '<img src="REPLACE-WITH-IMAGE" alt="REPLACE-WITH-DESCRIPTION" loading="lazy">'
    return ""


def priority_fixes(checks, ctx, limit=3):
    """The findings worth doing first: failures before warnings, heavy first."""
    findings = [(i, c) for i, c in enumerate(checks) if c.status in (FAIL, WARN)]
    findings.sort(key=lambda pair: (0 if pair[1].status == FAIL else 1,
                                    -WEIGHTS.get(pair[1].id, 1), pair[0]))
    out = []
    for rank, (_, check) in enumerate(findings[:limit], 1):
        out.append({"rank": rank, "check_id": check.id, "status": check.status,
                    "problem": check.message, "fix": check.fix,
                    "snippet": _snippet_for(check, ctx)})
    return out


# --------------------------------------------------------------------------
# The audit itself
# --------------------------------------------------------------------------

def audit(url, timeout=10.0, max_pages=10, max_links=20, pause=REQUEST_PAUSE, pages=None):
    """Audit one site. Returns a dict ready for text or JSON rendering."""
    url = normalize_url(url)
    if pages is not None:  # older name for the same cap
        max_pages = pages
    max_pages = max(1, min(max_pages, MAX_PAGES))
    max_links = max(0, min(max_links, MAX_LINK_SAMPLE))
    checks = []
    requests_made = [0]

    def counted(fn, *args, **kwargs):
        if requests_made[0]:
            time.sleep(pause)
        requests_made[0] += 1
        return fn(*args, **kwargs)

    status, final_url, body, elapsed = counted(fetch, url, timeout)
    home = Page(url=url, final_url=final_url, status=status, elapsed=elapsed, html=body)
    if status >= 400:
        checks.append(Check("homepage-status", "Site", FAIL,
                            "Homepage answered HTTP %d." % status,
                            "Fix the homepage response first; nothing else on this page can rank until it returns 200."))
        return _result(url, home, checks, [], requests_made[0])
    home.parsed = parse_html(body)
    parsed = home.parsed

    checks.append(Check("homepage-status", "Site", PASS,
                        "Homepage answered HTTP %d%s." % (status,
                        "" if final_url == url else " after redirecting to %s" % final_url)))
    if elapsed <= 2.0:
        checks.append(Check("response-time", "Site", PASS,
                            "Homepage HTML arrived in %.2fs (one reading, from this machine)." % elapsed))
    else:
        checks.append(Check("response-time", "Site", WARN,
                            "Homepage HTML took %.2fs (one reading, from this machine)." % elapsed,
                            "Check server response time and caching; slow HTML delays everything the browser does next."))

    # HTTPS redirect: ask the plain-http address once, without following it.
    p = urllib.parse.urlsplit(final_url)
    if p.scheme == "https":
        try:
            code, location = counted(fetch_no_redirect, "http://%s/" % p.netloc, timeout)
            if code in (301, 302, 307, 308) and location.lower().startswith("https://"):
                kind = "permanent" if code in (301, 308) else "temporary"
                checks.append(Check("https-redirect", "Site",
                                    PASS if kind == "permanent" else WARN,
                                    "http:// redirects to https:// with a %d (%s)." % (code, kind),
                                    "" if kind == "permanent" else
                                    "Use a 301 so the https address is treated as the lasting one."))
            elif code >= 400:
                checks.append(Check("https-redirect", "Site", WARN,
                                    "http:// answered %d instead of redirecting to https://." % code,
                                    "Redirect the http address to https with a 301 so old links still land somewhere."))
            else:
                checks.append(Check("https-redirect", "Site", FAIL,
                                    "http:// served the site directly (HTTP %d) with no redirect to https." % code,
                                    "Add a 301 from http to https; two live copies split signals and leave visitors unencrypted."))
        except (OSError, urllib.error.URLError, http.client.HTTPException) as exc:
            checks.append(Check("https-redirect", "Site", SKIPPED,
                                "Could not reach the http:// address to test the redirect (%s)." % _short(exc)))
    else:
        checks.append(Check("https-redirect", "Site", FAIL,
                            "The site itself is served over http, not https.",
                            "Install a certificate and 301 every http URL to its https equivalent."))

    checks += [check_title(parsed), check_meta_description(parsed),
               check_canonical(parsed, final_url), check_robots_meta(parsed),
               check_viewport(parsed), check_open_graph(parsed)]
    checks += check_headings(parsed)
    checks += check_images(parsed)
    checks.append(check_schema(parsed))

    # robots.txt
    robots = None
    try:
        code, _, text, _ = counted(fetch, origin(final_url) + "/robots.txt", timeout)
        if code == 200 and text.strip():
            robots = parse_robots(text)
            checks.append(Check("robots-txt", "Crawling", PASS,
                                "robots.txt is reachable (%d Disallow rule(s))." % robots["disallows"]))
            if robots["blocks_everything"]:
                checks.append(Check("robots-blocking", "Crawling", FAIL,
                                    "robots.txt tells every crawler 'Disallow: /' -- the whole site is blocked.",
                                    "Remove the blanket Disallow and block only the paths that should stay private."))
            else:
                checks.append(Check("robots-blocking", "Crawling", PASS,
                                    "robots.txt does not block the whole site."))
            if robots["sitemaps"]:
                checks.append(Check("robots-sitemap", "Crawling", PASS,
                                    "robots.txt names a sitemap: %s" % robots["sitemaps"][0]))
            else:
                checks.append(Check("robots-sitemap", "Crawling", WARN,
                                    "robots.txt does not name a sitemap.",
                                    "Add 'Sitemap: %s/sitemap.xml' so crawlers find it without being told elsewhere." % origin(final_url)))
        else:
            checks.append(Check("robots-txt", "Crawling", WARN,
                                "robots.txt answered HTTP %d%s." % (code, " with an empty body" if code == 200 else ""),
                                "Publish a robots.txt that allows crawling and names your sitemap."))
            checks.append(Check("robots-blocking", "Crawling", SKIPPED, "No robots.txt to read."))
            checks.append(Check("robots-sitemap", "Crawling", SKIPPED, "No robots.txt to read."))
    except (OSError, urllib.error.URLError, http.client.HTTPException) as exc:
        checks.append(Check("robots-txt", "Crawling", SKIPPED,
                            "robots.txt could not be fetched (%s)." % _short(exc)))
        checks.append(Check("robots-blocking", "Crawling", SKIPPED, "No robots.txt to read."))
        checks.append(Check("robots-sitemap", "Crawling", SKIPPED, "No robots.txt to read."))

    # Sitemap: the one robots.txt names, else the conventional path.
    sitemap_url = (robots["sitemaps"][0] if robots and robots["sitemaps"]
                   else origin(final_url) + "/sitemap.xml")
    sitemap_urls = []
    try:
        code, _, text, _ = counted(fetch, sitemap_url, timeout)
        if code != 200:
            checks.append(Check("sitemap", "Crawling", FAIL,
                                "Sitemap at %s answered HTTP %d." % (sitemap_url, code),
                                "Publish a sitemap.xml listing the pages you want indexed, and name it in robots.txt."))
        else:
            try:
                kind, found = parse_sitemap(text)
                if kind == "index":
                    checks.append(Check("sitemap", "Crawling", PASS,
                                        "Sitemap index parses and lists %d sitemap(s); reading the first one for the sample." % len(found)))
                    if found:
                        code2, _, text2, _ = counted(fetch, found[0], timeout)
                        if code2 == 200:
                            _, sitemap_urls = parse_sitemap(text2)
                            checks.append(Check("sitemap-urls", "Crawling",
                                                PASS if sitemap_urls else WARN,
                                                "First child sitemap lists %d URL(s)." % len(sitemap_urls),
                                                "" if sitemap_urls else "An empty sitemap helps nobody; list the pages you want indexed."))
                        else:
                            checks.append(Check("sitemap-urls", "Crawling", FAIL,
                                                "First child sitemap answered HTTP %d." % code2,
                                                "Fix or remove sitemaps the index points at but the server cannot serve."))
                else:
                    sitemap_urls = found
                    checks.append(Check("sitemap", "Crawling",
                                        PASS if found else WARN,
                                        "Sitemap parses and lists %d URL(s)." % len(found),
                                        "" if found else "An empty sitemap helps nobody; list the pages you want indexed."))
            except ValueError as exc:
                checks.append(Check("sitemap", "Crawling", FAIL,
                                    "Sitemap at %s is not usable: %s" % (sitemap_url, exc),
                                    "Serve real sitemap XML there; an HTML error page with a 200 status is a common cause."))
    except (OSError, urllib.error.URLError, http.client.HTTPException) as exc:
        checks.append(Check("sitemap", "Crawling", SKIPPED,
                            "Sitemap could not be fetched (%s)." % _short(exc)))

    # --- The page sample -------------------------------------------------
    # Prefer the sitemap: it is what the site itself advertises, and it
    # reaches pages the homepage never links to. Internal links are the
    # fallback, and the report always says which source was used.
    homepage_internals = internal_urls(parsed, final_url)
    sitemap_others = [u for u in sitemap_urls
                      if same_site(u, final_url) and not _urls_equivalent(u, final_url)]
    if sitemap_others:
        sample_source = "sitemap"
        targets = _even_sample(sitemap_others, max_pages - 1) if max_pages > 1 else []
    elif homepage_internals:
        sample_source = "internal links"
        others = [u for u in homepage_internals if not _urls_equivalent(u, final_url)]
        targets = _even_sample(others, max_pages - 1) if max_pages > 1 else []
    else:
        sample_source = "homepage only"
        targets = []

    sampled = [home]
    attempted, unreachable = [], []
    for target in targets:
        attempted.append(target)
        try:
            code, landed, text, took = counted(fetch, target, timeout)
        except (OSError, urllib.error.URLError, http.client.HTTPException):
            unreachable.append("%s (no answer)" % target)
            continue
        if code >= 400:
            unreachable.append("%s (%d)" % (target, code))
            continue
        page = Page(url=target, final_url=landed, status=code, elapsed=took, html=text)
        page.parsed = parse_html(text)
        sampled.append(page)

    sitemap_checked = len(attempted) if sample_source == "sitemap" else 0
    if sample_source == "sitemap" and attempted:
        if unreachable:
            checks.append(Check("sitemap-sample", "Crawling", FAIL,
                                "%d of the %d sitemap URLs sampled did not resolve: %s"
                                % (len(unreachable), len(attempted), "; ".join(unreachable[:3])),
                                "Remove dead URLs from the sitemap; it should only advertise pages that return 200.",
                                {"pages": unreachable}))
        else:
            checks.append(Check("sitemap-sample", "Crawling", PASS,
                                "All %d sitemap URLs sampled resolve (of %d listed, homepage checked separately)."
                                % (len(attempted), len(sitemap_urls))))
    elif sitemap_urls:
        checks.append(Check("sitemap-sample", "Crawling", SKIPPED,
                            "The sitemap lists no page beyond the homepage to sample."
                            if not sitemap_others else "Page sampling was capped at one page."))
    else:
        checks.append(Check("sitemap-sample", "Crawling", SKIPPED,
                            "No sitemap URLs available to sample."))

    # --- Internal links, gathered across every sampled page -------------
    if not homepage_internals:
        checks.append(Check("internal-links", "Links", FAIL,
                            "The homepage links to no other page on the site.",
                            "Link the homepage to your main pages; orphaned pages are hard for visitors and crawlers to find."))
    elif len(homepage_internals) < 3:
        checks.append(Check("internal-links", "Links", WARN,
                            "Only %d unique internal link(s) on the homepage." % len(homepage_internals),
                            "Link to the main sections from the homepage so value flows into the site."))
    else:
        checks.append(Check("internal-links", "Links", PASS,
                            "%d unique internal links on the homepage." % len(homepage_internals)))
    checks.append(check_anchor_text(parsed))

    known = {u.rstrip("/") for u in attempted} | {p.final_url.rstrip("/") for p in sampled}
    found_links, seen_links = [], set()
    for page in sampled:
        for link in internal_urls(page.parsed, page.final_url):
            key = link.rstrip("/")
            if key not in seen_links and not _urls_equivalent(link, final_url):
                seen_links.add(key)
                found_links.append(link)
    # Pages we already fetched are already answered for; spend the link
    # budget on URLs nothing has checked yet.
    candidates = [u for u in found_links if u.rstrip("/") not in known]
    links_checked = 0
    if candidates and max_links:
        sample = _even_sample(candidates, max_links)
        links_checked = len(sample)
        broken = []
        for target in sample:
            try:
                code = counted(fetch_status, target, timeout)
            except (OSError, urllib.error.URLError, http.client.HTTPException):
                code = None
            if code is None or code >= 400:
                broken.append("%s (%s)" % (target, code or "no answer"))
        if broken:
            checks.append(Check("broken-links", "Links", FAIL,
                                "%d of the %d internal links checked are broken: %s"
                                % (len(broken), len(sample), "; ".join(broken[:3])),
                                "Fix or remove these links, then check the rest of the site the same way.",
                                {"pages": broken}))
        else:
            checks.append(Check("broken-links", "Links", PASS,
                                "None of the %d internal links checked are broken (%d unique internal links found across %d sampled pages; this is a sample, not a full crawl)."
                                % (len(sample), len(found_links), len(sampled))))
    else:
        checks.append(Check("broken-links", "Links", SKIPPED,
                            "Every internal link found was already fetched as a sampled page."
                            if found_links and not candidates else
                            "No internal links to check." if not candidates else "Link checking was switched off."))

    checks += check_duplicates(sampled)
    checks += check_sampled_pages(sampled, sitemap_urls)

    context = {
        "final_url": final_url,
        "site_name": site_name(parsed, final_url),
        "title": parsed.title.strip(),
        "description": parsed.metas.get("description", "").strip(),
        "h1": next((t for level, t in parsed.headings if level == 1 and t), ""),
        "og_image": parsed.properties.get("og:image", ""),
        "sitemap_url": sitemap_url,
    }
    sample_info = {
        "source": sample_source,
        "pages_checked": len(sampled),
        "pages_attempted": len(attempted) + 1,
        "sitemap_urls_listed": len(sitemap_urls),
        "sitemap_urls_checked": sitemap_checked,
        "internal_links_found": len(found_links),
        "internal_links_checked": links_checked,
    }
    return _result(url, home, checks, [p.final_url for p in sampled],
                   requests_made[0], context=context, sample=sample_info)


def _even_sample(items, n):
    """Spread the sample across the list instead of taking the first n."""
    if len(items) <= n:
        return list(items)
    step = len(items) / float(n)
    return [items[int(i * step)] for i in range(n)]


def _short(exc):
    reason = getattr(exc, "reason", exc)
    return str(reason)[:80]


def _result(url, home, checks, sampled_urls, requests_made, context=None, sample=None):
    summary = {PASS: 0, WARN: 0, FAIL: 0, SKIPPED: 0}
    for check in checks:
        summary[check.status] += 1
    score, grade = score_checks(checks)
    ctx = context or {"final_url": home.final_url,
                      "site_name": site_name(home.parsed, home.final_url),
                      "title": "", "description": "", "h1": "", "og_image": "",
                      "sitemap_url": origin(home.final_url) + "/sitemap.xml"}
    return {
        "tool": "ars-seo-audit",
        "version": __version__,
        "url": url,
        "final_url": home.final_url,
        "site_name": ctx["site_name"],
        "score": score,
        "grade": grade,
        "severity": {
            "critical_failures": sum(1 for c in checks
                                     if c.status == FAIL and WEIGHTS.get(c.id, 1) == 3),
            "failures": summary[FAIL],
            "warnings": summary[WARN],
            "skipped": summary[SKIPPED],
        },
        "sample": sample or {"source": "homepage only", "pages_checked": 1,
                             "pages_attempted": 1, "sitemap_urls_listed": 0,
                             "sitemap_urls_checked": 0, "internal_links_found": 0,
                             "internal_links_checked": 0},
        "sampled_pages": sampled_urls,
        "requests_made": requests_made,
        "summary": summary,
        "priority_fixes": priority_fixes(checks, ctx),
        "checks": [c.to_dict() for c in checks],
        "full_audit": "https://arscodes.store",
    }


# --------------------------------------------------------------------------
# Rendering and CLI
# --------------------------------------------------------------------------

SYMBOLS = {PASS: "PASS", WARN: "WARN", FAIL: "FAIL", SKIPPED: "SKIP"}
COLOURS = {PASS: "\033[32m", WARN: "\033[33m", FAIL: "\033[31m", SKIPPED: "\033[90m"}
RESET = "\033[0m"
BOLD = "\033[1m"


def use_colour(stream=None, forced=None):
    """Colour only on a real terminal, and never when NO_COLOR is set."""
    if forced is not None:
        return forced
    if os.environ.get("NO_COLOR"):
        return False
    stream = stream or sys.stdout
    return bool(getattr(stream, "isatty", lambda: False)())


def render(result, colour=False):
    def paint(text, code):
        return "%s%s%s" % (code, text, RESET) if colour else text

    lines = []
    lines.append(paint("ARS SEO Audit  %s" % result["final_url"], BOLD))
    s, sev, sample = result["summary"], result["severity"], result["sample"]
    if result["score"] is None:
        lines.append("Score: not available (no check could run)")
    else:
        lines.append(paint("Score: %d/100  Grade %s" % (result["score"], result["grade"]), BOLD)
                     + "   %d failed (%d critical), %d warnings, %d passed, %d skipped"
                     % (sev["failures"], sev["critical_failures"], sev["warnings"],
                        s[PASS], sev["skipped"]))
    lines.append("Checked %d page(s) sampled from %s and %d of %d internal links found, "
                 "in %d request(s). A stated sample, not a full crawl."
                 % (sample["pages_checked"], sample["source"],
                    sample["internal_links_checked"], sample["internal_links_found"],
                    result["requests_made"]))

    if result["priority_fixes"]:
        lines.append("")
        lines.append(paint("Fix these first", BOLD))
        for item in result["priority_fixes"]:
            label = paint("%-4s" % SYMBOLS[item["status"]], COLOURS[item["status"]])
            lines.append("  %d. %s  %s" % (item["rank"], label, item["problem"]))
            lines.append("     %s" % item["fix"])
            for snippet_line in item["snippet"].splitlines():
                lines.append("       %s" % snippet_line)
    elif result["score"] is not None:
        lines.append("")
        lines.append("Nothing to fix in the checks that ran. The sampled pages came back clean.")

    lines.append("")
    category = None
    for check in result["checks"]:
        if check["category"] != category:
            category = check["category"]
            lines.append(paint(category, BOLD))
        label = paint("%-4s" % SYMBOLS[check["status"]], COLOURS[check["status"]])
        lines.append("  %s  %s" % (label, check["message"]))
        if check["fix"]:
            lines.append("        Fix: %s" % check["fix"])
    lines.append("")
    lines.append("%d passed, %d warnings, %d failed, %d skipped (skipped means the check "
                 "could not run; it never counts toward the score)."
                 % (s[PASS], s[WARN], s[FAIL], s[SKIPPED]))
    lines.append("This free audit samples a site. The full ARS Codes dashboard crawls deeper, "
                 "connects Search Console, keeps history and applies fixes for you: "
                 "https://arscodes.store")
    return "\n".join(lines)


_GRADE_COLOURS = {"A": "#15803d", "B": "#65a30d", "C": "#d97706",
                  "D": "#ea580c", "F": "#dc2626", "?": "#64748b"}
_STATUS_COLOURS = {PASS: "#15803d", WARN: "#b45309", FAIL: "#dc2626", SKIPPED: "#64748b"}


def render_html(result):
    """One self-contained HTML file. No scripts, no external assets."""
    esc = html_escape
    score, grade = result["score"], result["grade"]
    colour = _GRADE_COLOURS.get(grade, "#64748b")
    circumference = 2 * 3.14159265 * 52
    filled = circumference * (score or 0) / 100.0
    s, sev, sample = result["summary"], result["severity"], result["sample"]

    priorities = ""
    for item in result["priority_fixes"]:
        snippet = ("<pre>%s</pre>" % esc(item["snippet"])) if item["snippet"] else ""
        priorities += (
            '<article class="fix"><div class="fix-head"><span class="rank">%d</span>'
            '<span class="pill" style="background:%s">%s</span>'
            '<code>%s</code></div><p class="problem">%s</p><p>%s</p>%s</article>'
            % (item["rank"], _STATUS_COLOURS[item["status"]], SYMBOLS[item["status"]],
               esc(item["check_id"]), esc(item["problem"]), esc(item["fix"]), snippet))
    if not priorities:
        priorities = '<p class="empty">Nothing to fix in the checks that ran.</p>'

    rows, category = "", None
    for check in result["checks"]:
        if check["category"] != category:
            category = check["category"]
            rows += '<tr class="cat"><td colspan="3">%s</td></tr>' % esc(category)
        fix = '<div class="how">Fix: %s</div>' % esc(check["fix"]) if check["fix"] else ""
        rows += ('<tr><td><span class="pill" style="background:%s">%s</span></td>'
                 '<td><code>%s</code></td><td>%s%s</td></tr>'
                 % (_STATUS_COLOURS[check["status"]], SYMBOLS[check["status"]],
                    esc(check["id"]), esc(check["message"]), fix))

    pages = "".join('<li><a href="%s">%s</a></li>' % (esc(u, quote=True), esc(u))
                    for u in result["sampled_pages"]) or "<li>Homepage only</li>"
    score_text = "–" if score is None else str(score)

    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SEO audit: {site} — {score}/100 ({grade})</title>
<style>
:root{{--ink:#0f172a;--muted:#64748b;--line:#e2e8f0;--accent:#f97316;--bg:#f8fafc}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--bg);color:var(--ink);
font:16px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}}
.wrap{{max-width:920px;margin:0 auto;padding:32px 20px 56px}}
header{{background:var(--ink);color:#fff;border-radius:16px;padding:28px;
display:flex;gap:28px;align-items:center;flex-wrap:wrap}}
.brand{{font-size:13px;letter-spacing:.14em;text-transform:uppercase;color:var(--accent);font-weight:700}}
h1{{margin:6px 0 4px;font-size:26px;word-break:break-all}} .sub{{color:#cbd5e1;font-size:14px}}
.ring{{position:relative;width:128px;height:128px;flex:0 0 auto}}
.ring svg{{transform:rotate(-90deg)}} .ring .n{{position:absolute;inset:0;display:flex;
flex-direction:column;align-items:center;justify-content:center}}
.ring .n b{{font-size:34px;line-height:1}} .ring .n span{{font-size:13px;color:#cbd5e1}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px;margin:20px 0}}
.card{{background:#fff;border:1px solid var(--line);border-radius:12px;padding:16px}}
.card b{{display:block;font-size:26px}} .card span{{color:var(--muted);font-size:13px}}
h2{{font-size:19px;margin:32px 0 12px}} .fix{{background:#fff;border:1px solid var(--line);
border-left:4px solid var(--accent);border-radius:12px;padding:16px 18px;margin-bottom:12px}}
.fix-head{{display:flex;gap:10px;align-items:center}} .rank{{font-weight:800;font-size:18px}}
.pill{{color:#fff;font-size:11px;font-weight:700;letter-spacing:.06em;padding:3px 8px;border-radius:999px}}
.problem{{font-weight:600;margin:10px 0 4px}} p{{margin:4px 0}}
pre{{background:var(--ink);color:#e2e8f0;padding:14px;border-radius:10px;overflow-x:auto;
font:13px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}}
code{{font:13px ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color:var(--muted)}}
table{{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line);
border-radius:12px;overflow:hidden}} td{{padding:10px 12px;border-top:1px solid var(--line);
vertical-align:top;font-size:14px}} .cat td{{background:var(--bg);font-weight:700;border-top:0}}
.how{{color:var(--muted);margin-top:3px}} ul{{padding-left:18px}} a{{color:#c2410c}}
footer{{margin-top:36px;color:var(--muted);font-size:14px;border-top:1px solid var(--line);padding-top:18px}}
.empty{{color:var(--muted)}} @media print{{body{{background:#fff}} .wrap{{padding:0}}}}
</style></head><body><div class="wrap">
<header><div class="ring"><svg width="128" height="128" viewBox="0 0 128 128">
<circle cx="64" cy="64" r="52" fill="none" stroke="#1e293b" stroke-width="12"/>
<circle cx="64" cy="64" r="52" fill="none" stroke="{colour}" stroke-width="12"
 stroke-linecap="round" stroke-dasharray="{filled:.1f} {circ:.1f}"/></svg>
<div class="n"><b>{score}</b><span>grade {grade}</span></div></div>
<div><div class="brand">ARS Codes · free SEO audit</div><h1>{site}</h1>
<div class="sub">Checked {pages_checked} page(s) sampled from {source}, and {links_checked}
of {links_found} internal links found, in {requests} requests. This is a stated sample,
not a full crawl, and skipped checks never count toward the score.</div></div></header>
<section class="cards">
<div class="card"><b>{fail}</b><span>failed ({critical} critical)</span></div>
<div class="card"><b>{warn}</b><span>warnings</span></div>
<div class="card"><b>{passed}</b><span>passed</span></div>
<div class="card"><b>{skipped}</b><span>skipped</span></div>
<div class="card"><b>{sitemap}</b><span>sitemap URLs listed</span></div>
</section>
<h2>Fix these first</h2>{priorities}
<h2>Every check</h2><table>{rows}</table>
<h2>Pages sampled</h2><ul>{pages}</ul>
<footer>Generated by <strong>ars-seo-audit</strong>, the free command-line audit from
ARS Codes. It samples a site and tells you exactly what it checked. The full product at
<a href="https://arscodes.store">arscodes.store</a> crawls deeper, connects Search Console,
keeps history over time, and applies fixes for you with a backup and undo.</footer>
</div></body></html>
""".format(site=esc(result["final_url"]), score=score_text, grade=esc(grade),
           colour=colour, filled=filled, circ=circumference,
           pages_checked=sample["pages_checked"], source=esc(sample["source"]),
           links_checked=sample["internal_links_checked"],
           links_found=sample["internal_links_found"], requests=result["requests_made"],
           fail=s[FAIL], critical=sev["critical_failures"], warn=s[WARN],
           passed=s[PASS], skipped=s[SKIPPED], sitemap=sample["sitemap_urls_listed"],
           priorities=priorities, rows=rows, pages=pages)


def render_badge(result):
    """A shields-style SVG score badge, ready for someone's README."""
    label = "ARS SEO"
    value = "no score" if result["score"] is None else "%d/100 %s" % (result["score"], result["grade"])
    colour = _GRADE_COLOURS.get(result["grade"], "#64748b")
    label_w = 6 + 7 * len(label)
    value_w = 10 + 7 * len(value)
    total = label_w + value_w
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="{t}" height="20" role="img" '
        'aria-label="{l}: {v}"><title>{l}: {v}</title>'
        '<linearGradient id="s" x2="0" y2="100%"><stop offset="0" stop-color="#bbb" '
        'stop-opacity=".1"/><stop offset="1" stop-opacity=".1"/></linearGradient>'
        '<clipPath id="r"><rect width="{t}" height="20" rx="3"/></clipPath>'
        '<g clip-path="url(#r)"><rect width="{lw}" height="20" fill="#0f172a"/>'
        '<rect x="{lw}" width="{vw}" height="20" fill="{c}"/>'
        '<rect width="{t}" height="20" fill="url(#s)"/></g>'
        '<g fill="#fff" text-anchor="middle" '
        'font-family="Verdana,Geneva,DejaVu Sans,sans-serif" font-size="11">'
        '<text x="{lx}" y="14">{l}</text><text x="{vx}" y="14">{v}</text></g></svg>\n'
    ).format(t=total, lw=label_w, vw=value_w, c=colour, l=html_escape(label),
             v=html_escape(value), lx=label_w / 2.0, vx=label_w + value_w / 2.0)


def exit_code(summary, fail_on):
    """0 unless the chosen threshold was hit. Skipped never fails a build."""
    if fail_on == "never":
        return 0
    if summary.get(FAIL, 0):
        return 1
    if fail_on == "warn" and summary.get(WARN, 0):
        return 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="ars-seo-audit",
        description="Audit a website's technical SEO from the command line. "
                    "Bounded and polite: the homepage plus a stated sitemap sample.")
    parser.add_argument("url", help="site to audit, e.g. arscodes.store or https://example.com")
    parser.add_argument("--json", action="store_true", help="print JSON instead of text")
    parser.add_argument("--html", metavar="PATH",
                        help="also write a single-file HTML report to PATH")
    parser.add_argument("--badge", metavar="PATH",
                        help="also write an SVG score badge to PATH")
    parser.add_argument("--fail-on", choices=("fail", "warn", "never"), default="fail",
                        help="exit 1 when this severity or worse appears (default: fail)")
    parser.add_argument("--max-pages", "--pages", dest="max_pages", type=int, default=10,
                        help="pages to sample from the sitemap, homepage included "
                             "(1-%d, default 10)" % MAX_PAGES)
    parser.add_argument("--max-links", type=int, default=20,
                        help="internal links to check for breakage (0-%d, default 20)"
                             % MAX_LINK_SAMPLE)
    parser.add_argument("--timeout", type=float, default=10.0,
                        help="per-request timeout in seconds")
    colour = parser.add_mutually_exclusive_group()
    colour.add_argument("--color", "--colour", dest="colour", action="store_true", default=None,
                        help="force colour on")
    colour.add_argument("--no-color", "--no-colour", dest="colour", action="store_false",
                        help="force colour off (it is already off when output is piped)")
    parser.add_argument("--version", action="version", version="ars-seo-audit " + __version__)
    args = parser.parse_args(argv)

    try:
        result = audit(args.url, timeout=args.timeout, max_pages=args.max_pages,
                       max_links=args.max_links)
    except ValueError as exc:
        parser.error(str(exc))
    except (OSError, urllib.error.URLError, http.client.HTTPException) as exc:
        print("ars-seo-audit: could not reach %s (%s)" % (args.url, _short(exc)), file=sys.stderr)
        return 2

    written = []
    for path, content, what in ((args.html, render_html(result), "HTML report"),
                                (args.badge, render_badge(result), "score badge")):
        if path:
            try:
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(content)
                written.append("%s written to %s" % (what, path))
            except OSError as exc:
                print("ars-seo-audit: could not write %s (%s)" % (path, exc), file=sys.stderr)
                return 2

    if args.json:
        print(json.dumps(result, indent=2))
        for line in written:
            print(line, file=sys.stderr)  # keep stdout valid JSON
    else:
        print(render(result, colour=use_colour(forced=args.colour)))
        for line in written:
            print(line)
    return exit_code(result["summary"], args.fail_on)


if __name__ == "__main__":
    sys.exit(main())
