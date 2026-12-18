"""What a build changes against a release: horizontal shaping of real text, every
glyph that was there, and every table. Exits 1, like diff, when the shaping or a glyph differs;
glyphs added and table fields are listed for the release notes."""

from __future__ import annotations

from pathlib import Path

import uharfbuzz as hb
from fontTools.pens.recordingPen import RecordingPen
from fontTools.ttLib import TTFont

from . import coverage, goldens
from .check import cases

# Set at every build, or saying which version it is.
VERSION_FIELDS = {"head": {"fontRevision", "created", "modified", "checkSumAdjustment"}, "name": {3, 5}}


def texts() -> list[str]:
    found = set(coverage.corpus_words())
    for path in sorted(coverage.CORPORA.glob("*.md")):
        found.update(line for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
    found.update(case.text for case in cases())
    found.update(golden.text for golden in goldens.load())
    return sorted(found)


def _shaped(font: hb.Font, text: str) -> tuple:
    buffer = hb.Buffer()
    buffer.add_str(text)
    buffer.guess_segment_properties()
    hb.shape(font, buffer)
    return tuple(
        (font.glyph_to_string(info.codepoint), info.cluster, position.x_advance, position.y_advance, position.x_offset, position.y_offset)
        for info, position in zip(buffer.glyph_infos, buffer.glyph_positions)
    )


def shaping(old: Path, new: Path, all_texts: list[str]) -> list[str]:
    fonts = [hb.Font(hb.Face(hb.Blob.from_file_path(path))) for path in (old, new)]
    return [text for text in all_texts if _shaped(fonts[0], text) != _shaped(fonts[1], text)]


def _drawing(font: TTFont, name: str) -> tuple:
    pen = RecordingPen()
    font.getGlyphSet()[name].draw(pen)
    return tuple(pen.value)


def _fields(table) -> dict:
    # Nested records (OS/2's panose) compare by their fields.
    return {key: vars(value) if hasattr(value, "__dict__") else value for key, value in vars(table).items() if not key.startswith("_") and key != "tableTag"}


def tables(old: TTFont, new: TTFont) -> tuple[list[str], list[str]]:
    """(glyphs changed or removed, other differences)"""

    changed, notes = [], []
    old_glyphs, new_glyphs = old.getGlyphOrder(), new.getGlyphOrder()
    if new_glyphs[: len(old_glyphs)] != old_glyphs:
        notes.append("glyph order: the old glyphs moved")
    for name in old_glyphs:
        if name not in new_glyphs:
            changed.append(f"{name}: removed")
        elif _drawing(old, name) != _drawing(new, name) or old["hmtx"][name] != new["hmtx"][name]:
            changed.append(f"{name}: outline or advance")
    added = [name for name in new_glyphs if name not in old_glyphs]
    if added:
        notes.append(f"glyphs added: {' '.join(added)}")
    for tag in sorted((set(old.keys()) | set(new.keys())) - {"GlyphOrder", "glyf", "hmtx", "loca"}):
        if tag not in new:
            notes.append(f"{tag}: removed")
        elif tag not in old:
            notes.append(f"{tag}: added")
        elif old.getTableData(tag) == new.getTableData(tag):
            continue
        elif tag == "name":
            before, after = ({(r.nameID, r.platformID, r.platEncID, r.langID): r.toUnicode() for r in font[tag].names} for font in (old, new))
            differ = sorted({key[0] for key in before.keys() | after.keys() if before.get(key) != after.get(key)} - VERSION_FIELDS["name"])
            if differ:
                notes.append(f"name: IDs {differ}")
        elif tag in ("GSUB", "GPOS"):
            notes += _layout(tag, old[tag].table, new[tag].table)
        elif tag == "post":
            if _fields(old[tag]) | {"extraNames": None, "mapping": None} != _fields(new[tag]) | {"extraNames": None, "mapping": None}:
                notes.append("post: fields")
        else:
            try:
                before, after = _fields(old[tag]), _fields(new[tag])
            except TypeError:
                notes.append(f"{tag}: differs")
                continue
            differ = [key for key in before.keys() | after.keys() if before.get(key) != after.get(key) and key not in VERSION_FIELDS.get(tag, ())]
            if differ:
                notes.append(f"{tag}: " + ", ".join(f"{key} {before.get(key)} → {after.get(key)}" for key in sorted(differ)))
    return changed, notes


def _layout(tag: str, old, new) -> list[str]:
    from io import StringIO

    from fontTools.misc.xmlWriter import XMLWriter

    def xml(lookup, font) -> str:
        out = StringIO()
        lookup.toXML(XMLWriter(out), font)
        return out.getvalue()

    notes = []
    old_lookups, new_lookups = old.LookupList.Lookup, new.LookupList.Lookup
    differ = [index for index in range(min(len(old_lookups), len(new_lookups))) if xml(old_lookups[index], None) != xml(new_lookups[index], None)]
    if differ:
        notes.append(f"{tag}: lookups changed {differ}")
    if len(new_lookups) != len(old_lookups):
        notes.append(f"{tag}: lookups {len(old_lookups)} → {len(new_lookups)}")

    def features(table) -> dict:
        found = {}
        for record in table.FeatureList.FeatureRecord:
            found.setdefault(record.FeatureTag, set()).update(record.Feature.LookupListIndex)
        return found

    before, after = features(old), features(new)
    for feature in sorted(before.keys() | after.keys()):
        if before.get(feature) != after.get(feature):
            notes.append(f"{tag}: {feature} lookups {sorted(before.get(feature, []))} → {sorted(after.get(feature, []))}")

    def systems(table) -> dict:
        found = {}
        for script in table.ScriptList.ScriptRecord:
            for language, system in [("dflt", script.Script.DefaultLangSys), *((r.LangSysTag, r.LangSys) for r in script.Script.LangSysRecord)]:
                found[f"{script.ScriptTag}/{language}"] = sorted(table.FeatureList.FeatureRecord[i].FeatureTag for i in system.FeatureIndex)
        return found

    before, after = systems(old), systems(new)
    for system in sorted(before.keys() | after.keys()):
        if before.get(system) != after.get(system):
            notes.append(f"{tag}: {system} adds {sorted(set(after.get(system, [])) - set(before.get(system, [])))}, drops {sorted(set(before.get(system, [])) - set(after.get(system, [])))}")
    return notes


def run(old: Path, new: Path) -> bool:
    """Print what changed in each font of *old* that *new* has too; True when the shaping or an
    existing glyph differs."""

    all_texts = texts()
    differs = False
    print(f"{new} against {old}: {len(all_texts):,} texts shaped left to right in each font")
    for old_path in sorted(old.glob("*.ttf")):
        new_path = new / old_path.name
        if not new_path.exists():
            print(f"{old_path.name}: not in {new}")
            continue
        unlike = shaping(old_path, new_path, all_texts)
        changed, notes = tables(TTFont(old_path), TTFont(new_path))
        differs = differs or bool(unlike or changed)
        print(f"{old_path.name}: shaping {len(all_texts) - len(unlike):,}/{len(all_texts):,} the same; glyphs changed or removed: {len(changed)}")
        for text in unlike[:10]:
            print(f"  shapes differently: {text[:40]!r}")
        for line in changed[:20] + notes:
            print(f"  {line}")
    return differs
