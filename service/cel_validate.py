"""CEL compile/evaluate, shared by two callers that both need to know "does
this condition trigger on this resource": check_condition() proves a
generated condition discriminates its own synthetic example fixtures (the
gate between "Gemini produced JSON that parses" and "a file gets written"),
and service/asset_inventory.py runs the identical interpreter against real
Cloud Asset Inventory data to count how many existing resources would
actually violate the policy. Same evaluator either way — a synthetic fixture
and a real asset's resource.data are both just JSON shaped like the
resource's REST API representation, which is exactly what `resource.` binds
to in CEL.

API usage verified directly against cel-python 0.5.0 (env.compile / env.program
/ program.evaluate(activation), celpy.json_to_cel, celpy.CELParseError,
celpy.CELEvalError) before writing this module — re-check against whatever
version requirements.txt resolves to if celpy's API has since moved.
"""

import celpy

# GCP's own limit on a custom constraint's condition string. Cheap and
# deterministic to check locally instead of finding out from a rejected API
# call later. https://cloud.google.com/resource-manager/docs/organization-policy/creating-managing-custom-constraints
MAX_CONDITION_LENGTH = 1000


class ValidationError(Exception):
    pass


def compile_condition(condition: str):
    """Parses and compiles a CEL condition once, returning a program that
    evaluate_condition() can run against any number of resource payloads.
    """
    if len(condition) > MAX_CONDITION_LENGTH:
        raise ValidationError(
            f"condition is {len(condition)} characters, over GCP's {MAX_CONDITION_LENGTH}-"
            f"character limit for custom constraints. Shorten it."
        )

    env = celpy.Environment()
    try:
        ast = env.compile(condition)
        return env.program(ast)
    except celpy.CELParseError as e:
        raise ValidationError(f"CEL condition failed to parse: {e}") from e


def evaluate_condition(program, resource_data: dict, label: str = "resource") -> bool:
    try:
        activation = {"resource": celpy.json_to_cel(resource_data)}
        return bool(program.evaluate(activation))
    except celpy.CELEvalError as e:
        raise ValidationError(
            f"CEL condition failed to evaluate against the {label}: {e}"
        ) from e


def check_condition(
    condition: str,
    action_type: str,
    compliant_fixture: dict,
    noncompliant_fixture: dict,
) -> None:
    """Raises ValidationError with a specific, model-readable reason on any
    failure. Returns None (silently) if the condition and both fixtures are
    self-consistent.
    """
    program = compile_condition(condition)

    compliant_result = evaluate_condition(program, compliant_fixture, "compliant fixture")
    noncompliant_result = evaluate_condition(program, noncompliant_fixture, "noncompliant fixture")

    # The condition is the trigger for action_type, per GCP custom constraint
    # semantics: DENY means "condition true -> request blocked", so the
    # compliant fixture must evaluate false and the noncompliant one true.
    # ALLOW inverts that — condition true is what's permitted.
    if action_type == "DENY":
        expected_compliant, expected_noncompliant = False, True
    elif action_type == "ALLOW":
        expected_compliant, expected_noncompliant = True, False
    else:
        raise ValidationError(f"Unknown action_type {action_type!r} — expected ALLOW or DENY")

    if compliant_result != expected_compliant:
        raise ValidationError(
            f"compliant_fixture_json evaluated the condition to {compliant_result}, "
            f"but action_type={action_type} requires {expected_compliant} for a compliant "
            f"resource. Either the condition or compliant_fixture_json is wrong."
        )
    if noncompliant_result != expected_noncompliant:
        raise ValidationError(
            f"noncompliant_fixture_json evaluated the condition to {noncompliant_result}, "
            f"but action_type={action_type} requires {expected_noncompliant} for a "
            f"noncompliant resource. Either the condition or noncompliant_fixture_json is wrong."
        )
