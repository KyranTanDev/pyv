# Bugs found with pyv

173 bugs in 44 Python projects. Each was found in one of two ways:

- **From a general rule:** the rule was written from the documentation, and pyv found the case that breaks it.
- **Suspected first:** something in the code looked wrong, and pyv gave the first proof.

This is a selection. [Finding bugs in libraries](../docs/finding-bugs.md) names others, and describes the methods.

Each entry says what should happen and, in all but three, what pyv showed. pyv's message names the rule that
failed, or the function in the model that it called with its values. Some messages are shortened. Open "Script" for a
short program that shows the bug without pyv: save it as a file and run it with Python and the version of the library
that the entry names. An entry says so when its script needs more than that.

## Projects

- [CPython](#lib-cpython) (51)
- [aiocache](#lib-aiocache) (2)
- [aiocoap](#lib-aiocoap) (3)
- [asn1crypto](#lib-asn1crypto) (4)
- [asyncssh](#lib-asyncssh) (1)
- [blessed](#lib-blessed) (1)
- [bottle](#lib-bottle) (7)
- [cachier](#lib-cachier) (6)
- [cbor2](#lib-cbor2) (1)
- [cheroot](#lib-cheroot) (5)
- [cloudpickle](#lib-cloudpickle) (3)
- [concurrent-log-handler](#lib-concurrent-log-handler) (1)
- [dateparser](#lib-dateparser) (1)
- [distlib](#lib-distlib) (1)
- [doit](#lib-doit) (1)
- [falcon](#lib-falcon) (2)
- [fire](#lib-fire) (1)
- [freezegun](#lib-freezegun) (1)
- [injector](#lib-injector) (1)
- [invoke](#lib-invoke) (2)
- [jsonpickle](#lib-jsonpickle) (3)
- [kombu](#lib-kombu) (1)
- [limits](#lib-limits) (1)
- [mode-streaming](#lib-mode-streaming) (9)
- [mongomock](#lib-mongomock) (1)
- [paramiko](#lib-paramiko) (7)
- [pebble](#lib-pebble) (2)
- [peewee](#lib-peewee) (4)
- [pip](#lib-pip) (8)
- [prettytable](#lib-prettytable) (5)
- [pyasn1](#lib-pyasn1) (11)
- [pymodbus](#lib-pymodbus) (2)
- [PyPika](#lib-pypika) (2)
- [requests-cache](#lib-requests-cache) (3)
- [sh](#lib-sh) (2)
- [simpy](#lib-simpy) (2)
- [SQLAlchemy](#lib-sqlalchemy) (1)
- [traitlets](#lib-traitlets) (1)
- [transaction](#lib-transaction) (1)
- [trio-websocket](#lib-trio-websocket) (2)
- [urllib3](#lib-urllib3) (1)
- [websocket-client](#lib-websocket-client) (2)
- [Whoosh-Reloaded](#lib-whoosh-reloaded) (5)
- [ZODB](#lib-zodb) (2)

<a id="lib-cpython"></a>

## CPython

### `codecs.open()` with a Chinese, Japanese or Korean codec: `readline()` always raises TypeError. A regression

CPython 3.14.11. From a general rule. [Reported](https://github.com/python/cpython/issues/165115).

**What should happen:** codecs docs: StreamReaderWriter "allows wrapping streams which work in both read and write modes"; readline(size=None, keepends=True)

**What pyv showed:**

~~~~text
rw('', '', '', 'cp932', 'line', 'rw') raised TypeError: readline expected at most 1 argument, got 2
~~~~

<details><summary>Script</summary>

~~~~python
"""codecs.open() / StreamReaderWriter with a CJK encoding: readline() and readlines() always raise TypeError."""
import codecs, io, sys, warnings
warnings.simplefilter("ignore")
bad = False
for enc in ("utf-8", "cp932", "shift_jis", "gb18030", "big5", "euc_kr", "iso2022_jp"):
    row = []
    for call in (lambda s: s.readline(), lambda s: s.readlines(), lambda s: next(s), lambda s: s.read()):
        i = codecs.lookup(enc); s = codecs.StreamReaderWriter(io.BytesIO(b"a\nb\n"), i.streamreader, i.streamwriter)
        try: row.append(call(s))
        except TypeError as e: row.append(f"TypeError: {e}"); bad = True
    print(f"{enc:10}", row)
r = codecs.getreader("cp932")(io.BytesIO(b"a\nb\n"))
try: print("StreamReader.read(chars=1):", r.read(chars=1))
except TypeError as e: print("StreamReader.read(chars=1): TypeError", e); bad = True
import tempfile, os
fd, p = tempfile.mkstemp(); os.write(fd, b"a\nb\n"); os.close(fd)
with codecs.open(p, "r", "shift_jis") as f:
    try: print("codecs.open(..., 'shift_jis').readline():", f.readline())
    except TypeError as e: print("codecs.open(..., 'shift_jis').readline(): TypeError", e)
os.remove(p); sys.exit(bad)
~~~~

</details>

### `data:;charset=utf-8,x` gets a wrong Content-Type

CPython 3.14.11. From a general rule.

**What should happen:** RFC 2397: without a media type, the type is text/plain

**What pyv showed:**

~~~~text
Violation: data(b'', b'', b'', False, ';charset=x') raised AssertionError: ('data:;charset=x,', ';charset=x') (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""urllib.request data: URLs: 'data:;charset=utf-8,x' (RFC 2397 shorthand for text/plain;charset=utf-8) gives a broken Content-Type."""
import sys, urllib.request as R
r = R.build_opener().open("data:;charset=utf-8,%C3%A9"); h = r.headers
print("Content-Type:", repr(h["content-type"]), "charset:", h.get_content_charset(), "| expected text/plain;charset=utf-8, utf-8")
sys.exit(h.get_content_charset() != "utf-8" or h["content-type"] != "text/plain;charset=utf-8")
~~~~

</details>

### `ElementTree.findall(".//a//a")` returns an element more than once

CPython 3.14.11. From a general rule.

**What should happen:** ElementTree docs: // "selects all subelements, on all levels beneath the current element"; each one once

**What pyv showed:**

~~~~text
path(0, './/b/..//', 'a', '', ''): 4 results for 3 elements
~~~~

<details><summary>Script</summary>

~~~~python
"""ElementTree.findall returns one element several times when '//' follows a step that matches nested elements."""
import sys, xml.etree.ElementTree as ET
r = ET.fromstring("<r><a id='1'><a id='2'><a id='3'/></a></a></r>")
got = [e.get("id") for e in r.findall(".//a//a")]
r2 = ET.fromstring("<r><s id='1'><b/><s id='2'><b/><i id='x'/></s></s></r>"); got2 = [e.get("id") for e in r2.findall(".//s//i")]
print(".//a//a ->", got, "expected ['2', '3'] | .//s//i ->", got2, "expected ['x']"); sys.exit(got != ["2", "3"] or got2 != ["x"])
~~~~

</details>

### `email.utils.parseaddr` refuses `aaa <x@[1.2.3.4]>`

CPython 3.14.11. From a general rule.

**What should happen:** formataddr() writes this form, and parseaddr() should read it back

**What pyv showed:**

~~~~text
Violation: addr('a', 'a', 'a', 'x@[1.2.3.4]') raised AssertionError: ('aaa <x@[1.2.3.4]>', ('', ''), 'aaa') (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""email.utils.parseaddr refuses a domain literal (RFC 5322 3.4.1) in angle brackets, though formataddr writes it."""
import sys
from email.utils import formataddr, parseaddr, getaddresses
p = ("aaa", "x@[1.2.3.4]"); s = formataddr(p); got = parseaddr(s)
print(s, "->", got, "expected", p); print("strict=False:", parseaddr(s, strict=False)); print("bare:", parseaddr("x@[1.2.3.4]"))
print("list:", getaddresses([s + ", q@q"]))
sys.exit(got != p)
~~~~

</details>

### `email`: `set_param()` on a parameter with no value fails or duplicates it

CPython 3.14.11. From a general rule.

**What should happen:** email docs: set\_param() replaces the value of a parameter that is there already

<details><summary>Script</summary>

~~~~python
"""Message.set_param: 'If the parameter already exists in the header, replace its value with value.'"""
import email, sys; from email import policy
print(sys.version.split()[0])
for name in "default", "compat32":
    msg = email.message_from_string("Content-Disposition: attachment; filename\n\n", policy=getattr(policy, name))
    msg.set_param("filename", "report.txt", header="Content-Disposition")
    print(f"{name:9}", msg["Content-Disposition"], "| get_filename():", repr(msg.get_filename()))
~~~~

</details>

### `Executor.map(buffersize=n)` loses the last n results when its input raises

CPython 3.14.11. From a general rule.

The script needs Python 3.14 or later.

**What should happen:** docstring "An iterator equivalent to: map(func, \*iterables) but the calls may be evaluated out-of-order"; docs "Similar to map(fn, \*iterables) except ..." (library/concurrent.futures.html), and nothing there excepts this.

**What pyv showed:**

~~~~text
maps(2, 1, None, 1, 1, 1) raised AssertionError: (['KeyError(1)'], [0], 'source')
~~~~

<details><summary>Script</summary>

~~~~python
"""Executor.map(buffersize=1): the input iterable yields 0 and 1 and then fails. As with builtin map, the results that came before must arrive first."""
import sys
from concurrent.futures import ThreadPoolExecutor

def source():
    yield 0
    yield 1
    raise OSError("source failed")

def collect(it):
    out = []
    try:
        for x in it: out.append(x)
    except OSError as e: out.append(repr(e))
    return out

want = collect(map(str, source()))
bad = 0
with ThreadPoolExecutor(1) as pool:
    for size in (1, 2):
        got = collect(pool.map(str, source(), buffersize=size))
        print(f"buffersize={size}: expected {want}\n              actual   {got}")
        bad |= got != want
sys.exit(bad)
~~~~

</details>

### `ftplib.mlsd` gives `{'': ''}` for an entry without facts

CPython 3.14.11. From a general rule.

**What should happen:** RFC 3659: the facts of an entry are optional

**What pyv showed:**

~~~~text
Violation: mlsd('a', 'a', '') raised AssertionError: ('', [('a', {'': ''}), ('a', {'': ''})]) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""ftplib.FTP.mlsd: an entry without facts (RFC 3659: entry = [ facts ] SP pathname) gives {'': ''} instead of {}."""
import ftplib, sys
class F(ftplib.FTP):
    def retrlines(self, cmd, cb): cb(" name.txt"); cb("type=file; b.txt")
got = list(F().mlsd()); print(got, "expected [('name.txt', {}), ('b.txt', {'type': 'file'})]"); sys.exit(got[0] != ("name.txt", {}))
~~~~

</details>

### `gettext` plurals: `&&` and `||` give an operand, not 0 or 1

CPython 3.14.11. From a general rule.

**What should happen:** In C, && and || give 0 or 1. Plural-Forms uses C expressions

**What pyv showed:**

~~~~text
Violation: plural('+', '&&', False, 0, False) raised AssertionError: ('n + 3 && 2', 0, 2, 1) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""gettext: && and || in Plural-Forms give one of the operands instead of C's 0 or 1, so the wrong plural index is looked up."""
import gettext, io, struct, sys
f = gettext.c2py("n && 2"); print("c2py('n && 2')(5) =", f(5), "C gives 1")
hdr = "Content-Type: text/plain; charset=UTF-8\nPlural-Forms: nplurals=2; plural=(n-1) && 1;\n"
hdr2 = "Content-Type: text/plain; charset=UTF-8\nPlural-Forms: nplurals=2; plural=1 && (n-1);\n"
def mo(h):
    d = [(b"", h.encode()), (b"%d file\0%d files", b"ONE\0MANY")]; off = 28 + 32; tab = b""; data = b""
    for col in (0, 1):
        for e in d: tab += struct.pack("<II", len(e[col]), off + len(data)); data += e[col] + b"\0"
    return struct.pack("<7I", 0x950412de, 0, 2, 28, 44, 0, off) + tab + data
bad = f(5) != 1
for h in (hdr, hdr2):
    t = gettext.GNUTranslations(io.BytesIO(mo(h))); r = [t.ngettext("%d file", "%d files", n) for n in (1, 2, 3)]
    print(h.split("plural=")[1].strip(), r, "expected ['ONE', 'MANY', 'MANY']"); bad |= r != ["ONE", "MANY", "MANY"]
sys.exit(bad)
~~~~

</details>

### `glob.translate("[!a]*")` matches hidden names

CPython 3.14.11. From a general rule.

**What should happen:** [translate](https://docs.python.org/3.14/library/glob.html#glob.translate): "If include\_hidden is true, wildcards can match path segments that start with a dot"

**What pyv showed:**

~~~~text
Violation: one('[!a]*') raised AssertionError: '[!a]*' {'recursive': True, 'include_hidden': False}: translate matches ['.h', '.hd', '[x]', 'b', 'dead', 'link', 'x*y', 'é.t'], glob ['[x]', 'b', 'dead', 'link', 'x*y', 'é.t'] (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""glob.translate("[!a]*") matches hidden names although include_hidden is false; glob.glob doesn't.

Docs (glob.translate): "If include_hidden is true, wildcards can match path segments that start with a dot" - by default they can't."""
import glob, re, sys, tempfile, os
bad = False
with tempfile.TemporaryDirectory() as d:
    for n in (".h", "b"): open(os.path.join(d, n), "w").close()
    for pat in ("*", "?*", "[!a]*", "[.]h", "[+-9]h"):
        found = sorted(glob.glob(pat, root_dir=d))
        matched = sorted(n for n in (".h", "b") if re.match(glob.translate(pat), n))
        print(f"{pat!r:8} glob.glob: {found}  glob.translate: {matched}")
        bad |= found != matched
sys.exit(bad)
~~~~

</details>

### `http.client`: chunk sizes count items, not bytes, for `array('H')`

CPython 3.14.11. From a general rule.

**What should happen:** http.client docs: the body may be a bytes-like object. HTTP chunk sizes count bytes

**What pyv showed:**

~~~~text
Violation: request('GET', 'memview2', 'te_enc', 'GET', 'none', '/') raised AssertionError (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""http.client: a chunk-encoded buffer with items wider than a byte gets its item count, not its byte count, as the chunk size."""
import array, http.client, sys
class Sock:
    data = b""
    def sendall(self, d): self.data += bytes(d)
def send(body, **k):
    c = http.client.HTTPConnection("h"); c.sock = Sock(); c.request("POST", "/", body, **k); return c.sock.data.split(b"\r\n\r\n", 1)[1]
a = array.array("H", [1, 2, 3])
wire = send(a, headers={"Transfer-Encoding": "chunked"}, encode_chunked=True)
wire2 = send(iter([a]))
want = b"6\r\n" + a.tobytes() + b"\r\n0\r\n\r\n"
print("one buffer :", wire); print("iterable   :", wire2); print("expected   :", want); print("no chunking:", send(a))
sys.exit(wire != want or wire2 != want)
~~~~

</details>

### `importlib.metadata`: `files()` drops a file with `"` in its name, for egg-info

CPython 3.14.11. From a general rule.

**What should happen:** "Return the full set of files contained within the named distribution package" (https://docs.python.org/3.14/library/importlib.metadata.html#distribution-files). The source comment says each name "must also be quoted (since file names can contain literal commas)", so odd names are meant to work.

**What pyv showed:**

~~~~text
Violation: files('pkg/a.py', 'q"q.txt', 'installed-files.txt') ... AssertionError: ('importlib.metadata', ['pkg/a.py'], ['pkg/a.py', 'q"q.txt'])
~~~~

<details><summary>Script</summary>

~~~~python
"""importlib.metadata files(): with an egg-info, a file with a double quote in its name is left out."""
import importlib.metadata as std, pathlib, sys, tempfile
libs = [std]
try: import importlib_metadata; libs.append(importlib_metadata)
except ImportError: pass
bad = 0
for listing in ("installed-files.txt", "SOURCES.txt"):
    with tempfile.TemporaryDirectory() as t:
        r = pathlib.Path(t); d = r / "demo.egg-info"; d.mkdir(); (d / "PKG-INFO").write_text("Metadata-Version: 2.1\nName: demo\nVersion: 1\n")
        for n in ("a.txt", 'q"q.txt'): (r / n).write_text(n)
        pre = "../" if listing == "installed-files.txt" else ""; (d / listing).write_text(f'{pre}a.txt\n{pre}q"q.txt\n')
        for m in libs:
            got = sorted(map(str, m.PathDistribution(d).files)); print(m.__name__, listing, got, "expected", ["a.txt", 'q"q.txt']); bad |= got != ["a.txt", 'q"q.txt']
sys.exit(int(bad))
~~~~

</details>

### `mailbox`: `box[key] = text` drops the flags of mbox and MMDF messages, and Babyl labels

CPython 3.14.11. From a general rule.

**What should happen:** [`__setitem__`](https://docs.python.org/3.14/library/mailbox.html#mailbox.Mailbox.__setitem__): "Otherwise, the format-specific information of the message that currently corresponds to key is left unchanged"

**What pyv showed:**

~~~~text
[('add','first'),('new_text',0)]: {0: (2, ())}, should be {0: (2, ('R',))}
~~~~

<details><summary>Script</summary>

~~~~python
"""mailbox: mbox[key] = text loses the flags (and the envelope line) of the message; Babyl loses the labels on disk.

Docs of Mailbox.__setitem__: if message is not an instance of the format's own Message subclass, "the format-specific
information of the message that currently corresponds to key is left unchanged"."""
import mailbox, os, sys, tempfile

bad = False
with tempfile.TemporaryDirectory() as d:
    for kind, put, get in [("Maildir", "set_flags", "get_flags"), ("mbox", "set_flags", "get_flags"), ("MMDF", "set_flags", "get_flags"),
                           ("MH", "set_sequences", "get_sequences"), ("Babyl", "set_labels", "get_labels")]:
        path = os.path.join(d, kind)
        box = getattr(mailbox, kind)(path)
        m = getattr(mailbox, kind + "Message")("Subject: one\n\nold\n")
        value = {"Maildir": "FS", "mbox": "RF", "MMDF": "RF", "MH": ["flagged"], "Babyl": ["work"]}[kind]
        getattr(m, put)(value)
        key = box.add(m)
        box.flush()
        box[key] = "Subject: two\n\nnew\n"
        box.close()
        box = getattr(mailbox, kind)(path)
        (m,) = box.values()
        got = getattr(m, get)()
        if isinstance(got, list):
            got = [x.decode() if isinstance(x, bytes) else x for x in got]      # Babyl gives bytes: gh-160598, not this bug
        print(f"{kind:8} {m['Subject']}: expected {value!r}, got {got!r}")
        bad |= got != value
        box.close()
sys.exit(bad)
~~~~

</details>

### `minidom`: A failed `insertBefore`/`replaceChild` still removes the node

CPython 3.14.11. From a general rule.

**What should happen:** A call that raises NotFoundErr leaves the tree as it was

**What pyv showed:**

~~~~text
Violation: insert('root', 'p', 'p') raised AssertionError: ('NotFoundErr', 'but the tree changed', {'root': ['p', 'q']}, {'root': ['q']}) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""minidom: insertBefore/replaceChild that raise NotFoundErr have already taken the node out of the tree."""
import sys, xml.dom; from xml.dom import minidom
print(sys.version.split()[0])
for method in "insertBefore", "replaceChild":
    doc = minidom.parseString("<r><a/><b/></r>"); root = doc.documentElement
    print(method, "before:", root.toxml(), end="  ")
    try: getattr(root, method)(root.firstChild, doc.createElement("elsewhere"))
    except xml.dom.NotFoundErr: print("NotFoundErr, after:", root.toxml())
~~~~

</details>

### `optparse --help` raises IndexError when a help text comes out empty

CPython 3.14.11. From a general rule.

**What should happen:** --help prints the help

**What pyv showed:**

~~~~text
Violation: helps('%default', '', '', None, False) raised IndexError: list index out of range (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""optparse: help text that expands to nothing ('%default' with default='') makes format_help/--help crash."""
import optparse, sys
p = optparse.OptionParser(prog="P"); p.add_option("--sep", default="", help="%default")
try: print(p.format_help()); bad = False
except IndexError as e: print("IndexError:", e, "| expected the option listed with an empty help"); bad = True
q = optparse.OptionParser(prog="P"); q.add_option("--sep", default="", help=" ")
try: q.format_help(); print("help=' ': ok")
except IndexError as e: print("help=' ' the same:", e); bad = True
sys.exit(bad)
~~~~

</details>

### `Path.glob("**/b/**", recurse_symlinks=True)` leaves out `b`

CPython 3.14.11. From a general rule.

**What should happen:** [Pattern language](https://docs.python.org/3.14/library/pathlib.html#pattern-language): `**` matches "any number of ... segments, including zero"; Path.glob "yields a" for `a/**`

**What pyv showed:**

~~~~text
Violation: three('**', '*', '**') raised AssertionError: '**/*/**': Path.glob ['.hd/.i', '.hd/a', 'ab/.t', 'b/a', 'b/c.t', 'b/d', 'b/d/a', 'b/d/e.t', 'b/up', 'b/up/a', 'b/up/e.t', 'link/a', 'link/c.t', 'link/d', 'link/d/a', 'link/d/e.t', 'link/up', 'link/up/a', 'link/up/e.t'], glob.glob ['.hd', '.hd/.i', '.hd/a', 'ab', 'ab/.t', 'b', 'b/a', 'b/c.t', 'b/d', 'b/d/a', 'b/d/e.t', 'b/up', 'b/up/a', 'b/up/e.t', 'link', 'link/a', 'link/c.t', 'link/d', 'link/d/a', 'link/d/e.t', 'link/up', 'link/up/a', 'link/up/e.t'] (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""Path.glob(..., recurse_symlinks=True): "**/b/**" leaves out the directory b itself, though "b/**" gives it (and so does "**/b/**" without recurse_symlinks) and "**" matches zero segments.

Docs (pathlib, Pattern language): "**": "Matches any number of file or directory segments, including zero ... "a/**" does not match "a" [in full_match],
whereas Path.glob yields "a" for that pattern"."""
import glob, os, sys, tempfile
from pathlib import Path

with tempfile.TemporaryDirectory() as d:
    os.makedirs(d + "/b/d"); open(d + "/b/d/f", "w").close()
    root = Path(d)
    names = lambda ps: sorted({p.relative_to(root).as_posix() for p in ps})
    bad = False
    for short, long in [("b/**", "**/b/**"), ("*/**", "**/*/**"), ("b/d/**", "**/d/**")]:
        a, b = names(root.glob(short, recurse_symlinks=True)), names(root.glob(long, recurse_symlinks=True))
        g = sorted({x.rstrip("/") for x in glob.glob(long, root_dir=d, recursive=True)})
        lost = sorted(set(a) - set(b))
        print(f"glob({short!r}) = {a}\nglob({long!r}) = {b}\nglob.glob({long!r}) = {g}\n  expected: everything {short!r} gives; missing: {lost}")
        plain = names(root.glob(long))
        if plain != b: print(f"  without recurse_symlinks (there are no links here): {plain}")
        bad |= bool(lost)
sys.exit(bad)
~~~~

</details>

### `pprint.PrettyPrinter(depth=n).isreadable()` ignores `depth`

CPython 3.14.11. From a general rule.

**What should happen:** "If the depth parameter of the PrettyPrinter is set and the object is deeper than allowed, this returns False." https://docs.python.org/3.14/library/pprint.html#pprint.PrettyPrinter.isreadable

**What pyv showed:**

~~~~text
readable_means_eval(37, 1, 80, False) raised AssertionError: {'kkk...': [...]} (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""PrettyPrinter(depth=1).isreadable([[1]]) says True although the output is "[[...]]"."""
import pprint, sys
p = pprint.PrettyPrinter(depth=1)
x = {"a": [1]}
print("formatted:           ", p.pformat(x))
print("isreadable, expected:", False, " (docs: deeper than depth -> False)")
print("isreadable, actual:  ", p.isreadable(x))
print("evaluates back to x: ", eval(p.pformat(x)) == x)
sys.exit(p.isreadable(x))
~~~~

</details>

### `quopri` and `binascii.b2a_qp` write lines of 77 and 78 characters. The limit is 76 (`binascii` is C)

CPython 3.14.11. From a general rule.

**What should happen:** RFC 2045, 6.7 (5): encoded lines are at most 76 characters long

**What pyv showed:**

~~~~text
Violation: lines(b'a', b'xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx', b' ', b'\n', False, False) raised AssertionError: (b'axxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx \n', b'axxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx=20\n') (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""quopri / binascii.b2a_qp write a 77-character line (RFC 2045 6.7 (5): at most 76) when a line ends in a space."""
import binascii, quopri, sys
bad = 0
for n in range(70, 80):
    e = quopri.encodestring(b"a" * n + b" \n"); m = max(map(len, e.split(b"\n")))
    print(n, "longest line", m, e[-8:]); bad |= m > 76
print("b2a_qp(istext=True) the same:", max(map(len, binascii.b2a_qp(b"a" * 74 + b" \n").split(b"\n"))))
sys.exit(bad)
~~~~

</details>

### `shutil.move` returns None when only the case of a folder's name changes

CPython 3.14.11. From a general rule.

**What should happen:** [move](https://docs.python.org/3.14/library/shutil.html#shutil.move): "return the destination"

**What pyv showed:**

~~~~text
move(emptydir -> itself): gave back None
~~~~

<details><summary>Script</summary>

~~~~python
"""shutil.move gives back None instead of the destination when a folder is renamed to a name that is the same folder
(another case on a case-insensitive disk such as macOS's or Windows' default; or its own name).

Docs: "Recursively move a file or directory (src) to another location and return the destination." """
import os, shutil, sys, tempfile
bad = False
with tempfile.TemporaryDirectory() as d:
    os.chdir(d)
    insensitive = os.path.exists(d.upper()) or (os.mkdir("Probe") or os.path.exists("probe"))
    for src, dst in [("photos", "photos")] + ([("photos", "Photos")] if insensitive else []):
        shutil.rmtree("photos", ignore_errors=True)
        os.mkdir("photos"); open("photos/f", "w").close()
        got = shutil.move(src, dst)
        print(f"folder: move({src!r}, {dst!r}): expected {dst!r}, got {got!r}; on disk now: {[x for x in os.listdir('.') if x != 'Probe']}")
        bad |= got != dst
        shutil.rmtree("photos")
        open("photos", "w").close()
        print(f"file:   move({src!r}, {dst!r}): got {shutil.move(src, dst)!r}")
        os.remove("photos")
    os.chdir("/")
sys.exit(bad)
~~~~

</details>

### `TimedRotatingFileHandler("midnight")` is 30 minutes off on Lord Howe Island

CPython 3.14.11. From a general rule.

**What should happen:** [table](https://docs.python.org/3.14/library/logging.handlers.html#logging.handlers.TimedRotatingFileHandler): "Roll over at midnight"

**What pyv showed:**

~~~~text
next rollover at Sun Oct 6 23:30:00 2024
~~~~

<details><summary>Script</summary>

~~~~python
"""TimedRotatingFileHandler(when="midnight") rolls over at 23:30 or 00:30 when the clocks change by half an hour (Australia/Lord_Howe).

Docs: 'midnight': "Roll over at midnight, if atTime not specified, else at time atTime"."""
import os, sys, tempfile, time
from datetime import datetime
from zoneinfo import ZoneInfo
if not hasattr(time, "tzset"): sys.exit("needs time.tzset")
import logging.handlers
bad = False
with tempfile.TemporaryDirectory() as d:
    for zone, day, change in [("Australia/Sydney", (2024, 10, 5), "+60 min"), ("Australia/Lord_Howe", (2024, 10, 5), "+30 min"), ("Australia/Lord_Howe", (2024, 4, 6), "-30 min"), ("Australia/Lord_Howe", (2024, 6, 1), "none")]:
        os.environ["TZ"] = zone; time.tzset()
        for hour in (12, 24 + 1):       # at noon the day before the change; at 01:00 on the day of it
            now = datetime(*day, 12, tzinfo=ZoneInfo(zone)).timestamp() + (hour - 12) * 3600
            p = os.path.join(d, "app.log"); open(p, "w").close(); os.utime(p, (now, now))      # the handler starts from the time of the file
            h = logging.handlers.TimedRotatingFileHandler(p, when="midnight")
            t = time.localtime(h.rolloverAt); h.close()
            wrong = (t.tm_hour, t.tm_min) != (0, 0)
            print(f"{zone:20} clocks {change:8} from {time.strftime('%a %d %b %H:%M', time.localtime(now))}: next rollover {time.strftime('%a %d %b %H:%M', t)}{'   <- expected 00:00' if wrong else ''}")
            bad |= wrong
sys.exit(bad)
~~~~

</details>

### `urllib.request`: one `Request` reused at a URL that redirects fails on the 5th open

CPython 3.14.11. From a general rule.

**What should happen:** The docs don't say that a Request can only be used once

**What pyv showed:**

~~~~text
loop(301, 2) raised AssertionError: 1
~~~~

<details><summary>Script</summary>

~~~~python
"""urllib.request: one Request object opened again and again at a URL that redirects ONCE fails on the 5th time as an 'infinite loop'."""
import http.server, sys, threading, urllib.error, urllib.request as R
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/old": self.send_response(302); self.send_header("Location", "/new"); self.send_header("Content-Length", "0"); self.end_headers()
        else: self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self, *a): pass
srv = http.server.HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
o = R.build_opener(R.ProxyHandler({})); url = f"http://127.0.0.1:{srv.server_port}/old"
def run(make):
    out = []
    for _ in range(6):
        try: out.append(o.open(make()).read())
        except urllib.error.HTTPError as e: out.append(str(e).replace("\n", " ")[:90])
    return out
req = R.Request(url); same, fresh = run(lambda: req), run(lambda: R.Request(url))
print("same Request :", *same, sep="\n   "); print("fresh Request:", fresh); srv.shutdown()
sys.exit(same != fresh)
~~~~

</details>

### `XMLGenerator` crashes on `xmlns=""`

CPython 3.14.11. From a general rule.

**What should happen:** XMLGenerator "will reproduce the original document being parsed"

**What pyv showed:**

~~~~text
namespaces('a', '', 'a', '', 'a', " xmlns=''", 'utf-8', False) raised AttributeError: 'NoneType' object has no attribute 'replace'
~~~~

<details><summary>Script</summary>

~~~~python
"""xml.sax.saxutils.XMLGenerator (namespace mode) crashes on xmlns="" (taking the default namespace away)."""
import io, sys, xml.sax
from xml.sax import handler, make_parser, saxutils
doc = b'<r xmlns="u"><a xmlns="">t</a></r>'
def copy(d):
    out = io.StringIO(); p = make_parser(); p.setFeature(handler.feature_namespaces, True)
    p.setContentHandler(saxutils.XMLGenerator(out, "utf-8")); p.parse(io.BytesIO(d)); return out.getvalue()
print("without xmlns='':", copy(b'<r xmlns="u"><a>t</a></r>').split("\n")[-1])
try: got = copy(doc).split("\n")[-1]; bad = 'xmlns=""' not in got
except AttributeError as e: got = f"AttributeError: {e}"; bad = True
print("with xmlns=''   :", got, "| expected", doc.decode()); sys.exit(bad)
~~~~

</details>

### `XMLGenerator` writes an element into the wrong namespace

CPython 3.14.11. From a general rule.

**What should happen:** XMLGenerator "will reproduce the original document being parsed"

**What pyv showed:**

~~~~text
namespaces('a', " xmlns='u' xmlns:p='u' p:k='2' k='3'", 'a', " xmlns:p='v'", 'a', '', 'utf-8', False)
~~~~

<details><summary>Script</summary>

~~~~python
"""XMLGenerator (namespace mode) writes an element into the wrong namespace when a prefix is declared again further in."""
import io, sys, xml.sax, xml.etree.ElementTree as ET
from xml.sax import handler, make_parser, saxutils
def copy(d):
    out = io.StringIO(); p = make_parser(); p.setFeature(handler.feature_namespaces, True)
    p.setContentHandler(saxutils.XMLGenerator(out, "utf-8")); p.parse(io.BytesIO(d)); return out.getvalue().split("\n", 1)[1]
bad = False
for d in (b'<a xmlns="u" xmlns:p="u"><b xmlns:p="v"/></a>', b'<q:a xmlns:q="u" xmlns:p="u"><q:b xmlns:p="v"/></q:a>'):
    c = copy(d); t = [[e.tag for e in ET.fromstring(x).iter()] for x in (d, c)]
    print(d.decode(), "->", c, "| tags", *t); bad |= t[0] != t[1]
sys.exit(bad)
~~~~

</details>

### `zipfile.Path` and `zipp`: a missing path can count as a folder

CPython 3.14.11. From a general rule.

**What should happen:** "is\_dir(): Return True if the current context references a directory" (https://docs.python.org/3.14/library/zipfile.html#path-objects); "A pathlib-compatible interface for zip files".

**What pyv showed:**

~~~~text
Violation: like_pathlib_without_folder_entries raised AssertionError: ('plain', 'a.txt/b', {'children': ([], None), 'is_dir': (True, False)}) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""zipp.Path / zipfile.Path: a missing path with an ending slash, or the parent of a missing path, is said to be a folder; joinpath(file, '') loses the file."""
import io, pathlib, sys, tempfile, zipfile
libs = [("zipfile", zipfile.Path)]
try: import zipp; libs.append(("zipp", zipp.Path))
except ImportError: pass
bad = 0
with tempfile.TemporaryDirectory() as t:
    (pathlib.Path(t) / "a.txt").write_text("a"); ref = pathlib.Path(t)
    b = io.BytesIO(); z = zipfile.ZipFile(b, "w"); z.writestr("a.txt", "a"); z.close()
    cases = {"root / 'nope/'": lambda r: r / "nope/", "(root / 'nope/x').parent": lambda r: (r / "nope/x").parent, "root.joinpath('a.txt', '')": lambda r: r.joinpath("a.txt", "")}
    for name, Path in libs:
        for text, f in cases.items():
            p, q = f(Path(zipfile.ZipFile(b))), f(ref)
            got, want = (p.exists(), p.is_dir(), p.is_file()), (q.exists(), q.is_dir(), q.is_file())
            print(f"{name}: {text}: (exists, is_dir, is_file) = {got}, pathlib: {want}"); bad |= got != want
sys.exit(int(bad))
~~~~

</details>

### `zipimport`: `get_source` ignores the declared encoding, so tracebacks fail

CPython 3.14.11. From a general rule.

**What should happen:** [get_source](https://docs.python.org/3.14/library/zipimport.html#zipimport.zipimporter.get_source): "Return the source code for the specified module"; PEP 263

**What pyv showed:**

~~~~text
cookie ... from the zip {'m': ('UnicodeDecodeError', ...)}
~~~~

<details><summary>Script</summary>

~~~~python
"""zipimporter.get_source ignores the encoding declared in the source. A module in a zip with "# coding: latin-1" imports and runs, but
get_source raises UnicodeDecodeError, and so do traceback.format_exc() and inspect.getsource() for its functions.

Docs: zipimporter.get_source(fullname): "Return the source code for the specified module." The folder loader decodes as PEP 263 says."""
import inspect, os, sys, tempfile, traceback, zipfile, zipimport
source = "# coding: latin-1\nx = 'é'\ndef f():\n    1/0\n"
bad = False
with tempfile.TemporaryDirectory() as d:
    z = os.path.join(d, "z.zip")
    with zipfile.ZipFile(z, "w") as f: f.writestr("in_zip.py", source.encode("latin-1"))
    with open(os.path.join(d, "in_folder.py"), "wb") as f: f.write(source.encode("latin-1"))
    sys.path[:0] = [z, d]; sys.dont_write_bytecode = True
    import in_folder, in_zip
    for m in (in_folder, in_zip):
        def tb():
            try: m.f()
            except ZeroDivisionError: return traceback.format_exc().splitlines()[-1]
        for what, f in [("x", lambda: m.x), ("get_source", lambda: m.__spec__.loader.get_source(m.__name__) == source), ("traceback.format_exc", tb), ("inspect.getsource", lambda: inspect.getsource(m.f))]:
            try: print(f"{m.__name__:9} {what}: {f()!r}")
            except Exception as e: print(f"{m.__name__:9} {what}: raised {type(e).__name__}"); bad = True
sys.exit(bad)
~~~~

</details>

### A manager's Condition made with a manager's RLock can't notify or wait

CPython 3.14.11. Suspected first.

**What should happen:** "If lock is supplied then it should be a proxy for a threading.Lock or threading.RLock object." https://docs.python.org/3.14/library/multiprocessing.html

**What pyv showed:**

~~~~text
condition('RLock', 'c.acquire()', 'c.acquire()', 'c.notify()'): RuntimeError, threading.Condition gives None
~~~~

<details><summary>Script</summary>

~~~~python
"""A manager's Condition with a manager's RLock can't notify or wait. Nothing forced."""
import multiprocessing as mp, sys
if __name__ == "__main__":
    bad = False
    with mp.get_context("spawn").Manager() as m:
        for kind in ("Lock", "RLock"):
            c = m.Condition(getattr(m, kind)())
            with c:
                try: c.notify(); out = "fine"
                except RuntimeError as e: out = repr(e)
            print(f"{kind}: notify() with the lock held: expected fine, actual {out}"); bad |= out != "fine"
    sys.exit(bad)
~~~~

</details>

### ast.unparse: `with ((a, b)):` comes back as two context managers

CPython 3.14.11. From a general rule.

**What should happen:** "generate a string with code that would produce an equivalent ast.AST object if parsed back with ast.parse()" https://docs.python.org/3.14/library/ast.html#ast.unparse

**What pyv showed:**

~~~~text
stmt('with ({0}): pass', '(x, y)'): one item with a Tuple became two items
~~~~

<details><summary>Script</summary>

~~~~python
"""ast.unparse drops the parentheses of a tuple that is the only item of a with, which makes it two items"""
import ast, sys
src = "with (a, b):\n    pass", "with ((a, b)):\n    pass"
tree = ast.parse(src[1]); text = ast.unparse(tree); back = ast.parse(text)
print("source: ", src[1].split("\n")[0], "-> items:", len(tree.body[0].items))
print("unparse:", text.split("\n")[0], "-> items:", len(back.body[0].items), "(expected 1)")
sys.exit(ast.dump(tree) != ast.dump(back))
~~~~

</details>

### asyncio subprocess transport.close() after the child has ended turns its return code into 255

CPython 3.14.11. Suspected first.

**What should happen:** get\_returncode(): "Return the subprocess return code as an integer"; close(): "kill the subprocess if it hasn't returned yet" https://docs.python.org/3.14/library/asyncio-protocol.html

**What pyv showed:**

~~~~text
code_is_kept('exit 0', 'kill', 'close', False) raised AssertionError: (255, [], ['made', 'exited', 'lost'])
~~~~

<details><summary>Script</summary>

~~~~python
"""transport.close() just after the child has ended, before asyncio has been told: return code 255 instead of 0.
The order is forced with waitid(WNOWAIT), which looks at the child without taking its status."""
import asyncio, os, sys
async def main():
    loop = asyncio.get_running_loop()
    class P(asyncio.SubprocessProtocol):
        def __init__(self): self.lost = loop.create_future()
        def connection_lost(self, exc): self.lost.set_result(None)
    t, p = await loop.subprocess_exec(P, "/bin/sh", "-c", "exit 0", stdin=None, stdout=None, stderr=None)
    try: os.waitid(os.P_PID, t.get_pid(), os.WEXITED | os.WNOWAIT)
    except ChildProcessError: pass
    t.close(); await p.lost
    return t.get_returncode()
codes = [asyncio.run(main()) for _ in range(20)]
print("expected return codes {0}, actual", set(codes), f"({sum(c != 0 for c in codes)} of 20 wrong)"); sys.exit(set(codes) != {0})
~~~~

</details>

### asyncio write-pipe transport: close() in resume\_writing() ends the connection twice

CPython 3.14.11. Suspected first.

**What should happen:** "Connection callbacks are called on all protocols, exactly once per a successful connection." https://docs.python.org/3.14/library/asyncio-protocol.html

**What pyv showed:**

~~~~text
any_order('pipe', ('write', 'write', 'big'), 'close'): AttributeError "'NoneType' object has no attribute 'close'"
~~~~

<details><summary>Script</summary>

~~~~python
"""A pipe transport closed in resume_writing() is lost twice: AttributeError in the loop. Nothing forced."""
import asyncio, os, sys
async def main():
    loop = asyncio.get_running_loop(); errors, lost = [], []
    loop.set_exception_handler(lambda l, c: errors.append(repr(c.get("exception") or c["message"])))
    class P(asyncio.BaseProtocol):
        def connection_made(self, t): self.t = t
        def pause_writing(self): pass
        def resume_writing(self): self.t.close()
        def connection_lost(self, exc): lost.append(exc)
    r, w = os.pipe()
    t, _ = await loop.connect_write_pipe(P, os.fdopen(w, "wb", 0))
    t.write(b"x" * 300_000)
    n = 0
    while n < 300_000: n += len(await loop.run_in_executor(None, os.read, r, 65536))
    for _ in range(5): await asyncio.sleep(0.01)
    os.close(r)
    return errors, lost
errors, lost = asyncio.run(main())
print("expected: connection_lost once, no errors"); print("actual:   connection_lost", len(lost), "time(s), errors", errors)
sys.exit(bool(errors) or len(lost) != 1)
~~~~

</details>

### compileall: -b with two optimization levels and --hardlink-dupes deletes the .pyc

CPython 3.14.11. Suspected first.

**What should happen:** "use hard links to consolidate duplicate files"; -b "Write the byte-code files to their legacy locations and names"

**What pyv showed:**

~~~~text
links(True, True, (0, 1), False, False): not ok, no .pyc
~~~~

<details><summary>Script</summary>

~~~~python
"""compileall -b -o 0 -o 1 --hardlink-dupes deletes the .pyc it has just written"""
import os, subprocess, sys, tempfile
with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(__file__))) as d:
    open(d + "/m.py", "w").close()
    r = subprocess.run([sys.executable, "-m", "compileall", "-q", "-b", "-o", "0", "-o", "1", "--hardlink-dupes", d], capture_output=True, text=True)
    have = os.path.exists(d + "/m.pyc"); print("exit", r.returncode, r.stdout.strip().replace(d, "D"), r.stderr.strip()[-200:].replace(d, "D"))
print("m.pyc exists:", have, "(expected exit 0 and True, as without --hardlink-dupes)")
sys.exit(not have)
~~~~

</details>

### compileall: a slash at the end of the folder puts another path into the .pyc files (-d, -s, ddir, stripdir)

CPython 3.14.11. Suspected first.

**What should happen:** "-d destdir: Directory prepended to the path to each file being compiled"; "-s strip\_prefix: Remove the given prefix from paths recorded in the .pyc files." https://docs.python.org/3.14/library/compileall.html

**What pyv showed:**

~~~~text
destdir('pkg/', '/usr/lib/x', False): /usr/lib/x/pkg/m.py instead of /usr/lib/x/m.py
~~~~

<details><summary>Script</summary>

~~~~python
"""compileall -d / -s with a slash at the end of the folder: another path ends up in the .pyc"""
import glob, marshal, os, subprocess, sys, tempfile
def names(*args):
    with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(__file__))) as d:
        os.makedirs(d + "/build/pkg"); open(d + "/build/pkg/m.py", "w").close()
        r = subprocess.run([sys.executable, "-m", "compileall", "-q", *args], cwd=d, capture_output=True, text=True)
        with open(glob.glob(d + "/build/pkg/__pycache__/*.pyc")[0], "rb") as f: return marshal.loads(f.read()[16:]).co_filename, r.stdout.strip()
a, b = names("-d", "/usr/lib/app", "build"), names("-d", "/usr/lib/app", "build/")
c, d = names("-s", "build", "-p", "/usr/lib/app", "build"), names("-s", "build/", "-p", "/usr/lib/app", "build")
print("-d /usr/lib/app build           ->", *a); print("-d /usr/lib/app build/          ->", *b)
print("-s build  -p /usr/lib/app build ->", *c); print("-s build/ -p /usr/lib/app build ->", *d)
print("expected /usr/lib/app/pkg/m.py four times")
sys.exit({a[0], b[0], c[0], d[0]} != {"/usr/lib/app/pkg/m.py"})
~~~~

</details>

### Connection.recv\_bytes\_into() loses the end of the message in a buffer of larger items

CPython 3.14.11. From a general rule.

**What should happen:** "Read into buf a complete message of byte data sent from the other end of the connection and return the number of bytes in the message" https://docs.python.org/3.14/library/multiprocessing.html

**What pyv showed:**

~~~~text
send_slice('abc', 0, None, 'into2', False) raised AssertionError: ([b'   ', b'next'], [b'abc', b'next'])
~~~~

<details><summary>Script</summary>

~~~~python
"""recv_bytes_into() returns 7 but stores 4 of the 7 bytes. Nothing forced."""
import array, sys
from multiprocessing import Pipe
if __name__ == "__main__":
    r, w = Pipe(False)
    w.send_bytes(b"ABCDEFG")
    room = array.array("i", [0, 0, 0])
    n = r.recv_bytes_into(room)
    got = room.tobytes()[:n]
    print("returned", n); print("expected in the buffer:", b"ABCDEFG"); print("actual:                ", got)
    sys.exit(got != b"ABCDEFG")
~~~~

</details>

### Docs: `dataclasses.replace()` with an `init=False` field raises TypeError, not ValueError

CPython 3.14.11. From a general rule.

**What should happen:** "It is an error for changes to contain any fields that are defined as having init=False. A ValueError will be raised in this case." https://docs.python.org/3.14/library/dataclasses.html#dataclasses.replace

**What pyv showed:**

~~~~text
made(('req', 'noinit'), False, False) raised TypeError: field y is declared with init=False, it cannot be specified with replace() (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""dataclasses.replace() with an init=False field: docs say ValueError."""
import dataclasses as dc, sys
@dc.dataclass
class A:
    x: int = dc.field(init=False, default=1)
try: dc.replace(A(), x=2)
except Exception as e: print("expected: ValueError   actual:", type(e).__name__, "-", e); sys.exit(not isinstance(e, ValueError))
~~~~

</details>

### inspect.signature: a partial whose Placeholder lands in \*args shows no required argument

CPython 3.14.11. From a general rule.

The script needs Python 3.14 or later.

**What should happen:** "If any Placeholder sentinels are present, all must be filled at call time" (functools); "bind ... raises a TypeError if the passed arguments do not match the signature" (inspect)

**What pyv showed:**

~~~~text
signature (a, /, *r, k, **kw) binds one argument, the call needs two
~~~~

<details><summary>Script</summary>

~~~~python
"""inspect.signature of a partial whose Placeholder lands in *args says that the argument may be left out"""
import inspect, sys
from functools import partial, Placeholder as _
def f(*args): return args
p = partial(f, _, "b"); s = inspect.signature(p)
def ok(g):
    try: g(); return "accepted"
    except TypeError as e: return f"TypeError: {e}"
print("signature:", s); a, b = ok(s.bind), ok(p); print("bind():", a); print("p():   ", b)
sys.exit(a.split(":")[0] != b.split(":")[0])
~~~~

</details>

### JoinableQueue.join() waits for ever after an item that couldn't be pickled

CPython 3.14.11. Suspected first.

**What should happen:** "Block until all items in the queue have been gotten and processed." https://docs.python.org/3.14/library/multiprocessing.html

**What pyv showed:**

~~~~text
joinable(('ok', 'bad'), 1) raised AssertionError: ['put', 'put', 'join waits for ever']
~~~~

<details><summary>Script</summary>

~~~~python
"""put() of something that can't be pickled: the item is dropped, but join() waits for it for ever. Nothing forced."""
import multiprocessing as mp, sys, threading
if __name__ == "__main__":
    q = mp.get_context("spawn").JoinableQueue()
    q.put(1); q.put(lambda: 0)            # the feeder thread prints the pickling error and drops the second
    print("got", q.get(timeout=5)); q.task_done()
    t = threading.Thread(target=q.join, daemon=True); t.start(); t.join(3)
    q.close()
    print("queue empty:", q.empty() if not q._closed else True, "- expected join() to return, actual:", "still waiting after 3 s" if t.is_alive() else "returned")
    sys.stdout.flush(); sys.exit(t.is_alive())
~~~~

</details>

### KqueueSelector.select() gives two entries for one ready file object

CPython 3.14.11. From a general rule.

The script needs macOS or BSD.

**What should happen:** "This returns a list of (key, events) tuples, one for each ready file object" https://docs.python.org/3.14/library/selectors.html

**What pyv showed:**

~~~~text
agree(('reg R', 'mod RW', 'send')): select and poll give one entry with events 3, kqueue two
~~~~

<details><summary>Script</summary>

~~~~python
"""KqueueSelector.select() returns two entries for one ready file object (macOS, BSD). Nothing forced."""
import selectors, socket, sys
if not hasattr(selectors, "KqueueSelector"):
    sys.exit("needs kqueue")
a, b = socket.socketpair()
b.send(b"x")
def ask(cls):
    with cls() as s:
        s.register(a, selectors.EVENT_READ | selectors.EVENT_WRITE)
        return [ev for key, ev in s.select(0)]
want, got = ask(selectors.PollSelector), ask(selectors.KqueueSelector)
print("DefaultSelector here:", selectors.DefaultSelector.__name__)
print("expected (one entry, as PollSelector):", want); print("actual:                               ", got)
sys.exit(got != want)
~~~~

</details>

### logging.config.dictConfig(): a logger's old filters (and propagate) survive a new configuration

CPython 3.14.11. Suspected first.

**What should happen:** "incremental ... defaults to False, which means that the specified configuration replaces the existing configuration with the same semantics as used by the existing fileConfig() API" https://docs.python.org/3.14/library/logging.config.html

**What pyv showed:**

~~~~text
replaces('absent', 'filter', 'absent', 'handler') raised AssertionError: ([{'filters': 1}], [{'filters': 0}])
~~~~

<details><summary>Script</summary>

~~~~python
"""A second dictConfig() leaves the filters of the first one on the logger. Nothing forced."""
import logging, logging.config, sys
class Mute(logging.Filter):
    def filter(self, record): return False
first = {"version": 1, "filters": {"mute": {"()": Mute}}, "handlers": {"h": {"class": "logging.StreamHandler"}},
         "loggers": {"app": {"handlers": ["h"], "filters": ["mute"]}}}
second = {"version": 1, "handlers": {"h": {"class": "logging.StreamHandler"}}, "loggers": {"app": {"handlers": ["h"]}}}
logging.config.dictConfig(first); logging.config.dictConfig(second)
app = logging.getLogger("app")
print("handlers:", len(app.handlers), "(replaced)"); print("filters: expected [], actual", app.filters)
app.error("this line is expected on stderr")
sys.exit(bool(app.filters))
~~~~

</details>

### logging.config: a child logger disabled by one configuration stays silent when the next one names its parent

CPython 3.14.11. Suspected first.

**What should happen:** "disable any existing non-root loggers unless they or their ancestors are explicitly named in the logging configuration" https://docs.python.org/3.14/library/logging.config.html

**What pyv showed:**

~~~~text
configure('', 'a', True, False): 'a.b' disabled though 'a' is named
~~~~

<details><summary>Script</summary>

~~~~python
"""A logger disabled by one configuration stays disabled when the next one names its parent. Nothing forced."""
import logging, logging.config, sys
child = logging.getLogger("app.db")          # made at import time, as modules do
logging.config.dictConfig({"version": 1})   # a first, plain configuration
handlers = {"h": {"class": "logging.StreamHandler", "stream": "ext://sys.stdout"}}
logging.config.dictConfig({"version": 1, "handlers": handlers, "loggers": {"app": {"handlers": ["h"], "level": "INFO"}}})
logging.getLogger("app").error("from app"); child.error("from app.db")
print("app.db disabled: expected False (its ancestor is named), actual", child.disabled); sys.exit(child.disabled)
~~~~

</details>

### Manager list proxy: `l.extend(l)` and `l += l` never end and fill the manager's memory

CPython 3.14.11. Suspected first.

**What should happen:** "In this way, a proxy can be used just like its referent can" (Proxy Objects) https://docs.python.org/3.14/library/multiprocessing.html

**What pyv showed:**

~~~~text
lists('x.append(9)', 'x += x'): 'HANG'
~~~~

<details><summary>Script</summary>

~~~~python
"""l.extend(l) on a manager's list never ends, and the manager's memory grows. Nothing forced; the manager is killed after 1 s."""
import multiprocessing as mp, sys, threading
if __name__ == "__main__":
    m = mp.get_context("spawn").Manager()
    l = m.list([1, 2])
    done = []
    def go():
        try: l.extend(l); done.append(list(l))
        except (EOFError, OSError): pass
    t = threading.Thread(target=go, daemon=True); t.start(); t.join(1)
    if not done:
        n = len(m.list()) if False else None
        m._process.kill(); t.join(5)
    print("expected [1, 2, 1, 2]"); print("actual  ", done[0] if done else "still extending after 1 s")
    sys.exit(not done)
~~~~

</details>

### multiprocessing.dummy: Connection.poll(None) raises TypeError

CPython 3.14.11. Suspected first.

**What should happen:** "multiprocessing.dummy replicates the API of multiprocessing"; poll(): "If timeout is None then an infinite timeout is used" https://docs.python.org/3.14/library/multiprocessing.html

**What pyv showed:**

~~~~text
poll(None) [threads 0 1 0] raised TypeError: '<=' not supported between instances of 'NoneType' and 'float'
~~~~

<details><summary>Script</summary>

~~~~python
"""multiprocessing.dummy's Connection.poll(None) raises TypeError. Nothing forced."""
import multiprocessing, multiprocessing.dummy, sys, threading
if __name__ == "__main__":
    bad = False
    for m in (multiprocessing, multiprocessing.dummy):
        a, b = m.Pipe(); t = threading.Timer(0.3, a.send, (1,)); t.start()   # something comes a little later
        try: out = b.poll(None)
        except TypeError as e: out = repr(e)
        t.join(); print(m.__name__, "- expected True, actual", out); bad |= out is not True
    sys.exit(bad)
~~~~

</details>

### multiprocessing.managers: dropping a proxy in one thread can delete an object that another thread has just made

CPython 3.14.11. Suspected first.

The script waits for the race to happen by itself. It did on Python 3.14 and 3.15, and not on 3.13.

**What should happen:** "A shared object gets deleted from the manager process when there are no longer any proxies referring to it" https://docs.python.org/3.14/library/multiprocessing.html

**What pyv showed:**

~~~~text
drop_and_create(0) [threads 0 1 2 1 0] raised AssertionError: ('1', {'0': (None, ())}, {'1': 1}): the new object's entry is gone, its refcount is 1
~~~~

<details><summary>Script</summary>

~~~~python
"""One thread drops a proxy while another makes an object: the manager deletes the new object. Threads run as they like; counts how often.
The class takes 1 ms to make, so that threads meet at the manager's lock. Nothing forced. Runs until the first error, 17 s at most."""
import sys, threading, time, multiprocessing as mp
from multiprocessing.managers import BaseManager
class Thing:
    def __init__(self): time.sleep(0.001)
    def get(self): return 1
class M(BaseManager): pass
M.register("Thing", Thing)
def work(m, bad, count, stop):
    while time.time() < stop and not bad:
        try: t = m.Thing(); del t; u = m.Thing(); u.get()
        except Exception as e: bad.append(str(e).strip().splitlines()[-2:] or repr(e))
        count.append(1)
if __name__ == "__main__":
    m = M(ctx=mp.get_context("spawn")); m.start(); bad, count = [], []; stop = time.time() + 17
    ts = [threading.Thread(target=work, args=(m, bad, count, stop)) for _ in range(8)]
    for t in ts: t.start()
    for t in ts: t.join()
    print(f"{len(count)} objects made by 8 threads: expected no errors, actual {bad[:2]}"); m.shutdown(); sys.exit(bool(bad))
~~~~

</details>

### multiprocessing.Queue.put() that raises keeps a place in the queue for good

CPython 3.14.11. Suspected first.

**What should happen:** Queue(maxsize), put(): Full only when "no free slot" is available https://docs.python.org/3.14/library/multiprocessing.html

**What pyv showed:**

~~~~text
joinable(('nothread', 'ok'), 1) raised AssertionError: ['refused', 'Full', 'joined']
~~~~

<details><summary>Script</summary>

~~~~python
"""put() raises because its thread can't be started, and keeps a place in the queue. The failure is forced: Thread.start raises once."""
import multiprocessing as mp, queue, sys, threading
if __name__ == "__main__":
    q = mp.get_context("spawn").Queue(1); real = threading.Thread.start
    def start(self): raise RuntimeError("can't start new thread")
    threading.Thread.start = start
    try: q.put(1)
    except RuntimeError as e: print("first put raised:", e)
    finally: threading.Thread.start = real
    try: q.put(2, timeout=1); out = "accepted"
    except queue.Full: out = "Full"
    try: item = q.get(timeout=1)
    except queue.Empty: item = "Empty"
    print("second put: expected accepted, actual", out, "; get:", item); q.cancel_join_thread(); sys.exit(out == "Full")
~~~~

</details>

### multiprocessing.Value() of a derived Structure hides the inherited fields; writes to them are lost

CPython 3.14.11. Suspected first.

**What should happen:** synchronized(): "Return a process-safe wrapper object for a ctypes object" https://docs.python.org/3.14/library/multiprocessing.html

**What pyv showed:**

~~~~text
fields('child', 7, 'Value') raised AssertionError: ('x', 7, 0)
~~~~

<details><summary>Script</summary>

~~~~python
"""Value() of a structure with a base structure: writes to the inherited fields don't reach shared memory. Nothing forced."""
import ctypes, multiprocessing as mp, sys
class Point(ctypes.Structure): _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int)]
class Point3(Point): _fields_ = [("z", ctypes.c_int)]
if __name__ == "__main__":
    v = mp.get_context("spawn").Value(Point3, 1, 2, 3)
    try: print("v.x: expected 1, actual", v.x)
    except AttributeError as e: print("v.x: expected 1, actual", repr(e))
    v.x = 7; v.z = 9
    got = v.get_obj().x, v.get_obj().z
    print("after v.x = 7; v.z = 9 shared memory holds: expected (7, 9), actual", got); sys.exit(got != (7, 9))
~~~~

</details>

### Pool.map\_async([]) and starmap\_async([]) never call their callback

CPython 3.14.11. Suspected first.

**What should happen:** "If callback is specified then it should be a callable which accepts a single argument. When the result becomes ready callback is applied to it, that is unless the call failed" https://docs.python.org/3.14/library/multiprocessing.html

**What pyv showed:**

~~~~text
one_callback('map_async', 0, '', None, False) raised AssertionError: [['ok', []], [], True]
~~~~

<details><summary>Script</summary>

~~~~python
"""map_async([]) never calls its callback. Nothing forced."""
import sys
from multiprocessing.pool import ThreadPool
if __name__ == "__main__":
    calls = []
    with ThreadPool(1) as p:
        r = p.map_async(abs, [], callback=calls.append)
        r.wait(5); print("ready:", r.ready(), "result:", r.get())
        p.map_async(abs, [-1], callback=calls.append).wait(5)
        p.close(); p.join()
    print("expected calls [[], [1]]"); print("actual  ", calls)
    sys.exit(calls != [[], [1]])
~~~~

</details>

### Pure-Python `ElementTree.Element`: `r[0:1] = generator` inserts nothing

CPython 3.14.11. From a general rule.

**What should happen:** A slice can be assigned from any iterable, as with a list. The C version does this

**What pyv showed:**

~~~~text
[('sets', '0:1', 'gen')], ['same'] against ['g1', 'g2', 'same']
~~~~

<details><summary>Script</summary>

~~~~python
"""Pure-Python xml.etree Element: assigning a generator to a slice silently inserts nothing (the C class and list insert)."""
import importlib, sys, xml.etree.ElementTree as C
sys.modules.pop("xml.etree.ElementTree"); sys.modules["_elementtree"] = None
P = importlib.import_module("xml.etree.ElementTree"); res = []
for M in (C, P):
    r = M.Element("r"); r.append(M.Element("old")); r[0:1] = (M.Element(t) for t in "ab"); res.append([e.tag for e in r])
print("C:", res[0], "| pure Python:", res[1], "| expected ['a', 'b']"); sys.exit(res[0] != res[1])
~~~~

</details>

### ShareableList accepts a negative index out of range and overwrites its own bookkeeping

CPython 3.14.11. From a general rule.

**What should happen:** "mutable list-like object" (a list raises IndexError; so does the code for other bad indexes) https://docs.python.org/3.14/library/multiprocessing.shared_memory.html

**What pyv showed:**

~~~~text
out_of_range(-3, 'read', 1) raised AssertionError: (113, [1, 5], [1, 5])
~~~~

<details><summary>Script</summary>

~~~~python
"""ShareableList takes a negative index that is out of range, and writes over the list's own bookkeeping. Nothing forced."""
import sys
from multiprocessing import shared_memory
if __name__ == "__main__":
    s = shared_memory.ShareableList([1, 5]); bad = False
    try:
        for what in ("s[-3]", "s[-4] = 7"):
            try:
                out = repr(eval(what)) if "=" not in what else exec(what)
            except IndexError:
                out = "IndexError"
            print(f"{what}: expected IndexError, actual {out}"); bad |= out != "IndexError"
        try: now = list(s)
        except Exception as e: now = repr(e)
        print("list afterwards: expected [1, 5], actual", now); bad |= now != [1, 5]
    finally:
        s.shm.close(); s.shm.unlink()
    sys.exit(bad)
~~~~

</details>

### ShareableList: an assignment that raises has destroyed the old value

CPython 3.14.11. From a general rule.

**What should happen:** "mutable list-like object", int "signed 64-bit"; a value that does not fit is refused https://docs.python.org/3.14/library/multiprocessing.shared_memory.html

**What pyv showed:**

~~~~text
like_a_list('ab', 'ab', 'num3', 0) raised AssertionError: ([0, 'ab'], ['ab', 'ab'], 'error') (num3 = 2**63)
~~~~

<details><summary>Script</summary>

~~~~python
"""An assignment that raises has destroyed the old value. Nothing forced."""
import struct, sys
from multiprocessing import shared_memory
if __name__ == "__main__":
    s = shared_memory.ShareableList([1.5, "abc"])
    try:
        try: s[0] = 2**63
        except struct.error as e: print("s[0] = 2**63 raised:", e)
        got = list(s)
        print("expected [1.5, 'abc']"); print("actual  ", got)
    finally:
        s.shm.close(); s.shm.unlink()
    sys.exit(got != [1.5, "abc"])
~~~~

</details>

### socketserver.ThreadingMixIn: server\_close() raises if a request's thread couldn't be started

CPython 3.14.11. Suspected first.

**What should happen:** "ThreadingMixIn.server\_close waits until all non-daemon threads complete" https://docs.python.org/3.14/library/socketserver.html

**What pyv showed:**

~~~~text
serve(('ok', 'no thread'), 'threads') raised RuntimeError: cannot join thread before it is started
~~~~

<details><summary>Script</summary>

~~~~python
"""A request whose thread could not be started makes server_close() raise. The failure is forced: Thread.start raises once."""
import socket, socketserver, sys, threading
class S(socketserver.ThreadingTCPServer):
    def handle_error(self, request, address): print("handle_error:", repr(sys.exception()))
s = S(("127.0.0.1", 0), socketserver.BaseRequestHandler)
c = socket.create_connection(s.server_address); real = threading.Thread.start
def start(self): raise RuntimeError("can't start new thread")
threading.Thread.start = start
try: s.handle_request()
finally: threading.Thread.start = real
try: s.server_close(); out = "closed"
except RuntimeError as e: out = repr(e)
c.close(); print("server_close(): expected closed, actual", out); sys.exit(out != "closed")
~~~~

</details>

### unittest.mock: a function under @patch.dict that calls itself leaves the dictionary patched for good

CPython 3.14.11. Suspected first.

**What should happen:** patch.dict docs: the dictionary is restored to its original state when the test ends

**What pyv showed:**

~~~~text
recursive(2, 'dict', False, 'deco'): d = {'a': 2, 'b': 3} instead of {'a': 1}
~~~~

<details><summary>Script</summary>

~~~~python
"""a function under @patch.dict that calls itself leaves the dict patched for good"""
import sys
from unittest.mock import patch
settings = {"debug": False}
@patch.dict(settings, {"debug": True})
def walk(n):
    if n: walk(n - 1)
walk(0); print("after walk(0):", settings)
walk(1); print("after walk(1):", settings, "(expected {'debug': False})")
class T: debug = False
@patch.object(T, "debug", True)
def walk2(n):
    if n: walk2(n - 1)
try: walk2(1)
except RuntimeError as e: print("patch.object in the same place:", repr(e), "and T.debug =", T.debug)
sys.exit(settings != {"debug": False})
~~~~

</details>

### unittest.mock: patch.dict that fails on the way in leaves the dictionary changed, and with clear=True leaves os.environ empty

CPython 3.14.11. From a general rule.

**What should happen:** "Patch a dictionary, or dictionary like object, and restore the dictionary to its original state after the test" https://docs.python.org/3.14/library/unittest.mock.html#patch-dict

**What pyv showed:**

~~~~text
one_test('none', 'number', True): 49 environment variables lost
~~~~

<details><summary>Script</summary>

~~~~python
"""patch.dict(os.environ, ..., clear=True) with a value that isn't text: the TypeError is right, but the environment stays empty"""
import os, sys
from unittest.mock import patch
os.environ["KEEP_ME"] = "yes"
before = dict(os.environ)
try:
    with patch.dict(os.environ, {"PORT": 8080}, clear=True):
        pass
except TypeError as e:
    print("TypeError (right):", e)
after = dict(os.environ)
os.environ.update(before)
half = {"A": "1"}
os.environ.pop("A", None)
try:
    with patch.dict(os.environ, {"A": "x", "B": 5}): pass
except TypeError: pass
left = os.environ.get("A")
print("expected: the", len(before), "variables of before, and no A")
print("actual:  ", len(after), "variables after clear=True, and A =", repr(left))
sys.exit(after != before or left is not None)
~~~~

</details>

### unittest.mock: reset\_mock(return\_value=True) or (side\_effect=True) raises TypeError on an autospecced function

CPython 3.14.11. From a general rule.

**What should happen:** "reset\_mock(\*, return\_value=False, side\_effect=False)" https://docs.python.org/3.14/library/unittest.mock.html#unittest.mock.Mock.reset_mock

**What pyv showed:**

~~~~text
_setup_func.<locals>.reset_mock() got an unexpected keyword argument 'return_value'
~~~~

<details><summary>Script</summary>

~~~~python
"""reset_mock(return_value=True) and (side_effect=True) are refused by the mock that create_autospec makes of a function"""
import sys
from unittest.mock import create_autospec, Mock
def f(a): pass
bad = 0
for name, m in ("Mock()", Mock()), ("create_autospec(f)", create_autospec(f)):
    m.side_effect = KeyError
    try: m.reset_mock(side_effect=True); print(name, "reset, side_effect =", m.side_effect)
    except TypeError as e: bad = 1; print(name, "TypeError:", e)
print("expected: both reset")
sys.exit(bad)
~~~~

</details>

### venv: --copies on an existing environment made with links stops halfway

CPython 3.14.11. From a general rule.

**What should happen:** "If an existing directory is specified, it will be re-used."; "--copies: Try to use copies rather than symlinks"

**What pyv showed:**

~~~~text
two_steps('', '--copies'): exit 1, "are the same file"
~~~~

<details><summary>Script</summary>

~~~~python
"""python -m venv --copies on an environment made with symlinks (the default on POSIX) fails halfway"""
import os, subprocess, sys, tempfile
if os.name == "nt": sys.exit("POSIX only")
with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(__file__))) as d:
    env = os.path.join(d, "env"); rc = []
    for o in ([], ["--copies"]):
        r = subprocess.run([sys.executable, "-m", "venv", "--without-pip", *o, env], capture_output=True, text=True)
        rc.append(r.returncode); print("venv", *o, "-> exit", r.returncode, r.stderr.strip().replace(d, "D"))
    cfg = open(os.path.join(env, "pyvenv.cfg")).read(); link = os.path.islink(os.path.join(env, "bin", "python"))
    print("bin/python is still a link:", link, "| pyvenv.cfg says --copies:", "--copies" in cfg)
print("expected: exit 0 and copies (the other order, --copies and then none, works)")
sys.exit(rc != [0, 0])
~~~~

</details>

<a id="lib-aiocache"></a>

## aiocache

### `multi_cached` restarts the expiry time

aiocache master at 900396c. Suspected first.

The script needs aiocache's development version. It doesn't run on release 0.12.3.

**What should happen:** A value that was only read from the cache keeps its expiry time

<details><summary>Script</summary>

~~~~python
import asyncio

from aiocache import SimpleMemoryCache, multi_cached

source = {"a": 1, "b": 2, "c": 3}


@multi_cached(keys_from_attr="ids", ttl=0.3, cache=SimpleMemoryCache())
async def get(ids):
    print("  loading", list(ids))
    return {key: source[key] for key in ids}


async def main():
    await get(["a"])
    source["a"] = 100  # the cached 1 should be gone 0.3 s from now
    for i, other in enumerate(["b", "c"] * 3, 1):
        await asyncio.sleep(0.2)
        print(f"{i * 0.2:.1f} s:", await get(["a", other]))


asyncio.run(main())
~~~~

</details>

### Callers wait the full 2 seconds when `maxsize` pushes out the lock

aiocache master at 900396c. Suspected first.

The script needs aiocache's development version. It doesn't run on release 0.12.3.

**What should happen:** Callers that wait for the same value go on as soon as it is there

<details><summary>Script</summary>

~~~~python
import asyncio
import time

from aiocache import SimpleMemoryCache
from aiocache.decorators import cached_stampede


async def run(maxsize):
    @cached_stampede(
        SimpleMemoryCache(maxsize=maxsize), lease=2, key_builder=lambda f, key: str(key)
    )
    async def load(key):
        await asyncio.sleep(0.1)
        return key

    async def timed(key):
        start = time.monotonic()
        await load(key)
        return round(time.monotonic() - start, 1)

    # 12 keys at once, two callers each; every load takes 0.1 s
    times = await asyncio.gather(*(timed(key) for key in range(12) for _ in range(2)))
    print(f"maxsize={maxsize}: seconds per call:", sorted(times))


asyncio.run(run(None))
asyncio.run(run(10))
~~~~

</details>

<a id="lib-aiocoap"></a>

## aiocoap

### A UDP message that ends in a payload marker without payload is accepted

aiocoap 0.4.17. Suspected first.

**What should happen:** RFC 7252 section 3: "The presence of a marker followed by a zero-length payload MUST be processed as a message format error." (https://www.rfc-editor.org/rfc/rfc7252#section-3)

**What pyv showed:**

~~~~text
Violation: tkl(0, True, b'', False) raised AssertionError: ('taken', '<aiocoap.Message: GET incoming, empty token, CON, MID 0x01>', 0) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"RFC 7252 section 3: a payload marker followed by a zero-length payload MUST be processed as a message format error."
from aiocoap import Message
from aiocoap.error import UnparsableMessage
def take(raw):
    try: return f"accepted, token {Message.decode(raw).token!r}"
    except UnparsableMessage: return "refused"
expected = "refused"
actual = take(bytes.fromhex("400100 01 ff"))

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

### An Empty message over TCP is handled as a request and answered with 4.04

aiocoap 0.4.17. Suspected first.

**What should happen:** RFC 8323 3.4: "Empty messages (Code 0.00) can always be sent and MUST be ignored by the recipient." (https://www.rfc-editor.org/rfc/rfc8323#section-3.4)

**What pyv showed:**

~~~~text
Violation: send('get', 'empty', 0) raised AssertionError: ([(1, b't', b'', b'\xb1a'), (0, b'', b'', b'')], [(1, b't', b'', b'\xb1a')]) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"RFC 8323 3.4: 'Empty messages (Code 0.00) can always be sent and MUST be ignored by the recipient.'"
import asyncio, aiocoap, aiocoap.resource as resource
async def main():
    s = await aiocoap.Context.create_server_context(resource.Site(), bind=("127.0.0.1", 56831), transports=["tcpserver"])
    r, w = await asyncio.open_connection("127.0.0.1", 56831)
    w.write(bytes.fromhex("00e1")); own = b""            # our CSM (7.01), empty
    await asyncio.sleep(0.3); own = await r.read(999)    # the server's CSM
    w.write(bytes.fromhex("0000"))                       # an Empty message
    try: got = await asyncio.wait_for(r.read(999), 1)
    except asyncio.TimeoutError: got = b""
    w.close(); await s.shutdown(); return got.hex()
expected = ""
actual = asyncio.run(main())

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

### Over CoAP-over-TCP the No-Response option of a request never reaches the server

aiocoap 0.4.17. Suspected first.

**What should happen:** RFC 7967: the option is sent by the client in a request to tell the server which responses it does not want (https://www.rfc-editor.org/rfc/rfc7967#section-2)

**What pyv showed:**

~~~~text
Violation: send('get', 'noresp', 0) raised AssertionError: ([(1, b't', b'', b'\xb1a'), (2, b't', b'', b'\xb1a')], [(1, b't', b'', b'\xb1a'), (2, b't', b'', b'\xb1a\xd1\xea\x1a')]) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"Over CoAP-over-TCP the No-Response option (RFC 7967) of a request must reach the server."
import asyncio, aiocoap, aiocoap.resource as resource
from aiocoap import Message, POST, CHANGED
seen = []
class R(resource.Resource):
    async def render_post(self, request): seen.append(request.opt.no_response); return Message(code=CHANGED)
async def main():
    root = resource.Site(); root.add_resource(["x"], R())
    s = await aiocoap.Context.create_server_context(root, bind=("127.0.0.1", 56830), transports=["tcpserver"])
    c = await aiocoap.Context.create_client_context(transports=["tcpclient"])
    try: await asyncio.wait_for(c.request(Message(code=POST, uri="coap+tcp://127.0.0.1:56830/x", no_response=26)).response, 3)
    except asyncio.TimeoutError: pass
    await c.shutdown(); await s.shutdown()
    return seen
expected = [26]
actual = asyncio.run(main())

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

<a id="lib-asn1crypto"></a>

## asn1crypto

### `Choice.load` refuses an indefinite-length value that the chosen type itself loads

asn1crypto 1.5.1. Suspected first.

**What should happen:** changelog.md mentions support for BER-encoded indefinite-length values several times; the same bytes load through the chosen type

**What pyv showed:**

~~~~text
ber_choice('none', 'none') raised ValueError: Insufficient data - 1 bytes requested but only 0 available
~~~~

<details><summary>Script</summary>

~~~~python
"""asn1crypto: Choice.load refuses an indefinite-length value that the chosen type loads"""
import sys
from asn1crypto import core

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

class Inner(core.Sequence):
    _fields = [("n", core.Integer)]
class Ch(core.Choice):
    _alternatives = [("s", Inner), ("i", core.Integer)]
data = bytes.fromhex("30800201010000")
expected = attempt(lambda: Inner.load(data).native["n"])
actual = attempt(lambda: Ch.load(data).native["n"])
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

### `RelativeOid` is encoded as an ordinary OID

asn1crypto 1.5.1. From a general rule.

**What should happen:** docs/universal\_types.md: "`RelativeOid` | `str` | string is dotted integer format"

**What pyv showed:**

~~~~text
t66_RelativeOid(0, 'new') raised ValueError: First arc must be one of 0, 1 or 2, not 8571
~~~~

<details><summary>Script</summary>

~~~~python
"""asn1crypto: RelativeOid is encoded as an ordinary OID"""
import sys
from asn1crypto.core import RelativeOid

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

expected = "0d04c27b0302"
actual = attempt(lambda: RelativeOid("8571.3.2").dump().hex())
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

### `Set.dump()` raises TypeError when an OPTIONAL field is left out

asn1crypto 1.5.1. From a general rule.

**What should happen:** docs/universal\_types.md: "`{'optional': True}` set the field to be optional" (written about Sequence)

**What pyv showed:**

~~~~text
t96_St(0, 'new') raised TypeError: '<' not supported between instances of 'NoneType' and 'int'
~~~~

<details><summary>Script</summary>

~~~~python
"""asn1crypto: Set.dump raises TypeError when an optional field is left out"""
import sys
from asn1crypto import core

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

class S(core.Set):
    _fields = [("a", core.Integer), ("b", core.Boolean, {"optional": True})]
expected = "3103020101"
actual = attempt(lambda: S({"a": 1}).dump().hex())
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

### A change inside a Choice, Any or parsed OctetString field of a loaded value is not written by `dump()`

asn1crypto 1.5.1. Suspected first.

**What should happen:** \_is\_mutated docstring: "if the sequence or any children (recursively) have been mutated"

**What pyv showed:**

~~~~text
change_choice(True, False, False, 'dump'): old bytes
~~~~

<details><summary>Script</summary>

~~~~python
"""asn1crypto: a change inside a Choice field of a loaded value isn't written by dump()"""
import sys
from asn1crypto import core

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

class Inner(core.Sequence):
    _fields = [("n", core.Integer)]
class Ch(core.Choice):
    _alternatives = [("s", Inner), ("i", core.Integer)]
class Outer(core.Sequence):
    _fields = [("c", Ch)]
class Plain(core.Sequence):
    _fields = [("c", Inner)]
def run(cls, get):
    x = cls.load(bytes.fromhex("30053003020101"))
    get(x)["n"] = 9
    return x.dump().hex()
expected = run(Plain, lambda x: x["c"])
actual = run(Outer, lambda x: x["c"].chosen)
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

<a id="lib-asyncssh"></a>

## asyncssh

### A cancelled readexactly() or read() loses the data it had taken already

asyncssh 2.24.2. Suspected first.

**What should happen:** General rule: a read that was given up takes nothing; asyncio.StreamReader, whose methods SSHReader copies, keeps the data. The docs of SSHReader say nothing about it.

**What pyv showed:**

~~~~text
Violation: cancelled('exactly', 0, 4) resumes [task 1] raised AssertionError: (b'', b'd\r\nef') (after 16 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"readexactly(8) gives up after half of the data came; the next read must still give that half (as asyncio.StreamReader does)."
import asyncio, asyncssh, warnings
async def proc(p):
    p.stdout.write("1234"); await asyncio.sleep(0.6); p.stdout.write("5678"); p.exit(0)
class Srv(asyncssh.SSHServer):
    def begin_auth(self, user): return False
async def main():
    s = await asyncssh.listen("127.0.0.1", 0, server_factory=Srv, server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")], process_factory=proc, config=None)
    async with asyncssh.connect("127.0.0.1", s.get_port(), known_hosts=None, config=None, client_keys=None, username="u", agent_path=None) as c:
        p = await c.create_process("x")
        try: await asyncio.wait_for(p.stdout.readexactly(8), 0.3)
        except asyncio.TimeoutError: pass
        r = await p.stdout.read()
    s.close(); return r
expected = "12345678"
actual = asyncio.run(main())

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

<a id="lib-blessed"></a>

## blessed

### strip\_seqs(), strip(), lstrip() and rstrip() delete newlines inside the text

blessed 1.53.0. From a general rule.

**What should happen:** docstring: the string "stripped of only its terminal sequences" (https://blessed.readthedocs.io)

**What pyv showed:**

~~~~text
plain_text_untouched('a', '\n', 'b', 'xterm-256color') AssertionError ('a\nb', 'ab')
~~~~

<details><summary>Script</summary>

~~~~python
"""blessed: strip_seqs, strip, lstrip and rstrip delete the line breaks of a text."""
import io
import sys
import blessed

term = blessed.Terminal(kind="xterm-256color", force_styling=True, stream=io.StringIO())
bad = False
for text in ("a\nb", term.red("one") + "\ntwo"):
    want = text.replace(term.red, "").replace(term.normal, "")
    got = term.strip_seqs(text)
    print(repr(text), "expected", repr(want), "actual", repr(got))
    bad |= got != want
sys.exit(bad)
~~~~

</details>

<a id="lib-bottle"></a>

## bottle

### A route also matches the path with a newline at the end (/x/7%0A)

bottle 0.13.5. Suspected first.

**What should happen:** ":int matches (signed) digits only" (https://bottlepy.org/docs/dev/routing.html)

**What pyv showed:**

~~~~text
Violation: newline('/x/<n:int>', '7\n') raised AssertionError: /x/7
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
from bottle import Bottle, HTTPError
app = Bottle()
app.route("/x/<n:int>", callback=lambda n: n)
app.route("/y/<n:re:[a-z]+>", callback=lambda n: n)
for path in ["/x/7\n", "/y/ab\n"]:
    try: got = app.match({"PATH_INFO": path, "REQUEST_METHOD": "GET"})[1]
    except HTTPError as e: got = e.status_code
    check(repr(path), 404, got)
sys.exit(bad)
~~~~

</details>

### app.config |= {...} goes past filters and hooks

bottle 0.13.5. From a general rule.

**What should happen:** "any new value stored to that key is first passed through the filter"; "All the common dict methods work as expected" (https://bottlepy.org/docs/dev/configuration.html)

**What pyv showed:**

~~~~text
Violation: ior('a', 'no') raised AssertionError: (None, 'Refused') (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
from bottle import Bottle
app = Bottle()
seen = []
app.config.meta_set("some.int", "filter", int)
app.add_hook("config", lambda *a: seen.append(a[-2]))
app.config["some.int"] = "1"
app.config.update({"some.int": "2"})
check("after update() (value, hook calls)", (2, 2), (app.config["some.int"], len(seen)))
c = app.config
c |= {"some.int": "3"}
check("after |= (value, hook calls)", (3, 3), (app.config["some.int"], len(seen)))
sys.exit(bad)
~~~~

</details>

### delete\_cookie, then set\_cookie: the new cookie is sent as expired

bottle 0.13.5. From a general rule.

**What should happen:** set\_cookie: "Create a new cookie or replace an old one" (api.html)

**What pyv showed:**

~~~~text
Violation: first is violated (after 2 steps)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
from bottle import Response
get = lambda r: [v for k, v in r.headerlist if k == "Set-Cookie"]
r = Response(); r.delete_cookie("sid"); r.set_cookie("sid", "new")
fresh = Response(); fresh.set_cookie("sid", "new")
check("Set-Cookie after delete_cookie, set_cookie", get(fresh), get(r))
sys.exit(bad)
~~~~

</details>

### request[key] = value leaves properties worked out from it old

bottle 0.13.5. From a general rule.

**What should happen:** \_\_setitem\_\_: "Change an environ value and clear all caches that depend on it." (api.html)

**What pyv showed:**

~~~~text
Violation: changed('QUERY_STRING', 'a=1', '', True) raised AssertionError: ({}, {}, {}, 'http://127.0.0.1/?a=1') (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
import io
from bottle import Request
r = Request({"HTTP_HOST": "a.example", "PATH_INFO": "/", "QUERY_STRING": "p=1", "CONTENT_TYPE": "text/plain", "CONTENT_LENGTH": "3", "wsgi.input": io.BytesIO(b"[1]")})
r.url, r.json, r.query
r["HTTP_HOST"] = "b.example"; r["QUERY_STRING"] = "p=2"
check("query", "2", r.query["p"])
check("url", "http://b.example/?p=2", r.url)
r["CONTENT_TYPE"] = "application/json"
check("json", [1], r.json)
sys.exit(bad)
~~~~

</details>

### static\_file ignores If-Range: a part of the new file for a client that has the old one

bottle 0.13.5. Suspected first.

**What should happen:** RFC 9110 13.1.5: "MUST ignore the Range header field if the If-Range condition evaluates to false" (https://www.rfc-editor.org/rfc/rfc9110#section-13.1.5)

**What pyv showed:**

~~~~text
Violation: conditional(None, None, 'bytes=2-4', 'other') raised AssertionError: ('206 Partial Content', 200) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
import io, os, tempfile
import bottle
def get(root, **env):
    app = bottle.Bottle(); app.route("/", callback=lambda: bottle.static_file("f.txt", root))
    out = []
    it = app({"PATH_INFO": "/", "REQUEST_METHOD": "GET", "wsgi.input": io.BytesIO(), "wsgi.errors": io.StringIO(), **env}, lambda s, h, e=None: out.extend([s, {k.lower(): v for k, v in h}]))
    body = b"".join(it)
    if hasattr(it, "close"): it.close()
    return out[0], out[1], body
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "f.txt"); open(p, "w").write("AAAAAAAA"); os.utime(p, (1e9, 1e9))
    s, h, b = get(d, HTTP_RANGE="bytes=0-3")
    open(p, "w").write("BBBBBBBB"); os.utime(p, (2e9, 2e9))
    s2, _, b2 = get(d, HTTP_RANGE="bytes=4-", HTTP_IF_RANGE=h["last-modified"])
    check("download resumed after the file changed", ("200 OK", b"BBBBBBBB"), (s2, b2))
sys.exit(bad)
~~~~

</details>

### The :float filter builds 1e-07, which its own pattern refuses (404)

bottle 0.13.5. From a general rule.

**What should happen:** "Build an URL by filling the wildcards in a rule" (Router.build); ":float similar to :int but for decimal numbers" (https://bottlepy.org/docs/dev/routing.html)

**What pyv showed:**

~~~~text
Violation: build_number('float', 0, 1e-07) raised AssertionError: ('/x/1e-07/z', '404 Not Found', 1e-07) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
from bottle import Bottle, HTTPError
app = Bottle()
app.route("/x/<n:float>", name="r", callback=lambda n: n)
for want in [1e-07, 1e+22]:
    url = app.get_url("r", n=want)
    try: got = app.match({"PATH_INFO": url, "REQUEST_METHOD": "GET"})[1]["n"]
    except HTTPError as e: got = e.status_line
    check(f"n after following {url}", want, got)
sys.exit(bad)
~~~~

</details>

### The documented config hook is called with three arguments: TypeError

bottle 0.13.5. From a general rule.

**What should happen:** the example on\_config\_change(key, value) (https://bottlepy.org/docs/dev/configuration.html)

**What pyv showed:**

~~~~text
Violation: documented('debug', 1) raised TypeError: documented.<locals>.on_config_change() takes 2 positional arguments but 3 were given (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
from bottle import Bottle
app = Bottle(); seen = []
@app.hook("config")
def on_config_change(key, value): seen.append((key, value))     # as in the documentation
try: app.config["debug"] = True
except TypeError as e: seen = repr(e)
check("hook calls", [("debug", True)], seen)
sys.exit(bad)
~~~~

</details>

<a id="lib-cachier"></a>

## cachier

### Memory backend ignores wait\_for\_calc\_timeout

cachier 4.2.0. Suspected first.

**What should happen:** docstring: "The maximum time to wait for an ongoing calculation. ... will wait a maximum of seconds specified in this parameter" (https://github.com/python-cachier/cachier/blob/master/src/cachier/core.py)

**What pyv showed:**

~~~~text
Deadlock: waits(1) [threads 0 1 0]: nothing can run: the call waits for a lock; thread 1 waits for a lock
~~~~

<details><summary>Script</summary>

~~~~python
"""cachier memory backend ignores wait_for_calc_timeout."""
import os, sys, threading, time
from cachier import cachier
runs = []
@cachier(backend="memory", wait_for_calc_timeout=1)
def f(x):
    runs.append(x)
    if len(runs) == 1: time.sleep(6)
    return x + 1
a = threading.Thread(target=f, args=(1,), daemon=True); a.start(); time.sleep(0.2)
t = time.time(); r = f(1); dt = time.time() - t
print("expected: 2 after about 1 s (timeout, then a calculation of its own)"); print(f"actual:   {r} after {dt:.1f} s"); sys.stdout.flush(); os._exit(dt > 3)
~~~~

</details>

### Memory backend: a calculation that ends just before the waiter starts waiting is never noticed (lost wakeup)

cachier 4.2.0. Suspected first.

**What should happen:** README "Thread-safety"

**What pyv showed:**

~~~~text
Deadlock: waiting('nothing', 0) [threads 0 1 0 2 1 0 2]: nothing can run
~~~~

<details><summary>Script</summary>

~~~~python
"""cachier memory backend: the calculation ends between the waiter's check and its wait.
FORCED: the condition's acquire() is held up in the waiting thread until the calculation is over. Then a count without force."""
import os, sys, threading, time
import cachier.cores.memory as mem
from cachier import cachier
real = threading.Condition
def attempt(forced):
    done = threading.Event(); out = []
    class Slow(real):
        def __init__(self): super().__init__(); inner = self.acquire; self.acquire = lambda *a: (threading.current_thread() is b and done.wait(5), inner(*a))[1]
    @cachier(backend="memory")
    def f(x): time.sleep(0.2 if forced else 0.0005); return x + 1
    def call():
        try: out.append(f(1))
        except Exception as e: out.append(repr(e))
    a = threading.Thread(target=call, daemon=True); b = threading.Thread(target=call, daemon=True)
    if forced:
        class T: Condition = Slow; Thread = threading.Thread
        old, mem.threading = mem.threading, T
    try:
        a.start(); time.sleep(0.05 if forced else 0.0002); b.start(); a.join(); done.set(); b.join(3 if forced else 1)
    finally:
        if forced: mem.threading = old
    return "hangs" if b.is_alive() else out
got = attempt(True); n = 3000; t = time.time(); bad = []
for i in range(n):
    r = attempt(False)
    if r != [2, 2]: bad.append(r)
    if time.time() - t > 9: break
print("expected: [2, 2]"); print("actual, forced:  ", got); print(f"unforced: {len(bad)} of {i + 1} attempts wrong", bad[:2]); sys.stdout.flush()
os._exit(got != [2, 2])
~~~~

</details>

### Memory backend: a call waiting for a calculation that raises gets AttributeError: 'NoneType' object has no attribute 'release'

cachier 4.2.0. Suspected first.

**What should happen:** README feature list "Thread-safety" (https://github.com/python-cachier/cachier#features)

**What pyv showed:**

~~~~text
Violation: two('raises') [threads 0 1 2 1 0 2 0] raised AttributeError: 'NoneType' object has no attribute 'release'
~~~~

<details><summary>Script</summary>

~~~~python
"""cachier memory backend: the call that waits for a calculation that raises gets AttributeError from cachier's own code."""
import sys, threading, time
from cachier import cachier
runs = []
@cachier(backend="memory")
def flaky(x):
    runs.append(x); first = len(runs) == 1
    time.sleep(0.3)
    if first: raise ValueError("no network")
    return x + 1
out = []
def call():
    try: out.append(flaky(1))
    except Exception as e: out.append(repr(e))
a = threading.Thread(target=call); a.start(); time.sleep(0.1)
b = threading.Thread(target=call); b.start(); a.join(); b.join(5)
print("expected: ValueError for the first; 2 or ValueError for the second"); print("actual:  ", out)
sys.exit(any("AttributeError" in str(o) or o is None for o in out))
~~~~

</details>

### Memory backend: clear\_cache() or an overwriting call while a call waits leaves that call hanging forever

cachier 4.2.0. Suspected first.

**What should happen:** README "Thread-safety"; "To reset the cache of the wrapped function simply call this method: foo.clear\_cache()" (README, "Use", https://github.com/python-cachier/cachier#use)

**What pyv showed:**

~~~~text
Deadlock: waiting('clear') [threads 0 1 0 2 0 1 0]: nothing can run: the call waits for thread 2 to finish; thread 2 waits for a lock
~~~~

<details><summary>Script</summary>

~~~~python
"""cachier memory backend: clear_cache() (or an overwriting call) while another call waits: that call never returns."""
import sys, threading, time
from cachier import cachier
def attempt(disturb):
    @cachier(backend="memory")
    def slow(x):
        time.sleep(0.5); return x + 1
    out = []
    a = threading.Thread(target=slow, args=(1,), daemon=True); a.start(); time.sleep(0.1)
    b = threading.Thread(target=lambda: out.append(slow(1)), daemon=True); b.start(); time.sleep(0.1)
    disturb(slow); a.join(); b.join(4)
    return "hangs" if b.is_alive() else out
got = {n: attempt(d) for n, d in dict(nothing=lambda f: None, clear_cache=lambda f: f.clear_cache(), overwrite=lambda f: f(1, cachier__overwrite_cache=True)).items()}
print("expected: [2] each time"); print("actual:  ", got); sys.stdout.flush()
import os; os._exit(any(v != [2] for v in got.values()))
~~~~

</details>

### With allow\_none=True, a call made while the same call is being computed returns None

cachier 4.2.0. Suspected first. [Reported](https://github.com/python-cachier/cachier/pull/412).

**What should happen:** README "Thread-safety", and "Cache None values ... by passing allow\_none=True" (https://github.com/python-cachier/cachier#cache-none-values)

**What pyv showed:**

~~~~text
Violation: two(True) [threads 0 1 2 1 0] raised AssertionError: [None, 2]
~~~~

<details><summary>Script</summary>

~~~~python
"""cachier allow_none=True: a second call made while the first is still computing returns None."""
import asyncio, sys
from cachier import cachier

@cachier(backend="memory", allow_none=True)
async def double(x):
    await asyncio.sleep(0.1)
    return 2 * x

async def main():
    return await asyncio.gather(double(21), double(21))

got = asyncio.run(main())
import threading, time
@cachier(backend="memory", allow_none=True)
def slow(x):
    time.sleep(0.3)
    return 2 * x
out = []
a = threading.Thread(target=slow, args=(21,)); a.start(); time.sleep(0.1)
out.append(slow(21)); a.join()
print("expected: [42, 42] and [42]"); print("actual:  ", got, "and", out)
sys.exit(got != [42, 42] or out != [42])
~~~~

</details>

### With separate\_files=True, foo.clear\_cache() deletes the cache of foo\_bar

cachier 4.2.0. Suspected first.

**What should happen:** README "To reset the cache of the wrapped function simply call this method: foo.clear\_cache()" (README, "Use", https://github.com/python-cachier/cachier#use)

**What pyv showed:**

~~~~text
Violation: clear_one('foo', 'foo_bar', True, False) raised AssertionError: {'foo': 2, 'foo_bar': 2}
~~~~

<details><summary>Script</summary>

~~~~python
"""cachier separate_files=True: foo.clear_cache() deletes the cache of foo_bar too."""
import sys, tempfile
from cachier import cachier
runs = []
with tempfile.TemporaryDirectory() as d:
    @cachier(cache_dir=d, separate_files=True)
    def load(x): return x
    @cachier(cache_dir=d)
    def load_all(x): runs.append(x); return x
    load(1); load_all(1); load.clear_cache(); load_all(1)
print("expected: load_all runs once"); print("actual:   it ran", len(runs), "times"); sys.exit(len(runs) != 1)
~~~~

</details>

<a id="lib-cbor2"></a>

## cbor2

### After `fp.write` raised, the next `encode` writes the failed object again in front of its own

cbor2 6.3.0. From a general rule.

**What should happen:** one encode call writes one object (docs, CBOREncoder.encode: "Encode the given object using CBOR"); merged PR #348 says "on failure the buffered partial item is discarded ... so the stream only ever carries complete items"

**What pyv showed:**

~~~~text
look(...): ([('int', True), ('int', False)], 'int', 'ok', '0101', 'ok', '01')
~~~~

<details><summary>Script</summary>

~~~~python
"""cbor2: after fp.write raised, the failed object is written again in front of the next one"""
import sys
import io, cbor2

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

class Disk(io.BytesIO):
    full = True
    def write(self, b):
        if self.full: raise OSError(28, "No space left on device")
        return super().write(b)
disk = Disk()
encoder = cbor2.CBOREncoder(disk)
print("first encode:", attempt(encoder.encode, 1))
disk.full = False
encoder.encode(2)
expected = b"\x02"
actual = disk.getvalue()
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

<a id="lib-cheroot"></a>

## cheroot

### 100 Continue sent to an HTTP/1.0 client

cheroot 11.1.2. Suspected first.

**What should happen:** RFC 9110 10.1.1: "A server that receives a 100-continue expectation in an HTTP/1.0 request MUST ignore that expectation."

**What pyv showed:**

~~~~text
Violation: expect('1.0', '100-continue') raised AssertionError: b'HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK\r\nContent-Length: 3\r\nDate: Tue, 14 Nov 2023 22:13:20 GMT\r\nServer: h\r\n\r\nabc' (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
import socket, threading
from cheroot import wsgi
timed_out = []
def talk(app, data, wait=5):
    "sends data to a real server on 127.0.0.1 and returns all it answers"
    s = wsgi.Server(("127.0.0.1", 0), app, numthreads=2); s.error_log = lambda *a, **k: None
    s.prepare(); threading.Thread(target=s.serve, daemon=True).start()
    c = socket.create_connection(("127.0.0.1", s.bind_addr[1])); c.settimeout(wait); c.sendall(data)
    out = b""; timed_out.append(False)
    try:
        while part := c.recv(9999): out += part
    except TimeoutError: timed_out[-1] = True
    c.close(); s.stop()
    return out
def app(env, sr): sr("200 OK", [("Content-Length", "0")]); return []
raw = talk(app, b"POST / HTTP/1.0\r\nExpect: 100-continue\r\nContent-Length: 1\r\n\r\na")
check("first line for an HTTP/1.0 client", b"200 OK", raw.split(b"\r\n")[0][9:])
sys.exit(bad)
~~~~

</details>

### Connection: Close and "close, TE" are ignored

cheroot 11.1.2. Suspected first.

**What should happen:** RFC 9110 7.6.1: connection options are case-insensitive, a list

**What pyv showed:**

~~~~text
Violation: conn_close('Close') raised AssertionError: ('Close', 2) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
import socket, threading
from cheroot import wsgi
timed_out = []
def talk(app, data, wait=5):
    "sends data to a real server on 127.0.0.1 and returns all it answers"
    s = wsgi.Server(("127.0.0.1", 0), app, numthreads=2); s.error_log = lambda *a, **k: None
    s.prepare(); threading.Thread(target=s.serve, daemon=True).start()
    c = socket.create_connection(("127.0.0.1", s.bind_addr[1])); c.settimeout(wait); c.sendall(data)
    out = b""; timed_out.append(False)
    try:
        while part := c.recv(9999): out += part
    except TimeoutError: timed_out[-1] = True
    c.close(); s.stop()
    return out
def app(env, sr): sr("200 OK", [("Content-Length", "0")]); return []
for v in (b"close", b"Close", b"close, TE"):
    raw = talk(app, b"GET / HTTP/1.1\r\nHost: h\r\nTE: trailers\r\nConnection: " + v + b"\r\n\r\n", wait=2)
    check(f"Connection: {v.decode()}: server closes and says so", True, b"Connection: close" in raw and not timed_out[-1])
sys.exit(bad)
~~~~

</details>

### DropUnderscoreHeaderReader raises TypeError on each header

cheroot 11.1.2. Suspected first.

**What should happen:** its docstring: "Custom HeaderReader to exclude any headers with underscores in them."

**What pyv showed:**

~~~~text
Violation: underscore('X-A') raised TypeError: a bytes-like object is required, not 'str' (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
import io
from cheroot.server import DropUnderscoreHeaderReader
try: got = DropUnderscoreHeaderReader()(io.BytesIO(b"X-A: 1\r\nX_B: 2\r\n\r\n"))
except TypeError as e: got = repr(e)
check("headers", {b"X-A": b"1"}, got)
sys.exit(bad)
~~~~

</details>

### GET //a refused with 400 "Absolute URI not allowed"

cheroot 11.1.2. From a general rule.

**What should happen:** RFC 9112 3.2.1 origin-form = absolute-path, RFC 3986 allows empty segments

**What pyv showed:**

~~~~text
Violation: path('/', 'a', '', False) raised AssertionError: (b'HTTP/1.1 400 Bad Request\r\nContent-Length: 50\r\nContent-Type: text/plain\r\n\r\nAbsolute URI not allowed if server is not a proxy.', []) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
import socket, threading
from cheroot import wsgi
timed_out = []
def talk(app, data, wait=5):
    "sends data to a real server on 127.0.0.1 and returns all it answers"
    s = wsgi.Server(("127.0.0.1", 0), app, numthreads=2); s.error_log = lambda *a, **k: None
    s.prepare(); threading.Thread(target=s.serve, daemon=True).start()
    c = socket.create_connection(("127.0.0.1", s.bind_addr[1])); c.settimeout(wait); c.sendall(data)
    out = b""; timed_out.append(False)
    try:
        while part := c.recv(9999): out += part
    except TimeoutError: timed_out[-1] = True
    c.close(); s.stop()
    return out
got = []
def app(env, sr):
    got.append(env["PATH_INFO"]); sr("200 OK", [("Content-Length", "0")]); return []
raw = talk(app, b"GET //a HTTP/1.1\r\nHost: h\r\nConnection: close\r\n\r\n")
check("GET //a", (["//a"], b"200 OK"), (got, raw.split(b"\r\n")[0][9:]))
sys.exit(bad)
~~~~

</details>

### ThreadPool.stop with a negative timeout: AttributeError, workers stay

cheroot 11.1.2. Suspected first.

**What should happen:** comment in stop(): "for compatability, negative timeouts are treated like None"

**What pyv showed:**

~~~~text
Violation: stop_timeout(-1) [threads 1 0] raised AttributeError: module 'warnings' has no attribute 'warning' (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
from cheroot import wsgi
s = wsgi.Server(("127.0.0.1", 0), None, numthreads=1, shutdown_timeout=-1)
s.prepare()
try: s.stop(); got = "stopped"
except Exception as e: got = repr(e)
check("stop() with shutdown_timeout=-1", "stopped", got)
import os; sys.stdout.flush(); os._exit(bad)   # the workers were never told to end: the script would wait for them
sys.exit(bad)
~~~~

</details>

<a id="lib-cloudpickle"></a>

## cloudpickle

### A class with a private name in \_\_slots\_\_ can't be loaded

cloudpickle 3.1.3. From a general rule.

**What should happen:** README: "functions and classes defined interactively in the \_\_main\_\_ module"

**What pyv showed:**

~~~~text
slots2: AttributeError on load
~~~~

<details><summary>Script</summary>

~~~~python
"""cloudpickle: a class with a private name in __slots__ can't be loaded"""
import os, subprocess, sys, tempfile
def loaded_elsewhere(data, probe):
    """Loads the pickle in a new interpreter and evaluates the probe there."""
    with tempfile.NamedTemporaryFile(delete=False) as f: f.write(data)
    code = f"import LIB\nob = LIB.load(open({f.name!r}, 'rb'))\nprint(({probe}))"
    p = subprocess.run([sys.executable, "-c", code.replace("LIB", LIB)], capture_output=True, text=True); os.unlink(f.name)
    return p.stdout.strip() or p.stderr.strip().splitlines()[-1]
import cloudpickle as lib; LIB = "cloudpickle"
class A:
    __slots__ = ("__x",)
    def __init__(self): self.__x = 1
    def get(self): return self.__x
make = A
probe = "ob.get()"
want = str(eval(probe, {"ob": make()})); got = loaded_elsewhere(lib.dumps(make()), probe)
print("probe:   ", probe); print("expected:", want); print("actual:  ", got); sys.exit(got != want)
~~~~

</details>

### A nested class loses its \_\_qualname\_\_

cloudpickle 3.1.3. From a general rule.

**What should happen:** general rule only (a class loaded by value describes itself as before); functions and enums do keep theirs

**What pyv showed:**

~~~~text
nested: (2, 'I') instead of (2, 'O.I')
~~~~

<details><summary>Script</summary>

~~~~python
"""cloudpickle: __qualname__ of a nested class is lost"""
import os, subprocess, sys, tempfile
def loaded_elsewhere(data, probe):
    """Loads the pickle in a new interpreter and evaluates the probe there."""
    with tempfile.NamedTemporaryFile(delete=False) as f: f.write(data)
    code = f"import LIB\nob = LIB.load(open({f.name!r}, 'rb'))\nprint(({probe}))"
    p = subprocess.run([sys.executable, "-c", code.replace("LIB", LIB)], capture_output=True, text=True); os.unlink(f.name)
    return p.stdout.strip() or p.stderr.strip().splitlines()[-1]
import cloudpickle as lib; LIB = "cloudpickle"
class O:
    class I: pass
make = lambda: O
probe = "ob.I.__qualname__, repr(ob.I)"
want = str(eval(probe, {"ob": make()})); got = loaded_elsewhere(lib.dumps(make()), probe)
print("probe:   ", probe); print("expected:", want); print("actual:  ", got); sys.exit(got != want)
~~~~

</details>

### Functions that share a nonlocal variable no longer share it after loading

cloudpickle 3.1.3. From a general rule.

**What should happen:** README: "makes it possible to serialize Python constructs not supported by the default pickle module"; the README names no limit for closures. Shared globals are tested, shared cells are not

**What pyv showed:**

~~~~text
cells: (1, 2, 0) instead of (1, 2, 2)
~~~~

<details><summary>Script</summary>

~~~~python
"""cloudpickle: two functions that share a nonlocal variable no longer share it"""
import os, subprocess, sys, tempfile
def loaded_elsewhere(data, probe):
    """Loads the pickle in a new interpreter and evaluates the probe there."""
    with tempfile.NamedTemporaryFile(delete=False) as f: f.write(data)
    code = f"import LIB\nob = LIB.load(open({f.name!r}, 'rb'))\nprint(({probe}))"
    p = subprocess.run([sys.executable, "-c", code.replace("LIB", LIB)], capture_output=True, text=True); os.unlink(f.name)
    return p.stdout.strip() or p.stderr.strip().splitlines()[-1]
import cloudpickle as lib; LIB = "cloudpickle"
def make():
    n = 0
    def inc():
        nonlocal n; n += 1; return n
    def get(): return n
    return inc, get
probe = "(ob[0](), ob[0](), ob[1]())"
want = str(eval(probe, {"ob": make()})); got = loaded_elsewhere(lib.dumps(make()), probe)
print("probe:   ", probe); print("expected:", want); print("actual:  ", got); sys.exit(got != want)
~~~~

</details>

<a id="lib-concurrent-log-handler"></a>

## concurrent-log-handler

### ConcurrentTimedRotatingFileHandler with maxBytes and backupCount deletes the newest backups at once and keeps old ones

concurrent-log-handler 0.9.31. Suspected first.

**What should happen:** the maintainer in #70, quoting the Python docs: "if more would be created when rollover occurs, the oldest one is deleted", "five backup files should be kept" (https://github.com/Preston-Landers/concurrent-log-handler/issues/70)

**What pyv showed:**

~~~~text
Violation: nothing_lost raised AssertionError: ('a gap', ['001...', '002...', '003...', '004...', '005...'], {'app.log': ['005...'], 'app.log.2027-01-15_08-16.1': ['002...'], 'app.log.2027-01-15_08-16.2': ['003...']}) (after 5 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"""ConcurrentTimedRotatingFileHandler with maxBytes and backupCount: once the first file of the period is deleted, each new backup is deleted at once."""
import logging, os, sys, tempfile
from concurrent_log_handler import ConcurrentTimedRotatingFileHandler
with tempfile.TemporaryDirectory() as d:
    h = ConcurrentTimedRotatingFileHandler(os.path.join(d, "app.log"), when="D", backupCount=2, maxBytes=20)
    log = logging.getLogger("x"); log.propagate = False; log.setLevel(20); log.addHandler(h)
    for i in range(1, 11): log.info("record %02d ..........", i)
    h.close()
    got = {f: open(os.path.join(d, f)).read().split()[1] for f in sorted(os.listdir(d)) if not f.endswith("lock")}
print("expected: records 08, 09 and 10 are kept (backupCount=2 and the current file)"); print("actual:  ", got); sys.exit(sorted(got.values()) != ["08", "09", "10"])
~~~~

</details>

<a id="lib-dateparser"></a>

## dateparser

### 'February' with PREFER\_DATES\_FROM='future' jumps to the next leap year when today is the 29th to 31st

dateparser 1.5.1. From a general rule.

**What should happen:** "If date string is missing some part, this option ensures consistent results depending on the past or future preference": 'March' in June 2015 with future is March 2016 (https://dateparser.readthedocs.io/en/latest/settings.html#handling-incomplete-dates)

**What pyv showed:**

~~~~text
Violation: prefer('February', '2024-03-31 10:30', 'future', 'current') raised AssertionError: ('February', datetime.datetime(2024, 3, 31, 10, 30), 'future', datetime.datetime(2028, 2, 29, 0, 0))
~~~~

<details><summary>Script</summary>

~~~~python
import datetime as dt
import dateparser
base = dt.datetime(2024, 3, 31, 10, 30)
bad = False
for side, base, want in (("future", dt.datetime(2024, 3, 31, 10, 30), 2025), ("future", dt.datetime(2024, 3, 28, 10, 30), 2025)):
    got = dateparser.parse("February", languages=["en"], settings={"RELATIVE_BASE": base, "PREFER_DATES_FROM": side})
    print("today", base.date(), "| 'February', prefer", side, "| expected February", want, "| actual", got.date())
    bad |= got.year != want
print("BUG" if bad else "no bug")
raise SystemExit(1 if bad else 0)
~~~~

</details>

<a id="lib-distlib"></a>

## distlib

### Reading a description takes 8 leading spaces too many off its lines

distlib 0.4.5. From a general rule. [Reported](https://github.com/pypa/distlib/issues/364).

**What should happen:** "This class can read and write metadata files" (tutorial); distlib's own test for folding says "make sure the indentation is preserved".

**What pyv showed:**

~~~~text
Violation: again('2.1', 'Summary: a: b', '', 'x\n        eight\n        |bar\n') ... {'description': ('x\n        eight\n...', 'x\neight\n...')}
~~~~

<details><summary>Script</summary>

~~~~python
"""distlib Metadata: reading a METADATA file and writing it again takes 8 spaces off the lines of the description that have them."""
import pathlib, sys, tempfile
from distlib.metadata import Metadata
body = "Usage:\n\n    if x:\n        run()\n"
with tempfile.TemporaryDirectory() as t:
    a, b = pathlib.Path(t, "A"), pathlib.Path(t, "B"); a.write_text("Metadata-Version: 2.1\nName: demo\nVersion: 1.0\n\n" + body)
    m = Metadata(path=str(a)); print("read :", repr(m.todict()["description"])); m.write(path=str(b), legacy=True)
    got = Metadata(path=str(b)).todict()["description"]; print("again:", repr(got)); print("file :", repr(b.read_text()))
sys.exit(int(got.strip() != body.strip()))
~~~~

</details>

<a id="lib-doit"></a>

## doit

### `doit ignore x` wipes the saved values of x with the dbm (default) and sqlite3 databases, not with json

doit 0.37.0. Suspected first.

**What should happen:** the docs offer the backends as interchangeable ways to store the same data; ignore is documented only as skipping the task (https://pydoit.org/cmd-other.html#ignore)

**What pyv showed:**

~~~~text
same_with_each_backend('ignore res', 'ignore res', 'run -s onres'): dbm runs onres again, json doesn't
~~~~

<details><summary>Script</summary>

~~~~python
"""doit 0.37.0: 'doit ignore x' deletes what the dbm (default) and sqlite3 databases stored about x; json keeps it."""
import contextlib, io, os, sys, tempfile
from doit.cmd_base import ModuleTaskLoader
from doit.doit_cmd import DoitMain


def history(backend):
    ran = []
    def version(): ran.append("version"); return {"v": "1.0"}
    def show(v): ran.append(f"show {v}")
    ns = {"DOIT_CONFIG": {"backend": backend, "dep_file": "db", "verbosity": 0},
          "task_version": lambda: {"actions": [version]},
          "task_show": lambda: {"actions": [show], "getargs": {"v": ("version", "v")}, "uptodate": [False]}}
    old = os.getcwd()
    with tempfile.TemporaryDirectory() as d:
        os.chdir(d)
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                DoitMain(ModuleTaskLoader(ns)).run(["run", "version"])
                DoitMain(ModuleTaskLoader(ns)).run(["ignore", "version"])
                os.chdir(d)
                import doit.dependency as dep
                cls = {"json": dep.JsonDB, "dbm": dep.DbmDB, "sqlite3": dep.SqliteDB}[backend]
                db = dep.Dependency(cls, "db"); values = db.get_values("version"); db.close()
        finally:
            os.chdir(old)
    return values


bad = False
for b in ("json", "dbm", "sqlite3"):
    got = history(b); bad |= got != {"v": "1.0"}
    print(f"{b:8} saved values of the ignored task: expected {{'v': '1.0'}}, actual {got}")
sys.exit(bad)
~~~~

</details>

<a id="lib-falcon"></a>

## falcon

### set\_cookie(max\_age=0) drops Max-Age without a word

falcon 4.4.0. Suspected first.

**What should happen:** max\_age: "Defines the lifetime of the cookie in seconds"; RFC 6265 5.2.2: zero or less expires at once

**What pyv showed:**

~~~~text
Violation: max_age(0) raised AssertionError: ['a=1; HttpOnly; Secure'] (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
import falcon
r = falcon.Response(); r.set_cookie("sid", "", max_age=0)
got = [v for k, v in r._wsgi_headers() if k.lower() == "set-cookie"][0]
check("Max-Age=0 is sent: " + got, True, "Max-Age=0" in got)
sys.exit(bad)
~~~~

</details>

### unset\_cookie, then set\_cookie: the new cookie is sent as expired; a second set\_cookie keeps old Secure/HttpOnly

falcon 4.4.0. From a general rule.

**What should happen:** set\_cookie: "Set a response cookie" with these attributes, unset\_cookie clears it (https://falcon.readthedocs.io/en/stable/api/cookies.html)

**What pyv showed:**

~~~~text
Violation: last_wins raised AssertionError: ([('set-cookie', 'a=3; HttpOnly; SameSite=Lax; Secure')], [('set-cookie', 'a=3; SameSite=Lax')]) (after 2 steps)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
import falcon
get = lambda r: [v for k, v in r._wsgi_headers() if k.lower() == "set-cookie"]
r = falcon.Response(); r.unset_cookie("sid"); r.set_cookie("sid", "new")
fresh = falcon.Response(); fresh.set_cookie("sid", "new")
check("Set-Cookie after unset_cookie, set_cookie", get(fresh), get(r))
r = falcon.Response(); r.set_cookie("a", "1"); r.set_cookie("a", "2", secure=False, http_only=False)
check("Set-Cookie after a second set_cookie(secure=False, http_only=False)", ["a=2"], get(r))
sys.exit(bad)
~~~~

</details>

<a id="lib-fire"></a>

## fire

### A plain word is changed by Unicode normalisation on its way to the function

fire 0.7.1. Suspected first.

**What should happen:** "bare-words are automatically replaced with strings" (https://github.com/google/python-fire/blob/master/docs/guide.md#argument-parsing)

**What pyv showed:**

~~~~text
word_arrives_as_typed('e\u0301', 'pos') AssertionError
~~~~

<details><summary>Script</summary>

~~~~python
"""fire 0.7.1: a plain word is changed on its way to the function (NFKC), when it could be a Python name."""
import sys, fire
bad = False
for word in ("e\u0301", "\ufb01le", "\u212b", "x\u00b2", "\uff21"):
    got = fire.Fire(lambda s: s, command=[word], serialize=lambda r: "")
    bad |= got != word
    print("expected", ascii(word), "actual", ascii(got))
sys.exit(bad)
~~~~

</details>

<a id="lib-freezegun"></a>

## freezegun

### time.clock exists again after a freeze, and is None

freezegun 1.5.5. From a general rule. [Reported](https://github.com/spulec/freezegun/pull/632).

**What should happen:** Promise, Python docs, What's New in 3.8: "The function time.clock() has been removed"; the freezegun README: after freeze\_time ends the real time functions are back. stop() ends with time.clock = real\_clock, and real\_clock is None on every Python since 3.8.

**What pyv showed:**

~~~~text
Violation: freeze_and_stop() raised AssertionError: frozenset({'clock'}) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""freezegun 1.5.5: after a freeze the time module has a clock again, and it is None

Promise, Python docs, What's New in 3.8: "The function time.clock() has been removed"; the
freezegun README: after freeze_time ends the real time functions are back. stop() ends with
time.clock = real_clock, and real_clock is None on every Python since 3.8.
Exit 1 when the bug is present, 0 when not.
"""
import sys
import time

from freezegun import freeze_time

before = hasattr(time, "clock")
with freeze_time("2020-01-01"):
    pass
after = hasattr(time, "clock")
print("hasattr(time, 'clock') before:", before)
print("hasattr(time, 'clock') after:  expected", before, "actual", after)
if after:
    timer = time.clock if hasattr(time, "clock") else time.perf_counter  # as many packages choose
    print("a timer chosen that way:", timer)
sys.exit(before != after)
~~~~

</details>

<a id="lib-injector"></a>

## injector

### `threadlocal` mixes up classes with the same repr

injector 0.24.0. Suspected first. [Reported](https://github.com/python-injector/injector/pull/336).

**What should happen:** `Injector.get`: ":returns: An implementation of interface".

**What pyv showed:**

~~~~text
Violation: get_wheel('Large') raised AssertionError: asked for size 2, got 1 (after 2 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"""Plain Python, unmodified injector: threadlocal mixes up two classes whose repr() is the same."""
from injector import Injector, singleton, threadlocal


def make(scope, size):
    @scope
    class Wheel:
        def __init__(self): self.size = size
    return Wheel


for scope in (singleton, threadlocal):
    small, large = make(scope, 1), make(scope, 2)
    injector = Injector()
    injector.get(small)
    got = injector.get(large)
    print(scope, "asked for size 2, got size", got.size, "| right class:", isinstance(got, large))
~~~~

</details>

<a id="lib-invoke"></a>

## invoke

### `-fa=b` is refused: "No idea what '-fa' is!"

invoke 3.0.3. From a general rule.

**What should happen:** "both long and short style flags are supported, and equals signs are optional in both cases"; "`inv build -fpdf` is expanded into `-f pdf`" (https://docs.pyinvoke.org/en/stable/concepts/invoking-tasks.html)

**What pyv showed:**

~~~~text
spellings('a=b', '') AssertionError (['-fa=b'], 'error', ...)
~~~~

<details><summary>Script</summary>

~~~~python
"""invoke: -fkey=value is refused, though -fvalue, -f key=value and --form=key=value work."""
import sys
from invoke import Collection, task
from invoke.exceptions import ParseError
from invoke.parser import Parser, ParserContext


@task
def build(c, form="d"):
    pass


def parse(*argv):
    try:
        result = Parser(contexts=Collection(build).to_contexts(), initial=ParserContext()).parse_argv(["build", *argv])
        return result[-1].args["form"].value
    except ParseError as error:
        return f"ParseError: {error}"


bad = False
for argv in (["-fpdf"], ["-f", "a=b"], ["-f=a=b"], ["--form=a=b"], ["-fa=b"]):
    want, got = ("pdf" if argv == ["-fpdf"] else "a=b"), parse(*argv)
    print(argv, "expected", repr(want), "actual", repr(got))
    bad |= want != got
sys.exit(bad)
~~~~

</details>

### One refused assignment breaks every later use of the config

invoke 3.0.3. From a general rule.

**What should happen:** Config docstring: it implements the "entire dictionary protocol" (https://docs.pyinvoke.org/en/stable/api/config.html); a refused call should change nothing

**What pyv showed:**

~~~~text
clone_is_equal raised AmbiguousMergeError after write('set', '.a', '{q}') had been refused
~~~~

<details><summary>Script</summary>

~~~~python
"""invoke: an assignment that Config refuses breaks every later change, merge and clone."""
import sys
from invoke import Config
from invoke.config import AmbiguousMergeError

c = Config(defaults={"a": 1}, lazy=True); c.merge()
try:
    c["a"] = {"q": 3}
except AmbiguousMergeError as error:
    print("refused:", error)
print("a is still", c["a"])
bad = False
for name, call in {"c['b'] = 5": lambda: c.update({"b": 5}), "merge()": c.merge, "clone()": c.clone, "c['a'] = 2": lambda: c.update({"a": 2})}.items():
    try:
        call(); print(f"{name}: expected ok, actual ok")
    except AmbiguousMergeError as error:
        bad = True; print(f"{name}: expected ok, actual {type(error).__name__}: {error}")
sys.exit(bad)
~~~~

</details>

<a id="lib-jsonpickle"></a>

## jsonpickle

### `unpicklable=False`: different bytes made by an iterator are all written as the first one

jsonpickle 4.1.4. Suspected first.

**What should happen:** encode writes the value it's given

**What pyv showed:**

~~~~text
made_values('bytes', 'plain', 2, 'iter'): ([YjA=, YjA=], [YjA=, YjE=])
~~~~

<details><summary>Script</summary>

~~~~python
"""jsonpickle, unpicklable=False: values made by an iterator get the text of an earlier value (id reused)"""
import sys
import json, jsonpickle

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

rows = [b"row %d" % i for i in range(4)]
text = jsonpickle.encode(map(bytes, [bytearray(r) for r in rows]), unpicklable=False, keys=True)
expected = json.loads(jsonpickle.encode(rows, unpicklable=False, keys=True))
actual = json.loads(text)
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

### A cycle through a defaultdict can't be decoded

jsonpickle 4.1.4. From a general rule.

**What should happen:** README: "two-way conversion of complex Python objects"

**What pyv showed:**

~~~~text
red_dd_True(0) raised AttributeError: 'collections.defaultdict' object has no attribute 'k'
~~~~

<details><summary>Script</summary>

~~~~python
"""jsonpickle: a cycle through a defaultdict can't be decoded (AttributeError)"""
import sys
from collections import defaultdict
import jsonpickle

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

class Red:
    def __reduce__(self): return (Red, (), self.__dict__)
o = Red(); o.me = defaultdict(list, k=o)
def run():
    back = jsonpickle.decode(jsonpickle.encode(o, keys=True), keys=True, classes=[Red])
    return back.me["k"] is back
expected = True
actual = attempt(run)
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

### With `sort_keys=True`, encode reorders the attributes of the caller's object and replaces its `__dict__`

jsonpickle 4.1.4. Suspected first.

**What should happen:** encoding doesn't change its argument

**What pyv showed:**

~~~~text
argument_kept(True): {'a': 2, 'b': 1}
~~~~

<details><summary>Script</summary>

~~~~python
"""jsonpickle: with sort_keys, encode reorders the attributes of the object it was given and replaces its __dict__"""
import sys
import jsonpickle

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

jsonpickle.set_preferred_backend("json")
jsonpickle.set_encoder_options("json", sort_keys=True)
class C: pass
o = C(); o.b = 1; o.a = 2
d = vars(o)
jsonpickle.encode(o, keys=True)
expected = (["b", "a"], True)
actual = (list(vars(o)), vars(o) is d)
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

<a id="lib-kombu"></a>

## kombu

### A pool force-shrunk in use goes over its limit for good

kombu 5.7.0. Suspected first.

**What should happen:** `Connection.Pool`'s docs: the acquire past the limit raises ConnectionLimitExceeded; `acquire`: "LimitExceeded: if block is false and the limit has been exceeded."

**What pyv showed:**

~~~~text
Violation: never_hands_out_more_than_the_limit is violated (after 5 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"""kombu ConnectionPool: after set_limit/resize to 1, two connections are handed out at once, for good."""
import kombu
from kombu import Connection
for how in ("ignore_errors", "force"):
    pool = Connection("memory://").Pool(limit=2)
    a, b = pool.acquire(), pool.acquire()
    pool.resize(1, **{how: True})
    a.release(); b.release()
    for _ in range(3):
        a, b = pool.acquire(block=False), pool.acquire(block=False)
        print(how, "limit:", pool.limit, " out at once: 2, different:", a is not b)
        a.release(); b.release()
print("kombu", kombu.__version__)
~~~~

</details>

<a id="lib-limits"></a>

## limits

### Two threads can both get past a limit of 1

limits 5.8.0. Suspected first.

**What should happen:** With a limit of 1, only one of two calls gets through

**What pyv showed:**

~~~~text
Violation: never_over_the_limit is violated (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import threading

from limits import RateLimitItemPerMinute
from limits.storage import MemoryStorage
from limits.strategies import FixedWindowRateLimiter

a_has_counted, b_is_done = threading.Event(), threading.Event()


class PausingDict(dict):
    """Only widens the window: thread A waits just before it stores the expiry."""

    def __setitem__(self, key, value):
        if threading.current_thread().name == "A":
            a_has_counted.set()
            b_is_done.wait(5)
        super().__setitem__(key, value)


storage = MemoryStorage()
storage.expirations = PausingDict()
limiter = FixedWindowRateLimiter(storage)
one_per_minute = RateLimitItemPerMinute(1)
allowed = {}


def hit():
    name = threading.current_thread().name
    if name == "B":
        a_has_counted.wait(5)
    allowed[name] = limiter.hit(one_per_minute, "user")
    if name == "B":
        b_is_done.set()


threads = [threading.Thread(target=hit, name=name) for name in "AB"]
for t in threads:
    t.start()
for t in threads:
    t.join()
print("limit is 1 per minute; allowed:", allowed)
~~~~

</details>

<a id="lib-mode-streaming"></a>

## mode-streaming

### @stampede: when the call fails, everyone else who waits for it waits for ever

mode-streaming 0.7.1. From a general rule.

**What should happen:** "The rest of the coroutines will wait for the result, and return it once the first caller returns." (https://github.com/faust-streaming/mode/blob/master/mode/utils/futures.py)

**What pyv showed:**

~~~~text
Violation: stampede_cancel(0, 0, True) resumes [task 1] raised AssertionError: stuck (after 11 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"Two tasks wait for the same @stampede call and it fails: the second one waits for ever."
import asyncio
from mode.utils.futures import stampede
class C:
    @stampede
    async def connect(self): await asyncio.sleep(0.1); raise KeyError("no server")
async def main():
    c = C(); ts = [asyncio.create_task(c.connect()) for _ in range(2)]
    done, waiting = await asyncio.wait(ts, timeout=2)
    out = sorted("still waiting after 2 s" if t in waiting else repr(t.exception()) for t in ts)
    for t in waiting: t.cancel()
    return out
expected = ["KeyError('no server')"] * 2
actual = asyncio.run(main())

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

### A stop() that was cancelled or whose on\_stop() failed can't be repeated: children and tasks go on

mode-streaming 0.7.1. Suspected first.

**What should happen:** "Stop the service." (Service.stop docstring); general rule: an unfinished stop can be asked for again

**What pyv showed:**

~~~~text
Violation: stop_twice('raise', 'stop', 0) resumes [task 1] raised AssertionError: ('left running', 'kid stopped', False, 'tasks', 0, 1) (after 14 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"stop() is given up after a time limit; calling it again must stop the rest."
import asyncio
from mode import Service
class Kid(Service):
    pass
class Top(Service):
    slow = True
    def on_init_dependencies(self): self.kid = Kid(); return [self.kid]
    async def on_stop(self):
        if self.slow: await asyncio.sleep(0.5)
async def main():
    s = Top(); await s.start()
    try: await asyncio.wait_for(s.stop(), 0.1)
    except asyncio.TimeoutError: pass
    s.slow = False; await s.stop(); r = s.kid._stopped.is_set(); await s.kid.stop(); return r
expected = "child stopped: True"
actual = f"child stopped: {asyncio.run(main())}"

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

### After a restart, a child that had never started skips on\_first\_start and its own dependencies

mode-streaming 0.7.1. Suspected first.

**What should happen:** on\_first\_start: "Service started for the first time in this process."; on\_init\_dependencies gives the children to start

**What pyv showed:**

~~~~text
Violation: restart(False, True) resumes [task 1] raised AssertionError: ('k2', True, 'its dependency', False) (after 18 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"A service is stopped before its second child started, and then restarted: that child's first start must set up its dependencies."
import asyncio
from mode import Service
class Dep(Service): pass
class First(Service):
    slow = True
    async def on_start(self):
        if self.slow: await asyncio.sleep(0.3)
class Second(Service):
    def on_init_dependencies(self): self.dep = Dep(); return [self.dep]
    async def on_first_start(self): log.append("first start")
log = []
class Top(Service):
    def on_init_dependencies(self): self.a, self.b = First(), Second(); return [self.a, self.b]
async def main():
    s = Top(); t = asyncio.create_task(s.start()); await asyncio.sleep(0.1); a, b = s.a, s.b
    await s.stop(); await t; a.slow = False; early = b.started
    await s.restart(); b = s.b
    r = (early, b.started, log[:], hasattr(b, "dep") and b.dep.started); await s.stop(); return r
expected = (False, True, ["first start"], True)
actual = asyncio.run(main())

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

### After discard(), a crashed service is replaced at the wrong place: a healthy one is dropped from the list

mode-streaming 0.7.1. Suspected first.

**What should happen:** "if we have 10 services for example, and one of the crash, we want to know the position of the service we are restarting" (comment on \_index)

**What pyv showed:**

~~~~text
Violation: supervised(False, True, True, 0) resumes [task 1] raised AssertionError: (['s1', "s1'"], ["s1'", 's2']) (after 15 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"After discard() of the first service, a crashed one is replaced in its own place."
import asyncio, logging
from mode import OneForOneSupervisor, Service
logging.disable(logging.CRITICAL)
class S(Service):
    def __init__(self, n): self.n = n; super().__init__()
async def new(old, index): return S(old.n + "'")
async def main():
    a, b, c = S("a"), S("b"), S("c"); sup = OneForOneSupervisor(replacement=new); sup.add(a, b, c)
    await sup.start(); await asyncio.sleep(0.1); await a.stop(); sup.discard(a); await b.crash(KeyError("x")); await asyncio.sleep(1)
    r = [s.n for s in sup._services]; await sup.stop(); return r
expected = ["b'", "c"]
actual = asyncio.run(main())

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

### Services given to a supervisor's constructor are not really supervised: a crash does not wake it, and with replacement= it dies of KeyError

mode-streaming 0.7.1. Suspected first.

**What should happen:** SupervisorStrategy(\*services, replacement=...): the constructor takes the services it manages ("the services we manage")

**What pyv showed:**

~~~~text
Violation: supervised(True, True, False, 0) resumes [task 1] raised AssertionError: (['s0', 's1', 's2'], ["s0'", 's1', 's2']) (after 13 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"A supervisor with replacement=: services given to its constructor are replaced after a crash like those given to add()."
import asyncio, logging
from mode import OneForOneSupervisor, Service
logging.disable(logging.CRITICAL)
class S(Service): pass
async def main(how):
    new = S(); new.name = "new"
    async def make(old, index): return new
    s = S(); sup = OneForOneSupervisor(*([s] if how == "constructor" else []), replacement=make)
    if how == "add": sup.add(s)
    await sup.start(); await asyncio.sleep(0.1); await s.crash(KeyError("x")); await asyncio.sleep(6)
    r = "replaced" if sup._services == [new] else f"not replaced; the supervisor: {sup.crash_reason!r}"; await sup.stop(); return r
expected = {"add": "replaced", "constructor": "replaced"}
actual = {h: asyncio.run(main(h)) for h in expected}

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

### Set - FastUserSet gives the difference the wrong way round

mode-streaming 0.7.1. From a general rule.

**What should happen:** Python data model: x - y calls type(y).\_\_rsub\_\_(y, x) and must be x - y (https://docs.python.org/3/reference/datamodel.html#object.__rsub__)

**What pyv showed:**

~~~~text
Violation: sets('', '1', 'rsub', False) raised AssertionError: (set(), {'1'}) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"set - FastUserSet is the left set without the items of the right one."
from mode.utils.collections import FastUserSet
class F(FastUserSet):
    def __init__(self, x): self.data = set(x)
expected = {1}
actual = {1, 2} - F({2, 3})

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

### stop() while a child is starting: on\_started runs after on\_shutdown

mode-streaming 0.7.1. Suspected first.

**What should happen:** General rule: the callbacks come in the order start, started, stop, shutdown. (on\_shutdown: "Service is being stopped/restarted.")

**What pyv showed:**

~~~~text
Violation: stop_while_starting('kidstart', 0.5) resumes [task 1] raised AssertionError: ('after shutdown', ['first', 'start', 'stop', 'shutdown', 'started']) (after 13 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"stop() while a child is still starting: on_started must not run after on_shutdown."
import asyncio
from mode import Service
log = []
class Kid(Service):
    async def on_start(self): await asyncio.sleep(0.3)
class Top(Service):
    def on_init_dependencies(self): return [Kid()]
    async def on_started(self): log.append("started")
    async def on_shutdown(self): log.append("shutdown")
async def main():
    s = Top(); t = asyncio.create_task(s.start()); await asyncio.sleep(0.1); await s.stop(); await t
asyncio.run(main())
expected = "shutdown is last"
actual = expected if log[-1] == "shutdown" else str(log)

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

### wait(event, timeout=...) that runs out says stopped=True while the service runs

mode-streaming 0.7.1. Suspected first.

**What should happen:** "Set to True if the service was stopped while waiting." (WaitResult.stopped, https://github.com/faust-streaming/mode/blob/master/mode/services.py)

**What pyv showed:**

~~~~text
Violation: wait_timeout('event', 3) resumes [task 1] raised AssertionError: ('said to be stopped', 'running') (after 9 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"wait(event, timeout=0.2) runs out while the service runs: WaitResult.stopped must not be True."
import asyncio
from mode import Service
class S(Service): pass
async def main():
    s = S(); await s.start(); r = await s.wait(asyncio.Event(), timeout=0.2); out = (r.stopped, s.state); await s.stop(); return out
expected = (False, "running")
actual = asyncio.run(main())

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

### wait(timeout=...) alone raises AssertionError when the time runs out

mode-streaming 0.7.1. Suspected first.

**What should happen:** "Wait for coroutines to complete, or until the service stops." with a timeout argument

**What pyv showed:**

~~~~text
Violation: wait_timeout('none', 1) resumes [task 1] raised AssertionError (after 8 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"wait(timeout=0.2) with nothing else: waits 0.2 s and returns."
import asyncio
from mode import Service
class S(Service): pass
async def main():
    s = S(); await s.start()
    try: await s.wait(timeout=0.2); r = "returned"
    except asyncio.TimeoutError: r = "returned"
    except BaseException as e: r = repr(e)
    await s.stop(); return r
expected = "returned"
actual = asyncio.run(main())

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

<a id="lib-mongomock"></a>

## mongomock

### $group with \_id None returns one document for an empty input

mongomock 4.3.0. From a general rule.

**What should happen:** Promise, https://www.mongodb.com/docs/manual/reference/operator/aggregation/count/ "The $count stage is equivalent to the following $group and $project sequence: ... $group: { \_id: null, myCount: { $sum: 1 } } ... If the input dataset is empty, $count does not return a result."

**What pyv showed:**

~~~~text
Violation: count(0) raised AssertionError: ('$group', 0, [{'n': 0}], []) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""mongomock 4.3.0: $group with _id None returns one document for an empty input

Promise, https://www.mongodb.com/docs/manual/reference/operator/aggregation/count/
    "The $count stage is equivalent to the following $group and $project sequence: ... $group: { _id: null, myCount: { $sum: 1 } } ... If the input dataset is empty, $count does not return a result."
Exit 1 when the bug is present, 0 when not.
"""
import sys
import mongomock


def actual():
    c = mongomock.MongoClient().db.c
    c.insert_many([{"_id": 1}])
    return list(c.aggregate([{"$match": {"_id": 2}}, {"$group": {"_id": None, "n": {"$sum": 1}}}]))


expected = []
try:
    got = actual()
except Exception as e:
    got = f"{type(e).__name__}: {e}"
print("expected:", expected)
print("actual:  ", got)
sys.exit(repr(got) != repr(expected))
~~~~

</details>

<a id="lib-paramiko"></a>

## paramiko

### Channel: an empty data message makes select() say readable, recv would wait

paramiko 5.1.0. From a general rule.

**What should happen:** set\_event: "When no data is ready, the event will be cleared"

**What pyv showed:**

~~~~text
Violation: event is violated (after 2 steps)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
import select, socket
# a real client and server on 127.0.0.1, files in memory
import json, sys, socket, threading, paramiko, logging, time
from paramiko import SFTPServer, SFTPServerInterface, SFTPHandle, SFTPAttributes, ServerInterface
FILES = {}
def attr(d): a = SFTPAttributes(); a.st_size = len(d); a.st_mode = 0o100644; a.st_uid = a.st_gid = 0; a.st_atime = a.st_mtime = 0; return a
class Hd(SFTPHandle):
    def __init__(self, n, fl): super().__init__(fl); self.d = FILES[n]; self.app = fl & 8 and True
    def read(self, off, n): return bytes(self.d[off:off + n]) if off < len(self.d) else paramiko.SFTP_EOF
    def write(self, off, data):
        if self.app: off = len(self.d)
        if off > len(self.d): self.d.extend(b"\0" * (off - len(self.d)))
        self.d[off:off + len(data)] = data; return paramiko.SFTP_OK
    def stat(self): return attr(self.d)
    def chattr(self, a):
        if a.st_size is not None: del self.d[a.st_size:]; self.d.extend(b"\0" * (a.st_size - len(self.d)))
        return paramiko.SFTP_OK
class SI(SFTPServerInterface):
    def open(self, path, flags, a):
        import os
        if path not in FILES or flags & os.O_TRUNC: FILES[path] = bytearray()
        h = Hd(path, 0); h.app = bool(flags & os.O_APPEND); return h
    def stat(self, p): return attr(FILES[p]) if p in FILES else paramiko.SFTP_NO_SUCH_FILE
class Srv(ServerInterface):
    def check_auth_none(self, u): return paramiko.AUTH_SUCCESSFUL
    def check_channel_request(self, k, i): return paramiko.OPEN_SUCCEEDED
logging.disable(50)
KEY = paramiko.ECDSAKey.generate()
def connect():
    ls = socket.socket(); ls.bind(("127.0.0.1", 0)); ls.listen(1)
    c = socket.create_connection(ls.getsockname()); s, _ = ls.accept(); ls.close()
    ts = paramiko.Transport(s); ts.add_server_key(KEY); ts.set_subsystem_handler("sftp", SFTPServer, SI); ts.start_server(threading.Event(), Srv())
    tc = paramiko.Transport(c); tc.start_client(timeout=9); tc.auth_none("x")
    return paramiko.SFTPClient.from_transport(tc), tc, ts
client, tc, ts = connect()
def open_(data, mode, bufsize=-1): FILES["/f"] = bytearray(data); return client.open("/f", mode, bufsize)
ch = client.get_channel(); ch.settimeout(0.2); fd = ch.fileno()
ch._feed(b"")   # what the transport calls for CHANNEL_DATA of length 0
r = select.select([ch], [], [], 0)[0] != []
check("select() says readable after an empty data message, recv_ready()", (False, False), (r, ch.recv_ready()))
sys.exit(bad)
~~~~

</details>

### Channel: data can go out after EOF when one thread sends and another calls shutdown\_write

paramiko 5.1.0. Suspected first.

**What should happen:** RFC 4254 5.3: EOF is sent "When a party will no longer send more data to a channel" (https://www.rfc-editor.org/rfc/rfc4254#section-5.3)

**What pyv showed:**

~~~~text
Violation: go() [threads 0 1 2 1 0] raised AssertionError: [96, 94] (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
import threading
from paramiko.channel import Channel
# Order forced: the thread that sends is held between leaving the channel's lock and giving the message to the transport.
sent = []; held = threading.Event(); go = threading.Event()
class T:
    def get_log_channel(self): return "x"
    def _sanitize_packet_size(self, n): return n
    def _send_user_message(self, m):
        b = m.asbytes()
        if b[0] == 94: held.set(); go.wait(5)
        sent.append(b[0])
c = Channel(1); c._set_transport(T()); c._set_window(100, 100); c._set_remote_channel(9, 100, 100)
t = threading.Thread(target=c.send, args=(b"abc",)); t.start(); held.wait(5)
c.shutdown_write(); go.set(); t.join()
check("messages (94 data, 96 EOF)", [94, 96], sent)
sys.exit(bad)
~~~~

</details>

### Message: add\_list([]) is read back as ['']

paramiko 5.1.0. From a general rule.

**What should happen:** RFC 4251 5: "(), the empty name-list 00 00 00 00"; get\_list "Fetch a list of strings"

**What pyv showed:**

~~~~text
Violation: two('byte', 0, 'list', 0) raised AssertionError: ([b'\x00', ['']], b'\x00', []) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
from paramiko.message import Message
m = Message(); m.add_list([]); got = Message(m.asbytes()).get_list()
check("get_list() of add_list([]) (RFC 4251 5: a zero-length string is an empty name-list)", [], got)
sys.exit(bad)
~~~~

</details>

### readline(size) in mode U counts \r\n split by the size as two lines

paramiko 5.1.0. Suspected first.

**What should happen:** "The 'U' flag is supported in a compatible way" (SFTPClient.open)

**What pyv showed:**

~~~~text
Violation: lines(b'\r\n\r\n', 99, None, 1) raised AssertionError: (['\n', '\n', '\n', '', '', ''], '\n\n') (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
from paramiko.file import BufferedFile
class F(BufferedFile):
    def __init__(self, d): super().__init__(); self.d = d; self._set_mode("rU")
    def _read(self, n): d = self.d[:n]; self.d = self.d[n:]; return d
f = F(b"\r\n\r\n"); got = [f.readline(), f.readline(1), f.readline(), f.readline()]
check("lines of b'\\r\\n\\r\\n' in mode U with readline(), readline(1), readline(), readline()", ["\n", "\n", "", ""], got)
sys.exit(bad)
~~~~

</details>

### SFTPFile in r+: write after readline goes to the end of what was read ahead, not to tell(); read after a buffered write gives old bytes

paramiko 5.1.0. From a general rule.

**What should happen:** "Python-style file buffering" (BufferedFile), "tell: Return the file's current position" (https://docs.paramiko.org/en/stable/api/sftp.html)

**What pyv showed:**

~~~~text
Violation: read(-1) raised AssertionError: ('read', (-1,), b'ab\ncd\n\nef', b'b\ncd\n\nef') (after 3 steps)
Violation: flush() raised AssertionError: (b'ab\ncd\n\nefX', b'ab\nXd\n\nef') (after 4 steps)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
# a real client and server on 127.0.0.1, files in memory
import json, sys, socket, threading, paramiko, logging, time
from paramiko import SFTPServer, SFTPServerInterface, SFTPHandle, SFTPAttributes, ServerInterface
FILES = {}
def attr(d): a = SFTPAttributes(); a.st_size = len(d); a.st_mode = 0o100644; a.st_uid = a.st_gid = 0; a.st_atime = a.st_mtime = 0; return a
class Hd(SFTPHandle):
    def __init__(self, n, fl): super().__init__(fl); self.d = FILES[n]; self.app = fl & 8 and True
    def read(self, off, n): return bytes(self.d[off:off + n]) if off < len(self.d) else paramiko.SFTP_EOF
    def write(self, off, data):
        if self.app: off = len(self.d)
        if off > len(self.d): self.d.extend(b"\0" * (off - len(self.d)))
        self.d[off:off + len(data)] = data; return paramiko.SFTP_OK
    def stat(self): return attr(self.d)
    def chattr(self, a):
        if a.st_size is not None: del self.d[a.st_size:]; self.d.extend(b"\0" * (a.st_size - len(self.d)))
        return paramiko.SFTP_OK
class SI(SFTPServerInterface):
    def open(self, path, flags, a):
        import os
        if path not in FILES or flags & os.O_TRUNC: FILES[path] = bytearray()
        h = Hd(path, 0); h.app = bool(flags & os.O_APPEND); return h
    def stat(self, p): return attr(FILES[p]) if p in FILES else paramiko.SFTP_NO_SUCH_FILE
class Srv(ServerInterface):
    def check_auth_none(self, u): return paramiko.AUTH_SUCCESSFUL
    def check_channel_request(self, k, i): return paramiko.OPEN_SUCCEEDED
logging.disable(50)
KEY = paramiko.ECDSAKey.generate()
def connect():
    ls = socket.socket(); ls.bind(("127.0.0.1", 0)); ls.listen(1)
    c = socket.create_connection(ls.getsockname()); s, _ = ls.accept(); ls.close()
    ts = paramiko.Transport(s); ts.add_server_key(KEY); ts.set_subsystem_handler("sftp", SFTPServer, SI); ts.start_server(threading.Event(), Srv())
    tc = paramiko.Transport(c); tc.start_client(timeout=9); tc.auth_none("x")
    return paramiko.SFTPClient.from_transport(tc), tc, ts
client, tc, ts = connect()
def open_(data, mode, bufsize=-1): FILES["/f"] = bytearray(data); return client.open("/f", mode, bufsize)
f = open_(b"ab\ncdefgh", "r+"); l = f.readline(); t = f.tell(); f.write(b"XY"); f.close()
check(f"file after readline() -> {l!r}, tell() -> {t}, write(b'XY')", b"ab\nXYefgh", bytes(FILES["/f"]))
f = open_(b"ab\ncdefgh", "r+", 100); f.write(b"XY"); got = f.read(2); f.close()
check("read(2) after a buffered write(b'XY') at 0", b"\nc", got)
sys.exit(bad)
~~~~

</details>

### SFTPFile: prefetch, write, read gives the old bytes

paramiko 5.1.0. Suspected first.

**What should happen:** prefetch: "Pre-fetch the remaining contents of this file" for later reads (https://docs.paramiko.org/en/stable/api/sftp.html)

**What pyv showed:**

~~~~text
Violation: fetch_write('pre', 'seek 0', 'write', 'seek 0') raised AssertionError: (['pre', 'seek 0', 'write', 'seek 0', 'read all'], [[None, None, None, None, 'ab\ncdefgh'], 'XY\ncdefgh'], [[None, None, None, None, 'XY\ncdefgh'], 'XY\ncdefgh']) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
# a real client and server on 127.0.0.1, files in memory
import json, sys, socket, threading, paramiko, logging, time
from paramiko import SFTPServer, SFTPServerInterface, SFTPHandle, SFTPAttributes, ServerInterface
FILES = {}
def attr(d): a = SFTPAttributes(); a.st_size = len(d); a.st_mode = 0o100644; a.st_uid = a.st_gid = 0; a.st_atime = a.st_mtime = 0; return a
class Hd(SFTPHandle):
    def __init__(self, n, fl): super().__init__(fl); self.d = FILES[n]; self.app = fl & 8 and True
    def read(self, off, n): return bytes(self.d[off:off + n]) if off < len(self.d) else paramiko.SFTP_EOF
    def write(self, off, data):
        if self.app: off = len(self.d)
        if off > len(self.d): self.d.extend(b"\0" * (off - len(self.d)))
        self.d[off:off + len(data)] = data; return paramiko.SFTP_OK
    def stat(self): return attr(self.d)
    def chattr(self, a):
        if a.st_size is not None: del self.d[a.st_size:]; self.d.extend(b"\0" * (a.st_size - len(self.d)))
        return paramiko.SFTP_OK
class SI(SFTPServerInterface):
    def open(self, path, flags, a):
        import os
        if path not in FILES or flags & os.O_TRUNC: FILES[path] = bytearray()
        h = Hd(path, 0); h.app = bool(flags & os.O_APPEND); return h
    def stat(self, p): return attr(FILES[p]) if p in FILES else paramiko.SFTP_NO_SUCH_FILE
class Srv(ServerInterface):
    def check_auth_none(self, u): return paramiko.AUTH_SUCCESSFUL
    def check_channel_request(self, k, i): return paramiko.OPEN_SUCCEEDED
logging.disable(50)
KEY = paramiko.ECDSAKey.generate()
def connect():
    ls = socket.socket(); ls.bind(("127.0.0.1", 0)); ls.listen(1)
    c = socket.create_connection(ls.getsockname()); s, _ = ls.accept(); ls.close()
    ts = paramiko.Transport(s); ts.add_server_key(KEY); ts.set_subsystem_handler("sftp", SFTPServer, SI); ts.start_server(threading.Event(), Srv())
    tc = paramiko.Transport(c); tc.start_client(timeout=9); tc.auth_none("x")
    return paramiko.SFTPClient.from_transport(tc), tc, ts
client, tc, ts = connect()
def open_(data, mode, bufsize=-1): FILES["/f"] = bytearray(data); return client.open("/f", mode, bufsize)
f = open_(b"old data", "r+"); f.prefetch(); f.write(b"NEW"); f.seek(0); got = f.read(); f.close()
check("prefetch(), write(b'NEW'), seek(0), read()", b"NEW data", got)
check("the file", b"NEW data", bytes(FILES["/f"]))
sys.exit(bad)
~~~~

</details>

### SSHConfig: "Match host" sees HostName %h.example.com unexpanded

paramiko 5.1.0. Suspected first.

**What should happen:** ssh\_config(5): "matched against the target hostname, after any substitution by the Hostname or CanonicalizeHostname options"; https://docs.paramiko.org/en/stable/api/config.html

**What pyv showed:**

~~~~text
Violation: match('%h.x', False, 'host a.x') raised AssertionError: ('host a.x', 'a.x', {'hostname': 'a.x'}) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import sys
bad = 0
def check(what, expected, actual):
    global bad
    bad |= expected != actual
    print(f"{what}\n  expected {expected!r}\n  actual   {actual!r}")
from paramiko import SSHConfig
T = "Host a\n  HostName {}\nMatch host a.example.com\n  Port 2222\n"
plain, token = (SSHConfig.from_text(T.format(n)).lookup("a") for n in ("a.example.com", "%h.example.com"))
check("hostname, port with 'HostName %h.example.com' (the same as written out)", dict(plain), dict(token))
sys.exit(bad)
~~~~

</details>

<a id="lib-pebble"></a>

## pebble

### `waitforqueues` and a `put` can block each other for ever, despite a timeout

pebble 5.2.3. Suspected first. [Reported](https://github.com/noxdafox/pebble/pull/177).

**What should happen:** Docs: "Waits for one or more \*Queue\* to be ready or until \*timeout\* expires.". Source: https://github.com/noxdafox/pebble

**What pyv showed:**

~~~~text
Violation: Deadlock: wait_and_put() [threads 0 1 2]: nothing can run: the call waits for thread 1 to finish; thread 1 waits for a lock; thread 2 waits for a lock (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""The same with the moment held open: Queue.empty() is slow while waitforqueues holds its condition."""
import os, queue, sys, threading, time
from pebble import waitforqueues
class Slow(queue.Queue):
    def empty(self): checking.set(); time.sleep(.3); return super().empty()
checking = threading.Event(); q = Slow()
ts = [threading.Thread(target=waitforqueues, args=([q], 1), daemon=True)]; ts[0].start(); checking.wait()
ts.append(threading.Thread(target=q.put, args=(1,), daemon=True)); ts[1].start()
for t in ts: t.join(4)
expected = "waitforqueues returned: True, put returned: True"; actual = f"waitforqueues returned: {not ts[0].is_alive()}, put returned: {not ts[1].is_alive()}"
print("expected:", expected); print("actual:  ", actual, flush=True); os._exit(actual != expected)
~~~~

</details>

### Two threads in `waitforqueues` on one queue leave the queue unusable

pebble 5.2.3. Suspected first. [Reported](https://github.com/noxdafox/pebble/pull/177).

**What should happen:** Docs give no limit on concurrent use, and the queue is a thread-safe `queue.Queue`. Source: https://github.com/noxdafox/pebble

**What pyv showed:**

~~~~text
Violation: two_waiters() [threads 0 1 2 1 0] raised AttributeError: 'Queue' object has no attribute '_pebble_old_method', in a thread it started (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import queue, sys, threading, time
from pebble import waitforqueues
q = queue.Queue(); errors = []; threading.excepthook = lambda a: errors.append(repr(a.exc_value))
ts = [threading.Thread(target=waitforqueues, args=([q], t), daemon=True) for t in (.3, .6)]
for t in ts: t.start(); time.sleep(.05)
for t in ts: t.join(3)
try: q.put(1); r = "works"
except BaseException as e: r = f"raises {type(e).__name__}"
print("waiters:", errors)
expected, actual = "put() works after both waits timed out", f"put() {r} after both waits timed out"
print("expected:", expected); print("actual:  ", actual); sys.exit(actual != expected)
~~~~

</details>

<a id="lib-peewee"></a>

## peewee

### SqliteMigrator.drop\_column\_default does nothing, without an error, for DEFAULT(3)

peewee 4.5.3. Suspected first.

**What should happen:** "drop\_column\_default(table, column)" (https://docs.peewee-orm.com/en/latest/peewee/playhouse.html#schema-migrations)

**What pyv showed:**

~~~~text
Violation: rebuild('paren', 'nodefault b', False) raised AssertionError: ('paren', 'nodefault b', False, ({'id': ['INTEGER', 1, None, 1, 0], 'a': ['TEXT', 0, None, 0, 0], 'b': ['INTEGER', 0, '3', 0, 0], 'c': ['TEXT', 0, None, 0, 0]}, [(1, 'v1', 3, None), (2, 'v2', 3, None), (3, 'v3', 3, None), (4, 'new', 3, None)]), {'id': ['INTEGER', 1, None, 1, 0], 'a': ['TEXT', 0, None, 0, 0], 'b': ['INTEGER', 0, None, 0, 0], 'c': ['TEXT', 0, None, 0, 0]}, [(1, 'v1', 3, None), (2, 'v2', 3, None), (3, 'v3', 3, None), (4, 'new', None, None)]) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""peewee SqliteMigrator.drop_column_default does nothing, without an error, for DEFAULT(3)."""
import sys
from peewee import *
from playhouse.migrate import SqliteMigrator, migrate
got = []
for ddl in ("default 3", "default (3)", "default(3)"):
    db = SqliteDatabase(":memory:"); db.execute_sql(f"create table t (id integer primary key, b integer {ddl})")
    migrate(SqliteMigrator(db).drop_column_default("t", "b"))
    got.append(db.execute_sql("select dflt_value from pragma_table_info('t') where name = 'b'").fetchone()[0])
print("expected: [None, None, None]"); print("actual:  ", got); sys.exit(got != [None] * 3)
~~~~

</details>

### SqliteMigrator.drop\_not\_null leaves "ON CONFLICT ..." behind: syntax error

peewee 4.5.3. Suspected first.

**What should happen:** "drop\_not\_null(table, column)" (https://docs.peewee-orm.com/en/latest/peewee/playhouse.html#schema-migrations)

**What pyv showed:**

~~~~text
Violation: rebuild('conflict', 'null a', False) raised OperationalError: near "on": syntax error
~~~~

<details><summary>Script</summary>

~~~~python
"""peewee SqliteMigrator.drop_not_null leaves "ON CONFLICT ..." behind: syntax error. (Upper case, as 4.5.3 only finds "NOT NULL" in upper case.)"""
import sys
from peewee import *
from playhouse.migrate import SqliteMigrator, migrate
db = SqliteDatabase(":memory:"); db.execute_sql("create table t (id integer primary key, a text NOT NULL ON CONFLICT IGNORE)")
try: migrate(SqliteMigrator(db).drop_not_null("t", "a", legacy=True)); got = "ok"
except Exception as e: got = repr(e)
print("SQLite", db.server_version, "(below 3.53 the rebuild is the default)"); print("expected: ok"); print("actual:  ", got); sys.exit(got != "ok")
~~~~

</details>

### SqliteMigrator: changing column "a" also changes the column "a b"

peewee 4.5.3. Suspected first.

**What should happen:** "add\_column\_default(table, column, default)": changes the named column (https://docs.peewee-orm.com/en/latest/peewee/playhouse.html#schema-migrations)

**What pyv showed:**

~~~~text
Violation: rebuild('space', 'notnull a', False) raised IntegrityError: NOT NULL constraint failed: t__tmp__.a b
~~~~

<details><summary>Script</summary>

~~~~python
"""peewee SqliteMigrator: changing column "a" also changes the column "a b"."""
import sys
from peewee import *
from playhouse.migrate import SqliteMigrator, migrate
db = SqliteDatabase(":memory:")
db.execute_sql('create table t (id integer primary key, "order" text, "order note" text)')
migrate(SqliteMigrator(db).add_column_default("t", "order", "none"))
got = {c[1]: c[4] for c in db.execute_sql("pragma table_info(t)").fetchall()}
want = {"id": None, "order": "'none'", "order note": None}
print("expected:", want); print("actual:  ", got); sys.exit(got != want)
~~~~

</details>

### SqliteMigrator: comments in CREATE TABLE break a rebuild, or make it silently do nothing

peewee 4.5.3. Suspected first.

**What should happen:** the operation changes the column it names (https://docs.peewee-orm.com/en/latest/peewee/playhouse.html#schema-migrations)

**What pyv showed:**

~~~~text
Violation: rebuild('comment', 'notnull a', False) raised AttributeError: 'NoneType' object has no attribute 'group'
~~~~

<details><summary>Script</summary>

~~~~python
"""peewee SqliteMigrator: a comment in CREATE TABLE is not skipped: OperationalError or AttributeError (add_not_null by rebuild: silently not made)."""
import sys
from peewee import *
from playhouse.migrate import SqliteMigrator, migrate
def run(ddl):
    db = SqliteDatabase(":memory:"); db.execute_sql(ddl)
    try: migrate(SqliteMigrator(db).add_column_default("t", "a", "x"))
    except Exception as e: return repr(e)
    return db.execute_sql("select dflt_value from pragma_table_info('t') where name = 'a'").fetchone()[0]
got = [run("create table t (id integer primary key, a text /* first, second */)"), run("create table t (id integer primary key, -- key\n a text)"), run("create table t (id integer primary key, a text)")]
print("expected: \"'x'\" three times"); print("actual:  ", got); sys.exit(got != ["'x'"] * 3)
~~~~

</details>

<a id="lib-pip"></a>

## pip

### `#subdirectory=python%20sdk` isn't decoded

pip 26.3.1. From a general rule.

**What should happen:** topics/vcs-support, "Pip looks at the `subdirectory` fragments of VCS URLs for specifying the path to the Python package"; a space can't be written any other way in `name @ URL`.

**What pyv showed:**

~~~~text
same('nn @ sdist#sub', 'plain'): ('the plain install failed', ['n-n @ file://.../sub.tar.gz#subdirectory=in%20ner'], ... 'does not appear to be a Python project'
~~~~

<details><summary>Script</summary>

~~~~python
"""name @ URL#subdirectory=... is not percent-decoded, so a folder whose name has a space cannot be named."""
import base64, hashlib, io, json, os, shutil, subprocess, sys, tarfile, tempfile, venv, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "tmp"
HERE.mkdir(exist_ok=True)
T = Path(tempfile.mkdtemp(dir=HERE))
venv.create(T / "env", with_pip=False, symlinks=True)
PY = T / "env/bin/python"
ENV = {"PATH": os.environ["PATH"], "HOME": str(T / "home"), "XDG_DATA_DIRS": str(T / "global"), "XDG_CACHE_HOME": str(T / "cache"), "PIP_NO_INDEX": "1",
       "PIP_DISABLE_PIP_VERSION_CHECK": "1", "VIRTUAL_ENV": str(T / "env")}


def pip(*args, **env):
    r = subprocess.run([sys.executable, "-I", "-m", "pip", "--python", str(PY), *map(str, args)], capture_output=True, text=True, env=ENV | env, cwd=T, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout, r.stderr


def installed():
    return {p["name"]: p["version"] for p in json.loads(pip("list", "--format=json")[1]) if p["name"] != "pip"}


assert installed() == {}, "the throwaway environment does not work"


def wheel(folder, name, version, files=None, requires=(), entry=""):
    di = f"{name}-{version}.dist-info/"
    files = dict(files or {f"{name}/__init__.py": f"V = {version!r}\n"})
    files[di + "METADATA"] = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {r}\n" for r in requires)
    files[di + "WHEEL"] = "Wheel-Version: 1.0\nGenerator: hand\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    if entry:
        files[di + "entry_points.txt"] = entry
    h = lambda t: base64.urlsafe_b64encode(hashlib.sha256(t.encode()).digest()).rstrip(b"=").decode()
    files[di + "RECORD"] = "".join(f"{p},sha256={h(t)},{len(t.encode())}\n" for p, t in files.items()) + di + "RECORD,,\n"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as z:
        for p, t in files.items():
            z.writestr(p, t)
    return path


PYPROJECT = '[build-system]\nrequires = []\nbuild-backend = "be"\nbackend-path = ["."]\n'
BACKEND = """import os, zipfile
def build_wheel(d, config_settings=None, metadata_directory=None):
    i = "demo-1.0.dist-info/"
    with zipfile.ZipFile(os.path.join(d, "demo-1.0-py3-none-any.whl"), "w") as z:
        z.writestr("demo.pth", os.getcwd())
        z.writestr(i + "METADATA", "Metadata-Version: 2.1\\nName: demo\\nVersion: 1.0\\n")
        z.writestr(i + "WHEEL", "Wheel-Version: 1.0\\nGenerator: x\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n")
        z.writestr(i + "RECORD", f"demo.pth,,\\n{i}METADATA,,\\n{i}WHEEL,,\\n{i}RECORD,,\\n")
    return "demo-1.0-py3-none-any.whl"
build_editable = build_wheel
"""


def done(bad):
    shutil.rmtree(T)
    v = subprocess.run([sys.executable, "-I", "-m", "pip", "--version"], capture_output=True, text=True).stdout.split(" from")[0]
    print("BUG" if bad else "no bug", "with", v, "on Python", sys.version.split()[0])
    sys.exit(1 if bad else 0)


def sdist(sub):
    path = T / f"{len(sub)}.tar.gz"
    with tarfile.open(path, "w:gz") as t:
        for n, x in {"pyproject.toml": PYPROJECT, "be.py": BACKEND}.items():
            i = tarfile.TarInfo(f"repo/{sub}/{n}"); i.size = len(x); t.addfile(i, io.BytesIO(x.encode()))
    return path.as_uri()


a = pip("install", f"demo @ {sdist('python')}#subdirectory=python")
b = pip("install", "--force-reinstall", f"demo @ {sdist('python sdk')}#subdirectory=python%20sdk")
print("folder 'python'     #subdirectory=python        exit", a[0])
print("folder 'python sdk' #subdirectory=python%20sdk  exit", b[0], "|", b[2].strip()[-90:])
print("expected: both 0")
done(a[0] == 0 and b[0] != 0)
~~~~

</details>

### `pip config list` also prints values that a stronger file overrides

pip 26.3.1. From a general rule.

**What should happen:** help, "list: List the active configuration (or from the file specified)"; topics/configuration, "Each file read overrides any values read from previous files".

**What pyv showed:**

~~~~text
('list', '', {'global.index-url': '60'}, {'global.index-url': ''})
~~~~

<details><summary>Script</summary>

~~~~python
"""pip config list prints a setting once for every file that has it: also values that are not in force."""
import base64, hashlib, io, json, os, shutil, subprocess, sys, tarfile, tempfile, venv, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "tmp"
HERE.mkdir(exist_ok=True)
T = Path(tempfile.mkdtemp(dir=HERE))
venv.create(T / "env", with_pip=False, symlinks=True)
PY = T / "env/bin/python"
ENV = {"PATH": os.environ["PATH"], "HOME": str(T / "home"), "XDG_DATA_DIRS": str(T / "global"), "XDG_CACHE_HOME": str(T / "cache"), "PIP_NO_INDEX": "1",
       "PIP_DISABLE_PIP_VERSION_CHECK": "1", "VIRTUAL_ENV": str(T / "env")}


def pip(*args, **env):
    r = subprocess.run([sys.executable, "-I", "-m", "pip", "--python", str(PY), *map(str, args)], capture_output=True, text=True, env=ENV | env, cwd=T, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout, r.stderr


def installed():
    return {p["name"]: p["version"] for p in json.loads(pip("list", "--format=json")[1]) if p["name"] != "pip"}


assert installed() == {}, "the throwaway environment does not work"


def wheel(folder, name, version, files=None, requires=(), entry=""):
    di = f"{name}-{version}.dist-info/"
    files = dict(files or {f"{name}/__init__.py": f"V = {version!r}\n"})
    files[di + "METADATA"] = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {r}\n" for r in requires)
    files[di + "WHEEL"] = "Wheel-Version: 1.0\nGenerator: hand\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    if entry:
        files[di + "entry_points.txt"] = entry
    h = lambda t: base64.urlsafe_b64encode(hashlib.sha256(t.encode()).digest()).rstrip(b"=").decode()
    files[di + "RECORD"] = "".join(f"{p},sha256={h(t)},{len(t.encode())}\n" for p, t in files.items()) + di + "RECORD,,\n"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as z:
        for p, t in files.items():
            z.writestr(p, t)
    return path


PYPROJECT = '[build-system]\nrequires = []\nbuild-backend = "be"\nbackend-path = ["."]\n'
BACKEND = """import os, zipfile
def build_wheel(d, config_settings=None, metadata_directory=None):
    i = "demo-1.0.dist-info/"
    with zipfile.ZipFile(os.path.join(d, "demo-1.0-py3-none-any.whl"), "w") as z:
        z.writestr("demo.pth", os.getcwd())
        z.writestr(i + "METADATA", "Metadata-Version: 2.1\\nName: demo\\nVersion: 1.0\\n")
        z.writestr(i + "WHEEL", "Wheel-Version: 1.0\\nGenerator: x\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n")
        z.writestr(i + "RECORD", f"demo.pth,,\\n{i}METADATA,,\\n{i}WHEEL,,\\n{i}RECORD,,\\n")
    return "demo-1.0-py3-none-any.whl"
build_editable = build_wheel
"""


def done(bad):
    shutil.rmtree(T)
    v = subprocess.run([sys.executable, "-I", "-m", "pip", "--version"], capture_output=True, text=True).stdout.split(" from")[0]
    print("BUG" if bad else "no bug", "with", v, "on Python", sys.version.split()[0])
    sys.exit(1 if bad else 0)


pip("config", "--user", "set", "global.index-url", "https://user.example/simple")
pip("config", "--site", "set", "global.index-url", "https://site.example/simple")
code, out, err = pip("config", "list")
got = [l for l in out.splitlines() if l.startswith("global.index-url")]
print("user file: https://user.example/simple; the environment's own file, which is stronger: https://site.example/simple")
print("expected: [\"global.index-url='https://site.example/simple'\"]   (help: 'list: List the active configuration')")
print("actual:  ", got)
done(got != ["global.index-url='https://site.example/simple'"])
~~~~

</details>

### `pip freeze` doesn't quote the path of an editable project with a space, so `pip install -r` refuses its own output

pip 26.3.1. From a general rule.

**What should happen:** cli/pip\_freeze: "Generate a requirements file and then install from it in another environment."

**What pyv showed:**

~~~~text
same('-e dir', 'a b'): ('freeze', 'failed', ... 'ERROR: .../w/a is not a valid editable requirement')
~~~~

<details><summary>Script</summary>

~~~~python
"""pip freeze writes an editable install in a folder with a space so that pip install -r cannot read it."""
import base64, hashlib, io, json, os, shutil, subprocess, sys, tarfile, tempfile, venv, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "tmp"
HERE.mkdir(exist_ok=True)
T = Path(tempfile.mkdtemp(dir=HERE))
venv.create(T / "env", with_pip=False, symlinks=True)
PY = T / "env/bin/python"
ENV = {"PATH": os.environ["PATH"], "HOME": str(T / "home"), "XDG_DATA_DIRS": str(T / "global"), "XDG_CACHE_HOME": str(T / "cache"), "PIP_NO_INDEX": "1",
       "PIP_DISABLE_PIP_VERSION_CHECK": "1", "VIRTUAL_ENV": str(T / "env")}


def pip(*args, **env):
    r = subprocess.run([sys.executable, "-I", "-m", "pip", "--python", str(PY), *map(str, args)], capture_output=True, text=True, env=ENV | env, cwd=T, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout, r.stderr


def installed():
    return {p["name"]: p["version"] for p in json.loads(pip("list", "--format=json")[1]) if p["name"] != "pip"}


assert installed() == {}, "the throwaway environment does not work"


def wheel(folder, name, version, files=None, requires=(), entry=""):
    di = f"{name}-{version}.dist-info/"
    files = dict(files or {f"{name}/__init__.py": f"V = {version!r}\n"})
    files[di + "METADATA"] = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {r}\n" for r in requires)
    files[di + "WHEEL"] = "Wheel-Version: 1.0\nGenerator: hand\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    if entry:
        files[di + "entry_points.txt"] = entry
    h = lambda t: base64.urlsafe_b64encode(hashlib.sha256(t.encode()).digest()).rstrip(b"=").decode()
    files[di + "RECORD"] = "".join(f"{p},sha256={h(t)},{len(t.encode())}\n" for p, t in files.items()) + di + "RECORD,,\n"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as z:
        for p, t in files.items():
            z.writestr(p, t)
    return path


PYPROJECT = '[build-system]\nrequires = []\nbuild-backend = "be"\nbackend-path = ["."]\n'
BACKEND = """import os, zipfile
def build_wheel(d, config_settings=None, metadata_directory=None):
    i = "demo-1.0.dist-info/"
    with zipfile.ZipFile(os.path.join(d, "demo-1.0-py3-none-any.whl"), "w") as z:
        z.writestr("demo.pth", os.getcwd())
        z.writestr(i + "METADATA", "Metadata-Version: 2.1\\nName: demo\\nVersion: 1.0\\n")
        z.writestr(i + "WHEEL", "Wheel-Version: 1.0\\nGenerator: x\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n")
        z.writestr(i + "RECORD", f"demo.pth,,\\n{i}METADATA,,\\n{i}WHEEL,,\\n{i}RECORD,,\\n")
    return "demo-1.0-py3-none-any.whl"
build_editable = build_wheel
"""


def done(bad):
    shutil.rmtree(T)
    v = subprocess.run([sys.executable, "-I", "-m", "pip", "--version"], capture_output=True, text=True).stdout.split(" from")[0]
    print("BUG" if bad else "no bug", "with", v, "on Python", sys.version.split()[0])
    sys.exit(1 if bad else 0)


p = T / "my projects/demo"
p.mkdir(parents=True)
(p / "pyproject.toml").write_text(PYPROJECT)
(p / "be.py").write_text(BACKEND)
code, out, err = pip("install", "-e", p)
assert code == 0, err
code, frozen, err = pip("freeze")
(T / "requirements.txt").write_text(frozen)
pip("uninstall", "-y", "demo")
code, out, err = pip("install", "-r", "requirements.txt")
print("pip freeze printed:", frozen.strip().replace(str(T), "..."))
print("expected: pip install -r requirements.txt works (docs: 'Generate a requirements file and then install from it')")
print("actual:   exit", code, "|", err.strip().replace(str(T), "...")[:160])
done(code != 0)
~~~~

</details>

### `pip install -r pylock.toml` ignores a wrong `size`. The feature is experimental

pip 26.3.1. From a general rule.

**What should happen:** pylock.toml specification, Installation: "Validate using packages.wheels.size and packages.wheels.hashes".

**What pyv showed:**

~~~~text
Violation: install('1.0', '', '', 'wheel', 'size', '-r pylock.toml', '') raised AssertionError: ('an error must be raised', {'bb', 'aa'}, 0, 'WARNING: Using pylock.toml as a requirements source is an experimental feature. It may be removed/changed in a future release without prior warning.\n') (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""pip install -r pylock.toml accepts a file whose size differs from the locked size."""
import base64, hashlib, io, json, os, shutil, subprocess, sys, tarfile, tempfile, venv, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "tmp"
HERE.mkdir(exist_ok=True)
T = Path(tempfile.mkdtemp(dir=HERE))
venv.create(T / "env", with_pip=False, symlinks=True)
PY = T / "env/bin/python"
ENV = {"PATH": os.environ["PATH"], "HOME": str(T / "home"), "XDG_DATA_DIRS": str(T / "global"), "XDG_CACHE_HOME": str(T / "cache"), "PIP_NO_INDEX": "1",
       "PIP_DISABLE_PIP_VERSION_CHECK": "1", "VIRTUAL_ENV": str(T / "env")}


def pip(*args, **env):
    r = subprocess.run([sys.executable, "-I", "-m", "pip", "--python", str(PY), *map(str, args)], capture_output=True, text=True, env=ENV | env, cwd=T, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout, r.stderr


def installed():
    return {p["name"]: p["version"] for p in json.loads(pip("list", "--format=json")[1]) if p["name"] != "pip"}


assert installed() == {}, "the throwaway environment does not work"


def wheel(folder, name, version, files=None, requires=(), entry=""):
    di = f"{name}-{version}.dist-info/"
    files = dict(files or {f"{name}/__init__.py": f"V = {version!r}\n"})
    files[di + "METADATA"] = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {r}\n" for r in requires)
    files[di + "WHEEL"] = "Wheel-Version: 1.0\nGenerator: hand\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    if entry:
        files[di + "entry_points.txt"] = entry
    h = lambda t: base64.urlsafe_b64encode(hashlib.sha256(t.encode()).digest()).rstrip(b"=").decode()
    files[di + "RECORD"] = "".join(f"{p},sha256={h(t)},{len(t.encode())}\n" for p, t in files.items()) + di + "RECORD,,\n"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as z:
        for p, t in files.items():
            z.writestr(p, t)
    return path


PYPROJECT = '[build-system]\nrequires = []\nbuild-backend = "be"\nbackend-path = ["."]\n'
BACKEND = """import os, zipfile
def build_wheel(d, config_settings=None, metadata_directory=None):
    i = "demo-1.0.dist-info/"
    with zipfile.ZipFile(os.path.join(d, "demo-1.0-py3-none-any.whl"), "w") as z:
        z.writestr("demo.pth", os.getcwd())
        z.writestr(i + "METADATA", "Metadata-Version: 2.1\\nName: demo\\nVersion: 1.0\\n")
        z.writestr(i + "WHEEL", "Wheel-Version: 1.0\\nGenerator: x\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n")
        z.writestr(i + "RECORD", f"demo.pth,,\\n{i}METADATA,,\\n{i}WHEEL,,\\n{i}RECORD,,\\n")
    return "demo-1.0-py3-none-any.whl"
build_editable = build_wheel
"""


def done(bad):
    shutil.rmtree(T)
    v = subprocess.run([sys.executable, "-I", "-m", "pip", "--version"], capture_output=True, text=True).stdout.split(" from")[0]
    print("BUG" if bad else "no bug", "with", v, "on Python", sys.version.split()[0])
    sys.exit(1 if bad else 0)


w = wheel(T / "l", "aa", "1.0")
sha, size = hashlib.sha256(w.read_bytes()).hexdigest(), w.stat().st_size
(T / "pylock.toml").write_text(f"""lock-version = "1.0"
created-by = "hand"
[[packages]]
name = "aa"
version = "1.0"
wheels = [{{ path = "l/{w.name}", size = {size + 1}, hashes = {{ sha256 = "{sha}" }} }}]
""")
code, out, err = pip("install", "-r", "pylock.toml")
print(f"file is {size} bytes, pylock.toml says {size + 1}")
print("expected: an error (spec: 'Validate using packages.wheels.size and packages.wheels.hashes')")
print("actual:   exit", code, "|", (out.strip() or err.strip()).splitlines()[-1])
done(code == 0)
~~~~

</details>

### `pip list --not-required --exclude-editable` lists dependencies of the hidden project. `--exclude` had the same fault, fixed in #14130

pip 26.3.1. From a general rule.

**What should happen:** help, "--not-required: List packages that are not dependencies of installed packages."

**What pyv showed:**

~~~~text
filters(False, False, '', False, True, True, '--exclude-editable'): ('--not-required', {'ee': '1'}, 'of', {'ee': '1'}, 'required', {'ee'})
~~~~

<details><summary>Script</summary>

~~~~python
"""pip list --not-required --exclude-editable lists projects that the hidden editable project requires."""
import base64, hashlib, io, json, os, shutil, subprocess, sys, tarfile, tempfile, venv, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "tmp"
HERE.mkdir(exist_ok=True)
T = Path(tempfile.mkdtemp(dir=HERE))
venv.create(T / "env", with_pip=False, symlinks=True)
PY = T / "env/bin/python"
ENV = {"PATH": os.environ["PATH"], "HOME": str(T / "home"), "XDG_DATA_DIRS": str(T / "global"), "XDG_CACHE_HOME": str(T / "cache"), "PIP_NO_INDEX": "1",
       "PIP_DISABLE_PIP_VERSION_CHECK": "1", "VIRTUAL_ENV": str(T / "env")}


def pip(*args, **env):
    r = subprocess.run([sys.executable, "-I", "-m", "pip", "--python", str(PY), *map(str, args)], capture_output=True, text=True, env=ENV | env, cwd=T, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout, r.stderr


def installed():
    return {p["name"]: p["version"] for p in json.loads(pip("list", "--format=json")[1]) if p["name"] != "pip"}


assert installed() == {}, "the throwaway environment does not work"


def wheel(folder, name, version, files=None, requires=(), entry=""):
    di = f"{name}-{version}.dist-info/"
    files = dict(files or {f"{name}/__init__.py": f"V = {version!r}\n"})
    files[di + "METADATA"] = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {r}\n" for r in requires)
    files[di + "WHEEL"] = "Wheel-Version: 1.0\nGenerator: hand\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    if entry:
        files[di + "entry_points.txt"] = entry
    h = lambda t: base64.urlsafe_b64encode(hashlib.sha256(t.encode()).digest()).rstrip(b"=").decode()
    files[di + "RECORD"] = "".join(f"{p},sha256={h(t)},{len(t.encode())}\n" for p, t in files.items()) + di + "RECORD,,\n"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as z:
        for p, t in files.items():
            z.writestr(p, t)
    return path


PYPROJECT = '[build-system]\nrequires = []\nbuild-backend = "be"\nbackend-path = ["."]\n'
BACKEND = """import os, zipfile
def build_wheel(d, config_settings=None, metadata_directory=None):
    i = "demo-1.0.dist-info/"
    with zipfile.ZipFile(os.path.join(d, "demo-1.0-py3-none-any.whl"), "w") as z:
        z.writestr("demo.pth", os.getcwd())
        z.writestr(i + "METADATA", "Metadata-Version: 2.1\\nName: demo\\nVersion: 1.0\\n")
        z.writestr(i + "WHEEL", "Wheel-Version: 1.0\\nGenerator: x\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n")
        z.writestr(i + "RECORD", f"demo.pth,,\\n{i}METADATA,,\\n{i}WHEEL,,\\n{i}RECORD,,\\n")
    return "demo-1.0-py3-none-any.whl"
build_editable = build_wheel
"""


def done(bad):
    shutil.rmtree(T)
    v = subprocess.run([sys.executable, "-I", "-m", "pip", "--version"], capture_output=True, text=True).stdout.split(" from")[0]
    print("BUG" if bad else "no bug", "with", v, "on Python", sys.version.split()[0])
    sys.exit(1 if bad else 0)


p = T / "demo"
p.mkdir()
(p / "pyproject.toml").write_text(PYPROJECT)
(p / "be.py").write_text(BACKEND.replace("Version: 1.0\\n", "Version: 1.0\\nRequires-Dist: lib\\n"))
wheel(T / "l", "lib", "1")
code, out, err = pip("install", "-f", T / "l", "-e", p)
assert code == 0 and installed() == {"demo": "1.0", "lib": "1"}, err
ls = lambda *a: sorted(x["name"] for x in json.loads(pip("list", "--format=json", *a)[1]) if x["name"] != "pip")
a, b, c = ls("--not-required"), ls("--not-required", "--exclude-editable"), ls("--not-required", "--exclude", "demo")
print("demo (editable) requires lib. pip list --not-required:", a)
print("with --exclude demo:       ", c)
print("with --exclude-editable:   ", b, " expected: []   (help: 'List packages that are not dependencies of installed packages')")
done(a == ["demo"] and b == ["lib"])
~~~~

</details>

### A failed upgrade leaves the new version's `.dist-info` behind, so `pip list` later shows a version that never installed

pip 26.3.1. From a general rule.

**What should happen:** weak in the docs (failure rollback is only wished for), but pip prints "Rolling back uninstall of aa", and its own comment in `operations/install/wheel.py` says why it must go: "Empty dist-info directories still look like installed distributions". That clean-up runs only for `BlockedImportError`.

**What pyv showed:**

~~~~text
Violation: upgrade('entry', '-U aa', 'old') raised AssertionError: ('failed, and changed', {'aa-2.dist-info/': (None, ''), 'aa-2.dist-info/RECORD': (None, '1e98ef92011d'), 'aa-2.dist-info/WHEEL': (None, '6aa5c615bd14'), 'aa-2.dist-info/METADATA': (None, 'cb56620a2ab6'), 'aa-2.dist-info/entry_points.txt': (None, '4db408e737a1')}, 'ERROR: For req: aa. Invalid script entry point: <ExportEntry aa = aa:None []> - A callable suffix is required. See https://packaging.python.org/specifications/entry-points/#use-for-scripts for more information.\n') (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""An upgrade that fails halfway is rolled back, but the new version's .dist-info stays beside the old one."""
import base64, hashlib, io, json, os, shutil, subprocess, sys, tarfile, tempfile, venv, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "tmp"
HERE.mkdir(exist_ok=True)
T = Path(tempfile.mkdtemp(dir=HERE))
venv.create(T / "env", with_pip=False, symlinks=True)
PY = T / "env/bin/python"
ENV = {"PATH": os.environ["PATH"], "HOME": str(T / "home"), "XDG_DATA_DIRS": str(T / "global"), "XDG_CACHE_HOME": str(T / "cache"), "PIP_NO_INDEX": "1",
       "PIP_DISABLE_PIP_VERSION_CHECK": "1", "VIRTUAL_ENV": str(T / "env")}


def pip(*args, **env):
    r = subprocess.run([sys.executable, "-I", "-m", "pip", "--python", str(PY), *map(str, args)], capture_output=True, text=True, env=ENV | env, cwd=T, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout, r.stderr


def installed():
    return {p["name"]: p["version"] for p in json.loads(pip("list", "--format=json")[1]) if p["name"] != "pip"}


assert installed() == {}, "the throwaway environment does not work"


def wheel(folder, name, version, files=None, requires=(), entry=""):
    di = f"{name}-{version}.dist-info/"
    files = dict(files or {f"{name}/__init__.py": f"V = {version!r}\n"})
    files[di + "METADATA"] = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {r}\n" for r in requires)
    files[di + "WHEEL"] = "Wheel-Version: 1.0\nGenerator: hand\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    if entry:
        files[di + "entry_points.txt"] = entry
    h = lambda t: base64.urlsafe_b64encode(hashlib.sha256(t.encode()).digest()).rstrip(b"=").decode()
    files[di + "RECORD"] = "".join(f"{p},sha256={h(t)},{len(t.encode())}\n" for p, t in files.items()) + di + "RECORD,,\n"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as z:
        for p, t in files.items():
            z.writestr(p, t)
    return path


PYPROJECT = '[build-system]\nrequires = []\nbuild-backend = "be"\nbackend-path = ["."]\n'
BACKEND = """import os, zipfile
def build_wheel(d, config_settings=None, metadata_directory=None):
    i = "demo-1.0.dist-info/"
    with zipfile.ZipFile(os.path.join(d, "demo-1.0-py3-none-any.whl"), "w") as z:
        z.writestr("demo.pth", os.getcwd())
        z.writestr(i + "METADATA", "Metadata-Version: 2.1\\nName: demo\\nVersion: 1.0\\n")
        z.writestr(i + "WHEEL", "Wheel-Version: 1.0\\nGenerator: x\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n")
        z.writestr(i + "RECORD", f"demo.pth,,\\n{i}METADATA,,\\n{i}WHEEL,,\\n{i}RECORD,,\\n")
    return "demo-1.0-py3-none-any.whl"
build_editable = build_wheel
"""


def done(bad):
    shutil.rmtree(T)
    v = subprocess.run([sys.executable, "-I", "-m", "pip", "--version"], capture_output=True, text=True).stdout.split(" from")[0]
    print("BUG" if bad else "no bug", "with", v, "on Python", sys.version.split()[0])
    sys.exit(1 if bad else 0)


wheel(T / "old", "aa", "1", {"aa/__init__.py": "V = 1\n"}, entry="[console_scripts]\naa=aa:f\n")
wheel(T / "new", "aa", "2", {"aa/__init__.py": "V = 2\n"}, entry="[console_scripts]\naa=aa\n")      # a slip in the new release: no ':function'
assert pip("install", "-f", T / "old", "aa==1")[0] == 0
code, out, err = pip("install", "-f", T / "new", "-U", "aa")
print("upgrade: exit", code, "|", err.strip().splitlines()[0][:110])
sp = next((T / "env/lib").glob("python*/site-packages"))
left = sorted(p.name for p in sp.glob("aa*"))
print("expected in site-packages: ['aa', 'aa-1.dist-info']")
print("actual:                   ", left)
pip("uninstall", "-y", "aa")
print("after 'pip uninstall -y aa', pip list says:", installed(), "(expected {})")
done("aa-2.dist-info" in left)
~~~~

</details>

### RECORD lists a script that pip skipped

pip 26.3.1. From a general rule.

**What should happen:** recording-installed-packages: "The RECORD file holds the list of installed files."

**What pyv showed:**

~~~~text
layout('plain', 'script', '[console_scripts]\nrun-it=w_w:f\n', ''): [['w_w-1.0.data/scripts/run-it', 'listed, not on disk']]
~~~~

<details><summary>Script</summary>

~~~~python
"""RECORD lists a script that pip did not install."""
import base64, hashlib, io, json, os, shutil, subprocess, sys, tarfile, tempfile, venv, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "tmp"
HERE.mkdir(exist_ok=True)
T = Path(tempfile.mkdtemp(dir=HERE))
venv.create(T / "env", with_pip=False, symlinks=True)
PY = T / "env/bin/python"
ENV = {"PATH": os.environ["PATH"], "HOME": str(T / "home"), "XDG_DATA_DIRS": str(T / "global"), "XDG_CACHE_HOME": str(T / "cache"), "PIP_NO_INDEX": "1",
       "PIP_DISABLE_PIP_VERSION_CHECK": "1", "VIRTUAL_ENV": str(T / "env")}


def pip(*args, **env):
    r = subprocess.run([sys.executable, "-I", "-m", "pip", "--python", str(PY), *map(str, args)], capture_output=True, text=True, env=ENV | env, cwd=T, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout, r.stderr


def installed():
    return {p["name"]: p["version"] for p in json.loads(pip("list", "--format=json")[1]) if p["name"] != "pip"}


assert installed() == {}, "the throwaway environment does not work"


def wheel(folder, name, version, files=None, requires=(), entry=""):
    di = f"{name}-{version}.dist-info/"
    files = dict(files or {f"{name}/__init__.py": f"V = {version!r}\n"})
    files[di + "METADATA"] = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {r}\n" for r in requires)
    files[di + "WHEEL"] = "Wheel-Version: 1.0\nGenerator: hand\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    if entry:
        files[di + "entry_points.txt"] = entry
    h = lambda t: base64.urlsafe_b64encode(hashlib.sha256(t.encode()).digest()).rstrip(b"=").decode()
    files[di + "RECORD"] = "".join(f"{p},sha256={h(t)},{len(t.encode())}\n" for p, t in files.items()) + di + "RECORD,,\n"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as z:
        for p, t in files.items():
            z.writestr(p, t)
    return path


PYPROJECT = '[build-system]\nrequires = []\nbuild-backend = "be"\nbackend-path = ["."]\n'
BACKEND = """import os, zipfile
def build_wheel(d, config_settings=None, metadata_directory=None):
    i = "demo-1.0.dist-info/"
    with zipfile.ZipFile(os.path.join(d, "demo-1.0-py3-none-any.whl"), "w") as z:
        z.writestr("demo.pth", os.getcwd())
        z.writestr(i + "METADATA", "Metadata-Version: 2.1\\nName: demo\\nVersion: 1.0\\n")
        z.writestr(i + "WHEEL", "Wheel-Version: 1.0\\nGenerator: x\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n")
        z.writestr(i + "RECORD", f"demo.pth,,\\n{i}METADATA,,\\n{i}WHEEL,,\\n{i}RECORD,,\\n")
    return "demo-1.0-py3-none-any.whl"
build_editable = build_wheel
"""


def done(bad):
    shutil.rmtree(T)
    v = subprocess.run([sys.executable, "-I", "-m", "pip", "--version"], capture_output=True, text=True).stdout.split(" from")[0]
    print("BUG" if bad else "no bug", "with", v, "on Python", sys.version.split()[0])
    sys.exit(1 if bad else 0)


wheel(T / "l", "aa", "1", {"aa.py": "def f(): pass\n", "aa-1.data/scripts/aa": "#!python\n"}, entry="[console_scripts]\naa=aa:f\n")
assert pip("install", "-f", T / "l", "aa")[0] == 0
import csv
sp = next((T / "env/lib").glob("python*/site-packages"))
gone = [r[0] for r in csv.reader(open(sp / "aa-1.dist-info/RECORD")) if not (sp / r[0]).exists()]
print("expected: every file listed in RECORD is on disk. Listed and missing:", gone)
done(gone)
~~~~

</details>

### Uninstalling leaves emptied parent folders, so `import ns.sub` still works

pip 26.3.1. From a general rule.

**What should happen:** recording-installed-packages: "To completely uninstall a package, a tool needs to remove all files listed in RECORD, all .pyc files ... and any directories emptied by the uninstallation."

**What pyv showed:**

~~~~text
Violation: layout('both', 'data', '', '') raised AssertionError: ('left by uninstall', {}, ['.gitignore', 'bin', 'include', 'lib', 'pyvenv.cfg'], ['.gitignore', 'bin', 'include', 'lib', 'pyvenv.cfg', 'share'], 'Found existing installation: W.w 1.0\nUninstalling W.w-1.0:\n  Successfully uninstalled W.w-1.0\n') (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""pip uninstall removes only the innermost folder it emptied; those above stay."""
import base64, hashlib, io, json, os, shutil, subprocess, sys, tarfile, tempfile, venv, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "tmp"
HERE.mkdir(exist_ok=True)
T = Path(tempfile.mkdtemp(dir=HERE))
venv.create(T / "env", with_pip=False, symlinks=True)
PY = T / "env/bin/python"
ENV = {"PATH": os.environ["PATH"], "HOME": str(T / "home"), "XDG_DATA_DIRS": str(T / "global"), "XDG_CACHE_HOME": str(T / "cache"), "PIP_NO_INDEX": "1",
       "PIP_DISABLE_PIP_VERSION_CHECK": "1", "VIRTUAL_ENV": str(T / "env")}


def pip(*args, **env):
    r = subprocess.run([sys.executable, "-I", "-m", "pip", "--python", str(PY), *map(str, args)], capture_output=True, text=True, env=ENV | env, cwd=T, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout, r.stderr


def installed():
    return {p["name"]: p["version"] for p in json.loads(pip("list", "--format=json")[1]) if p["name"] != "pip"}


assert installed() == {}, "the throwaway environment does not work"


def wheel(folder, name, version, files=None, requires=(), entry=""):
    di = f"{name}-{version}.dist-info/"
    files = dict(files or {f"{name}/__init__.py": f"V = {version!r}\n"})
    files[di + "METADATA"] = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {r}\n" for r in requires)
    files[di + "WHEEL"] = "Wheel-Version: 1.0\nGenerator: hand\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    if entry:
        files[di + "entry_points.txt"] = entry
    h = lambda t: base64.urlsafe_b64encode(hashlib.sha256(t.encode()).digest()).rstrip(b"=").decode()
    files[di + "RECORD"] = "".join(f"{p},sha256={h(t)},{len(t.encode())}\n" for p, t in files.items()) + di + "RECORD,,\n"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as z:
        for p, t in files.items():
            z.writestr(p, t)
    return path


PYPROJECT = '[build-system]\nrequires = []\nbuild-backend = "be"\nbackend-path = ["."]\n'
BACKEND = """import os, zipfile
def build_wheel(d, config_settings=None, metadata_directory=None):
    i = "demo-1.0.dist-info/"
    with zipfile.ZipFile(os.path.join(d, "demo-1.0-py3-none-any.whl"), "w") as z:
        z.writestr("demo.pth", os.getcwd())
        z.writestr(i + "METADATA", "Metadata-Version: 2.1\\nName: demo\\nVersion: 1.0\\n")
        z.writestr(i + "WHEEL", "Wheel-Version: 1.0\\nGenerator: x\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n")
        z.writestr(i + "RECORD", f"demo.pth,,\\n{i}METADATA,,\\n{i}WHEEL,,\\n{i}RECORD,,\\n")
    return "demo-1.0-py3-none-any.whl"
build_editable = build_wheel
"""


def done(bad):
    shutil.rmtree(T)
    v = subprocess.run([sys.executable, "-I", "-m", "pip", "--version"], capture_output=True, text=True).stdout.split(" from")[0]
    print("BUG" if bad else "no bug", "with", v, "on Python", sys.version.split()[0])
    sys.exit(1 if bad else 0)


wheel(T / "l", "aa", "1", {"ns/sub/deep/m.py": "x = 1\n", "aa-1.data/data/share/jupyter/kernels/aa/kernel.json": "{}"})
env = T / "env"
sp = next((env / "lib").glob("python*/site-packages"))
def dirs(): return {str(p.relative_to(env)) for p in env.rglob("*") if p.is_dir()}
before = dirs()
assert pip("install", "-f", T / "l", "aa")[0] == 0
assert pip("uninstall", "-y", "aa")[0] == 0
left = sorted(dirs() - before)
r = subprocess.run([PY, "-I", "-c", "import ns.sub; print(ns.sub)"], capture_output=True, text=True)
print("expected: [] (spec: a tool needs to remove ... 'any directories emptied by the uninstallation')")
print("left:", left)
print("import ns.sub after the uninstall:", r.stdout.strip().replace(str(T), "...") or "ModuleNotFoundError")
done(left)
~~~~

</details>

<a id="lib-prettytable"></a>

## prettytable

### A new column takes over the options of a deleted one with the same name

prettytable 3.19.0. From a general rule.

**What should happen:** Docstring of del\_column: "Delete a column from the table". add\_column sets align and valign anew, so a new column starts fresh.

**What pyv showed:**

~~~~text
option('a','min_width'), delete('a'), add('a'): wider column than in a new table
~~~~

<details><summary>Script</summary>

~~~~python
"""a new column must not take over the width of a deleted one with that name."""
import sys
from prettytable import PrettyTable, TableStyle, HRuleStyle, from_html, from_csv

t = PrettyTable(["a", "b"]); t.add_row([1, 2]); t.max_width["a"] = 2; t.del_column("a"); t.add_column("a", ["long text"])
u = PrettyTable(["b"]); u.add_row([2]); u.add_column("a", ["long text"])
got, want = t.get_string(), u.get_string()

print("expected:", want if "\n" not in str(want) else "\n" + str(want))
print("actual:  ", got if "\n" not in str(got) else "\n" + str(got))
sys.exit(got != want)
~~~~

</details>

### add\_column on a table with names and no rows puts values under the wrong column

prettytable 3.19.0. Suspected first.

**What should happen:** Docstring of add\_column: "column of data, should be a list with as many elements as the table has rows". Zero rows and two values should raise the ValueError it raises for other lengths.

**What pyv showed:**

~~~~text
column_after_names(1, 1): (['a', 'c'], [[10]])
~~~~

<details><summary>Script</summary>

~~~~python
"""add_column on a table with a name and no rows must not put values under the other column."""
import sys
from prettytable import PrettyTable, TableStyle, HRuleStyle, from_html, from_csv

t = PrettyTable(["a"]); 
try: t.add_column("c", [10, 20])
except ValueError: pass
print(t); got, want = [r for r in t.rows if len(r) != len(t.field_names)], []

print("expected:", want if "\n" not in str(want) else "\n" + str(want))
print("actual:  ", got if "\n" not in str(got) else "\n" + str(got))
sys.exit(got != want)
~~~~

</details>

### max\_width and formats set before field\_names are lost silently

prettytable 3.19.0. Suspected first.

**What should happen:** README: "you can either set a value, that applies to all columns" (https://github.com/prettytable/prettytable#readme). `t.align = "r"` before the names does work, `t.max_width = 3` doesn't.

**What pyv showed:**

~~~~text
option_before_names('max_width'): table not wrapped
~~~~

<details><summary>Script</summary>

~~~~python
"""t.max_width = 3 before field_names must work as after it, as align does."""
import sys
from prettytable import PrettyTable, TableStyle, HRuleStyle, from_html, from_csv

t = PrettyTable(); t.max_width = 3; t.align = "r"; t.field_names = ["a"]; t.add_row(["x y z w"])
u = PrettyTable(); u.field_names = ["a"]; u.max_width = 3; u.align = "r"; u.add_row(["x y z w"])
got, want = t.get_string(), u.get_string()

print("expected:", want if "\n" not in str(want) else "\n" + str(want))
print("actual:  ", got if "\n" not in str(got) else "\n" + str(got))
sys.exit(got != want)
~~~~

</details>

### none\_format is ignored by HTML, CSV, LaTeX and MediaWiki output

prettytable 3.19.0. Suspected first.

**What should happen:** README, table of options: "`none_format`: Representation of None values" (https://github.com/prettytable/prettytable#readme), with no limit to text. int\_format and float\_format do work in the other outputs.

**What pyv showed:**

~~~~text
none_everywhere('html'): cell says None
~~~~

<details><summary>Script</summary>

~~~~python
"""none_format must be used in HTML and CSV too."""
import sys
from prettytable import PrettyTable, TableStyle, HRuleStyle, from_html, from_csv

t = PrettyTable(["a"], none_format="-"); t.add_row([None])
got, want = [k for k in ("text", "html", "csv", "latex", "mediawiki") if "None" in t.get_formatted_string(k)], []

print("expected:", want if "\n" not in str(want) else "\n" + str(want))
print("actual:  ", got if "\n" not in str(got) else "\n" + str(got))
sys.exit(got != want)
~~~~

</details>

### Renaming the columns drops max\_width, min\_width and the formats

prettytable 3.19.0. Suspected first.

**What should happen:** "`align`, `valign`, `custom_format`, `max_width`, `min_width`, `int_format`, `float_format`, `none_format`: you can either set a value, that applies to all columns or set a dict with column names" (https://github.com/prettytable/prettytable#readme). The setter carries align and valign to the new names, the other six vanish without a word.

**What pyv showed:**

~~~~text
like_new: option('a','max_width'), rename('new'): the row "x y z w" isn't wrapped any more
~~~~

<details><summary>Script</summary>

~~~~python
"""renaming the columns must keep their max_width and formats, as it keeps align."""
import sys
from prettytable import PrettyTable, TableStyle, HRuleStyle, from_html, from_csv

t = PrettyTable(["a", "b"]); t.max_width["a"] = 5; t.int_format["b"] = "03"; t.align["a"] = "l"
t.field_names = ["A", "B"]
got, want = (dict(t.max_width), dict(t.int_format), t.align["A"]), ({"A": 5}, {"B": "03"}, "l")

print("expected:", want if "\n" not in str(want) else "\n" + str(want))
print("actual:  ", got if "\n" not in str(got) else "\n" + str(got))
sys.exit(got != want)
~~~~

</details>

<a id="lib-pyasn1"></a>

## pyasn1

### `clone(cloneValueFlag=True)` of an empty SequenceOf value is a schema object

pyasn1 0.6.5. From a general rule.

**What should happen:** CHANGES.rst: "objects remain schema objects unless a component is added or `.clear()` is called", so a cleared one is a value. A clone with its value should be one too

**What pyv showed:**

~~~~text
look() raised PyAsn1Error: Attempted "__iter__" operation on ASN.1 schema object, after step ('clone',)
~~~~

<details><summary>Script</summary>

~~~~python
"""pyasn1: clone(cloneValueFlag=True) of an empty SequenceOf value is no value any more"""
import sys
from pyasn1.type import univ

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

s = univ.SequenceOf(componentType=univ.Integer()); s.clear()
expected = s.isValue
actual = s.clone(cloneValueFlag=True).isValue
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

### `SequenceOf.reverse()` raises AttributeError

pyasn1 0.6.5. From a general rule.

**What should happen:** univ.py: "objects are mutable and duck-type Python list objects"

**What pyv showed:**

~~~~text
look() raised AttributeError: 'dict' object has no attribute 'reverse' (after 2 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"""pyasn1: SequenceOf.reverse raises AttributeError"""
import sys
from pyasn1.type import univ

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

s = univ.SequenceOf(componentType=univ.Integer()); s.extend([1, 2])
def run():
    s.reverse()
    return [int(x) for x in s]
expected = [2, 1]
actual = attempt(run)
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

### A SET in indefinite form is refused when the last named component doesn't come last

pyasn1 0.6.5. Suspected first.

**What should happen:** a SET has no order; the same content in definite form is accepted

**What pyv showed:**

~~~~text
set_order('s', 'o', 'i', True) raised PyAsn1Error: <TagSet object, tags 128:0:0> not in asn1Spec: None
~~~~

<details><summary>Script</summary>

~~~~python
"""pyasn1: a SET in indefinite form is refused when its components come in another order"""
import sys
from pyasn1.type import univ, namedtype, char, tag
from pyasn1.codec.ber import decoder

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

N = namedtype
ctx = lambda n: tag.Tag(tag.tagClassContext, tag.tagFormatSimple, n)
spec = univ.Set(componentType=N.NamedTypes(N.NamedType("i", univ.Integer().subtype(implicitTag=ctx(0))), N.OptionalNamedType("s", char.UTF8String()), N.NamedType("o", univ.OctetString().subtype(implicitTag=ctx(1)))))
run = lambda h: attempt(lambda: str(decoder.decode(bytes.fromhex(h), asn1Spec=spec)[0]["i"]))
expected = run("3109 0c0171 81017a 800105")
actual = run("3180 0c0171 81017a 800105 0000")
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

### An explicitly tagged primitive in CER (or defMode=False) has a definite length and still an end-of-contents

pyasn1 0.6.5. From a general rule.

**What should happen:** X.690, 8.1.5: the end-of-contents octets "shall be present" with the indefinite form of the length, "otherwise they shall not be present"; 9.1: in CER, a constructed encoding uses the indefinite form; decode(encode(v)) leaves no rest

**What pyv showed:**

~~~~text
v0(1, 'berindef'): ('rest', 'a0030201000000', '0000', ('0', 'Integer'))
~~~~

<details><summary>Script</summary>

~~~~python
"""pyasn1: an explicitly tagged primitive in CER gets a definite length and still an end-of-contents"""
import sys
from pyasn1.type import univ, tag
from pyasn1.codec.cer import encoder, decoder

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

v = univ.Integer(1).subtype(explicitTag=tag.Tag(tag.tagClassContext, tag.tagFormatConstructed, 0))
data = encoder.encode(v)
print("written: ", data.hex(), " (X.690: a080 020101 0000)")
expected = b""
actual = attempt(lambda: decoder.decode(data, asn1Spec=v.clone())[1])
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

### CER encoding of a non-ASCII string over 1000 octets raises RecursionError

pyasn1 0.6.5. From a general rule.

**What should happen:** CER can encode any UTF8String

**What pyv showed:**

~~~~text
v49(0, 'berchunk') raised RecursionError; v54(0, 'cer') too
~~~~

<details><summary>Script</summary>

~~~~python
"""pyasn1: CER encoding of a non-ASCII string over 1000 octets raises RecursionError"""
import sys
from pyasn1.type import char
from pyasn1.codec.cer import encoder

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

expected = "bytes"
r = attempt(encoder.encode, char.UTF8String("\xe9" * 501))
actual = type(r).__name__ if isinstance(r, bytes) else r
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

### StreamingDecoder: a BIT STRING whose content hasn't arrived is called empty

pyasn1 0.6.5. From a general rule.

**What should happen:** StreamingDecoder docs: insufficient data yields a SubstrateUnderrunError object and "the decoder will resume"

**What pyv showed:**

~~~~text
v19(0, 'ber', True, 'bytes', True) raised PyAsn1Error: Empty BIT STRING substrate
~~~~

<details><summary>Script</summary>

~~~~python
"""pyasn1 StreamingDecoder: a BIT STRING that hasn't arrived yet is called empty"""
import sys
import io
from pyasn1.type import univ
from pyasn1.codec.ber import decoder

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

class Socket(io.BytesIO):
    "seekable; read returns None while nothing has arrived"
    def read(self, n=-1): return super().read(n) or (None if self.open else b"")
def run(data, spec):
    s = Socket(); s.open = True
    s.write(data[:2]); s.seek(0)
    got = []
    for x in decoder.StreamingDecoder(s, asn1Spec=spec):
        got.append(type(x).__name__)
        if len(got) == 1:
            at = s.tell(); s.seek(0, 2); s.write(data[2:]); s.seek(at); s.open = False
    return got
expected = attempt(run, bytes.fromhex("0402ffff"), univ.OctetString())
expected = [x.replace("OctetString", "BitString") for x in expected]
actual = attempt(run, bytes.fromhex("030200ff"), univ.BitString())
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

### StreamingDecoder: a nested value larger than the I/O buffer can't be read from a stream without seek

pyasn1 0.6.5. Suspected first.

**What should happen:** decoder docs accept streams; asSeekableStream wraps the others

**What pyv showed:**

~~~~text
big_from_socket(43680, 1, False, 1, True) raised EndOfStreamError
~~~~

<details><summary>Script</summary>

~~~~python
"""pyasn1: a value over the buffer size can't be decoded from a stream without seek"""
import sys
import io
from pyasn1.type import univ
from pyasn1.codec.der import encoder, decoder

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

class Pipe(io.RawIOBase):
    def __init__(self, data): self.data = io.BytesIO(data)
    def readable(self): return True
    def seekable(self): return False
    def read(self, n=-1): return self.data.read(n)
inner = lambda: univ.SequenceOf(componentType=univ.OctetString())
outer = univ.SequenceOf(componentType=inner())
for _ in range(3):
    s = inner(); s.extend([b"x" * 1000] * 100); outer.append(s)
data = encoder.encode(outer)
run = lambda f: attempt(lambda: [len(x) for x in next(iter(decoder.StreamingDecoder(f, asn1Spec=univ.SequenceOf(componentType=inner()))))])
print("size", len(data), "buffer", io.DEFAULT_BUFFER_SIZE)
expected = run(io.BytesIO(data))
actual = run(Pipe(data))
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

### StreamingDecoder: TypeError when a non-seekable stream has nothing to read yet

pyasn1 0.6.5. From a general rule.

**What should happen:** StreamingDecoder docs: yields "SubstrateUnderrunError object indicating insufficient ... serialization"

**What pyv showed:**

~~~~text
v0(0, 'ber', False, 'bytes', True) raised TypeError: a bytes-like object is required, not 'NoneType'
~~~~

<details><summary>Script</summary>

~~~~python
"""pyasn1 StreamingDecoder: a non-seekable stream whose read returns None raises TypeError"""
import sys
import io
from pyasn1.type import univ
from pyasn1.codec.ber import decoder
from pyasn1.error import SubstrateUnderrunError

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

class Pipe(io.RawIOBase):
    def __init__(self, parts): self.parts = parts
    def readable(self): return True
    def seekable(self): return False
    def read(self, n=-1): return self.parts.pop(0) if self.parts else b""
def run():
    return [type(x).__name__ for x in decoder.StreamingDecoder(Pipe([None, b"\x02", b"\x01", b"\x05"]), asn1Spec=univ.Integer())]
expected = ["SubstrateUnderrunError", "Integer"]
actual = attempt(run)
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

### StreamingDecoder: value lost when the end-of-contents of an explicit tag arrives late

pyasn1 0.6.5. From a general rule.

**What should happen:** "The decoder will resume the decoding process using the newly arrived data"

**What pyv showed:**

~~~~text
v13(1, 'berindef', True, 'bytes', True): (..., 'stopped', [], ('', 'OctetString'))
~~~~

<details><summary>Script</summary>

~~~~python
"""pyasn1 StreamingDecoder: explicit tag + indefinite length, end-of-contents arrives late: the value is lost"""
import sys
import io
from pyasn1.type import univ, tag
from pyasn1.codec.ber import decoder

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

spec = univ.Integer().subtype(explicitTag=tag.Tag(tag.tagClassContext, tag.tagFormatConstructed, 0))
DATA = bytes.fromhex("a0800201050000")
class Socket(io.BytesIO):
    def read(self, n=-1): return super().read(n) or (None if self.open else b"")
def run(first):
    s = Socket(); s.open = True
    s.write(DATA[:first]); s.seek(0)
    got = []
    for x in decoder.StreamingDecoder(s, asn1Spec=spec):
        got.append(int(x) if isinstance(x, univ.Integer) else "wait")
        at = s.tell(); s.seek(0, 2); s.write(DATA[s.tell():]); s.seek(at); s.open = False
    return [x for x in got if x != "wait"]
expected = run(len(DATA))
actual = attempt(run, 5)
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

### The native decoder turns `[]` into a schema object

pyasn1 0.6.5. From a general rule.

**What should happen:** decoding a value gives a value object, as it does for [1]

**What pyv showed:**

~~~~text
look() raised PyAsn1Error: Attempted "__iter__" operation on ASN.1 schema object, after step ('nat',)
~~~~

<details><summary>Script</summary>

~~~~python
"""pyasn1: the native decoder turns [] into a schema object, not an empty value"""
import sys
from pyasn1.type import univ
from pyasn1.codec.native import decoder

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

spec = univ.SequenceOf(componentType=univ.Integer())
expected = [True, True]
actual = [decoder.decode(v, asn1Spec=spec).isValue for v in ([1], [])]
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

### UTCTime/GeneralizedTime written in chunks can't be read back

pyasn1 0.6.5. From a general rule.

**What should happen:** decode reads what encode wrote

**What pyv showed:**

~~~~text
v55(0, 'berchunk') raised PyAsn1Error: <TagSet object, tags 0:0:4> not in asn1Spec: <UTCTime...>
~~~~

<details><summary>Script</summary>

~~~~python
"""pyasn1: a time written in chunks can't be read back"""
import sys
from pyasn1.type import useful
from pyasn1.codec.ber import encoder, decoder

def attempt(f, *a, **k):
    try: return f(*a, **k)
    except Exception as e: return f"{type(e).__name__}: {e}"[:200]

v = useful.UTCTime("170711000102Z")
data = encoder.encode(v, defMode=False, maxChunkSize=4)
print("written: ", data.hex())
expected = str(v)
actual = attempt(lambda: str(decoder.decode(data, asn1Spec=useful.UTCTime())[0]))
print("expected:", repr(expected)[:400])
print("actual:  ", repr(actual)[:400])
print("BUG" if repr(actual) != repr(expected) else "ok")
sys.exit(repr(actual) != repr(expected))
~~~~

</details>

<a id="lib-pymodbus"></a>

## pymodbus

### close() while connect() is waiting: the connection is made afterwards and stays open

pymodbus 3.16.3. Suspected first.

**What should happen:** "Close connection (external)." (https://github.com/pymodbus-dev/pymodbus/blob/dev/pymodbus/transport/transport.py)

**What pyv showed:**

~~~~text
Violation: close_while_connecting(0) resumes [task 1] raised AssertionError: ('open after close', [False]) (after 5 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"close() while connect() is waiting: the connection is made all the same and stays."
import asyncio
from pymodbus.client import AsyncModbusTcpClient
conns = []
async def serve(r, w):
    conns.append(w)
    while await r.read(99): pass
    conns.remove(w); w.close()
async def main():
    srv = await asyncio.start_server(serve, "127.0.0.1", 0); port = srv.sockets[0].getsockname()[1]
    c = AsyncModbusTcpClient("127.0.0.1", port=port); t = asyncio.create_task(c.connect()); await asyncio.sleep(0); c.close()
    await asyncio.wait([t]); await asyncio.sleep(0.5); n = len(conns), c.connected; srv.close(); return n
expected = (0, False)
actual = asyncio.run(main())

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

### Two tasks that call connect() make two connections, and close() ends only one

pymodbus 3.16.3. Suspected first.

**What should happen:** "Close connection (external)." (close(), https://github.com/pymodbus-dev/pymodbus/blob/dev/pymodbus/transport/transport.py). After close() nothing of the client should be open.

**What pyv showed:**

~~~~text
Violation: two_connect() resumes [task 1] raised AssertionError: ('open connections', 2) (after 6 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"Two tasks call connect() at the same time: two connections, and close() ends only one."
import asyncio
from pymodbus.client import AsyncModbusTcpClient
conns = []
async def serve(r, w):
    conns.append(w)
    while await r.read(99): pass
    conns.remove(w); w.close()
async def main():
    srv = await asyncio.start_server(serve, "127.0.0.1", 0); port = srv.sockets[0].getsockname()[1]
    c = AsyncModbusTcpClient("127.0.0.1", port=port); await asyncio.gather(c.connect(), c.connect()); await asyncio.sleep(0.2); n = len(conns)
    c.close(); await asyncio.sleep(0.3); m = len(conns); srv.close(); return n, m
expected = "(1, 0) connections open: before and after close()"
actual = f"{asyncio.run(main())} connections open: before and after close()"

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

<a id="lib-pypika"></a>

## PyPika

### Joining a table to itself changes the caller's Table for all later queries

PyPika 0.51.1. Suspected first.

**What should happen:** Docstring of `builder` (pypika/utils.py): "To make the build functions immutable, this decorator is used". (https://github.com/kayak/pypika)

**What pyv showed:**

~~~~text
self_join(False): 'SELECT "a" FROM "t"' became 'SELECT "t2"."a" FROM "t" "t2"'. A script afterwards: later INSERT, UPDATE and DELETE on that table are syntax errors in sqlite3
~~~~

<details><summary>Script</summary>

~~~~python
"""a self join must not change later queries on the table."""
import sys
from pypika import Query, Table, Case, AliasedQuery, Rollup, functions as fn, analytics as an
from pypika.dialects import PostgreSQLQuery, MySQLQuery, ClickHouseQuery
t, u, v = Table('t'), Table('u'), Table('v')

want = str(Query.from_(t).select(t.a)); Query.from_(Table("t")).join(t).on(Table("t").a == t.b).select("a"); got = str(Query.from_(t).select(t.a))

print("expected:", want if "\n" not in str(want) else "\n" + str(want))
print("actual:  ", got if "\n" not in str(got) else "\n" + str(got))
sys.exit(got != want)
~~~~

</details>

### replace\_table leaves the old table in set operations and subqueries

PyPika 0.51.1. Suspected first. [Reported](https://github.com/kayak/pypika/pull/3650).

**What should happen:** Docstring: "Replaces all occurrences of the specified table with the new table."

**What pyv showed:**

~~~~text
replace_table('union'): '(SELECT "a" FROM "t") UNION ...' where "u" was wanted
~~~~

<details><summary>Script</summary>

~~~~python
"""replace_table must replace all occurrences, also inside a union and a subquery."""
import sys
from pypika import Query, Table, Case, AliasedQuery, Rollup, functions as fn, analytics as an
from pypika.dialects import PostgreSQLQuery, MySQLQuery, ClickHouseQuery
t, u, v = Table('t'), Table('u'), Table('v')

def build(T): q = Query.from_(T).select(T.a); return {"union": q.union(Query.from_(T).select(T.b)), "from": Query.from_(q).select("a"), "in": Query.from_(v).select(v.a).where(v.a.isin(q))}
got = {k: str(q.replace_table(Table("t"), Table("u"))) for k, q in build(Table("t")).items()}
want = {k: str(q) for k, q in build(Table("u")).items()}

print("expected:", want if "\n" not in str(want) else "\n" + str(want))
print("actual:  ", got if "\n" not in str(got) else "\n" + str(got))
sys.exit(got != want)
~~~~

</details>

<a id="lib-requests-cache"></a>

## requests-cache

### A POST with the JSON list [2, 1] is answered with the cached response of [1, 2]

requests-cache 1.3.3. From a general rule. [Reported](https://github.com/requests-cache/requests-cache/issues/1248).

**What should happen:** "All of these values are normalized to account for any variations that do not modify response content" (https://requests-cache.readthedocs.io/en/stable/user_guide/matching.html)

**What pyv showed:**

~~~~text
Violation: from_30(31) raised AssertionError: ('hit', ('POST', 'http://h.test/p', {'json': [1, 2]}), ('POST', 'http://h.test/p', {'json': [2, 1]}), b"('POST', 'http://h.test/p', 'application/json', b'[1, 2]')", 'http://h.test/p') (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import io, requests, urllib3
from requests.adapters import HTTPAdapter
class Server(HTTPAdapter):
    def __init__(self, answer): super().__init__(); self.answer, self.seen = answer, []
    def send(self, request, **kw):
        self.seen.append(request.url); status, headers, body = self.answer(request)
        return self.build_response(request, urllib3.HTTPResponse(io.BytesIO(body), headers=headers, status=status, preload_content=False))
# requests-cache: POST [2, 1] is answered with the cached answer for [1, 2].
import sys
from requests_cache import CachedSession
s = CachedSession(backend="memory", allowable_methods=["GET", "POST"]); s.mount("http://", Server(lambda r: (200, {}, r.body)))
a = s.post("http://h.test/route", json=["home", "work"]).text; b = s.post("http://h.test/route", json=["work", "home"])
print('expected: ["work", "home"]'); print("actual:  ", b.text, "from_cache =", b.from_cache); sys.exit(b.text != '["work", "home"]')
~~~~

</details>

### A URL in the middle of a cached redirect chain is "contained" but can't be deleted

requests-cache 1.3.3. Suspected first.

**What should happen:** docstring of delete: "urls: Remove matching GET requests for the specified URL(s)" (https://github.com/requests-cache/requests-cache/blob/main/requests_cache/backends/base.py); contains(url=) says it is there

**What pyv showed:**

~~~~text
Violation: chain('/r1', '/r2', False) raised AssertionError: ('/r1', '/r2')
~~~~

<details><summary>Script</summary>

~~~~python
import io, requests, urllib3
from requests.adapters import HTTPAdapter
class Server(HTTPAdapter):
    def __init__(self, answer): super().__init__(); self.answer, self.seen = answer, []
    def send(self, request, **kw):
        self.seen.append(request.url); status, headers, body = self.answer(request)
        return self.build_response(request, urllib3.HTTPResponse(io.BytesIO(body), headers=headers, status=status, preload_content=False))
# requests-cache: a URL in the middle of a cached redirect chain is "contained" in the cache, but delete(urls=) can't delete it.
import sys
from requests_cache import CachedSession
to = {"/r1": "/r2", "/r2": "/a"}
def answer(r):
    p = r.url[len("http://h.test"):]
    return (302, {"Location": to[p]}, b"") if p in to else (200, {}, b"x")
s = CachedSession(backend="memory"); s.mount("http://", Server(answer)); u = "http://h.test/r2"
s.get("http://h.test/r1"); before = s.cache.contains(url=u); s.cache.delete(urls=[u]); after = s.cache.contains(url=u)
print("expected: contained before True, after delete False"); print("actual:   before", before, "after", after); sys.exit(before and after)
~~~~

</details>

### After delete(urls=[u]) an old variant (Vary) of u comes back

requests-cache 1.3.3. Suspected first.

**What should happen:** docstring of delete: "urls: Remove matching GET requests for the specified URL(s)" (https://github.com/requests-cache/requests-cache/blob/main/requests_cache/backends/base.py)

**What pyv showed:**

~~~~text
Violation: variants('1', '2', '1', '2') raised AssertionError: (('1', '2', '1', '2'), '2', True)
~~~~

<details><summary>Script</summary>

~~~~python
import io, requests, urllib3
from requests.adapters import HTTPAdapter
class Server(HTTPAdapter):
    def __init__(self, answer): super().__init__(); self.answer, self.seen = answer, []
    def send(self, request, **kw):
        self.seen.append(request.url); status, headers, body = self.answer(request)
        return self.build_response(request, urllib3.HTTPResponse(io.BytesIO(body), headers=headers, status=status, preload_content=False))
# requests-cache: after delete(urls=[u]) an old variant (Vary) of u comes back.
import sys
from requests_cache import CachedSession
v = ["old"]
s = CachedSession(backend="memory"); s.mount("http://", Server(lambda r: (200, {"Vary": "Accept-Language"}, v[0].encode()))); u = "http://h.test/page"
get = lambda lang: s.get(u, headers={"Accept-Language": lang})
get("en"); get("fr"); s.cache.delete(urls=[u]); v[0] = "new"
got = [get("en").text, get("fr").text]
print("expected: ['new', 'new']"); print("actual:  ", got); sys.exit(got != ["new", "new"])
~~~~

</details>

<a id="lib-sh"></a>

## sh

### `_encoding` also encodes the arguments and the program's path, so files aren't found

sh 2.4.0. Suspected first.

**What should happen:** "\_encoding: The character encoding of the process's STDOUT" (https://sh.readthedocs.io/en/latest/sections/special_arguments.html)

**What pyv showed:**

~~~~text
argument_and_encoding('\u00e9', 'latin-1') AssertionError: exit 1
~~~~

<details><summary>Script</summary>

~~~~python
"""sh 2.4.0: _encoding ("the character encoding of the process's STDOUT") also encodes the arguments, so a file isn't found."""
import pathlib, sys, tempfile, sh
bad = False
with tempfile.TemporaryDirectory() as d:
    pathlib.Path(d, "é.txt").write_text("ok")
    for enc in ("utf-8", "latin-1", "utf-16-le"):
        try: got = str(sh.cat("é.txt", _cwd=d, _tty_out=False, _encoding=enc, _decode_errors="replace"))
        except sh.ErrorReturnCode as e: got = e.stderr
        except sh.ForkException as e: got = str(e).strip().splitlines()[-1].strip()
        if enc != "utf-16-le": bad |= got != "ok"
        else: bad |= "null" in got
        print(f"{enc:10} actual {got!r}")
print("expected: cat finds the file each time")
sys.exit(bad)
~~~~

</details>

### `_out=StringIO()` with `_out_bufsize=N` silently loses text when a chunk cuts a character

sh 2.4.0. From a general rule. [Reported](https://github.com/amoffat/sh/pull/813).

**What should happen:** \_out may be "a io.StringIO object"; \_out\_bufsize: "anything else for a buffer of that amount" (https://sh.readthedocs.io/en/latest/sections/special_arguments.html)

**What pyv showed:**

~~~~text
input_output('\u00e9\n|\u00fc', 'str', 0, 0, 'sio') AssertionError ('', ...); long_text('a\u00e9', 700, 1024, 'sio') (683, 1400)
~~~~

<details><summary>Script</summary>

~~~~python
"""sh 2.4.0: _out=StringIO() with _out_bufsize=1024 loses text when a chunk cuts a UTF-8 character. The command still succeeds."""
import io, sys, tempfile, threading, sh
threading.excepthook = lambda a: print("(in sh's thread:", a.exc_value, ")")
text = "aé" * 700
with tempfile.NamedTemporaryFile("w", encoding="utf-8") as f:
    f.write(text); f.flush()
    buf = io.StringIO(); sh.cat(f.name, _out=buf, _tty_out=False, _encoding="utf-8", _out_bufsize=1024)
print("expected", len(text), "characters, actual", len(buf.getvalue()))
sys.exit(buf.getvalue() != text)
~~~~

</details>

<a id="lib-simpy"></a>

## simpy

### `FilterStore.get` removes a different, equal item

simpy 4.1.2. Suspected first.

**What should happen:** `FilterStoreGet`: "Request to get an \*item\* from the \*store\* matching the \*filter\*".

**What pyv showed:**

~~~~text
Violation: each_part_is_in_one_place is violated (after 3 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"""FilterStore.get hands over one item and removes a different one that compares equal."""
from dataclasses import dataclass, field

import simpy


@dataclass
class Part:
    kind: str
    serial: int = field(compare=False)


env = simpy.Environment()
store = simpy.FilterStore(env)
store.put(Part("bolt", 1))
store.put(Part("bolt", 2))
taken = store.get(lambda part: part.serial == 2)
env.run()
print("taken:", taken.value)
print("left: ", store.items)

env = simpy.Environment()
store = simpy.FilterStore(env)
store.put(1)
store.put(True)
taken = store.get(lambda x: x is True)
env.run()
print("taken:", taken.value, " left:", store.items)
~~~~

</details>

### Cancelling the first `Container` request leaves the next one stuck

simpy 4.1.2. From a general rule.

**What should happen:** ContainerGet docstring: "The request will be triggered once there is enough matter available in the \*container\*" (ContainerPut says the same about space). The resources guide says to cancel a request you give up on: https://simpy.readthedocs.io/en/latest/topical_guides/resources.html ("Resources and interrupts").

**What pyv showed:**

~~~~text
Violation: head_of_queue_is_not_stuck is violated (after 5 steps)
~~~~

<details><summary>Script</summary>

~~~~python
"""Cancelling the first request of a Container leaves the next one waiting for matter that is there."""
import simpy

env = simpy.Environment()
tank = simpy.Container(env, capacity=10, init=3)


def big():
    with tank.get(5) as request:
        result = yield request | env.timeout(1)
        print(f"t={env.now} big truck: {'served' if request in result else 'gave up'}")


def small():
    yield env.timeout(0)
    yield tank.get(2)
    print(f"t={env.now} small car: served")


env.process(big())
env.process(small())
env.run(until=100)
print(f"t={env.now} level={tank.level}, still waiting: {[r.amount for r in tank.get_queue]}")

# The same for put
env = simpy.Environment()
tank = simpy.Container(env, capacity=10, init=8)
first, second = tank.put(5), tank.put(1)
first.cancel()
env.run()
print(f"put: level={tank.level} of 10, still waiting: {[r.amount for r in tank.put_queue]}")
~~~~

</details>

<a id="lib-sqlalchemy"></a>

## SQLAlchemy

### A detached connection is never closed if its rollback fails

SQLAlchemy 2.1.10. From a general rule.

**What should happen:** `PoolProxiedConnection.detach`: the connection "will instead be literally closed".

**What pyv showed:**

~~~~text
Violation: history('acquire', 'acquire', 'acquire', 'detach', 'rollback', 0) raised AssertionError: 2 connections open, 1 in the pool (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""SQLAlchemy: a detached connection whose reset fails on close() is never closed."""
import logging
import sqlalchemy
from sqlalchemy.pool import QueuePool
logging.getLogger("sqlalchemy.pool").setLevel(logging.CRITICAL)
class DBAPI:
    closed = False
    def rollback(self): raise RuntimeError("rollback failed")
    def close(self): self.closed = True
raw = DBAPI()
pool = QueuePool(lambda: raw)
c = pool.connect(); c.detach(); c.close()
print("sqlalchemy", sqlalchemy.__version__, "detached:  closed =", raw.closed)
raw2 = DBAPI(); pool = QueuePool(lambda: raw2); pool.connect().close()
print("for comparison, not detached: closed =", raw2.closed)
~~~~

</details>

<a id="lib-traitlets"></a>

## traitlets

### A failed `hold_trait_notifications` rolls back to a value the object never had

traitlets 5.16.1. From a general rule. [Reported](https://github.com/ipython/traitlets/issues/1038).

**What should happen:** "If a validation error occurs, changes are rolled back to the initial state." https://traitlets.readthedocs.io/en/stable/using_traitlets.html (Custom Cross-Validation, last paragraph)

**What pyv showed:**

~~~~text
Violation: as_expected is violated (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import traitlets
from traitlets import HasTraits, Int, TraitError, default, observe, validate


class Range(HasTraits):
    low = Int(0)
    high = Int(1)

    @default("high")
    def _default_high(self):
        return 100

    @validate("low")
    def _check(self, proposal):
        if proposal["value"] > self.high:
            raise TraitError("low > high")
        return proposal["value"]


print("traitlets", traitlets.__version__)
print("untouched:           high =", Range().high)

r = Range()
try:
    with r.hold_trait_notifications():
        r.low, r.high = 5, 4
except TraitError as e:
    print("rolled back after", repr(str(e)) + ": high =", r.high, "(expected 100)")

r = Range()
r.high  # reading the default first hides it
try:
    with r.hold_trait_notifications():
        r.low, r.high = 5, 4
except TraitError:
    print("same, but high was read first: high =", r.high)

r = Range()
r.observe(lambda c: print("observer: old =", c.old, "new =", c.new, "(expected old = 100)"), "high")
r.high = 7
r = Range()
r.observe(lambda c: print("observer called"), "high")
r.high = 1  # the static default: 100 -> 1 is a change
print("100 -> 1: high =", r.high, "(no observer call above means it was missed)")
~~~~

</details>

<a id="lib-transaction"></a>

## transaction

### A savepoint from a before-commit hook survives the commit

transaction 5.1. Suspected first.

**What should happen:** `InvalidSavepointRollbackError` docstring: "A savepoint may be invalid because: The surrounding transaction has committed or aborted"; `ISavepoint.valid`: "Boolean indicating whether the savepoint is valid".

**What pyv showed:**

~~~~text
Violation: no_savepoint_outlives_its_transaction is violated (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"""Plain Python, unmodified transaction: a savepoint taken in a before-commit hook stays valid after the commit."""
import transaction
from transaction.interfaces import InvalidSavepointRollbackError


class Account:
    """A data manager: `value` is what the program sees, `saved` is what's in the database."""
    saved = value = 1

    def savepoint(self):
        value = self.value

        class Point:
            def rollback(_):
                self.value = value
        return Point()

    def tpc_finish(self, txn): self.saved = self.value
    def abort(self, txn): self.value = self.saved
    def nothing(self, txn): pass
    tpc_begin = commit = tpc_vote = nothing
    tpc_abort = abort
    def sortKey(self): return "account"


for where in ("application", "before-commit hook"):
    tm, account, points = transaction.TransactionManager(), Account(), []
    tm.get().join(account)
    account.value = 2
    if where == "application":
        points.append(tm.savepoint())
    else:
        tm.get().addBeforeCommitHook(lambda: points.append(tm.savepoint()))
    tm.commit()
    # a second transaction commits 3
    tm.get().join(account)
    account.value = 3
    tm.commit()
    try:
        points[0].rollback()
        outcome = "rolled back"
    except InvalidSavepointRollbackError as error:
        outcome = f"refused: {error}"
    print(f"{where:20} {outcome:45} saved={account.saved} shown={account.value} valid={points[0].valid}")
~~~~

</details>

<a id="lib-trio-websocket"></a>

## trio-websocket

### ping() waits for ever when the connection ends before the pong

trio-websocket 0.12.2. Suspected first.

**What should happen:** ":raises ConnectionClosed: if connection is closed." (ping(), https://github.com/python-trio/trio-websocket/blob/master/trio_websocket/_impl.py)

**What pyv showed:**

~~~~text
Violation: ping_lost('c', 'peer closes', False) raised AssertionError: ('the ping', []) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"The other side goes away while ping() waits for the pong: ping() must raise ConnectionClosed, as documented."
import functools
import trio
from trio_websocket import ConnectionClosed, open_websocket
import base64, hashlib
async def server(st):
    d = await st.receive_some(9999); k = next(l.split(b": ")[1] for l in d.split(b"\r\n") if l.lower().startswith(b"sec-websocket-key"))
    a = base64.b64encode(hashlib.sha1(k + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
    await st.send_all(b"HTTP/1.1 101 x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + a + b"\r\n\r\n")
    await st.receive_some(99); await st.aclose()                        # the ping comes, and the server dies
async def main():
    async with trio.open_nursery() as n:
        ls = await n.start(functools.partial(trio.serve_tcp, server, 0, host="127.0.0.1")); r = "still waiting after 3 s"
        async with open_websocket("127.0.0.1", ls[0].socket.getsockname()[1], "/", use_ssl=False) as ws:
            with trio.move_on_after(3):
                try: await ws.ping(b"x"); r = "pong"
                except ConnectionClosed: r = "ConnectionClosed"
        n.cancel_scope.cancel()
    return r
expected = "ConnectionClosed"
actual = trio.run(main)

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

### The server hangs up during the handshake: connect\_websocket() waits for ever, open\_websocket() its whole connect\_timeout

trio-websocket 0.12.2. Suspected first.

**What should happen:** open\_websocket: ":raises HandshakeError: for any networking error, client-side timeout, or server rejection during handshakes."

**What pyv showed:**

~~~~text
Violation: handshake('eof', 'c') raised AssertionError: the client waits for ever (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"The server closes the TCP connection without an answer: connect_websocket must fail, not wait for ever."
import functools
import trio
from trio_websocket import connect_websocket
async def server(st): await st.receive_some(9999); await st.aclose()
async def main():
    async with trio.open_nursery() as n:
        ls = await n.start(functools.partial(trio.serve_tcp, server, 0, host="127.0.0.1")); r = "still waiting after 5 s"
        with trio.move_on_after(5):
            try: await connect_websocket(n, "127.0.0.1", ls[0].socket.getsockname()[1], "/", use_ssl=False); r = "connected"
            except Exception as e: r = "raised"; print("   ", repr(e), repr(e.__cause__))
        n.cancel_scope.cancel()
    return r
expected = "raised"
actual = trio.run(main)

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

<a id="lib-urllib3"></a>

## urllib3

### AttributeError when a full pool is closed at that moment

urllib3 2.8.1. Suspected first. [Reported](https://github.com/urllib3/urllib3/issues/5554).

**What should happen:** A surplus connection is closed and dropped without an error, as the docstring says

**What pyv showed:**

~~~~text
Violation: no_error is violated (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
import http.server
import threading
import traceback

import urllib3


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()

closing, closed = threading.Event(), threading.Event()


class SlowToClose(urllib3.connection.HTTPConnection):
    """Only widens the window: waits for the other thread, then really closes."""

    def close(self):
        if threading.current_thread() is threading.main_thread() and not closing.is_set():
            closing.set()
            closed.wait(5)
        super().close()


class Pool(urllib3.HTTPConnectionPool):
    ConnectionCls = SlowToClose


pool = Pool("127.0.0.1", server.server_port, maxsize=1)

# Two responses in flight, so the second connection finds the pool full.
first = pool.urlopen("GET", "/", preload_content=False)
second = pool.urlopen("GET", "/", preload_content=False)
first.read()
first.release_conn()


def close_pool():
    closing.wait(5)
    pool.close()
    closed.set()


threading.Thread(target=close_pool).start()
try:
    second.read()
    second.release_conn()
    print("no error")
except AttributeError:
    traceback.print_exc()
~~~~

</details>

<a id="lib-websocket-client"></a>

## websocket-client

### ';...' at the end of a URL's path is left out of the request

websocket-client 1.9.2. From a general rule.

**What should happen:** RFC 6455 section 3: "The path and query components are described in RFC 3986", resource name = path and query (https://www.rfc-editor.org/rfc/rfc6455#section-3); ";" is allowed in a path (RFC 3986 3.3).

**What pyv showed:**

~~~~text
Violation: url('ws', 'h', '', '/a;p', '', '') raised AssertionError: (('h', 80, '/a', False), ('h', 80, '/a;p', False)) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"RFC 6455 section 3: the resource name is the path and the query. ';p' is part of the path (RFC 3986 3.3)."
from websocket._url import parse_url
expected = "/a;p?x=1"
actual = parse_url("ws://h/a;p?x=1")[2]

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

### A WebSocket connected again after a connection that broke inside a frame loses or garbles the first messages

websocket-client 1.9.2. From a general rule.

**What should happen:** General rule: a new connection starts clean. connect(): "Connect to url. url is websocket url scheme." (https://websocket-client.readthedocs.io/en/latest/core.html); RFC 6455 has framing per connection.

**What pyv showed:**

~~~~text
Violation: reuse('text', 1, 'text', 'close', False) raised AssertionError: (['closed'], [(1, b'h\xc3\xa9'), 'closed']) (after 1 step)
~~~~

<details><summary>Script</summary>

~~~~python
"One WebSocket object, connected again after the first connection broke inside a frame: the first message is lost."
import base64, hashlib, socket, threading, websocket
def shake(c):
    d = b""
    while b"\r\n\r\n" not in d: d += c.recv(999)
    k = next(l.split(b": ")[1] for l in d.split(b"\r\n") if l.lower().startswith(b"sec-websocket-key"))
    a = base64.b64encode(hashlib.sha1(k + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
    c.sendall(b"HTTP/1.1 101 x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + a + b"\r\n\r\n")
def server():
    c, _ = s.accept(); shake(c); c.sendall(b"\x81\x05he"); c.close()            # "hello" cut off
    c, _ = s.accept(); shake(c); c.sendall(b"\x81\x05first\x81\x06second"); c.close()
s = socket.create_server(("127.0.0.1", 0)); threading.Thread(target=server, daemon=True).start()
ws = websocket.WebSocket(); url = f"ws://127.0.0.1:{s.getsockname()[1]}/"
ws.connect(url, timeout=5)
try: ws.recv()
except websocket.WebSocketConnectionClosedException: pass
ws.close(); ws.connect(url, timeout=5); actual = []
try:
    while len(actual) < 2: actual.append(ws.recv())
except Exception as e: actual.append(repr(e))
expected = ["first", "second"]

print("expected:", expected)
print("actual:  ", actual)
raise SystemExit(0 if actual == expected else 1)
~~~~

</details>

<a id="lib-whoosh-reloaded"></a>

## Whoosh-Reloaded

### A Require query with a limit raises AssertionError (12 documents, default limit)

Whoosh-Reloaded 2.7.5. From a general rule.

**What should happen:** query.Require: "returns results from the first query that also appear in the second query ... This lets you filter results without affecting scores."

**What pyv showed:**

~~~~text
require, limit=1: AssertionError()
~~~~

<details><summary>Script</summary>

~~~~python
"""whoosh: a Require query with a limit raises AssertionError"""
import sys, tempfile
from whoosh import fields, index, query as q
from whoosh.qparser import QueryParser
def build(d, docs):
    ix = index.create_in(d, fields.Schema(n=fields.STORED, text=fields.KEYWORD))
    w = ix.writer()
    for n, t in enumerate(docs): w.add_document(n=n, text=t)
    w.commit()
    return ix
with tempfile.TemporaryDirectory() as d:
    ix = build(d, ["a b"] * 12); query = q.Require(q.Term("text", "b"), q.Term("text", "a"))
    with ix.searcher() as s:
        print("expected: 10 hits (default limit); without limit:", len(list(s.search(query, limit=None))))
        try: got = len(list(s.search(query)))
        except AssertionError as e: got = repr(e)
    ix.close()
print("actual:  ", got); sys.exit(got != 10)
~~~~

</details>

### DisjunctionMax gives a document the score of a word it doesn't contain

Whoosh-Reloaded 2.7.5. Suspected first.

**What should happen:** query.DisjunctionMax: "scores each document using the maximum score from the subqueries"

**What pyv showed:**

~~~~text
docs b, b, c: all 1.405, want 1.0, 1.0, 1.405
~~~~

<details><summary>Script</summary>

~~~~python
"""whoosh: DisjunctionMax gives a document the score of a word it doesn't have"""
import sys, tempfile
from whoosh import analysis, fields, index, query as q
from whoosh.qparser import QueryParser
def build(d, docs, split=None):
    ix = index.create_in(d, fields.Schema(n=fields.STORED, text=fields.TEXT(analyzer=analysis.SpaceSeparatedTokenizer())))
    w = ix.writer()
    for n, t in enumerate(docs):
        if n == split: w.commit(merge=False); w = ix.writer()
        w.add_document(n=n, text=t)
    w.commit(merge=False)
    return ix
with tempfile.TemporaryDirectory() as d:
    ix = build(d, ["b", "b", "c"]); b, c = q.Term("text", "b"), q.Term("text", "c")
    with ix.searcher() as s:
        f = lambda query: {h["n"]: round(h.score, 3) for h in s.search(query, limit=None)}
        sb, sc, got = f(b), f(c), f(q.DisjunctionMax([b, c]))
    ix.close()
want = {n: max(sb.get(n, 0), sc.get(n, 0)) for n in sorted({**sb, **sc})}
print("b alone:", sb, " c alone:", sc); print("expected:", want); print("actual:  ", dict(sorted(got.items()))); sys.exit(got != want)
~~~~

</details>

### len(results) is too small when a limit was given

Whoosh-Reloaded 2.7.5. From a general rule.

**What should happen:** Results.\_\_len\_\_: "Returns the total number of documents that matched the query."

**What pyv showed:**

~~~~text
Or(a,And Not(b,c)) limit 1: len 3, want 4
~~~~

<details><summary>Script</summary>

~~~~python
"""whoosh: len(results) is too small when a limit was given"""
import sys, tempfile
from whoosh import analysis, fields, index, query as q
from whoosh.qparser import QueryParser
def build(d, docs, split=None):
    ix = index.create_in(d, fields.Schema(n=fields.STORED, text=fields.TEXT(analyzer=analysis.SpaceSeparatedTokenizer())))
    w = ix.writer()
    for n, t in enumerate(docs):
        if n == split: w.commit(merge=False); w = ix.writer()
        w.add_document(n=n, text=t)
    w.commit(merge=False)
    return ix
with tempfile.TemporaryDirectory() as d:
    docs = ["a", "b", "b", "a b"]
    ix = build(d, docs, split=2); query = QueryParser("text", ix.schema).parse("a OR (b NOT c)")
    with ix.searcher() as s:
        want = len(s.search(query, limit=None)); got = {n: len(s.search(query, limit=n)) for n in (1, 2, 3)}
    ix.close()
print("expected, any limit:", want); print("actual, by limit:   ", got); sys.exit(any(v != want for v in got.values()))
~~~~

</details>

### update\_document deletes only one of several committed documents with the same unique value

Whoosh-Reloaded 2.7.5. From a general rule.

**What should happen:** update\_document: "automatically deletes any documents with the same values in any fields marked "unique""; the indexing docs say themselves how two such documents arise

**What pyv showed:**

~~~~text
add x, add x, commit, update x: the old document is still there
~~~~

<details><summary>Script</summary>

~~~~python
"""whoosh: update_document deletes only one of the documents with the same unique value"""
import sys, tempfile
from whoosh import fields, index, query as q
from whoosh.qparser import QueryParser
def build(d, docs):
    ix = index.create_in(d, fields.Schema(n=fields.STORED, text=fields.KEYWORD))
    w = ix.writer()
    for n, t in enumerate(docs): w.add_document(n=n, text=t)
    w.commit()
    return ix
with tempfile.TemporaryDirectory() as d:
    ix = index.create_in(d, fields.Schema(id=fields.ID(unique=True, stored=True), text=fields.TEXT(stored=True)))
    w = ix.writer()
    w.update_document(id="1", text="first"); w.update_document(id="1", text="second")     # the documented case: two documents
    w.commit()
    w = ix.writer(); w.update_document(id="1", text="new"); w.commit()
    with ix.searcher() as s: got = sorted(h["text"] for h in s.documents(id="1"))
    ix.close()
print("expected: ['new']"); print("actual:  ", got); sys.exit(got != ["new"])
~~~~

</details>

### With a limit, a query with NOT inside OR doesn't return the best document

Whoosh-Reloaded 2.7.5. From a general rule.

**What should happen:** Searcher.search: "If you're only interested in the top N documents, you can set limit=N to limit the scoring for a faster search."

**What pyv showed:**

~~~~text
Or(a,And Not(b,c)) limit 1: (1, 2.11) of [(2, 2.66), (1, 2.11), (0, 1.11)]
~~~~

<details><summary>Script</summary>

~~~~python
"""whoosh: with a limit, a query with NOT doesn't give the best document"""
import sys, tempfile
from whoosh import analysis, fields, index, query as q
from whoosh.qparser import QueryParser
def build(d, docs, split=None):
    ix = index.create_in(d, fields.Schema(n=fields.STORED, text=fields.TEXT(analyzer=analysis.SpaceSeparatedTokenizer())))
    w = ix.writer()
    for n, t in enumerate(docs):
        if n == split: w.commit(merge=False); w = ix.writer()
        w.add_document(n=n, text=t)
    w.commit(merge=False)
    return ix
with tempfile.TemporaryDirectory() as d:
    ix = build(d, ["a", "b", "a b"], split=2); query = QueryParser("text", ix.schema).parse("a OR (b NOT c)")
    with ix.searcher() as s:
        full = [(h["n"], round(h.score, 3)) for h in s.search(query, limit=None)]
        got = [(h["n"], round(h.score, 3)) for h in s.search(query, limit=1)]
    ix.close()
print("query:", repr(query)); print("all, best first:  ", full); print("expected, limit=1:", full[:1]); print("actual, limit=1:  ", got)
sys.exit(got != full[:1])
~~~~

</details>

<a id="lib-zodb"></a>

## ZODB

### A second rollback to the same savepoint leaves new objects half-registered; putting one in again raises POSKeyError

ZODB 6.5. Suspected first.

**What should happen:** testConnectionSavepoint.txt: "A savepoint can be used any number of times" (https://github.com/zopefoundation/ZODB/blob/master/src/ZODB/tests/testConnectionSavepoint.txt); ISavepoint.rollback: "Rollback any work done since the savepoint."

**What pyv showed:**

~~~~text
POSKeyError 0x04 after seta, sp, rb0, putx, sp, rb0, putx
~~~~

<details><summary>Script</summary>

~~~~python
"""ZODB: after a second rollback to one savepoint, a new object put in again can't be stored."""
import sys, transaction, ZODB
from persistent.mapping import PersistentMapping
db = ZODB.DB(None); conn = db.open(); root = conn.root()
def attempt(rollbacks):
    transaction.abort()
    root["n"] = rollbacks                       # some change, so that the savepoint is the connection's
    sp = transaction.savepoint()
    for _ in range(rollbacks - 1): sp.rollback()
    new = PersistentMapping({"v": 1})
    root["new"] = new; transaction.savepoint()
    sp.rollback()
    try:
        root["new"] = new; new["v"] = 2; transaction.commit()
        return dict(root["new"])
    except Exception as e:
        transaction.abort(); return repr(e)
print("expected, both:       {'v': 2}")
one, two = attempt(1), attempt(2)
print("after one rollback:  ", one); print("after two rollbacks: ", two)
sys.exit(two != {"v": 2})
~~~~

</details>

### readCurrent() is forgotten after a write to the object was saved in a savepoint and rolled back; the commit succeeds on stale data

ZODB 6.5. Suspected first.

**What should happen:** IConnection.readCurrent: "Make sure an object being read is current ... to ensure a higher level of consistency" (https://github.com/zopefoundation/ZODB/blob/master/src/ZODB/interfaces.py)

**What pyv showed:**

~~~~text
committed, though a was declared read and has changed: sp, seta, cur, sp, rb
~~~~

<details><summary>Script</summary>

~~~~python
"""ZODB: readCurrent(obj) is forgotten when a write to obj is saved in a savepoint and rolled back."""
import sys, transaction, ZODB
from ZODB.POSException import ConflictError
from persistent.mapping import PersistentMapping
def run(with_savepoints):
    db = ZODB.DB(None); tm = transaction.TransactionManager(); conn = db.open(tm); root = conn.root()
    root["limit"] = PersistentMapping(v=10); root["used"] = PersistentMapping(v=0); tm.commit()
    seen = root["limit"]["v"]; conn.readCurrent(root["limit"])
    if with_savepoints:
        sp = tm.savepoint(); root["used"]["v"] = 1; sp = tm.savepoint()
        root["limit"]["v"] = 99; tm.savepoint(); sp.rollback()
    tm2 = transaction.TransactionManager(); other = db.open(tm2)
    other.root()["limit"]["v"] = 0; tm2.commit()
    root["used"]["v"] = seen
    try: tm.commit(); return "committed"
    except ConflictError as e: tm.abort(); return type(e).__name__
a, b = run(False), run(True)
print("expected, both:           ReadConflictError")
print("without savepoints:      ", a); print("write rolled back before:", b)
sys.exit(b == "committed")
~~~~

</details>
