# Custom Org Policy Generator

Give it a plain-English requirement ("require SSL on all Cloud SQL instances"), and Gemini
(via Vertex AI) writes a GCP **custom organization policy constraint** — a CEL condition
against a real resource's API fields — along with a compliant and a non-compliant example
resource. Before anything is written to disk, a real CEL interpreter evaluates the condition
against both examples and confirms it actually discriminates them correctly. Only then does
the agent open a PR. It never applies anything to a real organization.

## Why custom constraints, not predefined ones

GCP's ~200 *predefined* org policy constraints (`compute.vmExternalIpAccess` and friends) are
a fixed enum — Gemini already knows most of them, so generating one is closer to a lookup than
real generation. **Custom** constraints are the opposite: you write your own CEL expression
against an arbitrary resource's fields, so producing one requires the model to actually reason
about a specific resource's schema and a condition that matches the stated requirement. That's
also why a wrong one is genuinely risky — an overly broad `DENY` condition can block resource
creation org-wide — which is the real justification for "propose via PR, never auto-apply,"
not just caution for its own sake.

## Architecture

```
User requirement (workflow_dispatch input, or POST /generate directly)
                    │
                    ▼
        service/corpus.py: keyword-match retrieval against a small seed
        corpus of GCP resource types + their CEL-addressable fields
                    │
                    ▼
        Gemini decides: which resource_type applies, and writes the CEL
        condition + action_type + a compliant/non-compliant example itself
        (the corpus supplies field SCHEMAS only, never a paired condition —
        see "How this stays dynamic" below)
                    │
                    ▼
        service/cel_validate.py: compiles the condition with a real CEL
        interpreter (cel-python) and evaluates it against both examples
                    │
        ┌───────────┴───────────┐
   discriminates correctly   doesn't (or fails to parse)
        │                         │
   render Terraform          feed the specific error back to Gemini,
   (custom_constraint.tf +   retry (max 2), then give up with a clear
    test_fixtures.tf)        error if still failing
        │
        ▼
scripts/generate_and_open_pr.py commits both files under
generated-policies/<slug>/ and opens a PR — never auto-merged
```

`service/` — FastAPI app on Cloud Run exposing `POST /generate`. `deploy/` — Terraform that
provisions it (Cloud Run + service account with just `roles/aiplatform.user` + Artifact
Registry). `scripts/` — calls the deployed service and turns its response into a PR, reusing
the git/GitHub-API pattern from `gcp-self-healing-ci-agent`. `generated-policies/` — where
output lands; empty until the workflow runs.

## How this stays dynamic (not a lookup table)

The obvious way to build this wrong: hardcode `{resource_type: known-good condition}` pairs
and have Gemini pick one. That's a switch statement wearing an LLM costume, and it can never
handle a requirement outside the mapping. Instead:

- `service/corpus.py` holds only **field schemas** (`resource.settings.ipConfiguration.requireSsl`
  is a `bool`, etc.) — never a condition paired with a use case.
- Gemini has to decide which resource type even applies to the requirement, then compose the
  CEL expression itself. Try a requirement whose resource/field combo isn't a common example in
  GCP's own docs (a GKE node pool taint, a Cloud Run concurrency limit) and check whether it
  still reasons out a plausible condition instead of defaulting to whatever's in the corpus.
- The thing that's actually checked mechanically is the **condition's logic**, via
  `cel_validate.py` — not "does this look like a known-good answer."

## One-time setup

Same overall pattern as `gcp-iac-review-agent` — see that project's README for the full Cloud
Shell / Terraform / Cloud Build walkthrough if you need a refresher. Rough outline here:

```bash
export PROJECT_ID="YOUR_PROJECT_ID"
export REGION="us-central1"

# 1. Create the Artifact Registry repo + enable APIs
cd deploy
terraform init
gcloud services enable cloudresourcemanager.googleapis.com
terraform apply \
  -target=google_project_service.artifactregistry \
  -target=google_artifact_registry_repository.generator_agent \
  -var="project_id=$PROJECT_ID" \
  -var="image=placeholder" \
  -var="generate_token=changeme"

# 2. Build and push via Cloud Build (sidesteps local Docker->Artifact
#    Registry networking issues, same reasoning as the IaC Review Agent)
gcloud services enable cloudbuild.googleapis.com
export PROJECT_NUMBER=$(gcloud projects describe $PROJECT_ID --format='value(projectNumber)')
gcloud projects add-iam-policy-binding $PROJECT_ID \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/artifactregistry.writer"
gcloud projects add-iam-policy-binding $PROJECT_ID \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/logging.logWriter"

cd ../service
gcloud builds submit --tag ${REGION}-docker.pkg.dev/${PROJECT_ID}/custom-org-policy-agent/app:latest .

# 3. Deploy the Cloud Run service
export GENERATE_TOKEN=$(openssl rand -hex 32)
echo "SAVE THIS TOKEN: $GENERATE_TOKEN"

cd ../deploy
terraform apply \
  -var="project_id=$PROJECT_ID" \
  -var="image=${REGION}-docker.pkg.dev/${PROJECT_ID}/custom-org-policy-agent/app:latest" \
  -var="generate_token=$GENERATE_TOKEN"

terraform output service_url   # save this
```

Push this repo to GitHub, then under `Settings > Secrets and variables > Actions`:

**Variables**: `GENERATE_AGENT_URL` — the `service_url` output above.
**Secrets**: `GENERATE_TOKEN` — the same value used when deploying.

## Test it

From the Actions tab, run **Generate Custom Org Policy** manually and fill in a requirement,
e.g. *"require SSL on all Cloud SQL instances"*. Within a minute or two you should get a PR
adding `generated-policies/require-ssl-on-all-cloud-sql-instances/custom_constraint.tf` and
`test_fixtures.tf`.

You can also call the service directly without the workflow:

```bash
curl -s -X POST "<service_url>/generate" \
  -H "X-Generate-Token: $GENERATE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"requirement": "block Compute instances with an external IP outside the sandbox folder"}'
```

Note this repo's root `variables.tf` declares `org_id` (referenced as `var.org_id` by every
generated constraint) so `generated-policies/` is real, `terraform validate`-able Terraform on
its own — a repo that already has its own `org_id` variable wouldn't need that root file.

## Shipping this as a tool for other agents

`POST /generate` is the actual integration surface — everything else (the workflow, the PR
script) is one caller. `gcp-iac-review-agent` could call this service directly and hand the
PR it opens straight to that reviewer for a second opinion before a human ever looks at it,
without either project needing to change.

## Known rough edges

- **Corpus is a seed set, not a catalog** (see `service/corpus.py`'s header) — six resource
  types with field paths from general API knowledge, not a live schema pull. Expand it, and
  verify field paths against GCP's current "Custom constraints CEL reference" before trusting
  output for anything beyond this project.
- **Example HCL vs. validated JSON fixture can drift.** The CEL interpreter only checks
  `compliant_fixture_json` / `noncompliant_fixture_json` (the JSON shape `resource.` actually
  binds to) — the human-readable `compliant_resource_hcl` / `noncompliant_resource_hcl` blocks
  in `test_fixtures.tf` are Gemini's separate rendering of the same intent, and Terraform
  attribute names don't always spell identically to the underlying API's CEL field paths
  (`require_ssl` vs `requireSsl`). Confirm they actually describe the same resource before
  merging — the comment at the top of every generated `test_fixtures.tf` says the same.
- **ALLOW/DENY fixture semantics** (`cel_validate.py`) assume: DENY + condition-true = blocked,
  ALLOW + condition-true = permitted. That's the standard reading of GCP's custom constraint
  `action_type`, but double-check it against live behavior before relying on it for anything
  beyond fixture validation here.
- Shared-secret (`X-Generate-Token`) + `allUsers` invoker — same MVP tradeoff as the other
  agents in this series, same fix (restrict `roles/run.invoker` to a real principal).
- No quota-backoff retry on the Vertex AI call itself (unlike `gcp-self-healing-ci-agent`'s
  batch job) — this is a synchronous request/response API like the FinOps and IaC Review
  agents, so a transient quota error just surfaces as a 500. Worth adding if this sees real use.
