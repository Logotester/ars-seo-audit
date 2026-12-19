# ARS SEO Audit

![ARS SEO Audit — ARS Codes](assets/ars-banner-v2.svg)

A free command-line SEO audit from [ARS Codes](https://arscodes.store). Point it at a site and it samples real pages from the sitemap, scores what it finds out of 100, and hands you the three fixes worth doing first — with code you can paste where code is the answer.

It's one Python module with no dependencies. It reports exactly how many pages and links it checked, it never dresses a sample up as a full crawl, and a check that couldn't run is marked skipped rather than counted for or against you.

## Install

```bash
pipx install git+https://github.com/Logotester/ars-seo-audit
```

Python 3.9 or newer. `pip install git+https://github.com/Logotester/ars-seo-audit` works too, and because there's nothing to install alongside it, running `ars_seo_audit.py` directly is perfectly fine.

## What a run looks like

This is a real run against our own site on 19 December 2026, unedited apart from the two lines confirming the report and badge files. It found a genuinely broken `/search` link, which is rather the point.

```text
$ ars-seo-audit arscodes.store
ARS SEO Audit  https://arscodes.store/
Score: 94/100  Grade A   1 failed (0 critical), 2 warnings, 25 passed, 1 skipped
Checked 10 page(s) sampled from sitemap and 20 of 77 internal links found, in 33 request(s). A stated sample, not a full crawl.

Fix these first
  1. FAIL  1 of the 20 internal links checked are broken: https://arscodes.store/search (404)
     Fix or remove these links, then check the rest of the site the same way.
  2. WARN  Homepage HTML took 2.78s (one reading, from this machine).
     Check server response time and caching; slow HTML delays everything the browser does next.
  3. WARN  Heading levels skip: H2 jumps to H4 at 'Product'.
     Nest headings one level at a time (H2 under H1, H3 under H2) so the outline reads in order.

Site
  PASS  Homepage answered HTTP 200.
  WARN  Homepage HTML took 2.78s (one reading, from this machine).
        Fix: Check server response time and caching; slow HTML delays everything the browser does next.
  PASS  http:// redirects to https:// with a 301 (permanent).
Page
  PASS  Title is 59 characters: 'ARS Codes — Free SEO Tools, Website Audit & One-Click Fixes'
  PASS  Meta description is 153 characters.
  PASS  Canonical is self-referencing: https://arscodes.store/
  PASS  Robots meta allows indexing: 'index,follow,max-image-preview:large,max-snippet:-1'
  PASS  Viewport meta is present.
  PASS  Open Graph title, description, image and URL are all present.
Headings
  PASS  Exactly one H1: 'Power Your Digital Growthwith Next-Generation SEO Intelligence'
  WARN  Heading levels skip: H2 jumps to H4 at 'Product'.
        Fix: Nest headings one level at a time (H2 under H1, H3 under H2) so the outline reads in order.
  PASS  No empty headings.
Images
  PASS  All 2 images carry alt (2 described, 0 decorative).
  SKIP  Only 2 image(s); lazy loading would not change much here.
Structured data
  PASS  3 JSON-LD block(s) parse cleanly; types: Answer, FAQPage, ImageObject, Organization, ProfessionalService, Question, WebPage, WebSite.
Crawling
  PASS  robots.txt is reachable (471 Disallow rule(s)).
  PASS  robots.txt does not block the whole site.
  PASS  robots.txt names a sitemap: https://arscodes.store/sitemap.xml
  PASS  Sitemap parses and lists 104 URL(s).
  PASS  All 9 sitemap URLs sampled resolve (of 104 listed, homepage checked separately).
Links
  PASS  31 unique internal links on the homepage.
  PASS  No vague anchor text among 73 links.
  FAIL  1 of the 20 internal links checked are broken: https://arscodes.store/search (404)
        Fix: Fix or remove these links, then check the rest of the site the same way.
Sampled pages
  PASS  No duplicate titles across the 10 sampled pages.
  PASS  No duplicate meta descriptions across the 10 sampled pages.
  PASS  All 10 sampled pages have a title and a meta description.
  PASS  All 10 sampled pages declare a canonical.
  PASS  All 10 sampled pages have an H1.
  PASS  None of the 10 sampled pages is noindex while listed in the sitemap.

25 passed, 2 warnings, 1 failed, 1 skipped (skipped means the check could not run; it never counts toward the score).
This free audit samples a site. The full ARS Codes dashboard crawls deeper, connects Search Console, keeps history and applies fixes for you: https://arscodes.store
```

## What it checks

| Area | Checks |
|---|---|
| Site | Homepage status, HTTPS redirect and whether it's permanent, response time (one reading, labelled as such) |
| Page | Title and meta description present and sensibly sized, canonical present and self-referencing or clearly elsewhere, robots meta (a `noindex` homepage fails), viewport, Open Graph |
| Headings | Exactly one H1, skipped levels in the flow, empty headings |
| Images | Alt coverage, with missing and deliberately decorative kept apart; lazy loading where there are enough images for it to matter |
| Structured data | JSON-LD present, actually parses as JSON, and the `@type`s it declares, including inside `@graph` |
| Crawling | robots.txt reachable, doesn't block everything, names a sitemap; sitemap reachable and parseable, URL count, index files followed to their first child, sampled URLs really resolve |
| Links | Internal links found across the sampled pages, a bounded sample checked for breakage with the count stated, vague anchor text like "click here" |
| Sampled pages | Duplicate titles and descriptions, pages missing titles, canonicals or H1s, and `noindex` pages sitting in the sitemap |

The sample comes from the sitemap when there is one, because that's what the site itself advertises and it reaches pages the homepage never links to. Without a sitemap the tool falls back to internal links, and the output says which source it used. Pages are spread evenly across the list rather than taken from the top, and image entries nested in a sitemap aren't mistaken for pages.

## The score, and the fixes

The score is weighted, because a `noindex` homepage and a vague anchor text aren't the same size of problem. Things that keep a site out of search weigh three times as much as polish, a warning earns half its weight, and skipped checks are excluded entirely. Grades run A from 90, B from 80, C from 70, D from 60.

Above the full list you'll find the top three fixes in order. Where the answer is code, you get the code: a canonical tag, a meta description scaffold, Organization and WebSite JSON-LD built from the site's own name and URL, robots.txt lines naming the sitemap, a complete Open Graph block, and a starter sitemap. Snippets use your real title, description and URLs wherever the tool has them, and anything it genuinely can't know — a social image, say — is marked `REPLACE-WITH-...` instead of invented.

```text
  1. WARN  No JSON-LD structured data on the homepage.
     Add JSON-LD for what the site is (Organization or WebSite at minimum) ...
       <script type="application/ld+json">
       {
         "@context": "https://schema.org",
         "@graph": [
           {
             "@type": "Organization",
             "@id": "https://example.com/#organization",
             "name": "Acme",
             "url": "https://example.com/"
           },
           ...
```

## Reports, badges and CI

```bash
ars-seo-audit example.com --html report.html --badge badge.svg
```

`--html` writes one self-contained report — inline styles, no scripts, no external assets — so it still looks right offline, in an email attachment, or a year from now. Site content is escaped, so a hostile page title can't inject anything into your report.

`--badge` writes a small SVG score badge for your own README:

```markdown
[![ARS SEO](badge.svg)](https://arscodes.store)
```

In GitHub Actions the whole integration is three lines, and the job fails when a deploy breaks something that matters:

```yaml
name: SEO
on: [push]
jobs:
  audit:
    runs-on: ubuntu-latest
    steps:
      - uses: Logotester/ars-seo-audit@main
        with:
          site: https://example.com
```

The action also takes `fail-on` (`fail`, `warn` or `never`), `max-pages`, `max-links`, `html-report` and `badge`, so you can upload the report as an artifact or commit a fresh badge from the same run.

## Options

| Flag | Default | What it does |
|---|---|---|
| `--max-pages N` | 10 | Pages to sample from the sitemap, homepage included (1–50) |
| `--max-links N` | 20 | Internal links to check for breakage (0–50) |
| `--fail-on` | `fail` | Exit 1 on `fail`, on `warn` or worse, or `never` |
| `--json` | off | Machine-readable output; stdout stays valid JSON even when files are written |
| `--html PATH` | — | Also write the single-file HTML report |
| `--badge PATH` | — | Also write the SVG score badge |
| `--timeout S` | 10 | Per-request timeout |
| `--no-color` | auto | Colour already turns itself off when output is piped, and honours `NO_COLOR` |

Exit codes are real: `0` clean, `1` your `--fail-on` threshold was hit, `2` the site couldn't be reached or a file couldn't be written. Skipped checks never fail a build.

Requests stay polite. The defaults mean roughly thirty requests to a typical site, with a pause between them, gzip accepted, and retries only when a server or proxy drops a response mid-flight — a cut-short body is re-fetched rather than audited as half a page, because "this page is dead" and "this page was unlucky" shouldn't look the same in a report.

## Honest limits

This samples a site; it doesn't crawl one. Ten pages will catch template-level mistakes, which is where most technical SEO damage lives, but a problem on page 400 won't show up unless page 400 is in the sample. JavaScript isn't rendered, so a page that builds its headings in the browser will look emptier here than it does to a modern crawler. Response time is one reading from your machine, not a performance audit. And the score measures the checks that ran, which the output lists in full — it isn't a ranking prediction, and no tool can honestly sell you one.

## Free CLI or full ARS Codes?

The CLI is meant to be properly useful on its own, not a teaser with the good parts sawn off. The full product exists for when you want depth, history and the work done for you.

| | This free CLI | [ARS Codes](https://arscodes.store) |
|---|---|---|
| Where it runs | Your terminal and your CI | A dashboard, with Search Console connected |
| Coverage | A bounded sitemap sample, counts stated | Deeper crawls and a wider tool set |
| Findings | Score, grade, priority fixes with snippets | The audit plus keyword and on-page work |
| Over time | Whatever you save from each run | History, so you can see what changed |
| Applying fixes | You paste the snippet | Fixes applied for you through the connector or WordPress plugin, with a backup and undo |
| Sharing | HTML report, SVG badge, JSON | Dashboard reports |

If a terminal, a sample and a snippet are all you need, this repo is genuinely enough and it costs nothing. When you'd rather connect a site once and have the crawling, the tracking and the fixing handled, that's what [arscodes.store](https://arscodes.store) is for.

## Development

```bash
python -m pip install pytest
python -m pytest -q
```

The suite is offline: checks are fed markup directly, so tests never touch the network and never depend on somebody else's site staying up. See [CONTRIBUTING.md](CONTRIBUTING.md) for the ground rules, the most important of which is that a check which couldn't run must never be reported as a pass.

## Licence

MIT, copyright ARS Codes 2026. Use it in commercial work, fork it, embed it — just keep the notice.
