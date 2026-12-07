from collections import defaultdict, deque
from dataclasses import dataclass
from html import escape
from urllib.parse import urlencode


NODE_WIDTH = 206
MIN_HEIGHT = 62
COLUMN_STEP = 346
ROW_GAP = 28
PADDING = 26


@dataclass(frozen=True)
class Node:
    x: int
    y: int
    height: int


def graph_components(numbered_relations):
    neighbors = defaultdict(set)
    links = defaultdict(list)
    for number, relation in numbered_relations:
        neighbors[relation.child].add(relation.parent)
        neighbors[relation.parent].add(relation.child)
        links[relation.child].append((number, relation))

    pending = set(neighbors)
    for start in sorted(neighbors, key=str.casefold):
        if start not in pending:
            continue
        pending.remove(start)
        queue = deque([start])
        names = []
        edges = []
        while queue:
            name = queue.popleft()
            names.append(name)
            edges.extend(links[name])
            for other in sorted(neighbors[name] & pending, key=str.casefold):
                pending.remove(other)
                queue.append(other)
        yield names, sorted(edges), neighbors


def arrange_nodes(names, edges, neighbors):
    children = {relation.child for _, relation in edges if relation.child != relation.parent}
    roots = sorted(set(names) - children, key=str.casefold)
    if not roots:
        roots = [min(names, key=lambda name: (-len(neighbors[name]), name.casefold()))]

    # Distance from the root tables keeps connected nodes in the same or
    # adjacent columns, so their lines need not pass through other boxes.
    levels = dict.fromkeys(roots, 0)
    queue = deque(roots)
    columns = defaultdict(list)
    while queue:
        node = queue.popleft()
        depth = levels[node]
        columns[depth].append(node)
        for other in sorted(neighbors[node], key=str.casefold):
            if other not in levels:
                levels[other] = depth + 1
                queue.append(other)

    order = {name: index for column in columns.values() for index, name in enumerate(column)}
    ports = defaultdict(list)
    for number, relation in edges:
        ends = ((relation.child, relation.parent), (relation.parent, relation.child))
        for end, (name, other) in enumerate(ends):
            side = 1 if levels[name] <= levels[other] else -1
            ports[name, side].append((order[other], number, end))

    heights = {
        name: max(MIN_HEIGHT, 16 * (1 + max(len(ports[name, -1]), len(ports[name, 1]))))
        for name in names
    }
    column_heights = {depth: sum(heights[name] for name in column) + ROW_GAP * (len(column) - 1)
                      for depth, column in columns.items()}
    graph_height = max(column_heights.values())
    boxes = {}
    positions = {}
    for depth, column in columns.items():
        y = PADDING + (graph_height - column_heights[depth]) // 2
        x = PADDING + depth * COLUMN_STEP
        for name in column:
            height = heights[name]
            boxes[name] = Node(x, y, height)
            for side in (-1, 1):
                ends = sorted(ports[name, side])
                for position, (_, number, end) in enumerate(ends, 1):
                    px = x if side < 0 else x + NODE_WIDTH
                    py = y + position * height // (len(ends) + 1)
                    positions[number, end] = px, py, side
            y += height + ROW_GAP
    width = PADDING * 2 + NODE_WIDTH + (len(columns) - 1) * COLUMN_STEP + 110
    return boxes, positions, width, graph_height + PADDING * 2


def query_link(**query):
    return escape("?" + urlencode(query), quote=True)


def diagram_edge(number, relation, ports, prefix):
    x1, y1, side1 = ports[number, 0]
    x2, y2, side2 = ports[number, 1]
    if x1 == x2:
        middle = x1 + 52 + (number % 5) * 11
    else:
        middle = (x1 + x2) // 2
    curve = f"M {x1} {y1} C {middle} {y1}, {middle} {y2}, {x2} {y2}"
    edge_class = {"1:N": "many", "1:1": "one", "?": "unknown"}[relation.cardinality]
    cardinalities = {"1:N": ("N", "1"), "1:1": ("1", "1"), "?": ("?", "?")}
    child_mark, parent_mark = cardinalities[relation.cardinality]
    child_fields = ", ".join(column for column, _ in relation.fields)
    parent_fields = ", ".join(column for _, column in relation.fields)
    kind = relation.cardinality if relation.cardinality != "?" else "cardinalità da verificare"
    label = f"{relation.child} ({child_fields}) verso {relation.parent} ({parent_fields}), {kind}"
    link = query_link(vista="relazioni", vincolo=number)
    return f"""
      <a class="diagram-link {edge_class}" href="{link}" aria-label="{escape(label, quote=True)}">
        <title>{escape(label)}</title>
        <path class="diagram-hit" d="{curve}"/>
        <path class="diagram-line" d="{curve}" marker-end="url(#{prefix}-{edge_class})"/>
        <text aria-hidden="true" x="{x1 + 18 * side1}" y="{y1 - 4}" text-anchor="middle">{child_mark}</text>
        <text aria-hidden="true" x="{x2 + 18 * side2}" y="{y2 - 4}" text-anchor="middle">{parent_mark}</text>
      </a>
    """


def diagram_node(name, box, referenced, counts):
    x, y, height = box.x, box.y, box.height
    short_name = name if len(name) <= 23 else name[:22] + "…"
    count = counts[name]
    summary = "1 collegamento" if count == 1 else f"{count} collegamenti"
    if not referenced:
        summary = "Tabella riferita assente"
    contents = f"""
      <title>{escape(name)} · {summary}</title>
      <rect x="{x}" y="{y}" width="{NODE_WIDTH}" height="{height}" rx="7"/>
      <svg x="{x + 13}" y="{y + height // 2 - 23}" width="{NODE_WIDTH - 26}" height="43"
           overflow="hidden" aria-hidden="true">
        <text class="diagram-name" x="0" y="19">{escape(short_name)}</text>
        <text class="diagram-count" x="0" y="38">{summary}</text>
      </svg>
    """
    if not referenced:
        return f'<g class="diagram-node missing">{contents}</g>'
    href = query_link(vista="tabelle", tabella=name)
    return f'<a class="diagram-node" href="{href}" aria-label="Apri tabella {escape(name, quote=True)}">{contents}</a>'


def render_diagrams(numbered_relations, tables):
    actual = set(tables)
    for part, (names, edges, neighbors) in enumerate(graph_components(numbered_relations), 1):
        boxes, ports, width, height = arrange_nodes(names, edges, neighbors)
        prefix = f"schema-{part}"
        counts = defaultdict(int)
        for _, relation in edges:
            for name in {relation.child, relation.parent}:
                counts[name] += 1
        markers = "".join(
            f'<marker id="{prefix}-{kind}" viewBox="0 0 10 10" refX="9" refY="5" '
            f'markerWidth="7" markerHeight="7" orient="auto" markerUnits="userSpaceOnUse">'
            f'<path class="diagram-arrow {kind}" d="M 0 0 L 10 5 L 0 10 z"/></marker>'
            for kind in ("many", "one", "unknown")
        )
        links = "".join(diagram_edge(number, relation, ports, prefix) for number, relation in edges)
        nodes = "".join(diagram_node(name, boxes[name], name in actual, counts) for name in names)
        label = f"Schema con {len(names)} tabelle e {len(edges)} collegamenti"
        yield f"""
          <div class="diagram-scroll" tabindex="0" role="region" aria-label="{label}">
            <svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"
                 viewBox="0 0 {width} {height}" role="group" aria-label="{label}" lang="it">
              <defs>{markers}</defs>
              {links}
              {nodes}
            </svg>
          </div>
        """
