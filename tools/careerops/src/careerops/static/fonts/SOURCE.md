# Fonts

One family is self-hosted: **IBM Plex Mono** (numbers, tables, ids, code). Text uses the system UI stack (nothing shipped).

- Upstream: https://github.com/IBM/plex
- Release tag: `@ibm/plex-mono@2.5.0` (asset `ibm-plex-mono.zip`, fetched with `gh release download`)
- Files are the release's own pre-split Latin1 subsets (`fonts/split/woff2/IBMPlexMono-<Weight>-Latin1.woff2`), unmodified. No subsetting tool was used.
- Unicode range covered: U+0020-007E, U+00A0-00FF, typographic punctuation, U+2212 minus, euro, fi/fl. Arrows (U+25B2/25BC) and other symbols fall back to system fonts.
- License: SIL Open Font License 1.1, copyright IBM Corp. (`OFL.txt` = the release's LICENSE.txt).

| File | Bytes | SHA-256 |
|---|---|---|
| IBMPlexMono-Regular-Latin1.woff2 | 17544 | e8993d946649b9d01abb1ed06d574b19d8ea3e66b5c3948602db335c44c18e56 |
| IBMPlexMono-Medium-Latin1.woff2 | 17868 | 41201b658a328b9d00368215c2f1102770f80b15952ab82631e4006255e6365d |
| IBMPlexMono-SemiBold-Latin1.woff2 | 17872 | b7acd05041ab65f3b7039e218ddd893065e11a07e85ea85019473152a51b6b7d |
| OFL.txt | 4456 | 7e6b2818edbd8f6a01ae80641cc8f16a51080d08fb4e532be3a0b6f74adb07da |

Total woff2: 53,284 bytes for three weights (400, 500, 600).
