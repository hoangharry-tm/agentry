# Vendored third-party code

Rules: pinned exact versions; downloaded only from registry.npmjs.org; tarball verified against npm dist.integrity (sha512) before extraction; only the listed dist file is copied; no eval / new Function / document.write (enforced by tests/test_vendor.py). File hashes also live in SHA256SUMS (every file under static/vendor must be listed).

Date vendored: 2026-11-24. htmx.min.js and sse.js predate this record (upstream htmx 2; version/integrity not recorded; hashes in SHA256SUMS).

## idiomorph 0.8.0

- License: 0BSD
- Tarball: https://registry.npmjs.org/idiomorph/-/idiomorph-0.8.0.tgz
- npm integrity: sha512-R47JBL+6jHDQvcnbppIUtXXcxi5h6+wuCEEZXnRhUltsgzPFKzThL5PuHppP9ypJuy+7WawcY1TsSBD/iQbMhw==
- File: idiomorph/idiomorph-ext.min.js <- dist/idiomorph-ext.min.js (htmx 2 extension build, registers ext 'morph')
- File sha256: 5811b9a7eda14878b7dab4378bf60432e1bb6f11fcfb970cc26540642650181e

## d3-force 3.0.1

- License: ISC
- Tarball: https://registry.npmjs.org/d3-force/-/d3-force-3.0.1.tgz
- npm integrity: sha512-kAaaHLFebBYwgi5cYBXAI8vKrQFMCD2MEswj2QuPKKbdU1wYLc8WXtS7O8F/b6POCIe3gJjY6hkDstHi1yMETQ==
- File: d3/d3-force.min.js <- dist/d3-force.min.js (UMD)
- File sha256: ed05b52ecfe280d753ebab954e4e1f24097952480a9d277be55b6ba297bf4a9b

## d3-quadtree 3.0.2

- License: ISC
- Tarball: https://registry.npmjs.org/d3-quadtree/-/d3-quadtree-3.0.2.tgz
- npm integrity: sha512-9Lu9mqJKRbIk0d6mKDjpvPURaPdwHVK5CYbcdd0/4vBgz4ldz/7TIOse3kNERsByGNfld58KEco507AztJWyTQ==
- File: d3/d3-quadtree.min.js <- dist/d3-quadtree.min.js (UMD)
- File sha256: 6bd9974b3efdf9c22942a6fb9a5a027ee39f81a6c27b09a3444c9e911796f439

## d3-dispatch 3.0.2

- License: ISC
- Tarball: https://registry.npmjs.org/d3-dispatch/-/d3-dispatch-3.0.2.tgz
- npm integrity: sha512-sAzH4Y4nsLo8eSqw5jKiZt+LU2wZmL/qS+OkxQGjhwazB/D7TY34R/QK1eshfGr7cZEKymKZ/Haem7m+lu98Sg==
- File: d3/d3-dispatch.min.js <- dist/d3-dispatch.min.js (UMD)
- File sha256: 5afe071dad74c14cd580f540c9ec85b0755eed78b7f9ed3e9f63b989fc41aa4b

## d3-timer 3.0.2

- License: ISC
- Tarball: https://registry.npmjs.org/d3-timer/-/d3-timer-3.0.2.tgz
- npm integrity: sha512-1Il1aliroVSErrv5aulRBxAY+7+DnaoLIWGd1C6SsBTWDeobWiP/V69vwb8vT6abR1kKwaNe1196pmaQ1fK90A==
- File: d3/d3-timer.min.js <- dist/d3-timer.min.js (UMD)
- File sha256: f6b80ed73b21d01658db60d1c04adb88adc70f885346ae07d59ed69ba0348849

Note: idiomorph's optional custom-config swap style (morph:{...}) calls Function(...); Career Ops only uses morph / morph:outerHTML, and the CSP (no unsafe-eval) blocks it regardless.
