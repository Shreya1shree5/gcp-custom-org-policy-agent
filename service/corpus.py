"""Grounding data for the generator: which GCP resource types support custom
organization policy constraints, and what fields their REST API representation
actually exposes (i.e. what `resource.<path>` can address in a CEL condition).

This is deliberately NOT a lookup table of requirement -> condition. It only
tells Gemini what fields exist on a resource; Gemini still has to work out
which resource type applies to a given requirement and how to express the
condition itself. See README "How this stays dynamic" for why that split
matters.

SEED SET, NOT A COMPLETE CATALOG: Google's list of resource types supported by
custom org policy constraints has grown over time, and the exact field paths
here reflect each API's general shape from public documentation, not a live
schema pull. Verify against GCP's current "Custom constraints CEL reference"
before trusting generated output for anything beyond this portfolio project,
and extend this list with more entries (same shape) as needed.
"""

import re

CORPUS = [
    {
        "resource_type": "compute.googleapis.com/Instance",
        "display_name": "Compute Engine VM instance",
        "keywords": ["vm", "instance", "compute engine", "compute", "virtual machine", "external ip", "shielded"],
        "fields": [
            {"path": "machineType", "type": "string", "description": "Full machine type URL, e.g. .../machineTypes/e2-medium"},
            {"path": "labels", "type": "map<string,string>", "description": "User-assigned labels"},
            {"path": "shieldedInstanceConfig.enableSecureBoot", "type": "bool", "description": "Whether Secure Boot is enabled"},
            {"path": "networkInterfaces", "type": "list", "description": "Each entry has .accessConfigs (list) — a non-empty accessConfigs list means the NIC has an external IP"},
            {"path": "serviceAccounts", "type": "list", "description": "Each entry has .email and .scopes (list of OAuth scope strings)"},
        ],
    },
    {
        "resource_type": "sqladmin.googleapis.com/Instance",
        "display_name": "Cloud SQL database instance",
        "keywords": ["cloud sql", "sql", "database", "mysql", "postgres", "ssl", "backup"],
        "fields": [
            {"path": "settings.ipConfiguration.requireSsl", "type": "bool", "description": "Whether SSL/TLS is required for connections"},
            {"path": "settings.ipConfiguration.authorizedNetworks", "type": "list", "description": "Each entry has .value, a CIDR range allowed to connect"},
            {"path": "settings.backupConfiguration.enabled", "type": "bool", "description": "Whether automated backups are enabled"},
            {"path": "settings.tier", "type": "string", "description": "Machine tier, e.g. db-f1-micro"},
        ],
    },
    {
        "resource_type": "storage.googleapis.com/Bucket",
        "display_name": "Cloud Storage bucket",
        "keywords": ["bucket", "storage", "gcs", "cloud storage", "versioning", "public"],
        "fields": [
            {"path": "iamConfiguration.uniformBucketLevelAccess.enabled", "type": "bool", "description": "Whether uniform bucket-level access is enforced"},
            {"path": "iamConfiguration.publicAccessPrevention", "type": "string", "description": "'inherited' or 'enforced'"},
            {"path": "versioning.enabled", "type": "bool", "description": "Whether object versioning is on"},
            {"path": "labels", "type": "map<string,string>", "description": "User-assigned labels"},
        ],
    },
    {
        "resource_type": "container.googleapis.com/Cluster",
        "display_name": "GKE cluster",
        "keywords": ["gke", "kubernetes", "cluster", "node pool", "private cluster", "binary authorization"],
        "fields": [
            {"path": "privateClusterConfig.enablePrivateNodes", "type": "bool", "description": "Whether nodes only get internal IPs"},
            {"path": "masterAuthorizedNetworksConfig.enabled", "type": "bool", "description": "Whether master authorized networks are restricted"},
            {"path": "binaryAuthorization.evaluationMode", "type": "string", "description": "e.g. DISABLED or PROJECT_SINGLETON_POLICY_ENFORCE"},
            {"path": "resourceLabels", "type": "map<string,string>", "description": "User-assigned labels"},
        ],
    },
    {
        "resource_type": "iam.googleapis.com/ServiceAccountKey",
        "display_name": "IAM service account key",
        "keywords": ["service account key", "iam", "key", "credentials", "user-managed key"],
        "fields": [
            {"path": "keyType", "type": "string", "description": "USER_MANAGED or SYSTEM_MANAGED"},
            {"path": "keyAlgorithm", "type": "string", "description": "e.g. KEY_ALG_RSA_2048"},
        ],
    },
    {
        "resource_type": "run.googleapis.com/Service",
        "display_name": "Cloud Run service",
        "keywords": ["cloud run", "run service", "ingress", "container", "serverless"],
        "fields": [
            {"path": "template.containers", "type": "list", "description": "Each entry has .resources.limits (map<string,string>, e.g. cpu/memory)"},
            {"path": "template.scaling.maxInstanceCount", "type": "int", "description": "Max instance count for autoscaling"},
            {"path": "ingress", "type": "string", "description": "e.g. INGRESS_TRAFFIC_ALL or INGRESS_TRAFFIC_INTERNAL_ONLY"},
        ],
    },
]


def retrieve(requirement: str, top_n: int = 3) -> list[dict]:
    """Keyword-overlap retrieval — intentionally simple (no vector DB) since
    the corpus is small. The point isn't retrieval sophistication, it's that
    Gemini only ever sees field *schemas* here, never a pre-paired condition,
    so it still has to reason out the CEL expression itself.
    """
    req_words = set(re.findall(r"[a-z0-9]+", requirement.lower()))
    scored = []
    for entry in CORPUS:
        haystack = " ".join([entry["resource_type"], entry["display_name"], *entry["keywords"]])
        entry_words = set(re.findall(r"[a-z0-9]+", haystack.lower()))
        score = len(req_words & entry_words)
        if score > 0:
            scored.append((score, entry))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [entry for _, entry in scored[:top_n]]


def format_context(entries: list[dict]) -> str:
    if not entries:
        return (
            "(No corpus entry matched keywords in this requirement. Reason from general "
            "knowledge of the GCP resource's REST API shape, but flag in the description "
            "if you are not confident a referenced field actually exists.)"
        )
    blocks = []
    for entry in entries:
        field_lines = "\n".join(
            f"  - resource.{f['path']} ({f['type']}): {f['description']}" for f in entry["fields"]
        )
        blocks.append(f"{entry['resource_type']} — {entry['display_name']}:\n{field_lines}")
    return "\n\n".join(blocks)
