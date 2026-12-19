# Contributing

Thanks for looking. This is a small tool on purpose — one module, standard
library only — and contributions that keep it that way are the easiest to merge.

## Ground rules

- **No dependencies.** If a check needs a package, it probably belongs in the
  full product rather than here.
- **A check that could not run is skipped.** Never report it as a pass, and
  never as a finding. Skipped checks don't touch the score.
- **Every finding carries a plain fix**, and a ready-to-paste snippet where
  code is genuinely the answer. Snippets use the site's real values; anything
  the tool can't know gets a clearly marked `REPLACE-WITH-...` placeholder.
- **Stay polite to the audited site.** Bounded samples, exact counts in the
  output, timeouts on every request, a pause between requests. New checks
  should reuse pages already fetched before asking for more.
- **Say how much you checked.** "20 of 49 internal links" is honest; "no broken
  links" from a sample isn't.
- **No secrets, ever** — no keys, tokens, personal addresses or private URLs in
  code, tests, fixtures or issue reports.

## Running the tests

The suite is offline and fast; it feeds markup straight to the checks, so it
never touches the network.

```bash
python -m pip install pytest
python -m pytest -q
```

New checks need tests for the pass, the finding, and the case where the check
can't run. If you change scoring weights or grade bands, say why in the pull
request — people put these numbers in CI and in their READMEs.

## Pull requests

Small and single-purpose beats large and sweeping. Match the existing style,
keep messages in plain English a beginner can act on, and update the README
when behaviour or flags change.

## Reporting a wrong finding

That's the most useful issue there is. Include the command, the lines the tool
printed, and what the site actually serves. A saved copy of the relevant markup
helps more than a screenshot.
