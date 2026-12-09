import os
import sqlite3
from contextlib import closing
from html import escape
from itertools import islice
from pathlib import Path
from urllib.parse import urlencode

from starlette.applications import Starlette
from starlette.responses import FileResponse, HTMLResponse, RedirectResponse
from starlette.routing import Route

from caricamenti import (
    COOKIE, LIFETIME, PRIVATE_HEADERS, UploadError, connect_readonly,
    cookie_path, load_file, secure_cookie, upload_lifespan,
)
from diagramma import render_diagrams
from schema_sqlite import bridge_paths, columns, foreign_keys, primary_columns


ROOT = Path(__file__).resolve().parent
PAGE_SIZE = 40

STYLE = """
  :root { color-scheme: light; font-family: system-ui, sans-serif; color: #233930; background: #f7f3ea; }
  * { box-sizing: border-box; }
  body { margin: 0; }
  .frame { width: min(1120px, 100%); margin: 0 auto; padding: 0 24px; }
  header { background: #233930; color: #f7f3ea; padding-top: 30px; }
  header h1 { font-size: clamp(1.7rem, 4vw, 2.45rem); margin: 0 0 6px; letter-spacing: -.025em; }
  .course-brand { display: flex; align-items: center; gap: clamp(14px, 3vw, 30px); padding-bottom: 17px; }
  .course-logo { display: block; width: clamp(174px, 22vw, 218px); height: auto; flex: none;
                 background: white; border-radius: 6px; }
  .course-brand > div { min-width: 0; }
  header p { color: #d7e5d9; margin: 0; line-height: 1.45; overflow-wrap: anywhere; }
  header .course-credits { font-size: .96rem; }
  header .program-title { margin: 10px 0 2px; color: #f7f3ea; font-size: 1.05rem; font-weight: 690; }
  header .program-title small { color: #d7e5d9; margin-left: .4rem; font-size: .82rem; font-weight: 500; }
  nav { display: flex; flex-wrap: wrap; column-gap: 20px; }
  nav a { display: block; color: #f7f3ea; text-decoration: none; padding: 10px 0 12px; }
  nav a[aria-current] { border-bottom: 3px solid #efb987; font-weight: 650; }
  main.frame { padding-top: 29px; padding-bottom: 48px; }
  h2 { font-size: 1.25rem; margin: 24px 0 12px; }
  form { display: flex; flex-wrap: wrap; align-items: end; gap: 12px; margin-bottom: 26px; }
  label { display: flex; flex-direction: column; gap: 6px; font-size: .9rem; font-weight: 650; }
  input, select, button { font: inherit; border-radius: 6px; padding: 9px 11px; min-height: 43px; }
  input, select { background: white; color: inherit; border: 1px solid #77887d; max-width: 100%; }
  input { width: min(264px, 77vw); }
  button { border: 1px solid #233930; background: #233930; color: white; cursor: pointer; }
  :focus-visible { outline: 3px solid #b0502c; outline-offset: 3px; }
  .scroll { overflow-x: auto; border: 1px solid #c7d1c7; border-radius: 6px; }
  table { width: 100%; border-collapse: collapse; text-align: left; background: #fffdf9; }
  th, td { padding: 11px 14px; vertical-align: top; border-bottom: 1px solid #dfe5dc; min-width: 80px; }
  th { background: #e5ece3; overflow-wrap: anywhere; }
  td { max-width: 390px; white-space: pre-wrap; overflow-wrap: anywhere; }
  tbody tr:nth-child(even) { background: #f0f3ed; }
  tbody tr:last-child td { border-bottom: 0; }
  .empty { color: #4f6259; }
  .pages { display: flex; flex-wrap: wrap; align-items: center; gap: 16px; margin-top: 14px; }
  .pages a { color: #804029; font-weight: 650; }
  .upload-area { padding-bottom: 20px; margin-bottom: 26px; border-bottom: 1px solid #c7d1c7; }
  .file-actions { display: flex; flex-wrap: wrap; align-items: end; gap: 12px; }
  .file-actions form { margin-bottom: 0; }
  .file-actions input[type=file] { min-width: 260px; }
  .help { margin: 8px 0 0; font-size: .9rem; color: #4f6259; }
  .ghost { color: #233930; background: transparent; }
  details { margin: 0 0 16px; }
  summary { cursor: pointer; font-weight: 650; }
  details .scroll { margin-top: 10px; }
  .relation { margin: 0 0 28px; }
  .schema { display: grid; grid-template-columns: minmax(0,1fr) 64px minmax(0,1fr); align-items: center; max-width: 780px; }
  .db-node { border: 1px solid #aebfb2; background: #fffdf9; border-radius: 6px; overflow: hidden; }
  .db-node h3 { margin: 0; padding: 11px 15px; background: #e5ece3; overflow-wrap: anywhere; }
  .db-node p { padding: 0 15px; margin: 11px 0 6px; color: #4f6259; font-size: .92rem; }
  .db-node ul { padding: 0 15px; margin: 0 0 12px; list-style: none; overflow-wrap: anywhere; }
  .edge { width: 100%; height: 2px; position: relative; background: #804029; }
  .edge::after { position: absolute; right: 0; top: -5px; content: ""; border: 6px solid transparent; border-right: 0; border-left-color: #804029; }
  .relation figcaption { margin-top: 14px; }
  .relation-links { margin: 0 0 18px; }
  .relation-links a, .help a { color: #804029; font-weight: 650; }
  .diagram-scroll { overflow: auto; max-height: 640px; margin: 14px 0; border: 1px solid #c7d1c7;
                    border-radius: 6px; background: #fffdf9; }
  .diagram-scroll > svg { display: block; margin-inline: auto; }
  .diagram-node rect { fill: #e5ece3; stroke: #82988a; stroke-width: 1.25; }
  .diagram-node.missing rect { fill: #f4ede3; stroke-dasharray: 4 3; }
  .diagram-node:hover rect, .diagram-node:focus-visible rect { stroke: #233930; stroke-width: 2.5; }
  .diagram-name { fill: #233930; font-size: 15px; font-weight: 700; }
  .diagram-count { fill: #4f6259; font-size: 12px; }
  .diagram-link.many, .diagram-arrow.many, .diagram-key.many { color: #296354; }
  .diagram-link.one, .diagram-arrow.one, .diagram-key.one { color: #8e432d; }
  .diagram-link.unknown, .diagram-arrow.unknown, .diagram-key.unknown { color: #555d64; }
  .diagram-line { fill: none; stroke: currentColor; stroke-width: 1.8; pointer-events: none; }
  .diagram-link.unknown .diagram-line { stroke-dasharray: 5 4; }
  .diagram-link:hover .diagram-line, .diagram-link:focus-visible .diagram-line { stroke-width: 3.5; }
  .diagram-arrow { fill: currentColor; }
  .diagram-hit { fill: none; stroke: transparent; stroke-width: 16; pointer-events: stroke; }
  .diagram-link text { fill: currentColor; stroke: #fffdf9; stroke-width: 4px; paint-order: stroke;
                       font-weight: 750; font-size: 12px; }
  .diagram-legend { display: flex; flex-wrap: wrap; gap: 6px 18px; }
  .diagram-key { font-weight: 650; }
  .schema-filter { margin: 18px 0 12px; }
  .schema-isolated { margin-top: 18px; }
  @media (max-width: 540px) {
    .frame { padding-right: 16px; padding-left: 16px; }
    .course-brand { flex-direction: column; align-items: flex-start; }
    form { align-items: stretch; }
    .schema { grid-template-columns: minmax(0,1fr); }
    .edge { justify-self: center; width: 2px; height: 32px; }
    .edge::after { left: -5px; right: auto; top: auto; bottom: 0; border: 6px solid transparent; border-bottom: 0; border-top-color: #804029; }
  }
"""

def quote_identifier(name):
    return '"' + name.replace('"', '""') + '"'


def database_path():
    if configured := os.environ.get("CATALOGO_DB"):
        return Path(configured).expanduser().resolve(), False
    own = ROOT / "catalogo.db"
    return (own, False) if own.exists() else (ROOT / "esempio.db", True)


def fetch_page(db, table, column_info, page, where="", params=()):
    headers = [column.name for column in column_info]
    order = primary_columns(column_info) or headers[:1]
    projection = ", ".join(quote_identifier(name) for name in headers)
    ordering = ", ".join(quote_identifier(name) for name in order)
    sql = f"SELECT {projection} FROM {quote_identifier(table)} {where} ORDER BY {ordering} LIMIT ? OFFSET ?"
    rows = db.execute(sql, (*params, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE)).fetchall()
    return headers, rows[:PAGE_SIZE], len(rows) > PAGE_SIZE


def display(value):
    if value is None:
        return "—"
    if isinstance(value, bytes):
        return f"[{len(value)} byte]"
    return escape(str(value))


def table_html(headers, rows, empty="Nessuna riga corrisponde alla ricerca."):
    if not rows:
        return f'<p class="empty">{escape(empty)}</p>'
    labels = "".join(f'<th scope="col">{escape(h)}</th>' for h in headers)
    cells = "".join("<tr>" + "".join(f"<td>{display(v)}</td>" for v in row) + "</tr>" for row in rows)
    return f'<div class="scroll"><table><thead><tr>{labels}</tr></thead><tbody>{cells}</tbody></table></div>'


def option(value, label, selected):
    attr = " selected" if selected else ""
    return f'<option value="{escape(str(value), quote=True)}"{attr}>{escape(str(label))}</option>'


def navigation_link(label, query, current=False):
    attr = ' aria-current="page"' if current else ""
    href = escape("?" + urlencode(query), quote=True)
    return f'<a href="{href}"{attr}>{escape(label)}</a>'


def pagination(page, has_more, query):
    if page == 1 and not has_more:
        return ""
    previous = navigation_link("Indietro", {**query, "pagina": page - 1}) if page > 1 else ""
    following = navigation_link("Avanti", {**query, "pagina": page + 1}) if has_more else ""
    return f'<div class="pages">{previous}<span>Pagina {page}</span>{following}</div>'


def page_number(raw):
    try:
        page = int(raw)
    except ValueError:
        return 1
    return page if 1 <= page < 2**31 else 1


def site_schema(db, tables):
    names = {name.casefold(): name for name in tables}
    if not {"sito", "us"} <= names.keys():
        return None
    site, units = names["sito"], names["us"]
    site_fields = columns(db, site)
    unit_fields = columns(db, units)
    site_names = {field.name.casefold().replace("_", "-"): field.name for field in site_fields}
    unit_names = {field.name.casefold().replace("_", "-"): field.name for field in unit_fields}
    if "id-sito" not in site_names or "id-sito" not in unit_names:
        return None
    return site, units, site_fields, unit_fields, site_names, unit_names["id-sito"]


def site_view(db, schema, query, page):
    site, units, site_fields, unit_fields, site_names, child_key = schema
    key = site_names["id-sito"]
    label = site_names.get("nome") or site_names.get("nome-sito") or key
    keys = db.execute(
        f"SELECT {quote_identifier(key)}, {quote_identifier(label)} FROM {quote_identifier(site)} "
        f"WHERE {quote_identifier(key)} IS NOT NULL ORDER BY {quote_identifier(label)}, {quote_identifier(key)}"
    ).fetchall()
    if not keys:
        return '<h2>Scheda sito</h2><p class="empty">La tabella SITO è vuota.</p>'
    raw_key = query.get("sito", str(keys[0][0]))
    selected = next((value for value, _ in keys if str(value) == raw_key), keys[0][0])
    choices = "".join(
        option(value, f"{title} · ID {value}" if label != key and title is not None else f"ID {value}", value == selected)
        for value, title in keys
    )
    site_headers, sites, _ = fetch_page(db, site, site_fields, 1, f"WHERE {quote_identifier(key)} = ?", (selected,))
    fields, records, more = fetch_page(db, units, unit_fields, page, f"WHERE {quote_identifier(child_key)} = ?", (selected,))
    navigation = pagination(page, more, {"vista": "siti", "sito": selected})
    return f"""
      <form method="get">
        <input type="hidden" name="vista" value="siti">
        <label>Sito<select name="sito">{choices}</select></label>
        <button type="submit">Mostra scheda</button>
      </form>
      <section><h2>Scheda del sito</h2>{table_html(site_headers, sites)}</section>
      <section><h2>Unità stratigrafiche</h2>{table_html(fields, records, "Nessuna US per questo sito in questa pagina.")}{navigation}</section>
    """


def tables_view(db, tables, query, page):
    if not tables:
        return '<p class="empty">Il database non contiene tabelle da consultare.</p>'
    selected = query.get("tabella", tables[0])
    if selected not in tables:
        selected = tables[0]
    info = columns(db, selected)
    fields = [field.name for field in info]
    column = query.get("campo", fields[0])
    if column not in fields:
        column = fields[0]
    term = query.get("cerca", "").strip()
    where = f"WHERE instr(lower(CAST({quote_identifier(column)} AS TEXT)), lower(?)) > 0" if term else ""
    headers, rows, more = fetch_page(db, selected, info, page, where, (term,) if term else ())
    names = "".join(option(name, name, name == selected) for name in tables)
    field_choices = "".join(option(name, name, name == column) for name in fields)
    navigation = pagination(page, more, {"vista": "tabelle", "tabella": selected, "campo": column, "cerca": term})
    definition = table_html(
        ["Campo", "Tipo dichiarato", "Posizione in PK", "NOT NULL", "Valore predefinito"],
        [(field.name, field.data_type or None, field.primary or None,
          "Sì" if field.not_null else None, field.default) for field in info],
    )
    return f"""
      <form method="get">
        <input type="hidden" name="vista" value="tabelle">
        <label>Tabella<select name="tabella">{names}</select></label>
        <label>Campo da cercare<select name="campo">{field_choices}</select></label>
        <label>Testo<input name="cerca" value="{escape(term, quote=True)}"></label>
        <button type="submit">Mostra dati</button>
      </form>
      <section>
        <h2>{escape(selected)}</h2>
        <details><summary>Struttura della tabella</summary>{definition}</details>
        {table_html(headers, rows)}{navigation}
      </section>
    """


def db_box(table, role, fields):
    items = "".join(f"<li><code>{escape(name)}</code></li>" for name in fields)
    return f'<div class="db-node"><h3>{escape(table)}</h3><p>{escape(role)}</p><ul>{items}</ul></div>'


def relations_view(db, tables, query):
    relations = foreign_keys(db, tables)
    if not relations:
        return '<h2>Relazioni dichiarate</h2><p class="empty">Il file non contiene chiavi esterne dichiarate.</p>'
    selected_index = page_number(query.get("vincolo", "1")) - 1
    if selected_index >= len(relations):
        selected_index = 0
    relation = relations[selected_index]
    kind = readable_cardinality(relation)
    choices = "".join(
        option(index + 1, f"{key.child} → {key.parent} ({', '.join(a for a, _ in key.fields)})",
               index == selected_index)
        for index, key in enumerate(relations)
    )
    listing = relationship_table(enumerate(relations, 1))
    return f"""
      <p class="relation-links"><a href="?vista=schema">Apri lo schema di tutte le relazioni</a></p>
      <form method="get">
        <input type="hidden" name="vista" value="relazioni">
        <label>Relazione da visualizzare<select name="vincolo">{choices}</select></label>
        <button type="submit">Mostra relazione</button>
      </form>
      <figure class="relation">
        <div class="schema">
          {db_box(relation.child, "Chiave esterna", [a for a, _ in relation.fields])}
          <div class="edge" aria-hidden="true"></div>
          {db_box(relation.parent, "Campi riferiti", [b for _, b in relation.fields])}
        </div>
        <figcaption class="help">
          Dal padre alla figlia <strong>{kind}</strong> ·
          ON UPDATE {escape(relation.on_update)} · ON DELETE {escape(relation.on_delete)}
        </figcaption>
      </figure>
      <section><h2>Relazioni dichiarate</h2>{listing}</section>
    """


def readable_cardinality(relation):
    return relation.cardinality if relation.cardinality != "?" else "Da verificare"


def relationship_table(numbered_relations):
    return table_html(
        ["N.", "Tabella figlia", "Campi della chiave esterna", "Tabella padre", "Campi riferiti",
         "Cardinalità dal padre alla figlia"],
        [(number, key.child, ", ".join(a for a, _ in key.fields),
          key.parent, ", ".join(b for _, b in key.fields), readable_cardinality(key))
         for number, key in numbered_relations],
    )


def bridge_section(relations, focus, page, chosen):
    pairs = bridge_paths(relations)
    if focus is not None:
        pairs = ((first, second) for first, second in pairs
                 if focus in (first.child, first.parent, second.parent))
    start = (page - 1) * PAGE_SIZE
    results = list(islice(pairs, start, start + PAGE_SIZE + 1))
    if not results and page == 1:
        return ""
    rows = [
        (first.parent, first.child, ", ".join(a for a, _ in first.fields),
         second.parent, ", ".join(a for a, _ in second.fields))
        for first, second in results[:PAGE_SIZE]
    ]
    listing = table_html(
        ["Prima tabella", "Tabella intermedia", "Chiave verso la prima", "Seconda tabella",
         "Chiave verso la seconda"], rows, "Nessun percorso in questa pagina.",
    )
    navigation = pagination(page, len(results) > PAGE_SIZE, {"vista": "schema", "centro": chosen})
    return f"""
      <section>
        <h2>Percorsi N:M possibili</h2>
        <p class="help">Ogni percorso unisce due relazioni 1:N attraverso due chiavi esterne
          distinte della stessa tabella. Seleziona la tabella intermedia per seguire le due frecce nel grafico.</p>
        {listing}{navigation}
      </section>
    """


def schema_view(db, tables, query, page):
    relations = foreign_keys(db, tables)
    if not relations:
        return ('<h2>Schema delle relazioni</h2>'
                '<p class="empty">Il file non contiene chiavi esterne dichiarate.</p>')
    chosen = page_number(query.get("centro", "1")) - 1
    if chosen > len(tables):
        chosen = 0
    focus = tables[chosen - 1] if chosen else None
    visible = [(number, key) for number, key in enumerate(relations, 1)
               if focus is None or focus in (key.child, key.parent)]
    choices = option(1, "Tutte le relazioni", chosen == 0) + "".join(
        option(index + 2, name, chosen == index + 1) for index, name in enumerate(tables)
    )
    form = f"""
      <form class="schema-filter" method="get">
        <input type="hidden" name="vista" value="schema">
        <label>Collegamenti da mostrare<select name="centro">{choices}</select></label>
        <button type="submit">Aggiorna schema</button>
      </form>
    """
    heading = "<h2>Schema delle relazioni</h2>" + form
    if not visible:
        return heading + f'<p class="empty">{escape(focus)} non ha collegamenti dichiarati.</p>'
    graphic = "".join(render_diagrams(visible, tables))
    connected = {table for _, key in visible for table in (key.child, key.parent)}
    isolated = [name for name in tables if name not in connected] if focus is None else []
    alone = ""
    if isolated:
        items = "".join(f"<li>{navigation_link(name, {'vista': 'tabelle', 'tabella': name})}</li>" for name in isolated)
        alone = (f'<details class="schema-isolated"><summary>Tabelle senza collegamenti ({len(isolated)})</summary>'
                 f'<ul>{items}</ul></details>')
    return f"""
      {heading}
      <p class="help"><strong>{len(visible)} {'relazione mostrata' if len(visible) == 1 else 'relazioni mostrate'}.</strong>
        Le frecce partono dalla tabella figlia e puntano alla tabella di riferimento.
        Seleziona una freccia per vedere il vincolo oppure un riquadro per aprire la tabella.</p>
      <p class="diagram-legend help">
        <span class="diagram-key many">1:N · Uno a molti</span>
        <span class="diagram-key one">1:1 · Uno a uno</span>
        <span class="diagram-key unknown">? · Da verificare</span>
      </p>
      {graphic}{alone}
      <section>
        <h2>Chiavi esterne dichiarate</h2>
        <p class="help">La cardinalità massima deriva dalle chiavi primarie e dai vincoli UNIQUE
          completi sulle colonne del riferimento.</p>
        {relationship_table(visible)}
      </section>
      {bridge_section(relations, focus, page, chosen + 1)}
    """


def layout(label, tabs, content, status=200, uploaded=False):
    close_form = ('<form action="./chiudi" method="post"><button class="ghost">'
                  'Chiudi file caricato</button></form>') if uploaded else ""
    return HTMLResponse(f"""<!doctype html>
    <html lang="it">
    <head>
      <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Archeologia Digitale · prof. Andrea D'Andrea · a.a. 2026-2027 · Catalogo SQLite</title>
      <style>{STYLE}</style>
    </head>
    <body>
      <header>
        <div class="frame">
          <div class="course-brand">
            <img class="course-logo" src="./logo_unior.png" width="294" height="116"
                 alt="Università di Napoli L’Orientale">
            <div>
              <h1>Archeologia Digitale</h1>
              <p class="course-credits">prof. Andrea D'Andrea · a.a. 2026-2027</p>
              <p class="program-title">Catalogo SQLite <small>Versione 3.2</small></p>
              <p>{escape(label)}</p>
            </div>
          </div>
          {tabs}
        </div>
      </header>
      <main class="frame">
        <section class="upload-area" aria-label="Caricamento del database">
          <div class="file-actions">
            <form id="caricamento" action="./carica" method="post" enctype="multipart/form-data">
              <label>Scegli un file SQLite<input name="file-db" type="file" required></label>
              <button type="submit">Carica database</button>
            </form>
            {close_form}
          </div>
          <p class="help">Fino a 50 MiB. Il file caricato è disponibile in questa sessione per un’ora.</p>
        </section>
        {content}
      </main>
    </body></html>""", status_code=status, headers=PRIVATE_HEADERS)


def browse(request, *, uploaded=False):
    if uploaded:
        try:
            active = request.app.state.uploads.get(request.cookies.get(COOKIE))
        except sqlite3.Error:
            return layout(
                "File caricato", "", '<h2>Sessione momentaneamente non disponibile</h2>'
                '<p><a href="./file">Riprova ad aprire il file</a>.</p>', 503,
            )
        if not active:
            return layout(
                "File caricato", "", '<h2>File caricato non disponibile</h2>'
                '<p>Carica di nuovo il file. Se il problema si ripete, verifica che il browser '
                'accetti i cookie per questa pagina.</p><p><a href="./">Torna al catalogo</a></p>', 410,
            )
        path, label = active.path, f"File attivo · {active.name}"
    else:
        path, demo = database_path()
        label = "Database dimostrativo" if demo else path.name

    try:
        with closing(connect_readonly(path, immutable=uploaded)) as db:
            tables = [name for name, in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND substr(name, 1, 7) <> 'sqlite_' ORDER BY name COLLATE NOCASE"
            )]
            count_label = "1 tabella" if len(tables) == 1 else f"{len(tables)} tabelle"
            label = f"{label} · {count_label}"
            schema = site_schema(db, tables)
            query = request.query_params
            page = page_number(query.get("pagina", "1"))
            views = ["tabelle", "relazioni", "schema"] + (["siti"] if schema else [])
            default_view = "siti" if schema and not uploaded else "tabelle"
            view = query.get("vista", default_view)
            if view not in views:
                view = default_view
            tabs = navigation_link("Tabelle", {"vista": "tabelle"}, view == "tabelle")
            tabs += navigation_link("Relazioni", {"vista": "relazioni"}, view == "relazioni")
            tabs += navigation_link("Schema", {"vista": "schema"}, view == "schema")
            if schema:
                tabs += navigation_link("Scheda sito", {"vista": "siti"}, view == "siti")
            if view == "siti":
                content = site_view(db, schema, query, page)
            elif view == "relazioni":
                content = relations_view(db, tables, query)
            elif view == "schema":
                content = schema_view(db, tables, query, page)
            else:
                content = tables_view(db, tables, query, page)
    except (OSError, sqlite3.Error):
        return layout(
            label, "", '<h2>Impossibile leggere questa vista del database</h2>'
            '<p>Puoi caricare un altro file o riprovare ad aprire le <a href="?vista=tabelle">tabelle</a>.</p>',
            503, uploaded=uploaded,
        )
    return layout(label, f'<nav aria-label="Consultazione">{tabs}</nav>', content, uploaded=uploaded)


def browse_file(request):
    return browse(request, uploaded=True)


async def upload_database(request):
    try:
        token = await load_file(request)
    except UploadError as error:
        return layout(
            "Caricamento di un file SQLite", "", '<h2>Caricamento non riuscito</h2>'
            f'<p>{escape(error.message)}</p><p><a href="./">Torna al catalogo</a></p>', error.status,
        )
    response = RedirectResponse("./file", status_code=303, headers=PRIVATE_HEADERS)
    response.set_cookie(
        COOKIE, token, max_age=LIFETIME, path=cookie_path(request), httponly=True,
        samesite="strict", secure=secure_cookie(request),
    )
    return response


def close_database(request):
    try:
        request.app.state.uploads.close(request.cookies.get(COOKIE))
    except (OSError, sqlite3.Error):
        return layout(
            "File caricato", "", '<h2>Chiusura momentaneamente non disponibile</h2>'
            '<p><a href="./file">Riapri il file e riprova</a>.</p>', 503, uploaded=True,
        )
    response = RedirectResponse("./", status_code=303, headers=PRIVATE_HEADERS)
    response.delete_cookie(COOKIE, path=cookie_path(request), samesite="strict", secure=secure_cookie(request))
    return response


def university_logo(request):
    return FileResponse(ROOT / "logo_unior.png", media_type="image/png")


app = Starlette(lifespan=upload_lifespan, routes=[
    Route("/", browse, name="catalogo"),
    Route("/file", browse_file, name="file_caricato"),
    Route("/carica", upload_database, methods=["POST"]),
    Route("/chiudi", close_database, methods=["POST"]),
    Route("/logo_unior.png", university_logo),
])


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
