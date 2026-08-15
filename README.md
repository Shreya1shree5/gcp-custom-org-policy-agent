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
        Gemini gets two tools (types.Tool in main.py) backed by
        gcp_schema.py's LIVE calls to Google's public Discovery API:
          - list_resource_schemas(service)
          - get_schema_fields(service, schema_name)
        and decides FOR ITSELF, across as many calls as it needs (max 6),
        which service/resource/field actually apply — nothing is prefetched
        or handed to it in advance (see "Where the AI actually is" below)
                    │
                    ▼
        Once confident, Gemini stops calling tools and returns the CEL
        condition + action_type + a compliant/non-compliant example
                    │
                    ▼
        service/cel_validate.py: compiles the condition with a real CEL
        interpreter (cel-python) and evaluates it against both examples
                    │
        ┌───────────┴───────────┐
   discriminates correctly   doesn't (or fails to parse)
        │                         │
   render Terraform          feed the specific error back to Gemini,
   (custom_constraint.tf +   retry (max 2, each re-running the full
    test_fixtures.tf)        explore-then-generate loop) — give up with a
        │                    clear error if still failing
        ▼
scripts/generate_and_open_pr.py commits both files under
generated-policies/<slug>/, then optionally calls two more things before
opening the PR (both additive - neither blocks the PR if unavailable):
  - POST /impact-analysis on this same service: how many resources that
    already EXIST would violate this policy today (service/asset_inventory.py,
    via Cloud Asset Inventory)
  - gcp-iac-review-agent's already-deployed service, for a second AI opinion
                    │
                    ▼
         PR opened — never auto-merged
```

`service/` — FastAPI app on Cloud Run exposing `POST /generate` and `POST /impact-analysis`.
`deploy/` — Terraform that provisions it (Cloud Run + service account with `roles/aiplatform.user`
and `roles/cloudasset.viewer` + Artifact Registry). `scripts/` — calls the deployed service and
turns its response into a PR, reusing the git/GitHub-API pattern from `gcp-self-healing-ci-agent`.
`generated-policies/` — where output lands; empty until the workflow runs.

## Where the AI actually is (and where it isn't)

`gcp_schema.py`'s Discovery API calls are plain HTTP — that part is retrieval, not AI, same as
a vector-DB lookup in any RAG system isn't AI either. What makes this a real generation problem
rather than a scraper with extra steps:

- **Deciding what to look up at all.** Nothing tells Gemini which of GCP's ~100+ services or
  which of a service's ~100+ real schema names (Cloud SQL alone has 137) applies to a free-text
  requirement — it has to figure that out and drive its own exploration via the tool calls,
  the same pattern `query_costs` uses in `gcp-cost-finops-agent`, just applied to schema
  discovery instead of a BigQuery lookup.
- **Composing the condition.** Real GCP field names are often deeply nested and non-obviously
  related to plain-English phrasing ("require SSL" → `settings.ipConfiguration.requireSsl`,
  three levels deep, out of dozens of sibling fields) — turning that into syntactically and
  semantically correct CEL is generation, not lookup.
- **Self-correction.** On a validation failure, the specific CEL/logic error is fed back and
  Gemini re-explores and rewrites — not a blind retry of the same output.

What's deliberately *not* AI: the CEL evaluation (`cel_validate.py`, a real interpreter), the
Discovery fetches (`gcp_schema.py`, plain HTTP), the Terraform rendering (string templates), and
the PR mechanics (`scripts/`). Keeping those mechanical instead of asking Gemini to "evaluate
whether this condition is correct" is the actual point — the same split every other project in
this series makes between "the one decision that needs language understanding" and everything
around it that a computer already does more reliably.

One thing this doesn't fully close: a live discovery lookup catching a hallucinated field name
verified the field *exists*, but a wrong condition **logic** built from real fields still only
gets caught by `cel_validate.py`'s self-consistency check against Gemini's own fixtures — there's
no independent ground truth for "is this actually what the requirement meant." That's exactly
why this only ever opens a PR for a human to read, never applies anything.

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

Or test `/impact-analysis` directly, once the `roles/cloudasset.viewer` grant from a redeploy
has landed:

```bash
curl -s -X POST "<service_url>/impact-analysis" \
  -H "X-Generate-Token: $GENERATE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"condition": "resource.settings.ipConfiguration.requireSsl == false", "action_type": "DENY", "resource_types": ["sqladmin.googleapis.com/Instance"]}'
```

Note this repo's root `variables.tf` declares `org_id` (referenced as `var.org_id` by every
generated constraint) so `generated-policies/` is real, `terraform validate`-able Terraform on
its own — a repo that already has its own `org_id` variable wouldn't need that root file.

## Impact analysis: how many existing resources would this break

Before a `DENY` policy gets enforced org-wide, the obvious question is "how many resources that
already exist are already non-compliant" — turning it on without knowing that can immediately
flag (or in a stricter setup, block updates to) things nobody planned to touch. `POST
/impact-analysis` answers this with a real dry run against **Cloud Asset Inventory**, not a
guess: it fetches every existing resource of the policy's `resource_types`, evaluates the exact
same generated CEL condition against each one's real API representation, and counts how many
would violate it.

This deliberately isn't a second "match a resource against a policy" engine — an Asset
Inventory entry's `resource.data` field is the same REST-API-shaped JSON that `resource.` already
binds to in CEL, which is exactly what `cel_validate.py`'s interpreter already evaluates fixtures
against. `service/asset_inventory.py` reuses that same interpreter (`compile_condition`/
`evaluate_condition`) unmodified, just pointed at real data instead of Gemini's synthetic
examples — see that module's docstring.

`scripts/generate_and_open_pr.py` calls this automatically after `/generate` and folds an
"Impact if enforced today" section into the PR — no separate configuration needed, since it's
the same service and token as `/generate` (unlike the `iac-review-agent` composition below,
which is a genuinely separate deployment). It degrades the same way, though: a fresh deploy
without the `roles/cloudasset.viewer` grant, or no Organization/project access to scan, shows up
as an entry in that section's error notes, not a blocked PR.

**Scope**: defaults to `projects/<this project>` — most accounts don't have a real GCP
Organization to grant org-level roles on (see the note in the one-time setup section). Pass a
`scope` field in the `/impact-analysis` request body (`"organizations/<id>"` or
`"folders/<id>"`) if you do have real Organization access and want org-wide numbers instead.

## Composing with gcp-iac-review-agent (optional)

`scripts/generate_and_open_pr.py` can call `gcp-iac-review-agent`'s already-deployed Cloud Run
service for a second AI opinion, folded straight into the PR body under its own heading, before
a human ever looks at it. It's entirely optional and additive — leave it unconfigured and
`generate_and_open_pr.py`'s `get_review()` just returns `None` silently; a configured-but-failing
review degrades the same way (a warning, not a crash) rather than blocking the actual deliverable.

To turn it on, deploy `gcp-iac-review-agent` (see that project's README) and add two more values
to *this* repo's `Settings > Secrets and variables > Actions`:

**Variables**: `REVIEW_AGENT_URL` — that project's `service_url` output.
**Secrets**: `REVIEW_TOKEN` — the token it was deployed with.

This is deliberately **not** a second GitHub Actions workflow triggered on `pull_request:
paths: generated-policies/**`, even though that sounds like the more obvious design — two things
rule it out:

1. A PR opened via the default `GITHUB_TOKEN` (what `gh_api.create_pull_request` uses) does not
   trigger other `pull_request`-triggered workflows in the same repo — GitHub suppresses that
   specifically to prevent recursive workflow chains. A second workflow file would have looked
   correct and simply never fired, the same class of silent failure as this project's own
   workflow-discovery issue during initial setup.
2. Getting `gcp-iac-review-agent` a real `terraform plan` to review would need actual GCP
   credentials in that second workflow (verified locally while building this: even a plan for a
   brand-new resource with no existing state requires the `google` provider to authenticate —
   it doesn't only need credentials on refresh). Instead, the generated HCL is sent to
   `iac-review-agent`'s `/review` endpoint directly as the "plan" text — its prompt doesn't
   require the input to literally be `terraform plan` output, and Gemini reviews a raw resource
   block just as well.

## Known rough edges

- **JSON mode and function calling don't combine.** Vertex AI's Gemini API doesn't support
  `response_mime_type="application/json"` in the same call as `tools` — JSON mode forces
  text-only output with no `function_call` parts. So exploration turns run in plain-text mode
  with tools enabled, and the final answer is requested as JSON via explicit prompt instruction
  instead of enforced response format, then parsed defensively (`strip_json_fences`) since
  nothing mechanically stops a stray ```` ```json ```` fence. Re-verify this constraint against
  whatever `google-genai` version `requirements.txt` resolves to — it wasn't tested against a
  live Vertex AI call in this environment (no GCP credentials available while building this),
  only the Discovery API calls in `gcp_schema.py` were.
- **Live dependency on googleapis.com's Discovery API being reachable** from wherever Cloud Run
  runs — no local fallback if it's down. It's Google's own infrastructure serving its own API
  metadata, so this is a low-risk dependency, but it's a new one this design takes on that the
  static-corpus version didn't have.
- **`/impact-analysis` was verified against the real `google-cloud-asset` library's API shape
  (request/response field names, and specifically the `MessageToDict(asset._pb.resource.data)`
  pattern for pulling `resource.data` out as a plain dict — the more obvious `asset.resource.data`
  access instead returns a proto-plus wrapper object `celpy.json_to_cel` can't use) and against
  fake `Asset` objects covering DENY/ALLOW counting and per-resource-type failure handling — but
  never against a real Cloud Asset Inventory response**, since building this had no live GCP
  credentials available. The violation-counting logic is proven; whether real CAI responses match
  the shape assumed here in every case is not.
- **`asset_inventory.py` caps evaluation at `MAX_ASSETS_PER_TYPE` (500) per resource type** and
  broadly catches any exception per resource type (permission errors, a type with zero assets,
  network issues) so one bad type doesn't block reporting results for the others — real, but
  means a genuine misconfiguration (e.g. the IAM role never got granted) surfaces as a quiet
  entry in the PR's error notes rather than something you're forced to notice.
- **Cost/latency**: worst case is `(MAX_RETRIES + 1) × (MAX_TOOL_CALLS + 1)` ≈ 21 Gemini calls
  for one `/generate` request if it keeps failing validation and exploring right up to budget
  each time. Fine for a demo; worth tightening (e.g. a shared exploration budget across retries
  instead of a fresh one each time) before real use.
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
