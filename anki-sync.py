#!/usr/bin/env python3
"""Push Forester trees (Definitions/Theorems) into Anki via AnkiConnect.

Front/back shapes:
  Definition: front = title, back = body.
  Theorem:    front = title + statement, back = proof (skipped if proof empty).

Decks are Forest::<prefix>, where <prefix> comes from the `prefixes` list in
forest.toml (the same list forester.nvim uses); slugs outside it land in
Forest::misc. Upsert is keyed on the URI field — reruns update, never duplicate.
Stale notes (tree deleted from the forest) are reported, never deleted.

Usage: ./anki-sync.py [--dry-run] [--no-build]
"""

import argparse
import html
import json
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

FOREST_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = FOREST_DIR / "output" / "forest"
FR = "http://www.forester-notes.org"
HTML = "http://www.w3.org/1999/xhtml"
ANKI_URL = "http://localhost:8765"
TAG = "forester"
DEF_MODEL = "Forester Definition"
THM_MODEL = "Forester Theorem"
CARD_TAXA = {"Definition", "Theorem"}
TIKZ_MARKERS = (r"\begin{tikzpicture}", r"\begin{tikzcd}", r"\usepackage")

CSS = """\
.card { font-family: sans-serif; font-size: 20px; text-align: left; padding: 12px; }
blockquote { border-left: 3px solid #999; margin: 0.6em 0; padding: 0.2em 0.8em; }
.src { margin-top: 1.2em; font-size: 12px; opacity: 0.6; }
"""


def warn(msg):
    print(f"  warning: {msg}", file=sys.stderr)


@dataclass
class Card:
    slug: str
    taxon: str
    deck: str
    title: str
    statement: str
    proof: str
    uri: str

    @property
    def model(self):
        return DEF_MODEL if self.taxon == "Definition" else THM_MODEL

    @property
    def fields(self):
        if self.taxon == "Definition":
            return {"Title": self.title, "Content": self.statement, "URI": self.uri}
        return {"Title": self.title, "Statement": self.statement, "Proof": self.proof, "URI": self.uri}


# ---------------------------------------------------------------- forest side

def build_forest():
    try:
        subprocess.run(["forester", "build", "forest.toml"], cwd=FOREST_DIR, check=True)
    except FileNotFoundError:
        sys.exit("forester executable not found on PATH")
    except subprocess.CalledProcessError as e:
        sys.exit(f"forester build failed (exit {e.returncode})")


def load_config():
    with open(FOREST_DIR / "forest.toml", "rb") as f:
        data = tomllib.load(f)
    table = data.get("forest", data)
    prefixes = data.get("prefixes") or table.get("prefixes") or []
    if not prefixes:
        warn("no `prefixes` key in forest.toml — all cards go to Forest::misc")
    base_url = (table.get("url") or "").rstrip("/") + "/"
    return set(prefixes), base_url


def load_index():
    with open(OUTPUT_DIR / "forest.json") as f:
        entries = json.load(f)
    return [(e["uri"], e["taxon"]) for e in entries if e.get("taxon") in CARD_TAXA]


def is_blank(html_str):
    return not re.sub(r"<[^>]+>", "", html_str).replace("&nbsp;", "").strip()


def resolve_href(href, ctx):
    """Hand-written markdown links use forest-relative `../slug/index.xml` paths;
    point them at the deployed site instead so they work inside Anki."""
    if re.match(r"^[a-z][a-z0-9+.-]*:", href):  # already has a scheme
        return href
    m = re.match(r"^(?:\.\./)*([^/]+)/index\.(?:xml|html)$", href)
    if m:
        return f"{ctx['base_url']}{m.group(1)}/"
    ctx["warnings"].append(f"{ctx['slug']}: unresolvable relative link {href!r}")
    return href


def render_tex(elem, ctx):
    raw = elem.text or ""
    if any(m in raw for m in TIKZ_MARKERS):
        ctx["warnings"].append(f"{ctx['slug']}: tikz figure replaced by site link")
        return f'<div>[figure — <a href="{ctx["uri"]}">view on site</a>]</div>'
    escaped = html.escape(raw, quote=False)
    if elem.get("display") == "block":
        return rf"\[{escaped}\]"
    return rf"\({escaped}\)"


def render_subtree(elem, ctx):
    fm = elem.find(f"{{{FR}}}frontmatter")
    if fm is None:
        return ""
    taxon = (fm.findtext(f"{{{FR}}}taxon") or "").strip()
    has_uri = fm.find(f"{{{FR}}}uri") is not None
    if taxon == "Proof" and not has_uri:
        # proof nested inside a transclusion — not this card's answer
        return ""
    title_el = fm.find(f"{{{FR}}}title")
    title = render_children(title_el, ctx) if title_el is not None else ""
    mm = elem.find(f"{{{FR}}}mainmatter")
    body = render_children(mm, ctx) if mm is not None else ""
    label = f"{taxon}. " if taxon else ""
    return f"<blockquote><b>{label}{title}</b><br>{body}</blockquote>"


def render_elem(elem, ctx):
    tag = elem.tag
    if tag == f"{{{FR}}}tex":
        return render_tex(elem, ctx)
    if tag == f"{{{FR}}}link":
        href = elem.get("uri") if elem.get("type") == "local" else elem.get("href")
        href = resolve_href(href or "", ctx)
        return f'<a href="{html.escape(href, quote=True)}">{render_children(elem, ctx)}</a>'
    if tag == f"{{{FR}}}tree":
        return render_subtree(elem, ctx)
    if tag.startswith(f"{{{HTML}}}"):
        local = tag.rsplit("}", 1)[1]
        if local in ("br", "hr"):
            return f"<{local}>"
        return f"<{local}>{render_children(elem, ctx)}</{local}>"
    # unknown forester element — keep its content, flag it
    ctx["warnings"].append(f"{ctx['slug']}: unhandled element {tag}")
    return render_children(elem, ctx)


def render_children(elem, ctx, skip=()):
    parts = [html.escape(elem.text or "", quote=False)]
    for child in elem:
        if child not in skip:
            parts.append(render_elem(child, ctx))
        parts.append(html.escape(child.tail or "", quote=False))
    return "".join(parts).strip()


def parse_tree(slug, taxon, prefixes, base_url, warnings):
    root = ET.parse(OUTPUT_DIR / slug / "index.xml").getroot()
    fm = root.find(f"{{{FR}}}frontmatter")
    mm = root.find(f"{{{FR}}}mainmatter")
    uri = (fm.findtext(f"{{{FR}}}uri") or "").strip()
    ctx = {"slug": slug, "uri": uri, "base_url": base_url, "warnings": warnings}

    title_el = fm.find(f"{{{FR}}}title")
    title = render_children(title_el, ctx) if title_el is not None else ""
    if not title:
        warnings.append(f"{slug}: empty title — skipped")
        return None

    proofs = []
    if mm is not None:
        for child in mm.findall(f"{{{FR}}}tree"):
            child_fm = child.find(f"{{{FR}}}frontmatter")
            if child_fm is None:
                continue
            if (child_fm.findtext(f"{{{FR}}}taxon") or "").strip() == "Proof" \
                    and child_fm.find(f"{{{FR}}}uri") is None:
                proofs.append(child)

    statement = render_children(mm, ctx, skip=proofs) if mm is not None else ""
    proof_parts = []
    for p in proofs:
        p_mm = p.find(f"{{{FR}}}mainmatter")
        if p_mm is not None:
            proof_parts.append(render_children(p_mm, ctx))
    proof = "<hr>".join(part for part in proof_parts if not is_blank(part))

    if is_blank(statement):
        warnings.append(f"{slug}: empty body — skipped")
        return None
    if taxon == "Theorem" and is_blank(proof):
        warnings.append(f"{slug}: theorem has no proof — skipped")
        return None

    subject = slug.split("-")[0] if "-" in slug else ""
    if subject not in prefixes:
        warnings.append(f"{slug}: prefix {subject!r} not in forest.toml prefixes — using Forest::misc")
        subject = "misc"
    return Card(slug, taxon, f"Forest::{subject}", title, statement, proof, uri)


# ------------------------------------------------------------------ anki side

def anki(action, **params):
    payload = json.dumps({"action": action, "version": 6, "params": params}).encode()
    req = urllib.request.Request(ANKI_URL, payload, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            reply = json.load(resp)
    except (urllib.error.URLError, ConnectionRefusedError):
        sys.exit("Cannot reach AnkiConnect at localhost:8765 — is Anki open?")
    if reply.get("error"):
        sys.exit(f"AnkiConnect error on {action}: {reply['error']}")
    return reply["result"]


def ensure_models():
    existing = set(anki("modelNames"))
    src = '<div class="src"><a href="{{URI}}">source</a></div>'
    if DEF_MODEL not in existing:
        anki("createModel", modelName=DEF_MODEL,
             inOrderFields=["Title", "Content", "URI"], css=CSS,
             cardTemplates=[{"Name": "Card 1", "Front": "{{Title}}",
                             "Back": "{{FrontSide}}<hr id=answer>{{Content}}" + src}])
        print(f"created note type: {DEF_MODEL}")
    if THM_MODEL not in existing:
        anki("createModel", modelName=THM_MODEL,
             inOrderFields=["Title", "Statement", "Proof", "URI"], css=CSS,
             cardTemplates=[{"Name": "Card 1", "Front": "{{Title}}<br>{{Statement}}",
                             "Back": "{{FrontSide}}<hr id=answer>{{Proof}}" + src}])
        print(f"created note type: {THM_MODEL}")


def existing_notes():
    """uri -> note info, for every note we ever synced."""
    ids = anki("findNotes", query=f"tag:{TAG}")
    notes = anki("notesInfo", notes=ids) if ids else []
    by_uri = {}
    for note in notes:
        uri = note["fields"].get("URI", {}).get("value", "")
        if uri:
            by_uri.setdefault(uri, note)
    return by_uri


def sync_card(card, by_uri, counts):
    note = by_uri.get(card.uri)
    if note is None:
        anki("addNote", note={
            "deckName": card.deck, "modelName": card.model, "fields": card.fields,
            "tags": [TAG], "options": {"allowDuplicate": True},
        })
        counts["added"] += 1
        return
    if note["modelName"] != card.model:
        warn(f"{card.slug}: taxon changed ({note['modelName']} -> {card.model}); "
             "delete the old note in Anki and rerun")
        counts["skipped"] += 1
        return
    current = {name: f["value"] for name, f in note["fields"].items()}
    if current != card.fields:
        anki("updateNoteFields", note={"id": note["noteId"], "fields": card.fields})
        counts["updated"] += 1
    else:
        counts["unchanged"] += 1
    card_ids = note.get("cards", [])
    if card_ids:
        decks = {c["deckName"] for c in anki("cardsInfo", cards=card_ids)}
        if decks != {card.deck}:
            anki("changeDeck", cards=card_ids, deck=card.deck)
            counts["moved"] += 1


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true", help="print cards, no AnkiConnect calls")
    ap.add_argument("--no-build", action="store_true", help="skip forester build")
    args = ap.parse_args()

    if not args.no_build:
        build_forest()

    prefixes, base_url = load_config()
    warnings = []
    cards = []
    for slug, taxon in load_index():
        card = parse_tree(slug, taxon, prefixes, base_url, warnings)
        if card:
            cards.append(card)

    for w in warnings:
        warn(w)

    if args.dry_run:
        for c in cards:
            print(f"\n=== {c.slug} [{c.taxon}] deck={c.deck}")
            for name, value in c.fields.items():
                print(f"  {name}: {value[:200]}{'…' if len(value) > 200 else ''}")
        print(f"\n{len(cards)} cards, {len(warnings)} warnings (dry run)")
        return

    if anki("version") < 6:
        sys.exit("AnkiConnect version 6+ required")
    ensure_models()
    for deck in sorted({c.deck for c in cards}):
        anki("createDeck", deck=deck)

    by_uri = existing_notes()
    counts = {"added": 0, "updated": 0, "unchanged": 0, "moved": 0, "skipped": 0}
    for card in cards:
        sync_card(card, by_uri, counts)

    live = {c.uri for c in cards}
    stale = sorted(set(by_uri) - live)
    for uri in stale:
        print(f"STALE (tree gone from forest; delete manually if desired): {uri}")

    print(f"{counts['added']} added, {counts['updated']} updated, "
          f"{counts['unchanged']} unchanged, {counts['moved']} moved, "
          f"{counts['skipped']} skipped, {len(stale)} stale")


if __name__ == "__main__":
    main()
