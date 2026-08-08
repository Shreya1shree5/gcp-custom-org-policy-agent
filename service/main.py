"""Custom Org Policy Generator — turns a plain-English requirement into a GCP
custom organization policy constraint (a CEL condition against a real
resource's API fields), proves the condition actually discriminates a
compliant vs. non-compliant example with a real CEL interpreter, and only
then renders Terraform. Gemini's own claim that a condition is correct is
never trusted by itself — see cel_validate.py.

Deliberately NOT wired to auto-apply anything: this only returns files for
scripts/generate_and_open_pr.py to commit and open as a PR for human review.
"""

import json
import os

from fastapi import FastAPI, Header, HTTPException
from google import genai
from google.genai import types
from pydantic import BaseModel

import cel_validate
import corpus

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

client = genai.Client(vertexai=True, project=PROJECT_ID, location=LOCATION)

app = FastAPI(title="Custom Org Policy Generator")

PROMPT_TEMPLATE = """You are translating a plain-English organization policy requirement into a
GCP custom organization policy constraint, expressed as a CEL condition
against a real GCP resource's API representation.

Requirement: __REQUIREMENT__

Possibly-relevant resource schemas (retrieved by keyword match against the
requirement - you are not restricted to these, and none of them come paired
with a pre-written condition or example; you must work out which resource
type actually applies and write the CEL condition yourself):

__CONTEXT__

Respond with JSON only, in exactly this shape:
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
- "condition" must be valid CEL syntax evaluated against a variable named `resource`.
- action_type DENY means: if condition evaluates true, the request is blocked.
  action_type ALLOW means: if condition evaluates true, the request is permitted.
- compliant_fixture_json / noncompliant_fixture_json must be actual JSON objects (not
  strings), and must genuinely differ on whichever field(s) "condition" references.
- Don't reference a field you're not reasonably confident is real on that resource
  type's API representation - if you're relying on the schemas above, use their exact paths.
"""

RETRY_SUFFIX = """

Your previous attempt failed validation with this specific error:
__ERROR__

Your previous JSON output was:
__PREVIOUS_JSON__

Produce a corrected, complete JSON object in the exact same shape that fixes this
specific problem. Do not just restate the same output.
"""


def build_prompt(requirement: str, context: str, error: str | None, previous_raw: str | None) -> str:
    prompt = PROMPT_TEMPLATE.replace("__REQUIREMENT__", requirement).replace("__CONTEXT__", context)
    if error:
        suffix = RETRY_SUFFIX.replace("__ERROR__", error).replace("__PREVIOUS_JSON__", previous_raw or "")
        prompt += suffix
    return prompt


def generate_constraint(requirement: str) -> dict:
    context = corpus.format_context(corpus.retrieve(requirement))

    error = None
    previous_raw = None
    for attempt in range(1, MAX_RETRIES + 2):
        prompt = build_prompt(requirement, context, error, previous_raw)
        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        previous_raw = response.text

        try:
            data = json.loads(response.text)
        except json.JSONDecodeError as e:
            error = f"Your response was not valid JSON: {e}"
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
        constraint_hcl=render_constraint_hcl(data),
        fixtures_hcl=render_fixtures_hcl(data),
    )


@app.get("/healthz")
def healthz():
    return {"status": "ok"}
