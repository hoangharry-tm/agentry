# Browser smoke specs (dev only, never deployed)

`csp-smoke.sh [base-url]` drives `playwright-cli` through every page and fails when the console shows a
Content-Security-Policy violation (`securitypolicyviolation` / "Refused to ...") or an uncaught JS error.
Start the demo first (see design/WAVE6.md), then run it against that port. Pages that 404 are reported
as ok unless they log CSP/JS errors.
