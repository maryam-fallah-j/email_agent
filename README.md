# email_agent

A handy tool to help users extract the information they need from their emails and process it into practical outputs. More details about the project and its outputs will be added later.

## Run the starter app

Sync the Python environment and run locally:

```sh
uv sync
uv run python main.py
```

Build and run with Docker Compose:

```sh
docker compose up --build
```

Build and run the image directly:

```sh
docker build -t email-agent:local .
docker run --rm email-agent:local
```
