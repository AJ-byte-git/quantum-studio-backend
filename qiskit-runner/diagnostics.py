"""
diagnostics — quantum lint rules for /extract  (V2 spec §6, "F3")
==================================================================

``run_diagnostics()`` checks one extracted circuit and returns a list of::

    { "rule": str, "severity": "error"|"warning"|"info",
      "message": str, "line": int | None, "qubits": [int] }

It runs after the user's code has run, on the circuit object, in one linear
pass: the circuit (including the bodies of ``if_else`` / ``for_loop`` /
``while_loop`` / ``switch_case`` / ``box`` blocks, nested to any depth) is
turned into a small tree once (``_build_tree``), and every rule reads that
tree. Nothing about the circuit or the other /extract fields changes.

How to add a rule
-----------------
1. Write one function ``def my_rule(ctx): ...`` and register it::

       @rule("my-rule", "warning")
       def my_rule(ctx):
           for node in ctx.walk_flat():            # leaf operations, program order
               if node.name == "h" and ...:
                   ctx.report(node.line, f"{ctx.qname(node.qubits[0])} ...", node.qubits)

   Rules that depend on *order* (something happened before something else)
   should use ``ctx.flow(...)`` instead of ``walk_flat``: it follows if/else
   branches, loops and switch cases, so the rule needs no control-flow code.
2. Add its cases to ``test_diagnostics.py``: at least one program that triggers
   it and one that must not (the test file checks that every registered rule has both).
3. Document the id in BACKEND_ARCHITECTURE.md and in the ``package.json``
   description of ``quantumStudio.diagnostics.disabledRules``.

A rule that raises is skipped (never fails an extraction). Messages are plain
English, at most ~80 characters, and name qubits ``q0`` / clbits ``c0`` (or
``reg[i]`` for a register with another name).
"""

from qiskit.circuit import ClassicalRegister, Clbit, ControlFlowOp

try:  # location of these helpers in Qiskit 2.x
    from qiskit.circuit.controlflow import condition_resources, node_resources
except ImportError:  # pragma: no cover — older layout
    from qiskit.circuit.controlflow._builder_utils import condition_resources, node_resources

DEPTH_WARNING = 50   # same threshold as the V1 Monitor card

# Operations that are not "gates" for the order-dependent rules.
_PASSIVE = frozenset({"barrier", "delay", "break_loop", "continue_loop"})
_FLOW_KIND = {"if_else": "if", "switch_case": "switch", "for_loop": "for",
              "while_loop": "while", "box": "box"}

RULES: list = []   # [(id, severity, function)] in registration order


def rule(rule_id: str, severity: str):
    """Register a rule function ``fn(ctx)`` under *rule_id*."""
    def register(fn):
        RULES.append((rule_id, severity, fn))
        return fn
    return register


# ─────────────────────────────────────────────────────────────────────────────
# The tree the rules read
# ─────────────────────────────────────────────────────────────────────────────

class Node:
    """
    One operation. Qubit / clbit numbers are indices in the *outer* circuit,
    also inside control-flow bodies.

    name    operation name (``"h"``, ``"measure"``, ``"if_else"`` …)
    kind    ``None`` for a plain operation, else ``"if"|"switch"|"for"|"while"|"box"``
    line    1-based source line, or ``None``; inside a body without a known
            line, the line of the enclosing block
    reads   clbit indices this node reads (a condition / switch target / store)
    scope   clbit indices read by the conditions of every enclosing block
    blocks  ``kind`` nodes only: one list of Nodes per block of the operation
    count   ``for`` nodes only: number of iterations, or ``None`` if unknown
    """
    __slots__ = ("name", "kind", "qubits", "clbits", "line", "reads", "scope", "blocks", "count")

    def __init__(self, name, kind, qubits, clbits, line, reads, scope, blocks=None, count=None):
        self.name, self.kind, self.qubits, self.clbits = name, kind, qubits, clbits
        self.line, self.reads, self.scope, self.blocks, self.count = line, reads, scope, blocks, count


def _bits_of(resources, cmap) -> tuple:
    """Outer clbit indices named by a ``condition_resources`` / ``node_resources`` result."""
    out = []
    for bit in resources.clbits:
        i = cmap.get(bit)
        if i is not None:
            out.append(i)
    for reg in resources.cregs:
        for bit in reg:
            i = cmap.get(bit)
            if i is not None:
                out.append(i)
    return tuple(out)


def _condition_bits(op, cmap) -> tuple:
    """Clbits an ``if_else`` / ``while_loop`` condition or a ``switch_case`` target reads."""
    try:
        if op.name == "switch_case":
            target = op.target
            if isinstance(target, Clbit):
                i = cmap.get(target)
                return () if i is None else (i,)
            if isinstance(target, ClassicalRegister):
                return tuple(cmap[b] for b in target if b in cmap)
            return _bits_of(node_resources(target), cmap)   # a classical expression
        condition = getattr(op, "condition", None)
        if condition is None:
            return ()
        return _bits_of(condition_resources(condition), cmap)
    except Exception:  # noqa: BLE001 — an unusual condition: no known reads
        return ()


def _build_tree(qc, lines, qmap, cmap, scope, fallback) -> list:
    nodes = []
    n_lines = len(lines) if lines else 0
    for i, inst in enumerate(qc.data):
        op = inst.operation
        entry = lines[i] if i < n_lines else None
        line = entry["line"] if entry else fallback
        qubits = tuple(qmap[q] for q in inst.qubits)
        clbits = tuple(cmap[c] for c in inst.clbits)
        kind = _FLOW_KIND.get(op.name) if isinstance(op, ControlFlowOp) else None
        if kind is None:
            reads = ()
            if op.name == "store":
                try:
                    reads = _bits_of(node_resources(op.rvalue), cmap)
                except Exception:  # noqa: BLE001
                    pass
            nodes.append(Node(op.name, None, qubits, clbits, line, reads, scope))
            continue
        reads = _condition_bits(op, cmap)
        inner = scope | frozenset(reads) if reads else scope
        bodies = entry.get("bodyLines") if entry else None
        blocks = []
        for b, block in enumerate(op.blocks):
            qm = {bq: qmap[oq] for bq, oq in zip(block.qubits, inst.qubits)}
            cm = {bc: cmap[oc] for bc, oc in zip(block.clbits, inst.clbits)}
            body_lines = bodies[b] if bodies and b < len(bodies) else None
            blocks.append(_build_tree(block, body_lines, qm, cm, inner, line))
        count = None
        if kind == "for":
            try:
                count = len(op.params[0])
            except Exception:  # noqa: BLE001
                pass
        nodes.append(Node(op.name, kind, qubits, clbits, line, reads, scope, blocks, count))
    return nodes


class Context:
    """What a rule gets: the tree, naming helpers, ``report`` and the two walkers."""

    def __init__(self, qc, stats, lines, creation_line):
        self.qc = qc
        self.stats = stats
        self.creation_line = creation_line
        qmap = {q: i for i, q in enumerate(qc.qubits)}
        cmap = {c: i for i, c in enumerate(qc.clbits)}
        self.tree = _build_tree(qc, lines, qmap, cmap, frozenset(), None)
        self._names: dict = {}
        self._findings: list = []
        self._seen: set = set()
        self._rule = None

    # ── reporting ────────────────────────────────────────────────────────────
    def report(self, line, message, qubits=()):
        key = (self._rule, line, message)
        if key in self._seen:   # a loop body is visited twice
            return
        self._seen.add(key)
        self._findings.append((self._rule, line, message, sorted(set(qubits))))

    # ── names ────────────────────────────────────────────────────────────────
    def qname(self, i: int) -> str:
        return self._bit_name(self.qc.qubits, i, "q", self.qc.find_bit)

    def cname(self, i: int) -> str:
        return self._bit_name(self.qc.clbits, i, "c", self.qc.find_bit)

    def _bit_name(self, bits, i, default, find_bit):
        key = (default, i)
        name = self._names.get(key)
        if name is None:
            regs = find_bit(bits[i]).registers
            if regs:
                reg, index = regs[0]
                name = f"{default}{index}" if reg.name == default else f"{reg.name}[{index}]"
            else:
                name = f"{default}{i}"
            self._names[key] = name
        return name

    # ── walkers ──────────────────────────────────────────────────────────────
    def walk_flat(self):
        """Every plain operation, in program order, ignoring branch structure."""
        def visit(nodes):
            for n in nodes:
                if n.kind is None:
                    yield n
                else:
                    for block in n.blocks:
                        yield from visit(block)
        return visit(self.tree)

    def flow(self, state, on_op, on_read=None, merge=None, copy=None):
        """
        Run a state machine over the program, following control flow.

        ``on_op(state, node)`` is called for every plain operation and
        ``on_read(state, node)`` where a node reads clbits (a condition, a
        switch target, a store). ``state`` is changed in place by the
        callbacks. ``copy(state)`` and ``merge([states])`` (default: dict
        intersection) say how branches split and join: the state after an
        ``if`` is the merge of the state after each branch (with the entry
        state for a missing ``else``), after a loop the merge of "ran" and
        "did not run". A ``for`` loop with more than one iteration is walked
        twice, so something that happens in one iteration is seen by the next.
        """
        copy = copy or dict
        merge = merge or _intersect

        def walk(nodes, st):
            for n in nodes:
                if n.kind is None:
                    if n.reads and on_read:
                        on_read(st, n)
                    on_op(st, n)
                    continue
                if n.reads and on_read:
                    on_read(st, n)
                if n.kind == "box":
                    st = walk(n.blocks[0], st)
                elif n.kind in ("if", "switch"):
                    outs = [walk(block, copy(st)) for block in n.blocks]
                    if n.kind == "switch" or len(n.blocks) == 1:
                        outs.append(st)         # no `else` / no matching case
                    st = merge(outs)
                elif n.kind == "for":
                    once = walk(n.blocks[0], copy(st))
                    if n.count is None or n.count > 1:
                        once = walk(n.blocks[0], copy(once))
                    st = once if n.count else merge([once, st])
                else:  # while: the condition is read again after every pass
                    once = walk(n.blocks[0], copy(st))
                    if n.reads and on_read:
                        on_read(once, n)
                    st = merge([once, st])
            return st

        return walk(self.tree, state)


def _intersect(states: list) -> dict:
    """Keep what holds on every path; where the values differ, keep the first."""
    first = states[0]
    return {k: v for k, v in first.items() if all(k in s for s in states[1:])}


def _union_bits(states: list) -> dict:
    """Like ``_intersect``, but the value is the union of the clbit sets."""
    first = states[0]
    return {k: frozenset().union(*(s[k] for s in states)) for k in first
            if all(k in s for s in states[1:])}


# ─────────────────────────────────────────────────────────────────────────────
# Rules
# ─────────────────────────────────────────────────────────────────────────────

@rule("gate-after-measure", "warning")
def gate_after_measure(ctx):
    """A gate acts on a qubit that was measured and not reset since."""
    def on_op(state, n):
        if n.name in _PASSIVE or n.name.startswith("save_"):
            return
        if n.name == "measure":
            for q in n.qubits:
                state[q] = frozenset(n.clbits)
        elif n.name == "reset":
            for q in n.qubits:
                state.pop(q, None)
        else:
            for q in n.qubits:
                bits = state.pop(q, None)
                # Feed-forward (`if c: x(q)` after measuring q into c) is the
                # standard way to reset a qubit: not a mistake.
                if bits is not None and not (bits & n.scope):
                    ctx.report(n.line, f"{ctx.qname(q)} is used after measurement", [q])
    ctx.flow({}, on_op, merge=_union_bits)


@rule("clbit-overwritten", "warning")
def clbit_overwritten(ctx):
    """A clbit is measured into again before anything read the first result."""
    def on_op(state, n):
        if n.name == "measure":
            for c, q in zip(n.clbits, n.qubits):
                if c in state:
                    ctx.report(n.line, f"{ctx.cname(c)} is overwritten before it is read", [q])
                state[c] = n.line

    def on_read(state, n):
        for c in n.reads:
            state.pop(c, None)
    ctx.flow({}, on_op, on_read)


@rule("measure-untouched", "info")
def measure_untouched(ctx):
    """A qubit is measured, but no gate ever acts on it: the result is always 0."""
    acted, first = set(), {}
    for n in ctx.walk_flat():
        if n.name == "measure":
            for q in n.qubits:
                first.setdefault(q, n.line)
        elif n.name not in _PASSIVE and n.name != "reset":
            acted.update(n.qubits)
    for q, line in first.items():
        if q not in acted:
            ctx.report(line, f"{ctx.qname(q)} is measured but never acted on (always 0)", [q])


@rule("unused-qubit", "info")
def unused_qubit(ctx):
    """No operation touches a qubit (barriers ignored). Text as in V1."""
    unused = ctx.stats["unusedQubits"]
    if unused:
        text = (f"Qubit {unused[0]} unused" if len(unused) == 1
                else "Qubits " + ", ".join(map(str, unused)) + " unused")
        ctx.report(ctx.creation_line, text, unused)


@rule("depth", "info")
def depth(ctx):
    """Depth above DEPTH_WARNING. Text as in V1."""
    d = ctx.stats["depth"]
    if d > DEPTH_WARNING:
        ctx.report(ctx.creation_line, f"Depth {d} — may be slow to simulate", [])


# ── LintQ analyses (arXiv 2310.00718) taken for V2 ───────────────────────────

@rule("double-measure", "info")
def double_measure(ctx):
    """LintQ DoubleMeas: a qubit is measured again with nothing in between (into other clbits)."""
    def on_op(state, n):
        if n.name in _PASSIVE:
            return
        if n.name == "measure":
            for q in n.qubits:
                bits = state.get(q)
                if bits is not None and bits != frozenset(n.clbits):
                    ctx.report(n.line, f"{ctx.qname(q)} is measured twice in a row", [q])
                state[q] = frozenset(n.clbits)
        else:
            for q in n.qubits:
                state.pop(q, None)
    ctx.flow({}, on_op, merge=_union_bits)


@rule("measure-all-extra-register", "info")
def measure_all_extra_register(ctx):
    """LintQ MeasAllAbuse: measure_all() adds a register next to existing classical bits."""
    qc = ctx.qc
    meas = next((r for r in qc.cregs if r.name == "meas"), None)
    if meas is None or qc.num_clbits <= len(meas):
        return
    index = {qc.find_bit(b).index for b in meas}
    for n in ctx.walk_flat():
        if n.name == "measure" and index.intersection(n.clbits):
            others = qc.num_clbits - len(meas)
            ctx.report(n.line, f"measure_all() adds a new register next to {others} existing "
                       f"classical {'bit' if others == 1 else 'bits'}", n.qubits)
            return


@rule("condition-without-measure", "warning")
def condition_without_measure(ctx):
    """LintQ CondWoMeas: a condition reads a clbit that nothing measured before."""
    def on_op(state, n):
        if n.name == "measure":
            state.update(dict.fromkeys(n.clbits, True))
        elif n.name == "store":
            state.update(dict.fromkeys(n.clbits, True))

    def on_read(state, n):
        # `while c == 0:` with a body that measures into c is the repeat-until-success
        # pattern: the first test reads the bit's initial value on purpose.
        loop_writes = _measured_clbits(n.blocks[0]) if n.kind == "while" else ()
        for c in n.reads:
            if c not in state and c not in loop_writes:
                ctx.report(n.line, f"Condition reads {ctx.cname(c)}, but no measurement wrote it", [])
                state[c] = True   # once per bit

    ctx.flow({}, on_op, on_read, merge=_may)


def _measured_clbits(nodes) -> set:
    """Clbits any measure in *nodes* (including nested blocks) writes."""
    out = set()
    for n in nodes:
        if n.kind is None:
            if n.name == "measure":
                out.update(n.clbits)
        else:
            for block in n.blocks:
                out |= _measured_clbits(block)
    return out


def _may(states: list) -> dict:
    """"Possibly written": the union of what any path wrote."""
    out = {}
    for s in states:
        out.update(s)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────

def run_diagnostics(qc, stats, lines, creation_line, disabled=()) -> list:
    """Run every registered rule on *qc*; see the module docstring for the result shape."""
    ctx = Context(qc, stats, lines, creation_line)
    severity = {}
    for rule_id, sev, fn in RULES:
        if rule_id in disabled:
            continue
        severity[rule_id] = sev
        ctx._rule = rule_id
        try:
            fn(ctx)
        except Exception:  # noqa: BLE001 — a broken rule never fails the extraction
            continue
    order = {rule_id: i for i, (rule_id, _s, _f) in enumerate(RULES)}
    ctx._findings.sort(key=lambda f: (f[1] is None, f[1] or 0, order[f[0]]))
    return [
        {"rule": r, "severity": severity[r], "message": m, "line": line, "qubits": qubits}
        for r, line, m, qubits in ctx._findings
    ]
