"""Proves a generated CEL condition actually discriminates its own example
fixtures, using a real CEL interpreter (cel-python) instead of trusting
Gemini's self-report. This is the gate between "Gemini produced JSON that
parses" and "a file gets written."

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


def _evaluate(program, fixture: dict, label: str) -> bool:
    try:
        activation = {"resource": celpy.json_to_cel(fixture)}
        return bool(program.evaluate(activation))
    except celpy.CELEvalError as e:
        raise ValidationError(
            f"CEL condition failed to evaluate against the {label} fixture: {e}"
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
    if len(condition) > MAX_CONDITION_LENGTH:
        raise ValidationError(
            f"condition is {len(condition)} characters, over GCP's {MAX_CONDITION_LENGTH}-"
            f"character limit for custom constraints. Shorten it."
        )

    env = celpy.Environment()
    try:
        ast = env.compile(condition)
        program = env.program(ast)
    except celpy.CELParseError as e:
        raise ValidationError(f"CEL condition failed to parse: {e}") from e

    compliant_result = _evaluate(program, compliant_fixture, "compliant")
    noncompliant_result = _evaluate(program, noncompliant_fixture, "noncompliant")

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
