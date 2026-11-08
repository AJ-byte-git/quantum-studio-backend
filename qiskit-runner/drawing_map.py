"""
drawing_map — which characters of Qiskit's text drawing belong to which instruction
====================================================================================

Used by ``circuit_extractor.py`` for the ``drawingMap`` field of ``/extract``
(V2 spec §5, "F2"). ``draw_with_map(qc)`` returns the same text as
``str(qc.draw(output="text"))`` together with::

    [ { "index": i, "spans": [ { "row", "colStart", "colEnd" }, ... ] }, ... ]

- ``index``    the instruction's position in ``qc.data``
- ``row``      0-based line of the text drawing (``textDraw.split("\\n")``)
- ``colStart`` / ``colEnd``  0-based, end-exclusive offsets in that line, in
  code points (Python string indices; a JavaScript reader should index
  ``Array.from(line)``, not UTF-16 units)

How it works (Qiskit 2.6.2, qiskit/visualization/circuit/text.py)
-----------------------------------------------------------------
The text drawer turns the circuit into *layers* (columns). Each layer holds
one ``DrawElement`` per wire; every element of a layer is padded to the same
width, and each wire is three rows (top, mid, bot), the bot row of one wire
sharing a row with the top row of the next when ``should_compress`` says so.
Folding splits the layers into groups that are drawn one below the other.

Nothing is re-implemented: the ``TextDrawing`` *instance* gets thin wrappers
that only observe, so the text is exactly what Qiskit draws:

- ``_node_to_gate`` / ``add_control_flow``: which elements each top-level
  node created (a control-flow op owns every element of the layers it adds:
  its boxes and the gates of its body);
- ``draw_wires``: the wires of each fold group;
- ``should_compress``: which wire boundaries share a row.

Columns are the summed widths of the layers before an element; rows follow
from the compression decisions. Each owned element contributes the part of
its rows that it draws (the layer padding is left out), and the rows of
wires a multi-wire gate only passes through contribute the connector.
Nodes are matched to ``qc.data`` per qubit, in order, and checked by name,
qubits and clbits. If any check fails the map is ``None``: wrong spans are
never returned.
"""

from collections import deque

# Characters trimmed from the ends of a span: blanks and the bare wires.
_PADDING = " "
_WIRE_CHARS = " ─═"


class _Recorder:
    """Observes one ``TextDrawing`` while it renders."""

    def __init__(self, drawing):
        self.drawing = drawing
        self.cls = type(drawing)
        self.ok = True
        self.owner: dict = {}     # id(element) -> (element, top-level node)
        self.groups: list = []    # (wires, compress decisions, line count) per fold group
        self._decisions = None
        self._depth = 0
        drawing.build_layers = self._build_layers
        drawing._node_to_gate = self._node_to_gate
        drawing.add_control_flow = self._add_control_flow
        drawing.draw_wires = self._draw_wires
        drawing.should_compress = self._should_compress

    # ── wrappers: call the original first, then observe ──────────────────────

    def _build_layers(self):
        self.owner = {}
        self.groups = []
        self._depth = 0
        return self.cls.build_layers(self.drawing)

    def _node_to_gate(self, node, layer, wire_map):
        if self._depth or not self.ok:
            return self.cls._node_to_gate(self.drawing, node, layer, wire_map)
        try:
            qubits_before = layer.qubit_layer[:]
            clbits_before = layer.clbit_layer[:]
        except Exception:  # noqa: BLE001
            self.ok = False
            return self.cls._node_to_gate(self.drawing, node, layer, wire_map)
        result = self.cls._node_to_gate(self.drawing, node, layer, wire_map)
        try:
            owner = self.owner
            new_layer = result[0]
            if new_layer is layer:
                for e, old in zip(layer.qubit_layer, qubits_before):
                    if e is not old and e is not None:
                        owner[id(e)] = (e, node)
                for e, old in zip(layer.clbit_layer, clbits_before):
                    if e is not old and e is not None:
                        owner[id(e)] = (e, node)
            else:
                before = {id(e) for e in qubits_before + clbits_before if e is not None}
                for e in (*new_layer.qubit_layer, *new_layer.clbit_layer):
                    if e is not None and id(e) not in before:
                        owner[id(e)] = (e, node)
        except Exception:  # noqa: BLE001
            self.ok = False
        return result

    def _add_control_flow(self, node, layers, wire_map):
        start = len(layers)
        self._depth += 1
        try:
            result = self.cls.add_control_flow(self.drawing, node, layers, wire_map)
        finally:
            self._depth -= 1
        if self._depth == 0:
            try:
                for layer in layers[start:]:
                    for e in layer:
                        if e is not None:
                            self.owner[id(e)] = (e, node)
            except Exception:  # noqa: BLE001
                self.ok = False
        return result

    def _should_compress(self, top_line, bot_line):
        decision = self.cls.should_compress(self.drawing, top_line, bot_line)
        if self._decisions is not None:
            self._decisions.append(bool(decision))
        return decision

    def _draw_wires(self, wires):
        self._decisions = []
        lines = self.cls.draw_wires(self.drawing, wires)
        self.groups.append((wires, self._decisions, len(lines)))
        self._decisions = None
        return lines

    # ── the map ──────────────────────────────────────────────────────────────

    def build_map(self, qc, text: str):
        if not self.ok:
            return None
        rows_text = text.split("\n")
        drawn = sum(n for _, _, n in self.groups)
        row0 = len(rows_text) - drawn          # 1 when a "global phase: …" line comes first
        if row0 not in (0, 1) or (row0 == 1 and not rows_text[0].startswith("global phase")):
            return None
        index_of = _node_indices(self.drawing.nodes, qc)
        if index_of is None:
            return None

        spans: dict = {}  # instruction index -> [(row, colStart, colEnd), ...]
        owner_get = self.owner.get
        index_get = index_of.get
        for wires, decisions, n_lines in self.groups:
            n_wires = len(wires)
            if n_wires == 0 or len(decisions) != n_wires - 1:
                return None
            wire_rows = _wire_rows(decisions)
            if wire_rows[-1][2] + 1 != n_lines:
                return None
            widths = [len(e.mid) for e in wires[0]]
            starts = []
            col = 0
            for w in widths:
                starts.append(col)
                col += w
            for r in range(n_lines):
                if len(rows_text[row0 + r]) != col:
                    return None

            # (instruction, layer position) -> wires it owns there
            owned: dict = {}
            for w, wire in enumerate(wires):
                if len(wire) != len(widths):
                    return None
                top, mid, bot = wire_rows[w]
                rows = (row0 + top, row0 + mid, row0 + bot)
                for j, e in enumerate(wire):
                    entry = owner_get(id(e))
                    if entry is None or entry[0] is not e:
                        continue
                    index = index_get(id(entry[1]))
                    if index is None:
                        continue
                    key = (index, j)
                    if key in owned:
                        owned[key].append(w)
                    else:
                        owned[key] = [w]
                    out = spans.get(index)
                    if out is None:
                        out = spans[index] = []
                    # The columns e draws on its three rows (inline: this is the hot loop).
                    # e.top etc. with layer_width = 0 are what the element draws before
                    # the layer pads it with str.center(); the padding is left out. The
                    # mid row runs along the wire, so the bare wire either side is left
                    # out too (a control dot "─■─" becomes "■"); on the top and bot rows
                    # "─" is a box border.
                    saved = e.layer_width
                    e.layer_width = 0
                    try:
                        natural = (e.top, e.mid, e.bot)
                    finally:
                        e.layer_width = saved
                    width = widths[j]
                    start = starts[j]
                    for k in (0, 1, 2):
                        nat = natural[k]
                        trim = _WIRE_CHARS if k == 1 else _PADDING
                        core = nat.strip(trim)
                        if not core:
                            continue
                        n = len(nat)
                        margin = width - n
                        left = margin // 2 + (margin & width & 1) if margin > 0 else 0  # str.center()
                        a = start + left + n - len(nat.lstrip(trim))
                        b = a + len(core)
                        if b > start + width:
                            b = start + width
                        if b > a:
                            out.append((rows[k], a, b))

            # Wires a multi-wire instruction passes through: its connector (│ ┼ ║ ╫ …).
            for (index, j), ws in owned.items():
                if len(ws) < 2:
                    continue
                lo, hi = min(ws), max(ws)
                for w in range(lo + 1, hi):
                    if w in ws:
                        continue
                    for r in wire_rows[w]:
                        _trimmed_span(rows_text[row0 + r], row0 + r, starts[j], starts[j] + widths[j],
                                      _WIRE_CHARS, spans[index])
            row0 += n_lines

        result = []
        for index in sorted(spans):
            found = spans[index]
            if not found:
                continue
            found.sort()
            merged = []
            last = None
            for r, a, b in found:      # join overlapping or touching spans on a row
                if last is not None and last["row"] == r and a <= last["colEnd"]:
                    if b > last["colEnd"]:
                        last["colEnd"] = b
                else:
                    last = {"row": r, "colStart": a, "colEnd": b}
                    merged.append(last)
            result.append({"index": index, "spans": merged})
        return result


def _wire_rows(decisions) -> list:
    """(top, mid, bot) row of every wire in a fold group, as ``TextDrawing.draw_wires`` lays them out."""
    rows = []
    r = 0
    for w in range(len(decisions) + 1):
        if w == 0:
            top = r
            r += 1
        elif decisions[w - 1]:
            top = r - 1        # merged into the previous wire's bot row
        else:
            top = r
            r += 1
        rows.append((top, r, r + 1))
        r += 2
    return rows


def _trimmed_span(line, row, a, b, chars, out):
    segment = line[a:b]
    stripped = segment.lstrip(chars)
    a += len(segment) - len(stripped)
    b -= len(stripped) - len(stripped.rstrip(chars))
    if b > a:
        out.append((row, a, b))


def _node_indices(node_layers, qc):
    """
    ``id(node) -> index in qc.data`` for every node the drawer placed. The
    drawer keeps each qubit's instructions in circuit order (left to right,
    never two on one qubit in a layer), so the k-th node met on a qubit is the
    k-th instruction on it. Every match is checked; ``None`` on any mismatch.
    """
    data = [(inst.name, inst.qubits, inst.clbits) for inst in qc.data]
    queues: dict = {}
    for i, (_, qubits, _) in enumerate(data):
        for q in qubits:
            queue = queues.get(q)
            if queue is None:
                queue = queues[q] = deque()
            queue.append(i)
    index_of = {}
    for layer in node_layers:
        for node in layer:
            qargs = tuple(node.qargs)
            if not qargs:
                continue
            queue = queues.get(qargs[0])
            if not queue:
                return None
            i = queue[0]
            name, qubits, clbits = data[i]
            if name != node.name or tuple(qubits) != qargs or tuple(clbits) != tuple(node.cargs):
                return None
            for q in qargs:
                queue = queues[q]
                if not queue or queue[0] != i:
                    return None
                queue.popleft()
            index_of[id(node)] = i
    return index_of


def draw_with_map(qc):
    """
    ``(textDraw, drawingMap)``. ``textDraw`` is exactly
    ``str(qc.draw(output="text"))`` (``None`` if Qiskit cannot draw the
    circuit); ``drawingMap`` is ``None`` when the drawing or the map could not
    be produced reliably.
    """
    try:
        drawing = qc.draw(output="text")
    except Exception:  # noqa: BLE001
        return None, None
    try:
        recorder = _Recorder(drawing)
    except Exception:  # noqa: BLE001
        recorder = None
    try:
        text = str(drawing)
    except Exception:  # noqa: BLE001
        if recorder is None:
            return None, None
        # Draw once more without the recorder, exactly as before V2: the
        # recorder must never cost the user their drawing.
        try:
            return str(qc.draw(output="text")), None
        except Exception:  # noqa: BLE001
            return None, None
    if recorder is None:
        return text, None
    try:
        return text, recorder.build_map(qc, text)
    except Exception:  # noqa: BLE001
        return text, None
