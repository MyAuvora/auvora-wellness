# Auvora Wellness CRM — Frontend

React and TypeScript application for Auvora Wellness CRM.

## Development

```bash
npm ci
npm run dev
```

Without `VITE_CLERK_PUBLISHABLE_KEY`, the frontend uses the fictional local-development organization configured by `VITE_DEVELOPMENT_ORGANIZATION_ID`. Production builds require Clerk configuration and an API URL.

## Checks

```bash
npm run lint
npm run typecheck
npm run build
```
