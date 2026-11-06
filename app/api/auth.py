"""Local helper for connecting an inbox through Nylas Hosted OAuth."""

import os
import secrets
from datetime import datetime, timezone

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import RedirectResponse
from nylas import Client
from nylas.models.auth import CodeExchangeRequest, URLForAuthenticationConfig

CALLBACK_URI = "http://localhost:5010/oauth/exchange"

app = FastAPI(title="Nylas Authentication Helper")
app.state.pending_oauth = None


def get_nylas_client() -> Client:
    """Build a Nylas client from the local environment."""
    api_key = os.getenv("NYLAS_API_KEY")
    api_uri = os.getenv("NYLAS_API_URI")

    if not api_key or not api_uri:
        raise HTTPException(
            status_code=500,
            detail="Set NYLAS_API_KEY and NYLAS_API_URI in .env, then restart the app.",
        )

    return Client(api_key=api_key, api_uri=api_uri)


@app.get("/nylas/auth")
def start_authentication():
    """Redirect the browser to Nylas Hosted Authentication."""
    existing_grant_id = os.getenv("NYLAS_GRANT_ID")
    if existing_grant_id:
        return {"grant_id": existing_grant_id, "message": "A grant ID is already configured."}

    client_id = os.getenv("NYLAS_CLIENT_ID")
    if not client_id:
        raise HTTPException(
            status_code=500,
            detail="Set NYLAS_CLIENT_ID in .env, then restart the app.",
        )

    config: URLForAuthenticationConfig = {
        "client_id": client_id,
        "redirect_uri": CALLBACK_URI,
        "state": secrets.token_urlsafe(32),
    }
    email = os.getenv("EMAIL")
    if email:
        config["login_hint"] = email

    pkce_auth = get_nylas_client().auth.url_for_oauth2_pkce(config)
    app.state.pending_oauth = {
        "state": config["state"],
        "code_verifier": pkce_auth.secret,
    }
    return RedirectResponse(pkce_auth.url)


@app.get("/oauth/exchange")
def exchange_auth_code(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    """Exchange Nylas's one-time authorization code for a grant ID."""
    if error:
        app.state.pending_oauth = None
        raise HTTPException(status_code=400, detail=f"Nylas authentication failed: {error}")

    pending_oauth = app.state.pending_oauth
    if not code or not state or not pending_oauth:
        raise HTTPException(
            status_code=400,
            detail="Missing or expired OAuth callback data.",
        )

    if not secrets.compare_digest(state, pending_oauth["state"]):
        app.state.pending_oauth = None
        raise HTTPException(
            status_code=400,
            detail="OAuth state did not match. Start authentication again.",
        )

    app.state.pending_oauth = None
    client_id = os.getenv("NYLAS_CLIENT_ID")
    if not client_id:
        raise HTTPException(
            status_code=500,
            detail="Set NYLAS_CLIENT_ID in .env, then restart the app.",
        )

    request: CodeExchangeRequest = {
        "client_id": client_id,
        "redirect_uri": CALLBACK_URI,
        "code": code,
        "code_verifier": pending_oauth["code_verifier"],
    }
    try:
        result = get_nylas_client().auth.exchange_code_for_token(request)
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Nylas could not exchange the authorization code.",
        ) from exc

    return {
        "message": "Authentication succeeded. Add this grant ID to NYLAS_GRANT_ID in .env, then restart the app.",
        "grant_id": result.grant_id,
    }


@app.get("/nylas/recent-emails")
def list_recent_emails():
    """Return a small preview of the five most recent emails."""
    grant_id = os.getenv("NYLAS_GRANT_ID")
    if not grant_id:
        raise HTTPException(
            status_code=500,
            detail="Set NYLAS_GRANT_ID in .env, then restart the app.",
        )

    try:
        response = get_nylas_client().messages.list(
            grant_id,
            query_params={"limit": 5},
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Nylas could not retrieve recent emails. Check the server terminal.",
        ) from exc

    emails = []
    for message in response.data:
        received_at = (
            datetime.fromtimestamp(message.date, tz=timezone.utc).isoformat()
            if message.date is not None
            else None
        )
        emails.append(
            {
                "id": message.id,
                "subject": message.subject,
                "from": message.from_ or [],
                "received_at": received_at,
                "unread": message.unread,
                "snippet": message.snippet,
            }
        )

    return {"emails": emails}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=5010, access_log=False)
