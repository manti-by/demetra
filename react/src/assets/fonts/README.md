# Vendored fonts

Self-hosted copies of the two Google Fonts families the app used to load from
`fonts.googleapis.com`, so the initial page load makes no cross-origin request.

- Source: `https://fonts.googleapis.com/css2?family=Cormorant+Garamond:ital,wght@0,400;0,600;1,400&family=JetBrains+Mono:wght@400;500&display=swap`
- Fetched: 2026-12-24, from a Chrome user agent (Google serves woff2 only to
  browsers that advertise support).
- Files: 16 woff2 subsets, 271,648 bytes total.
- Licences: Cormorant Garamond and JetBrains Mono are licensed under the SIL
  Open Font License 1.1, which permits redistribution inside the repository.

`react/src/fonts.css` declares the matching `@font-face` rules with `src` URLs
pointing at these files; the subsets and `unicode-range` values are the ones
Google served. Vite emits them into `react/dist/assets/`.

To refresh, re-run `wiki/audits/2026-12-24-local-first-assets/fetch_fonts.py`.
