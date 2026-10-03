# AI Personal Assistant

A service built step by step in a 7-week AI engineering series. It starts with
email and calendar access through Nylas and adds AI workflows one at a time.
The direction may be extended later (for example, a job-pool pipeline), so
treat the data sources below as the current plan, not a fixed decision.

## What the service does
- Connects email and calendar accounts through Nylas
- Receives real-time email events through signed webhooks
- Normalizes provider payloads into typed application models
- Uses AI workflows to classify requests and decide next steps
- Takes approved email and calendar actions through Nylas

## Architecture
Email / Calendar -> Nylas API -> Signed Webhooks -> FastAPI -> Typed Events -> Assistant Workflows

## Tech stack
- Python
- FastAPI: web framework and webhook endpoints
- Pydantic: typed models for events and API schemas
- Nylas API: email and calendar access
- OpenAI API: LLM calls for classification and decisions
- SQLAlchemy: ORM for database access
- PostgreSQL: database
- Docker: packaging and running the app and database
- uv: package and environment manager
- Pinggy or Serveo: tunnel so Nylas webhooks can reach my local server

## Open decisions
- Additional data sources (such as job postings) are undecided. Don't add
	new data sources or dependencies unless I ask.

## Conventions
- Use `uv` for dependencies (`uv add <package>`, `uv run <command>`). Don't use pip.
- Verify the signature of every incoming webhook before processing it.
- Convert raw provider payloads into Pydantic models at the edge; the rest of the code uses typed models only.
- Keep routes thin; put logic in services and AI workflows.
- Keep prompts in one place, not inline in code.
- Secrets live only in `.env`. Never hardcode them or commit `.env`. Keep `.env.example` updated with fake values.
- Use fake or sample emails for testing. Never commit real emails.
- Never send, delete, or modify emails or calendar events without my explicit approval.

## Commands
- Run everything: `docker compose up --build`
- Run tests: `uv run pytest`

## How I want you to work
- I'm new to AI engineering: explain briefly what you changed and why.
- Make small changes and ask before adding new dependencies.
- Don't restructure folders without asking me first.
