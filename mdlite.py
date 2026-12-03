"""mdlite: a small, dependency-free and *safe* Markdown renderer for module READMEs.

Safety model: every character of the input is HTML-escaped unless it is part of a construct this module builds itself.
Raw HTML is reduced to an allow-list of tags and attributes, URLs may only use http, https or mailto (or be relative,
which are resolved against the repository), and the output is tag-balanced. Nothing from the README is ever
passed through verbatim.
"""
import re
from html import escape
from urllib.parse import urljoin

MAX_CHARS = 60_000      # a longer README is cut (with a notice)
MAX_INLINE = 20_000     # longest paragraph that gets inline processing; bounds worst-case regex time
VOID = {"br", "hr", "img"}
SELF_CLOSING = VOID | {"input"}  # input is only ever emitted by this module (task-list checkboxes)
ALLOWED = VOID | {"a", "b", "i", "em", "strong", "code", "p", "pre", "kbd", "sub", "sup", "del", "s", "strike", "u",
                  "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "details", "summary", "div",
                  "span", "center", "table", "thead", "tbody", "tr", "th", "td", "dl", "dt", "dd"}
BLOCK_HTML = {"p", "div", "details", "summary", "table", "thead", "tbody", "tr", "th", "td", "h1", "h2", "h3", "h4",
              "h5", "h6", "center", "ul", "ol", "li", "blockquote", "hr", "pre", "dl", "dt", "dd"}
ATTRS = {"a": {"href", "title"}, "img": {"src", "alt", "title", "width", "height"},
         "p": {"align"}, "div": {"align"}, "th": {"align"}, "td": {"align"}, "h1": {"align"}, "h2": {"align"},
         "h3": {"align"}, "h4": {"align"}, "h5": {"align"}, "h6": {"align"}, "span": {"title"}}
ALIGN = {"left", "center", "right", "justify"}

_ATTR = re.compile(r"""([A-Za-z_:][-A-Za-z0-9_:.]*)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s"'>]+))?""")
_SCHEME = re.compile(r"^([a-z][a-z0-9+.\-]*):")
_TAG = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9-]*)((?:\s[^<>]*)?)/?>")
_TAG_OUT = re.compile(r"<(/?)([a-z0-9]+)([^<>]*)>")
_FENCE = re.compile(r"^(\s{0,3})(`{3,}|~{3,})\s*([\w+#.\-]*)[^`]*$")
_HR = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$")
_ATX = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)(?:\s+#+)?\s*$")
_SETEXT = re.compile(r"^\s{0,3}(=+|-+)\s*$")
_LIST = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])(\s+)(\S.*)?$")
_QUOTE = re.compile(r"^\s{0,3}>")
_HTMLSTART = re.compile(r"^\s{0,3}</?([A-Za-z][A-Za-z0-9]*)")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")


def safe_url(url, base=None):
    """Return a URL that is safe to emit, or '' when it is not."""
    clean = re.sub(r"[\x00-\x1f\x7f]", "", url).strip()
    probe = re.sub(r"\s+", "", clean).lower()
    if not probe:
        return ""
    m = _SCHEME.match(probe)
    if m:
        return clean.replace(" ", "%20") if m.group(1) in ("http", "https", "mailto") else ""
    if probe.startswith("//"):
        return "https:" + clean.replace(" ", "%20")
    if probe.startswith("#"):
        return "#readme-" + re.sub(r"[^\w\-]", "", probe[1:])
    if not base:
        return ""
    return urljoin(base, clean.replace(" ", "%20"))


def balance(html):
    """Close unclosed tags and drop stray closing tags so a README cannot break the page layout."""
    stack, out, pos = [], [], 0
    for m in _TAG_OUT.finditer(html):
        out.append(html[pos:m.start()])
        pos = m.end()
        closing, name = m.group(1), m.group(2)
        if closing:
            if name in stack:
                while stack[-1] != name:
                    out.append(f"</{stack.pop()}>")
                stack.pop()
                out.append(m.group(0))
        else:
            out.append(m.group(0))
            if name not in SELF_CLOSING:
                stack.append(name)
    out.append(html[pos:])
    out.extend(f"</{stack.pop()}>" for _ in range(len(stack)))
    return "".join(out)


class _Renderer:
    def __init__(self, blob_base=None, raw_base=None):
        self.blob, self.raw, self.held, self.ids = blob_base, raw_base, [], {}

    # ----- placeholders: generated HTML is parked here so later passes cannot touch it -----
    def hold(self, html):
        self.held.append(html)
        return f"\x00{len(self.held) - 1}\x00"

    def unhold(self, s):
        for _ in range(8):
            if "\x00" not in s:
                break
            s = re.sub(r"\x00(\d+)\x00", lambda m: self.held[int(m.group(1))], s)
        return s.replace("\x00", "")

    # ----- inline -----
    def tag(self, closing, name, attrs):
        name = name.lower()
        if name not in ALLOWED:
            return ""
        if closing:
            return "" if name in VOID else f"</{name}>"
        out = []
        for key, val in _ATTR.findall(attrs):
            key = key.lower()
            if key not in ATTRS.get(name, ()):
                continue
            val = val[1:-1] if val[:1] in ("'", '"') else val
            if key == "href":
                val = safe_url(val, self.blob)
            elif key == "src":
                val = safe_url(val, self.raw)
            elif key in ("width", "height"):
                val = val if re.fullmatch(r"\d{1,4}(px|%)?", val) else ""
            elif key == "align":
                val = val.lower() if val.lower() in ALIGN else ""
            if val != "" or key in ("alt", "title"):
                out.append(f' {key}="{escape(val)}"')
        joined = "".join(out)
        if name == "img":
            if " src=" not in joined:
                return ""
            return f'<img{joined} loading="lazy" referrerpolicy="no-referrer">'
        if name == "a":
            ext = ' target="_blank"' if re.search(r' href="https?:', joined) else ""
            return f'<a{joined} rel="nofollow noopener noreferrer"{ext}>'
        return f"<{name}{joined}>"

    def link(self, text, url, title, links=True):
        href = safe_url(url, self.blob)
        label = self.inline(text, links=False)
        if not href:
            return label
        t = f' title="{escape(title)}"' if title else ""
        ext = ' target="_blank"' if href.startswith(("http://", "https://")) else ""
        return f'<a href="{escape(href)}"{t} rel="nofollow noopener noreferrer"{ext}>{label}</a>'

    def inline(self, s, links=True):
        s = s[:MAX_INLINE]
        s = re.sub(r"(?<!`)(`+)(?!`)(.{1,2000}?)(?<!`)\1(?!`)",
                   lambda m: self.hold("<code>" + escape(self._code(m.group(2)), quote=False) + "</code>"),
                   s, flags=re.S)
        s = re.sub(r"<((?:https?://|mailto:)[^\s<>]+)>",
                   lambda m: self.hold(self.link(m.group(1), m.group(1), "")), s)
        s = re.sub(r"!\[([^\]\n]{0,300})\]\(\s*<?([^)\s>]{1,500})>?(?:\s+\"([^\"]*)\")?\s*\)", self._image, s)
        if links:
            s = re.sub(r"\[([^\[\]]{0,600}(?:\[[^\[\]]{0,200}\][^\[\]]{0,600})*)\]\(\s*<?([^)\s>]{1,500})>?"
                       r"(?:\s+\"([^\"]*)\")?\s*\)",
                       lambda m: self.hold(self.link(m.group(1), m.group(2), m.group(3) or "")), s)
        s = _TAG.sub(lambda m: self.hold(self.tag(bool(m.group(1)), m.group(2), m.group(3))), s)
        s = escape(s)
        for pattern, repl in (
            (r"\*\*\*(?=\S)(.{1,1000}?)(?<=\S)\*\*\*", r"<strong><em>\1</em></strong>"),
            (r"\*\*(?=\S)(.{1,1000}?)(?<=\S)\*\*", r"<strong>\1</strong>"),
            (r"(?<![\w*])__(?=\S)(.{1,1000}?)(?<=\S)__(?![\w*])", r"<strong>\1</strong>"),
            (r"(?<![\w*])\*(?=[^\s*])(.{1,1000}?)(?<=[^\s*])\*(?![\w*])", r"<em>\1</em>"),
            (r"(?<![\w_])_(?=[^\s_])(.{1,1000}?)(?<=[^\s_])_(?![\w_])", r"<em>\1</em>"),
            (r"~~(?=\S)(.{1,1000}?)(?<=\S)~~", r"<del>\1</del>"),
        ):
            s = re.sub(pattern, repl, s, flags=re.S)
        if links:
            s = re.sub(r"(?<![\w\"'=/>\x00])(https?://(?:(?!&lt;|&gt;|&quot;|&#x27;)[^\s\x00]){1,2000})", self._bare, s)
        return s

    @staticmethod
    def _code(c):
        return c[1:-1] if c.startswith(" ") and c.endswith(" ") and c.strip() else c

    def _image(self, m):
        src = safe_url(m.group(2), self.raw)
        alt = escape(m.group(1))
        if not src:
            return self.hold(alt)
        title = f' title="{escape(m.group(3))}"' if m.group(3) else ""
        return self.hold(f'<img src="{escape(src)}" alt="{alt}"{title} loading="lazy" referrerpolicy="no-referrer">')

    def _bare(self, m):
        url = m.group(1)
        trail = ""
        while url and url[-1] in ".,;:!?)'\"":
            trail, url = url[-1] + trail, url[:-1]
        href = safe_url(url.replace("&amp;", "&"))
        if not href:
            return m.group(0)
        anchor = f'<a href="{escape(href)}" rel="nofollow noopener noreferrer" target="_blank">{url}</a>'
        return self.hold(anchor) + trail

    # ----- blocks -----
    def slug(self, text):
        plain = re.sub(r"\x00\d+\x00|[`*_~]", "", text).lower()
        base = re.sub(r"[^\w\- ]", "", plain).strip().replace(" ", "-") or "section"
        n = self.ids.get(base, 0)
        self.ids[base] = n + 1
        return base if n == 0 else f"{base}-{n}"

    def para(self, lines):
        text = "\n".join(lines).strip()
        text = re.sub(r"( {2,}|\\)\n", "<br>\n", text)
        return f"<p>{self.inline(text)}</p>"

    def starts_block(self, line, nxt):
        if _FENCE.match(line) or _ATX.match(line) or _HR.match(line) or _QUOTE.match(line):
            return True
        m = _LIST.match(line)
        if m and m.group(4) and (m.group(2) in "-*+" or m.group(2).rstrip(".)") == "1"):
            return True
        h = _HTMLSTART.match(line)
        if h and h.group(1).lower() in BLOCK_HTML:
            return True
        return bool(nxt is not None and "|" in line and _TABLE_SEP.match(nxt) and "-" in nxt)

    def blocks(self, text, depth=0):
        if depth > 6:
            return f"<p>{escape(text)}</p>"
        lines, out, i = text.split("\n"), [], 0
        n = len(lines)
        while i < n:
            line = lines[i]
            nxt = lines[i + 1] if i + 1 < n else None
            if not line.strip():
                i += 1
                continue
            m = _FENCE.match(line)
            if m:
                fence, lang, indent = m.group(2), m.group(3), len(m.group(1))
                closer = re.compile(r"^\s{0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*$")
                j, buf = i + 1, []
                while j < n and not closer.match(lines[j]):
                    buf.append(lines[j][indent:] if not lines[j][:indent].strip() else lines[j])
                    j += 1
                cls = f' class="language-{escape(lang)}"' if lang else ""
                out.append(f"<pre><code{cls}>{escape(chr(10).join(buf))}</code></pre>")
                i = j + 1
                continue
            m = _ATX.match(line)
            if m:
                lvl = len(m.group(1))
                inner = self.inline(m.group(2))
                out.append(f'<h{lvl} id="readme-{self.slug(m.group(2))}">{inner}</h{lvl}>')
                i += 1
                continue
            if _HR.match(line):
                out.append("<hr>")
                i += 1
                continue
            if _QUOTE.match(line):
                buf = []
                while i < n and lines[i].strip() and (_QUOTE.match(lines[i]) or buf):
                    buf.append(re.sub(r"^\s{0,3}> ?", "", lines[i]))
                    i += 1
                out.append(f"<blockquote>{self.blocks(chr(10).join(buf), depth + 1)}</blockquote>")
                continue
            m = _LIST.match(line)
            if m and m.group(4) and not _HR.match(line):
                html, i = self.list(lines, i, depth)
                out.append(html)
                continue
            if nxt is not None and "|" in line and _TABLE_SEP.match(nxt) and "-" in nxt:
                html, i = self.table(lines, i)
                out.append(html)
                continue
            h = _HTMLSTART.match(line)
            if h and h.group(1).lower() in BLOCK_HTML:
                if h.group(1).lower() == "pre":
                    buf = []
                    while i < n:
                        buf.append(lines[i])
                        i += 1
                        if "</pre" in buf[-1].lower():
                            break
                    body = re.sub(r"</?[A-Za-z][^<>]*>", "", "\n".join(buf))
                    out.append(f"<pre><code>{escape(body)}</code></pre>")
                else:
                    buf = []
                    while i < n and lines[i].strip():
                        buf.append(lines[i])
                        i += 1
                    out.append(self.inline("\n".join(buf)))
                continue
            if line.startswith("    "):
                buf = []
                while i < n and (lines[i].startswith("    ") or not lines[i].strip()):
                    buf.append(lines[i][4:])
                    i += 1
                while buf and not buf[-1].strip():
                    buf.pop()
                out.append(f"<pre><code>{escape(chr(10).join(buf))}</code></pre>")
                continue
            buf = [line]
            i += 1
            while i < n and lines[i].strip():
                u = _SETEXT.match(lines[i])
                if u:
                    lvl = 1 if u.group(1)[0] == "=" else 2
                    text_ = " ".join(x.strip() for x in buf)
                    out.append(f'<h{lvl} id="readme-{self.slug(text_)}">{self.inline(text_)}</h{lvl}>')
                    buf = []
                    i += 1
                    break
                if self.starts_block(lines[i], lines[i + 1] if i + 1 < n else None):
                    break
                buf.append(lines[i])
                i += 1
            if buf:
                out.append(self.para(buf))
        return "\n".join(out)

    def list(self, lines, i, depth):
        n = len(lines)
        first = _LIST.match(lines[i])
        base, ordered = len(first.group(1)), first.group(2)[0].isdigit()
        start = int(first.group(2).rstrip(".)")) if ordered else 1
        items = []
        while i < n:
            m = _LIST.match(lines[i])
            if not m or not m.group(4) or _HR.match(lines[i]) or abs(len(m.group(1)) - base) > 1 \
                    or m.group(2)[0].isdigit() != ordered:
                break
            content_indent = len(m.group(1)) + len(m.group(2)) + len(m.group(3))
            body = [m.group(4)]
            i += 1
            while i < n:
                cur = lines[i]
                if not cur.strip():
                    j = i
                    while j < n and not lines[j].strip():
                        j += 1
                    if j < n and (len(lines[j]) - len(lines[j].lstrip())) >= min(content_indent, base + 2) \
                            and not (_LIST.match(lines[j]) and abs(len(_LIST.match(lines[j]).group(1)) - base) <= 1):
                        body.extend([""] * (j - i))
                        i = j
                        continue
                    break
                indent = len(cur) - len(cur.lstrip())
                sib = _LIST.match(cur)
                if sib and sib.group(4) and indent <= base + 1:
                    break
                if indent > base:
                    body.append(cur[min(indent, content_indent):])
                elif body and body[-1].strip() and not self.starts_block(cur, None):
                    body.append(cur.strip())
                else:
                    break
                i += 1
            items.append(body)
        lis = []
        for body in items:
            task = ""
            mt = re.match(r"^\[([ xX])\]\s+", body[0])
            if mt:
                task = '<input type="checkbox" disabled' + (" checked" if mt.group(1) != " " else "") + "> "
                body[0] = body[0][mt.end():]
            html = self.blocks("\n".join(body), depth + 1)
            if all(b.strip() for b in body):  # tight item: no <p> around its first paragraph
                html = re.sub(r"^<p>(.*?)</p>", r"\1", html, count=1, flags=re.S)
            lis.append(f"<li>{task}{html}</li>")
        tag = "ol" if ordered else "ul"
        attr = f' start="{start}"' if ordered and start != 1 else ""
        return f"<{tag}{attr}>{''.join(lis)}</{tag}>", i

    def table(self, lines, i):
        def cells(row):
            row = row.strip()
            row = row[1:] if row.startswith("|") else row
            row = row[:-1] if row.endswith("|") and not row.endswith("\\|") else row
            return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", row)]
        head, seps = cells(lines[i]), cells(lines[i + 1])
        def side(s):
            if s.startswith(":") and s.endswith(":"):
                return "center"
            return "left" if s.startswith(":") else "right" if s.endswith(":") else ""
        align = [side(s) for s in seps]
        i += 2
        rows = []
        while i < len(lines) and lines[i].strip() and "|" in lines[i]:
            rows.append(cells(lines[i]))
            i += 1

        def cell(tag, text, k):
            a = f' align="{align[k]}"' if k < len(align) and align[k] else ""
            return f"<{tag}{a}>{self.inline(text)}</{tag}>"
        thead = "<tr>" + "".join(cell("th", c, k) for k, c in enumerate(head)) + "</tr>"
        body = "".join("<tr>" + "".join(cell("td", c, k) for k, c in enumerate(r[:len(head)])) + "</tr>" for r in rows)
        return f"<table><thead>{thead}</thead><tbody>{body}</tbody></table>", i


def render(raw, blob_base=None, raw_base=None):
    """Markdown -> safe HTML. `blob_base`/`raw_base` resolve relative links and images (e.g. to the GitHub repo)."""
    cut = len(raw) > MAX_CHARS
    text = raw[:MAX_CHARS].lstrip("\ufeff").replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").expandtabs(4)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    r = _Renderer(blob_base, raw_base)
    html = balance(r.unhold(r.blocks(text)))
    return html + "<p><em>(README truncated)</em></p>" if cut else html
