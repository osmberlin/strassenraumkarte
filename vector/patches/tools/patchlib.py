"""Shared helpers of the patch scripts in this folder.

Every replacement states how often its anchor occurs, so a changed upstream stops the script
instead of producing half a patch. Paths are relative to `vector/`.
"""
import re
from pathlib import Path

GL = Path("node_modules/maplibre-gl")
SPEC = Path("node_modules/@maplibre/maplibre-gl-style-spec/dist")
NOTE = "[strassenraumkarte patch]"

# Since 6.23 both bundles hold a full copy of the shared code (style spec, paint properties, buckets).
MAIN = GL / "dist/maplibre-gl-dev.mjs"
WORKER = GL / "dist/maplibre-gl-worker-dev.mjs"
TYPES = GL / "dist/maplibre-gl.d.ts"
SPEC_JSON = [SPEC / "reference/v8.json.mjs", SPEC / "index.cjs"]
SPEC_TYPES = SPEC / "index.d.ts"


def edit(path, *pairs):
    """Replace each `(old, new)` or `(old, new, count)` in one file."""
    text = path.read_text()
    for old, new, *n in pairs:
        n = n[0] if n else 1
        assert text.count(old) == n, (path.name, text.count(old), old[:120])
        text = text.replace(old, new)
    path.write_text(text)


def edit_shader(name, *pairs):
    """Like `edit`, inside the one line of the main bundle that holds the shader program `name`."""
    text = MAIN.read_text()
    lines = re.findall(rf"^\t{name}: prepare\(.*$", text, re.M)
    assert len(lines) == 1, (name, len(lines))
    line = lines[0]
    for old, new, *n in pairs:
        n = n[0] if n else 1
        assert line.count(old) == n, (name, line.count(old), old[:120])
        line = line.replace(old, new)
    MAIN.write_text(text.replace(lines[0], line))


def add_property(name, before, doc, *, type="number", default=0, ts=None, evaluated=None, data_driven=False, parameters=("zoom", "global-state"), layer=None, group="paint", **rest):
    """Add a paint property (`group="layout"`: a layout property) in front of the property `before`: spec JSON, property tables and types.

    `ts` is its type in a style, `evaluated` the one in the renderer (default: the same).
    `layer`: its type, if the name does not start with it.
    """
    layer = layer or name.split("-")[0]
    group = f"{group}_{layer}"

    def js(value, indent):
        import json
        if isinstance(value, dict):
            rows = [f'{indent}\t"{k}": {js(v, indent + chr(9))}' for k, v in value.items()]
            return "{\n" + ",\n".join(rows) + f"\n{indent}}}"
        return json.dumps(value)

    entry = {"type": type, "default": default, **rest}
    if type == "enum":
        entry["values"] = {v: {} for v in rest["values"]}
    if type != "enum":
        params = ("zoom", "feature") if data_driven else parameters
        entry["expression"] = {"interpolated": True, "parameters": list(params)}
    else:
        entry["expression"] = {"interpolated": False, "parameters": list(parameters)}
    entry["property-type"] = "data-driven" if data_driven else "data-constant"
    for path in [MAIN, WORKER, *SPEC_JSON]:
        text = path.read_text()
        found = re.findall(rf'^(\t+)"{before}": \{{\n', text, re.M)
        assert len(found) == 1, (path.name, before, len(found))
        anchor = f'{found[0]}"{before}": {{\n'
        text = text.replace(anchor, f'{found[0]}"{name}": {js(entry, found[0])},\n{anchor}')
        path.write_text(text)

    kind = "DataDrivenProperty" if data_driven else "DataConstantProperty"
    for path in [MAIN, WORKER]:
        text = path.read_text()
        found = re.findall(rf'^\t"{before}": new Data\w+\(', text, re.M)
        assert len(found) == 1, (path.name, before, len(found))
        edit(path, (found[0], f'\t"{name}": new {kind}(latest["{group}"]["{name}"], "{name}"),\n{found[0]}'))

    ts = ts or "number"
    evaluated = evaluated or ts
    text = TYPES.read_text()
    text, n = re.subn(rf'^  "{before}": (?=Data\w+Property<)', f'  "{name}": {kind}<{evaluated}>;\n\\g<0>', text, flags=re.M)
    assert n == 1, (before, n)
    text, n = re.subn(rf'^  "{before}": (?!Data\w+Property<)', f'  "{name}": {f"PossiblyEvaluatedPropertyValue<{evaluated}>" if data_driven else evaluated};\n\\g<0>', text, flags=re.M)
    assert n == 1, (before, n)
    TYPES.write_text(text)

    value = ts if type == "enum" else f"{'DataDrivenPropertyValueSpecification' if data_driven else 'PropertyValueSpecification'}<{ts}>"
    text = SPEC_TYPES.read_text()
    text, n = re.subn(rf'^( +)"{before}"\?:', lambda m: f'{m[1]}/** {NOTE} {doc} */\n{m[1]}"{name}"?: {value};\n{m[0]}', text, flags=re.M)
    assert n == 2, (before, n)
    SPEC_TYPES.write_text(text)
