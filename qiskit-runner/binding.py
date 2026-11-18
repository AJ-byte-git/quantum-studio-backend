"""
binding — the one parameter binder every analysis op uses (V2 spec §7, "F4")
============================================================================

``bind_parameters(qc, values)`` is the generalised ``inspector._bind`` of V2-F1.
``circuit_analyzer.analyze()`` calls it for ``/simulate``, ``/statevector``,
``/noise`` and ``/optimize``; ``/inspect``, ``/observable`` and ``/sweep`` call
it themselves (they need the *unbound* circuit first, to map source lines).

Rules
-----
- Parameters are the circuit's free ``Parameter`` objects in Qiskit's order
  (``qc.parameters``: sorted by name, ``ParameterVector`` elements by index).
  ``/extract`` lists them as ``parameters: [{ name }]`` in that same order.
- ``values`` maps a parameter *name* to a number. A circuit without
  parameters is returned as is. Names the circuit does not use are ignored.
- Every parameter needs a value: missing ones raise 422 ``UNBOUND_PARAMETERS``
  with exactly the missing names in ``parameters`` (at most
  ``MAX_PARAMETER_NAMES``; the message lists the first ``NAMES_IN_MESSAGE``).
- ``values`` is validated by ``app.py`` (finite numbers only → 400
  ``VALIDATION_ERROR``); ``bind_parameters`` converts with ``float()``.
- Binding keeps the instructions and their order (``assign_parameters`` on a
  copy), so ``sandbox.instruction_lines`` of the unbound circuit still lines
  up with the bound one.
"""

from sandbox import SandboxError

MAX_PARAMETER_NAMES = 1000   # names returned with UNBOUND_PARAMETERS
NAMES_IN_MESSAGE = 10        # names listed in the UNBOUND_PARAMETERS message


def parameter_names(qc) -> list:
    """The circuit's parameter names in Qiskit's order (what ``/extract`` reports)."""
    return [p.name for p in qc.parameters]


def _unbound_error(missing: list) -> SandboxError:
    shown = ", ".join(missing[:NAMES_IN_MESSAGE])
    if len(missing) > NAMES_IN_MESSAGE:
        shown += f" and {len(missing) - NAMES_IN_MESSAGE} more"
    return SandboxError(
        "UNBOUND_PARAMETERS",
        f"This circuit has unbound parameters: {shown}",
        parameters=missing[:MAX_PARAMETER_NAMES],
    )


def bind_parameters(qc, values, keep=()):
    """
    *qc* with every parameter bound from *values* (name → number), or *qc*
    itself if it has none (see the module doc). *keep* names parameters that
    stay free (``/sweep`` binds the swept one itself, point by point): they
    need no value and are left in the result.
    """
    params = list(qc.parameters)
    if not params:
        return qc
    values = values if isinstance(values, dict) else {}
    keep = set(keep)
    wanted = [p for p in params if p.name not in keep]
    missing = [p.name for p in wanted if p.name not in values]
    if missing:
        raise _unbound_error(missing)
    if not wanted:
        return qc
    return qc.assign_parameters({p: float(values[p.name]) for p in wanted}, inplace=False)


def bind_parameters_many(circuits, values):
    """
    Every circuit of *circuits* bound from the same *values* (the same name gets the
    same number in each: ``/equivalence``, V2-F6). A circuit without parameters is
    returned as is. If values are missing, ONE ``UNBOUND_PARAMETERS`` error lists the
    missing names of all the circuits together (first circuit's order, then new names).
    """
    values = values if isinstance(values, dict) else {}
    missing = []
    for qc in circuits:
        for p in qc.parameters:
            if p.name not in values and p.name not in missing:
                missing.append(p.name)
    if missing:
        raise _unbound_error(missing)
    return [bind_parameters(qc, values) for qc in circuits]
