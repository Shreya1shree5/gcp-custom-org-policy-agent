"""Custom Org Policy Generator — turns a plain-English requirement into a GCP
custom organization policy constraint (a CEL condition against a real
resource's API fields), proves the condition actually discriminates a
compliant vs. non-compliant example with a real CEL interpreter, and only
then renders Terraform. Gemini's own claim that a condition is correct is
never trusted by itself — see cel_validate.py.

Resource-schema grounding is a function-calling loop, not a fixed prefetch:
Gemini gets list_resource_schemas/get_schema_fields (gcp_schema.py, backed by
Google's live public Discovery API) as tools and decides for itself which
service/schema/field to look up, same shape as query_costs in
gcp-cost-finops-agent. That's a deliberate choice over stuffing retrieved
context into one prompt - the model drives its own exploration instead of
only ever seeing what a Python retrieval step guessed was relevant.

Deliberately NOT wired to auto-apply anything: this only returns files for
scripts/generate_and_open_pr.py to commit and open as a PR for human review.
"""

import json
import os
import re
import time

from fastapi import FastAPI, Header, HTTPException
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel

import asset_inventory
import cel_validate
import gcp_schema

PROJECT_ID = os.environ["GCP_PROJECT_ID"]
# "global" on purpose - see gcp-iac-review-agent's README for why some Gemini
# model versions are only served from the global Vertex AI endpoint.
LOCATION = os.environ.get("GCP_LOCATION", "global")
MODEL_NAME = os.environ.get("GEMINI_MODEL", "gemini-3.6-flash")
GENERATE_TOKEN = os.environ["GENERATE_TOKEN"]

# 1 initial attempt + this many retries, each fed the specific CEL/parse
# error from the previous attempt - same bounded-retry shape as the
# self-healing-ci-agent project, applied to validation instead of test output.
MAX_RETRIES = 2

# Separate budget for schema-exploration tool calls within a single attempt -
# stops a confused model from list/get-ing forever instead of ever committing
# to an answer. If exhausted, one final untooled call forces a best-effort
# answer with whatever's been gathered so far.
MAX_TOOL_CALLS = 6

# Same Vertex AI requests-per-minute quota wall gcp-self-healing-ci-agent's
# llm.py already had to handle on new/low-usage GCP projects - the tool-
# calling loop here makes it worse than a single-shot call would, since one
# /generate request can trigger several sequential Gemini calls. Kept modest
# (not self-healing-ci-agent's 5-retry/20s-base batch-job tuning) since this
# is a synchronous HTTP request with a real client waiting, not a background
# job - deploy/main.tf's Cloud Run timeout is raised accordingly, but there's
# still a ceiling on how long any one request can reasonably block.
GEMINI_MAX_RETRIES = 4
GEMINI_BACKOFF_BASE_SECONDS = 8

REQUIRED_KEYS = [
    "name",
    "display_name",
    "description",
    "condition",
    "action_type",
    "method_types",
    "resource_types",
    "compliant_resource_hcl",
    "noncompliant_resource_hcl",
    "compliant_fixture_json",
    "noncompliant_fixture_json",
]

AVAILABLE_FUNCTIONS = {
    "list_resource_schemas": gcp_schema.list_resource_schemas,
    "get_schema_fields": gcp_schema.get_schema_fields,
}

TOOLS = types.Tool(
    function_declarations=[
        types.FunctionDeclaration(
            name="list_resource_schemas",
            description=(
                "List every real resource schema name defined by a GCP API, fetched live "
                "from Google's public Discovery API (not memorized). Use this to see real "
                "candidate resource types for a service before deciding which one applies."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "service": {
                        "type": "string",
                        "description": "The GCP API's discovery name, e.g. 'sqladmin' (Cloud SQL), 'compute' (Compute Engine), 'storage' (Cloud Storage), 'container' (GKE), 'run' (Cloud Run), 'iam'.",
                    },
                },
                "required": ["service"],
            },
        ),
        types.FunctionDeclaration(
            name="get_schema_fields",
            description=(
                "Get the real field names, types, and descriptions for one resource schema, "
                "fetched live from the same Discovery document. Fields that are themselves "
                "objects come back with a nested_schema name you can look up the same way."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "service": {"type": "string", "description": "Same service name used in list_resource_schemas."},
                    "schema_name": {"type": "string", "description": "One of the exact names returned by list_resource_schemas."},
                },
                "required": ["service", "schema_name"],
            },
        ),
    ]
)

client = genai.Client(vertexai=True, project=PROJECT_ID, location=LOCATION)

app = FastAPI(title="Custom Org Policy Generator")

PROMPT_TEMPLATE = """You are translating a plain-English organization policy requirement into a
GCP custom organization policy constraint, expressed as a CEL condition
against a real GCP resource's API representation.

Requirement: __REQUIREMENT__

You have two tools to explore GCP's real, live API schemas before answering -
use them as needed:
- list_resource_schemas(service): every real resource schema name for a GCP API.
- get_schema_fields(service, schema_name): real field names/types/descriptions
  for one schema. A field with a nested_schema value is itself an object you
  can look up the same way to go deeper (e.g. Settings -> ipConfiguration's
  nested_schema "IpConfiguration" -> its requireSsl field).

Decide which service and resource type actually apply to the requirement,
explore its real fields with these tools until you're confident, then stop
calling tools and respond with JSON only (no markdown fences), in exactly
this shape:
{
  "name": "custom.someCamelCaseName",
  "display_name": "short human title",
  "description": "one or two sentences explaining what this blocks or requires",
  "action_type": "ALLOW or DENY",
  "condition": "a CEL expression using resource.<field path>",
  "method_types": ["CREATE", "UPDATE"],
  "resource_types": ["service.googleapis.com/ResourceType"],
  "compliant_resource_hcl": "a complete example Terraform resource block, using real provider attribute names, that satisfies this policy",
  "noncompliant_resource_hcl": "a complete example Terraform resource block, using real provider attribute names, that violates this policy",
  "compliant_fixture_json": {"...": "a plain JSON object shaped like the resource's REST API representation - exactly what resource. binds to in CEL - matching the compliant example"},
  "noncompliant_fixture_json": {"...": "the same shape, matching the noncompliant example"}
}

Rules:
- "condition" must be valid CEL syntax evaluated against a variable named `resource`,
  and under 1000 characters (GCP's own limit for custom constraints).
- action_type DENY means: if condition evaluates true, the request is blocked.
  action_type ALLOW means: if condition evaluates true, the request is permitted.
- compliant_fixture_json / noncompliant_fixture_json must be actual JSON objects (not
  strings), and must genuinely differ on whichever field(s) "condition" references.
- Only reference fields you actually confirmed with get_schema_fields - don't guess a
  field name, and note in "description" if a field you used is documented as deprecated.
"""

RETRY_SUFFIX = """

Your previous attempt failed validation with this specific error:
__ERROR__

Your previous JSON output was:
__PREVIOUS_JSON__

Produce a corrected, complete JSON object in the exact same shape that fixes this
specific problem (re-explore schemas with your tools if needed). Do not just
restate the same output.
"""

FORCE_FINAL_ANSWER_NOTE = (
    "You've used your schema-exploration budget for this attempt. Stop calling tools and "
    "respond now with the final JSON object only, using the best information you've "
    "gathered so far."
)


def build_prompt(requirement: str, error: str | None, previous_raw: str | None) -> str:
    prompt = PROMPT_TEMPLATE.replace("__REQUIREMENT__", requirement)
    if error:
        suffix = RETRY_SUFFIX.replace("__ERROR__", error).replace("__PREVIOUS_JSON__", previous_raw or "")
        prompt += suffix
    return prompt


def strip_json_fences(text: str) -> str:
    """Without response_mime_type=application/json (incompatible with tools
    in the same call - see explore_and_generate), nothing mechanically stops
    Gemini from wrapping its final answer in a ```json fence despite being
    asked not to. Defensive, not load-bearing when it doesn't.
    """
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _call_gemini(contents: list, config: types.GenerateContentConfig | None = None):
    kwargs = {"model": MODEL_NAME, "contents": contents}
    if config is not None:
        kwargs["config"] = config

    for attempt in range(1, GEMINI_MAX_RETRIES + 1):
        try:
            return client.models.generate_content(**kwargs)
        except genai_errors.ClientError as e:
            is_quota_error = "RESOURCE_EXHAUSTED" in str(e)
            if not is_quota_error or attempt == GEMINI_MAX_RETRIES:
                raise
            wait = GEMINI_BACKOFF_BASE_SECONDS * attempt
            print(f"  quota hit (attempt {attempt}/{GEMINI_MAX_RETRIES}), backing off {wait}s...")
            time.sleep(wait)
    raise RuntimeError("unreachable")


def explore_and_generate(prompt: str) -> str:
    """Runs the tool-calling loop until Gemini stops requesting function
    calls and returns final text, executing each requested call for real
    against gcp_schema.py's live Discovery API lookups. Assumes at most one
    function call per turn (same simplification gcp-cost-finops-agent makes).
    """
    contents = [types.Content(role="user", parts=[types.Part(text=prompt)])]

    for _ in range(MAX_TOOL_CALLS):
        response = _call_gemini(contents, config=types.GenerateContentConfig(tools=[TOOLS]))
        candidate_content = response.candidates[0].content
        part = candidate_content.parts[0]

        if not part.function_call:
            return response.text

        fn = part.function_call
        result = AVAILABLE_FUNCTIONS[fn.name](**dict(fn.args))

        contents.append(candidate_content)
        contents.append(
            types.Content(
                role="function",
                parts=[types.Part.from_function_response(name=fn.name, response=result)],
            )
        )

    contents.append(types.Content(role="user", parts=[types.Part(text=FORCE_FINAL_ANSWER_NOTE)]))
    final = _call_gemini(contents)
    return final.text


def generate_constraint(requirement: str) -> dict:
    error = None
    previous_raw = None
    for attempt in range(1, MAX_RETRIES + 2):
        prompt = build_prompt(requirement, error, previous_raw)
        raw = explore_and_generate(prompt)
        previous_raw = raw

        try:
            data = json.loads(strip_json_fences(raw))
        except json.JSONDecodeError as e:
            error = f"Your final response was not valid JSON: {e}"
            continue

        missing = [k for k in REQUIRED_KEYS if k not in data]
        if missing:
            error = f"Your JSON was missing required keys: {missing}"
            continue

        try:
            cel_validate.check_condition(
                data["condition"],
                data["action_type"],
                data["compliant_fixture_json"],
                data["noncompliant_fixture_json"],
            )
        except cel_validate.ValidationError as e:
            error = str(e)
            continue

        return data

    raise HTTPException(
        status_code=502,
        detail=f"Could not produce a validated policy after {MAX_RETRIES + 1} attempts. Last error: {error}",
    )


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _hcl_list(items: list[str]) -> str:
    return ", ".join(f'"{_esc(i)}"' for i in items)


CONSTRAINT_TEMPLATE = """resource "google_org_policy_custom_constraint" "generated" {
  name           = "__NAME__"
  parent         = "organizations/${var.org_id}"
  display_name   = "__DISPLAY_NAME__"
  description    = "__DESCRIPTION__"
  condition      = "__CONDITION__"
  action_type    = "__ACTION_TYPE__"
  method_types   = [__METHOD_TYPES__]
  resource_types = [__RESOURCE_TYPES__]
}

resource "google_org_policy_policy" "generated" {
  name   = "organizations/${var.org_id}/policies/__NAME__"
  parent = "organizations/${var.org_id}"

  spec {
    rules {
      enforce = "TRUE"
    }
  }

  depends_on = [google_org_policy_custom_constraint.generated]
}
"""


def render_constraint_hcl(data: dict) -> str:
    return (
        CONSTRAINT_TEMPLATE.replace("__NAME__", _esc(data["name"]))
        .replace("__DISPLAY_NAME__", _esc(data["display_name"]))
        .replace("__DESCRIPTION__", _esc(data["description"]))
        .replace("__CONDITION__", _esc(data["condition"]))
        .replace("__ACTION_TYPE__", _esc(data["action_type"]))
        .replace("__METHOD_TYPES__", _hcl_list(data["method_types"]))
        .replace("__RESOURCE_TYPES__", _hcl_list(data["resource_types"]))
    )


def render_fixtures_hcl(data: dict) -> str:
    header = (
        f"# test_fixtures.tf - generated to validate {data['name']}\n"
        "#\n"
        "# Both examples' underlying field values (compliant_fixture_json /\n"
        "# noncompliant_fixture_json in the generator's response) were evaluated\n"
        "# against the CEL condition above with a real interpreter before this file\n"
        "# was written. The HCL below is a human-readable rendering of those same\n"
        "# examples - double check it actually matches the validated fixture shape\n"
        "# before merging; Terraform attribute names and the API's CEL field paths\n"
        "# don't always spell identically (e.g. require_ssl vs requireSsl).\n\n"
    )
    return header + data["compliant_resource_hcl"].rstrip() + "\n\n" + data["noncompliant_resource_hcl"].rstrip() + "\n"


class GenerateRequest(BaseModel):
    requirement: str


class GenerateResponse(BaseModel):
    name: str
    action_type: str
    resource_types: list[str]
    condition: str
    constraint_hcl: str
    fixtures_hcl: str


@app.post("/generate", response_model=GenerateResponse)
def generate(req: GenerateRequest, x_generate_token: str = Header(...)):
    if x_generate_token != GENERATE_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid generate token")
    if not req.requirement.strip():
        raise HTTPException(status_code=400, detail="requirement must not be empty")

    data = generate_constraint(req.requirement)
    return GenerateResponse(
        name=data["name"],
        action_type=data["action_type"],
        resource_types=data["resource_types"],
        condition=data["condition"],
        constraint_hcl=render_constraint_hcl(data),
        fixtures_hcl=render_fixtures_hcl(data),
    )


class ImpactRequest(BaseModel):
    condition: str
    action_type: str
    resource_types: list[str]
    # Defaults to this project if omitted - most callers won't have a real
    # GCP Organization to scope to (see README), but "organizations/<id>" or
    # "folders/<id>" both work here if you do.
    scope: str | None = None


class ImpactResponse(BaseModel):
    scope: str
    total_checked: int
    violating_count: int
    violating_resource_names: list[str]
    errors: list[str]


@app.post("/impact-analysis", response_model=ImpactResponse)
def impact_analysis(req: ImpactRequest, x_generate_token: str = Header(...)):
    """Dry-run: how many resources that already exist would violate this
    policy if it were enforced today. Reuses cel_validate's interpreter
    against real Cloud Asset Inventory data instead of Gemini's synthetic
    fixtures - see asset_inventory.py. Requires roles/cloudasset.viewer on
    this service's own service account (deploy/main.tf); a fresh deploy
    without that grant will surface as an entry in the response's "errors"
    list per resource type, not a 500 - see check_impact's docstring.
    """
    if x_generate_token != GENERATE_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid generate token")

    scope = req.scope or f"projects/{PROJECT_ID}"
    try:
        result = asset_inventory.check_impact(req.condition, req.action_type, req.resource_types, scope)
    except cel_validate.ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return ImpactResponse(**result)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}
