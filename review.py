"""频道筛选：按规则自动判断每个频道「入选 / 筛掉 / 待定」，支持手动改判，结果存数据库。
（数据库里的结论值是 通过 / 淘汰 / 待定，页面上显示为 入选 / 筛掉 / 待定。）

规则和词库保存在 data/filter_rules.json（每次修改前自动备份），可在「筛选」页面修改。
词库（word_lists）：一个个有名字的词表，如「国产品牌」「美食」。规则里要用词的地方都从词库里选，
一条规则可以选多个词表，还可以另加几个词。
内置规则（每条可单独启用/停用）：
  1. 频道里跟所属一级类别无关的视频超过比例 → 筛掉（每个一级类别选哪些词表算「相关」）
  2. 某类频道里讲国产品牌的视频超过比例 → 筛掉
  3. 某类频道里讲鉴宝的视频超过比例 → 筛掉
  4. 粉丝数超过上限 → 筛掉
  5. 已抓到的视频太少 → 待定，不做判断
自定义规则（custom_rules，都是「满足条件就筛掉」）：
  title_ratio   某类频道里，标题含所选词表里的词的视频占比 超过/低于 X% → 筛掉
  name_contains 频道名含所选词表里的词 → 筛掉
  number        粉丝数 / 视频总数 / 停更天数 / 平均播放量 大于/小于 某值 → 筛掉
手动改判过的频道，重新运行筛选不会覆盖。入选的频道随机起一个像名字的新名字（如「听松记」），可以改。
"""
import collections
import copy
import datetime
import json
import os
import random
import re
import time
import uuid

import userdata

SUFFIXES = ["评测", "测评", "开箱", "教程", "好物", "推荐", "科普", "设备", "产品", "技术", "开发"]

NUMBER_FIELDS = {"fans": "粉丝数", "total_videos": "视频总数", "days_since_update": "停更天数",
                 "avg_play": "平均播放量", "low_res": "低于720P的视频占比(%)"}
RES_MIN = 720     # 清晰度：画面短边低于 720 像素算低于 720P
RES_SAMPLE = 10   # 每个频道抽查最新的几个视频的清晰度
RULE_TYPES = ("title_ratio", "name_contains", "number")

# 规则按主类别分开：每个主类别一套（sets），词库（word_lists）大家共用
DEFAULT_SET = {
    "unrelated_on": True, "unrelated_max": 33.3,  # 规则 1：跟这个类别无关的视频超过多少 % 筛掉
    "related": [],                                # 规则 1：标题含这些词表里的词算「相关」
    "fans_on": True, "fans_max": 1000000,         # 规则 2：粉丝太多的筛掉
    "min_videos_on": True, "min_videos": 10,      # 规则 3：视频太少的先待定
    "custom_rules": [],
}
DEFAULT_RULES = {
    "version": 2,
    "sets": {
        "科技": {**DEFAULT_SET, "related": ["keji", "guochan"], "custom_rules": [
            {"id": "guochan", "enabled": True, "label": "国产品牌视频多", "type": "title_ratio",
             "lists": ["guochan"], "words": "", "op": ">", "value": 33.3, "field": "fans"}]},
        "考古": {**DEFAULT_SET, "related": ["kaogu"], "custom_rules": [
            {"id": "jianbao", "enabled": True, "label": "鉴宝视频多", "type": "title_ratio",
             "lists": ["jianbao"], "words": "", "op": ">", "value": 33.3, "field": "fans"}]},
    },
    "word_lists": [
        {"id": "keji", "name": "科技相关词", "words":
            "科技 数码 评测 测评 开箱 拆解 芯片 处理器 CPU GPU 显卡 电脑 笔记本 主机 装机 手机 平板 "
            "相机 镜头 耳机 音箱 音频 屏幕 显示器 电视 投影 电池 充电 快充 充电宝 无线 蓝牙 WiFi 5G 路由器 "
            "硬盘 SSD 内存 主板 机箱 散热 键盘 鼠标 手表 手环 眼镜 VR AR AI 人工智能 大模型 机器人 "
            "自动化 编程 代码 程序 软件 系统 硬件 电子 半导体 新能源 电动 航天 火箭 卫星 太空 量子 "
            "纳米 智能 家电 苹果 iPhone iPad Mac 安卓 Android 鸿蒙 Windows Linux 性能 跑分 续航 "
            "参数 发布会 新品 配置 选购 实测 体验 对比 黑科技 掌机 Switch Steam 游戏本 NAS 打印机 "
            "屏 墨水屏 电纸书 阅读器 寸 Hz 4K 2K 色域 亮度 刷新率 骁龙 天玑 显存 降噪 电源 充电器 氮化镓 "
            "数据线 接口 USB Type-C PD 硬件 拆机 改装 DIY 上手 新机 3D打印 激光 模拟器 固件 算力"},
        {"id": "kaogu", "name": "考古相关词", "words":
            "考古 文物 遗址 古墓 墓葬 出土 发掘 博物馆 历史 古代 王朝 朝代 青铜 甲骨 遗迹 古城 文明 "
            "史前 新石器 旧石器 良渚 三星堆 殷墟 二里头 兵马俑 秦始皇 马王堆 古籍 碑刻 壁画 国宝 遗产 "
            "商朝 周朝 夏朝 秦朝 汉代 汉朝 唐朝 宋朝 元朝 明朝 清朝 春秋 战国 三国 魏晋 帝王 皇帝 "
            "陵墓 古人 文字 古文字 陶器 玉器 瓷器 丝绸之路"},
        {"id": "guochan", "name": "国产品牌", "words":
            "国产 国货 华为 HUAWEI 鸿蒙 麒麟 小米 Xiaomi 红米 Redmi 澎湃 OPPO 一加 OnePlus vivo "
            "iQOO 荣耀 HONOR 真我 realme 魅族 努比亚 红魔 中兴 ZTE 传音 联想 Lenovo 拯救者 机械革命 "
            "雷神 神舟 七彩虹 铭瑄 影驰 大疆 DJI 影石 Insta360 漫步者 绿联 安克 Anker 倍思 酷态科 "
            "公牛 摩尔线程 龙芯 兆芯 海光 寒武纪 昇腾 中芯 长江存储 致态 长鑫 比亚迪 蔚来 小鹏 "
            "理想汽车 问界 极氪 零跑 吉利 长城汽车 奇瑞 领克 智己 小米汽车 SU7 YU7 宁德时代 海尔 美的 "
            "格力 TCL 海信 创维 长虹 追觅 科沃斯 石头科技 云鲸 九号 极米 当贝 坚果投影 宇树 优必选 智元"},
        {"id": "jianbao", "name": "鉴宝", "words":
            "鉴宝 鉴定 古董 古玩 收藏品 藏品 捡漏 文玩 拍卖 估价 值多少钱 值钱 真假 赝品 仿品 "
            "开门老 老物件 盘玩 银元 钱币 古钱币 寻宝 鬼市 潘家园 和田玉 翡翠 包浆 宝贝"},
    ]
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS reviews (
    mid INTEGER PRIMARY KEY, top_category TEXT, main_category TEXT, n_videos INTEGER,
    unrelated_ratio REAL, domestic_ratio REAL, jianbao_ratio REAL,
    auto_decision TEXT, auto_reason TEXT,
    manual_decision TEXT, note TEXT, channel_name TEXT, custom_stats TEXT,
    reviewed_at TEXT, updated_at TEXT, exported_at TEXT, exported_file TEXT
);
"""


DONE = "已完成"  # 频道展开并抓全了全部视频，只有这种频道参加筛选


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


# 随机起名用：意象词 + 可选的后缀，组合出来像个频道名，但和内容无关、没有规律
NAME_WORDS = (
    "青禾 远山 白鹭 听松 半夏 南风 北辰 云栖 星野 墨竹 晴川 月白 雪松 枫桥 溪亭 鹿鸣 拾光 长庚 清和 暮雨 "
    "晨露 野渡 山岚 海棠 银杏 苍梧 竹里 春山 秋水 归鸿 浮光 沧浪 疏影 闻溪 未央 知秋 惊蛰 小满 白露 谷雨 "
    "夜航 远舟 微澜 青柠 橘井 松间 栖霞 望舒 扶摇 鸣蝉 飞白 观澜 怀瑾 若木 长歌 拾遗 星河 沙洲 雁回 晚照 "
    "栗子 蓝鲸 白桦 木棉 石榴 麦田 芦苇 青瓦 灯塔 纸鸢 松果 风铃 檐下 渔火 山茶 竹影 霁月 清溪 云杉 雾凇 "
    "鲸落 橙子 柚见 南枝 西窗 东篱 半山 一苇 三更 九歌 千帆 万象 鹿野 稻香 荷塘 柳岸 桃溪 梨涡 青蔓 紫藤"
).split()
NAME_SUFFIXES = ["", "", "", "", "集", "记", "社", "堂", "屋", "馆", "志", "录", "小站", "笔记", "工坊", "手记", "日常", "杂谈"]


def random_name(used, rng=random):
    """随机生成一个不在 used 里的名字"""
    for _ in range(200):
        a = rng.choice(NAME_WORDS)
        name = a + rng.choice(NAME_SUFFIXES)
        if rng.random() < 0.15:  # 偶尔用两个词拼一下，比如「远山听松」
            name = a + rng.choice(NAME_WORDS)
        if name not in used:
            return name
    return rng.choice(NAME_WORDS) + rng.choice(NAME_WORDS) + str(rng.randint(10, 99))


def words(s):
    return [w for w in re.split(r"[\s,，、;；]+", s or "") if w]


class Matcher:
    """标题里是否包含词表中的任何一个词。英文词前后不能紧挨字母（避免 AI 匹配到 air，但 200Hz 能匹配 Hz），不分大小写。"""

    def __init__(self, ws):
        ws = sorted(set(w.lower() for w in ws), key=len, reverse=True)
        parts = [rf"(?<![a-z]){re.escape(w)}(?![a-z])" if re.fullmatch(r"[a-z0-9 .+-]+", w)
                 else re.escape(w) for w in ws]
        self.re = re.compile("|".join(parts)) if parts else None

    def find(self, title):
        if not self.re:
            return None
        m = self.re.search((title or "").lower())
        return m.group(0) if m else None


class Reviewer:
    def __init__(self, store, categories, rules_path):
        self.store = store
        self.categories = categories
        self.rules_path = rules_path
        self.ensure_schema()

    def ensure_schema(self):
        store = self.store
        with store.lock:
            store.db.executescript(SCHEMA)
            cols = {r[1] for r in store.db.execute("PRAGMA table_info(reviews)")}
            for col in ("custom_stats", "exported_at", "exported_file"):  # 旧数据库补列
                if col not in cols:
                    store.db.execute(f"ALTER TABLE reviews ADD COLUMN {col} TEXT")
            store.db.commit()

    # ---------- 规则 ----------
    @staticmethod
    def normalize(saved, tops=()):
        """把各种旧格式转成现在的「每个主类别一套规则」格式，新格式原样返回（补齐缺的字段）。
        - 最早：词直接写在规则里（related_words / domestic_words / jianbao_words）
        - 后来：词库 + 一套全局规则（规则 2 国产品牌、规则 3 鉴宝只对一个类别生效，自定义规则带 scope）
        旧的全局数值（无关占比、粉丝上限、最少视频数）每个类别都用同一个；规则 2、3 变成那个类别的自定义规则；
        自定义规则 scope 是哪个类别就放进哪个类别，「全部类别」的每个类别都放一份。转换后筛选结果不变。"""
        s = copy.deepcopy(saved)
        lists = {wl["id"]: wl for wl in copy.deepcopy(DEFAULT_RULES["word_lists"])}
        if "sets" in s:
            sets = s["sets"]
        else:
            old_related = s.pop("related_words", None)
            old_dom, old_jb = s.pop("domestic_words", None), s.pop("jianbao_words", None)
            related = copy.deepcopy(s.get("related") or {"科技": ["keji"], "考古": ["kaogu"]})
            if "word_lists" in s:
                lists = {wl["id"]: wl for wl in s["word_lists"]}
            else:
                if old_dom is not None:
                    lists["guochan"]["words"] = old_dom
                if old_jb is not None:
                    lists["jianbao"]["words"] = old_jb
                for top, ws in (old_related or {}).items():
                    lid = (related.get(top) or [None])[0]
                    if lid in lists:
                        lists[lid]["words"] = ws
                    elif words(ws):
                        lid = uuid.uuid4().hex[:6]
                        lists[lid] = {"id": lid, "name": f"{top}相关词", "words": ws}
                        related[top] = [lid]
            g = lambda k, d: s.get(k, d)
            names = list(dict.fromkeys(list(tops) + list(related)))
            sets = {}
            for top in names:
                sets[top] = {"unrelated_on": g("unrelated_on", True), "unrelated_max": g("unrelated_max", 33.3),
                             "related": list(related.get(top, [])),
                             "fans_on": g("fans_on", True), "fans_max": g("fans_max", 1000000),
                             "min_videos_on": g("min_videos_on", True), "min_videos": g("min_videos", 10),
                             "custom_rules": []}
            for key, label, dflt_scope, dflt_list in (("domestic", "国产品牌视频多", "科技", "guochan"),
                                                     ("jianbao", "鉴宝视频多", "考古", "jianbao")):
                top, lid = g(f"{key}_scope", dflt_scope), g(f"{key}_list", dflt_list)
                if top in sets and lid in lists:
                    sets[top]["custom_rules"].append({
                        "id": key, "enabled": g(f"{key}_on", True), "label": label, "type": "title_ratio",
                        "lists": [lid], "words": "", "op": ">", "value": g(f"{key}_max", 33.3), "field": "fans"})
                    if key == "domestic" and lid not in sets[top]["related"]:
                        sets[top]["related"].append(lid)  # 讲国产品牌的视频本身也属于这个类别（以前就这样算）
            for c in s.get("custom_rules", []):
                c = {**c}
                scope = c.pop("scope", "")
                c.setdefault("lists", [])
                for top in ([scope] if scope else names):
                    if top in sets:
                        sets[top]["custom_rules"].append(copy.deepcopy(c))
        for top, st in sets.items():
            for k, v in DEFAULT_SET.items():
                st.setdefault(k, copy.deepcopy(v))
            for c in st["custom_rules"]:
                c.setdefault("lists", [])
                c.pop("scope", None)
        return {"version": 2, "sets": sets, "word_lists": list(lists.values()) if "sets" not in saved
                else s.get("word_lists", list(lists.values()))}

    def rules(self):
        """规则：{word_lists, sets: {主类别: 那个类别的规则}}。类别树里新加的主类别用默认规则"""
        tops = self.top_categories()
        if os.path.exists(self.rules_path):
            with open(self.rules_path, encoding="utf-8") as f:
                r = self.normalize(json.load(f), tops)
        else:
            r = copy.deepcopy(DEFAULT_RULES)
        for top in tops:
            r["sets"].setdefault(top, copy.deepcopy(DEFAULT_SET))
        return r

    def rule_set(self, r, top):
        return r["sets"].get(top) or DEFAULT_SET

    def save_rules(self, r):
        lists, names = [], set()
        for wl in r.get("word_lists", []):
            name = (wl.get("name") or "").strip()
            if not name:
                raise ValueError("有个词表没有名字")
            if name in names:
                raise ValueError(f"词表「{name}」重名了")
            names.add(name)
            lid = str(wl.get("id") or "")
            lists.append({"id": lid if re.fullmatch(r"[\w-]{1,32}", lid) else uuid.uuid4().hex[:6],
                          "name": name, "words": " ".join(words(wl.get("words")))})
        ids = {wl["id"] for wl in lists}
        sets = {}
        for top, st in (r.get("sets") or {}).items():
            clean = {"unrelated_on": bool(st.get("unrelated_on", True)), "unrelated_max": float(st.get("unrelated_max", 33.3)),
                     "related": [i for i in st.get("related") or [] if i in ids],
                     "fans_on": bool(st.get("fans_on", True)), "fans_max": int(st.get("fans_max", 1000000)),
                     "min_videos_on": bool(st.get("min_videos_on", True)), "min_videos": int(st.get("min_videos", 10))}
            customs = []
            for c in st.get("custom_rules", []):
                if c.get("type") not in RULE_TYPES:
                    raise ValueError(f"未知的规则类型：{c.get('type')}")
                if c["type"] == "number" and c.get("field") not in NUMBER_FIELDS:
                    raise ValueError(f"未知的数值字段：{c.get('field')}")
                label = (c.get("label") or "").strip() or "自定义规则"
                sel = [i for i in c.get("lists") or [] if i in ids]
                if c["type"] != "number" and not sel and not words(c.get("words")):
                    raise ValueError(f"「{top}」的规则「{label}」还没选词表，也没有另加词")
                customs.append({
                    "id": c.get("id") or uuid.uuid4().hex[:6],
                    "enabled": bool(c.get("enabled", True)),
                    "label": label,
                    "type": c["type"],
                    "lists": sel if c["type"] != "number" else [],
                    "words": " ".join(words(c.get("words"))) if c["type"] != "number" else "",
                    "op": ">" if c.get("op", ">") == ">" else "<",
                    "value": float(c.get("value") or 0),
                    "field": c.get("field", "fans"),
                })
            clean["custom_rules"] = customs
            sets[top] = clean
        userdata.save_json(self.rules_path, {"version": 2, "sets": sets, "word_lists": lists}, "筛选规则")

    def top_categories(self):
        return [n["name"] for n in self.categories.tree]

    def tree_words(self, top):
        """一级类别树里的所有类别名、关键词，以及去掉「评测」等后缀的核心词"""
        out = set()

        def walk(nodes):
            for n in nodes:
                for w in [n["name"]] + n["keywords"]:
                    out.add(w)
                    for suf in SUFFIXES:
                        if w.endswith(suf) and len(w) > len(suf) + 1:
                            out.add(w[:-len(suf)])
                walk(n["children"])
        walk([n for n in self.categories.tree if n["name"] == top])
        return out

    def _matchers(self, r):
        """{主类别: 「相关」匹配器}，{(主类别, 规则 id): 自定义规则的匹配器}"""
        lists = {wl["id"]: words(wl["words"]) for wl in r["word_lists"]}

        def pick(ids, extra=""):
            return {w for i in ids for w in lists.get(i, [])} | set(words(extra))
        related = {top: Matcher(self.tree_words(top) | pick(st["related"])) for top, st in r["sets"].items()}
        custom = {(top, c["id"]): Matcher(pick(c["lists"], c["words"])) for top, st in r["sets"].items()
                  for c in st["custom_rules"] if c["enabled"] and c["type"] in ("title_ratio", "name_contains")}
        return related, custom

    # ---------- 清晰度抽查 ----------
    # 频道视频列表里没有清晰度，要一个个视频去查，所以只抽查最新的 RES_SAMPLE 个，
    # 而且只有启用了「低于720P的视频占比」规则、频道又在规则的类别里时才查。
    def _res_scopes(self):
        """启用了「低于720P的视频占比」规则的主类别"""
        return {top for top, st in self.rules()["sets"].items() for c in st["custom_rules"]
                if c["enabled"] and c["type"] == "number" and c["field"] == "low_res"}

    def _tops_of(self, mid):
        return {r["c"].split(" > ")[0] for r in self.store.q(
            "SELECT DISTINCT h.category c FROM hits h JOIN videos v ON v.bvid = h.bvid WHERE v.mid = ?", (mid,))}

    def res_pending(self, mid):
        """这个频道还要查清晰度的视频（最新 RES_SAMPLE 个里没查过的）；不需要查时返回空"""
        scopes = self._res_scopes()
        if not scopes & self._tops_of(mid):
            return []
        return [r["bvid"] for r in self.store.q(
            """SELECT v.bvid, r.bvid checked FROM videos v LEFT JOIN video_res r ON r.bvid = v.bvid
               WHERE v.mid = ? ORDER BY v.pubdate DESC LIMIT ?""", (mid, RES_SAMPLE)) if not r["checked"]]

    def res_todo(self):
        """已抓全、还没有结论、但清晰度没查完的频道"""
        if not self._res_scopes():
            return []
        rows = self.store.q(f"""SELECT c.mid, c.name FROM channels c LEFT JOIN reviews r ON r.mid = c.mid
                               WHERE c.status = '{DONE}' AND r.manual_decision IS NULL
                                 AND COALESCE(r.auto_decision, '') != '淘汰'""")
        return [(r["mid"], r["name"]) for r in rows if self.res_pending(r["mid"])]

    def _low_res(self):
        """每个频道抽查过的视频里，低于 720P 的占比（%）"""
        return {r["mid"]: round(100 * r["low"] / r["n"], 1) for r in self.store.q(
            f"""SELECT v.mid, SUM(r.res < {RES_MIN}) low, COUNT(r.res) n
                FROM video_res r JOIN videos v ON v.bvid = r.bvid GROUP BY v.mid""") if r["n"]}

    # ---------- 自动判断 ----------
    def _channel_cats(self):
        """每个频道搜索命中的类别路径计数"""
        cats = collections.defaultdict(collections.Counter)
        for r in self.store.q("""SELECT v.mid, h.category, COUNT(DISTINCT h.bvid) n
                                 FROM hits h JOIN videos v ON v.bvid = h.bvid GROUP BY v.mid, h.category"""):
            cats[r["mid"]][r["category"]] += r["n"]
        return cats

    @staticmethod
    def _main_top(cc):
        """频道命中最多的主类别：用这个类别的规则判断它"""
        tops = collections.Counter()
        for path, k in cc.items():
            tops[path.split(" > ")[0]] += k
        return (tops.most_common(1)[0][0] if tops else ""), set(tops)

    def _flags(self, titles, tops, top, r, matchers):
        """每个标题：相关依据词（频道所属的任何一个主类别算相关都行）、命中的自定义标题规则（按主类别的规则）"""
        related, custom = matchers
        title_rules = [c for c in self.rule_set(r, top)["custom_rules"] if c["enabled"] and c["type"] == "title_ratio"]
        out = []
        for t in titles:
            rel = next((w for x in tops if x in related for w in [related[x].find(t)] if w), None)
            out.append({
                "related": rel,
                "custom": [{"id": c["id"], "label": c["label"], "word": w} for c in title_rules
                           for w in [custom[(top, c["id"])].find(t)] if w],
            })
        return out

    @staticmethod
    def _cmp(v, op, limit):
        return v > limit if op == ">" else v < limit

    def run(self, mids=None):
        """重新判断频道（默认全部）。只有展开抓全的频道参加筛选；没抓全的频道去掉自动结论（手动改判的保留）。
        手动改判的结论保留，只更新自动部分。返回各结论数量。"""
        with self.store.lock:
            self.store.db.execute(f"""DELETE FROM reviews WHERE manual_decision IS NULL
                                      AND mid NOT IN (SELECT mid FROM channels WHERE status = '{DONE}')""")
            self.store.db.commit()
        r = self.rules()
        matchers = self._matchers(r)
        custom_m = matchers[1]
        cats = self._channel_cats()
        vids = collections.defaultdict(list)
        for v in self.store.q("SELECT mid, title, pubdate, play FROM videos"):
            vids[v["mid"]].append(v)
        today = datetime.date.today()
        low_res = self._low_res()
        rows = []
        for c in self.store.q("SELECT * FROM channels WHERE status = ?", (DONE,)):
            mid = c["mid"]
            if mids is not None and mid not in mids:
                continue
            cc = cats.get(mid) or collections.Counter()
            top, tops = self._main_top(cc)
            st = self.rule_set(r, top)  # 用频道所属主类别的那套规则
            main = cc.most_common(1)[0][0] if cc else ""
            vs = vids.get(mid, [])
            n = len(vs)
            flags = self._flags([v["title"] for v in vs], tops, top, r, matchers)
            pct = lambda cnt: round(100 * cnt / n, 1) if n else None
            unrelated = pct(sum(not f["related"] for f in flags))
            enough = n >= st["min_videos"] or not st["min_videos_on"]

            reasons, stats = [], {}
            if st["fans_on"] and c["fans"] is not None and c["fans"] > st["fans_max"]:
                reasons.append(f"粉丝 {c['fans']} 超过上限 {st['fans_max']}")
            if enough and n and st["unrelated_on"] and unrelated > st["unrelated_max"]:
                reasons.append(f"无关视频 {unrelated}%")

            # 自定义规则
            dates = [v["pubdate"] for v in vs if v["pubdate"]]
            numbers = {
                "fans": c["fans"], "total_videos": c["total_videos"],
                "days_since_update": (today - datetime.date.fromisoformat(max(dates))).days if dates else None,
                "avg_play": round(sum(v["play"] or 0 for v in vs) / n) if n else None,
                "low_res": low_res.get(mid),
            }
            waiting = []
            for cr in st["custom_rules"]:
                if not cr["enabled"]:
                    continue
                if cr["type"] == "title_ratio":
                    if not (enough and n):
                        continue
                    v = pct(sum(any(x["id"] == cr["id"] for x in f["custom"]) for f in flags))
                    stats[cr["label"]] = f"{v}%"
                    if self._cmp(v, cr["op"], cr["value"]):
                        reasons.append(f"{cr['label']}（{v}%）")
                elif cr["type"] == "name_contains":
                    w = custom_m[(top, cr["id"])].find(c["name"])
                    if w:
                        reasons.append(f"{cr['label']}（频道名含「{w}」）")
                else:
                    v = numbers.get(cr["field"])
                    if v is None and cr["field"] == "low_res":
                        waiting.append("还没查清晰度（下次采集时会抽查）")
                        continue
                    # 停更天数、平均播放量是从已抓到的视频算的，频道没展开时不准，先不判断
                    if v is None or (cr["field"] in ("days_since_update", "avg_play") and not enough):
                        continue
                    shown = f"{v}%" if cr["field"] == "low_res" else v
                    stats[cr["label"]] = shown
                    if self._cmp(v, cr["op"], cr["value"]):
                        reasons.append(f"{cr['label']}（{NUMBER_FIELDS[cr['field']].replace('(%)', '')} {shown}）")

            if reasons:
                decision, reason = "淘汰", "；".join(reasons)
            elif not enough:
                decision, reason = "待定", f"只抓到 {n} 个视频"
            elif waiting:
                decision, reason = "待定", waiting[0]
            else:
                decision, reason = "通过", ""
            rows.append((mid, top, main, n, unrelated, None, None, decision, reason,
                         json.dumps(stats, ensure_ascii=False), now()))
        with self.store.lock:
            self.store.db.executemany("""
                INSERT INTO reviews (mid, top_category, main_category, n_videos, unrelated_ratio,
                    domestic_ratio, jianbao_ratio, auto_decision, auto_reason, custom_stats, reviewed_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(mid) DO UPDATE SET top_category=excluded.top_category,
                    main_category=excluded.main_category, n_videos=excluded.n_videos,
                    unrelated_ratio=excluded.unrelated_ratio, domestic_ratio=excluded.domestic_ratio,
                    jianbao_ratio=excluded.jianbao_ratio, auto_decision=excluded.auto_decision,
                    auto_reason=excluded.auto_reason, custom_stats=excluded.custom_stats,
                    reviewed_at=excluded.reviewed_at""", rows)
            self.store.db.commit()
        self.assign_names()
        return self.summary()

    # ---------- 新名字 ----------
    def assign_names(self):
        """给还没有新名字的入选频道随机起一个像名字的名字（如「听松记」「南风小站」），不重复，起过的不变。"""
        rows = self.store.q(f"""SELECT r.mid FROM reviews r
                                WHERE {self.DECISION} = '通过' AND r.channel_name IS NULL""")
        if not rows:
            return
        used = {r["channel_name"] for r in self.store.q("SELECT channel_name FROM reviews WHERE channel_name IS NOT NULL")}
        updates = []
        for row in rows:
            name = random_name(used)
            used.add(name)
            updates.append((name, row["mid"]))
        if updates:
            with self.store.lock:
                self.store.db.executemany("UPDATE reviews SET channel_name = ? WHERE mid = ?", updates)
                self.store.db.commit()

    # ---------- 查询与手动改判 ----------
    BASE = """FROM channels c JOIN reviews r ON r.mid = c.mid"""
    DECISION = "COALESCE(r.manual_decision, r.auto_decision)"

    IN_TOP = """c.mid IN (SELECT v.mid FROM hits h JOIN videos v ON v.bvid = h.bvid
                          WHERE h.category = ? OR h.category LIKE ?)"""

    def summary(self, top=""):
        """各结论的频道数。top 不为空时只算这个主类别的（按频道的主类别算）"""
        t, ta = (" AND r.top_category = ?", [top]) if top else ("", [])
        c, ca = (f" AND {self.IN_TOP}", [top, top + " > %"]) if top else ("", [])
        q = lambda sql, args=(): self.store.q(sql, list(args))[0]["n"]
        out = {"通过": 0, "淘汰": 0, "待定": 0, "手动": 0}
        for row in self.store.q(f"SELECT {self.DECISION} d, COUNT(*) n {self.BASE} WHERE 1 {t} GROUP BY d", ta):
            out[row["d"]] = row["n"]
        out["手动"] = q(f"SELECT COUNT(*) n {self.BASE} WHERE r.manual_decision IS NOT NULL {t}", ta)
        out["未筛选"] = q("""SELECT COUNT(*) n FROM channels WHERE status = ?
                            AND mid NOT IN (SELECT mid FROM reviews)""", [DONE])
        out["未抓全"] = q(f"SELECT COUNT(*) n FROM channels c WHERE status IS NOT ? {c}", [DONE] + ca)
        out["已抓全"] = q(f"SELECT COUNT(*) n FROM channels c WHERE status = ? {c}", [DONE] + ca)
        out["待导出"] = q(f"""SELECT COUNT(*) n {self.BASE}
                             WHERE {self.DECISION} = '通过' AND r.exported_at IS NULL {t}""", ta)
        return out

    def top_counts(self):
        """每个主类别有多少个有筛选结论的频道"""
        return {r["t"]: r["n"] for r in self.store.q(
            f"SELECT r.top_category t, COUNT(*) n {self.BASE} GROUP BY r.top_category")}

    def list(self, decision="", q="", manual_only=False, new_only=False, top=""):
        self.assign_names()
        conds, args = [], []
        if top:
            conds.append("r.top_category = ?")
            args.append(top)
        if new_only:
            conds.append("r.exported_at IS NULL")
        if decision:
            conds.append(f"{self.DECISION} = ?")
            args.append(decision)
        if manual_only:
            conds.append("r.manual_decision IS NOT NULL")
        if q:
            conds.append("(c.name LIKE ? OR r.channel_name LIKE ?)")
            args += [f"%{q}%"] * 2
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        rows = self.store.q(f"""SELECT c.mid, c.name, c.url, c.fans, c.total_videos, c.status, r.*,
                                {self.DECISION} AS decision
                                {self.BASE} {where}
                                ORDER BY CASE {self.DECISION} WHEN '通过' THEN 0 WHEN '待定' THEN 1 ELSE 2 END,
                                         r.channel_name, c.fans DESC""", args)
        for row in rows:
            row["custom_stats"] = json.loads(row["custom_stats"] or "{}")
        return rows

    def set_manual(self, mid, decision=None, note=None, channel_name=None, clear=False, unexport=False):
        sets, args = [], []
        if unexport:
            sets.append("exported_at = NULL, exported_file = NULL")
        if clear:
            sets.append("manual_decision = NULL")
        elif decision is not None:
            sets.append("manual_decision = ?")
            args.append(decision)
        if note is not None:
            sets.append("note = ?")
            args.append(note)
        if channel_name is not None:
            sets.append("channel_name = ?")
            args.append(channel_name.strip() or None)
        sets.append("updated_at = ?")
        args.append(now())
        with self.store.lock:
            self.store.db.execute(f"UPDATE reviews SET {', '.join(sets)} WHERE mid = ?", (*args, mid))
            self.store.db.commit()
        self.assign_names()

    def mark_exported(self, mids, file_name):
        with self.store.lock:
            self.store.db.executemany("UPDATE reviews SET exported_at = ?, exported_file = ? WHERE mid = ?",
                                      [(now(), file_name, m) for m in mids])
            self.store.db.commit()

    def recorded(self):
        """已有筛选结论（入选或筛掉）的频道：{mid: 结论}。这些频道下次不再抓取。"""
        return {r["mid"]: r["d"] for r in
                self.store.q(f"SELECT r.mid, {self.DECISION} d {self.BASE} WHERE {self.DECISION} IN ('通过', '淘汰')")}

    def channel_detail(self, mid):
        """频道的每个视频，标出被判为相关 / 无关 / 自定义标题规则的依据词，方便核对"""
        r = self.rules()
        rev = self.store.q("SELECT * FROM reviews WHERE mid = ?", (mid,))
        cc = self._channel_cats().get(mid) or collections.Counter()
        top, tops = self._main_top(cc)
        vids = self.store.q("SELECT bvid, title, url, play, pubdate FROM videos WHERE mid = ? ORDER BY pubdate DESC",
                            (mid,))
        for v, f in zip(vids, self._flags([v["title"] for v in vids], tops, top, r, self._matchers(r))):
            v.update(f)
        ch = self.store.q("SELECT * FROM channels WHERE mid = ?", (mid,))
        title_rules = [{"id": c["id"], "label": c["label"]} for c in self.rule_set(r, top)["custom_rules"]
                       if c["enabled"] and c["type"] == "title_ratio"]
        return {"channel": ch[0] if ch else None, "review": rev[0] if rev else None, "top": top,
                "categories": sorted(cc), "videos": vids, "title_rules": title_rules}
