# AKS to Azure AD (Entra ID) Integration Guide

A working sample demonstrating **Azure Workload Identity + Microsoft Graph
app-only permissions**. An app running in AKS authenticates directly to
Microsoft Entra ID — no secrets or certificates stored — and fetches Entra
ID user profile data (location, department, address, etc.) via Microsoft
Graph.

## Purpose

This project exists to practically demonstrate how a workload running
inside AKS can authenticate directly to Microsoft Entra ID **without
storing any secrets or certificates**, and use that identity to read
employee data (location, department, address, job title) from Microsoft
Graph.

It's meant as a learning/portfolio project covering:
- Setting up **AKS Workload Identity Federation** end-to-end
- Understanding the difference between **App Registration** and
  **Service Principal**, and why both are needed
- Using **app-only Graph permissions** (vs. delegated/user-context auth)
  to fetch directory data
- Recognizing common failure points (OIDC issuer setup, federated
  credential subject/issuer mismatches, admin consent) that come up in
  real Azure AD + Kubernetes integrations

> **Status: verified working end-to-end in AKS.** Pod → federated token →
> Entra ID → Graph API → real tenant data, confirmed via `/whoami` and
> `/user/{id}`. See [Populate test data](#populate-test-data) below to make
> demo output more realistic — most profile fields are `null` by default on
> a fresh tenant.

## Prerequisites

1. AKS cluster with OIDC issuer + workload identity enabled:
   ```bash
   az aks update -g <rg> -n <cluster> --enable-oidc-issuer --enable-workload-identity
   ```

2. Entra ID App Registration with:
   - Application permission `User.Read.All` on Microsoft Graph (see
     [Graph Permissions Reference](#graph-permissions-reference) for what
     this covers and when you'd need more)
   - Admin consent **granted** (check the green checkmark in Entra portal)
   - A Federated Credential linking it to your AKS service account:
     ```bash
     ISSUER=$(az aks show -g <rg> -n <cluster> --query "oidcIssuerProfile.issuerUrl" -o tsv)

     az ad app federated-credential create \
       --id <YOUR_APP_CLIENT_ID> \
       --parameters '{
         "name": "aks-federated-cred",
         "issuer": "'"$ISSUER"'",
         "subject": "system:serviceaccount:default:graph-reader-sa",
         "audiences": ["api://AzureADTokenExchange"]
       }'
     ```

## Test locally first (recommended before deploying)

This saves you a build/push/deploy cycle while debugging permissions issues.

```bash
az login
pip install -r requirements.txt
python app.py
```

Then in another terminal:
```bash
curl http://localhost:8000/whoami
curl http://localhost:8000/user/<a-user-upn-or-object-id>
```

If `/whoami` fails locally, it's almost always because your `az login`
identity doesn't have the Graph permission — this is expected; the real
test is once it's running in-cluster under the workload identity.

## Build and push image

```bash
docker build -t <your-registry>/graph-reader-app:v1 .
docker push <your-registry>/graph-reader-app:v1
```

## Deploy to AKS

1. Edit `k8s/serviceaccount.yaml` — set `azure.workload.identity/client-id`
   to your App Registration's client ID.
2. Edit `k8s/deployment.yaml` — set `image` and `AZURE_TENANT_ID`.
3. Apply:
   ```bash
   kubectl apply -f k8s/serviceaccount.yaml
   kubectl apply -f k8s/deployment.yaml
   ```

## Test in-cluster

```bash
kubectl port-forward svc/graph-reader-app 8000:80

curl http://localhost:8000/health
curl http://localhost:8000/whoami
curl http://localhost:8000/user/<user-upn-or-object-id>
curl http://localhost:8000/user/<user-upn-or-object-id>/raw
```

## Troubleshooting: Fetching the OIDC Issuer

This step trips people up often enough to deserve its own section.

### Issue 1 — OIDC issuer wasn't enabled on the cluster

```bash
az aks show -g <rg> -n <cluster> --query "oidcIssuerProfile.issuerUrl" -o tsv
```
returns empty, `null`, or the command errors out.

**Cause:** OIDC issuer is a separate feature flag from workload identity —
enabling one doesn't auto-enable the other. If your cluster was created
before you added workload identity, or `--enable-oidc-issuer` was
skipped/typo'd, this field simply won't exist yet.

**Fix:**
```bash
az aks update -g <rg> -n <cluster> --enable-oidc-issuer --enable-workload-identity
```
Then re-run the `az aks show` query. Allow a minute or two after the update
completes — the issuer URL can take a short time to populate even after the
CLI command returns success.

**Verify it's actually set** before moving on:
```bash
az aks show -g <rg> -n <cluster> --query "oidcIssuerProfile.enabled"
```
Should return `true`. If it returns `false` or `null`, the update didn't
take — re-check the resource group/cluster name and re-run.

### Issue 2 — Federated credential rejected the issuer format

```
az ad app federated-credential create ...
```
fails, or succeeds but token exchange later fails with something like
`AADSTS70021` / invalid issuer errors.

**Cause:** the `issuer` field in the federated credential must **exactly**
match the AKS OIDC issuer URL — including the trailing slash. A common
mistake is capturing the URL without the trailing `/`, or with extra
whitespace/quotes from shell interpolation, so the string that gets sent
doesn't byte-for-byte match what AKS actually issues in tokens.

**Fix — capture and inspect the issuer separately, don't inline it:**
```bash
ISSUER=$(az aks show -g <rg> -n <cluster> --query "oidcIssuerProfile.issuerUrl" -o tsv)
echo "$ISSUER"
```
Confirm it looks like:
```
https://<region>.oic.prod-aks.azure.com/<tenant-id>/<some-guid>/
```
with the **trailing slash present**. If `echo` shows it missing, add it
back manually before using `$ISSUER` in the next command.

Then create the credential using the variable (not a hardcoded paste):
```bash
az ad app federated-credential create \
  --id <YOUR_APP_CLIENT_ID> \
  --parameters '{
    "name": "aks-federated-cred",
    "issuer": "'"$ISSUER"'",
    "subject": "system:serviceaccount:default:graph-reader-sa",
    "audiences": ["api://AzureADTokenExchange"]
  }'
```

**Double-check what actually got saved** (this catches silent mismatches):
```bash
az ad app federated-credential list --id <YOUR_APP_CLIENT_ID>
```
Compare the `issuer` value here character-for-character against `$ISSUER`.

## Common issues

| Symptom | Likely cause |
|---|---|
| `whoami` shows tokens acquired locally but fails in pod | Pod missing `azure.workload.identity/use: "true"` label, or ServiceAccount not attached |
| `403 Forbidden` from Graph | Admin consent not granted, or wrong permission type (delegated instead of application) |
| `AADSTS70021` or federated token errors | Subject in federated credential doesn't exactly match `system:serviceaccount:<namespace>:<sa-name>`, **or** issuer URL mismatch — see [Troubleshooting: Fetching the OIDC Issuer](#troubleshooting-fetching-the-oidc-issuer) |
| `AZURE_CLIENT_ID not set` in `/whoami` | ServiceAccount annotation missing or pod not using that ServiceAccount |
| `oidcIssuerProfile.issuerUrl` returns empty | OIDC issuer feature not enabled on the cluster — see above |

## Populate test data

Most Entra ID tenants — especially dev/test tenants — don't have HR-style
fields (`department`, `jobTitle`, `officeLocation`, `streetAddress`) filled
in by default. In a real org these come from HR sync (Workday, SAP
SuccessFactors → Entra ID provisioning) or Azure AD Connect from on-prem AD.
For a demo, set them yourself on 2-3 test users so the output looks complete.

**Via Azure CLI** (covers job info fields):
```bash
az ad user update --id <user-object-id> \
  --job-title "Software Engineer" \
  --department "Engineering"
```

**Via Entra portal** (covers address/contact fields not exposed by the CLI):
Entra ID → Users → select user → Edit properties → **Contact info** tab
(street address, city, state, postal code, country) and **Job info** tab
(office location, job title, department).

Do this for each test user (e.g. `8cb52acb-...`, `1a8a7053-...`) with
distinct, realistic values — different cities/departments — so the demo
clearly shows per-user variation rather than one hardcoded example.

## Key Concepts

Quick reference for the identity concepts this project relies on.

### What is a Federated Credential?

A trust relationship configured in Entra ID that says: *"if you show me a
valid OIDC token from this specific issuer, for this specific subject, I'll
trust it enough to hand you an Entra access token in exchange."*

No secret or certificate is stored anywhere. AKS's OIDC issuer signs a token
for your pod's service account, and Entra ID verifies that token's signature
against the issuer's public keys before exchanging it for a Graph-scoped
access token. This is what lets the pod authenticate with **zero stored
credentials**.

### Why App Registration first, then Service Principal?

| | App Registration | Service Principal |
|---|---|---|
| What it is | The *definition* of an application — name, requested permissions, redirect URIs, federated credentials | The *instance* of that app that actually exists in your tenant |
| Scope | Global to your Entra ID tenant (like a blueprint/class) | Local to the tenant, can be assigned roles/permissions (like an object instantiated from that class) |
| Created by | `az ad app create` | `az ad sp create` |

`az ad app create` alone does **not** give the app a usable identity in the
directory — `az ad sp create` is what actually instantiates it so it can be
granted Graph permissions, added to groups, or assigned RBAC roles. That's
why both steps are needed, in that order.

### What does Microsoft Graph API do here?

Microsoft Graph is the unified REST API for Microsoft 365 / Entra ID data —
users, groups, mail, calendars, directory info, etc. Once your app has a
valid Entra access token, it calls Graph's `/users/{id}` endpoint to read
that user's profile. The actual "employee, location, address" data lives in
Entra ID's directory — Graph is simply the API surface used to query it.

### Graph Permissions Reference

Both of these are **application permissions** (app-only, no signed-in
user), but scoped differently. Knowing the difference matters once you go
beyond a single user's profile.

| Permission | Scope | Use it for |
|---|---|---|
| `User.Read.All` | Read full profiles of all users — name, job title, department, address, location, etc. | Everything this project currently does |
| `Directory.Read.All` | Broader — users **plus** other directory objects: groups, manager/org chains, devices, roles, service principals | Manager/direct-reports lookups, group membership, org-chart features |

**This project only needs `User.Read.All`.** Add `Directory.Read.All`
only if you extend it to:
- Fetch a user's manager (`/users/{id}/manager`) or direct reports — for
  an org-chart feature
- Read group memberships — e.g. "which team is this person on"
- Query other directory objects beyond individual user profiles

Least-privilege principle applies here the same as anywhere else in Azure —
don't grant `Directory.Read.All` unless a feature actually needs it, since
it's a broader blast radius if the app registration is ever compromised.

## Next steps

- Add OpenTelemetry instrumentation (traces + metrics) around the Graph
  calls — natural fit for your observability work
- Swap `/user/{id}` for `/me` + delegated OBO flow if you want the
  user-facing version of this same idea
- Add response caching (Redis) if you'll be querying the same users
  repeatedly, since Graph has throttling limits
