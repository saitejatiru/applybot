# ApplyBot

Finds fresh APM / AI PM roles and builds review-ready outreach packets. Never sends or replies on its own.

Full plan: [BUILD_CONTEXT.md](BUILD_CONTEXT.md).

## Layout
- `prompts/`: stage prompts S0–S9, C1, H1
- `scripts/`: Python jobs (`smoke.py` now; `discover.py`, `notion_io.py`, `score.py`, `backup.py` later)
- `config/`: `defaults.yaml` (Notion Control overrides it), `profile.md`
- `templates/`: deck, teardown, components
- `docs/`: GitHub Pages output (prototypes)
- `.github/workflows/`: Actions

## Secrets
Only in GitHub Actions secrets or a local `.env` (git-ignored). See `.env.example` for names.

## T0 smoke test
1. Add secrets: `NOTION_TOKEN`, `GROQ_API_KEY`, `HC_DISCOVER`, `HC_WATCHDOG`, `HC_BACKUP`, `NTFY_TOPIC`.
2. Actions tab → **smoke** → Run workflow.
3. Pass = every line says OK, phone gets one push, no secret value in the log.
