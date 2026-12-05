"""
cairn/redact.py — the secret scrubber. The vault is append-only, so a secret
captured once lives forever (void hides it; it stays on disk). Therefore
secrets must NEVER be written in the first place. This runs on every field
the hook captures, BEFORE vault.write.

Stdlib only (charter). Conservative by design: a false positive replaces a
token with [REDACTED:kind] — harmless. A false negative leaks a credential
into permanent storage — unacceptable. When unsure, redact.

Patterns cover the credentials that actually leak through tool output:
provider API keys, cloud keys, tokens, private-key PEM blocks, bearer/auth
headers, connection strings with inline passwords, and generic secret
assignments (api_key = "...", password: ...). A final high-entropy backstop
catches long, random-looking tokens from vendors no named pattern knows —
without hardcoding any vendor name.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter

# Tool I/O may already be JSON serialized, and URLs may use encoded delimiters.
# Recognize those boundaries without matching sk-* inside task-/desk-/risk_.
_KEY_START = r"(?:(?<![A-Za-z0-9])|(?<=\\[nrt])|(?<=\\u[0-9A-Fa-f]{4})|(?<=%[0-9A-Fa-f]{2}))"

# An environment-variable name that says it holds a secret (any prefix/suffix).
_SECRET_NAME = r"[A-Za-z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY)[A-Za-z0-9_]*"

# Field names that hold a secret in a generic key = value assignment.
_SECRET_FIELD = (r"api[_-]?key|api[_-]?token|secret|secret[_-]?key|client[_-]?secret|"
                 r"access[_-]?token|auth[_-]?token|password|passwd|pwd|private[_-]?key|"
                 r"refresh[_-]?token|session[_-]?token")

# The VALUE in a secret-named position: a whole quoted string (any characters
# up to the matching quote; backslash escapes inside double quotes), or a bare
# token that may hold ordinary punctuation but stops at whitespace, quotes and
# shell metacharacters, so it never swallows the next argument. Named groups:
# dq / sq = quoted content (the quotes themselves survive), jq = content between
# JSON-escaped quotes (\"...\") when the command sits inside a serialized field,
# bare = unquoted.
_QUOTED = (r"""(?:"(?P<dq>(?:[^"\\\r\n]|\\.){4,})"|'(?P<sq>[^'\r\n]{4,})'"""
           r"""|\\"(?P<jq>(?:[^"\\\r\n]|\\[^"\r\n]){4,}?)\\")""")
_VALUE = r"(?:" + _QUOTED + r"""|(?P<bare>[^\s'"`;|&<>(){}\[\],]{8,}))"""

# (compiled pattern, replacement label). Order matters: specific before generic.
# Narrow short-value coverage. A complete Python environment lookup is a
# reference, not the credential; only this explicit syntax gets that exemption.
_SHORT_QUOTED = _QUOTED.replace("{4,}", "{1,}")
_SHORT_VALUE = r"(?:" + _SHORT_QUOTED + r"""|(?P<bare>[^\s'"`;|&<>(){}\[\],]+))"""
_ENV_REFERENCE = r"""(?P<reference>os\.environ\[(['"])[A-Za-z_][A-Za-z0-9_]*\2\])(?=$|[\s,;)])"""

_PATTERNS: list[tuple[re.Pattern, str]] = [
    # ── named provider / cloud credentials (high precision) ──────────────
    # _KEY_START keeps the sk- / sk_ shapes from firing inside ordinary words
    # ("task-…", "desk-…", "risk_…" were masked as keys) yet still sees keys
    # that follow a literal \n / \t / \uXXXX escape or a %XX URL escape.
    (re.compile(_KEY_START + r"sk-ant-[A-Za-z0-9_-]{16,}"), "ANTHROPIC_KEY"),  # before sk- (more specific)
    (re.compile(_KEY_START + r"sk-[A-Za-z0-9_-]{16,}"),     "OPENAI_KEY"),
    (re.compile(r"AKIA[0-9A-Z]{16}"),                      "AWS_KEY"),
    (re.compile(r"ASIA[0-9A-Z]{16}"),                      "AWS_STS_KEY"),
    (re.compile(r"ghp_[A-Za-z0-9]{36}"),                   "GITHUB_PAT"),
    (re.compile(r"gho_[A-Za-z0-9]{36}"),                   "GITHUB_OAUTH"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{60,}"),          "GITHUB_FINE_PAT"),
    (re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),          "SLACK_TOKEN"),
    (re.compile(r"AIza[0-9A-Za-z_-]{35}"),                 "GOOGLE_KEY"),
    (re.compile(r"ya29\.[0-9A-Za-z_-]{20,}"),              "GOOGLE_OAUTH"),
    (re.compile(r"glpat-[A-Za-z0-9_-]{20,}"),              "GITLAB_PAT"),
    (re.compile(_KEY_START + r"sk_live_[0-9A-Za-z]{24,}"), "STRIPE_KEY"),
    (re.compile(_KEY_START + r"sk_test_[0-9A-Za-z]{24,}"), "STRIPE_TEST_KEY"),
    (re.compile(_KEY_START + r"sk_[A-Za-z0-9]{20,}"),      "API_KEY"),  # ElevenLabs etc. — generic sk_ token (Stripe sk_live_/sk_test_ matched above first)
    (re.compile(r"shpat_[A-Fa-f0-9]{32}"),                 "SHOPIFY_TOKEN"),
    # Cloudflare prefixed API tokens (cfut_ user, cfat_ account). The entropy
    # backstop misses lowercase+digit tokens, and one was captured verbatim once.
    (re.compile(_KEY_START + r"cf[a-z]t_[A-Za-z0-9_-]{20,}"), "CLOUDFLARE_TOKEN"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{6,}"),
                                                            "JWT"),
    # ── PEM private-key blocks (whole block) ─────────────────────────────
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----"
                r".*?-----END (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----",
                re.DOTALL),                                "PRIVATE_KEY"),
    # ── auth headers / bearer tokens ─────────────────────────────────────
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{12,}"),   "BEARER"),
    (re.compile(r"(?i)\bbasic\s+[A-Za-z0-9+/]{16,}={0,2}"),"BASIC_AUTH"),
    # ── connection strings with inline password ──────────────────────────
    (re.compile(r"(?i)\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://"
                r"[^\s:@/]+:[^\s:@/]+@[^\s]+"),            "DB_URL_CRED"),
    # Named Cloudflare assignments also carry unprefixed, low-entropy tokens.
    # Preserve the variable name; cover shell, PowerShell and JSON spellings.
    (re.compile(r"(?i)\b(?:CLOUDFLARE|CF)_API_(?:TOKEN|KEY)\b\\?['\"]?\s*[:=]\s*" + _VALUE), "SECRET_ASSIGN"),
    # Windows ways to SET a secret-named variable, whose separators the
    # `=` / `:` patterns can't see: setx NAME value,
    # [Environment]::SetEnvironmentVariable("NAME", "value"[, scope]) and
    # Set-Item env:NAME value.
    (re.compile(r"(?i)\bsetx(?:\.exe)?\s+\\?['\"]?" + _SECRET_NAME + r"\\?['\"]?\s+" + _VALUE), "SECRET_ASSIGN"),
    (re.compile(r"(?i)SetEnvironmentVariable\(\s*\\?['\"]" + _SECRET_NAME + r"\\?['\"]\s*,\s*" + _QUOTED), "SECRET_ASSIGN"),
    (re.compile(r"(?i)\bSet-Item\s+(?:-Path\s+)?\\?['\"]?env:" + _SECRET_NAME +
                r"\\?['\"]?\s+(?:-Value\s+)?" + _VALUE), "SECRET_ASSIGN"),
    # CLI flags that carry a secret: --api-token X, --token=X, --password X
    (re.compile(r"(?i)(?<![A-Za-z0-9-])--(?:api-?token|api-?key|auth-?token|access-?token|"
                r"token|password|secret)(?:=|\s+)" + _VALUE), "SECRET_ASSIGN"),
    # ── generic secret assignments: key = value / "key": "value" ─────────
    # (?<![A-Za-z0-9]) rather than \b so prefixed names count too:
    # DB_PASSWORD=, MY_API_KEY=, SERVICE_AUTH_TOKEN= (a `_` defeated \b).
    (re.compile(r"(?i)(?<![A-Za-z0-9])(?:" + _SECRET_FIELD + r")(?![A-Za-z0-9])\s*[:=]\s*" + _VALUE),
                                                           "SECRET_ASSIGN"),
    # A quoted key (JSON / dict) counts only with a quoted value: {"password":
    # PASSWORD_ENV} names a variable, it doesn't hold the secret.
    (re.compile(r"(?i)\\?['\"](?:[A-Za-z0-9_-]*[_-])?(?:" + _SECRET_FIELD + r")\\?['\"]\s*:\s*" + _QUOTED),
                                                           "SECRET_ASSIGN"),

    (re.compile(r"(?i)(?<![A-Za-z0-9_-])(?:token|secret)=(?!=)(?:"
                + _ENV_REFERENCE + "|" + _SHORT_VALUE + ")"), "SECRET_ASSIGN"),
    (re.compile(r"(?i)(?<![A-Za-z0-9-])--(?:token|password|secret|api-key)(?:=|[ \t]+)"
                + _SHORT_VALUE), "SECRET_ASSIGN"),
]

_MASK = "[REDACTED:{}]"
# Exactly the tokens this module writes. Only a value that IS one of these is
# treated as already masked; a mask-looking prefix proves nothing.
_KNOWN_MASKS = frozenset(_MASK.format(lab) for lab in
                         {lab for _, lab in _PATTERNS} | {"HIGH_ENTROPY"})

# ── generic high-entropy backstop ────────────────────────────────────────
# Catches long, random-looking secrets no named pattern above knows about
# (unknown/future vendors' tokens) WITHOUT hardcoding any vendor. A run must
# clear three gates to be masked: length, 3+ character classes, and Shannon
# entropy — tuned to catch real tokens while sparing hashes, UUIDs, and ids.
_ENTROPY_CANDIDATE = re.compile(r"[A-Za-z0-9_\-+/=]{28,}")


def _shannon(s):
    n = len(s)
    if n == 0:
        return 0.0
    return -sum((c / n) * math.log2(c / n) for c in Counter(s).values())


def _looks_secret(tok):
    classes = (any(c.islower() for c in tok)
               + any(c.isupper() for c in tok)
               + any(c.isdigit() for c in tok))
    return classes >= 3 and _shannon(tok) >= 3.5


# ── drive-rooted local paths are evidence, not secrets ───────────────────
# A Windows path written with forward slashes (C:/Users/me/AppData/...) is a
# long mixed-case run the backstop would mask, destroying the paths agents
# hand each other. Spared ONLY when the whole run is drive-rooted (X:/ with X
# not glued to a word) and every segment is a plain name: [A-Za-z0-9._-]{1,64},
# at most two camel humps, and not itself secret-like. Relative and
# slash-prefixed tokens get no exemption, so slash-bearing secrets stay masked.
_DRIVE_PATH = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:/[A-Za-z0-9._\-/]*")
_PATH_SEGMENT = re.compile(r"[A-Za-z0-9._-]{1,64}")


def _humps(seg):
    """lower→upper steps between letters: AppData 1, OneDrive 1, random tokens many."""
    letters = [c for c in seg if c.isalpha()]
    return sum(a.islower() and b.isupper() for a, b in zip(letters, letters[1:]))


def _plain_path(path):
    segs = [s for s in path[3:].split("/") if s]
    return len(segs) >= 2 and all(
        _PATH_SEGMENT.fullmatch(s) and _humps(s) <= 2
        and not (len(s) >= 28 and _looks_secret(s)) for s in segs)


def _value_span(m):
    """Span of the secret VALUE inside a SECRET_ASSIGN match (quotes excluded)."""
    for name in ("dq", "sq", "jq", "bare"):
        if name in m.re.groupindex and m.group(name) is not None:
            return m.start(name), m.end(name)
    return m.start(1), m.end(1)


# A JSON string literal. In VALID JSON every '"' outside a string is impossible,
# so scanning for these finds exactly the document's string tokens, in order.
_JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')



# Recognize complete local paths before measuring entropy. A mask is an atom
# only when it occupies an entire segment; each neighbor is judged separately.
_GUID_TEXT = r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}"
_GUID = re.compile(r"(?<!\S)" + _GUID_TEXT + r"(?!\S)")
_ROLLOUT = re.compile(r"rollout-(\d{4})-(\d{2})-(\d{2})T\d{2}-\d{2}-\d{2}-"
                      + _GUID_TEXT + r"\.jsonl")
_PATH_ATOM = "(?:" + "|".join(re.escape(m) for m in sorted(_KNOWN_MASKS)) + r"|[A-Za-z0-9._-]+)"
_ROOTED = re.compile(
    r"(?<![A-Za-z0-9_.+/=:\\-])(?P<root>[A-Za-z]:[/\\]|/c/)"
    + _PATH_ATOM + r"(?:[/\\]" + _PATH_ATOM + r")+(?=$|[\s" + '"' + r"'(),;])"
)


def _classified_path(match):
    """Return a masked path when every component has an unambiguous role."""
    path = match.group()
    root = match["root"]
    sep = root[-1]
    tail = path[len(root):]
    if ("/" if sep == "\\" else "\\") in tail:
        return None
    parts = tail.split(sep)
    if root == "/c/" and parts[0] not in {"Users", "ProgramData", "Windows", "tmp"}:
        return None
    clean = []
    plain = 0
    for i, part in enumerate(parts):
        if part in _KNOWN_MASKS:
            clean.append(part)
            continue
        rollout = _ROLLOUT.fullmatch(part)
        if (rollout and i == len(parts) - 1 and i >= 5 and
                parts[i-5:i] == [".codex", "sessions", *rollout.groups()]):
            clean.append(part)
            plain += 1
            continue
        if not _PATH_SEGMENT.fullmatch(part):
            return None
        if len(part) >= 28 and _looks_secret(part):
            clean.append(_MASK.format("HIGH_ENTROPY"))
        elif _humps(part) <= 2:
            clean.append(part)
            plain += 1
        else:
            return None
    if plain < 2:
        return None
    return root + sep.join(clean)


def _json_values(text):
    stripped = text.lstrip()
    if not stripped or stripped[0] not in '[{"':
        return None
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return None
    return [m for m in _JSON_STRING.finditer(text)
            if not text.startswith(":", _JSON_SPACE.match(text, m.end()).end())]


_JSON_SPACE = re.compile(r"[ \t\r\n]*")
_ESCAPE = re.compile(r'\\u[0-9A-Fa-f]{4}|\\.|[^\\]', re.DOTALL)


def _benign_spans(text, values):
    """Map locally verified spans through JSON quoting without exempting keys."""
    if values is None:
        spans = [(m.start(), m.end()) for m in _ROOTED.finditer(text)
                 if _classified_path(m) == m.group()]
        spans.extend((m.start(), m.end()) for m in _GUID.finditer(text)
                     if not _looks_secret(m.group()))
        return [(a-1 if a and text[a-1] in "\n\t" else a, b) for a,b in spans]
    spans = []
    for token in values:
        value = json.loads(token.group())
        inner = _benign_spans(value, _json_values(value))
        if not inner:
            continue
        # UTF-16 surrogate pairs can occupy two escape tokens per code point.
        # Keep baseline protection when the offsets cannot map one-to-one.
        offsets = [m.start() for m in _ESCAPE.finditer(text, token.start()+1, token.end()-1)]
        if len(offsets) == len(value):
            offsets.append(token.end()-1)
            spans.extend((offsets[a], offsets[b]) for a,b in inner)
    return spans


def _redact_json(text):
    """A serialized field (capture stores tool_calls as json.dumps(...)) escapes the
    quotes a command's secret sits in. If the text is valid JSON, every string VALUE
    literal is decoded, scrubbed on its own by redact() (nested JSON recurses) and,
    only if something was masked, re-encoded IN PLACE at its own position. Object keys
    and every byte outside a changed value stay exactly as they were; a re-encoded
    value keeps \\uXXXX escaping if its original literal used any. (Keys are skipped
    here only — the plain pattern pass afterwards still reads the whole text.)"""
    values = _json_values(text)
    if values is None:
        return text, 0
    parts, last, hits = [], 0, 0
    for m in values:
        literal = m.group(0)
        clean, h = redact(json.loads(literal))
        if not h:
            continue
        hits += h
        parts += [text[last:m.start()], json.dumps(clean, ensure_ascii="\\u" in literal)]
        last = m.end()
    if not hits:
        return text, 0
    parts.append(text[last:])
    return "".join(parts), hits



def _json_escape_spans(text):
    """Only valid JSON has escape atoms; include keys as well as values."""
    if _json_values(text) is None:
        return []
    return [(m.start(), m.end()) for token in _JSON_STRING.finditer(text)
            for m in _ESCAPE.finditer(text, token.start()+1, token.end()-1)
            if text[m.start()] == "\\"]


def _whole_escape_span(a, b, escapes):
    """Widen, never shrink, a mask to include every intersected escape atom."""
    for start, end in escapes:
        if start < a < end:
            a = start
        if start < b < end:
            b = end
    return a, b


def _replace_spans(text, spans, label):
    # Widened neighboring matches may overlap. Emit their union once so bytes
    # already removed cannot be reintroduced by a later slice.
    parts, last = [], 0
    for a, b in spans:
        if a >= last:
            parts.extend((text[last:a], _MASK.format(label)))
        last = max(last, b)
    if not parts:
        return text
    parts.append(text[last:])
    return "".join(parts)


def redact(text):
    """Scrub secrets from a captured string. Returns (clean_text, hit_count).
    None / non-str passes through untouched as ('', 0) / (text, 0)."""
    if text is None:
        return None, 0
    if not isinstance(text, str):
        return text, 0
    text, hits = _redact_json(text)
    # Cache only for the current text; most patterns do not need a scan.
    escapes = None
    for pat, label in _PATTERNS:
        spans = []
        for m in pat.finditer(text):
            if label == "SECRET_ASSIGN":
                if "reference" in m.re.groupindex and m.group("reference") is not None:
                    continue
                a, b = _value_span(m)
                if text[a:b] in _KNOWN_MASKS:
                    continue
            else:
                a, b = m.span()
            if escapes is None:
                escapes = _json_escape_spans(text)
            spans.append(_whole_escape_span(a, b, escapes))
            hits += 1
        if spans:
            replaced = _replace_spans(text, spans, label)
            if replaced != text:
                escapes = None
            text = replaced

    # generic high-entropy backstop — runs LAST so the precise labeled patterns
    # win first; masks unknown-vendor tokens with no vendor name in the code.
    values = _json_values(text)
    stripped = text.lstrip()
    legacy_only = values is None and stripped.startswith(('"', '{', '['))
    if values is None and not legacy_only:
        def _mask_segments(m):
            nonlocal hits
            clean = _classified_path(m)
            if clean is None:
                return m.group()
            hits += clean.count(_MASK.format("HIGH_ENTROPY")) - m.group().count(_MASK.format("HIGH_ENTROPY"))
            return clean
        text = _ROOTED.sub(_mask_segments, text)

    spared = [(p.start(), p.end()) for p in _DRIVE_PATH.finditer(text)
              if _plain_path(p.group(0))]
    if values is not None:
        spared.extend(_benign_spans(text, values))
    elif not legacy_only:
        spared.extend((m.start(), m.end()) for m in _ROOTED.finditer(text)
                      if _classified_path(m) == m.group())

    escapes = None
    spans = []
    for m in _ENTROPY_CANDIDATE.finditer(text):
        if any(s <= m.start() and m.end() <= e for s, e in spared):
            continue
        if not _looks_secret(m.group(0)):
            continue
        if escapes is None:
            escapes = _json_escape_spans(text)
        spans.append(_whole_escape_span(*m.span(), escapes))
        hits += 1
    text = _replace_spans(text, spans, "HIGH_ENTROPY")

    return text, hits


def scrub(text):
    """Convenience: return only the cleaned text."""
    return redact(text)[0]
