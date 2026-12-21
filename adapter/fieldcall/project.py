"""Read-only project binding and station-specific cross-references."""

from pathlib import Path
import re
import json
import xml.etree.ElementTree as ET
from collections import defaultdict
from io_watch import point

ADDR = re.compile(r"(?<![A-Z0-9])%?([IQ]\d{1,5}\.[0-7])(?!\d)", re.I)
OP = re.compile(r"(?<![a-z0-9])OP\d{1,4}(?!\d)", re.I)


def text(p):
    buf = p.read_bytes()
    if buf.startswith((b"\xff\xfe", b"\xfe\xff")):
        return buf.decode("utf16")
    try:
        return buf.decode("utf-8-sig")
    except UnicodeDecodeError:
        return buf.decode("gb18030", "replace")


def one(items, label, required=True):
    items = list(items)
    if len(items) > 1 or required and not items:
        raise ValueError(f"{label} 未唯一定位，请在电脑上明确选择 ({len(items)})")
    return items[0] if items else None


def discover():
    """Match full TIA window paths without attaching to Openness or driving UI."""
    import win32gui
    import win32process
    import psutil

    wins = {}

    def read(hwnd, _):
        title = win32gui.GetWindowText(hwnd)
        m = re.search(r"([A-Za-z]:\\.+)$", title)
        if not m or "Siemens" not in title:
            return
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        try:
            if psutil.Process(pid).name().lower() != "siemens.automation.portal.exe":
                return
            root = Path(m[1]).parent
            for p in root.glob("*.ap[0-9]*"):
                if (
                    re.fullmatch(r"\.ap\d+(_\d+)?", p.suffix)
                    and str(p.with_suffix("")).lower() == m[1].lower()
                ):
                    path = p.resolve()
                    wins[path] = pid if wins.get(path, pid) == pid else None
        except (OSError, psutil.Error):
            pass

    win32gui.EnumWindows(read, None)
    return wins


class Project:
    def __init__(self, file=None, plc="", station="", root=None, port=0, app="", host="", pdfs=()):
        self.file = Path(file).resolve(strict=True) if file else one(discover(), "已打开的 TIA 工程")
        self.station = station or one(OP.findall(self.file.stem), "工位").upper()
        if not re.fullmatch(r"[\w-]{1,48}", self.station):
            raise ValueError("工位名格式错误")
        self.root = (
            Path(root).resolve()
            if root
            else next(
                (d for d in self.file.parents if (d / "08_hmi").is_dir() or (d / "03_tia").is_dir()),
                self.file.parent,
            )
        )
        vci = self.file.parent / "Vci"
        names = [p.name for p in vci.glob("PLC*") if p.is_dir()]
        self.plc = plc or one(names, "VCI PLC", False) or "PLC_" + self.station
        if (
            Path(self.plc).name != self.plc
            or self.plc in (".", "..")
            or (names and self.plc not in names)
        ):
            raise ValueError("PLC 与工程不匹配")
        self.label = self.file.stem + " · " + self.plc
        self.vci = vci / self.plc
        hmi = self.root / "08_hmi" / self.station
        cfg = hmi / "config"

        def data(tag):
            p = cfg / (self.station.lower() + "-" + tag + ".json")
            return json.loads(text(p)) if p.is_file() else {}

        source = text(hmi / "server.js") if (hmi / "server.js").is_file() else ""

        def extract(pattern):
            m = re.search(pattern, source)
            return m[1] if m else ""

        self.port = int(port or extract(r"HMI_PORT\s*\|\|\s*(\d+)") or 0)
        self.app = app or extract(r"""app\s*:\s*['"]([\w.-]+)['"]""")
        self.host = host or data("plc").get("host", "")
        self.steps = data("steps")
        self.alarm = {a["key"]: a for a in data("alarms").get("alarms", [])}
        self.cyl = data("hmi").get("cylinders", {}).get("names", [])
        self.rows = {}
        self.conflicts = set()
        self.plctags = {}
        self.refs = defaultdict(list)
        self.pages = defaultdict(set)
        self.docs = []
        self.lookup = {}
        for row in data("io").get("rows", []):
            try:
                k = point(row["address"])
            except (ValueError, KeyError):
                continue
            if k in self.rows:
                self.conflicts.add(k)
            self.rows[k] = row
        for p in (self.vci / "PLC 变量").glob("*.xml"):
            for el in ET.parse(p).iter():
                addr = el.findtext("LogicalAddress")
                if not addr or not ADDR.fullmatch(addr):
                    continue
                k = point(addr)
                sym = el.findtext("Name") or ""
                if k in self.plctags or (k in self.rows and self.rows[k].get("symbol") != sym):
                    self.conflicts.add(k)
                self.plctags[k] = sym
                self.rows.setdefault(
                    k, dict(address=k, symbol=sym, comment=el.findtext(".//Text") or sym)
                )
        if not self.rows:
            raise ValueError("找不到当前工程的 IO 表")
        self.labels = {k: (r.get("comment") or r.get("symbol") or k)[:80] for k, r in self.rows.items()}
        for k, r in self.rows.items():
            sym = r.get("symbol", "")
            if sym:
                self.lookup[sym.lower()] = k
        for p in (self.vci / "程序块").rglob("*.scl"):
            if p.stat().st_size > 3_000_000:
                continue
            for n, line in enumerate(text(p).splitlines(), 1):
                code = line.partition("//")[0]
                if not code.strip():
                    continue
                keys = {x.upper() for x in ADDR.findall(code)}
                keys.update(self.lookup.get(w.lower()) for w in re.findall(r"\w+", code))
                for k in keys:
                    if k and len(self.refs[k]) < 10:
                        self.refs[k].append(f"{p.name} L{n}  {code.strip()[:106]}")
        self.pdfs = list(map(Path, pdfs)) or [
            p
            for p in (self.root / "01_inputs").rglob("*.pdf")
            if self.station.upper() in [o.upper() for o in OP.findall(p.stem)]
            and len(OP.findall(p.stem)) == 1
            and p.stat().st_size < 32_000_000
        ]
        p = self.root / "05_build" / (self.station.lower() + "_io") / "io_pages.txt"
        if p.is_file():
            for n, line in re.findall(r"=== page (\d+)[^\n]*\n(.*?)(?==== page|\Z)", text(p), re.S):
                self.index_page("电气摘录", n, line)

    def index_page(self, name, n, s):
        tag = f"{name} p.{n}"
        self.docs.append((tag, re.sub(r"\s+", "", s.upper())))
        for k in ADDR.findall(s):
            self.pages[k.upper()].add(tag)

    def add_pdfs(self):
        from pypdf import PdfReader

        failures = []
        for p in self.pdfs:
            try:
                reader = PdfReader(str(p))
                for i, page in enumerate(reader.pages[:400], 1):
                    self.index_page(p.name, i, page.extract_text()[:150000])
            except Exception:
                failures.append(p.name)
        return failures

    def evidence(self, k, live):
        r = self.rows[k]
        v = live.get(k)
        lines = [f"{k} · {self.labels[k]} · " + (str(v) if v is not None else "无实时值")]
        if k in self.conflicts:
            lines.append("注意，PLC 变量和 HMI 映射不一致或存在重名")
        if k in self.plctags:
            lines.append("PLC 表  " + self.plctags[k])
        if "area" in r:
            lines.append("HMI  " + r.get("symbol", ""))
        lines += self.refs[k][:2]
        lines += sorted(self.pages[k])[:3]
        return lines

    def points(self, q):
        exact = list(dict.fromkeys(x.upper() for x in ADDR.findall(q) if x.upper() in self.rows))
        if exact:
            return exact
        val = re.sub(r"[的\s]", "", q.lower().replace("按钮", ""))
        scores = []
        for k, r in self.rows.items():
            if r.get("spare"):
                continue
            c = re.sub(r"^b\d+|按钮|信号|[的\s]", "", self.labels[k].lower()).split("·")[0]
            if not c:
                continue
            sym = r.get("symbol", "").lower()
            credit = 100 if sym and sym in val else 0
            if c in val or len(val) > 1 and val in c:
                credit = max(credit, 40 + min(len(c), len(val)))
            else:
                pairs = {c[i : i + 2] for i in range(len(c) - 1)}
                credit = max(credit, sum(4 for w in pairs if w in val))
            if credit:
                scores.append((credit, k))
        best = max((x for x, k in scores), default=0)
        return [k for x, k in sorted(scores, key=lambda row: -row[0]) if x >= best - 2][:10]
