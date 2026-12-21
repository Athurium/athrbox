#!/usr/bin/env python3
"""Publish gate: refuse a public AthuriumBox snapshot that breaks CONTRACT §3.

Checks every path given: the publish directory, its index.html, or the page JSON.

- structure (rules 1, 3): no key outside schema/public_fields.json; every value has its declared
  type; placeholders are exactly {"masked": true} (or the merged {"masked": true, "group":
  "private"} in today.byProject); titles carry no ticket id, e-mail, IP, path, URL or secret.
  HTML must embed its data as `window.GB = {...}` and that payload is checked the same way.
- cross-field (rules 4, 7): private commits have null branch / hash / url / machine / author, `t` on
  the hour and a masked repo; Gitea commits are never public; private byProject rows are the merged
  row; hidden blocks are []. Commit files (S17 R09): a non-empty `files` only on a commit that is
  public, pushed and from GitHub, at most 50 entries, and `nFiles` (a count) at least that long.
  `author` must be a configured login (`authors`), never free text.
- visibility (review H1): public repos and private names are derived here from the private page
  (--private), not taken from the exporter. A name is public only if every occurrence is public
  and not Gitea; a name that is both allowlisted / shown and private is rejected.
- name list (rule 6): terms from .local/redact_terms.local.json and the derived private names
  (repos, Text values, private commit ids and hosts, telling branch parts) must not occur
  anywhere (file paths included); a branch part is exempt only when it spells a public repo name, is
  listed in `branchFragments` (R10, D4), or is a word of the page's own web/ code (A9, page_code_words(): read from
  the web/ working tree, so scripts/check_web_terms.py, the pre-commit check, exempts only the words of web/ at HEAD
  and catches a codename first written into web/ by the commit; a branch part that is a component of a private name, term, keyword or project is never exempt;
  a private commit title in a "redacted" snapshot may not hold a part exempt only by A9); telling branch parts (weak words) are exempt only inside a non-data <script> / <style>
  body that is byte-for-byte a web/ .js / .css file as hub.page.bundle() inlines it (public code,
  comments and licence headers included). Any other body counts as markup (fail closed). So is (A9b) a name derived
  from the private page (not a term, keyword or privateProjects entry) that is as a whole a word of that web/ code, such
  as a private project called like a code word: searched everywhere else, not inside those verbatim bodies (a word of
  the index.html template only is still found in the markup, so it still stops publishing). Any other such derived
  single-word ASCII name (not a commit id or URL host, no `match: substring`) is matched inside those verbatim bodies as a whole word only, not as a
  substring running across identifiers (A9c: "cases" in toLowerCase().slice); elsewhere as usual. Text is NFKC-normalised, format characters dropped and Cyrillic / Greek look-alikes
  folded. Long terms (5+ letters or digits, or non-Latin): substring of the letters-and-digits
  stream. Short terms, commit ids, branch parts: whole words, with _ / camelCase / digit / script
  changes as boundaries. `"match": {term: "substring"|"word"}` overrides. Entities, \\uXXXX,
  \\u{X}, \\xHH, CSS escapes, %-encoding and JS concatenation are undone repeatedly and every
  layer is checked.
- patterns: e-mails, IPv4/IPv6 (only <path d> / <polyline|polygon points> geometry exempt),
  absolute paths (any drive letter), LAN host names, secrets and tokens.
- single file (review M2): the publish directory holds index.html and optionally CNAME (one
  domain), nothing else. index.html, as parsed: <!doctype html>, <html> (lang only), <head>, and
  the exact CSP <meta> (see CSP below) as head's first element, with only ASCII whitespace and no
  head-closing end tag (</body> </html> </br>) before it; no <script src>, no <link> but one
  exact <link rel="icon" href="data:,">, no <base>, frames or forms, no URL attribute
  other than empty, #fragment, data: or a public commit link, no CSS url() / @import except data:,
  exactly one <script> holding only `window.GB = {...};`, and no other script writing GB (also
  after decoding: \\u0047B, "G"+"B"). No script body may contain <!-- or <script, and every
  "<script" in the text must be a parsed script (review 2: parser / browser disagreement).
- provenance (review 2): the snapshot's generatedAt must equal the --private page's. Public /
  private name conflicts and a CNAME holding a private name are reported with the file.
  JSON is parsed with duplicate keys refused.
- resources: no external fonts / CDN / any absolute or protocol-relative URL, except commit URLs
  of public repos and XML namespace URIs.

    python3 scripts/verify_public.py FILE... --private PRIVATE.json
        [--terms .local/redact_terms.local.json] [--config .local/public.local.toml]
    (--no-private / --no-config only for fabricated examples; a missing config is an error)

A note line gives the count (only) of private names exempt inside web/ code as words of it (A9b).
Exit status: 0 clean, 1 rejected (reasons listed; private values only as ordinals), 2 setup error
or any unexpected failure (one line, no traceback).
This file shares no code with hub/export.py on purpose: one bug must not pass both.
"""
import argparse
import functools
import html
import json
import math
import re
import sys
import tomllib
import unicodedata
import urllib.parse
from html.parser import HTMLParser
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIELDS = json.loads((ROOT / "schema" / "public_fields.json").read_text(encoding="utf-8"))["paths"]
MODEL_ID = re.compile(r"[a-z0-9][a-z0-9.\-:]{0,60}")


def _pricing_models(keys):
    out = set()
    for key in keys:
        if not isinstance(key, str):
            continue
        if "/" in key:
            parts = key.split("/")
            if len(parts) != 2 or not parts[0]:
                continue
            key = parts[1]
        if MODEL_ID.fullmatch(key):
            out.add(key)
    return out


MODELS = _pricing_models(json.loads((ROOT / "probe" / "pricing.json").read_text(encoding="utf-8"))["models"])
MASK = {"masked": True}
MASK_PRIVATE = {"masked": True, "group": "private"}
GROUP_FIELDS = ("today.byProject[].project", "usageDays[].byProject[].project")     # where the merged private row may stand
FILES_MAX = 50
PATH_MAX = 300
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")

PATTERNS = {
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"),
    "ipv4": re.compile(r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?!\w|\.\d)"),
    "ipv6": re.compile(r"(?i)(?<![\w:])(?:[0-9a-f]{1,4}:){7}[0-9a-f]{1,4}(?![\w:])"
                       r"|(?<![\w:])(?:[0-9a-f]{1,4}:){1,6}:(?:[0-9a-f]{1,4}(?::[0-9a-f]{1,4}){0,5})?(?![\w:])"),
    "path": re.compile(r"(?:/Users/|/home/|/Volumes/|/root/|/private/|/mnt/|/srv/|/var/folders/"
                       r"|(?<![\w~])~/|(?<![A-Za-z])[A-Za-z]:\\{1,2}[\w.$ -]|\\\\[A-Za-z0-9.-]+\\)"),
    "lan host": re.compile(r"(?i)\b[\w-]+(?:\.[\w-]+)*\.(?:ts\.net|home\.arpa)\b"),
    "secret": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
                         r"|\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{20,}"
                         r"|sk-[A-Za-z0-9_-]{16,}|sk_(?:live|test)_[A-Za-z0-9]{8,}|npm_[A-Za-z0-9]{20,}|hf_[A-Za-z0-9]{20,}"
                         r"|xox[a-z]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,})"
                         r"|\beyJ[\w-]{5,}\.[\w-]{5,}(?:\.[\w-]*)?"
                         r"|(?i:\b(?:password|passwd|secret|token|api[_-]?key)\s*[=:]\s*[\"']?[^\s\"'<>{}]{4,})"),
}
TITLE_EXTRA = {                  # keys differ from PATTERNS: both sets apply to titles
    "ticket": re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b"),
    "url": re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]*://"),
    "rooted path": re.compile(r"(?<![\w.])(?:~|\.{1,2})?/[\w.-]+/[\w.-]+"),
    "domain": re.compile(r"(?i)\b(?:[\w-]+\.)+[a-z]{2,}/"),
    "lan name": re.compile(r"(?i)\b[\w-]+(?:\.[\w-]+)*\.(?:local|lan|internal)\b"),   # titles only: .local is JS too
}
ABS_URL = re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]*://[^\s\"'<>()\\]*")
REL_URL = re.compile(r"(?i)(?:\b(?:src|href|srcset|action|data|poster|xlink:href)\s*=\s*[\"']?\s*"
                     r"|url\(\s*[\"']?\s*|@import\s+[\"']?\s*|\bimport\s*\(\s*[\"']|\bfetch\s*\(\s*[\"'])//")
XMLNS = re.compile(r"http://www\.w3\.org/(?:2000/svg|1999/xhtml|1999/xlink|XML/1998/namespace)")
# Inside SVG shape tags only, number-only geometry ("M1.5.5.25 ...") is not an IP address.
# Review L4: only <path d> and <polyline|polygon points> geometry is exempt from the IPv4 check.
SVG_TAGS = {"path": "d", "polyline": "points", "polygon": "points"}
SVG_TAG = re.compile(r"(?i)<(path|polyline|polygon)\b[^>]*>")
SVG_NUMBERS = r"\"[-0-9\s.,+eEMmLlHhVvCcSsQqTtAaZz]*\""
PREFIX_ONLY = re.compile(r"\*{6}|(?:feat|fix|docs|style|refactor|perf|tests?|build|ci|chore|revert|wip|merge"
                         r"|release|deps|init):")
# Review M2: the public snapshot is ONE self-contained HTML file whose head starts with this CSP.
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; "
       "font-src data:; connect-src 'none'; base-uri 'none'; form-action 'none'")
HTML_WS = "\t\n\f\r "                                       # the HTML spec's whitespace
HEAD_BREAKING_END_TAGS = {"body", "html", "br"}
CSP_ATTRS = [("http-equiv", "Content-Security-Policy"), ("content", CSP)]
FAVICON_ATTRS = [("rel", "icon"), ("href", "data:,")]          # the one <link> allowed (lane D bundle)
GB_SCRIPT = re.compile(r"\s*window\.GB\s*=\s*(.*?)\s*;?\s*", re.S)
GB_WRITE = re.compile(r"\bGB\w*\b(?:\s*(?:\.\s*[\w$]+|\[[^\]]*\]))*\s*(?:[-+*/%&|^]?=(?!=)|\+\+|--)|\bGB\w*\s*\["
                      r"|\[\s*[\"'`]GB\w*[\"'`]\s*\]"                                  # window['GB']
                      r"|\b(?:defineProperty|defineProperties|Reflect\.\w+|assign)\s*\([^)]*[\"'`]GB\w*[\"'`]")
PROTO_REL = re.compile(r"[\"'`][ \t]*[/\\][ \t]*[/\\][ \t]*[\w-]+(?:\.[\w-]+)+"        # '//host', '/\t/host', '\\host'
                       r"|[(=][/\\][ \t]*[/\\][ \t]*[\w-]+(?:\.[\w-]+)+"                   # (//host, =//host; not // comments
                       r"|\b[A-Za-z][\w+.-]*:\s*(?:\\|/\s+/|/\\)\s*[/\\]?\s*[\w-]+(?:\.[\w-]+)+")  # 'https:\\host'

DENY_TAGS = {"link", "base", "iframe", "frame", "frameset", "object", "embed", "applet", "portal", "form"}
URL_ATTRS = {"src", "srcset", "href", "action", "formaction", "poster", "background", "data", "ping", "xlink:href",
             "codebase", "cite", "longdesc", "manifest", "icon", "lowsrc", "dynsrc", "archive", "classid", "usemap"}
CSS_URL = re.compile(r"(?i)url\(\s*([\"']?)\s*(?!data:)[^)]*\)|@import")
CNAME_RX = re.compile(r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


class DuplicateKey(ValueError):
    pass


def strict_object(pairs):
    """object_pairs_hook: a repeated key could smuggle a second value past the checks (review M2a)."""
    out = {}
    for k, v in pairs:
        if k in out:
            raise DuplicateKey("duplicate key")
        out[k] = v
    return out


def _no_constant(name):
    raise ValueError("NaN / Infinity")                    # review L6


def strict_json(text):
    return json.loads(text, object_pairs_hook=strict_object, parse_constant=_no_constant)


class _Parse(HTMLParser):
    """Collects tags, attributes and script / style bodies the way a browser tokenises them."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags, self.scripts, self.styles, self._in = [], [], [], None
        self.events = []                      # document order, for the head check

    def handle_decl(self, decl):
        self.events.append(("decl", decl))

    def handle_comment(self, data):
        self.events.append(("comment", data))

    def handle_pi(self, data):
        self.events.append(("pi", data))

    def unknown_decl(self, data):
        self.events.append(("comment", data))

    def handle_starttag(self, tag, attrs):
        self.events.append(("start", tag, attrs))
        self.tags.append((tag, attrs))
        if tag in ("script", "style"):
            self._in = (tag, attrs, [])

    def handle_startendtag(self, tag, attrs):
        self.events.append(("start", tag, attrs))
        self.tags.append((tag, attrs))

    def handle_data(self, data):
        if data.strip(HTML_WS):              # HTML whitespace is ASCII only; U+00A0 / U+3000 are text
            self.events.append(("data", data))
        if self._in:
            self._in[2].append(data)

    def handle_endtag(self, tag):
        self.events.append(("end", tag))
        if self._in and tag == self._in[0]:
            (self.scripts if tag == "script" else self.styles).append((self._in[1], "".join(self._in[2])))
            self._in = None


class SetupError(Exception):
    pass


# Cyrillic / Greek letters that look Latin (review M1), folded before any comparison.
LOOKALIKE = {ord(k): v for k, v in zip(
    "аеорсухіјѕԁвкмнтАВЕКМНОРСТХІЈЅαβεικνορτυχΑΒΕΖΗΙΚΜΝΟΡΤΥΧӏԛԝ",
    "aeopcyxijsdbkmhtABEKMHOPCTXIJSabeikvoptuxABEZHIKMNOPTYXlqw")}


def clean(s):
    """NFKC, format characters (zero-width, soft hyphen, ...) removed, look-alikes folded."""
    s = unicodedata.normalize("NFKC", s)
    return "".join(ch for ch in s if unicodedata.category(ch) != "Cf").translate(LOOKALIKE)


def norm(s):
    return "".join(ch for ch in clean(s).casefold() if unicodedata.category(ch)[0] in "LN")


def words(s):
    """Word list for short terms: _ is a boundary, camelCase and letter/digit and script changes
    split words (review L2, owner's decision 2026-11-17)."""
    out, cur, prev = [], "", None
    for ch in clean(s):
        cat = unicodedata.category(ch)[0]
        if cat not in "LN":
            out.append(cur); cur, prev = "", None
            continue
        kind = "d" if cat == "N" else ("latin" if ch.isascii() else "other")
        if cur and (kind != prev or (ch.isupper() and cur[-1].islower())):
            out.append(cur); cur = ""
        cur += ch
        prev = kind
    out.append(cur)
    # "HTTPServer": an upper run followed by Capitalised word
    split = []
    for w in out:
        split.extend(x for x in re.split(r"(?<=[A-Z])(?=[A-Z][a-z])", w) if x)
    return [w.casefold() for w in split]


split_words = words          # Gate.__init__ has a local `words` (the term list)


def decodings(text, limit=8):
    """Successive decodings of text: HTML entities, \\uXXXX, \\u{X}, \\xHH, CSS \\HH, %XX and JS string
    concatenation, repeated until nothing changes (review M1)."""
    out, t = [], text
    for _ in range(limit):
        n = html.unescape(t)
        n = re.sub(r"\\u\{([0-9a-fA-F]{1,6})\}", lambda m: _chr(m.group(1)), n)
        n = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: _chr(m.group(1)), n)
        n = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: _chr(m.group(1)), n)
        n = re.sub(r"\\([0-9a-fA-F]{1,6})\s?", lambda m: _chr(m.group(1)), n)
        n = n.replace("\\/", "/")
        n = urllib.parse.unquote(n)
        n = re.sub(r"([\"'`])\s*\+\s*([\"'`])", "", n)
        if n == t:
            break
        out.append(n)
        t = n
    return out


def _chr(h):
    try:
        return chr(int(h, 16))
    except (ValueError, OverflowError):
        return ""


_HIDDEN = {}


def hide(s):
    """Refer to a private value by an ordinal only: no letters, no length (review L7)."""
    return f"[hidden #{_HIDDEN.setdefault(str(s), len(_HIDDEN) + 1)}]"


def is_mask(v):
    """Exactly {"masked": true} — `is True`, so 1 or 1.0 do not pass (review L8)."""
    return isinstance(v, dict) and set(v) == {"masked"} and v["masked"] is True


def is_group(v):
    return isinstance(v, dict) and set(v) == {"masked", "group"} and v["masked"] is True and v["group"] == "private"


def generic(path):
    return re.sub(r"\[\d+\]", "[]", path)


CONTAINERS = set()
for _p in FIELDS:
    _parts = re.split(r"(?=\.)|(?=\[\])", _p)
    for _i in range(1, len(_parts)):
        CONTAINERS.add("".join(_parts[:_i]).lstrip("."))


def vocabulary():
    words = {"other", "masked", "group", "private", "public"}
    for path, typ in FIELDS.items():
        words.update(k for k in re.split(r"[.\[\]]+", path) if k)
        kind, _, arg = typ.rstrip("?").partition(":")
        if kind in ("enum", "const"):
            words.update(arg.split("|"))
            words.update(w for v in arg.split("|") for w in re.split(r"[^A-Za-z0-9-]+", v) if w)
    return {norm(w) for w in words}


def vocabulary_parts():
    """vocabulary() plus the parts of hyphenated enum values ("claude" and "code" of claude-code). Used ONLY to
    classify branch fragments (R08): a branch claude/x says nothing, but a repo or label named "Claude" stays private."""
    words = set()
    for typ in FIELDS.values():
        kind, _, arg = typ.rstrip("?").partition(":")
        if kind in ("enum", "const"):
            words.update(w for v in arg.split("|") for w in re.split(r"[^A-Za-z0-9]+", v) if w)
    return vocabulary() | {norm(w) for w in words}


WEB_DIR = Path(__file__).resolve().parent.parent / "web"
REFERENCED = re.compile(r'<(?:script[^>]*\ssrc|link[^>]*\shref)="([^"/:]+\.(?:js|css))"')   # the files index.html inlines


def web_bodies(web=None):
    """Script / style bodies exactly as hub.page.bundle() inlines them ("\n" + the file) for every .js / .css in web/.
    A body equal to one of them is the public repository's own code. Missing web/: empty (nothing exempt).
    Only the files web/index.html references (<script src> / <link href>, as the bundler inlines them) count, and a
    symbolic link anywhere among them is a setup error (fail closed): a link could make private data look like web/ code."""
    web = Path(web or WEB_DIR)
    index = web / "index.html"
    if not web.is_dir() or not index.is_file():
        return set()
    names = REFERENCED.findall(index.read_text(encoding="utf-8"))
    out = set()
    for n in names:
        f = web / n
        if f.is_symlink() or index.is_symlink() or web.is_symlink():
            raise SetupError("web/: symbolic links are not allowed in the shipped page code")
        if f.is_file():
            out.add("\n" + f.read_text(encoding="utf-8"))
    return out


_INLINED_TAG = re.compile(r'<link rel="stylesheet" href="[a-z0-9-]+\.css">|<script src="[a-z0-9-]+\.js"></script>')


def page_code_words(web=None, read=None):
    """A9: normalised words() of the public page's own static code, as hub.page.bundle() ships it: web/index.html
    (minus the <link> / <script src> tags the bundler replaces, whose file names never ship) and every .js / .css it
    references (web_bodies()). Used ONLY to classify branch fragments: a private branch part such as "route" that is a
    word of this code reveals nothing, and the exporter cannot remove it from the page. hub/export.py keeps its own copy
    (page_code_words); tests/test_bundle_gate.py checks both give the same set. Encoded data runs (DATA_RUN, e.g. the
    base64-like art data in art.js) are left out: their random tokens are no words. Missing web/: empty; a symbolic link
    (web/, index.html or a referenced file): SetupError, checked before anything is read.
    The set comes from the web/ working tree, so a codename written into web/ would free itself here. The deployed web/
    only comes from commits that passed the pre-commit hook, and scripts/check_web_terms.py exempts only the words of
    web/ as committed at HEAD (read=: name -> text or None, another source for the same files; there git show HEAD):
    a word first added by the commit being checked cannot free itself (A9 review H1)."""
    if read is not None:
        template = read("index.html")
        if template is None:
            return frozenset()
        bodies = {"\n" + t for t in (read(n) for n in REFERENCED.findall(template)) if t is not None}
        return _code_text_words(template, bodies)
    web = Path(web or WEB_DIR)
    index = web / "index.html"
    if web.is_symlink() or index.is_symlink():
        raise SetupError("web/: symbolic links are not allowed in the shipped page code")
    if not web.is_dir() or not index.is_file():
        return frozenset()
    bodies = web_bodies(web)                                   # raises SetupError on a symbolic link
    return _code_text_words(index.read_text(encoding="utf-8"), bodies)


def _code_text_words(template, bodies):
    return _code_words("\n".join([_INLINED_TAG.sub("", template), *sorted(bodies)]))


DATA_RUN = re.compile(r"[A-Za-z0-9+/=]{64,}")


@functools.cache
def _code_words(text):
    return frozenset(n for n in map(norm, words(DATA_RUN.sub(" ", text))) if n)


def walk_items(node, path):
    """Dicts at `path` ("a.b[].c" style, list-valued at the end)."""
    nodes = [node]
    for part in path.split("."):
        many = part.endswith("[]")
        nodes = [n.get(part[:-2] if many else part) for n in nodes if isinstance(n, dict)]
        if many:
            nodes = [x for n in nodes if isinstance(n, list) for x in n]
    return [x for n in nodes if isinstance(n, list) for x in n if isinstance(x, dict)]


GENERIC_BRANCH_WORDS = {"main", "master", "dev", "develop", "development", "feature", "features", "feat", "fix",
                        "fixes", "bugfix", "hotfix", "release", "releases", "wip", "trunk", "stage", "staging",
                        "prod", "production", "test", "tests", "chore", "docs", "refactor", "update", "patch",
                        "draft", "temp", "backup", "experiment"}
SITES = [("activity", "repo"), ("today.byProject", "project"), ("code.commits", "repo"), ("code.repos", "repo"),
         ("usageDays[].byProject", "project")]
TEXT_PATHS = [p for p, t in FIELDS.items() if t.rstrip("?") == "text" and p != "activity[].branch"]


def listed_parts(fragments):
    """branchFragments (R10, D4): every entry and its parts split like a branch name, normalised."""
    return {norm(x) for w in fragments for x in [w, *re.split(r"[/\-_]+", w)] if norm(x)}


def derive(private, private_projects, with_frags=False, codes=(), fragments=(), protected=(), page_code=True):
    """Visibility and private names, read from the PRIVATE page itself — not from the exporter.
    A name is public only when every occurrence is public:true and not Gitea (review H1).
    fragments: the config's branchFragments (R10); with public repo names, words of the page vocabulary
    (vocabulary_parts(), R08) and words of the page's own static code (page_code_words(), A9: "route" of data-route),
    the only branch parts that are not private. protected: terms and keywords; a listed or page-code part that is a
    component of one of them, of a private name or of a private project stays private ("Falcon-Tools" does not free
    falcon-ledger's "falcon"). Vocabulary parts are freed without that guard (R08). page_code: True = the words of the
    web/ working tree (export, gate), a set = exactly those words (scripts/check_web_terms.py: web/ at HEAD),
    False = no A9 exemption (the private-title check of a redacted snapshot)."""
    seen = {}
    for path, key in SITES:
        for e in walk_items(private, path):
            n = e.get(key)
            if isinstance(n, str) and norm(n):
                ok = e.get("public") is True and e.get("source") != "gitea" and "gitea" not in (e.get("sources") or [])
                seen.setdefault(norm(n), [set(), True])
                seen[norm(n)][0].add(n)
                seen[norm(n)][1] = seen[norm(n)][1] and ok
    for n in private_projects:
        seen.setdefault(norm(n), [set(), True])[0].add(n)
        seen[norm(n)][1] = False
    public = {s for spellings, ok in seen.values() if ok for s in spellings}
    names = {s for spellings, ok in seen.values() if not ok for s in spellings}
    for path in TEXT_PATHS:                      # every other Text value: private unless allowlisted
        head, _, key = path.rpartition(".")
        for e in walk_items(private, head.removesuffix("[]")) if head.endswith("[]") else [private.get(head) or {}]:
            v = e.get(key) if isinstance(e, dict) else None
            if (path == "machines[].label" and isinstance(v, str) and v == e.get("id")
                    and (re.fullmatch(r"[A-Z]", v) or v in codes)):
                continue                     # unlabelled machine shows its own public code (A3)
            if isinstance(v, str) and norm(v) not in {norm(p) for p in public}:
                names.add(v)
    branches, hashes, frags = set(), set(), set()
    for path in ("activity", "code.commits"):
        for e in walk_items(private, path):
            if isinstance(e.get("repo"), str) and e["repo"] in public:
                if e.get("source") != "local" and isinstance(e.get("branch"), str):
                    branches.add(e["branch"])
            else:
                if isinstance(e.get("hash"), str):
                    hashes.add(e["hash"])
                if isinstance(e.get("branch"), str):     # review M3: telling parts of private branches
                    frags.update(f for f in re.split(r"[/\-_]+", e["branch"])
                                 if len(f) >= 4 and f.casefold() not in GENERIC_BRANCH_WORDS)
                if isinstance(e.get("url"), str):
                    host = re.sub(r"^\w+://([^/]+).*", r"\1", e["url"]).lower()
                    if host not in ("github.com", "www.github.com"):
                        hashes.add(host)
    # A branch part that spells a public repo name (e.g. the owner's profile repo) reveals nothing;
    # keeping it would make that repo both public and private and stop every publish.
    frags = {f for f in frags if norm(f) not in {norm(p) for p in public}}
    guarded = {norm(x) for w in names | set(private_projects) | set(protected) for x in [w, *re.split(r"[-/_.\s]+", w)] if norm(x)}
    listed = listed_parts(fragments) - guarded
    frags = {f for f in frags if norm(f) not in listed}
    vparts = vocabulary_parts()
    frags = {f for f in frags if norm(f) not in vparts}                  # claude of claude/x: a page word (R08)
    # A9: a word of the page's own code (route of data-route) is not private either. Not when it is a component of a
    # private name, private project, term or keyword (guarded, exact parts only): "falcon" of falcon-ledger stays private
    # even if web/ code has it, because freeing it would let a title show part of a private name. Such a part stays a
    # private name; inside verbatim web/ code only, the Gate does not search it (A9b, Gate.code_ok). A substring is not a component: "format" inside a longer
    # private word is freed, it says nothing about that word. The guard also takes the words() of each value
    # (RouteKestrel: route, kestrel). Parts of private commit ids and URL hosts are not guarded: the whole id or host
    # stays a strong private word (accepted, A9 review L2).
    if page_code is not False:
        guard = guarded | {norm(x) for w in names | set(private_projects) | set(protected) for x in words(w) if norm(x)}
        pcode = (page_code_words() if page_code is True else frozenset(page_code)) - guard
        frags = {f for f in frags if norm(f) not in pcode}
    out = (public, names | hashes | frags, branches, (hashes | frags) - names)
    return out + (frags - names - hashes,) if with_frags else out      # commit ids and hosts are always strong (R08 L1)


class Gate:
    def __init__(self, terms, private, config, page_code=True):
        """terms: parsed redact-terms JSON; private: the private page/1 the snapshot was exported
        from (None only for fabricated examples); config: parsed TOML. page_code: which page-code words free a branch
        part (A9), as in derive(): True = web/ as it is, a set = those words (check_web_terms.py: HEAD's), False = none."""
        check_terms(terms)
        check_config(config)
        allow_words = {a.casefold() for a in terms.get("allow", [])}
        self.modes = {k.casefold(): v for k, v in terms.get("match", {}).items()}
        self.allow = {k: set(v) for k, v in config.get("allow", {}).items()}
        self.private_projects = set(config.get("privateProjects", []))
        self.hidden = set(config.get("hidden", []))
        self.private_titles = config.get("privateTitles", "prefix-only")      # default: owner's decision 2026-11-17
        if self.private_titles not in ("prefix-only", "redacted"):
            raise SetupError("config privateTitles must be \"prefix-only\" or \"redacted\"")
        derive_args = dict(codes=set(config.get("codes", [])), fragments=config.get("branchFragments", []),
                           protected=[t for t in terms.get("terms", []) if t.casefold() not in allow_words]
                           + list(config.get("keywords", [])))
        public, derived, branches, whole_words, frag_words = derive(private or {}, self.private_projects, with_frags=True,
                                                                page_code=page_code, **derive_args)
        # A9 review M1: branch parts freed only as page-code words still may not stand in a private commit's title
        # (privateTitles = "redacted" keeps the scrubbed text); check_page looks for them there.
        freed = derive(private or {}, self.private_projects, with_frags=True, page_code=False, **derive_args)[4] - frag_words
        self.title_only = sorted(freed)
        self.authors = set(config.get("authors", []))
        # Weak words (R08): branch fragments only. They are searched in the window.GB data script, the decoded data values and the
        # rest of an index.html too, except inside script/style bodies that equal a web/ file byte for byte (web_bodies():
        # the public repository's own code, e.g. a comment in art.js). A fragment that is a component of a stronger word (falcon of falcon-ledger) or a substring
        # of a substring-mode one stays strong and is searched everywhere. Terms, keywords, private projects, real names,
        # private commit ids and URL hosts are always strong (derived names that are web/ code words: A9b below).
        strong = ({t.casefold() for t in terms.get("terms", [])} | {k.casefold() for k in config.get("keywords", [])}
                  | {p.casefold() for p in self.private_projects} | {n.casefold() for n in derived - whole_words})
        parts = {x for w in strong for x in re.split(r"[/\-_.\s]+", w) if x}
        sub_terms = [norm(w) for w in strong if len(norm(w)) >= 5 or self.modes.get(w) == "substring"]
        weak = {w for w in frag_words if w.casefold() not in strong and w.casefold() not in parts
                and not any(norm(w) in t for t in sub_terms)}
        # Review 2: the snapshot must come from this private page: same generatedAt (copied as is).
        self.private_generated = None if private is None else (private.get("generatedAt") or "(missing)")
        self.public_repos = public
        for f in ("activity[].repo", *GROUP_FIELDS):
            self.allow.setdefault(f, set()).update(public)
        self.allow.setdefault("activity[].branch", set()).update(branches)
        self.codes = set(config.get("codes", []))
        private_words = {t.casefold() for t in terms["terms"]} | {n.casefold() for n in derived}
        if any(c.casefold() in private_words for c in self.codes):
            raise SetupError("config codes: a code is on the private word list or a private name")
        self.keywords = [k for k in config.get("keywords", []) if k]
        owners = sorted(config.get("githubOwners", []))
        owner = "|".join(map(re.escape, owners))
        repos = "|".join(map(re.escape, sorted(self.public_repos)))
        self.repo_url = re.compile(r"https://github\.com/(?:" + owner + r")/(?:" + repos + r")/commit/[0-9a-f]{7,40}") \
            if repos and owners else None                # no configured owner: no link is public
        vocab = vocabulary()
        allowed_values = set().union(*self.allow.values()) if self.allow else set()
        runtime = [n for n in derived
                   if norm(n) and norm(n) not in vocab and n not in allowed_values
                   and not (re.fullmatch(r"[A-Z]", n) or n in self.codes)]     # codes are public by design
        words = [t for t in terms.get("terms", []) if t and t.casefold() not in allow_words]
        self.names = sorted(set(words) | set(runtime) | set(self.keywords) | self.private_projects,
                            key=lambda x: (-len(x), x))            # stable ordinals between runs
        # Commit ids and branch parts match as whole words, unless the same string is also a real
        # name, term or keyword: then the stricter substring match stays.
        stronger = {x.casefold() for x in set(words) | (set(derived) - set(whole_words)) | set(self.keywords)
                    | self.private_projects}
        for n in whole_words:
            if n.casefold() not in stronger:
                self.modes.setdefault(n.casefold(), "word")
        self.matchers = self._compile(self.names)
        self.weak = {i for i, n in enumerate(self.names, 1) if n in weak}
        # A9b: a name derived from the private page (repo, project, branch part, ...) that is as a whole a word of the
        # page's own code (a private project "quill" beside `const quill`) cannot be removed from that code, and that code is the public repository's, so
        # inside verbatim web/ bodies it reveals nothing. It is searched like a weak word there (everything but verbatim
        # web/ code) and stays a full private name everywhere else: data, markup, titles, CNAME, JSON. Before this, such
        # a name stopped every publish while it was in the page. Not for a word the owner listed as a whole (terms,
        # keywords, privateProjects) nor for private commit ids and URL hosts (always strong, R08 L1): those stay strong
        # in code too. A part of a listed word is eligible ("falcon" of falcon-ledger; R08 review M1 had kept it strong
        # in code): inside verbatim public code it says nothing about the listed word, and it stays a private name in
        # the data and titles. The code words come from this Gate's page_code (check_web_terms.py: HEAD's, so a word
        # first written into web/ by a commit is still reported there), without derive()'s guard: a guarded part ("quill"
        # of a private "x-quill") is the case this is for.
        listed = {norm(w) for w in [*words, *self.keywords, *self.private_projects] if norm(w)}
        ids_hosts = set(whole_words) - set(frag_words)
        pcode = frozenset() if page_code is False else (page_code_words() if page_code is True else frozenset(page_code))
        self.code_ok = {i for i, n in enumerate(self.names, 1)
                        if n in runtime and n not in ids_hosts and norm(n) in pcode and norm(n) not in listed}
        # A9c: any other such derived name (not listed, not a commit id or host) is matched inside verbatim web/ code as
        # whole words only, never as a substring of the letters-and-digits stream: that stream runs across identifiers,
        # so a private "cases" turned up in `s.toLowerCase().slice(0, 2)` and stopped every publish (2026-12-14). Public
        # code spelling the name across identifiers says nothing about it; the name as a word of that code still counts.
        # Everywhere else (data, markup, titles, other scripts) it keeps its substring match (in_code_ok, as A9b).
        # ASCII single-word names only (review M1: a multiword name such as orchid-batch written as orchidbatch in code
        # must still be found, and its stream collisions are rare); a non-Latin name has no word boundaries to rely on;
        # an explicit `match: substring` for the name is kept (review L1).
        self.code_word = {i: split_words(n) for i, n in enumerate(self.names, 1)
                          if i not in self.code_ok and i not in self.weak and n in runtime and n not in ids_hosts
                          and norm(n) not in listed and norm(n).isascii() and len(split_words(n)) == 1
                          and self.modes.get(n.casefold()) != "substring"}
        self.in_code_ok = self.weak | self.code_ok | set(self.code_word)   # searched outside verbatim web/ code as usual
        self.web_bodies = web_bodies()
        # A name both public and private is a contradiction the exporter must not have resolved
        # towards public (review H1): allowlists or visibility flags disagree.
        private_keys = {norm(n) for n in set(words) | set(derived) | set(self.keywords) | self.private_projects}
        shown = {v for f in ("activity[].repo", *GROUP_FIELDS) for v in self.allow.get(f, ())}
        self.conflicts = sorted(v for v in shown if norm(v) in private_keys)

    def _compile(self, names):
        """(index, 'sub', normalised) or (index, 'word', word list) per term."""
        out = []
        for i, t in enumerate(names, 1):
            n = norm(t)
            if not n:
                continue
            mode = self.modes.get(t.casefold()) or ("substring" if len(n) >= 5 or not n.isascii() else "word")
            out.append((i, "sub", n) if mode == "substring" else (i, "word", words(t)))
        return out

    # --- text checks --------------------------------------------------------------------------

    def name_hits(self, text, weak=True):
        """Ordinals of the private words found (never the words themselves). weak=False: strong words only
        (the code part of an index.html: neither weak words nor A9b code words); weak=True: every word (page data, CNAME, titles)."""
        flat, ws, hits = norm(text), None, set()
        for i, mode, pat in self.matchers:
            if not weak and i in self.code_word:            # A9c: whole words only in the code part
                mode, pat = "word", self.code_word[i]
            elif not weak and i in self.in_code_ok:
                continue
            if mode == "sub":
                if pat in flat:
                    hits.add(i)
            else:
                ws = ws if ws is not None else words(text)
                k = len(pat)
                if k and any(ws[j:j + k] == pat for j in range(len(ws) - k + 1)):
                    hits.add(i)
        return hits

    def check_text(self, text, where, is_html=False, weak=True):
        bad = []
        variants = {"raw": text}
        variants.update((f"decoded x{i}", t) for i, t in enumerate(decodings(text), 1))
        seen = set()
        for how, t in variants.items():
            for h in sorted(self.name_hits(t, weak)):
                if ("name", h) not in seen:
                    seen.add(("name", h))
                    bad.append(f"{where}: private name #{h} ({how})")
            no_svg = SVG_TAG.sub(lambda m: re.sub(r"(?i)(?<![\w-])" + SVG_TAGS[m.group(1).lower()] + r"\s*=\s*"
                                                  + SVG_NUMBERS, 'x=""', m.group(0)), t) if is_html else t
            for kind, rx in PATTERNS.items():
                for m in rx.finditer(no_svg if kind == "ipv4" else t):
                    if (kind, m.group(0)) not in seen:
                        seen.add((kind, m.group(0)))
                        bad.append(f"{where}: {kind} {hide(m.group(0))} ({how})")
            for m in ABS_URL.finditer(t):
                u = m.group(0).rstrip(".,;")
                if not (XMLNS.fullmatch(u) or (self.repo_url and self.repo_url.fullmatch(u))) and ("url", u) not in seen:
                    seen.add(("url", u))
                    bad.append(f"{where}: external URL {hide(u)} ({how})")
            for rx in (REL_URL, PROTO_REL):
                for m in rx.finditer(t):
                    if ("rel", m.group(0)) not in seen:
                        seen.add(("rel", m.group(0)))
                        bad.append(f"{where}: protocol-relative external resource ({how})")
        return bad

    # --- structure ----------------------------------------------------------------------------

    def type_ok(self, v, typ, g):
        if typ.endswith("?"):
            if v is None:
                return True
            typ = typ[:-1]
        kind, _, arg = typ.partition(":")
        if kind == "number":
            return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
        if kind == "bool":
            return isinstance(v, bool)
        if kind == "null":
            return v is None
        if kind == "text":
            return is_mask(v) or (g in GROUP_FIELDS and is_group(v)) or (
                isinstance(v, str) and v in self.allow.get(g, ()))
        if not isinstance(v, str):
            return False
        if kind == "iso":
            try:
                datetime.fromisoformat(v)
            except ValueError:
                return False
            return bool(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)", v))
        if kind == "date":
            try:
                return bool(re.fullmatch(r"\d{4}-\d\d-\d\d", v)) and bool(datetime.strptime(v, "%Y-%m-%d"))
            except ValueError:
                return False
        if kind == "title":
            return not self.title_problems(v)
        return {
            "hash": lambda: bool(re.fullmatch(r"[0-9a-f]{7,40}", v)),
            "semver": lambda: bool(re.fullmatch(r"\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)(?:\.\d+)?)?", v)),
            "enum": lambda: v in arg.split("|"),
            "const": lambda: v == arg,
            "code": lambda: bool(re.fullmatch(r"[A-Z]", v)) or v in self.codes,
            "model": lambda: v in MODELS or v == "other",
            "url": lambda: arg == "public-repo" and bool(self.repo_url and self.repo_url.fullmatch(v)),
            "path": lambda: repo_path(v),
            "author": lambda: v in self.authors and bool(LOGIN.fullmatch(v)),
        }[kind]()

    def title_problems(self, v):
        out = [k for k, rx in {**PATTERNS, **TITLE_EXTRA}.items() if rx.search(v)]
        if self.name_hits(v):
            out.append("private name")
        return out

    def check_structure(self, node, path, bad):
        g = generic(path)
        if g in FIELDS:
            typ = FIELDS[g]
            if isinstance(node, (dict, list)) and not (typ.rstrip("?") == "text" and isinstance(node, dict)):
                bad.append(f"{path}: a {type(node).__name__} where {typ} is expected")
            elif not self.type_ok(node, typ, g):
                why = ""
                if typ.rstrip("?") == "title" and isinstance(node, str):
                    why = " — contains " + ", ".join(self.title_problems(node))
                elif isinstance(node, dict):
                    why = " — placeholder must be exactly {\"masked\": true}" + (
                        " or the merged private row" if g in GROUP_FIELDS else "")
                bad.append(f"{path}: value ({type(node).__name__}, {hide(node) if isinstance(node, str) else ''}) "
                           f"is not {typ}{why}")
            return
        if g + "[]" in CONTAINERS or g + "[]" in FIELDS:
            if not isinstance(node, list):
                bad.append(f"{path}: must be a list")
                return
            for i, v in enumerate(node):
                self.check_structure(v, f"{path}[{i}]", bad)
            return
        if not path or g in CONTAINERS:
            if not isinstance(node, dict):
                bad.append(f"{path or '(root)'}: must be an object")
                return
            for k, v in node.items():
                if not isinstance(k, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*", k):
                    bad.append(f"{path or '(root)'}: key {hide(k)} not in public_fields.json")
                    continue
                self.check_structure(v, f"{path}.{k}" if path else k, bad)
            return
        head, _, key = path.rpartition(".")          # an unknown key may itself be a private word
        bad.append(f"{head + '.' if head else ''}{hide(key)}: field not in public_fields.json")

    def check_page(self, page, where):
        bad = []
        if not isinstance(page, dict):
            return [f"{where}: page data is not an object"]
        for k, v in (("schema", "athrBOX.page/1"), ("view", "public")):
            if page.get(k) != v:
                bad.append(f"{where}: {k} must be {v!r}")
        s = []
        self.check_structure(page, "", s)
        bad += [f"{where}: {x}" for x in s]
        acts = page.get("activity") if isinstance(page.get("activity"), list) else []
        for i, a in enumerate(acts):
            if not isinstance(a, dict):
                continue
            p = f"{where}: activity[{i}]"
            if a.get("source") == "gitea" and a.get("public") is not False:
                bad.append(f"{p}: gitea commits are never public")
            if a.get("public") is not True:
                if a.get("public") is not False:
                    bad.append(f"{p}: public must be true or false")
                for k in ("branch", "hash", "url", "machine", "author"):
                    if a.get(k) is not None:
                        bad.append(f"{p}: private commit keeps {k}")
                if not is_mask(a.get("repo")):
                    bad.append(f"{p}: private commit repo must be masked")
                if self.private_titles == "prefix-only" and not (
                        isinstance(a.get("title"), str) and PREFIX_ONLY.fullmatch(a["title"])):
                    bad.append(f"{p}: private commit title must be only a prefix (privateTitles = prefix-only)")
                if isinstance(a.get("title"), str) and self.title_only:
                    ws = [words(x) for x in [a["title"], *decodings(a["title"])]]
                    for f in self.title_only:
                        pat = words(f)
                        if any(w[j:j + len(pat)] == pat for w in ws for j in range(len(w) - len(pat) + 1)):
                            bad.append(f"{p}: private commit title holds a private branch part {hide(f)}")
                t = a.get("t")
                try:
                    dt = datetime.fromisoformat(t)
                    if (dt.minute, dt.second, dt.microsecond) != (0, 0, 0):
                        bad.append(f"{p}: private commit t is not on the hour")
                except (TypeError, ValueError):
                    bad.append(f"{p}: private commit t is not a time")
            else:
                if is_mask(a.get("repo")):
                    bad.append(f"{p}: public commit with a masked repo")
                if a.get("source") == "local" and a.get("branch") is not None:
                    bad.append(f"{p}: local commit keeps branch")
            # S17 R09: paths only where the repository already shows them: public, pushed, GitHub.
            # pushed alone is not enough (any remote, a private Gitea mirror included).
            files, n = a.get("files"), a.get("nFiles")
            if n is not None and not (isinstance(n, int) and not isinstance(n, bool) and n >= 0):
                bad.append(f"{p}: nFiles must be a whole count")
            if isinstance(files, list) and files:
                if not (a.get("public") is True and a.get("pushed") is True and a.get("source") == "github"):
                    bad.append(f"{p}: file paths on a commit that is not public, pushed and from GitHub")
                if len(files) > FILES_MAX:
                    bad.append(f"{p}: more than {FILES_MAX} files listed")
                if not (isinstance(n, int) and not isinstance(n, bool) and n >= len(files)):
                    bad.append(f"{p}: nFiles is missing or smaller than the file list")
        today = page.get("today") if isinstance(page.get("today"), dict) else {}
        days = [d for d in (page.get("usageDays") if isinstance(page.get("usageDays"), list) else []) if isinstance(d, dict)]
        for name, holder in [("today", today), *((f"usageDays[{n}]", d) for n, d in enumerate(days))]:
            rows = holder.get("byProject") if isinstance(holder.get("byProject"), list) else []
            for i, r in enumerate(rows):
                if isinstance(r, dict) and r.get("public") is not True and not is_group(r.get("project")):
                    bad.append(f"{where}: {name}.byProject[{i}]: private usage must be the merged private row")
                if isinstance(r, dict) and is_group(r.get("project")) and r.get("public") is not False:
                    bad.append(f"{where}: {name}.byProject[{i}]: merged private row must have public false")
                if isinstance(r, dict) and r.get("public") is True and not isinstance(r.get("project"), str):
                    bad.append(f"{where}: {name}.byProject[{i}]: a public row must show its name")       # no per-project masked rows
            if sum(1 for r in rows if isinstance(r, dict) and is_group(r.get("project"))) > 1:
                bad.append(f"{where}: {name}.byProject: more than one merged private row")
        hidden = page.get("hidden") if isinstance(page.get("hidden"), list) else []
        for h in sorted(self.hidden - set(h for h in hidden if isinstance(h, str))):
            bad.append(f"{where}: config hides {h} but the page does not")
        for h in (h for h in hidden if isinstance(h, str)):
            block = today.get("byProject") if h == "byProject" else page.get(h)
            if block not in ([], None) or (h == "byProject" and any(d.get("byProject") not in ([], None) for d in days)) or (
                    h == "machines" and any(d.get("byMachine") not in ([], None) for d in days)):
                bad.append(f"{where}: hidden block {h} is not []")
        return bad

    # --- files --------------------------------------------------------------------------------

    def check_dir(self, d):
        """The publish directory: index.html and optionally CNAME, nothing else (review M2c)."""
        d = Path(d)
        bad, entries = [], sorted(d.rglob("*"))
        for e in entries:
            rel = e.relative_to(d).as_posix()
            if e.is_symlink() or e.is_dir() or rel not in ("index.html", "CNAME"):
                bad.append(f"{d.name}/: unexpected entry #{entries.index(e) + 1} "
                           f"({'directory' if e.is_dir() else 'symlink' if e.is_symlink() else 'file'}); "
                           "only index.html and CNAME may be published")
        if not (d / "index.html").is_file():
            bad.append(f"{d.name}/: no index.html")
        cname = d / "CNAME"
        if cname.is_file() and not cname.is_symlink():
            try:
                lines = cname.read_text(encoding="ascii").strip(HTML_WS).splitlines()
            except (OSError, UnicodeDecodeError):
                lines = []
            if len(lines) != 1 or not CNAME_RX.fullmatch(lines[0].strip(HTML_WS)):
                bad.append(f"{d.name}/CNAME: must be exactly one domain name")
            elif self.name_hits(lines[0]):
                bad.append(f"{d.name}/CNAME: the domain contains a private name")
        index = d / "index.html"
        if index.is_file() and not index.is_symlink():
            bad += self.check_file(index)
        return bad

    def check_html_structure(self, text, where):
        """CSP head, one inline data script, no external or extra writers of GB (review M2b-d)."""
        bad = []
        p = _Parse()
        try:
            p.feed(text.removeprefix("\ufeff"))
            p.close()
        except Exception:                             # noqa: BLE001 — any parser failure rejects
            return bad + [f"{where}: HTML could not be parsed"], None
        # Parsed, not byte-matched: doctype, <html> (lang only), <head>, then the exact CSP meta as
        # head's first element. Only ASCII whitespace may sit between them (review 3). End tags
        # between <head> and the CSP are refused when they move the meta out of <head> in a browser
        # (</body>, </html>, </br>: "anything else" -> body); the others are ignored by the HTML
        # parser in head, or (</head>) put the meta back into head, so the CSP still applies.
        ev = p.events
        j = 3
        while j < len(ev) and ev[j][0] == "end" and ev[j][1] not in HEAD_BREAKING_END_TAGS:
            j += 1
        ok = (len(ev) > j and ev[0][0] == "decl" and ev[0][1].strip(HTML_WS).lower() == "doctype html"
              and ev[1][:2] == ("start", "html") and all(k == "lang" and re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*", v or "")
                                                         for k, v in ev[1][2])
              and ev[2] == ("start", "head", []) and ev[j] == ("start", "meta", CSP_ATTRS))
        if not ok:
            bad.append(f"{where}: must be <!doctype html>, <html>, <head> with the exact CSP <meta> as head's first element")
        if sum(1 for t, a in p.tags if t == "meta" and any(k.lower() == "http-equiv" for k, _ in a)) != 1:
            bad.append(f"{where}: exactly one http-equiv <meta> (the CSP) is allowed")
        links = [a for t, a in p.tags if t == "link"]
        if any(a != FAVICON_ATTRS for a in links) or len(links) > 1:
            bad.append(f"{where}: <link> is not allowed, except one exact <link rel=\"icon\" href=\"data:,\">")
        for tag, attrs in p.tags:
            if tag == "link" and attrs == FAVICON_ATTRS:
                continue
            if tag in DENY_TAGS - {"link"}:
                bad.append(f"{where}: <{tag}> is not allowed in the snapshot")
            for k, v in attrs:
                k, v = (k or "").lower(), (v or "").strip(HTML_WS)
                if k in URL_ATTRS and v and not v.startswith("#") and not (
                        k in ("src", "srcset", "poster") and v.lower().startswith("data:") and "," in v) and not (
                        tag == "a" and k == "href" and self.repo_url and self.repo_url.fullmatch(v)):
                    bad.append(f"{where}: <{tag} {k}=...> must be empty, #fragment or data:")
                if k == "style" and CSS_URL.search(v):
                    bad.append(f"{where}: <{tag} style> loads a resource")
                if k.startswith("on") and PROTO_REL.search(v):
                    bad.append(f"{where}: <{tag} {k}> refers to an external host")
                if k.startswith("on") and GB_WRITE.search(v):
                    bad.append(f"{where}: <{tag} {k}> writes GB")
        for attrs, body in p.styles:
            if CSS_URL.search(body):
                bad.append(f"{where}: <style> uses url() or @import that is not data:")
        data, page = [], None
        # Review 2: Python's parser and a browser disagree on "<!--<script" inside a script (the
        # browser's double-escaped state runs code the parser never reports). Refuse both strings
        # in any script body, and require every "<script" in the text to be a parsed script.
        if len(re.findall(r"(?i)<script\b", text)) != len(p.scripts) or p._in is not None:
            bad.append(f"{where}: <script> tags and parsed scripts do not match (unclosed or hidden script)")
        for attrs, body in p.scripts:
            if any((k or "").lower() == "src" for k, _ in attrs):
                bad.append(f"{where}: <script src> is not allowed; inline everything")
            if "<!--" in body or re.search(r"(?i)<script", body):
                bad.append(f"{where}: a script body contains <!-- or <script")
            m = GB_SCRIPT.fullmatch(body)
            if m and m.group(1).startswith("{"):
                data.append(m.group(1))
            elif any(GB_WRITE.search(v) for v in [body] + decodings(body)):     # also \u0047B, "G"+"B"
                bad.append(f"{where}: a script other than the data script writes GB")
        if len(data) != 1:
            bad.append(f"{where}: needs exactly one <script> holding only window.GB = {{...}}; (found {len(data)})")
        else:
            try:
                page = strict_json(data[0])
            except ValueError as e:
                bad.append(f"{where}: window.GB is not valid JSON ({'duplicate key' if isinstance(e, DuplicateKey) else 'syntax'})")
        return bad, page

    def _without_web_code(self, text):
        """The document with every non-data <script> / <style> body that is byte-for-byte a web/ file (as the bundler
        inlines it) blanked out. Everything else stays: markup, attributes, comments, <title>, the data script, and
        any script or style body that is not a verbatim web/ file (treated like markup: fail closed). None if unparsable."""
        p = _Parse()
        try:
            p.feed(text.removeprefix("\ufeff"))
            p.close()
        except Exception:                             # noqa: BLE001 — structure check reports it
            return None
        for _, body in p.scripts + p.styles:
            if body in self.web_bodies:
                text = text.replace(body, "\n", 1)
        return text

    def check_file(self, path):
        """Problems with a publish directory, its index.html or the page JSON; [] means clean.
        Name conflicts (review 2) and a private page from another run are reported here too."""
        p = Path(path)
        if p.is_dir():
            return self.check_dir(p)
        return [f"{p.name}: name is both public and private: {hide(c)}" for c in self.conflicts] + self._check_one(p)

    def _check_one(self, p):
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            return [f"{p.name}: unreadable ({e.__class__.__name__})"]
        suffix = p.suffix.lower()
        is_html = suffix in (".html", ".htm")
        if suffix not in (".json", ".html", ".htm"):
            return [f"{p.name}: only the publish directory, index.html or the page JSON can be checked; "
                    "a snapshot has no other files"]
        bad = self.check_text(text, p.name, is_html, weak=not is_html)
        if is_html:
            more, page = self.check_html_structure(text, p.name)
            bad += more
            rest = self._without_web_code(text)
            if rest is None:                       # unparsable: every word everywhere (fail closed)
                rest = text
            if self.in_code_ok:                    # weak words and A9b code words: everything but verbatim web/ code
                seen = set()
                for how, t in [("raw", rest)] + [(f"decoded x{i}", t) for i, t in enumerate(decodings(rest), 1)]:
                    for h in sorted((self.name_hits(t) & self.in_code_ok) - seen):
                        seen.add(h)
                        bad.append(f"{p.name}: private name #{h} ({how}, outside web/ code)")
            if page is None:
                return bad
        else:
            try:
                page = strict_json(text)
            except ValueError as e:
                return bad + [f"{p.name}: not valid JSON ({'duplicate key' if isinstance(e, DuplicateKey) else 'syntax'})"]
        bad += self.check_page(page, p.name)
        if self.private_generated is not None and (
                not isinstance(page, dict) or page.get("generatedAt") != self.private_generated):
            bad.append(f"{p.name}: generatedAt differs from the --private page (not exported from it)")
        values = []
        _strings(page, values)
        tag = p.name + " (decoded values)"
        known = {b.removeprefix(p.name) for b in bad}
        bad += [b for b in self.check_text("\n".join(values), tag) if b.removeprefix(tag) not in known]
        return bad


def repo_path(v):
    """Type `path`: repo-relative (no leading /), no . / .. / blank segment, no drive letter, no backslash,
    no control or format characters, at most PATH_MAX characters."""
    return (isinstance(v, str) and 0 < len(v) <= PATH_MAX and v[0] != "/" and "\\" not in v
            and not re.match(r"[A-Za-z]:", v) and all(unicodedata.category(ch)[0] != "C" for ch in v)
            and all(part.strip() and part not in (".", "..") for part in v.split("/")))


def _strings(node, out):
    if isinstance(node, dict):
        for k, v in node.items():
            out.append(str(k))
            _strings(v, out)
    elif isinstance(node, list):
        for v in node:
            _strings(v, out)
    elif isinstance(node, str):
        out.append(node)


def load_json(path, what):
    try:
        return strict_json(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SetupError(f"{what} {Path(path).name}: {e.__class__.__name__}") from None


def check_terms(t):
    """Schema of redact_terms (review H2): a misspelt key must not silently mean "no terms"."""
    if not isinstance(t, dict):
        raise SetupError("terms file is not an object")
    extra = set(t) - {"_note", "terms", "allow", "match"}
    if extra:
        raise SetupError(f"terms file: {len(extra)} unknown key(s)")
    words = t.get("terms")
    if not (isinstance(words, list) and words and all(isinstance(w, str) and w.strip() for w in words)):
        raise SetupError("terms file: terms must be a non-empty list of non-empty strings")
    if not (isinstance(t.get("allow", []), list) and all(isinstance(w, str) for w in t.get("allow", []))):
        raise SetupError("terms file: allow must be a list of strings")
    m = t.get("match", {})
    if not (isinstance(m, dict) and all(isinstance(k, str) and v in ("substring", "word") for k, v in m.items())):
        raise SetupError("terms file: match maps a term to substring or word")


CONFIG_KEYS = {"privateTitles", "hidden", "keywords", "privateProjects", "codes", "githubOwners", "allow",
               "authors", "branchFragments"}


def check_config(c):
    extra = set(c) - CONFIG_KEYS
    if extra:
        raise SetupError(f"config: unknown key(s) {sorted(extra)}")
    for k in ("hidden", "keywords", "privateProjects", "codes", "githubOwners", "authors", "branchFragments"):
        if not (isinstance(c.get(k, []), list) and all(isinstance(x, str) for x in c.get(k, []))):
            raise SetupError(f"config: {k} must be a list of strings")
    if not all(LOGIN.fullmatch(a) for a in c.get("authors", [])):
        raise SetupError("config: authors must be GitHub logins")
    if not all(x.strip() for x in c.get("branchFragments", [])):
        raise SetupError("config: branchFragments must not hold empty entries")
    if not isinstance(c.get("allow", {}), dict):
        raise SetupError("config: [allow] must be a table")
    bad = [k for k in c.get("allow", {}) if FIELDS.get(k, "").rstrip("?") != "text"]
    if bad:
        raise SetupError(f"config [allow]: not text fields {bad}")
    hideable = FIELDS["hidden[]"].partition(":")[2].split("|")
    if any(h not in hideable for h in c.get("hidden", [])):
        raise SetupError("config: unknown hidden block")


def load_toml(path):
    """Missing config is an error (review H2); --no-config passes None for fabricated examples."""
    if path is None:
        return {}
    p = Path(path).expanduser()
    if not p.is_file():
        raise SetupError(f"config {p.name} not found (--no-config only for fabricated examples)")
    try:
        return tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SetupError(f"config {p.name}: {e.__class__.__name__}") from None


def main(argv=None):
    """Every failure is a masked one-line message and exit 2; no traceback (review L5)."""
    try:
        return _main(argv)
    except SystemExit:
        raise
    except Exception as e:                                    # noqa: BLE001
        print(f"gate error ({e.__class__.__name__}); nothing was approved", file=sys.stderr)
        return 2


def _main(argv=None):
    ap = argparse.ArgumentParser(prog="verify_public")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--terms", default=str(ROOT / ".local" / "redact_terms.local.json"))
    ap.add_argument("--config", default=str(ROOT / ".local" / "public.local.toml"))
    ap.add_argument("--no-config", action="store_true", help="strictest settings; fabricated examples only")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--private", help="the private page/1 the snapshot was exported from (visibility and "
                                     "private names are derived from it, independently of the exporter)")
    g.add_argument("--no-private", action="store_true", help="fabricated examples only")
    a = ap.parse_args(argv)
    try:
        terms = load_json(a.terms, "terms file")
        private = None if a.no_private else load_json(a.private, "private page")
        if private is not None and (not isinstance(private, dict) or private.get("schema") != "athrBOX.page/1"):
            raise SetupError("--private is not a athrBOX.page/1 page")
        gate = Gate(terms, private, load_toml(None if a.no_config else a.config))
    except SetupError as e:
        print(f"setup error: {e}", file=sys.stderr)
        return 2
    total = 0
    for f in a.files:
        for b in gate.check_file(f):
            total += 1
            print(b)
    if gate.code_ok:                                          # A9b review L3: a count, never a name
        print(f"note: {len(gate.code_ok)} private name(s) not searched inside web/ code, being words of it (A9b)")
    if gate.code_word:                                        # review L2: a count, never a name
        print(f"note: {len(gate.code_word)} private name(s) matched as whole words only inside web/ code (A9c)")
    print(f"\nchecked {len(a.files)} file(s): {'REJECTED, ' + str(total) + ' problem(s)' if total else 'clean'}")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
