from dataclasses import dataclass
from functools import cache
from itertools import combinations, groupby


ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def identifier_key(name):
    return name.translate(ASCII_LOWER)


@dataclass(frozen=True)
class Column:
    name: str
    data_type: str
    not_null: bool
    default: str | None
    primary: int


@dataclass(frozen=True)
class ForeignKey:
    child: str
    parent: str
    fields: tuple[tuple[str, str], ...]
    on_update: str
    on_delete: str
    cardinality: str = "?"


def columns(db, table):
    rows = db.execute(
        'SELECT name, type, "notnull", dflt_value, pk FROM pragma_table_xinfo(?) '
        'WHERE hidden <> 1 ORDER BY cid', (table,)
    )
    return [Column(name, data_type, bool(required), default, primary)
            for name, data_type, required, default, primary in rows]


def primary_columns(column_info):
    keys = sorted((column.primary, column.name) for column in column_info if column.primary)
    return [name for _, name in keys]


def unique_keys(db, table, column_info):
    indexes = db.execute(
        'SELECT name, origin FROM pragma_index_list(?) WHERE "unique" = 1 AND partial = 0',
        (table,),
    ).fetchall()
    keys = []
    for index, _ in indexes:
        fields = db.execute(
            'SELECT name, coll FROM pragma_index_xinfo(?) WHERE "key" = 1 ORDER BY seqno',
            (index,),
        ).fetchall()
        if fields and all(name is not None for name, _ in fields):
            keys.append(tuple((identifier_key(name), coll.upper()) for name, coll in fields))

    # INTEGER PRIMARY KEY can be an alias of rowid and have no separate index.
    primary = [column for column in column_info if column.primary]
    if (len(primary) == 1 and primary[0].data_type.upper() == "INTEGER"
            and all(origin != "pk" for _, origin in indexes)):
        keys.append(((identifier_key(primary[0].name), "BINARY"),))
    return keys


def affinity(data_type):
    name = data_type.upper()
    if "INT" in name:
        return "NUMERIC"
    if any(part in name for part in ("CHAR", "CLOB", "TEXT")):
        return "TEXT"
    if not name or "BLOB" in name:
        return "BLOB"
    if any(part in name for part in ("REAL", "FLOA", "DOUB")):
        return "REAL"
    if name == "ANY":
        return "ANY"
    return "NUMERIC"


def compatible_key(index, references, child_types, parent_types, parent_keys):
    for source, child_collation in index:
        target = references[source]
        child_affinity, parent_affinity = child_types[source], parent_types[target]
        if child_affinity != parent_affinity or child_affinity == "ANY":
            return False
        # A foreign key compares text using the parent's collation. The
        # child's UNIQUE key must also equate all values that match it.
        if any(key[target] not in ("BINARY", child_collation) for key in parent_keys):
            return False
    return True


def cardinality(fields, child_info, parent_info, child_keys, parent_keys):
    if any(destination is None for _, destination in fields):
        return "?"
    references = {identifier_key(source): identifier_key(target) for source, target in fields}
    targets = set(references.values())
    child_types = {identifier_key(col.name): affinity(col.data_type) for col in child_info}
    parent_types = {identifier_key(col.name): affinity(col.data_type) for col in parent_info}
    if len(references) != len(fields) or len(targets) != len(fields):
        return "?"
    if not references.keys() <= child_types.keys() or not targets <= parent_types.keys():
        return "?"
    parent_indexes = [dict(key) for key in parent_keys if len(key) == len(targets) and dict(key).keys() == targets]
    if not parent_indexes:
        return "?"
    child_indexes = [key for key in child_keys if all(name in references for name, _ in key)]
    if not child_indexes:
        return "1:N"
    if any(compatible_key(key, references, child_types, parent_types, parent_indexes) for key in child_indexes):
        return "1:1"
    return "?"


def foreign_keys(db, tables):
    actual_names = {identifier_key(table): table for table in tables}

    @cache
    def fields_of(table):
        return columns(db, table)

    @cache
    def keys_of(table):
        return unique_keys(db, table, fields_of(table))

    relations = []
    for child in tables:
        rows = db.execute(
            'SELECT id, seq, "table", "from", "to", on_update, on_delete '
            'FROM pragma_foreign_key_list(?) ORDER BY id, seq', (child,)
        ).fetchall()
        for _, group in groupby(rows, key=lambda row: row[0]):
            members = list(group)
            _, _, parent, _, _, on_update, on_delete = members[0]
            parent = actual_names.get(identifier_key(parent), parent)
            parent_fields = fields_of(parent)
            primary = primary_columns(parent_fields)
            fields = tuple(
                (source, destination if destination is not None else
                 primary[position] if len(primary) == len(members) else None)
                for _, position, _, source, destination, _, _ in members
            )
            multiplicity = cardinality(fields, fields_of(child), parent_fields, keys_of(child), keys_of(parent))
            readable_fields = tuple((source, target if target is not None else "Chiave primaria")
                                    for source, target in fields)
            relations.append(ForeignKey(child, parent, readable_fields, on_update, on_delete, multiplicity))
    return relations


def bridge_paths(relations):
    outgoing = {}
    for relation in relations:
        if relation.cardinality == "1:N":
            outgoing.setdefault(relation.child, []).append(relation)
    for keys in outgoing.values():
        for first, second in combinations(keys, 2):
            first_fields = {identifier_key(source) for source, _ in first.fields}
            second_fields = {identifier_key(source) for source, _ in second.fields}
            if first_fields - second_fields and second_fields - first_fields:
                yield first, second
