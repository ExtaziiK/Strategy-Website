# BTC Backtester: frontend

See the [README in the repository root](../README.md) for setup, configuration and architecture.

```bash
npm ci
npm run dev     # http://localhost:3000, expects the API at NEXT_PUBLIC_API_URL (default http://localhost:8000)
```

Layout: `src/app` (routes, thin server wrappers), `src/components` (`builder/`, `results/`, `charts/`,
`dashboard/`, `ui/`), `src/lib` (API client, types, formatting, rule helpers, validation, templates).
