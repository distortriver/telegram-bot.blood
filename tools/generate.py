"""Writes types.blood and methods.blood from a machine-readable copy of the Telegram Bot API.

    python tools/generate.py              downloads the pinned copy
    python tools/generate.py api.json     reads a local one

To move to a newer Bot API, set SPEC_COMMIT to a newer commit of
https://github.com/PaulSonOfLars/telegram-bot-api-spec (MIT) and run it again.
"""
import json
import re
import sys
import urllib.request
from pathlib import Path

SPEC_COMMIT = "dec1bc21faace4d2b34469f0a1d72fe730c8bb8a"
SPEC_URL = f"https://raw.githubusercontent.com/PaulSonOfLars/telegram-bot-api-spec/{SPEC_COMMIT}/api.min.json"
ROOT = Path(__file__).resolve().parent.parent

# An optional object bigger than this many bytes goes on the heap, so a Message stays cheap to move.
BOX_OVER = 256
TAGS = ("type", "status", "source")
# Blood keywords that are field names in the API.
RENAME = {"type": "kind"}
# The unions the API writes as a list of types in a field. The key is the sorted list.
INLINE_UNIONS = {
    ("ForceReply", "InlineKeyboardMarkup", "ReplyKeyboardMarkup", "ReplyKeyboardRemove"): "ReplyMarkup",
    ("InputMediaAnimation", "InputMediaAudio", "InputMediaDocument", "InputMediaPhoto", "InputMediaVideo", "InputMediaVoiceNote"): "InputRichMedia",
    ("InputMediaAudio", "InputMediaDocument", "InputMediaLivePhoto", "InputMediaPhoto", "InputMediaVideo"): "InputMedia",
}
UNION_DOCS = {
    "ReplyMarkup": "What to show under a message: an inline keyboard, a reply keyboard, or a request to remove one or to reply.",
    "InputRichMedia": "The media of an [[InputRichMessageMedia]].",
}
# Written by hand in telegram.blood, or below.
HANDMADE = {"InputFile", "Update", "ResponseParameters", "MaybeInaccessibleMessage", "RichText"}
HAND_SIZES = {"InputFile": 64, "ChatId": 32, "MaybeInaccessibleMessage": 32, "Value": 48}


def snake(name):
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def pascal(name):
    return "".join(w[:1].upper() + w[1:] for w in name.split("_"))


def doc(lines, indent=""):
    out = []
    for line in lines:
        line = " ".join(line.split())
        if line:
            out.append(f"{indent}/// {line}")
    return out


def quoted(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Api:
    def __init__(self, spec):
        self.version = spec["version"]
        self.types = spec["types"]
        self.methods = spec["methods"]
        self.unions = {n: list(t["subtypes"]) for n, t in self.types.items() if t.get("subtypes") and n not in HANDMADE}
        for key, name in INLINE_UNIONS.items():
            self.unions.setdefault(name, list(key))
        self.structs = {n: t for n, t in self.types.items() if n not in self.unions and n not in HANDMADE}
        self.sizes = {}
        self.group = self.cycles()
        self.uploads = self.with_uploads()

    # A field's Blood type, before Option and Boxed: (type, name of the object it holds inline or None).
    def base(self, field):
        kinds, about = field["types"], field.get("description", "")
        if "InputFile" in kinds or (kinds == ["String"] and "attach://" in about):
            return "InputFile", "InputFile"
        if sorted(kinds) == ["Integer", "String"]:
            return "ChatId", "ChatId"
        if len(kinds) > 1:
            many = all(k.startswith("Array of ") for k in kinds)
            name = INLINE_UNIONS[tuple(sorted(k.removeprefix("Array of ") for k in kinds))]
            return (f"Vec<{name}>", None) if many else (name, name)
        return self.one(kinds[0])

    def one(self, kind):
        if kind.startswith("Array of "):
            return f"Vec<{self.one(kind.removeprefix('Array of '))[0]}>", None
        plain = {"String": "str", "Integer": "i64", "Float": "f64", "Boolean": "bool"}.get(kind)
        if plain:
            return plain, None
        assert kind in self.types, f"unknown type {kind}"
        return kind, kind

    # Types that would hold themselves inline share a group number.
    def cycles(self):
        edges = {n: {self.base(f)[1] for f in t.get("fields", [])} - {None} for n, t in self.structs.items()}
        edges.update({n: set(v) for n, v in self.unions.items()})
        rich = [x for x in self.types["RichText"]["subtypes"] if x in self.types]
        edges["RichText"] = set(rich)
        edges["MaybeInaccessibleMessage"] = {"Message"}

        def reach(start):
            seen, todo = set(), list(edges.get(start, ()))
            while todo:
                x = todo.pop()
                if x not in seen:
                    seen.add(x)
                    todo += edges.get(x, ())
            return seen

        self.reach = {n: reach(n) for n in edges}
        return {n: frozenset(m for m in self.reach[n] if n in self.reach.get(m, ())) for n in edges}

    def size(self, name):
        if name in HAND_SIZES:
            return HAND_SIZES[name]
        if name not in self.sizes:
            self.sizes[name] = 0
            if name in self.unions:
                self.sizes[name] = 8 + max(self.size(x) for x in self.unions[name])
            elif name == "RichText":
                self.sizes[name] = 8 + max(self.size(x) for x in self.types[name]["subtypes"] if x in self.types)
            else:
                self.sizes[name] = sum(self.field_size(name, f) for f in self.structs[name].get("fields", []))
        return self.sizes[name]

    def field_size(self, owner, field):
        if self.boxed(owner, field):
            return 24 + (0 if field["required"] else 8)
        kind, held = self.base(field)
        size = self.size(held) if held else {"str": 24, "i64": 8, "f64": 8, "bool": 1}.get(kind, 24)
        return size + (0 if field["required"] else 8)

    def boxed(self, owner, field):
        held = self.base(field)[1]
        # MaybeInaccessibleMessage already keeps its message on the heap.
        if held in (None, "MaybeInaccessibleMessage"):
            return False
        if held in self.group.get(owner, ()):
            return True
        return not field["required"] and self.size(held) > BOX_OVER

    # Every type that can hold an InputFile, at any depth.
    def with_uploads(self):
        def holds(fields):
            found = set()
            for f in fields:
                name = re.sub(r"^(Vec<)+|>+$", "", self.base(f)[0])
                found.add(name)
            return found

        direct = {n: holds(t.get("fields", [])) for n, t in self.structs.items()}
        direct.update({n: set(v) for n, v in self.unions.items()})
        found = {"InputFile"}
        while True:
            more = {n for n, inner in direct.items() if n not in found and inner & found}
            if not more:
                return found
            found |= more

    def tag(self, name):
        for f in self.types.get(name, {}).get("fields", []):
            if f["name"] in TAGS and f["required"]:
                hit = re.search(r"(?:must be|always) [“\"]?([a-z0-9_]+)[”\"]?\.?$", f.get("description", "").split(". ")[0].rstrip())
                if hit:
                    return f["name"], hit[1]
        return None


def field_lines(api, owner, field):
    name = field["name"]
    kind, _ = api.base(field)
    if api.boxed(owner, field):
        kind = f"Boxed<{kind}>"
    out = doc([field.get("description", "")], "    ")
    attrs, value = [], ""
    if name in RENAME:
        attrs.append(f'rename: "{name}"')
    tag = api.tag(owner)
    if not field["required"]:
        attrs.append("omit_empty")
        kind, value = f"Option<{kind}>", " = .None"
    elif tag and tag[0] == name:
        value = f' = "{tag[1]}"'
    elif name in ("force_reply", "remove_keyboard") and kind == "bool":
        value = " = true"
    if attrs:
        out.append(f"    @std.Json({', '.join(attrs)})")
    out.append(f"    pub {RENAME.get(name, name)}: {kind}{value},")
    return out


def files_lines(api, name, fields):
    """Adds every upload in the value to a form."""
    out = [f"impl Files for {name} {{", "    fn put(x: Self, mut form: Form) {"]
    for f in fields:
        if holds_file(api, f):
            out.append(f"        put_files(x.{RENAME.get(f['name'], f['name'])}, mut form)")
    return out + ["    }", "}", ""]


def holds_file(api, field):
    return re.sub(r"^(Vec<)+|>+$", "", api.base(field)[0]) in api.uploads


def struct_lines(api, name, about, fields):
    out = doc(about) + ["@derive(std.Json)"]
    if not fields:
        return out + [f"pub struct {name} {{}}", ""]
    out.append(f"pub struct {name} {{")
    for f in fields:
        out += field_lines(api, name, f)
    out += ["}", ""]
    if name in api.uploads or any(holds_file(api, f) for f in fields):
        out += files_lines(api, name, fields)
    return out


def variant(union, name):
    """MessageOriginUser in MessageOrigin is `.User`; InputTextMessageContent in InputMessageContent is `.Text`."""
    if union in ("ReplyMarkup", "InputMessageContent"):
        for cut in ("MessageContent", "Markup"):
            name = name.removesuffix(cut)
        return name.removeprefix("Input") or name
    for prefix in (union, "InputMedia"):
        if name.startswith(prefix) and name != prefix:
            return name.removeprefix(prefix)
    return name


def union_lines(api, name):
    members = [(variant(name, m), m, api.tag(m)) for m in api.unions[name]]
    assert len({v for v, _, _ in members}) == len(members), name
    about = api.types.get(name, {}).get("description") or [UNION_DOCS[name]]
    about = [re.split(r"(?:It |Currently, it |Telegram clients currently |Currently, the following )?(?:can be |should be |support |\d* ?types)", about[0])[0].strip() or about[0]]
    tags = [t for _, _, t in members]
    readable = all(tags) and len(set(tags)) == len(tags) and len({t[0] for t in tags}) == 1
    out = doc(about) + [f"pub enum {name} {{"]
    out += [f"    {v}({m})," for v, m, _ in members]
    if readable:
        out += ["    /// A kind this version of the library doesn't know, as it came.", "    Unknown(std.json.Value),"]
    out += ["}", "", f"impl std.Json for {name} {{", "    fn to_json(x: Self, mut out: [u8], mut at: u64) {", "        match x {"]
    out += [f"            .{v}(v) => {m}.to_json(v, mut out, mut at)," for v, m, _ in members]
    if readable:
        out.append("            .Unknown(v) => std.json.Value.to_json(v, mut out, mut at),")
    out += ["        }", "    }"]
    out.append(f"    fn from_json(bytes: [u8], mut at: u64) -> Self fails {{ std.json.Bad }} {{ {name}.from_json_at(bytes, mut at, 0)? }}")
    out.append("    fn from_json_at(bytes: [u8], mut at: u64, depth: u64) -> Self fails { std.json.Bad } {")
    if readable:
        out.append(f'        match tag_at(bytes, at, "{tags[0][0]}")? {{')
        out += [f'            "{t[1]}" => .{v}({m}.from_json_at(bytes, mut at, depth)?),' for v, m, t in members]
        out += ["            _ => .Unknown(std.json.Value.from_json_at(bytes, mut at, depth)?),", "        }"]
    else:
        out.append(f'        fail send_only("{name}", at)')
    out += ["    }", f'    fn absent() -> Self fails {{ std.json.Bad }} {{ fail missing("{name}") }}', "}", ""]
    if name in api.uploads:
        out += [f"impl Files for {name} {{", "    fn put(x: Self, mut form: Form) {", "        match x {"]
        rest = False
        for v, m, _ in members:
            if m in api.uploads:
                out.append(f"            .{v}(v) => put_files(v, mut form),")
            else:
                rest = True
        if rest or readable:
            out.append("            _ => {},")
        out += ["        }", "    }", "}", ""]
    return out


def update_lines(api):
    fields = [f for f in api.types["Update"]["fields"] if f["name"] != "update_id"]
    out = doc(["What happened: an [[Update]] carries exactly one of these."]) + ["pub enum UpdateKind {"]
    for f in fields:
        out += doc([f["description"].removeprefix("Optional. ")], "    ")
        out.append(f"    {pascal(f['name'])}({f['types'][0]}),")
    out += [
        "    /// An update this version of the library can't read: a new kind, or a known one in a new shape.",
        "    /// `name` is its key in the JSON and `value` what was under it.",
        "    Unknown { name: str, value: std.json.Value },",
        "}",
        "",
        "/// Reads the payload that stands under `name` in an update.",
        "priv fn update_kind(name: str, c: std.json.Cursor) -> UpdateKind fails { std.json.Bad } {",
        "    match name {",
    ]
    out += [f'        "{f["name"]}" => .{pascal(f["name"])}(c.decode<{f["types"][0]}>()?),' for f in fields]
    out += ["        _ => .Unknown { name: name.clone(), value: c.decode<std.json.Value>()? },", "    }", "}", ""]
    out += ["priv fn put_update_kind(k: UpdateKind, mut out: [u8], mut at: u64) {", "    match k {"]
    out += [f"        .{pascal(f['name'])}(v) => {f['types'][0]}.to_json(v, mut out, mut at)," for f in fields]
    out += ["        .Unknown { value, .. } => std.json.Value.to_json(value, mut out, mut at),", "    }", "}", ""]
    out += doc(["The name of this kind in the Bot API, such as `callback_query`. `allowed_updates` takes these names."])
    out += ["pub fn UpdateKind.name(k: UpdateKind) -> str {", "    match k {"]
    out += [f'        .{pascal(f["name"])}(_) => "{f["name"]}",' for f in fields]
    out += ["        .Unknown { name, .. } => name.clone(),", "    }", "}", ""]
    return out


def rich_lines(api):
    members = [(variant("RichText", m), m, api.tag(m)[1]) for m in api.types["RichText"]["subtypes"] if m in api.types]
    out = doc(["Formatted text in a rich message: plain text, a list of parts, or one of the styles."])
    out += ["pub enum RichText {", "    Text(str),", "    List(Vec<RichText>),"]
    out += [f"    {v}({m})," for v, m, _ in members]
    out += ["    /// A kind this version of the library doesn't know, as it came.", "    Unknown(std.json.Value),", "}", ""]
    out += ["impl std.Json for RichText {", "    fn to_json(x: Self, mut out: [u8], mut at: u64) {", "        match x {"]
    out += ["            .Text(v) => put(v, mut out, mut at),", "            .List(v) => put(v, mut out, mut at),"]
    out += [f"            .{v}(v) => {m}.to_json(v, mut out, mut at)," for v, m, _ in members]
    out += ["            .Unknown(v) => std.json.Value.to_json(v, mut out, mut at),", "        }", "    }"]
    out.append("    fn from_json(bytes: [u8], mut at: u64) -> Self fails { std.json.Bad } { RichText.from_json_at(bytes, mut at, 0)? }")
    out.append("    fn from_json_at(bytes: [u8], mut at: u64, depth: u64) -> Self fails { std.json.Bad } {")
    out.append("        match first(bytes, at) {")
    out.append("            '\"' => return .Text(get<str>(bytes, mut at, depth)?),")
    out.append("            '[' => return .List(get<Vec<RichText>>(bytes, mut at, depth)?),")
    out.append("            _ => {},")
    out.append("        }")
    out.append('        match tag_at(bytes, at, "type")? {')
    out += [f'            "{t}" => .{v}({m}.from_json_at(bytes, mut at, depth)?),' for v, m, t in members]
    out += ["            _ => .Unknown(std.json.Value.from_json_at(bytes, mut at, depth)?),", "        }", "    }"]
    out += ['    fn absent() -> Self fails { std.json.Bad } { fail missing("RichText") }', "}", ""]
    return out


def method_lines(api, name, method):
    fields, params = method.get("fields", []), name[0].upper() + name[1:]
    out, about = [], method.get("description") or [f"The Bot API method {name}."]
    returns = method["returns"]
    if returns == ["Boolean"]:
        kind = "()"
    elif len(returns) > 1:
        assert sorted(returns) == ["Boolean", "Message"], name
        kind = "Edited"
    else:
        kind = api.one(returns[0])[0]
    if fields:
        out += struct_lines(api, params, [f"What [[Bot.{snake(name)}]] takes."], fields)
    out += doc(about + [method["href"]])
    arg = f", p: {params}" if fields else ""
    result = "" if kind == "()" else f" -> {kind}"
    out.append(f"pub fn Bot.{snake(name)}(b: Bot{arg}){result} needs {{ http.Client }} fails {{ Error }} {{")
    read = "done" if kind == "()" else f"answer<{kind}>"
    if not fields:
        call = f'call(b, "{name}", "{{}}")'
    elif name == "getUpdates":
        call = f'call_waiting(b, "{name}", std.json.encode(p), p.timeout ?? 0)'
    elif any(holds_file(api, f) for f in fields):
        call = f'call_form(b, "{name}", p)'
    else:
        call = f'call(b, "{name}", std.json.encode(p))'
    out.append(f"    {read}(b, {call}?)?")
    return out + ["}", ""]


def main():
    raw = Path(sys.argv[1]).read_bytes() if len(sys.argv) > 1 else urllib.request.urlopen(SPEC_URL, timeout=60).read()
    api = Api(json.loads(raw))
    clash = {m[0].upper() + m[1:] for m in api.methods} & (set(api.types) | set(api.unions))
    assert not clash, clash
    head = [f"/// Generated by tools/generate.py from {api.version}. Don't edit it by hand.", "namespace telegram", ""]

    types = list(head) + update_lines(api) + rich_lines(api)
    for name, t in api.structs.items():
        types += struct_lines(api, name, t.get("description", []), t.get("fields", []))
    for name in api.unions:
        types += union_lines(api, name)
    methods = list(head) + doc(["The version of the Bot API this package was generated from."])
    methods += [f"pub const API_VERSION: str = {quoted(api.version.removeprefix('Bot API '))}", ""]
    for name, m in api.methods.items():
        methods += method_lines(api, name, m)
    for file, lines in (("types.blood", types), ("methods.blood", methods)):
        (ROOT / file).write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8", newline="\n")
    print(f"{api.version}: {len(api.types)} types, {len(api.methods)} methods, {len(api.uploads) - 1} types with files")


if __name__ == "__main__":
    main()
