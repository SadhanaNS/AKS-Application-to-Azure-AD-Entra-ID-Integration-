"""
Sample app: AKS + Workload Identity + Microsoft Graph
------------------------------------------------------
This app authenticates to Entra ID using Azure Workload Identity
(no secrets, no certs) and calls Microsoft Graph with app-only
permissions to fetch a user's profile (location, address, department).

Endpoints:
  GET /health                -> liveness check
  GET /whoami                -> shows the identity the app authenticated as (debug)
  GET /user/{user_id}        -> fetch a specific user's profile from Graph
  GET /user/{user_id}/raw    -> full raw Graph response (for debugging field names)

Local dev note:
  Outside AKS, DefaultAzureCredential will fall back to Azure CLI login
  (`az login`) or environment variables, so you can test this on your
  laptop before deploying, as long as your logged-in identity/service
  principal has the same Graph app permissions granted.
"""

import logging
import os
import socket

import requests
from azure.identity import DefaultAzureCredential
from fastapi import FastAPI, HTTPException

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("graph-reader")

app = FastAPI(title="AKS Graph Reader - Sample")

GRAPH_SCOPE = "https://graph.microsoft.com/.default"
GRAPH_BASE = "https://graph.microsoft.com/v1.0"

# Fields we want back from Entra ID for each user.
# Add/remove fields here as you explore what's available in your tenant.
USER_SELECT_FIELDS = ",".join([
    "id",
    "displayName",
    "mail",
    "jobTitle",
    "department",
    "officeLocation",
    "streetAddress",
    "city",
    "state",
    "postalCode",
    "country",
    "mobilePhone",
])

# Credential is created once and reused; azure-identity handles token caching
# and refresh internally, and auto-detects workload identity env vars when
# running in AKS with the right pod labels/annotations.
credential = DefaultAzureCredential()


def get_bind_host() -> str:
    return os.getenv("HOST", "127.0.0.1")


def get_bind_port() -> int:
    configured_port = int(os.getenv("PORT", "8000"))
    host = get_bind_host()

    for port in [configured_port, *range(configured_port + 1, configured_port + 101)]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, port))
                return port
            except OSError:
                continue

    raise RuntimeError(f"No available port found for host {host}")


def get_graph_token() -> str:
    try:
        token = credential.get_token(GRAPH_SCOPE)
        return token.token
    except Exception as exc:  # noqa: BLE001
        logger.exception("Failed to acquire Graph token")
        raise HTTPException(
            status_code=500,
            detail=f"Could not acquire token via workload identity: {exc}",
        )


@app.get("/")
def root():
    return {
        "message": "AKS Graph Reader is running",
        "health": "/health",
        "whoami": "/whoami",
        "open_in_browser": "Use http://127.0.0.1:8000/ or http://localhost:8000/",
    }


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/whoami")
def whoami():
    """
    Debug endpoint: confirms token acquisition works and shows which
    client-id / tenant the app is authenticating as, based on the
    standard workload identity environment variables AKS injects.
    """
    return {
        "azure_client_id": os.environ.get("AZURE_CLIENT_ID", "not set"),
        "azure_tenant_id": os.environ.get("AZURE_TENANT_ID", "not set"),
        "federated_token_file": os.environ.get(
            "AZURE_FEDERATED_TOKEN_FILE", "not set"
        ),
        "token_acquired": bool(get_graph_token()),
    }


@app.get("/user/{user_id}")
def get_user(user_id: str):
    """
    Fetch a curated set of profile fields for a given user.
    user_id can be the Entra ID object id, or userPrincipalName (email).
    """
    token = get_graph_token()
    url = f"{GRAPH_BASE}/users/{user_id}?$select={USER_SELECT_FIELDS}"
    resp = requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=10)

    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail="User not found in tenant")
    if resp.status_code == 403:
        raise HTTPException(
            status_code=403,
            detail=(
                "Graph returned 403. Check that admin consent was granted "
                "for User.Read.All application permission."
            ),
        )
    resp.raise_for_status()
    return resp.json()


@app.get("/user/{user_id}/raw")
def get_user_raw(user_id: str):
    """Returns the full, unfiltered Graph profile — useful to discover
    what fields are actually populated in your tenant."""
    token = get_graph_token()
    url = f"{GRAPH_BASE}/users/{user_id}"
    resp = requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=10)
    resp.raise_for_status()
    return resp.json()


if __name__ == "__main__":
    import uvicorn

    host = get_bind_host()
    port = get_bind_port()
    logger.info("Starting server at http://%s:%s", host, port)
    uvicorn.run(app, host=host, port=port)