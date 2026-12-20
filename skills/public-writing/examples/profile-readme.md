<!-- Golden example: the operator's GitHub profile README as approved and published 2026-11-28 (owner/owner@ab9a430). HTML comments are his open decisions. -->

# Alex Rivera

**Computing & Mathematics @ Queen's University** · I build backend and developer-security tooling in Go, with LLMs where they actually help.

Looking for **Summer 2027 software / AI engineering internships**. Available from **May 2027** for 4-month roles or 12–16-month placements (Queen's QUIP). Based in Kingston, ON; open to anywhere in Canada.

[LinkedIn](https://www.linkedin.com/in/alex-rivera) · [alex.rivera@example.edu](mailto:alex.rivera@example.edu)

## Currently building

- **A Go static-analysis security scanner for AI-assisted codebases.** It uses code-property-graph taint analysis to decide where an LLM should reason, so the model only looks at code that matters. It also catches hallucinated dependencies and security regressions between commits. Public release and an OWASP Benchmark scorecard against Semgrep and CodeQL are coming.
- **A self-hosted multi-agent system, run as infrastructure-as-code.** Agents run in rootless, capability-dropped sandboxes on a server with no inbound ports. Backups are tested by an automated monthly restore. A write-up is coming.

<!-- At launch: replace each bullet with a full "Featured" section (problem, how it works, stack, measured results) and a repo link. -->

## Experience

**AI Intern, VNG Group (ZingPlay Studio)**, Ho Chi Minh City · Jun–Aug 2026
Built an agentic dynamic security-testing tool on the OpenAI SDK. It runs attacks in a sandbox, reasons about the code, and keeps an auditable record of every agent decision.

<!-- Add back only if this part was yours: "Implemented the scanning pipeline in Go using concurrency, streaming and caching." -->

**Software Engineer Intern, Bravo Software**, Ho Chi Minh City · May–Jun 2026
Shipped an internal WebRTC screen-sharing platform with SSO, persistent rooms and integration into the company's office-management app. Built a Vue + Go reception app covering document intake and routing, recipient notifications, and PIN-confirmed package pickup.

**Full-Stack Developer, WebStraw — Medevi**, Kingston · Nov 2025–Mar 2026
Built a Next.js front end with TanStack Query caching for data fetching and mutations, on top of a FastAPI backend.

**Teaching Assistant, CISC 235 (Data Structures), Queen's University** · Dean's Honours List

## Toolbox

- **Languages:** Go, Python, TypeScript, Java, C/C++, SQL, Bash; learning Zig
- **Backend & data:** Postgres, FastAPI, REST, OAuth2/JWT, WebRTC
- **Frontend:** React, Next.js, Vue/Nuxt, TanStack Query
- **Security & analysis:** static analysis (CPG, taint), Joern, Semgrep/OpenGrep, Trivy, Sigstore; Google Cybersecurity Certificate
- **Infra:** Linux, Docker (rootless), systemd, Tailscale, Nix, GitHub Actions

---

Outside of code I play guitar and sing. I'm from Vietnam 🇻🇳 and studying in Canada.
