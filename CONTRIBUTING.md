# Contributing

Bug reports, translations and small, focused pull requests are welcome. English and German are both fine.

1. For anything larger than a fix, open an issue first.
2. Set up the project as described in the [README](README.md).
3. Add or adjust a test for every change in behaviour.
4. Run `python -m pytest -q` in `server/` before you open the pull request.

Use invented names and data in tests and screenshots. Never commit real roadmaps, names of customers, keys or tokens.

By contributing you agree that your work is published under the MIT license of this project.

## Languages

German is the source text in the code, English lives in `server/dispatchd/locales/en/*.json` and `server/dispatchd/static/en.js`. A new text needs both. `tests/test_i18n.py` fails when an English text is missing.
