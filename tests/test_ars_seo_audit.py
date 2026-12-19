"""Offline tests. No network: every check is fed markup or text directly."""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import ars_seo_audit as a  # noqa: E402

GOOD = """
<!doctype html><html><head>
<title>Blue Widgets for Small Workshops | Acme</title>
<meta name="description" content="Acme makes blue widgets for small workshops, with same-day dispatch and a five-year guarantee on every part we sell.">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="canonical" href="https://example.com/">
<meta property="og:title" content="Acme">
<meta property="og:description" content="Blue widgets">
<meta property="og:image" content="https://example.com/og.png">
<meta property="og:url" content="https://example.com/">
<script type="application/ld+json">{"@context":"https://schema.org","@type":"Organization","name":"Acme"}</script>
</head><body>
<h1>Blue widgets for small workshops</h1>
<h2>What we make</h2><h3>Standard widgets</h3>
<img src="/a.png" alt="A blue widget on a bench">
<img src="/b.png" alt="" loading="lazy">
<a href="/widgets">Browse the widget catalogue</a>
<a href="https://elsewhere.example/x">A supplier</a>
</body></html>
"""


def parsed(html=GOOD):
    return a.parse_html(html)


# --- parsing ---------------------------------------------------------------

def test_parser_reads_the_basics():
    p = parsed()
    assert p.title.startswith("Blue Widgets")
    assert p.canonical == "https://example.com/"
    assert p.metas["viewport"]
    assert p.properties["og:image"].endswith("og.png")
    assert p.headings[0] == (1, "Blue widgets for small workshops")
    assert len(p.images) == 2 and len(p.jsonld) == 1


def test_parser_survives_broken_markup():
    p = a.parse_html("<html><head><title>Half a page<body><h1>Oops<div><a href='/x'>x")
    assert isinstance(p, a.ParsedPage)  # no crash, whatever it managed to read


def test_missing_alt_and_empty_alt_are_different():
    p = a.parse_html('<img src="/a.png"><img src="/b.png" alt="">')
    assert p.images[0]["alt"] is None
    assert p.images[1]["alt"] == ""


def test_internal_urls_are_unique_and_internal():
    p = a.parse_html(
        '<a href="/a">a</a><a href="/a#top">a again</a><a href="https://other.example/">x</a>'
        '<a href="mailto:hi@example.com">mail</a><a href="/b">b</a>')
    assert a.internal_urls(p, "https://example.com/") == [
        "https://example.com/a", "https://example.com/b"]


def test_www_counts_as_the_same_site():
    assert a.same_site("https://www.example.com/x", "https://example.com/")
    assert not a.same_site("https://example.org/", "https://example.com/")


def test_normalize_url_adds_https_and_rejects_junk():
    assert a.normalize_url("example.com") == "https://example.com/"
    assert a.normalize_url("http://example.com/a#frag") == "http://example.com/a"
    try:
        a.normalize_url("ftp://example.com/")
    except ValueError:
        pass
    else:
        raise AssertionError("ftp should be rejected")


# --- page checks -----------------------------------------------------------

def test_good_page_passes_the_page_checks():
    p = parsed()
    for check in (a.check_title(p), a.check_meta_description(p),
                  a.check_canonical(p, "https://example.com/"),
                  a.check_robots_meta(p), a.check_viewport(p),
                  a.check_open_graph(p), a.check_schema(p)):
        assert check.status == a.PASS, (check.id, check.message)


def test_missing_title_and_description_fail_with_a_fix():
    p = a.parse_html("<html><body><h1>Hi</h1></body></html>")
    for check in (a.check_title(p), a.check_meta_description(p)):
        assert check.status == a.FAIL and check.fix


def test_title_length_is_judged_both_ways():
    assert a.check_title(a.parse_html("<title>Hi</title>")).status == a.WARN
    long_title = "<title>" + "word " * 30 + "</title>"
    assert a.check_title(a.parse_html(long_title)).status == a.WARN


def test_noindex_homepage_is_a_failure():
    p = a.parse_html('<meta name="robots" content="noindex, follow">')
    check = a.check_robots_meta(p)
    assert check.status == a.FAIL and "noindex" in check.fix


def test_canonical_elsewhere_is_called_out():
    p = a.parse_html('<link rel="canonical" href="https://example.com/other">')
    check = a.check_canonical(p, "https://example.com/")
    assert check.status == a.WARN and "elsewhere" in check.message


def test_trailing_slash_canonical_still_counts_as_self():
    p = a.parse_html('<link rel="canonical" href="https://example.com">')
    assert a.check_canonical(p, "https://example.com/").status == a.PASS


def test_partial_open_graph_names_what_is_missing():
    p = a.parse_html('<meta property="og:title" content="T">')
    check = a.check_open_graph(p)
    assert check.status == a.WARN and "og:image" in check.message


def test_heading_skips_and_empties_are_found():
    p = a.parse_html("<h1>One</h1><h3>Skipped h2</h3><h2></h2>")
    checks = {c.id: c for c in a.check_headings(p)}
    assert checks["h1"].status == a.PASS
    assert checks["heading-order"].status == a.WARN
    assert checks["empty-headings"].status == a.WARN


def test_two_h1s_warn_and_none_fails():
    two = {c.id: c for c in a.check_headings(a.parse_html("<h1>A</h1><h1>B</h1>"))}
    none = {c.id: c for c in a.check_headings(a.parse_html("<h2>A</h2>"))}
    assert two["h1"].status == a.WARN
    assert none["h1"].status == a.FAIL


def test_image_alt_coverage_and_lazy_loading():
    html = "".join('<img src="/%d.png">' % i for i in range(5))
    checks = {c.id: c for c in a.check_images(a.parse_html(html))}
    assert checks["image-alt"].status == a.FAIL
    assert checks["image-lazy"].status == a.WARN


def test_no_images_means_skipped_not_passed():
    for check in a.check_images(a.parse_html("<p>text only</p>")):
        assert check.status == a.SKIPPED


def test_invalid_jsonld_fails_and_valid_types_are_listed():
    bad = a.parse_html('<script type="application/ld+json">{"@type": "Product",}</script>')
    assert a.check_schema(bad).status == a.FAIL
    good = a.check_schema(parsed())
    assert good.status == a.PASS and "Organization" in good.message


def test_schema_types_are_found_in_a_graph():
    html = ('<script type="application/ld+json">{"@graph":'
            '[{"@type":"WebSite"},{"@type":["Organization","LocalBusiness"]}]}</script>')
    check = a.check_schema(a.parse_html(html))
    assert check.status == a.PASS
    for name in ("WebSite", "Organization", "LocalBusiness"):
        assert name in check.message


def test_vague_anchor_text_is_flagged():
    p = a.parse_html('<a href="/a">click here</a><a href="/b">Our pricing</a>')
    check = a.check_anchor_text(p)
    assert check.status == a.WARN and "click here" in check.message


# --- robots.txt and sitemaps ----------------------------------------------

def test_robots_blocking_everything():
    r = a.parse_robots("User-agent: *\nDisallow: /\n")
    assert r["blocks_everything"] is True


def test_robots_blocking_one_bot_is_not_blocking_the_site():
    r = a.parse_robots(
        "User-agent: BadBot\nDisallow: /\n\n"
        "User-agent: *\nDisallow: /admin/\n"
        "Sitemap: https://example.com/sitemap.xml\n")
    assert r["blocks_everything"] is False
    assert r["sitemaps"] == ["https://example.com/sitemap.xml"]
    assert r["disallows"] == 2


def test_sitemap_urlset_and_index():
    kind, urls = a.parse_sitemap(
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<url><loc>https://example.com/</loc></url>"
        "<url><loc>https://example.com/a</loc></url></urlset>")
    assert kind == "urlset" and len(urls) == 2
    kind, urls = a.parse_sitemap(
        "<sitemapindex><sitemap><loc>https://example.com/s1.xml</loc></sitemap></sitemapindex>")
    assert kind == "index" and urls == ["https://example.com/s1.xml"]


def test_html_error_page_is_not_a_sitemap():
    for junk in ("<html><body>Not found</body></html>", "not xml at all", ""):
        try:
            a.parse_sitemap(junk)
        except ValueError:
            continue
        raise AssertionError("should have rejected %r" % junk)


# --- sampled pages, sampling, exit codes -----------------------------------

def _page(url, title, description):
    page = a.Page(url=url, final_url=url, status=200, elapsed=0.1, html="")
    page.parsed = a.parse_html(
        "<title>%s</title><meta name='description' content='%s'>" % (title, description))
    return page


def test_duplicate_titles_across_the_sample():
    pages = [_page("https://example.com/", "Same title everywhere", "First description, long enough to be real."),
             _page("https://example.com/a", "Same title everywhere", "Second description, also its own text.")]
    checks = {c.id: c for c in a.check_duplicates(pages)}
    assert checks["duplicate-titles"].status == a.WARN
    assert checks["duplicate-descriptions"].status == a.PASS


def test_one_page_cannot_prove_duplicates_either_way():
    for check in a.check_duplicates([_page("https://example.com/", "T", "D")]):
        assert check.status == a.SKIPPED


def test_sample_spreads_across_the_list():
    items = list(range(100))
    sample = a._even_sample(items, 4)
    assert sample == [0, 25, 50, 75]
    assert a._even_sample([1, 2], 10) == [1, 2]


def test_exit_codes():
    clean = {a.PASS: 5, a.WARN: 0, a.FAIL: 0, a.SKIPPED: 2}
    warned = {a.PASS: 5, a.WARN: 1, a.FAIL: 0, a.SKIPPED: 0}
    failed = {a.PASS: 5, a.WARN: 0, a.FAIL: 1, a.SKIPPED: 0}
    assert a.exit_code(clean, "fail") == 0
    assert a.exit_code(clean, "warn") == 0      # skipped never fails a build
    assert a.exit_code(warned, "fail") == 0
    assert a.exit_code(warned, "warn") == 1
    assert a.exit_code(failed, "fail") == 1
    assert a.exit_code(failed, "never") == 0


def test_colour_turns_itself_off_when_piped():
    class Pipe:
        def isatty(self):
            return False

    class Terminal:
        def isatty(self):
            return True

    assert a.use_colour(stream=Pipe()) is False
    os.environ.pop("NO_COLOR", None)
    assert a.use_colour(stream=Terminal()) is True
    assert a.use_colour(stream=Terminal(), forced=False) is False


def test_render_and_json_agree():
    home = a.Page(url="https://example.com/", final_url="https://example.com/",
                  status=200, elapsed=0.2, html=GOOD)
    checks = [a.check_title(parsed()),
              a.Check("x", "Crawling", a.SKIPPED, "Could not be fetched.")]
    result = a._result("https://example.com/", home, checks, ["https://example.com/"], 2)
    text = a.render(result, colour=False)
    assert "\033[" not in text
    assert "1 passed" in text and "1 skipped" in text
    assert "https://arscodes.store" in text
    round_trip = json.loads(json.dumps(result))
    assert round_trip["summary"][a.SKIPPED] == 1
    assert round_trip["checks"][0]["id"] == "title"


def test_every_finding_carries_a_plain_fix():
    p = a.parse_html("<html><body><h3>Deep</h3><img src='/a.png'>"
                     "<a href='/x'>click here</a></body></html>")
    checks = [a.check_title(p), a.check_meta_description(p), a.check_viewport(p),
              a.check_open_graph(p), a.check_schema(p), a.check_anchor_text(p)]
    checks += a.check_headings(p) + a.check_images(p)
    for check in checks:
        if check.status in (a.WARN, a.FAIL):
            assert check.fix, check.id


# --- score, grade, priorities, reports -------------------------------------

def _ctx(**overrides):
    ctx = {"final_url": "https://example.com/", "site_name": "Acme",
           "title": "Blue Widgets | Acme", "description": "",
           "h1": "Blue widgets for small workshops", "og_image": "",
           "sitemap_url": "https://example.com/sitemap.xml"}
    ctx.update(overrides)
    return ctx


def test_grade_bands():
    assert [a.grade_for(s) for s in (100, 90, 89, 80, 79, 70, 69, 60, 59, 0)] == \
        ["A", "A", "B", "B", "C", "C", "D", "D", "F", "F"]


def test_score_weights_and_skipped_checks():
    checks = [a.Check("robots-meta", "Page", a.FAIL, "noindex"),      # weight 3
              a.Check("anchor-text", "Links", a.PASS, "fine"),          # weight 1
              a.Check("image-alt", "Images", a.SKIPPED, "no images")]
    score, grade = a.score_checks(checks)
    assert score == 25 and grade == "F"  # skipped neither helps nor hurts
    assert a.score_checks([a.Check("x", "y", a.SKIPPED, "z")]) == (None, "?")
    warned = [a.Check("title", "Page", a.WARN, "long")]
    assert a.score_checks(warned)[0] == 50


def test_priority_ordering_puts_critical_failures_first():
    checks = [a.Check("anchor-text", "Links", a.WARN, "vague", "rename"),
              a.Check("title", "Page", a.WARN, "long title", "shorten"),
              a.Check("robots-meta", "Page", a.FAIL, "noindex", "remove it"),
              a.Check("viewport", "Page", a.FAIL, "missing", "add it"),
              a.Check("h1", "Headings", a.PASS, "fine")]
    fixes = a.priority_fixes(checks, _ctx())
    assert [f["check_id"] for f in fixes] == ["robots-meta", "viewport", "title"]
    assert [f["rank"] for f in fixes] == [1, 2, 3]


def test_snippets_use_real_values_and_mark_placeholders():
    schema = a.priority_fixes(
        [a.Check("schema", "Structured data", a.WARN, "none", "add it")], _ctx())[0]["snippet"]
    assert '"name": "Acme"' in schema and "https://example.com/" in schema
    assert "Organization" in schema and "WebSite" in schema

    og = a._snippet_for(a.Check("open-graph", "Page", a.FAIL, "none", "add"), _ctx())
    assert 'content="Blue Widgets | Acme"' in og          # real title
    assert "REPLACE-WITH-1200x630-IMAGE" in og            # only the unknown part
    assert a._snippet_for(a.Check("canonical", "Page", a.WARN, "x", "y"), _ctx()) == \
        '<link rel="canonical" href="https://example.com/">'
    robots = a._snippet_for(a.Check("robots-sitemap", "Crawling", a.WARN, "x", "y"), _ctx())
    assert "Sitemap: https://example.com/sitemap.xml" in robots
    described = a._snippet_for(a.Check("meta-description", "Page", a.WARN, "x", "y"),
                               _ctx(description="Short but real."))
    assert "Short but real." in described and "REPLACE" not in described


def test_site_name_comes_from_the_site_itself():
    assert a.site_name(parsed(), "https://example.com/") == "Acme"  # JSON-LD
    og = a.parse_html('<meta property="og:site_name" content="Widget Co">')
    assert a.site_name(og, "https://example.com/") == "Widget Co"
    assert a.site_name(a.parse_html("<p>hi</p>"), "https://www.example.com/") == "example.com"


def _sampled(url, html):
    page = a.Page(url=url, final_url=url, status=200, elapsed=0.1, html=html)
    page.parsed = a.parse_html(html)
    return page


def test_sampled_pages_catch_site_level_problems():
    good = ("<title>A proper page title here</title>"
            "<meta name='description' content='A description that is long enough to be a real one for testing purposes.'>"
            "<link rel='canonical' href='https://example.com/a'><h1>Topic</h1>")
    bad = "<title>A proper page title here</title><h2>No h1, no canonical</h2>"
    hidden = ("<title>Hidden page title here</title>"
              "<meta name='description' content='Another description long enough to count as a real description here.'>"
              "<meta name='robots' content='noindex'>"
              "<link rel='canonical' href='https://example.com/c'><h1>Hidden</h1>")
    pages = [_sampled("https://example.com/a", good),
             _sampled("https://example.com/b", bad),
             _sampled("https://example.com/c", hidden)]
    checks = {c.id: c for c in a.check_sampled_pages(pages, [p.final_url for p in pages])}
    assert checks["pages-missing-canonicals"].status == a.WARN
    assert checks["pages-missing-canonicals"].details["pages"] == ["https://example.com/b"]
    assert checks["pages-missing-h1s"].status == a.WARN
    assert checks["pages-missing-titles"].status == a.WARN
    assert checks["noindex-in-sitemap"].status == a.FAIL
    dupes = {c.id: c for c in a.check_duplicates(pages)}
    assert dupes["duplicate-titles"].status == a.WARN


def test_site_level_checks_skip_rather_than_guess():
    one = [_sampled("https://example.com/", "<h1>Only page</h1>")]
    assert all(c.status == a.SKIPPED for c in a.check_sampled_pages(one, []))
    two = one + [_sampled("https://example.com/a", "<h1>Second</h1>")]
    checks = {c.id: c for c in a.check_sampled_pages(two, [])}
    assert checks["noindex-in-sitemap"].status == a.SKIPPED  # no sitemap, no verdict


def _result_for_reports():
    home = a.Page(url="https://example.com/", final_url="https://example.com/",
                  status=200, elapsed=0.2, html=GOOD)
    home.parsed = parsed()
    checks = [a.check_title(parsed()),
              a.Check("schema", "Structured data", a.WARN, "No JSON-LD.", "Add some."),
              a.Check("sitemap-sample", "Crawling", a.SKIPPED, "No sitemap URLs.")]
    sample = {"source": "sitemap", "pages_checked": 4, "pages_attempted": 4,
              "sitemap_urls_listed": 42, "sitemap_urls_checked": 3,
              "internal_links_found": 30, "internal_links_checked": 20}
    return a._result("https://example.com/", home, checks,
                     ["https://example.com/", "https://example.com/a"], 9,
                     context=_ctx(), sample=sample)


def test_html_report_is_one_offline_file():
    page = a.render_html(_result_for_reports())
    assert page.startswith("<!doctype html>")
    assert "Fix these first" in page and "arscodes.store" in page
    assert "42" in page and "sitemap" in page
    for external in ("<script src", "<link rel=\"stylesheet\"", "http://fonts", "cdn"):
        assert external not in page
    assert "&lt;script type=" in page  # snippets are escaped, not executed


def test_html_report_escapes_site_content():
    result = _result_for_reports()
    result["checks"][0]["message"] = '<img src=x onerror="alert(1)">'
    page = a.render_html(result)
    assert 'onerror="alert(1)">' not in page and "&lt;img" in page


def test_badge_is_valid_svg_with_the_score():
    import xml.etree.ElementTree as ET
    result = _result_for_reports()
    badge = a.render_badge(result)
    root = ET.fromstring(badge)
    assert root.tag.endswith("svg")
    assert "ARS SEO" in badge and "%d/100 %s" % (result["score"], result["grade"]) in badge
    assert a.render_badge(dict(result, score=None, grade="?")).count("no score") >= 1


def test_terminal_report_leads_with_score_and_counts():
    text = a.render(_result_for_reports(), colour=False)
    assert "Score:" in text.splitlines()[1]
    assert "4 page(s) sampled from sitemap" in text
    assert "20 of 30 internal links" in text
    assert "Fix these first" in text


def test_image_entries_in_a_sitemap_are_not_pages():
    kind, urls = a.parse_sitemap(
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
        'xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">'
        "<url><loc>https://example.com/</loc>"
        "<image:image><image:loc>https://example.com/logo.png</image:loc></image:image></url>"
        "<url><loc>https://example.com/a</loc></url></urlset>")
    assert urls == ["https://example.com/", "https://example.com/a"]


def test_gzip_bodies_are_decompressed_and_plain_ones_left_alone():
    import gzip
    assert a._decompress(gzip.compress(b"<h1>Hi</h1>"), "gzip") == b"<h1>Hi</h1>"
    assert a._decompress(b"<h1>Hi</h1>", "") == b"<h1>Hi</h1>"
    assert a._decompress(b"not really gzip", "gzip") == b"not really gzip"
