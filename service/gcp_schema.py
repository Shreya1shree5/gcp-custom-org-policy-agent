"""Live GCP resource schema lookups, backed by Google's public Discovery API
(no auth required - these are the same documents `gcloud`/client libraries
use to know each API's shape). This replaces a hand-maintained corpus: Gemini
calls these as tools and decides for itself what to look up, instead of
Python deciding in advance what context it gets to see.

Verified live against the real API while building this (Cloud SQL's
discovery doc, 137 schemas, confirmed real field names like
IpConfiguration.requireSsl) - see the project's session notes / README for
what that check turned up, including a mismatch between the resource type
name a human might guess ("Instance") and the real schema name
("DatabaseInstance") that's exactly the class of error this is meant to catch.
"""

import requests

DISCOVERY_DIRECTORY_URL = "https://www.googleapis.com/discovery/v1/apis"

# Per-process cache - discovery documents change rarely, and every request
# to this Cloud Run instance re-exploring the same service shouldn't re-fetch
# it. Not shared across instances/restarts; fine for this project's scale.
_DOC_CACHE: dict[str, dict] = {}


def _fetch_discovery_doc(service: str) -> dict:
    if service in _DOC_CACHE:
        return _DOC_CACHE[service]

    directory_resp = requests.get(
        DISCOVERY_DIRECTORY_URL, params={"name": service, "preferred": "true"}, timeout=15
    )
    directory_resp.raise_for_status()
    items = directory_resp.json().get("items", [])
    if not items:
        raise ValueError(f"no discovery entry found for service {service!r}")

    doc_resp = requests.get(items[0]["discoveryRestUrl"], timeout=15)
    doc_resp.raise_for_status()
    doc = doc_resp.json()
    _DOC_CACHE[service] = doc
    return doc


def list_resource_schemas(service: str) -> dict:
    """Tool function: every real resource schema name defined by a GCP API."""
    try:
        doc = _fetch_discovery_doc(service)
    except (requests.RequestException, ValueError) as e:
        return {"error": str(e)}
    return {"schemas": sorted(doc.get("schemas", {}).keys())}


def get_schema_fields(service: str, schema_name: str) -> dict:
    """Tool function: real field names/types/descriptions for one schema.

    Fields that are themselves objects come back with a "nested_schema" name
    - the caller (Gemini) can call this again with that name to go deeper,
    which is how arbitrarily nested fields (settings.ipConfiguration.requireSsl)
    get explored without this module needing to flatten every schema upfront.
    """
    try:
        doc = _fetch_discovery_doc(service)
    except (requests.RequestException, ValueError) as e:
        return {"error": str(e)}

    schema = doc.get("schemas", {}).get(schema_name)
    if schema is None:
        return {"error": f"no schema named {schema_name!r} in {service}'s discovery document"}

    fields = {}
    for name, spec in schema.get("properties", {}).items():
        entry = {"type": spec.get("type", "object")}
        if "description" in spec:
            entry["description"] = spec["description"]
        if "$ref" in spec:
            entry["nested_schema"] = spec["$ref"]
        if spec.get("type") == "array" and "items" in spec:
            items = spec["items"]
            entry["item_type"] = items.get("$ref", items.get("type", "unknown"))
        fields[name] = entry

    return {"fields": fields}
