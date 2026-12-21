"""Local, bounded engineering queries. Every displayed bit needs a source."""

import re
from opencc import OpenCC
from io_watch import now_ms
from .project import ADDR

cn = OpenCC("t2s")
NUM = str.maketrans("零〇一二三四五六七八九幺两", "0012345678912")


def normalize(line):
    line = cn.convert(line).strip("。？！?，, ").replace("发岛", "阀岛").replace("法岛", "阀岛")
    line = re.sub(r"腹胃|副位|副胃|复胃|复味|复未|负位|负胃|富卫|副卫|复卫|复慰", "复位", line)
    line = re.sub(r"四服|私服|伺服器", "伺服", line)
    line = re.sub("(?i)(?:queue|丘|秋|扣|球|q)(?=\\s*[0-9零一二三四五六七八九幺])", "Q", line)
    line = re.sub("(?i)(?:艾|爱|i)(?=\\s*[0-9零一二三四五六七八九幺])", "I", line)

    def address(m):
        return re.sub(r"\s", "", m[0]).translate(NUM).replace("点", ".").upper()

    return re.sub(
        r"[IQiq]\s*[0-9零〇一二三四五六七八九幺两\s]{1,10}[.点]\s*[0-7零一二三四五六七幺]", address, line
    )


def card(title, voice, items=()):
    return dict(type="answer", title=title, voice=voice, items=list(dict.fromkeys(items))[:15])


class Dialog:
    def __init__(self, p, s):
        self.p, self.s = p, s
        self.last = []
        self.photo = None
        self.history = []

    def inspect(self, r):
        self.photo = r
        words = r["words"]
        lines = []
        if r["category"]:
            lines.append("外观候选 · " + r["category"] + "，需核对铭牌")
        lines += ["镜头文字 · " + "  ".join(words)[:210]] if words else ["未识别到清晰文字"]
        keys = []
        for word in words:
            x = re.sub(r"\s", "", word).upper()
            if re.fullmatch(r"[1L|]\d{2,5}\.[0-7]", x) and "I" + x[1:] in self.p.rows:
                lines.append("易混字符 · " + x + " 可能是 I" + x[1:] + "，请核对首字母")
            for k in ADDR.findall(x):
                if k in self.p.rows:
                    keys.append(k)
                else:
                    lines.append(k + " 不在当前点表内")
            if x.lower() in self.p.lookup:
                keys.append(self.p.lookup[x.lower()])
            if len(x) >= 4 and any(c.isdigit() for c in x):
                for tag, s in self.p.docs:
                    if x in s:
                        lines.append(x + " · " + tag)
        missing = []
        for w in words:
            for raw in re.findall(r"(?<![A-Z])Q\d{2,5}(?!\d)", w.upper()):
                if not any(k.startswith(raw + ".") for k in self.p.rows):
                    missing.append(raw)
        if missing:
            lines.insert(
                0, "标签 " + "/".join(sorted(set(missing))) + " 超出当前 Q 点表，管号不能直接当电气地址"
            )
        keys = list(dict.fromkeys(keys))
        self.last = keys
        if keys:
            for k in keys[:3]:
                lines += self.p.evidence(k, self.s.values)
            return card(
                "镜头与点表匹配",
                f"识别到{keys[0]}，{self.p.labels[keys[0]]}。标签不能证明实际接线。",
                lines,
            )
        if "阀岛" in r["category"] or any(re.search("DO32|D032|阀岛|VALVE", w.upper()) for w in words):
            return self.valve(lines[:4])
        return card(
            "现场识别",
            ("外观可能是" + r["category"] + "。 " if r["category"] else "")
            + ("已提取标签，请核对屏幕上的文字。" if words else "请靠近并对焦铭牌或线号。"),
            lines,
        )

    def valve(self, items=()):
        p = self.p
        groups = {}
        for k, row in p.rows.items():
            if not k.startswith("Q"):
                continue
            v = re.search(r"阀\s*0*(\d+)", p.labels[k])
            if v:
                groups.setdefault(int(v[1]), []).append(k)
        if not groups:
            return card("阀岛诊断", "点表没有标明阀位。需要站点槽表和型号。", items)
        groups = dict(sorted(groups.items()))
        self.last = groups[max(groups)]
        diag = self.diag()
        details = (
            list(items)
            + diag
            + (["运行 HMI 和点表有差异，仅展示工程定义"] if self.s.excluded else [])
            + [
                f"阀 {i:02}   " + " / ".join(keys) + "  " + p.labels[keys[0]].split("·")[0]
                for i, keys in reversed(groups.items())
            ]
        )
        return card(
            "阀岛 · 按工程点表",
            f"表中有{len(groups)}组阀，末组是{'和'.join(self.last)}。"
            + ("已收到在线诊断摘要。" if diag else "暂无槽位诊断，不能据此确认接线。"),
            details,
        )

    def diag(self):
        d = self.s.last_diag
        if d and 0 <= now_ms() - d["at"] < 30000:
            return ["SuperPLC 只读快照 · " + x for x in d["lines"]][:6]
        return []

    def answer(self, q):
        q = normalize(q)
        self.s.fresh()
        ans = self._ask(q)
        self.history = (self.history + [(q, ans["voice"])])[-6:]
        ans.update(query=q, source=self.s.state)
        return ans

    def _ask(self, q):
        p, s = self.p, self.s
        if re.search("下载|强制|写入|屏蔽|旁路|短接|点动|复位报警|开阀|关闭联锁|给我启动|帮我启动", q):
            return card("仅限查询", "现场通话处于只读模式，未发送操作。")
        if re.search("暂停|停一下|闭嘴|别说|停止说", q):
            return card("语音已暂停", "", ["仅中止播报，设备状态未改变"])
        if re.search("刚才|按了|按的|按下|拍了|动了|变化|对点|反应|哪个按|最近输入", q):
            events = [
                e for e in s.recent if 0 <= now_ms() - e["at_ms"] <= 12000 and e["point"].startswith("I")
            ]
            if not events:
                return card("最近 12 秒", s.state + "，没有有效的输入变化记录。")
            self.last = list(dict.fromkeys(e["point"] for e in reversed(events)))
            lines = [
                f"{e['point']}  {e['name']}  {e['old']} → {e['value']}   {max(0, now_ms() - e['at_ms']) / 1000:.1f} 秒前"
                for e in reversed(events[-12:])
            ]
            return card(
                "输入变化",
                (
                    "最近是" + events[-1]["name"]
                    if len(self.last) == 1
                    else f"有{len(self.last)}个输入变化，最近是" + events[-1]["name"]
                )
                + "，"
                + events[-1]["point"]
                + "。",
                lines,
            )
        if re.search("报警|告警|报错|故障|红叉|诊断", q) and "阀岛" not in q and not ADDR.search(q):
            info = self.diag()
            if not s.ready or "alarms" not in s.frame:
                return card("诊断", s.state + "，当前报警状态未知。", info or ["缺少新鲜的报警数据"])
            ids = s.frame["alarms"]
            rows = [p.alarm.get(str(k), {"key": k, "text": "无工程注释"}) for k in ids]
            return card(
                "当前报警",
                f"有{len(rows)}条报警。" + (rows[0]["text"] if rows else ""),
                info + [f"{a['key']}  {a['text']}  {a.get('cond', '')}" for a in rows],
            )
        if re.search("第?.*步号|步序|停步|卡住|停在哪|哪一步|工步|哪个步骤", q):
            lines = []
            for key, row in s.frame.get("seq", {}).items():
                num, block = row.get("StepNo"), row.get("BlockCode")
                unit = p.steps.get("units", {}).get(key, {})
                name = unit.get("auto", {}).get("steps", {}).get(str(num), {}).get("text", "")
                lines.append(
                    f"{key} 步 {num} {name} · "
                    + p.steps.get("blockCodes", {}).get(str(block), f"停步码 {block}")
                )
            return card(
                "当前步序", ("已列出各站步号和停步条件。" if lines else "没有实时步序反馈。"), lines
            )
        if "阀岛" in q and not ADDR.search(q):
            return self.valve()
        if re.search(
            "模式|运行状态|自动状态|手动状态|什么状态|连接|在线|工位|哪个工程|你好|你是谁|听到|听见", q
        ):
            flags = s.frame.get("sys", {})
            mode = (
                "自动" if flags.get("AutoMode") else "手动" if flags.get("ManualMode") else "未反馈模式"
            )
            return card(
                "当前工位",
                f"{p.station}，{s.state}。" + (mode if flags else ""),
                [p.label, "工程点表 " + str(len(p.rows)) + " 点"]
                + [f"{k} = {int(v)}" for k, v in flags.items() if type(v) in (bool, int)]
                + self.diag(),
            )
        if ADDR.search(q):
            unknown = [k for k in ADDR.findall(q) if k.upper() not in p.rows]
            if unknown:
                return card("点表未命中", unknown[0] + " 未在本工程点表中找到。")
        keys = p.points(q)
        valve = re.search(r"(?:阀片?|阀位|阀岛第|第)\s*(\d+|[一二三四五六七八九十]+)", q)
        if valve and "阀" in q:
            n = valve[1].replace("十", "1" if len(valve[1]) > 1 else "10").translate(NUM)
            keys = [k for k, name in p.labels.items() if f"阀{int(n):02}" in name and k.startswith("Q")]
        if not keys and re.search(
            "刚刚那个|它|这个|对应|图纸|程序|触摸屏|另一|再看|哪个气缸|联锁|哪里|继续", q
        ):
            keys = self.last
        if keys:
            if "按钮" in q and "灯" not in q and any(k.startswith("I") for k in keys):
                keys = [k for k in keys if k.startswith("I")]
            self.last = keys
            k = keys[0]
            link = p.rows[k].get("link") or {}
            details = p.evidence(k, s.values)
            if k in s.excluded:
                details.insert(0, "运行中的 HMI 与工程地址表不一致，未引用该点实时值")
            if "cyl" in link:
                i = link["cyl"]
                if 0 <= i < len(p.cyl):
                    details.append(f"关联气缸 · {p.cyl[i]}")
                keys = list(
                    dict.fromkeys(
                        keys + [x for x, r in p.rows.items() if (r.get("link") or {}).get("cyl") == i]
                    )
                )
                for a in p.alarm.values():
                    if a.get("cyl") == i and a["key"] in s.frame.get("alarms", []):
                        details.append("当前报警 · " + a["text"])
            for x in keys[1:]:
                details.append(f"{x} · {p.labels[x]} · {s.values.get(x, '无实时值')}")
            msg = f"{k}，{p.labels[k]}。" + (
                f"当前值{s.values[k]}。" if k in s.values else "暂无实时值。"
            )
            if len(self.last) > 1:
                msg = f"找到{len(self.last)}个相关点。" + msg
            return card("工程证据", msg, details)
        codes = re.findall(r"[A-Z]{1,8}[-_]?\d[\w.-]{1,22}", q.upper(), re.ASCII)
        matches = [tag for tag, line in p.docs if any(x in line for x in codes)]
        if matches:
            return card("图纸索引", "已找到相关图纸页。", matches)
        return card(
            "可继续提问",
            "请说点位、部件名称，或说看这里。",
            ["查当前报警", "刚才按了什么", "查复位按钮", "看看阀岛", "停在哪一步"],
        )
