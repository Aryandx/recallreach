# RecallReach frontend (React + Vite)

The three files `backend/main.py` serves — `frontend/index.html`,
`frontend/app.js`, `frontend/theme.css` — are **generated from here**. Do not
hand-edit them; the next build overwrites them.

```bash
cd frontend/client
npm install                 # only the first time
npm run dev                 # http://localhost:5173, proxies /api to :8000
npm run build               # writes dist/, copies the three files into ../
```

Run the backend separately (`run.bat`, or `python backend/main.py`). `npm run
dev` serves only the UI.

## Layout

| Path | What lives there |
|---|---|
| `src/App.jsx` | route table (HashRouter, so the backend needs no catch-all) |
| `src/api.js` | the single door to the backend — CSRF, 401 and 429 handling |
| `src/auth/` | session state: sign in, sign up, invite sign-up, sign out |
| `src/hooks/` | live pharmacy data and the SSE stream |
| `src/components/` | shared pieces (rows, chips, drawer, toolbar) |
| `src/pages/` | one file per routed screen |
| `src/styles/theme.css` | the whole visual system, including `@font-face` |

## Things that will bite you

**CSRF.** Every state-changing route on the server requires the `X-CSRF-Token`
header echoed from the `nsqg_csrf` cookie. `api.js` does this for you — use
`post()`/`upload()` from there and never call `fetch` directly for a write, or
it comes back 403.

**Fonts are bundled, not fetched.** `/fonts/*.woff2` is served by the backend
and the Content-Security-Policy allows no external origin, so a Google Fonts
`<link>` will silently fail. Add new faces to `frontend/fonts/` and declare
them in `theme.css`.

**No inline scripts.** The CSP allows `script-src 'self'` plus a hash of any
inline script in `index.html`. Vite emits an external bundle, which is fine;
don't add inline `<script>` blocks without knowing that the server computes
their hash at import from the file on disk.

**Rebuild before committing.** The generated files are committed because the
packaged `.exe` has no Node toolchain. `python backend/uitest.py` drives the
compiled output, so it fails if you changed `src/` and forgot to build.
