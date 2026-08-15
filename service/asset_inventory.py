"""Checks how many EXISTING GCP resources would violate a generated policy,
using Cloud Asset Inventory - a "what would happen if we turned this on"
dry run, meant to run before anyone decides to merge/enforce a generated
constraint. Deliberately reuses cel_validate.py's interpreter unmodified: an
Asset's resource.data field is the same REST-API-shaped JSON as the
synthetic fixtures cel_validate.py already evaluates against, so this isn't
a separate "match a resource against a policy" engine - it's the exact same
CEL evaluator pointed at real data instead of Gemini's own examples.

API usage (ListAssetsRequest fields, ContentType.RESOURCE, and critically
the MessageToDict(asset._pb.resource.data) pattern for pulling resource.data
out as a plain dict - the obvious asset.resource.data access instead returns
a proto-plus MapComposite wrapper, not something celpy.json_to_cel can use)
verified against the real installed google-cloud-asset library before
writing this module, the same way gcp_schema.py's Discovery API shape and
cel_validate.py's celpy calls were verified earlier in this project.
"""

from google.cloud import asset_v1
from google.protobuf.json_format import MessageToDict

import cel_validate

# Hard cap on how many assets of a single type this will actually evaluate,
# regardless of how many exist - this is a dry-run summary for a PR, not a
# full compliance audit. Without a cap, one /impact-analysis call against a
# resource type with tens of thousands of assets could turn into an
# unbounded scan.
MAX_ASSETS_PER_TYPE = 500


def _is_violation(condition_result: bool, action_type: str) -> bool:
    # Same DENY/ALLOW reading as cel_validate.check_condition's fixture
    # semantics: DENY + condition true = blocked (a violation if it already
    # exists); ALLOW + condition false = not permitted (also a violation).
    return condition_result if action_type == "DENY" else not condition_result


def check_impact(condition: str, action_type: str, resource_types: list[str], scope: str) -> dict:
    """Never raises for a scanning problem on an individual resource type
    (no permission on that type, that type has zero assets, etc.) - those
    are collected in "errors" and returned, not thrown, so one bad resource
    type doesn't block reporting results for the others. Only a genuinely
    bad condition (fails to even compile) raises, via cel_validate directly.
    """
    program = cel_validate.compile_condition(condition)
    client = asset_v1.AssetServiceClient()

    total_checked = 0
    violating_names: list[str] = []
    errors: list[str] = []

    for asset_type in resource_types:
        try:
            request = asset_v1.ListAssetsRequest(
                parent=scope,
                asset_types=[asset_type],
                content_type=asset_v1.ContentType.RESOURCE,
            )
            checked_for_type = 0
            for asset in client.list_assets(request=request):
                if checked_for_type >= MAX_ASSETS_PER_TYPE:
                    break
                checked_for_type += 1
                total_checked += 1

                # Deliberately no "skip if resource.data looks empty" guard
                # here: an empty/sparse Struct is exactly what a resource
                # with an unset optional field looks like, which is often
                # the precise thing a policy like "must set X" is checking
                # for (e.g. via CEL's has() macro) - filtering those out
                # would silently hide the violations this is meant to find.
                try:
                    resource_data = MessageToDict(asset._pb.resource.data)
                    result = cel_validate.evaluate_condition(program, resource_data, asset.name)
                except cel_validate.ValidationError:
                    continue  # condition references a field this particular asset doesn't carry

                if _is_violation(result, action_type):
                    violating_names.append(asset.name)
        except Exception as e:
            errors.append(f"{asset_type}: {e}")

    return {
        "scope": scope,
        "total_checked": total_checked,
        "violating_count": len(violating_names),
        "violating_resource_names": violating_names[:20],
        "errors": errors,
    }
